"""A record sink that records each accepted batch's services, environments and operations in the catalog.

Recording runs in the ingest request once the wrapped sink has accepted the rows, so a batch the
sink refuses adds nothing. The recorder never raises: a lost catalog write is better than
refusing data already stored.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from app.domains.catalog.extraction import sightings

if TYPE_CHECKING:
    from collections.abc import Sequence

    from app.domains.catalog.recorder import CatalogRecorder
    from app.domains.ingest.ports import ClientOutcome, RecordSink
    from app.domains.ingest.rows import LogRow, SpanRow


class CatalogSink:
    """Wraps a record sink, recording the distinct values of every accepted batch in the catalog."""

    def __init__(self, sink: RecordSink, recorder: CatalogRecorder) -> None:
        """Wrap a sink.

        Args:
            sink: The sink rows are written to.
            recorder: Where catalog sightings are recorded.
        """
        self._sink = sink
        self._recorder = recorder

    async def write_logs(self, rows: Sequence[LogRow]) -> None:
        """Write log rows, then record their services and environments.

        Args:
            rows: The rows.
        """
        await self._sink.write_logs(rows)
        await self._recorder.record(sightings(rows))

    async def write_spans(self, rows: Sequence[SpanRow]) -> None:
        """Write span rows, then record their services, environments and operations.

        Args:
            rows: The rows.
        """
        await self._sink.write_spans(rows)
        await self._recorder.record(sightings(rows))

    async def record_outcomes(self, outcomes: Sequence[ClientOutcome]) -> None:
        """Pass client outcomes through, since they name no catalog values.

        Args:
            outcomes: The outcomes.
        """
        await self._sink.record_outcomes(outcomes)
