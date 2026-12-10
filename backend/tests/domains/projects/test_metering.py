"""The metered sink: accepted rows are counted against their project's day, refused ones are not."""

from __future__ import annotations

import asyncio
from datetime import UTC, date, datetime

import pytest
from botocore.exceptions import ClientError

from app.domains.ingest.firehose import log_line, span_line
from app.domains.ingest.memory import InMemoryRecordSink
from app.domains.ingest.ports import SinkUnavailableError
from app.domains.ingest.rows import LogRow, partition_key
from app.domains.projects.memory import InMemoryUsageLedger
from app.domains.projects.metering import MeteredRecordSink, stored_bytes
from tests.domains.ingest.test_firehose import make_span

NOW = datetime(2026, 12, 9, 10, 0, tzinfo=UTC)
DAY = NOW.date()
NANOS = int(NOW.timestamp()) * 1_000_000_000


def _log(project_id: str, body: str = "payment failed") -> LogRow:
    """Build a log row.

    Args:
        project_id: The owning project.
        body: The log body.

    Returns:
        The row.
    """
    return LogRow(
        tenant_id="01ORG",
        project_id=project_id,
        retention_days=30,
        partition=partition_key(retention_days=30, tenant_id="01ORG", signal="logs", timestamp_unix_nano=NANOS),
        timestamp_unix_nano=NANOS,
        observed_timestamp_unix_nano=NANOS,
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


class FailingLedger(InMemoryUsageLedger):
    """A ledger whose writes fail as DynamoDB throttling would."""

    async def add(self, org_id: str, project_id: str, day: date, size: int) -> None:
        """Fail.

        Args:
            org_id: The org.
            project_id: The project.
            day: The day.
            size: The bytes.

        Raises:
            ClientError: Always.
        """
        _ = (org_id, project_id, day, size)
        raise ClientError({"Error": {"Code": "ThrottlingException", "Message": "slow down"}}, "UpdateItem")


def test_accepted_logs_are_counted_per_project_at_their_stored_size() -> None:
    """Each project's counter grows by its rows' encoded size, and the org's by the sum."""
    sink = InMemoryRecordSink()
    ledger = InMemoryUsageLedger()
    metered = MeteredRecordSink(sink, ledger, clock=NOW.timestamp)
    rows = [_log("01A"), _log("01A", "x" * 500), _log("01B")]

    asyncio.run(metered.write_logs(rows))

    assert sink.logs == rows
    expected_a = stored_bytes([log_line(rows[0]), log_line(rows[1])])
    expected_b = stored_bytes([log_line(rows[2])])
    assert ledger.project_bytes["01ORG", "01A", DAY] == expected_a
    assert ledger.project_bytes["01ORG", "01B", DAY] == expected_b
    assert ledger.org_bytes["01ORG", DAY] == expected_a + expected_b
    assert expected_a > expected_b > 0


def test_accepted_spans_are_counted_and_outcomes_are_not() -> None:
    """Spans count the same way as logs; client outcomes are not ingested data."""
    sink = InMemoryRecordSink()
    ledger = InMemoryUsageLedger()
    metered = MeteredRecordSink(sink, ledger, clock=NOW.timestamp)
    span = make_span()

    asyncio.run(metered.write_spans([span]))
    asyncio.run(metered.record_outcomes([]))

    assert sink.spans == [span]
    assert ledger.org_bytes == {(span.tenant_id, DAY): stored_bytes([span_line(span)])}


def test_refused_rows_are_not_counted() -> None:
    """When the sink refuses the write, nothing is counted and the refusal propagates."""
    sink = InMemoryRecordSink()
    sink.unavailable = True
    ledger = InMemoryUsageLedger()
    metered = MeteredRecordSink(sink, ledger, clock=NOW.timestamp)

    with pytest.raises(SinkUnavailableError):
        asyncio.run(metered.write_logs([_log("01A")]))

    assert ledger.org_bytes == {}


def test_a_counter_failure_does_not_fail_the_write() -> None:
    """Rows already stored stay accepted when their counter cannot be written."""
    sink = InMemoryRecordSink()
    metered = MeteredRecordSink(sink, FailingLedger(), clock=NOW.timestamp)

    asyncio.run(metered.write_logs([_log("01A")]))

    assert len(sink.logs) == 1
