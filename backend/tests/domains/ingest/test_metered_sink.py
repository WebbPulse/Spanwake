"""The metered sink: each batch is stored once and counted once, and never stored uncounted."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import pytest
from botocore.exceptions import ClientError
from webbpulse.billing.metering import DynamoUsageCounter
from webbpulse.tenancy import parse_org_id

from app.db import repository, usage_repository
from app.domains.billing.meters import INGEST_METER, RETENTION_90D_METER, RETENTION_365D_METER, SPANWAKE_METERS
from app.domains.billing.signal_usage import DynamoSignalUsage, SignalCount
from app.domains.ingest import metered_sink
from app.domains.ingest.batch_claims import CLAIM_LEASE, STORED_FOR, BatchClaims
from app.domains.ingest.firehose import encode_line, log_line
from app.domains.ingest.memory import InMemoryRecordSink
from app.domains.ingest.metered_sink import MeteredRecordSink, stored_bytes
from app.domains.ingest.ports import SinkUnavailableError
from app.domains.ingest.rows import LogRow, RetentionDays, partition_key
from app.settings import get_settings

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from mypy_boto3_dynamodb.service_resource import Table
    from webbpulse.billing.metering import BatchSink
    from webbpulse.tenancy import OrgId

    from app.domains.billing.signal_usage import SignalCounter, UsageSignal

NOW = datetime(2026, 12, 9, 10, 30, tzinfo=UTC)
NANOS = int(NOW.timestamp()) * 1_000_000_000
ORG_ID = "01JF00000000000000000000AA"
OTHER_ORG_ID = "01JF00000000000000000000BB"


def _log(
    project_id: str,
    *,
    body: str = "payment failed",
    retention_days: RetentionDays = 30,
    tenant_id: str = ORG_ID,
    received_unix_nano: int = NANOS,
) -> LogRow:
    """Build a log row.

    Args:
        project_id: The owning project.
        body: The log body.
        retention_days: The tier it is stored on.
        tenant_id: The owning tenant.
        received_unix_nano: When the row arrived.

    Returns:
        The row.
    """
    return LogRow(
        tenant_id=tenant_id,
        project_id=project_id,
        retention_days=retention_days,
        partition=partition_key(
            retention_days=retention_days, tenant_id=tenant_id, signal="logs", timestamp_unix_nano=received_unix_nano
        ),
        timestamp_unix_nano=NANOS,
        observed_timestamp_unix_nano=received_unix_nano,
        service="checkout",
        environment="production",
        severity_number=17,
        severity_text="ERROR",
        body=body,
        trace_id="",
        span_id="",
        scope_name="",
        scope_version="",
        attributes={},
        resource={},
    )


@pytest.fixture
def counter(table: Table) -> DynamoUsageCounter:
    """Provide the shared usage counter over the mocked usage table.

    Args:
        table: The mocked main table, created beside the usage table.

    Returns:
        The counter.
    """
    del table
    return DynamoUsageCounter(
        usage_repository(get_settings()), SPANWAKE_METERS, clock=lambda: NOW, total_cache_seconds=0
    )


def _metered(sink: InMemoryRecordSink, counter: BatchSink, signals: SignalCounter | None = None) -> MeteredRecordSink:
    """Wrap a sink with metering and claims on the mocked main table.

    Args:
        sink: The sink rows are written to.
        counter: The usage counter.
        signals: The counter by signal, or None for the one on the mocked main table.

    Returns:
        The metered sink.
    """
    repo = repository(get_settings())
    return MeteredRecordSink(sink, counter, BatchClaims(repo), signals or DynamoSignalUsage(repo))


def _signals_today(org_id: str = ORG_ID) -> dict[UsageSignal, SignalCount]:
    """Total an org's counts by signal for the days around the wall clock.

    Args:
        org_id: The org.

    Returns:
        The count of each signal that has one.
    """
    today = datetime.now(UTC).date()
    usage = DynamoSignalUsage(repository(get_settings()))
    days = asyncio.run(usage.daily(parse_org_id(org_id), first=today - timedelta(days=1), last=today))
    totals: dict[UsageSignal, SignalCount] = {}
    for counts in days.values():
        for signal, count in counts.items():
            totals[signal] = totals.get(signal, SignalCount()) + count
    return totals


def _day_total(counter: DynamoUsageCounter, meter: str, scope: str | None = None) -> int:
    """Read a meter's total for the hours around the wall clock, where the shared aggregator counts.

    Args:
        counter: The counter.
        meter: The meter.
        scope: The project, or None for the org.

    Returns:
        The bytes.
    """
    now = datetime.now(UTC)
    hours = asyncio.run(
        counter.hourly_totals(
            parse_org_id(ORG_ID), meter, now - timedelta(hours=2), now + timedelta(hours=2), scope=scope
        )
    )
    return sum(hours.values())


def test_accepted_rows_are_counted_for_the_org_each_project_and_their_retention_tier(
    counter: DynamoUsageCounter,
) -> None:
    """The org's meter grows by every row, each project's scope by its own, and add-ons by their tier."""
    rows = [_log("01A"), _log("01A", body="x" * 500, retention_days=90), _log("01B", retention_days=365)]
    sizes = [stored_bytes([log_line(row)]) for row in rows]

    asyncio.run(_metered(InMemoryRecordSink(), counter).write_logs(rows))

    assert _day_total(counter, INGEST_METER.name) == sum(sizes)
    assert _day_total(counter, INGEST_METER.name, scope="01A") == sizes[0] + sizes[1]
    assert _day_total(counter, INGEST_METER.name, scope="01B") == sizes[2]
    assert _day_total(counter, RETENTION_90D_METER.name) == sizes[1]
    assert _day_total(counter, RETENTION_365D_METER.name) == sizes[2]


def test_a_retried_batch_is_stored_and_counted_once(counter: DynamoUsageCounter) -> None:
    """A batch sent again, even one whose arrival moved to a later hour, is neither stored nor counted."""
    memory = InMemoryRecordSink()
    sink = _metered(memory, counter)
    later = NANOS + 3_600 * 1_000_000_000
    size = stored_bytes([log_line(_log("01A", retention_days=90))])

    asyncio.run(sink.write_logs([_log("01A", retention_days=90)]))
    asyncio.run(sink.write_logs([_log("01A", retention_days=90, received_unix_nano=later)]))

    assert len(memory.logs) == 1
    assert _day_total(counter, INGEST_METER.name) == size
    assert _day_total(counter, INGEST_METER.name, scope="01A") == size
    assert _day_total(counter, RETENTION_90D_METER.name) == size


def test_a_retry_after_a_refused_write_is_stored_and_counted_once(counter: DynamoUsageCounter) -> None:
    """A refused batch frees its claim, so the retry is stored, and the two attempts count once."""
    memory = InMemoryRecordSink()
    sink = _metered(memory, counter)
    memory.unavailable = True
    with pytest.raises(SinkUnavailableError):
        asyncio.run(sink.write_logs([_log("01A")]))
    memory.unavailable = False

    asyncio.run(sink.write_logs([_log("01A")]))

    assert len(memory.logs) == 1
    assert _day_total(counter, INGEST_METER.name) == stored_bytes([log_line(_log("01A"))])


def test_a_retry_after_an_unexpected_storage_error_is_stored_and_counted_once(
    counter: DynamoUsageCounter, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A write that breaks in a way the port does not name still frees its claim for the retry."""
    memory = InMemoryRecordSink()
    sink = _metered(memory, counter)

    async def break_once(rows: Sequence[LogRow]) -> None:
        """Fail like a row the encoder cannot serialize.

        Args:
            rows: The rows, unused.

        Raises:
            TypeError: Always.
        """
        del rows
        message = "Object is not JSON serializable"
        raise TypeError(message)

    with monkeypatch.context() as broken:
        broken.setattr(memory, "write_logs", break_once)
        with pytest.raises(TypeError):
            asyncio.run(sink.write_logs([_log("01A")]))

    asyncio.run(sink.write_logs([_log("01A")]))

    assert len(memory.logs) == 1
    assert _day_total(counter, INGEST_METER.name) == stored_bytes([log_line(_log("01A"))])


def test_different_batches_are_each_counted(counter: DynamoUsageCounter) -> None:
    """Batches that differ in one row are separate usage."""
    sink = _metered(InMemoryRecordSink(), counter)
    first, second = [_log("01A")], [_log("01A"), _log("01A", body="refund failed")]

    asyncio.run(sink.write_logs(first))
    asyncio.run(sink.write_logs(second))

    assert _day_total(counter, INGEST_METER.name) == stored_bytes([log_line(row) for row in (*first, *second)])


def test_the_measured_size_is_the_stored_size() -> None:
    """Leaving the arrival hour out of the encoding does not change its size."""
    line = log_line(_log("01A"))

    assert stored_bytes([line]) == len(encode_line(line) or b"")


def test_a_batch_that_cannot_be_counted_is_refused_and_not_stored(counter: DynamoUsageCounter) -> None:
    """A row whose tenant is not an org id cannot be metered, so it is not stored either."""
    sink = InMemoryRecordSink()

    with pytest.raises(SinkUnavailableError):
        asyncio.run(_metered(sink, counter).write_logs([_log("01A", tenant_id="not-an-org")]))

    assert sink.logs == []


def test_a_claim_blocks_repeats_until_it_lapses(table: Table) -> None:
    """An unfinished claim lapses after its lease and a stored one after its memory, not before."""
    del table
    moment = NOW
    claims = BatchClaims(repository(get_settings()), clock=lambda: moment)
    org_id = parse_org_id(ORG_ID)

    assert asyncio.run(claims.claim(org_id, "a")) == "claimed"
    assert asyncio.run(claims.claim(org_id, "a")) == "in_progress"
    moment += CLAIM_LEASE
    assert asyncio.run(claims.claim(org_id, "a")) == "claimed"
    asyncio.run(claims.mark_stored(org_id, "a"))
    moment += STORED_FOR - timedelta(seconds=1)
    assert asyncio.run(claims.claim(org_id, "a")) == "stored"
    moment += timedelta(seconds=1)
    assert asyncio.run(claims.claim(org_id, "a")) == "claimed"


class FailingSignals:
    """A counter by signal that DynamoDB refuses."""

    async def record(self, org_id: OrgId, counts: Mapping[UsageSignal, SignalCount], *, at: datetime) -> None:
        """Fail like a throttled write.

        Args:
            org_id: The org, unused.
            counts: The counts, unused.
            at: The time, unused.

        Raises:
            ClientError: Always.
        """
        del org_id, counts, at
        raise ClientError({"Error": {"Code": "ThrottlingException", "Message": "slow down"}}, "UpdateItem")


class HangingSignals:
    """A counter by signal that never answers."""

    async def record(self, org_id: OrgId, counts: Mapping[UsageSignal, SignalCount], *, at: datetime) -> None:
        """Wait forever.

        Args:
            org_id: The org, unused.
            counts: The counts, unused.
            at: The time, unused.
        """
        del org_id, counts, at
        await asyncio.Event().wait()


def test_a_stored_batch_is_counted_by_signal_under_its_own_org(counter: DynamoUsageCounter) -> None:
    """Error logs count as errors, the rest as logs, the bytes match the bill, and no other org sees them."""
    rows = [
        _log("01A"),
        replace(_log("01A", body="ok"), severity_number=9),
        replace(_log("01B", body="fine"), severity_number=9),
    ]
    error, *plain = [stored_bytes([log_line(row)]) for row in rows]
    sink = _metered(InMemoryRecordSink(), counter)

    asyncio.run(sink.write_logs(rows))
    asyncio.run(sink.write_logs([_log("01C", tenant_id=OTHER_ORG_ID)]))

    assert _signals_today() == {
        "errors": SignalCount(ingested_bytes=error, events=1),
        "logs": SignalCount(ingested_bytes=sum(plain), events=2),
    }
    assert error + sum(plain) == _day_total(counter, INGEST_METER.name)
    assert _signals_today(OTHER_ORG_ID)["errors"].events == 1


def test_a_log_naming_an_exception_counts_as_an_error() -> None:
    """The exception decides even below error severity, as it does for error groups."""
    row = replace(_log("01A"), severity_number=9)

    assert metered_sink.log_signal(row) == "logs"
    assert metered_sink.log_signal(replace(row, attributes={"exception.type": "KeyError"})) == "errors"


def test_refused_and_repeated_batches_are_not_counted_by_signal(counter: DynamoUsageCounter) -> None:
    """Only the attempt that is stored counts."""
    memory = InMemoryRecordSink()
    sink = _metered(memory, counter)
    memory.unavailable = True
    with pytest.raises(SinkUnavailableError):
        asyncio.run(sink.write_logs([_log("01A")]))
    refused = _signals_today()
    memory.unavailable = False

    asyncio.run(sink.write_logs([_log("01A")]))
    asyncio.run(sink.write_logs([_log("01A")]))

    assert refused == {}
    assert _signals_today()["errors"].events == 1


@pytest.mark.parametrize("signals", [FailingSignals(), HangingSignals()], ids=["refused", "hanging"])
def test_a_failed_count_by_signal_is_dropped_and_the_batch_kept(
    counter: DynamoUsageCounter, monkeypatch: pytest.MonkeyPatch, signals: SignalCounter
) -> None:
    """The batch is stored, billed and remembered as stored, so its repeat is still dropped."""
    monkeypatch.setattr(metered_sink, "SIGNAL_COUNT_SECONDS", 0.05)
    memory = InMemoryRecordSink()
    sink = _metered(memory, counter, signals)

    asyncio.run(sink.write_logs([_log("01A")]))
    asyncio.run(sink.write_logs([_log("01A")]))

    assert len(memory.logs) == 1
    assert _day_total(counter, INGEST_METER.name) == stored_bytes([log_line(_log("01A"))])
    assert _signals_today() == {}
