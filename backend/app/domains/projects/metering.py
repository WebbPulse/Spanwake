"""A record sink that counts the bytes each project ingests, for the daily quotas.

The count is the size of each row as it is stored, measured after the wrapped sink accepted
it, so a refused write is never counted. A counter that cannot be written is logged and
skipped: losing a few bytes of quota accounting is better than refusing data already stored.
"""

from __future__ import annotations

import time
from collections import Counter
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Final

from botocore.exceptions import BotoCoreError, ClientError
from webbpulse.dynamodb import DynamoError
from webbpulse.logging import get_logger

from app.domains.ingest.firehose import encode_line, log_line, span_line

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Sequence

    from app.domains.ingest.firehose import FirehoseLine
    from app.domains.ingest.ports import ClientOutcome, RecordSink
    from app.domains.ingest.rows import LogRow, SpanRow
    from app.domains.projects.ports import UsageLedger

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
    """Wraps a record sink, adding each accepted row's size to its project's daily counters."""

    def __init__(self, sink: RecordSink, ledger: UsageLedger, clock: Callable[[], float] = time.time) -> None:
        """Wrap a sink.

        Args:
            sink: The sink rows are written to.
            ledger: Where the bytes are counted.
            clock: The time source, in Unix seconds, that picks the UTC day counted against.
        """
        self._sink = sink
        self._ledger = ledger
        self._clock = clock

    async def write_logs(self, rows: Sequence[LogRow]) -> None:
        """Write log rows, then count them.

        Args:
            rows: The rows.
        """
        await self._sink.write_logs(rows)
        await self._count((row.tenant_id, row.project_id, log_line(row)) for row in rows)

    async def write_spans(self, rows: Sequence[SpanRow]) -> None:
        """Write span rows, then count them.

        Args:
            rows: The rows.
        """
        await self._sink.write_spans(rows)
        await self._count((row.tenant_id, row.project_id, span_line(row)) for row in rows)

    async def record_outcomes(self, outcomes: Sequence[ClientOutcome]) -> None:
        """Pass client outcomes through uncounted, since they are not ingested data.

        Args:
            outcomes: The outcomes.
        """
        await self._sink.record_outcomes(outcomes)

    async def _count(self, rows: Iterable[tuple[str, str, FirehoseLine]]) -> None:
        """Add rows' stored sizes to their projects' counters for today.

        Args:
            rows: Each row's tenant, project and stored line.
        """
        totals: Counter[tuple[str, str]] = Counter()
        for tenant_id, project_id, line in rows:
            totals[tenant_id, project_id] += stored_bytes((line,))
        day = datetime.fromtimestamp(self._clock(), tz=UTC).date()
        for (tenant_id, project_id), size in totals.items():
            try:
                await self._ledger.add(tenant_id, project_id, day, size)
            except (BotoCoreError, ClientError, DynamoError):
                logger.warning(
                    "Could not count ingested bytes against the daily quota",
                    extra={"tenant_id": tenant_id, "project_id": project_id, "bytes": size},
                    exc_info=True,
                )
