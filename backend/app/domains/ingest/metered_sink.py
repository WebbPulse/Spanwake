"""A record sink that counts the bytes each org and project ingests, on the shared usage counter.

The count is the size of each row as it is stored, measured after the wrapped sink accepted
it, so a refused write is never counted. Each write is summed in a shared `UsageAggregator`
and flushed once: to the org's ingest meter, which is billed, to the project's scoped ingest
counter, which only the daily project quota reads, and to the retention add-on meter of the
tier the rows are stored on.

The batch id is a digest of the rows themselves, so a sender that repeats a batch whose
response it lost is counted once: the shared counter refuses an id it already holds for that
UTC hour. The arrival hour is left out of the digest, but a row the sender gave no timestamp
is stamped on arrival and so differs on every attempt. A counter that cannot be written is logged and skipped: losing a
few bytes of quota accounting is better than refusing data already stored.
"""

from __future__ import annotations

from hashlib import blake2b
from typing import TYPE_CHECKING, Final

from botocore.exceptions import BotoCoreError, ClientError
from webbpulse.billing.metering import MeteringError, UsageAggregator
from webbpulse.dynamodb import DynamoError
from webbpulse.logging import get_logger
from webbpulse.tenancy import parse_org_id

from app.domains.billing.meters import INGEST_METER, retention_meter
from app.domains.ingest.firehose import PartitionFields, encode_line, log_line, span_line

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence

    from webbpulse.billing.metering import BatchSink

    from app.domains.ingest.firehose import FirehoseLine
    from app.domains.ingest.ports import ClientOutcome, RecordSink
    from app.domains.ingest.rows import LogRow, RetentionDays, SpanRow

type CountedRow = tuple[str, str, RetentionDays, FirehoseLine]
"""One accepted row's tenant, project, retention tier and stored line."""

BATCH_DIGEST_BYTES: Final = 12
"""The size of a batch id's digest: every id is kept on the hour's counter item, so it stays short."""

logger: Final = get_logger(__name__)
"""This module's logger."""


def stored_bytes(lines: Iterable[FirehoseLine]) -> int:
    """Measure rows as they are stored, skipping any too large to be stored at all.

    Args:
        lines: The rows' stored lines.

    Returns:
        The total encoded size in bytes.
    """
    return sum(len(_encode(line)) for line in lines)


def _encode(line: FirehoseLine) -> bytes:
    """Encode a line at its stored size, the same on every attempt to send it.

    The arrival date and hour are replaced by placeholders of the same width, so the size is
    the stored one while a retry in a later hour still encodes alike. The resource is copied
    into a plain dict, since rows may carry it as a read-only mapping that the JSON encoder
    does not accept.

    Args:
        line: The line.

    Returns:
        The encoded line, empty when it is too large to be stored.
    """
    copy = line.copy()
    copy["resource"] = dict(line["resource"])
    partition = line["partition"]
    copy["partition"] = PartitionFields(
        ret=partition["ret"], tenant=partition["tenant"], signal=partition["signal"], dt="0000-00-00", hour="00"
    )
    return encode_line(copy) or b""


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
        digest = blake2b(digest_size=BATCH_DIGEST_BYTES)
        sizes: list[tuple[str, str, RetentionDays, int]] = []
        try:
            for tenant_id, project_id, retention_days, line in rows:
                encoded = _encode(line)
                digest.update(encoded)
                sizes.append((tenant_id, project_id, retention_days, len(encoded)))
            aggregator = UsageAggregator(counter=self._counter, source=digest.hexdigest())
            for tenant_id, project_id, retention_days, size in sizes:
                org_id = parse_org_id(tenant_id)
                aggregator.add(org_id, INGEST_METER.name, size)
                aggregator.add(org_id, INGEST_METER.name, size, scope=project_id)
                add_on = retention_meter(retention_days)
                if add_on is not None:
                    aggregator.add(org_id, add_on.name, size)
            await aggregator.flush()
        except (BotoCoreError, ClientError, DynamoError, MeteringError, ValueError):
            logger.warning("Could not count ingested bytes against the usage counters", exc_info=True)
