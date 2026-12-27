"""Fixtures for the analysis domain: a scripted query engine, a scripted model and a client."""

from __future__ import annotations

from contextlib import ExitStack
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Final

import pytest
from fastapi.testclient import TestClient

from app.domains.analysis.dependencies import get_analysis_cache, get_model_client, get_usage_meter
from app.domains.analysis.memory import InMemoryAnalysisCache, InMemoryUsageMeter
from app.domains.analysis.models import Confidence, EvidenceRef, Explanation, ModelId, TokenUsage
from app.domains.analysis.ports import ModelResult, ModelUnavailableError
from app.domains.analysis.settings import AnalysisSettings, get_analysis_settings
from app.domains.projects.dependencies import get_org_context
from app.domains.query.compiler import Caller
from app.domains.query.dependencies import get_clock, get_query_engine, get_scan_meter
from app.domains.query.memory import InMemoryScanMeter
from app.domains.query.ports import Cell, QueryState, QueryStatus, ResultPage, UnknownExecutionError
from app.wiring import DOMAINS, build_app
from tests.domains.query.conftest import member_of

if TYPE_CHECKING:
    from collections import deque
    from collections.abc import Callable, Iterator

    from app.domains.query.compiler import CompiledQuery, Dialect

NOW: Final = datetime(2026, 12, 9, 7, 30, tzinfo=UTC)
"""The fixed clock every test reads."""

TENANT: Final = "01JF00000000000000000000AA"
"""The tenant tests explain as."""

BEARER: Final = "token-a"
"""`TENANT`'s bearer token."""

TRACE_ID: Final = "0af7651916cd43dd8448eb211c80319c"
"""The trace tests explain."""

START: Final = 1_765_000_000_000_000_000
"""The trace's first span start, in Unix nanoseconds."""


def span(  # noqa: PLR0913
    span_id: str,
    *,
    parent: str = "",
    name: str = "op",
    service: str = "checkout",
    status: str = "ok",
    offset_ms: int = 0,
    duration_ms: int = 10,
    attributes: dict[str, str] | None = None,
) -> dict[str, Cell]:
    """Build one span row as the query engine returns it.

    Args:
        span_id: The 16-hex span id.
        parent: The parent span id, empty for a root.
        name: The operation name.
        service: The service.
        status: The status code.
        offset_ms: The start, in milliseconds after `START`.
        duration_ms: The duration in milliseconds.
        attributes: The span attributes.

    Returns:
        The row.
    """
    return {
        "timestamp_unix_nano": START + offset_ms * 1_000_000,
        "duration_ns": duration_ms * 1_000_000,
        "service": service,
        "environment": "production",
        "trace_id": TRACE_ID,
        "span_id": span_id,
        "parent_span_id": parent,
        "name": name,
        "status": status,
        "attributes": attributes or {},
        "resource": {},
    }


@dataclass
class FakeQueryEngine:
    """A query engine that answers every statement with scripted rows.

    Attributes:
        rows: The rows every lookup returns.
        states: The states successive polls report; the last one repeats.
        page_size: How many rows each page holds.
        started: Every statement started.
    """

    rows: list[dict[str, Cell]] = field(default_factory=list)
    states: list[QueryState] = field(default_factory=lambda: ["succeeded"])
    page_size: int = 1_000
    started: list[CompiledQuery] = field(default_factory=list)
    _polls: int = 0

    @property
    def dialect(self) -> Dialect:
        """The dialect statements are compiled in."""
        return "duckdb"

    async def start(self, query: CompiledQuery) -> str:
        """Record a statement.

        Args:
            query: The compiled statement.

        Returns:
            The execution id.
        """
        self.started.append(query)
        return f"exec-{len(self.started)}"

    async def poll(self, execution_id: str) -> QueryStatus:
        """Report the next scripted state.

        Args:
            execution_id: The execution id.

        Returns:
            The status.
        """
        _ = execution_id
        state = self.states[min(self._polls, len(self.states) - 1)]
        self._polls += 1
        return QueryStatus(state=state, bytes_scanned=4_096)

    async def page(self, execution_id: str, *, token: str | None, size: int) -> ResultPage:
        """Return one page of the scripted rows.

        Args:
            execution_id: The execution id.
            token: The offset of the page, as text.
            size: The requested page size, unused in favour of `page_size`.

        Returns:
            The page.

        Raises:
            UnknownExecutionError: When nothing was started.
        """
        _ = size
        if not self.started:
            raise UnknownExecutionError(execution_id)
        offset = int(token or "0")
        end = offset + self.page_size
        return ResultPage(rows=tuple(self.rows[offset:end]), next_token=str(end) if end < len(self.rows) else None)


def explanation(confidence: Confidence = "high") -> Explanation:
    """Build an explanation.

    Args:
        confidence: Its confidence.

    Returns:
        The explanation.
    """
    return Explanation(
        root_cause="The payments service timed out calling the card processor.",
        confidence=confidence,
        evidence=[EvidenceRef(ref="span:00000000000000b2", why="It failed with a timeout.")],
        suggested_fix="Raise the processor timeout and add a retry.",
    )


@dataclass(frozen=True, slots=True, kw_only=True)
class ModelRequest:
    """One call the fake model received.

    Attributes:
        model: The model asked for.
        system: The system prompt.
        context: The context text.
        max_output_tokens: The output cap.
    """

    model: ModelId
    system: str
    context: str
    max_output_tokens: int


@dataclass
class FakeModel:
    """A model client that answers with scripted confidences, per model.

    Attributes:
        confidences: The confidence each model answers with.
        fail: Whether every call fails.
        requests: Every call received.
    """

    confidences: dict[ModelId, deque[Confidence]] = field(default_factory=dict)
    fail: bool = False
    requests: list[ModelRequest] = field(default_factory=list)

    async def explain(self, *, model: ModelId, system: str, context: str, max_output_tokens: int) -> ModelResult:
        """Answer with the next scripted confidence for the model, `high` by default.

        Args:
            model: The model asked for.
            system: The system prompt.
            context: The context text.
            max_output_tokens: The output cap.

        Returns:
            The scripted result.

        Raises:
            ModelUnavailableError: When `fail` is set.
        """
        self.requests.append(
            ModelRequest(model=model, system=system, context=context, max_output_tokens=max_output_tokens)
        )
        if self.fail:
            msg = "scripted failure"
            raise ModelUnavailableError(msg)
        queue = self.confidences.get(model)
        confidence: Confidence = queue.popleft() if queue else "high"
        return ModelResult(
            model=model,
            explanation=explanation(confidence),
            usage=TokenUsage(input_tokens=1_000, output_tokens=200, cache_read_input_tokens=1_500),
        )


@pytest.fixture
def anyio_backend() -> str:
    """Run anyio-marked tests on asyncio only.

    Returns:
        The backend name.
    """
    return "asyncio"


@pytest.fixture
def caller() -> Caller:
    """Return the tenant tests explain as.

    Returns:
        The caller.
    """
    return Caller(tenant_id=TENANT)


@pytest.fixture
def engine() -> FakeQueryEngine:
    """Return a query engine holding a small failing trace.

    Returns:
        The engine.
    """
    return FakeQueryEngine(
        rows=[
            span("00000000000000a1", name="POST /checkout", duration_ms=500, status="error"),
            span(
                "00000000000000b2",
                parent="00000000000000a1",
                service="payments",
                name="charge",
                offset_ms=10,
                duration_ms=480,
                status="error",
                attributes={"exception.type": "TimeoutError", "user.email": "ada@example.com"},
            ),
        ]
    )


@pytest.fixture
def model() -> FakeModel:
    """Return a scripted model.

    Returns:
        The model.
    """
    return FakeModel()


@pytest.fixture
def meter() -> InMemoryUsageMeter:
    """Return an empty usage meter.

    Returns:
        The meter.
    """
    return InMemoryUsageMeter()


@pytest.fixture
def make_client(
    engine: FakeQueryEngine, model: FakeModel, meter: InMemoryUsageMeter
) -> Iterator[Callable[[AnalysisSettings], TestClient]]:
    """Build clients over the analysis domain with every adapter faked.

    Args:
        engine: The query engine.
        model: The model client.
        meter: The usage meter.

    Yields:
        A factory taking the analysis settings to serve with.
    """
    stack = ExitStack()

    def factory(settings: AnalysisSettings) -> TestClient:
        app = build_app([DOMAINS["analysis"]])
        cache = InMemoryAnalysisCache()
        scan_meter = InMemoryScanMeter()
        app.dependency_overrides[get_analysis_settings] = lambda: settings
        app.dependency_overrides[get_org_context] = member_of({BEARER: TENANT})
        app.dependency_overrides[get_query_engine] = lambda: engine
        app.dependency_overrides[get_scan_meter] = lambda: scan_meter
        app.dependency_overrides[get_clock] = lambda: lambda: NOW
        app.dependency_overrides[get_model_client] = lambda: model
        app.dependency_overrides[get_analysis_cache] = lambda: cache
        app.dependency_overrides[get_usage_meter] = lambda: meter
        return stack.enter_context(TestClient(app))

    with stack:
        yield factory
