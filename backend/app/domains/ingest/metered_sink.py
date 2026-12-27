"""A record sink that counts the bytes each org and project ingests, on the shared usage counter.

The count is the size of each row as it is stored, measured after the wrapped sink accepted
it, so a refused write is never counted. Each write is summed in a shared `UsageAggregator`
and flushed once: to the org's ingest meter, which is billed, to the project's scoped ingest
counter, which only the daily project quota reads, and to the retention add-on meter of the
tier the rows are stored on. A counter that cannot be written is logged and skipped: losing a
few bytes of quota accounting is better than refusing data already stored.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

from botocore.exceptions import BotoCoreError, ClientError
from webbpulse.billing.metering import MeteringError, UsageAggregator
from webbpulse.dynamodb import DynamoError, new_ulid
from webbpulse.logging import get_logger
from webbpulse.tenancy import parse_org_id

from app.domains.billing.meters import INGEST_METER, retention_meter
from app.domains.ingest.firehose import encode_line, log_line, span_line

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence

    from webbpulse.billing.metering import BatchSink

    from app.domains.ingest.firehose import FirehoseLine
    from app.domains.ingest.ports import ClientOutcome, RecordSink
    from app.domains.ingest.rows import LogRow, RetentionDays, SpanRow

type CountedRow = tuple[str, str, RetentionDays, FirehoseLine]
"""One accepted row's tenant, project, retention tier and stored line."""

logger: Final = get_logger(__name__)
"""This module's logger."""


def stored_bytes(lines: Iterable[FirehoseLine]) -> int:
    """Measure rows as they are stored, skipping any too large to be stored at all.

    The resource is copied into a plain dict first, since rows may carry it as a read-only
    mapping that the JSON encoder does not accept.

    Args:
        lines: The rows' stored lines.

    Returns:
        The total encoded size in bytes.
    """
    return sum(len(encoded) for encoded in map(encode_line, map(_plain, lines)) if encoded is not None)


def _plain(line: FirehoseLine) -> FirehoseLine:
    """Copy a line with its resource as a plain dict.

    Args:
        line: The line.

    Returns:
        The copy.
    """
    copy = line.copy()
    copy["resource"] = dict(line["resource"])
    return copy


class MeteredRecordSink:
    """Wraps a record sink, adding each accepted row's size to the shared usage counters."""

    def __init__(self, sink: RecordSink, counter: BatchSink) -> None:
        """Wrap a sink.

        Args:
            sink: The sink rows are written to.
            counter: Where each write's usage batches are counted.
        """
        self._sink = sink
        self._counter = counter

    async def write_logs(self, rows: Sequence[LogRow]) -> None:
        """Write log rows, then count them.

        Args:
            rows: The rows.
        """
        await self._sink.write_logs(rows)
        await self._count((row.tenant_id, row.project_id, row.retention_days, log_line(row)) for row in rows)

    async def write_spans(self, rows: Sequence[SpanRow]) -> None:
        """Write span rows, then count them.

        Args:
            rows: The rows.
        """
        await self._sink.write_spans(rows)
        await self._count((row.tenant_id, row.project_id, row.retention_days, span_line(row)) for row in rows)

    async def record_outcomes(self, outcomes: Sequence[ClientOutcome]) -> None:
        """Pass client outcomes through uncounted, since they are not ingested data.

        Args:
            outcomes: The outcomes.
        """
        await self._sink.record_outcomes(outcomes)

    async def _count(self, rows: Iterable[CountedRow]) -> None:
        """Add rows' stored sizes to their org's and project's counters for this hour.

        Args:
            rows: Each accepted row's tenant, project, retention tier and stored line.
        """
        aggregator = UsageAggregator(counter=self._counter, source=new_ulid())
        try:
            for tenant_id, project_id, retention_days, line in rows:
                org_id = parse_org_id(tenant_id)
                size = stored_bytes((line,))
                aggregator.add(org_id, INGEST_METER.name, size)
                aggregator.add(org_id, INGEST_METER.name, size, scope=project_id)
                add_on = retention_meter(retention_days)
                if add_on is not None:
                    aggregator.add(org_id, add_on.name, size)
            await aggregator.flush()
        except (BotoCoreError, ClientError, DynamoError, MeteringError, ValueError):
            logger.warning("Could not count ingested bytes against the usage counters", exc_info=True)
