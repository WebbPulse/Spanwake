"""`POST /v1/traces`: OTLP trace exports become partitioned span rows."""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceResponse
from opentelemetry.proto.trace.v1.trace_pb2 import Span

from app.domains.ingest.dependencies import MAX_EVENTS_PER_SPAN, MAX_LINKS_PER_SPAN
from app.domains.ingest.rows import SpanEvent, SpanLink, SpanRow
from app.wiring import build_app
from tests.domains.ingest.conftest import INGEST_KEY, fixture_bytes
from tests.domains.ingest.otlp_messages import traces_request

if TYPE_CHECKING:
    from fastapi.testclient import TestClient

    from app.domains.ingest.memory import InMemoryRecordSink

PROTOBUF: Final = {"Content-Type": "application/x-protobuf", "x-spanwake-key": INGEST_KEY}
"""Headers for an authenticated protobuf export, keyed by the Spanwake header."""

JSON: Final = {"Content-Type": "application/json; charset=utf-8", "x-spanwake-key": INGEST_KEY}
"""Headers for an authenticated JSON export, with a media type parameter."""

RESOURCE: Final = {"service.name": "checkout", "deployment.environment": "staging"}
"""The fixtures' resource attributes, flattened."""

SCOPE: Final = {"scope_name": "opentelemetry.instrumentation.fastapi", "scope_version": "0.60b0"}
"""The fixtures' instrumentation scope."""

EXPECTED_ROWS: Final = [
    SpanRow(
        tenant_id="01TENANT",
        project_id="01PROJECT",
        retention_days=90,
        partition="ret=90/tenant=01TENANT/signal=spans/dt=2026-12-09/hour=10",
        timestamp_unix_nano=1_796_801_400_000_000_000,
        end_timestamp_unix_nano=1_796_801_400_250_000_000,
        duration_ns=250_000_000,
        service="checkout",
        environment="staging",
        trace_id="5b8efff798038103d269b633813fc60c",
        span_id="eee19b7ec3c1b174",
        parent_span_id="",
        trace_state="vendor=1",
        name="POST /checkout",
        kind="server",
        status="error",
        status_message="card declined",
        attributes={"http.response.status_code": "500"},
        resource=RESOURCE,
        events=(
            SpanEvent(
                timestamp_unix_nano=1_796_801_400_100_000_000,
                name="exception",
                attributes={"exception.type": "CardDeclined"},
            ),
        ),
        links=(
            SpanLink(
                trace_id="0af7651916cd43dd8448eb211c80319c",
                span_id="b7ad6b7169203331",
                trace_state="",
                attributes={"link.reason": "retry"},
            ),
        ),
        **SCOPE,
    ),
    SpanRow(
        tenant_id="01TENANT",
        project_id="01PROJECT",
        retention_days=90,
        partition="ret=90/tenant=01TENANT/signal=spans/dt=2026-12-09/hour=10",
        timestamp_unix_nano=1_796_801_400_010_000_000,
        end_timestamp_unix_nano=1_796_801_400_030_000_000,
        duration_ns=20_000_000,
        service="checkout",
        environment="staging",
        trace_id="5b8efff798038103d269b633813fc60c",
        span_id="93564f51e1abe1c2",
        parent_span_id="eee19b7ec3c1b174",
        trace_state="",
        name="SELECT orders",
        kind="client",
        status="unset",
        status_message="",
        attributes={},
        resource=RESOURCE,
        events=(),
        links=(),
        **SCOPE,
    ),
]
"""The rows both fixtures normalise to."""


def test_protobuf_export_is_stored_and_answered_in_protobuf(
    ingest_client: TestClient, sink: InMemoryRecordSink
) -> None:
    """A protobuf export answers an empty protobuf response and stores every span."""
    response = ingest_client.post("/v1/traces", content=traces_request().SerializeToString(), headers=PROTOBUF)

    assert response.status_code == 200
    assert response.headers["content-type"] == "application/x-protobuf"
    assert not ExportTraceServiceResponse.FromString(response.content).HasField("partial_success")
    assert sink.spans == EXPECTED_ROWS


def test_json_export_is_stored_and_answered_in_json(ingest_client: TestClient, sink: InMemoryRecordSink) -> None:
    """A JSON export with hex ids and enum names stores the same rows."""
    response = ingest_client.post("/v1/traces", content=fixture_bytes("otlp_traces.json"), headers=JSON)

    assert response.status_code == 200
    assert response.json() == {}
    assert sink.spans == EXPECTED_ROWS


def test_unstorable_spans_are_rejected_as_partial_success(ingest_client: TestClient, sink: InMemoryRecordSink) -> None:
    """Spans with a zero trace id, a bad span or parent id, or no start time are rejected."""
    request = traces_request()
    spans = request.resource_spans[0].scope_spans[0].spans
    template = spans[1]
    spans.extend(
        [
            Span(trace_id=bytes(16), span_id=template.span_id, start_time_unix_nano=1),
            Span(trace_id=template.trace_id, span_id=b"short", start_time_unix_nano=1),
            Span(trace_id=template.trace_id, span_id=template.span_id, parent_span_id=b"x", start_time_unix_nano=1),
            Span(trace_id=template.trace_id, span_id=template.span_id),
        ]
    )

    response = ingest_client.post("/v1/traces", content=request.SerializeToString(), headers=PROTOBUF)

    assert response.status_code == 200
    partial = ExportTraceServiceResponse.FromString(response.content).partial_success
    assert partial.rejected_spans == 4
    assert partial.error_message == (
        "span parent_span_id must be 8 bytes; span span_id must be 8 non-zero bytes; "
        "span start time is required; span trace_id must be 16 non-zero bytes"
    )
    assert sink.spans == EXPECTED_ROWS


def test_partial_success_is_answered_in_json_for_json_requests(ingest_client: TestClient) -> None:
    """A JSON request learns of rejected spans through OTLP JSON field names."""
    body = b'{"resourceSpans":[{"scopeSpans":[{"spans":[{"traceId":"5b8efff798038103d269b633813fc60c"}]}]}]}'

    response = ingest_client.post("/v1/traces", content=body, headers=JSON)

    assert response.status_code == 200
    assert response.json() == {
        "partialSuccess": {"rejectedSpans": "1", "errorMessage": "span span_id must be 8 non-zero bytes"}
    }


def test_all_zero_parent_and_link_ids_are_stored_as_empty(ingest_client: TestClient, sink: InMemoryRecordSink) -> None:
    """An all-zero parent span id marks a root span, and all-zero link ids are stored as empty."""
    request = traces_request()
    spans = request.resource_spans[0].scope_spans[0].spans
    spans[1].parent_span_id = bytes(8)
    spans[0].links[0].trace_id = bytes(16)
    spans[0].links[0].span_id = bytes(8)

    response = ingest_client.post("/v1/traces", content=request.SerializeToString(), headers=PROTOBUF)

    assert response.status_code == 200
    assert sink.spans[1].parent_span_id == ""
    assert (sink.spans[0].links[0].trace_id, sink.spans[0].links[0].span_id) == ("", "")


def test_events_and_links_past_the_cap_are_dropped_and_counted(
    ingest_client: TestClient, sink: InMemoryRecordSink
) -> None:
    """Each span keeps its first 128 events and links, and the response counts what was dropped."""
    request = traces_request()
    spans = request.resource_spans[0].scope_spans[0].spans
    for span in spans:
        span.events.extend(Span.Event(name=f"e{index}") for index in range(200))
        span.links.extend(
            Span.Link(trace_id=span.trace_id, span_id=span.span_id, trace_state=str(index)) for index in range(150)
        )

    response = ingest_client.post("/v1/traces", content=request.SerializeToString(), headers=PROTOBUF)

    assert response.status_code == 200
    partial = ExportTraceServiceResponse.FromString(response.content).partial_success
    assert partial.rejected_spans == 0
    assert partial.error_message == (
        "145 span events past 128 per span were dropped; 45 span links past 128 per span were dropped"
    )
    first, second = sink.spans
    assert len(first.events) == len(second.events) == MAX_EVENTS_PER_SPAN
    assert len(first.links) == len(second.links) == MAX_LINKS_PER_SPAN
    assert first.events[0].name == "exception"
    assert second.events[-1].name == f"e{MAX_EVENTS_PER_SPAN - 1}"


def test_upper_case_json_ids_are_accepted_and_stored_lower_case(
    ingest_client: TestClient, sink: InMemoryRecordSink
) -> None:
    """OTLP JSON hex ids are case-insensitive, so upper-case ones store the same rows."""
    body = fixture_bytes("otlp_traces.json")
    for hex_id in (b"5b8efff798038103d269b633813fc60c", b"eee19b7ec3c1b174", b"0af7651916cd43dd8448eb211c80319c"):
        body = body.replace(hex_id, hex_id.upper())

    response = ingest_client.post("/v1/traces", content=body, headers=JSON)

    assert response.status_code == 200
    assert response.json() == {}
    assert sink.spans == EXPECTED_ROWS


def test_rows_are_partitioned_by_arrival_and_keep_their_own_timestamp(
    ingest_client: TestClient, sink: InMemoryRecordSink
) -> None:
    """A span dated years ago lands in the arrival hour's partition with its start time intact."""
    request = traces_request()
    request.resource_spans[0].scope_spans[0].spans[0].start_time_unix_nano = 1_000_000_000_000_000_000

    response = ingest_client.post("/v1/traces", content=request.SerializeToString(), headers=PROTOBUF)

    assert response.status_code == 200
    assert sink.spans[0].partition == "ret=90/tenant=01TENANT/signal=spans/dt=2026-12-09/hour=10"
    assert sink.spans[0].timestamp_unix_nano == 1_000_000_000_000_000_000


def test_a_trailing_slash_reaches_the_same_route(ingest_client: TestClient, sink: InMemoryRecordSink) -> None:
    """`/v1/traces/` is served rather than redirected, so the body survives."""
    response = ingest_client.post("/v1/traces/", content=traces_request().SerializeToString(), headers=PROTOBUF)

    assert response.status_code == 200
    assert len(sink.spans) == 2


def test_both_routes_are_published_in_openapi() -> None:
    """The ingest routes are registered on the whole application."""
    paths = build_app().openapi()["paths"]

    assert "post" in paths["/v1/logs"]
    assert "post" in paths["/v1/traces"]
