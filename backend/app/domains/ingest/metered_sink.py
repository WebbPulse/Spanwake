"""A record sink that stores each batch once and counts its bytes on the shared usage counters.

A batch's id is a digest of its rows as they are stored, without the arrival hour. The sink
claims the id, counts the batch, hands it to the wrapped sink and marks it stored. A repeat of
a stored batch is accepted and dropped: neither stored nor counted again. A row the sender
gave no timestamp is stamped on arrival, so a batch holding one differs on every attempt and
is stored and counted each time.

Counting comes first and fails closed: a batch that cannot be counted, such as when the hour's
counter item is full, is refused for the sender to retry and never stored unmetered. The count
is summed in a shared `UsageAggregator` and flushed once: to the org's ingest meter, which is
billed, to the project's scoped ingest counter, which only the daily project quota reads, and
to the retention add-on meter of the tier the rows are stored on. When the wrapped sink then
refuses the rows, the count stays, and the counter ignores the retry's within that UTC hour.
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
from app.domains.ingest.ports import SinkUnavailableError

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Iterable, Sequence

    from webbpulse.billing.metering import BatchSink
    from webbpulse.tenancy import OrgId

    from app.domains.ingest.batch_claims import BatchClaims
    from app.domains.ingest.firehose import FirehoseLine
    from app.domains.ingest.ports import ClientOutcome, RecordSink
    from app.domains.ingest.rows import LogRow, RetentionDays, SpanRow

type CountedRow = tuple[str, str, RetentionDays, FirehoseLine]
"""One accepted row's tenant, project, retention tier and stored line."""

type SizedRow = tuple[str, str, RetentionDays, int]
"""One row's tenant, project, retention tier and stored size in bytes."""

BATCH_DIGEST_BYTES: Final = 12
"""The size of a batch id's digest: every id is kept on the hour's counter item, so it stays short."""

_STORE_ERRORS: Final = (BotoCoreError, ClientError, DynamoError)
"""What a claim or counter write raises when DynamoDB does not take it."""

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
    """Wraps a record sink, storing each batch once and adding its size to the usage counters."""

    def __init__(self, sink: RecordSink, counter: BatchSink, claims: BatchClaims) -> None:
        """Wrap a sink.

        Args:
            sink: The sink rows are written to.
            counter: Where each write's usage batches are counted.
            claims: Which batches are already stored.
        """
        self._sink = sink
        self._counter = counter
        self._claims = claims

    async def write_logs(self, rows: Sequence[LogRow]) -> None:
        """Count and write log rows, unless the same batch is already stored.

        Args:
            rows: The rows, all of one tenant.

        Raises:
            SinkUnavailableError: When the rows could not be counted or stored.
        """
        await self._write_once(
            ((row.tenant_id, row.project_id, row.retention_days, log_line(row)) for row in rows),
            lambda: self._sink.write_logs(rows),
        )

    async def write_spans(self, rows: Sequence[SpanRow]) -> None:
        """Count and write span rows, unless the same batch is already stored.

        Args:
            rows: The rows, all of one tenant.

        Raises:
            SinkUnavailableError: When the rows could not be counted or stored.
        """
        await self._write_once(
            ((row.tenant_id, row.project_id, row.retention_days, span_line(row)) for row in rows),
            lambda: self._sink.write_spans(rows),
        )

    async def record_outcomes(self, outcomes: Sequence[ClientOutcome]) -> None:
        """Pass client outcomes through uncounted, since they are not ingested data.

        Args:
            outcomes: The outcomes.
        """
        await self._sink.record_outcomes(outcomes)

    async def _write_once(self, rows: Iterable[CountedRow], store: Callable[[], Awaitable[None]]) -> None:
        """Claim, count and store a batch, or drop it when it is already stored.

        Args:
            rows: Each row's tenant, project, retention tier and stored line.
            store: Hands the batch to the wrapped sink.

        Raises:
            SinkUnavailableError: When another request is storing the same batch, or it could
                not be claimed, counted or stored.
        """
        digest = blake2b(digest_size=BATCH_DIGEST_BYTES)
        sizes: list[SizedRow] = []
        for tenant_id, project_id, retention_days, line in rows:
            encoded = _encode(line)
            digest.update(encoded)
            sizes.append((tenant_id, project_id, retention_days, len(encoded)))
        if not sizes:
            return
        batch_id = digest.hexdigest()
        try:
            org_id = parse_org_id(sizes[0][0])
            claim = await self._claims.claim(org_id, batch_id)
        except (*_STORE_ERRORS, ValueError) as error:
            message = "Could not claim an ingest batch"
            logger.warning(message, exc_info=True)
            raise SinkUnavailableError(message) from error
        if claim == "stored":
            return
        if claim == "in_progress":
            message = "The same ingest batch is still being stored"
            raise SinkUnavailableError(message)
        try:
            await self._count(batch_id, sizes)
            await store()
        except SinkUnavailableError:
            await self._release(org_id, batch_id)
            raise
        try:
            await self._claims.mark_stored(org_id, batch_id)
        except _STORE_ERRORS:
            logger.warning("Could not mark an ingest batch as stored", exc_info=True)

    async def _release(self, org_id: OrgId, batch_id: str) -> None:
        """Release a claim, leaving it to lapse when that fails.

        Args:
            org_id: The org that sent the batch.
            batch_id: The batch's id.
        """
        try:
            await self._claims.release(org_id, batch_id)
        except _STORE_ERRORS:
            logger.warning("Could not release an ingest batch claim", exc_info=True)

    async def _count(self, batch_id: str, sizes: Iterable[SizedRow]) -> None:
        """Add rows' stored sizes to their org's and project's counters for this hour.

        Args:
            batch_id: The batch's id, which the counter counts once an hour.
            sizes: Each row's tenant, project, retention tier and stored size.

        Raises:
            SinkUnavailableError: When the counters could not be written.
        """
        aggregator = UsageAggregator(counter=self._counter, source=batch_id)
        try:
            for tenant_id, project_id, retention_days, size in sizes:
                org_id = parse_org_id(tenant_id)
                aggregator.add(org_id, INGEST_METER.name, size)
                aggregator.add(org_id, INGEST_METER.name, size, scope=project_id)
                add_on = retention_meter(retention_days)
                if add_on is not None:
                    aggregator.add(org_id, add_on.name, size)
            await aggregator.flush()
        except (*_STORE_ERRORS, MeteringError, ValueError) as error:
            message = "Could not count ingested bytes against the usage counters"
            logger.warning(message, exc_info=True)
            raise SinkUnavailableError(message) from error
