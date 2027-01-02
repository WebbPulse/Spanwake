"""The trace context source: reads a trace through the query domain, then renders it for a model.

It compiles the same tenant-pinned trace lookup the query API runs, drives it through the
query engine's start, poll and page shape, meters the scan, and validates each row as a
`SpanEntry`. A lookup it stops waiting for is left with the meter, to be settled once it finishes.
"""

from __future__ import annotations

import asyncio
import uuid
from typing import TYPE_CHECKING

from app.domains.analysis.ports import AnalysisContext, ContextUnavailableError
from app.domains.analysis.trace_context import render_trace
from app.domains.query.compiler import compile_trace
from app.domains.query.filters import TraceRequest
from app.domains.query.ports import TERMINAL_STATES, EngineUnavailableError, QueryRecord, UnknownExecutionError
from app.domains.query.router import MAX_PAGE_SIZE, SpanEntry

if TYPE_CHECKING:
    from app.domains.query.compiler import Caller, PartitionWindow
    from app.domains.query.dependencies import Clock
    from app.domains.query.ports import QueryEngine, QueryStatus, ScanMeter


class QueryTraceSource:
    """Builds trace contexts from the query engine."""

    def __init__(  # noqa: PLR0913
        self,
        *,
        engine: QueryEngine,
        meter: ScanMeter,
        window: PartitionWindow,
        clock: Clock,
        poll_attempts: int,
        poll_interval_seconds: float,
    ) -> None:
        """Hold the query ports and the polling bounds.

        Args:
            engine: The query engine.
            meter: The scan meter, charged for the lookup like any other query.
            window: The partition window.
            clock: The clock ending the default lookback.
            poll_attempts: How many polls to make before giving up.
            poll_interval_seconds: The wait between polls.
        """
        self._engine = engine
        self._meter = meter
        self._window = window
        self._clock = clock
        self._poll_attempts = poll_attempts
        self._poll_interval = poll_interval_seconds

    async def _wait(self, execution_id: str) -> QueryStatus:
        """Poll an execution until it finishes or the attempts run out.

        Args:
            execution_id: The engine's execution id.

        Returns:
            The terminal status.

        Raises:
            ContextUnavailableError: When it does not finish in time.
        """
        for attempt in range(self._poll_attempts):
            current = await self._engine.poll(execution_id)
            if current.state in TERMINAL_STATES:
                return current
            if attempt + 1 < self._poll_attempts:
                await asyncio.sleep(self._poll_interval)
        msg = "The trace lookup did not finish in time."
        raise ContextUnavailableError(msg)

    async def _spans(self, execution_id: str) -> list[SpanEntry]:
        """Read every page of a succeeded lookup.

        Args:
            execution_id: The engine's execution id.

        Returns:
            The spans, oldest first.
        """
        spans: list[SpanEntry] = []
        token: str | None = None
        while True:
            page = await self._engine.page(execution_id, token=token, size=MAX_PAGE_SIZE)
            spans.extend(SpanEntry.model_validate(row) for row in page.rows)
            token = page.next_token
            if token is None:
                return spans

    async def build(self, *, caller: Caller, subject_id: str, token_budget: int) -> AnalysisContext | None:
        """Read a trace and render it within a token budget.

        Args:
            caller: The tenant the trace is read for.
            subject_id: The trace id.
            token_budget: The most tokens the context may take.

        Returns:
            The context, or None when the tenant has no spans under that trace id.

        Raises:
            ContextUnavailableError: When the engine is unavailable, loses the lookup, or the lookup fails.
        """
        compiled = compile_trace(
            TraceRequest(trace_id=subject_id),
            caller,
            now=self._clock(),
            dialect=self._engine.dialect,
            window=self._window,
        )
        try:
            execution_id = await self._engine.start(compiled)
            query_id = uuid.uuid4().hex
            await self._meter.expect(
                QueryRecord(
                    query_id=query_id, tenant_id=caller.tenant_id, shape=compiled.shape, execution_id=execution_id
                )
            )
            current = await self._wait(execution_id)
            await self._meter.record(
                tenant_id=caller.tenant_id,
                query_id=query_id,
                shape=compiled.shape,
                bytes_scanned=current.bytes_scanned,
            )
            if current.state != "succeeded":
                msg = f"The trace lookup {current.state}."
                raise ContextUnavailableError(msg)
            spans = await self._spans(execution_id)
        except (EngineUnavailableError, UnknownExecutionError) as error:
            msg = "The query engine is unavailable."
            raise ContextUnavailableError(msg) from error
        if not spans:
            return None
        rendered = render_trace(subject_id, spans, token_budget=token_budget)
        return AnalysisContext(kind="trace", subject_id=subject_id, text=rendered.text, truncated=rendered.truncated)
