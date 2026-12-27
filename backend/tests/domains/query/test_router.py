"""The query API: authentication, the start, status and results flow, ownership, metering and refusals."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import TYPE_CHECKING

import pytest
from fastapi import status
from fastapi.testclient import TestClient
from pydantic import TypeAdapter

from app.domains.query.compiler import to_unix_nano
from app.domains.query.dependencies import get_caller_resolver
from app.domains.query.memory import InMemoryCallerResolver
from app.domains.query.router import (
    AnyResults,
    ErrorCountResults,
    LatencyResults,
    LogSearchResults,
    QueryResults,
    TraceResults,
    TraceSearchResults,
)
from app.wiring import DOMAINS, build_app
from tests.domains.query.conftest import BASE, BEARER_A, BEARER_B, TENANT_A, TENANT_B, TRACE_ID, Log, Span

if TYPE_CHECKING:
    from collections.abc import Iterator

    from app.domains.query.compiler import Caller
    from app.domains.query.memory import InMemoryScanMeter
    from tests.domains.query.conftest import Store

RESULTS: TypeAdapter[AnyResults] = TypeAdapter(QueryResults)

AUTH_A = {"Authorization": f"Bearer {BEARER_A}"}
AUTH_B = {"Authorization": f"Bearer {BEARER_B}"}


def _iso(moment: datetime) -> str:
    """Format a moment for a request body.

    Args:
        moment: The moment.

    Returns:
        Its ISO 8601 form.
    """
    return moment.isoformat()


HOUR = {"start": _iso(BASE), "end": _iso(BASE + timedelta(hours=1))}


def _start(client: TestClient, path: str, body: dict[str, object], headers: dict[str, str] = AUTH_A) -> str:
    """Start a query and return its id.

    Args:
        client: The test client.
        path: The start route under /v1/query.
        body: The request body.
        headers: The request headers.

    Returns:
        The query id.
    """
    response = client.post(f"/v1/query/{path}", json=body, headers=headers)
    assert response.status_code == status.HTTP_202_ACCEPTED, response.text
    accepted = response.json()
    assert accepted["state"] == "queued"
    return str(accepted["query_id"])


def _results_status(client: TestClient, query_id: str, headers: dict[str, str] = AUTH_A, **params: str | int) -> int:
    """Request one page of a query's results and return only the status code.

    Args:
        client: The test client.
        query_id: The query id.
        headers: The request headers.
        **params: Query string parameters.

    Returns:
        The HTTP status code.
    """
    return client.get(f"/v1/query/{query_id}/results", headers=headers, params=params).status_code


def _page(client: TestClient, query_id: str, **params: str | int) -> AnyResults:
    """Fetch one page of `TENANT_A`'s results and parse it with the API's own models.

    Args:
        client: The test client.
        query_id: The query id.
        **params: Query string parameters.

    Returns:
        The parsed page.
    """
    response = client.get(f"/v1/query/{query_id}/results", headers=AUTH_A, params=params)
    assert response.status_code == status.HTTP_200_OK, response.text
    return RESULTS.validate_json(response.content)


@pytest.mark.parametrize(
    "headers",
    [{}, {"Authorization": "Bearer nobody"}, {"Authorization": BEARER_A}, {"Authorization": "Basic dG9rZW4tYQ=="}],
)
def test_unauthenticated_requests_are_refused(query_client: TestClient, headers: dict[str, str]) -> None:
    """A missing, unknown or non-bearer credential gets 401 with a bearer challenge."""
    response = query_client.post("/v1/query/logs", json={"time_range": HOUR}, headers=headers)

    assert response.status_code == status.HTTP_401_UNAUTHORIZED
    assert response.headers["www-authenticate"] == "Bearer"


def test_status_and_results_need_authentication(query_client: TestClient) -> None:
    """Reading a query's status or results without a credential gets 401 before any lookup."""
    query_id = _start(query_client, "logs", {"time_range": HOUR})

    assert query_client.get(f"/v1/query/{query_id}").status_code == status.HTTP_401_UNAUTHORIZED
    assert _results_status(query_client, query_id, headers={}) == status.HTTP_401_UNAUTHORIZED


def test_log_search_flow_returns_only_the_callers_logs(
    query_client: TestClient, store: Store, meter: InMemoryScanMeter
) -> None:
    """Start, poll and read a search; another tenant's rows never appear and the scan is metered."""
    store.logs(
        TENANT_A,
        [
            Log(
                at=BASE + timedelta(minutes=1),
                body="payment failed",
                severity_number=17,
                severity_text="ERROR",
                attributes={"http.route": "/pay"},
            )
        ],
    )
    store.logs(TENANT_A, [Log(at=BASE + timedelta(minutes=2), body="all good")])
    store.logs(TENANT_B, [Log(at=BASE + timedelta(minutes=1), body="payment failed", severity_number=17)])
    body = {
        "time_range": HOUR,
        "filter": {"severities": ["ERROR"], "text": "payment", "attributes": [{"key": "http.route", "value": "/pay"}]},
    }

    query_id = _start(query_client, "logs", body)
    current = query_client.get(f"/v1/query/{query_id}", headers=AUTH_A).json()
    results = _page(query_client, query_id)

    assert current["state"] == "succeeded"
    assert current["shape"] == "log_search"
    assert current["bytes_scanned"] > 0
    assert isinstance(results, LogSearchResults)
    assert [item.body for item in results.items] == ["payment failed"]
    assert results.items[0].attributes == {"http.route": "/pay"}
    assert results.items[0].severity == "ERROR"
    assert results.items[0].timestamp_unix_nano == to_unix_nano(BASE + timedelta(minutes=1))
    assert results.next_page_token is None
    assert meter.scans[query_id].tenant_id == TENANT_A
    assert meter.scans[query_id].bytes_scanned == current["bytes_scanned"]


def test_results_page_through_with_tokens(query_client: TestClient, store: Store) -> None:
    """A small page size returns a token that fetches the rest."""
    store.logs(TENANT_A, [Log(at=BASE + timedelta(minutes=minute), body=str(minute)) for minute in range(3)])
    query_id = _start(query_client, "logs", {"time_range": HOUR})

    first = _page(query_client, query_id, page_size=2)
    assert isinstance(first, LogSearchResults)
    assert first.next_page_token is not None
    second = _page(query_client, query_id, page_size=2, page_token=first.next_page_token)
    assert isinstance(second, LogSearchResults)

    assert [item.body for item in first.items] == ["2", "1"]
    assert [item.body for item in second.items] == ["0"]
    assert second.next_page_token is None


def test_trace_lookup_flow_defaults_to_the_last_day(query_client: TestClient, store: Store) -> None:
    """A trace lookup with no range reads the day before the clock's now and returns the caller's spans."""
    store.spans(TENANT_A, [Span(at=BASE + timedelta(seconds=1), span_id="a" * 16, name="checkout")])
    store.spans(TENANT_B, [Span(at=BASE + timedelta(seconds=1), span_id="b" * 16, name="foreign")])

    query_id = _start(query_client, "traces", {"trace_id": TRACE_ID})
    results = _page(query_client, query_id)

    assert isinstance(results, TraceResults)
    assert [item.name for item in results.items] == ["checkout"]
    assert results.items[0].resource == {"service.name": "checkout"}


def test_histogram_flow_counts_buckets(query_client: TestClient, store: Store) -> None:
    """A histogram returns one count per non-empty bucket."""
    store.logs(TENANT_A, [Log(at=BASE + timedelta(minutes=m), body="x") for m in (1, 2, 20)])

    query_id = _start(query_client, "histograms", {"time_range": HOUR, "bucket": "15m"})
    results = _page(query_client, query_id)

    assert results.model_dump() == {
        "shape": "histogram",
        "items": [
            {"bucket_start_unix_nano": to_unix_nano(BASE), "count": 2, "severity": None},
            {"bucket_start_unix_nano": to_unix_nano(BASE + timedelta(minutes=15)), "count": 1, "severity": None},
        ],
        "next_page_token": None,
    }


def test_histogram_flow_splits_buckets_by_severity(query_client: TestClient, store: Store) -> None:
    """A histogram grouped by severity returns one count per severity in each bucket."""
    store.logs(
        TENANT_A,
        [Log(at=BASE + timedelta(minutes=m), body="x", severity_number=n) for m, n in ((1, 17), (2, 9), (3, 17))],
    )

    query_id = _start(query_client, "histograms", {"time_range": HOUR, "bucket": "15m", "group_by": "severity"})
    results = _page(query_client, query_id)

    assert results.model_dump()["items"] == [
        {"bucket_start_unix_nano": to_unix_nano(BASE), "count": 2, "severity": "ERROR"},
        {"bucket_start_unix_nano": to_unix_nano(BASE), "count": 1, "severity": "INFO"},
    ]


def test_histogram_refuses_an_unknown_grouping(query_client: TestClient) -> None:
    """A histogram grouped by anything but severity gets 422."""
    response = query_client.post(
        "/v1/query/histograms", json={"time_range": HOUR, "bucket": "15m", "group_by": "service"}, headers=AUTH_A
    )

    assert response.status_code == 422


def test_error_counts_flow_counts_the_callers_error_spans_per_service(
    query_client: TestClient, store: Store, meter: InMemoryScanMeter
) -> None:
    """An error count returns per-service error and total spans for the caller only, and is metered."""
    store.spans(
        TENANT_A,
        [
            Span(at=BASE + timedelta(minutes=1), span_id="a1", name="GET /pay", status="error"),
            Span(at=BASE + timedelta(minutes=2), span_id="a2", name="GET /pay", status="ok"),
            Span(at=BASE + timedelta(minutes=3), span_id="a3", name="GET /cart", service="cart", status="ok"),
        ],
    )
    store.spans(TENANT_B, [Span(at=BASE + timedelta(minutes=1), span_id="b1", name="GET /pay", status="error")])

    query_id = _start(query_client, "errors", {"time_range": HOUR})
    current = query_client.get(f"/v1/query/{query_id}", headers=AUTH_A).json()
    results = _page(query_client, query_id)

    assert current["shape"] == "error_counts"
    assert isinstance(results, ErrorCountResults)
    assert results.model_dump() == {
        "shape": "error_counts",
        "items": [
            {"service": "checkout", "error_count": 1, "span_count": 2},
            {"service": "cart", "error_count": 0, "span_count": 1},
        ],
        "next_page_token": None,
    }
    assert meter.scans[query_id].shape == "error_counts"
    assert meter.scans[query_id].tenant_id == TENANT_A


def test_latency_flow_returns_percentiles_per_operation(query_client: TestClient, store: Store) -> None:
    """A latency query returns p50, p95 and p99 per service and operation, filtered and caller-only."""
    store.spans(
        TENANT_A,
        [
            *(
                Span(at=BASE + timedelta(seconds=index), span_id=f"a{index}", name="GET /pay", duration_ns=4_000_000)
                for index in range(3)
            ),
            Span(at=BASE + timedelta(minutes=5), span_id="c1", name="GET /cart", service="cart", duration_ns=9),
        ],
    )
    store.spans(TENANT_B, [Span(at=BASE + timedelta(seconds=1), span_id="b1", name="GET /pay", duration_ns=10**12)])

    query_id = _start(query_client, "latency", {"time_range": HOUR, "filter": {"services": ["checkout"]}})
    results = _page(query_client, query_id)

    assert isinstance(results, LatencyResults)
    assert results.model_dump() == {
        "shape": "latency_percentiles",
        "items": [
            {
                "service": "checkout",
                "operation": "GET /pay",
                "span_count": 3,
                "p50_ns": 4_000_000,
                "p95_ns": 4_000_000,
                "p99_ns": 4_000_000,
            }
        ],
        "next_page_token": None,
    }


@pytest.mark.parametrize("path", ["errors", "latency"])
def test_aggregates_need_authentication(query_client: TestClient, path: str) -> None:
    """Both aggregate routes refuse a request with no bearer token."""
    response = query_client.post(f"/v1/query/{path}", json={"time_range": HOUR})

    assert response.status_code == status.HTTP_401_UNAUTHORIZED


@pytest.mark.parametrize("path", ["errors", "latency"])
def test_aggregates_over_the_plan_maximum_are_refused(query_client: TestClient, path: str) -> None:
    """Both aggregate routes hold to the caller's plan; tenant B's plan allows one hour."""
    wide = {"start": _iso(BASE), "end": _iso(BASE + timedelta(hours=2))}

    response = query_client.post(f"/v1/query/{path}", json={"time_range": wide}, headers=AUTH_B)

    assert response.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT
    assert "at most" in response.json()["message"]


@pytest.mark.parametrize("path", ["errors", "latency"])
@pytest.mark.parametrize(
    "body",
    [
        {"time_range": HOUR, "sql": "SELECT * FROM spans"},
        {"time_range": HOUR, "filter": {"severities": ["ERROR"]}},
        {"time_range": HOUR, "filter": {"attributes": [{"key": "a' OR '1'='1", "value": "x"}]}},
        {"time_range": HOUR, "filter": {"operations": [""]}},
        {"filter": {}},
    ],
)
def test_invalid_aggregate_bodies_are_refused(query_client: TestClient, path: str, body: dict[str, object]) -> None:
    """Unknown fields, log-only filters, unsafe keys, empty names and missing ranges get 422."""
    response = query_client.post(f"/v1/query/{path}", json=body, headers=AUTH_A)

    assert response.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT


def test_malformed_query_ids_are_refused(query_client: TestClient) -> None:
    """A query id that is not 32 hex characters is a validation error."""
    response = query_client.get("/v1/query/not-a-query-id", headers=AUTH_A)

    assert response.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT


def test_range_over_the_plan_maximum_is_refused(query_client: TestClient) -> None:
    """A range wider than the caller's plan gets 422; tenant B's plan allows one hour."""
    wide = {"start": _iso(BASE), "end": _iso(BASE + timedelta(hours=2))}

    response = query_client.post("/v1/query/logs", json={"time_range": wide}, headers=AUTH_B)

    assert response.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT
    assert "at most" in response.json()["message"]


def test_too_many_histogram_buckets_are_refused(query_client: TestClient) -> None:
    """A histogram over the bucket cap gets 422."""
    week = {"start": _iso(BASE), "end": _iso(BASE + timedelta(days=7))}

    response = query_client.post("/v1/query/histograms", json={"time_range": week, "bucket": "1m"}, headers=AUTH_A)

    assert response.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT


@pytest.mark.parametrize(
    "body",
    [
        {"time_range": HOUR, "sql": "SELECT * FROM logs"},
        {"time_range": HOUR, "filter": {"attributes": [{"key": "a' OR '1'='1", "value": "x"}]}},
        {"time_range": HOUR, "filter": {"severities": ["LOUD"]}},
        {"time_range": {"start": HOUR["end"], "end": HOUR["start"]}},
        {"time_range": {"start": "2026-12-09T07:00:00", "end": "2026-12-09T08:00:00"}},
        {"filter": {}},
        {"time_range": HOUR, "limit": 10_001},
    ],
)
def test_invalid_log_search_bodies_are_refused(query_client: TestClient, body: dict[str, object]) -> None:
    """Unknown fields, unsafe keys, bad enums, inverted or naive ranges and oversized limits get 422."""
    response = query_client.post("/v1/query/logs", json=body, headers=AUTH_A)

    assert response.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT


def test_invalid_trace_ids_are_refused(query_client: TestClient) -> None:
    """A trace id that is not 32 lowercase hex characters gets 422."""
    response = query_client.post("/v1/query/traces", json={"trace_id": "' OR 1=1 --"}, headers=AUTH_A)

    assert response.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT


def test_bad_page_tokens_are_refused(query_client: TestClient) -> None:
    """A page token that is not one the API issued gets 400."""
    query_id = _start(query_client, "logs", {"time_range": HOUR})

    forged = "nonsense"

    assert _results_status(query_client, query_id, page_token=forged) == status.HTTP_400_BAD_REQUEST


def test_tampered_page_tokens_are_refused(query_client: TestClient, store: Store) -> None:
    """An issued page token with one character changed gets 400."""
    store.logs(TENANT_A, [Log(at=BASE + timedelta(minutes=minute), body=str(minute)) for minute in range(3)])
    query_id = _start(query_client, "logs", {"time_range": HOUR})
    token = _page(query_client, query_id, page_size=1).next_page_token
    assert token is not None

    tampered = token[:4] + ("A" if token[4] != "A" else "B") + token[5:]

    assert _results_status(query_client, query_id, page_token=tampered) == status.HTTP_400_BAD_REQUEST


def test_page_tokens_from_another_query_are_refused(query_client: TestClient, store: Store) -> None:
    """A page token issued for one query gets 400 on another, even one with the same filters."""
    store.logs(TENANT_A, [Log(at=BASE + timedelta(minutes=minute), body=str(minute)) for minute in range(3)])
    first = _start(query_client, "logs", {"time_range": HOUR})
    second = _start(query_client, "logs", {"time_range": HOUR})
    token = _page(query_client, first, page_size=1).next_page_token
    assert token is not None

    assert _results_status(query_client, second, page_token=token, page_size=1) == status.HTTP_400_BAD_REQUEST
    assert _results_status(query_client, first, page_token=token, page_size=1) == status.HTTP_200_OK


def test_results_of_a_failed_query_are_a_conflict(query_client: TestClient, store: Store) -> None:
    """Results of a query that did not succeed get 409, and the status carries only the generic error."""
    store.logs(TENANT_A, [Log(at=BASE + timedelta(minutes=1), body="a")])
    next(store.root.rglob("*.parquet")).with_name("corrupt.parquet").write_bytes(b"not parquet")
    query_id = _start(query_client, "logs", {"time_range": HOUR})

    current = query_client.get(f"/v1/query/{query_id}", headers=AUTH_A).json()
    results_status = _results_status(query_client, query_id)

    assert current["state"] == "failed"
    assert current["error"] == "The engine could not run the query."
    assert results_status == status.HTTP_409_CONFLICT


@pytest.fixture
def unconfigured_client(aws_credentials: None, caller_a: Caller) -> Iterator[TestClient]:
    """Serve the query domain with its default engine and one known token.

    Args:
        aws_credentials: The package fixture that sets fake credentials and mocks AWS.
        caller_a: The caller the token resolves to.

    Yields:
        A test client.
    """
    _ = aws_credentials
    app = build_app([DOMAINS["query"]])
    resolver = InMemoryCallerResolver({BEARER_A: caller_a})
    app.dependency_overrides[get_caller_resolver] = lambda: resolver
    with TestClient(app) as client:
        yield client


def test_default_engine_refuses_with_503(unconfigured_client: TestClient) -> None:
    """Until a store is configured, starting a query is refused as unavailable."""
    response = unconfigured_client.post("/v1/query/logs", json={"time_range": HOUR}, headers=AUTH_A)

    assert response.status_code == status.HTTP_503_SERVICE_UNAVAILABLE


def test_default_resolver_knows_no_tokens(aws_credentials: None) -> None:
    """With no resolver configured, every bearer token is refused."""
    _ = aws_credentials
    with TestClient(build_app([DOMAINS["query"]])) as client:
        response = client.post("/v1/query/logs", json={"time_range": HOUR}, headers=AUTH_A)

    assert response.status_code == status.HTTP_401_UNAUTHORIZED


def test_trace_search_flow_returns_the_callers_traces_slowest_first(
    query_client: TestClient, store: Store, meter: InMemoryScanMeter
) -> None:
    """A trace search returns one summary per caller trace in the requested order, pages, and meters its scan."""
    store.spans(
        TENANT_A,
        [
            Span(at=BASE + timedelta(minutes=1), span_id="r1", name="GET /pay", trace_id="1" * 32, duration_ns=9),
            Span(at=BASE + timedelta(minutes=2), span_id="r2", name="GET /cart", trace_id="2" * 32, duration_ns=30),
            Span(
                at=BASE + timedelta(minutes=2),
                span_id="c2",
                name="SELECT",
                trace_id="2" * 32,
                parent_span_id="r2",
                status="error",
            ),
        ],
    )
    store.spans(TENANT_B, [Span(at=BASE + timedelta(minutes=3), span_id="b", name="GET /pay", duration_ns=10**12)])

    query_id = _start(query_client, "trace-search", {"time_range": HOUR, "sort": "slowest"})
    first = _page(query_client, query_id, page_size=1)
    assert isinstance(first, TraceSearchResults)
    assert first.next_page_token is not None
    second = _page(query_client, query_id, page_size=1, page_token=first.next_page_token)
    assert isinstance(second, TraceSearchResults)

    assert query_client.get(f"/v1/query/{query_id}", headers=AUTH_A).json()["shape"] == "trace_search"
    assert [item.model_dump() for item in (*first.items, *second.items)] == [
        {
            "trace_id": "2" * 32,
            "root_service": "checkout",
            "root_operation": "GET /cart",
            "start_unix_nano": to_unix_nano(BASE + timedelta(minutes=2)),
            "duration_ns": 30,
            "span_count": 2,
            "error_count": 1,
        },
        {
            "trace_id": "1" * 32,
            "root_service": "checkout",
            "root_operation": "GET /pay",
            "start_unix_nano": to_unix_nano(BASE + timedelta(minutes=1)),
            "duration_ns": 9,
            "span_count": 1,
            "error_count": 0,
        },
    ]
    assert second.next_page_token is None
    assert meter.scans[query_id].shape == "trace_search"
    assert meter.scans[query_id].bytes_scanned > 0


def test_trace_search_queries_are_owned_by_their_tenant(query_client: TestClient) -> None:
    """Another tenant's caller gets the same 404 for a trace search's status and results as for an unknown id."""
    query_id = _start(query_client, "trace-search", {"time_range": HOUR})

    assert query_client.get(f"/v1/query/{query_id}", headers=AUTH_B).status_code == status.HTTP_404_NOT_FOUND
    assert _results_status(query_client, query_id, headers=AUTH_B) == status.HTTP_404_NOT_FOUND


def test_trace_search_needs_authentication_and_holds_to_the_plan(query_client: TestClient) -> None:
    """No token gets 401; a range over tenant B's one-hour plan gets 422."""
    wide = {"start": _iso(BASE), "end": _iso(BASE + timedelta(hours=2))}

    unauthenticated = query_client.post("/v1/query/trace-search", json={"time_range": HOUR})
    too_wide = query_client.post("/v1/query/trace-search", json={"time_range": wide}, headers=AUTH_B)

    assert unauthenticated.status_code == status.HTTP_401_UNAUTHORIZED
    assert too_wide.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT


@pytest.mark.parametrize(
    "body",
    [
        {"time_range": HOUR, "sort": "oldest"},
        {"time_range": HOUR, "filter": {"min_duration_ns": 5, "max_duration_ns": 4}},
        {"time_range": HOUR, "filter": {"min_duration_ns": -1}},
        {"time_range": HOUR, "filter": {"severities": ["ERROR"]}},
        {"time_range": HOUR, "filter": {"tenant": "tenant-b"}},
        {"time_range": HOUR, "limit": 1_001},
        {"filter": {}},
    ],
)
def test_invalid_trace_search_bodies_are_refused(query_client: TestClient, body: dict[str, object]) -> None:
    """Unknown sorts and fields, inverted or negative durations, oversized limits and missing ranges get 422."""
    response = query_client.post("/v1/query/trace-search", json=body, headers=AUTH_A)

    assert response.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT
