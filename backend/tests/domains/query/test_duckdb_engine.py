"""The DuckDB engine over Parquet partitions laid out the way ingest writes them."""

from __future__ import annotations

from datetime import timedelta
from typing import TYPE_CHECKING

import pytest
from webbpulse.http import InvalidCursor

from app.domains.ingest.rows import SpanEvent, SpanLink
from app.domains.query.compiler import (
    Caller,
    PartitionWindow,
    compile_error_counts,
    compile_histogram,
    compile_latency,
    compile_log_search,
    compile_trace,
    to_unix_nano,
)
from app.domains.query.filters import (
    AttributeFilter,
    ErrorCountsRequest,
    HistogramRequest,
    LatencyRequest,
    LogFilter,
    LogSearchRequest,
    SpanFilter,
    TimeRange,
    TraceRequest,
)
from app.domains.query.page_tokens import PageTokenCodec
from app.domains.query.ports import InvalidPageTokenError, UnknownExecutionError
from app.domains.query.router import LogEntry, SpanEntry
from tests.domains.query.conftest import BASE, PAGE_TOKEN_KEY, TENANT_A, TENANT_B, TRACE_ID, Log, Span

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


async def test_severity_filter_matches_the_stored_otel_name_whatever_the_source_called_it(
    store: Store, engine: DuckDBQueryEngine, caller_a: Caller
) -> None:
    """A WARN filter finds a record its source named `warning`, and returns the stored name."""
    store.logs(
        TENANT_A,
        [
            Log(at=BASE + timedelta(minutes=1), body="slow", severity_number=13, severity_text="warning"),
            Log(at=BASE + timedelta(minutes=2), body="fine", severity_number=9, severity_text="information"),
            Log(at=BASE + timedelta(minutes=3), body="unnumbered", severity_number=0, severity_text="notice"),
        ],
    )
    warn = LogSearchRequest(time_range=HOUR, filter=LogFilter(severities=("WARN",)))

    filtered = await _run(engine, compile_log_search(warn, caller_a))
    everything = await _run(engine, compile_log_search(LogSearchRequest(time_range=HOUR), caller_a))

    assert [(row["body"], row["severity"]) for row in filtered.rows] == [("slow", "WARN")]
    assert [row["severity"] for row in everything.rows] == ["notice", "INFO", "WARN"]


async def test_log_and_span_rows_carry_every_result_column(
    store: Store, engine: DuckDBQueryEngine, caller_a: Caller
) -> None:
    """Rows read from the stored shape fill every field the API returns, with nothing extra."""
    store.logs(TENANT_A, [Log(at=BASE + timedelta(minutes=1), body="hello")])
    store.spans(TENANT_A, [Span(at=BASE + timedelta(minutes=1), span_id="a" * 16, name="checkout")])

    logs = await _run(engine, compile_log_search(LogSearchRequest(time_range=HOUR), caller_a))
    spans = await _run(engine, compile_trace(TraceRequest(trace_id=TRACE_ID, time_range=HOUR), caller_a, now=BASE))

    assert set(logs.rows[0]) == set(LogEntry.model_fields)
    assert set(spans.rows[0]) == set(SpanEntry.model_fields)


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


async def test_histogram_grouped_by_severity_counts_each_severity(
    store: Store, engine: DuckDBQueryEngine, caller_a: Caller
) -> None:
    """A severity-grouped histogram counts each severity per bucket and never another tenant's rows."""
    store.logs(
        TENANT_A,
        [
            Log(at=BASE + timedelta(minutes=1), body="a", severity_number=17),
            Log(at=BASE + timedelta(minutes=2), body="b", severity_number=9),
            Log(at=BASE + timedelta(minutes=3), body="c", severity_number=17),
            Log(at=BASE + timedelta(minutes=12), body="d", severity_number=13),
        ],
    )
    store.logs(
        TENANT_B,
        [
            Log(at=BASE + timedelta(minutes=2), body="e", severity_number=17),
            Log(at=BASE + timedelta(minutes=4), body="f", severity_number=5),
        ],
    )

    request = HistogramRequest(time_range=HOUR, bucket="5m", group_by="severity")
    page = await _run(engine, compile_histogram(request, caller_a))

    assert page.rows == (
        {"bucket_start_unix_nano": to_unix_nano(BASE), "severity": "ERROR", "count": 2},
        {"bucket_start_unix_nano": to_unix_nano(BASE), "severity": "INFO", "count": 1},
        {"bucket_start_unix_nano": to_unix_nano(BASE + timedelta(minutes=10)), "severity": "WARN", "count": 1},
    )


async def test_error_counts_per_service_are_exact_and_tenant_scoped(
    store: Store, engine: DuckDBQueryEngine, caller_a: Caller
) -> None:
    """Error and total span counts per service, most errors first, ignoring other tenants and out-of-range spans."""
    store.spans(
        TENANT_A,
        [
            Span(at=BASE + timedelta(minutes=1), span_id="a1", name="GET /pay", status="error"),
            Span(at=BASE + timedelta(minutes=2), span_id="a2", name="GET /pay", status="error"),
            Span(at=BASE + timedelta(minutes=3), span_id="a3", name="POST /pay", status="error"),
            Span(at=BASE + timedelta(minutes=4), span_id="a4", name="GET /pay", status="ok"),
            Span(at=BASE + timedelta(minutes=5), span_id="a5", name="GET /cart", service="cart", status="ok"),
            Span(at=BASE + timedelta(minutes=6), span_id="a6", name="GET /cart", service="cart", status="unset"),
            Span(at=BASE + timedelta(minutes=70), span_id="a7", name="GET /cart", service="cart", status="error"),
        ],
    )
    store.spans(
        TENANT_B,
        [Span(at=BASE + timedelta(minutes=m), span_id=f"b{m}", name="GET /pay", status="error") for m in range(10)],
    )

    page = await _run(engine, compile_error_counts(ErrorCountsRequest(time_range=HOUR), caller_a))

    assert page.rows == (
        {"service": "checkout", "error_count": 3, "span_count": 4},
        {"service": "cart", "error_count": 0, "span_count": 2},
    )


async def test_error_counts_apply_the_span_filter(store: Store, engine: DuckDBQueryEngine, caller_a: Caller) -> None:
    """Only spans matching every filter condition are counted."""
    store.spans(
        TENANT_A,
        [
            Span(at=BASE + timedelta(minutes=1), span_id="a1", name="GET /pay", status="error"),
            Span(at=BASE + timedelta(minutes=2), span_id="a2", name="POST /pay", status="error"),
            Span(at=BASE + timedelta(minutes=3), span_id="a3", name="GET /cart", service="cart", status="error"),
        ],
    )
    request = ErrorCountsRequest(time_range=HOUR, filter=SpanFilter(operations=("GET /pay", "GET /cart")))

    page = await _run(engine, compile_error_counts(request, caller_a))

    assert page.rows == (
        {"service": "cart", "error_count": 1, "span_count": 1},
        {"service": "checkout", "error_count": 1, "span_count": 1},
    )


async def test_latency_percentiles_per_operation_match_known_answers(
    store: Store, engine: DuckDBQueryEngine, caller_a: Caller
) -> None:
    """Uniform operations answer exactly; a 1..100 ms spread lands within 1 ms of the true quantiles."""
    millisecond = 1_000_000
    store.spans(
        TENANT_A,
        [
            *(
                Span(
                    at=BASE + timedelta(seconds=index),
                    span_id=f"p{index}",
                    name="POST /pay",
                    duration_ns=index * millisecond,
                )
                for index in range(1, 101)
            ),
            *(
                Span(
                    at=BASE + timedelta(minutes=10, seconds=index),
                    span_id=f"c{index}",
                    name="GET /cart",
                    service="cart",
                    duration_ns=2 * millisecond,
                )
                for index in range(5)
            ),
            Span(at=BASE + timedelta(minutes=20), span_id="h1", name="GET /health", duration_ns=300_000),
        ],
    )
    store.spans(
        TENANT_B,
        [Span(at=BASE + timedelta(minutes=1), span_id="b1", name="GET /cart", service="cart", duration_ns=10**12)],
    )

    page = await _run(engine, compile_latency(LatencyRequest(time_range=HOUR), caller_a))

    assert [(row["service"], row["operation"], row["span_count"]) for row in page.rows] == [
        ("checkout", "POST /pay", 100),
        ("cart", "GET /cart", 5),
        ("checkout", "GET /health", 1),
    ]
    spread, uniform, single = page.rows
    for column, expected in (("p50_ns", 50.5), ("p95_ns", 95.5), ("p99_ns", 99.5)):
        value = spread[column]
        assert isinstance(value, int)
        assert abs(value - expected * millisecond) <= millisecond
    assert (uniform["p50_ns"], uniform["p95_ns"], uniform["p99_ns"]) == (2 * millisecond,) * 3
    assert (single["p50_ns"], single["p95_ns"], single["p99_ns"]) == (300_000,) * 3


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


async def test_page_tokens_are_not_raw_offsets(store: Store, engine: DuckDBQueryEngine, caller_a: Caller) -> None:
    """The next token is signed, not the bare offset of the next row."""
    store.logs(TENANT_A, [Log(at=BASE + timedelta(minutes=minute), body=str(minute)) for minute in range(3)])
    execution_id = await engine.start(compile_log_search(LogSearchRequest(time_range=HOUR), caller_a))

    page = await engine.page(execution_id, token=None, size=2)

    assert page.next_token is not None
    assert not page.next_token.isdigit()


@pytest.mark.parametrize("token", ["-1", "abc", "99", "1.5", ""])
async def test_unsigned_page_tokens_are_refused(
    store: Store, engine: DuckDBQueryEngine, caller_a: Caller, token: str
) -> None:
    """A token the engine did not sign, including a bare offset, is refused."""
    store.logs(TENANT_A, [Log(at=BASE + timedelta(minutes=1), body="a")])
    execution_id = await engine.start(compile_log_search(LogSearchRequest(time_range=HOUR), caller_a))

    with pytest.raises(InvalidCursor):
        await engine.page(execution_id, token=token, size=10)


async def test_tampered_page_tokens_are_refused(store: Store, engine: DuckDBQueryEngine, caller_a: Caller) -> None:
    """Changing one character of an issued token makes it invalid."""
    store.logs(TENANT_A, [Log(at=BASE + timedelta(minutes=minute), body=str(minute)) for minute in range(3)])
    execution_id = await engine.start(compile_log_search(LogSearchRequest(time_range=HOUR), caller_a))
    token = (await engine.page(execution_id, token=None, size=1)).next_token
    assert token is not None

    tampered = token[:4] + ("A" if token[4] != "A" else "B") + token[5:]

    with pytest.raises(InvalidCursor):
        await engine.page(execution_id, token=tampered, size=1)


async def test_page_tokens_from_another_execution_are_refused(
    store: Store, engine: DuckDBQueryEngine, caller_a: Caller
) -> None:
    """A token issued for one execution does not page another, even of the same statement."""
    store.logs(TENANT_A, [Log(at=BASE + timedelta(minutes=minute), body=str(minute)) for minute in range(3)])
    query = compile_log_search(LogSearchRequest(time_range=HOUR), caller_a)
    first = await engine.start(query)
    second = await engine.start(query)
    token = (await engine.page(first, token=None, size=1)).next_token
    assert token is not None

    with pytest.raises(InvalidCursor):
        await engine.page(second, token=token, size=1)


async def test_page_tokens_signed_under_another_key_are_refused(
    store: Store, engine: DuckDBQueryEngine, caller_a: Caller
) -> None:
    """A well-formed token for the right execution but signed under another key is refused."""
    store.logs(TENANT_A, [Log(at=BASE + timedelta(minutes=1), body="a")])
    execution_id = await engine.start(compile_log_search(LogSearchRequest(time_range=HOUR), caller_a))

    forged = PageTokenCodec(PAGE_TOKEN_KEY + "-other").encode(execution_id, 0)

    with pytest.raises(InvalidCursor):
        await engine.page(execution_id, token=forged, size=10)


async def test_signed_offsets_past_the_rows_are_refused(
    store: Store, engine: DuckDBQueryEngine, caller_a: Caller
) -> None:
    """A correctly signed token pointing past the last row is refused."""
    store.logs(TENANT_A, [Log(at=BASE + timedelta(minutes=1), body="a")])
    execution_id = await engine.start(compile_log_search(LogSearchRequest(time_range=HOUR), caller_a))

    past = PageTokenCodec(PAGE_TOKEN_KEY).encode(execution_id, 99)

    with pytest.raises(InvalidPageTokenError):
        await engine.page(execution_id, token=past, size=10)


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


async def test_log_search_narrows_to_the_requested_projects(
    store: Store, engine: DuckDBQueryEngine, caller_a: Caller
) -> None:
    """A project filter keeps only that project's rows within the tenant, and each row names its project."""
    store.logs(
        TENANT_A,
        [
            Log(at=BASE + timedelta(minutes=1), body="web", project_id="web"),
            Log(at=BASE + timedelta(minutes=2), body="api", project_id="api"),
        ],
    )
    request = LogSearchRequest(time_range=HOUR, filter=LogFilter(projects=("web",)))

    page = await _run(engine, compile_log_search(request, caller_a))

    assert [(row["project_id"], row["body"]) for row in page.rows] == [("web", "web")]
    assert LogEntry.model_validate(page.rows[0]).scope_name == ""


async def test_span_aggregates_narrow_to_the_requested_projects(
    store: Store, engine: DuckDBQueryEngine, caller_a: Caller
) -> None:
    """Error counts filtered to a project count only that project's spans."""
    store.spans(
        TENANT_A,
        [
            Span(at=BASE + timedelta(minutes=1), span_id="a" * 16, name="GET /", project_id="web", status="error"),
            Span(at=BASE + timedelta(minutes=2), span_id="b" * 16, name="GET /", project_id="api", status="error"),
            Span(at=BASE + timedelta(minutes=3), span_id="c" * 16, name="GET /", project_id="api"),
        ],
    )
    request = ErrorCountsRequest(time_range=HOUR, filter=SpanFilter(projects=("api",)))

    page = await _run(engine, compile_error_counts(request, caller_a))

    assert [(row["error_count"], row["span_count"]) for row in page.rows] == [(1, 2)]


async def test_trace_returns_kind_status_message_events_and_links(
    store: Store, engine: DuckDBQueryEngine, caller_a: Caller
) -> None:
    """A stored span reads back with its kind, status message, trace state, scope, events and links intact."""
    event = SpanEvent(
        timestamp_unix_nano=to_unix_nano(BASE + timedelta(minutes=5)),
        name="exception",
        attributes={"exception.type": "Timeout"},
    )
    link = SpanLink(trace_id="1" * 32, span_id="2" * 16, trace_state="rojo=1", attributes={"link.kind": "retry"})
    store.spans(
        TENANT_A,
        [
            Span(
                at=BASE + timedelta(minutes=5),
                span_id="d" * 16,
                name="POST /pay",
                kind="client",
                status="error",
                status_message="deadline exceeded",
                trace_state="congo=t61",
                events=(event,),
                links=(link,),
            )
        ],
    )

    page = await _run(engine, compile_trace(TraceRequest(trace_id=TRACE_ID, time_range=HOUR), caller_a, now=BASE))
    span = SpanEntry.model_validate(page.rows[0])

    assert (span.project_id, span.kind, span.status_message, span.trace_state) == (
        "project",
        "client",
        "deadline exceeded",
        "congo=t61",
    )
    assert (span.scope_name, span.scope_version) == ("checkout.http", "1.4.0")
    assert [(item.timestamp_unix_nano, item.name, item.attributes) for item in span.events] == [
        (event.timestamp_unix_nano, "exception", {"exception.type": "Timeout"})
    ]
    assert [(item.trace_id, item.span_id, item.trace_state, item.attributes) for item in span.links] == [
        (link.trace_id, link.span_id, "rojo=1", {"link.kind": "retry"})
    ]


async def test_partitions_stored_before_the_new_columns_stay_readable(
    store: Store, engine: DuckDBQueryEngine, caller_a: Caller
) -> None:
    """Files with only the original 14 columns read back with the new columns empty, alone or beside new files."""
    store.logs(TENANT_A, [Log(at=BASE + timedelta(minutes=1), body="old")], legacy=True)
    store.spans(TENANT_A, [Span(at=BASE + timedelta(minutes=1), span_id="e" * 16, name="old")], legacy=True)

    logs = await _run(engine, compile_log_search(LogSearchRequest(time_range=HOUR), caller_a))
    spans = await _run(engine, compile_trace(TraceRequest(trace_id=TRACE_ID, time_range=HOUR), caller_a, now=BASE))

    assert [(row["body"], row["project_id"], row["scope_name"]) for row in logs.rows] == [("old", "", "")]
    old_span = SpanEntry.model_validate(spans.rows[0])
    assert (old_span.project_id, old_span.kind, old_span.events, old_span.links) == ("", "unspecified", [], [])

    store.logs(TENANT_A, [Log(at=BASE + timedelta(minutes=2), body="new")])
    mixed = await _run(engine, compile_log_search(LogSearchRequest(time_range=HOUR), caller_a))

    assert [(row["body"], row["project_id"]) for row in mixed.rows] == [("new", "project"), ("old", "")]
