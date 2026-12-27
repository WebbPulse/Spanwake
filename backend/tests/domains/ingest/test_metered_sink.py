"""The metered sink: accepted rows are counted on the shared usage counters, refused ones are not."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import pytest
from webbpulse.billing.metering import DynamoUsageCounter
from webbpulse.tenancy import parse_org_id

from app.db import usage_repository
from app.domains.billing.meters import INGEST_METER, RETENTION_90D_METER, RETENTION_365D_METER, SPANWAKE_METERS
from app.domains.ingest.firehose import encode_line, log_line
from app.domains.ingest.memory import InMemoryRecordSink
from app.domains.ingest.metered_sink import MeteredRecordSink, stored_bytes
from app.domains.ingest.ports import SinkUnavailableError
from app.domains.ingest.rows import LogRow, RetentionDays, partition_key
from app.settings import get_settings

if TYPE_CHECKING:
    from mypy_boto3_dynamodb.service_resource import Table

NOW = datetime(2026, 12, 9, 10, 30, tzinfo=UTC)
NANOS = int(NOW.timestamp()) * 1_000_000_000
ORG_ID = "01JF00000000000000000000AA"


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

    asyncio.run(MeteredRecordSink(InMemoryRecordSink(), counter).write_logs(rows))

    assert _day_total(counter, INGEST_METER.name) == sum(sizes)
    assert _day_total(counter, INGEST_METER.name, scope="01A") == sizes[0] + sizes[1]
    assert _day_total(counter, INGEST_METER.name, scope="01B") == sizes[2]
    assert _day_total(counter, RETENTION_90D_METER.name) == sizes[1]
    assert _day_total(counter, RETENTION_365D_METER.name) == sizes[2]


def test_a_retried_batch_is_counted_once(counter: DynamoUsageCounter) -> None:
    """A batch sent again, even one whose arrival moved to a later hour, adds nothing to any counter."""
    sink = MeteredRecordSink(InMemoryRecordSink(), counter)
    later = NANOS + 3_600 * 1_000_000_000
    size = stored_bytes([log_line(_log("01A", retention_days=90))])

    asyncio.run(sink.write_logs([_log("01A", retention_days=90)]))
    asyncio.run(sink.write_logs([_log("01A", retention_days=90, received_unix_nano=later)]))

    assert _day_total(counter, INGEST_METER.name) == size
    assert _day_total(counter, INGEST_METER.name, scope="01A") == size
    assert _day_total(counter, RETENTION_90D_METER.name) == size


def test_a_retry_after_a_refused_write_is_counted(counter: DynamoUsageCounter) -> None:
    """A refused batch leaves no trace, so the retry that is stored counts in full."""
    memory = InMemoryRecordSink()
    sink = MeteredRecordSink(memory, counter)
    memory.unavailable = True
    with pytest.raises(SinkUnavailableError):
        asyncio.run(sink.write_logs([_log("01A")]))
    memory.unavailable = False

    asyncio.run(sink.write_logs([_log("01A")]))

    assert _day_total(counter, INGEST_METER.name) == stored_bytes([log_line(_log("01A"))])


def test_different_batches_are_each_counted(counter: DynamoUsageCounter) -> None:
    """Batches that differ in one row are separate usage."""
    sink = MeteredRecordSink(InMemoryRecordSink(), counter)
    first, second = [_log("01A")], [_log("01A"), _log("01A", body="refund failed")]

    asyncio.run(sink.write_logs(first))
    asyncio.run(sink.write_logs(second))

    assert _day_total(counter, INGEST_METER.name) == stored_bytes([log_line(row) for row in (*first, *second)])


def test_the_measured_size_is_the_stored_size() -> None:
    """Leaving the arrival hour out of the encoding does not change its size."""
    line = log_line(_log("01A"))

    assert stored_bytes([line]) == len(encode_line(line) or b"")


def test_a_refused_write_is_not_counted(counter: DynamoUsageCounter) -> None:
    """When the wrapped sink refuses the rows, nothing is counted and the refusal propagates."""
    sink = InMemoryRecordSink()
    sink.unavailable = True

    with pytest.raises(SinkUnavailableError):
        asyncio.run(MeteredRecordSink(sink, counter).write_logs([_log("01A")]))

    assert _day_total(counter, INGEST_METER.name) == 0


def test_a_count_that_cannot_be_made_is_skipped_and_the_rows_stay_stored(counter: DynamoUsageCounter) -> None:
    """A row whose tenant is not an org id cannot be counted; the write still succeeds."""
    sink = InMemoryRecordSink()

    asyncio.run(MeteredRecordSink(sink, counter).write_logs([_log("01A", tenant_id="not-an-org")]))

    assert len(sink.logs) == 1
    assert _day_total(counter, INGEST_METER.name) == 0
