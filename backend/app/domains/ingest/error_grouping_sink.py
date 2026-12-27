"""A record sink that groups each accepted batch's errors by fingerprint into the error group store.

Grouping runs in the ingest request, once the wrapped sink has accepted the rows, so a batch
the sink refuses, and the sender retries, is never counted twice. A group write that fails is
logged and skipped: a lost count is better than refusing data already stored.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

from botocore.exceptions import BotoCoreError, ClientError
from webbpulse.dynamodb import DynamoError
from webbpulse.logging import get_logger

from app.domains.error_groups.grouping import aggregate, log_occurrences, span_occurrences

if TYPE_CHECKING:
    from collections.abc import Sequence

    from app.domains.error_groups.models import ErrorOccurrence
    from app.domains.error_groups.ports import ErrorGroupStore
    from app.domains.ingest.ports import ClientOutcome, RecordSink
    from app.domains.ingest.rows import LogRow, SpanRow

logger: Final = get_logger(__name__)
"""This module's logger."""


class ErrorGroupingSink:
    """Wraps a record sink, counting every accepted error log and failed span against its group."""

    def __init__(self, sink: RecordSink, groups: ErrorGroupStore) -> None:
        """Wrap a sink.

        Args:
            sink: The sink rows are written to.
            groups: Where error groups are kept.
        """
        self._sink = sink
        self._groups = groups

    async def write_logs(self, rows: Sequence[LogRow]) -> None:
        """Write log rows, then group the errors among them.

        Args:
            rows: The rows.
        """
        await self._sink.write_logs(rows)
        await self._group(log_occurrences(rows))

    async def write_spans(self, rows: Sequence[SpanRow]) -> None:
        """Write span rows, then group the failed ones.

        Args:
            rows: The rows.
        """
        await self._sink.write_spans(rows)
        await self._group(span_occurrences(rows))

    async def record_outcomes(self, outcomes: Sequence[ClientOutcome]) -> None:
        """Pass client outcomes through, since they carry no errors.

        Args:
            outcomes: The outcomes.
        """
        await self._sink.record_outcomes(outcomes)

    async def _group(self, occurrences: Sequence[ErrorOccurrence]) -> None:
        """Apply a batch's occurrences to their groups.

        Args:
            occurrences: The batch's occurrences.
        """
        if not occurrences:
            return
        try:
            await self._groups.record(aggregate(occurrences))
        except (BotoCoreError, ClientError, DynamoError):
            logger.warning("Could not record error groups for an ingest batch", exc_info=True)
