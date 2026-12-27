"""Trace search on the DuckDB engine: one row per trace, every filter and both sort orders."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Final

import pytest
from pydantic import ValidationError

from app.domains.query.compiler import Caller, compile_trace_search, to_unix_nano
from app.domains.query.filters import TimeRange, TraceSearchFilter, TraceSearchRequest
from app.domains.query.router import TraceSummary
from tests.domains.query.conftest import BASE, TENANT_A, TENANT_B, Span

if TYPE_CHECKING:
    from app.domains.query.duckdb_engine import DuckDBQueryEngine
    from app.domains.query.filters import TraceSort
    from tests.domains.query.conftest import Store

pytestmark = pytest.mark.anyio

HOUR: Final = TimeRange(start=BASE, end=BASE + timedelta(hours=1))
"""The hour every search covers."""

MILLISECOND: Final = 1_000_000
"""Nanoseconds in one millisecond."""


def _trace_id(number: int) -> str:
    """Build a distinct 32-character hex trace id.

    Args:
        number: The trace's number.

    Returns:
        The trace id.
    """
    return f"{number:032x}"


def _trace(  # noqa: PLR0913
    number: int,
    *,
    at: datetime,
    duration_ms: int = 10,
    service: str = "checkout",
    environment: str = "production",
    operation: str = "GET /pay",
    project_id: str = "project",
    children: int = 1,
    errors: int = 0,
) -> list[Span]:
    """Build a root span and its children, the first `errors` children failing.

    Args:
        number: The trace's number.
        at: When the root starts.
        duration_ms: The root's duration in milliseconds.
        service: The root's service.
        environment: The root's environment.
        operation: The root's span name.
        project_id: The owning project.
        children: How many child spans the trace has.
        errors: How many of the children have error status.

    Returns:
        The trace's spans.
    """
    trace_id = _trace_id(number)
    root = Span(
        at=at,
        span_id=f"r{number}",
        name=operation,
        trace_id=trace_id,
        duration_ns=duration_ms * MILLISECOND,
        service=service,
        environment=environment,
        project_id=project_id,
    )
    kids = [
        Span(
            at=at + timedelta(milliseconds=1),
            span_id=f"c{number}-{index}",
            name="SELECT orders",
            trace_id=trace_id,
            parent_span_id=f"r{number}",
            service="db",
            status="error" if index < errors else "ok",
            project_id=project_id,
        )
        for index in range(children)
    ]
    return [root, *kids]


async def _search(
    engine: DuckDBQueryEngine,
    caller: Caller,
    search_filter: TraceSearchFilter | None = None,
    *,
    sort: TraceSort = "newest",
    limit: int = 100,
) -> list[TraceSummary]:
    """Run a trace search over `HOUR` and read every row.

    Args:
        engine: The engine.
        caller: The caller.
        search_filter: The filter, or None for none.
        sort: The sort order.
        limit: The trace cap.

    Returns:
        The traces, validated as the API returns them.
    """
    request = TraceSearchRequest(time_range=HOUR, filter=search_filter or TraceSearchFilter(), sort=sort, limit=limit)
    execution_id = await engine.start(compile_trace_search(request, caller))
    status = await engine.poll(execution_id)
    assert status.state == "succeeded", status.error
    page = await engine.page(execution_id, token=None, size=1_000)
    return [TraceSummary.model_validate(row) for row in page.rows]


def _ids(traces: list[TraceSummary]) -> list[str]:
    """List the trace ids of a result, in order.

    Args:
        traces: The result.

    Returns:
        The trace ids.
    """
    return [trace.trace_id for trace in traces]


async def test_one_row_per_trace_describes_the_root_and_counts_its_spans(
    store: Store, engine: DuckDBQueryEngine, caller_a: Caller
) -> None:
    """A trace's row carries its root's service, operation, start and duration, and its span and error counts."""
    store.spans(TENANT_A, _trace(1, at=BASE + timedelta(minutes=5), duration_ms=40, children=3, errors=2))

    [trace] = await _search(engine, caller_a)

    assert trace == TraceSummary(
        trace_id=_trace_id(1),
        root_service="checkout",
        root_operation="GET /pay",
        start_unix_nano=to_unix_nano(BASE + timedelta(minutes=5)),
        duration_ns=40 * MILLISECOND,
        span_count=4,
        error_count=2,
    )


async def test_other_tenants_traces_and_roots_outside_the_range_are_not_found(
    store: Store, engine: DuckDBQueryEngine, caller_a: Caller
) -> None:
    """Only the caller's traces whose root started inside the range come back."""
    store.spans(TENANT_A, _trace(1, at=BASE + timedelta(minutes=5)))
    store.spans(TENANT_A, _trace(2, at=BASE + timedelta(minutes=70)), arrival=BASE + timedelta(minutes=5))
    store.spans(TENANT_B, _trace(3, at=BASE + timedelta(minutes=6)))
    orphan = Span(at=BASE + timedelta(minutes=7), span_id="o", name="x", trace_id=_trace_id(4), parent_span_id="gone")
    store.spans(TENANT_A, [orphan])

    assert _ids(await _search(engine, caller_a)) == [_trace_id(1)]


async def test_a_trace_with_two_roots_appears_once_under_its_earliest(
    store: Store, engine: DuckDBQueryEngine, caller_a: Caller
) -> None:
    """Two parentless spans in one trace give one row, described by the earlier root."""
    first, child = _trace(1, at=BASE + timedelta(minutes=5), operation="GET /first")
    second = Span(at=BASE + timedelta(minutes=6), span_id="r1b", name="GET /second", trace_id=_trace_id(1))
    store.spans(TENANT_A, [first, child, second])

    [trace] = await _search(engine, caller_a)

    assert (trace.root_operation, trace.span_count) == ("GET /first", 3)


async def test_newest_first_orders_by_root_start(store: Store, engine: DuckDBQueryEngine, caller_a: Caller) -> None:
    """The default sort puts the latest root start first."""
    store.spans(
        TENANT_A,
        [
            *_trace(1, at=BASE + timedelta(minutes=1), duration_ms=90),
            *_trace(2, at=BASE + timedelta(minutes=3), duration_ms=10),
            *_trace(3, at=BASE + timedelta(minutes=2), duration_ms=50),
        ],
    )

    assert _ids(await _search(engine, caller_a)) == [_trace_id(2), _trace_id(3), _trace_id(1)]


async def test_slowest_first_orders_by_root_duration(store: Store, engine: DuckDBQueryEngine, caller_a: Caller) -> None:
    """The slowest sort puts the longest root first, breaking ties by the newest start."""
    store.spans(
        TENANT_A,
        [
            *_trace(1, at=BASE + timedelta(minutes=1), duration_ms=90),
            *_trace(2, at=BASE + timedelta(minutes=3), duration_ms=10),
            *_trace(3, at=BASE + timedelta(minutes=2), duration_ms=50),
            *_trace(4, at=BASE + timedelta(minutes=4), duration_ms=50),
        ],
    )

    traces = await _search(engine, caller_a, sort="slowest")

    assert _ids(traces) == [_trace_id(1), _trace_id(4), _trace_id(3), _trace_id(2)]


async def test_limit_caps_the_traces_after_sorting(store: Store, engine: DuckDBQueryEngine, caller_a: Caller) -> None:
    """The limit keeps the first traces of the sort order."""
    store.spans(
        TENANT_A,
        [*_trace(1, at=BASE + timedelta(minutes=1), duration_ms=90), *_trace(2, at=BASE + timedelta(minutes=3))],
    )

    assert _ids(await _search(engine, caller_a, sort="slowest", limit=1)) == [_trace_id(1)]


@pytest.mark.parametrize(
    ("search_filter", "expected"),
    [
        pytest.param(TraceSearchFilter(services=("cart",)), [2], id="service"),
        pytest.param(TraceSearchFilter(environments=("staging",)), [3], id="environment"),
        pytest.param(TraceSearchFilter(operations=("POST /pay", "GET /cart")), [4, 2], id="operation"),
        pytest.param(TraceSearchFilter(min_duration_ns=50 * MILLISECOND), [5, 4], id="min-duration"),
        pytest.param(TraceSearchFilter(max_duration_ns=20 * MILLISECOND), [6, 3, 2, 1], id="max-duration"),
        pytest.param(
            TraceSearchFilter(min_duration_ns=20 * MILLISECOND, max_duration_ns=50 * MILLISECOND),
            [4, 3],
            id="duration-band",
        ),
        pytest.param(TraceSearchFilter(error=True), [6, 1], id="errors-only"),
        pytest.param(TraceSearchFilter(error=False), [5, 4, 3, 2], id="no-errors"),
        pytest.param(TraceSearchFilter(projects=("other",)), [5], id="project"),
        pytest.param(TraceSearchFilter(services=("checkout",), error=True), [6, 1], id="combined"),
    ],
)
async def test_each_filter_keeps_only_matching_traces(
    store: Store,
    engine: DuckDBQueryEngine,
    caller_a: Caller,
    search_filter: TraceSearchFilter,
    expected: list[int],
) -> None:
    """Root conditions match the root span; the error condition matches any error span in the trace."""
    store.spans(
        TENANT_A,
        [
            *_trace(1, at=BASE + timedelta(minutes=1), duration_ms=10, errors=1),
            *_trace(2, at=BASE + timedelta(minutes=2), duration_ms=10, service="cart", operation="GET /cart"),
            *_trace(3, at=BASE + timedelta(minutes=3), duration_ms=20, environment="staging"),
            *_trace(4, at=BASE + timedelta(minutes=4), duration_ms=50, operation="POST /pay"),
            *_trace(5, at=BASE + timedelta(minutes=5), duration_ms=90, project_id="other"),
            *_trace(6, at=BASE + timedelta(minutes=6), duration_ms=5, children=2, errors=2),
        ],
    )

    assert _ids(await _search(engine, caller_a, search_filter)) == [_trace_id(number) for number in expected]


async def test_child_spans_never_match_the_root_conditions(
    store: Store, engine: DuckDBQueryEngine, caller_a: Caller
) -> None:
    """A filter on the children's service finds no trace, since service is matched on the root."""
    store.spans(TENANT_A, _trace(1, at=BASE + timedelta(minutes=1)))

    assert await _search(engine, caller_a, TraceSearchFilter(services=("db",))) == []


def test_a_minimum_duration_above_the_maximum_is_refused() -> None:
    """An inverted duration band fails validation instead of silently matching nothing."""
    with pytest.raises(ValidationError):
        TraceSearchFilter(min_duration_ns=2, max_duration_ns=1)


def test_compiled_search_pins_both_reads_to_the_caller() -> None:
    """The root read and the count read each bind the caller's tenant, the span signal and the range."""
    compiled = compile_trace_search(TraceSearchRequest(time_range=HOUR), Caller(tenant_id=TENANT_A))

    pin = (
        TENANT_A,
        "spans",
        compiled.partitions[0].dt,
        compiled.partitions[-1].dt,
        to_unix_nano(HOUR.start),
        to_unix_nano(HOUR.end),
    )
    assert compiled.shape == "trace_search"
    assert compiled.parameters == (*pin, *pin, 100)
    assert compiled.sql.count("FROM spans WHERE (tenant = ? AND signal = ?") == 2
