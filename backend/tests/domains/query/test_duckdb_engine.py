"""The DuckDB engine over Parquet partitions laid out the way ingest writes them."""

from __future__ import annotations

from datetime import timedelta
from typing import TYPE_CHECKING

import pytest

from app.domains.query.compiler import (
    Caller,
    PartitionWindow,
    compile_histogram,
    compile_log_search,
    compile_trace,
    to_unix_nano,
)
from app.domains.query.filters import (
    AttributeFilter,
    HistogramRequest,
    LogFilter,
    LogSearchRequest,
    TimeRange,
    TraceRequest,
)
from app.domains.query.ports import InvalidPageTokenError, UnknownExecutionError
from tests.domains.query.conftest import BASE, TENANT_A, TENANT_B, TRACE_ID, Log, Span

if TYPE_CHECKING:
    from app.domains.query.compiler import CompiledQuery
    from app.domains.query.duckdb_engine import DuckDBQueryEngine
    from app.domains.query.ports import ResultPage
    from tests.domains.query.conftest import Store

pytestmark = pytest.mark.anyio

HOUR = TimeRange(start=BASE, end=BASE + timedelta(hours=1))


async def _run(engine: DuckDBQueryEngine, query: CompiledQuery, *, size: int = 100) -> ResultPage:
    """Run a query to completion and read its first page.

    Args:
        engine: The engine.
        query: The compiled query.
        size: The page size.

    Returns:
        The first page.
    """
    execution_id = await engine.start(query)
    status = await engine.poll(execution_id)
    assert status.state == "succeeded", status.error
    return await engine.page(execution_id, token=None, size=size)


async def test_log_search_never_returns_another_tenants_rows(
    store: Store, engine: DuckDBQueryEngine, caller_a: Caller
) -> None:
    """Rows in another tenant's partition for the same hour stay invisible."""
    store.logs(TENANT_A, [Log(at=BASE + timedelta(minutes=5), body="mine")])
    store.logs(TENANT_B, [Log(at=BASE + timedelta(minutes=6), body="theirs")])

    page = await _run(engine, compile_log_search(LogSearchRequest(time_range=HOUR), caller_a))

    assert [row["body"] for row in page.rows] == ["mine"]


async def test_log_search_filters_orders_newest_first_and_reads_maps(
    store: Store, engine: DuckDBQueryEngine, caller_a: Caller
) -> None:
    """Filters narrow the rows, newest comes first, and map columns come back as dictionaries."""
    store.logs(
        TENANT_A,
        [
            Log(
                at=BASE + timedelta(minutes=1),
                body="Payment timed out",
                severity_number=17,
                severity_text="ERROR",
                attributes={"http.route": "/pay"},
            ),
            Log(
                at=BASE + timedelta(minutes=2),
                body="payment TIMED OUT again",
                severity_number=18,
                severity_text="ERROR",
                attributes={"http.route": "/pay"},
            ),
            Log(at=BASE + timedelta(minutes=3), body="timed out", severity_number=9, attributes={"http.route": "/pay"}),
            Log(at=BASE + timedelta(minutes=4), body="timed out", severity_number=17, attributes={"http.route": "/"}),
            Log(
                at=BASE + timedelta(minutes=5),
                body="timed out",
                severity_number=17,
                service="cart",
                attributes={"http.route": "/pay"},
            ),
        ],
    )
    log_filter = LogFilter(
        services=("checkout",),
        severities=("ERROR",),
        attributes=(AttributeFilter(key="http.route", value="/pay"),),
        text="Timed Out",
    )

    page = await _run(engine, compile_log_search(LogSearchRequest(time_range=HOUR, filter=log_filter), caller_a))

    assert [row["body"] for row in page.rows] == ["payment TIMED OUT again", "Payment timed out"]
    assert page.rows[0]["attributes"] == {"http.route": "/pay"}
    assert page.rows[0]["timestamp_unix_nano"] == to_unix_nano(BASE + timedelta(minutes=2))


async def test_events_outside_the_range_are_excluded_even_in_a_scanned_partition(
    store: Store, engine: DuckDBQueryEngine, caller_a: Caller
) -> None:
    """The partition window widens what is read, but the event-time bounds still apply."""
    store.logs(
        TENANT_A,
        [
            Log(at=BASE - timedelta(minutes=1), body="before"),
            Log(at=BASE + timedelta(minutes=30), body="inside"),
            Log(at=BASE + timedelta(hours=1), body="at the exclusive end"),
        ],
        arrival=BASE,
    )

    page = await _run(engine, compile_log_search(LogSearchRequest(time_range=HOUR), caller_a))

    assert [row["body"] for row in page.rows] == ["inside"]


async def test_late_arrivals_inside_the_window_are_found(
    store: Store, engine: DuckDBQueryEngine, caller_a: Caller
) -> None:
    """An event that arrived in the next hour's partition is still found."""
    store.logs(
        TENANT_A, [Log(at=BASE + timedelta(minutes=59), body="late")], arrival=BASE + timedelta(hours=1, minutes=20)
    )

    page = await _run(engine, compile_log_search(LogSearchRequest(time_range=HOUR), caller_a))

    assert [row["body"] for row in page.rows] == ["late"]


async def test_arrivals_outside_the_window_are_not_read(
    store: Store, engine: DuckDBQueryEngine, caller_a: Caller
) -> None:
    """With no window, a partition outside the range is never listed, so its rows cannot appear."""
    store.logs(
        TENANT_A, [Log(at=BASE + timedelta(minutes=59), body="late")], arrival=BASE + timedelta(hours=1, minutes=20)
    )
    narrow = PartitionWindow(clock_skew=timedelta(0), arrival_delay=timedelta(0))

    page = await _run(engine, compile_log_search(LogSearchRequest(time_range=HOUR), caller_a, window=narrow))

    assert page.rows == ()


async def test_trace_lookup_returns_only_the_callers_spans_in_order(
    store: Store, engine: DuckDBQueryEngine, caller_a: Caller
) -> None:
    """Both tenants have spans under one trace id; the caller sees only its own, oldest first."""
    store.spans(
        TENANT_A,
        [
            Span(at=BASE + timedelta(seconds=2), span_id="b" * 16, name="db", parent_span_id="a" * 16),
            Span(at=BASE + timedelta(seconds=1), span_id="a" * 16, name="checkout"),
            Span(at=BASE + timedelta(seconds=3), span_id="c" * 16, name="other", trace_id="1" * 32),
        ],
    )
    store.spans(TENANT_B, [Span(at=BASE + timedelta(seconds=1), span_id="d" * 16, name="foreign")])

    request = TraceRequest(trace_id=TRACE_ID, time_range=HOUR)
    page = await _run(engine, compile_trace(request, caller_a, now=BASE))

    assert [row["name"] for row in page.rows] == ["checkout", "db"]
    assert page.rows[1]["parent_span_id"] == "a" * 16


async def test_histogram_counts_per_bucket(store: Store, engine: DuckDBQueryEngine, caller_a: Caller) -> None:
    """Rows are counted into buckets floored to the bucket width."""
    store.logs(
        TENANT_A,
        [
            Log(at=BASE + timedelta(minutes=1), body="a"),
            Log(at=BASE + timedelta(minutes=4), body="b"),
            Log(at=BASE + timedelta(minutes=12), body="c"),
        ],
    )
    store.logs(TENANT_B, [Log(at=BASE + timedelta(minutes=2), body="d")])

    request = HistogramRequest(time_range=HOUR, bucket="5m")
    page = await _run(engine, compile_histogram(request, caller_a))

    assert page.rows == (
        {"bucket_start_unix_nano": to_unix_nano(BASE), "count": 2},
        {"bucket_start_unix_nano": to_unix_nano(BASE + timedelta(minutes=10)), "count": 1},
    )


async def test_bytes_scanned_counts_only_the_callers_files(
    store: Store, engine: DuckDBQueryEngine, caller_a: Caller
) -> None:
    """Bytes scanned is positive with data and grows with the caller's files, not another tenant's."""
    store.logs(TENANT_A, [Log(at=BASE + timedelta(minutes=1), body="a")])
    query = compile_log_search(LogSearchRequest(time_range=HOUR), caller_a)
    first = await engine.poll(await engine.start(query))

    store.logs(TENANT_B, [Log(at=BASE + timedelta(minutes=1), body="b" * 4096)])
    unchanged = await engine.poll(await engine.start(query))

    store.logs(TENANT_A, [Log(at=BASE + timedelta(minutes=2), body="c")])
    grown = await engine.poll(await engine.start(query))

    assert first.bytes_scanned > 0
    assert unchanged.bytes_scanned == first.bytes_scanned
    assert grown.bytes_scanned > first.bytes_scanned


async def test_no_partitions_succeeds_empty_with_nothing_scanned(engine: DuckDBQueryEngine, caller_a: Caller) -> None:
    """A range with no data is an empty success, not an error."""
    execution_id = await engine.start(compile_log_search(LogSearchRequest(time_range=HOUR), caller_a))

    status = await engine.poll(execution_id)
    page = await engine.page(execution_id, token=None, size=10)

    assert (status.state, status.bytes_scanned, page.rows, page.next_token) == ("succeeded", 0, (), None)


async def test_pages_walk_every_row_once(store: Store, engine: DuckDBQueryEngine, caller_a: Caller) -> None:
    """Following next tokens visits every row exactly once and ends with no token."""
    store.logs(TENANT_A, [Log(at=BASE + timedelta(minutes=minute), body=str(minute)) for minute in range(5)])
    execution_id = await engine.start(compile_log_search(LogSearchRequest(time_range=HOUR), caller_a))
    await engine.poll(execution_id)

    bodies: list[object] = []
    token: str | None = None
    pages = 0
    while True:
        page = await engine.page(execution_id, token=token, size=2)
        bodies.extend(row["body"] for row in page.rows)
        pages += 1
        token = page.next_token
        if token is None:
            break

    assert bodies == ["4", "3", "2", "1", "0"]
    assert pages == 3


@pytest.mark.parametrize("token", ["-1", "abc", "99", "1.5", ""])
async def test_bad_page_tokens_are_refused(
    store: Store, engine: DuckDBQueryEngine, caller_a: Caller, token: str
) -> None:
    """A token that is not an offset inside the result is refused."""
    store.logs(TENANT_A, [Log(at=BASE + timedelta(minutes=1), body="a")])
    execution_id = await engine.start(compile_log_search(LogSearchRequest(time_range=HOUR), caller_a))

    with pytest.raises(InvalidPageTokenError):
        await engine.page(execution_id, token=token, size=10)


async def test_unknown_executions_are_refused(engine: DuckDBQueryEngine) -> None:
    """Polling or paging an execution the engine never started is refused."""
    with pytest.raises(UnknownExecutionError):
        await engine.poll("0" * 32)
    with pytest.raises(UnknownExecutionError):
        await engine.page("0" * 32, token=None, size=10)


async def test_engine_errors_fail_the_query_without_leaking_detail(
    store: Store, engine: DuckDBQueryEngine, caller_a: Caller
) -> None:
    """A file that is not Parquet fails the query with the generic message."""
    store.logs(TENANT_A, [Log(at=BASE + timedelta(minutes=1), body="a")])
    corrupt = next(store.root.rglob("*.parquet")).with_name("corrupt.parquet")
    corrupt.write_bytes(b"not parquet at all")

    status = await engine.poll(await engine.start(compile_log_search(LogSearchRequest(time_range=HOUR), caller_a)))

    assert status.state == "failed"
    assert status.error == "The engine could not run the query."
