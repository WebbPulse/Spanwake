"""OTLP/HTTP transport behaviour shared by both routes: keys, quotas, media types, caps and errors."""

from __future__ import annotations

import gzip
from typing import TYPE_CHECKING, Final

import pytest
from google.rpc import code_pb2, status_pb2
from opentelemetry.proto.common.v1.common_pb2 import AnyValue, KeyValue
from opentelemetry.proto.logs.v1.logs_pb2 import LogRecord
from opentelemetry.proto.trace.v1.trace_pb2 import Span

from app.domains.ingest.dependencies import (
    MAX_ATTRIBUTE_VALUE_BYTES,
    MAX_ATTRIBUTES_PER_ITEM,
    MAX_ITEMS_PER_REQUEST,
    IngestLimits,
)
from app.domains.ingest.ports import RateLimit, Tenancy
from tests.domains.ingest.conftest import INGEST_KEY
from tests.domains.ingest.otlp_messages import logs_request, traces_request

if TYPE_CHECKING:
    from fastapi.testclient import TestClient

    from app.domains.ingest.memory import InMemoryKeyResolver, InMemoryRecordSink

ROUTES: Final = ["/v1/logs", "/v1/traces"]
"""Both OTLP routes."""

PROTOBUF: Final = {"Content-Type": "application/x-protobuf", "Authorization": f"Bearer {INGEST_KEY}"}
"""Headers for an authenticated protobuf export."""

LIMITED_KEY: Final = "swk_test_limited"
"""A key whose tenant is over quota."""

SMALL_LIMITS: Final = IngestLimits(max_body_bytes=64, max_decoded_bytes=1024)
"""Caps small enough for the tests to cross."""

TRACE_ID: Final = "5b8efff798038103d269b633813fc60c"
"""A valid hex trace id."""

DEEP_OBJECT_DEPTH: Final = 900
"""A nesting depth `json.loads` accepts but a recursive walk of the result does not."""

DEEP_ARRAY_DEPTH: Final = 100_000
"""A nesting depth `json.loads` itself cannot parse."""


def _logs_json(record: str) -> bytes:
    """Wrap one OTLP JSON log record in an export request.

    Args:
        record: The record's JSON text.

    Returns:
        The request body.
    """
    return f'{{"resourceLogs":[{{"scopeLogs":[{{"logRecords":[{record}]}}]}}]}}'.encode()


def _body(route: str) -> bytes:
    """Build a valid protobuf body for a route.

    Args:
        route: The route path.

    Returns:
        The serialised export request.
    """
    return (logs_request() if route == "/v1/logs" else traces_request()).SerializeToString()


def _status(content: bytes) -> status_pb2.Status:
    """Decode a protobuf `google.rpc.Status` error body.

    Args:
        content: The response body.

    Returns:
        The status.
    """
    return status_pb2.Status.FromString(content)


@pytest.mark.parametrize("route", ROUTES)
@pytest.mark.parametrize(
    "headers",
    [
        {"Content-Type": "application/x-protobuf"},
        {"Content-Type": "application/x-protobuf", "Authorization": "Bearer swk_unknown"},
        {"Content-Type": "application/x-protobuf", "Authorization": f"Basic {INGEST_KEY}"},
        {"Content-Type": "application/x-protobuf", "x-spanwake-key": "  "},
    ],
    ids=["missing", "unknown", "wrong-scheme", "blank-header"],
)
def test_a_missing_or_unknown_key_is_unauthorized(
    ingest_client: TestClient, sink: InMemoryRecordSink, route: str, headers: dict[str, str]
) -> None:
    """Without a known key the request is refused with 401 and nothing is stored."""
    response = ingest_client.post(route, content=_body(route), headers=headers)

    assert response.status_code == 401
    assert _status(response.content).code == code_pb2.UNAUTHENTICATED
    assert sink.logs == []
    assert sink.spans == []


def test_the_bearer_scheme_is_case_insensitive(ingest_client: TestClient) -> None:
    """`bearer` in lower case is accepted, as HTTP auth schemes are case-insensitive."""
    headers = {"Content-Type": "application/x-protobuf", "Authorization": f"bearer {INGEST_KEY}"}

    assert ingest_client.post("/v1/logs", content=_body("/v1/logs"), headers=headers).status_code == 200


def test_an_empty_bearer_token_falls_back_to_the_key_header(ingest_client: TestClient) -> None:
    """`Authorization: Bearer` with no token does not hide a key sent in `x-spanwake-key`."""
    headers = {"Content-Type": "application/x-protobuf", "Authorization": "Bearer  ", "x-spanwake-key": INGEST_KEY}

    assert ingest_client.post("/v1/logs", content=_body("/v1/logs"), headers=headers).status_code == 200


@pytest.mark.parametrize("route", ROUTES)
def test_an_over_quota_tenant_gets_429_with_retry_after(
    ingest_client: TestClient, resolver: InMemoryKeyResolver, sink: InMemoryRecordSink, route: str
) -> None:
    """A tenant over quota is told when to retry and nothing is stored."""
    resolver.keys[LIMITED_KEY] = Tenancy(
        tenant_id="01OVER",
        project_id="01PROJECT",
        retention_days=30,
        rate_limit=RateLimit(retry_after_seconds=120, scope="organization", reason="quota_exceeded"),
    )
    headers = {"Content-Type": "application/x-protobuf", "Authorization": f"Bearer {LIMITED_KEY}"}

    response = ingest_client.post(route, content=_body(route), headers=headers)

    assert response.status_code == 429
    assert response.headers["retry-after"] == "120"
    assert _status(response.content).code == code_pb2.RESOURCE_EXHAUSTED
    assert sink.logs == []
    assert sink.spans == []


@pytest.mark.parametrize("route", ROUTES)
def test_an_unsupported_media_type_is_415_answered_in_json(ingest_client: TestClient, route: str) -> None:
    """A body that is neither protobuf nor JSON is refused, with a JSON status body."""
    headers = {"Content-Type": "text/plain", "Authorization": f"Bearer {INGEST_KEY}"}

    response = ingest_client.post(route, content=b"hello", headers=headers)

    assert response.status_code == 415
    assert response.headers["content-type"] == "application/json"
    assert response.json()["code"] == code_pb2.INVALID_ARGUMENT


def test_an_unsupported_content_encoding_is_415(ingest_client: TestClient) -> None:
    """A Content-Encoding the endpoint cannot decode is refused."""
    response = ingest_client.post(
        "/v1/logs", content=_body("/v1/logs"), headers={**PROTOBUF, "Content-Encoding": "compress"}
    )

    assert response.status_code == 415
    assert "compress" in _status(response.content).message


@pytest.mark.parametrize(
    ("body", "content_type", "encoding"),
    [
        (b"\xff\xff\xff", "application/x-protobuf", ""),
        (b"not json", "application/json", ""),
        (b"[1, 2]", "application/json", ""),
        (b'{"resourceLogs": [{"scopeLogs": [{"logRecords": [{"traceId": "zz"}]}]}]}', "application/json", ""),
        (b'{"resourceLogs": "nope"}', "application/json", ""),
        (b"not gzip", "application/x-protobuf", "gzip"),
        (gzip.compress(b"truncated payload")[:-12], "application/x-protobuf", "gzip"),
        (b'{"resourceLogs": [], "big": ' + b"1" * 5000 + b"}", "application/json", ""),
        (b"[" * DEEP_ARRAY_DEPTH + b"]" * DEEP_ARRAY_DEPTH, "application/json", ""),
        (b'{"a":' * DEEP_OBJECT_DEPTH + b"1" + b"}" * DEEP_OBJECT_DEPTH, "application/json", ""),
        (_logs_json(f'{{"traceId":"{TRACE_ID.upper()[:-2]}"}}'), "application/json", ""),
        (_logs_json(f'{{"traceId":"{TRACE_ID[:8]} {TRACE_ID[8:]}"}}'), "application/json", ""),
        (_logs_json(f'{{"traceId":"{TRACE_ID}\\n"}}'), "application/json", ""),
        (_logs_json('{"traceId":"abcd"}'), "application/json", ""),
        (_logs_json(f'{{"spanId":"{TRACE_ID}"}}'), "application/json", ""),
    ],
    ids=[
        "bad-protobuf",
        "bad-json",
        "json-array",
        "non-hex-id",
        "wrong-json-shape",
        "bad-gzip",
        "truncated-gzip",
        "over-long-int",
        "json-too-deep",
        "rewrite-too-deep",
        "short-upper-case-id",
        "whitespace-id",
        "trailing-newline-id",
        "short-trace-id",
        "long-span-id",
    ],
)
def test_a_body_that_does_not_parse_is_400(
    ingest_client: TestClient, body: bytes, content_type: str, encoding: str
) -> None:
    """Corrupt bodies are refused as bad requests, which senders do not retry."""
    headers = {"Content-Type": content_type, "Authorization": f"Bearer {INGEST_KEY}", "Content-Encoding": encoding}

    response = ingest_client.post("/v1/logs", content=body, headers=headers)

    assert response.status_code == 400


@pytest.mark.parametrize("limits", [SMALL_LIMITS])
def test_a_raw_body_over_the_cap_is_413(ingest_client: TestClient) -> None:
    """A body larger than the raw cap is refused before it is parsed."""
    response = ingest_client.post("/v1/logs", content=bytes(65), headers=PROTOBUF)

    assert response.status_code == 413
    assert _status(response.content).code == code_pb2.INVALID_ARGUMENT


@pytest.mark.parametrize("limits", [SMALL_LIMITS])
def test_a_chunked_body_over_the_cap_is_413(ingest_client: TestClient) -> None:
    """A body with no Content-Length is still cut off at the raw cap."""
    response = ingest_client.post("/v1/logs", content=iter([bytes(40), bytes(40)]), headers=PROTOBUF)

    assert response.status_code == 413


@pytest.mark.parametrize("limits", [SMALL_LIMITS])
def test_a_body_that_inflates_past_the_decoded_cap_is_413(ingest_client: TestClient) -> None:
    """A small gzip body that expands past the decoded cap is refused."""
    bomb = gzip.compress(bytes(4096))
    assert len(bomb) <= SMALL_LIMITS.max_body_bytes

    response = ingest_client.post("/v1/logs", content=bomb, headers={**PROTOBUF, "Content-Encoding": "gzip"})

    assert response.status_code == 413


@pytest.mark.parametrize("limits", [SMALL_LIMITS])
def test_concatenated_gzip_members_are_all_decoded_and_counted(ingest_client: TestClient) -> None:
    """Each gzip member counts toward the decoded cap, so splitting a bomb does not evade it."""
    split_bomb = gzip.compress(bytes(600)) + gzip.compress(bytes(600))

    response = ingest_client.post("/v1/logs", content=split_bomb, headers={**PROTOBUF, "Content-Encoding": "gzip"})

    assert response.status_code == 413


@pytest.mark.parametrize("route", ROUTES)
def test_an_unavailable_sink_is_a_retryable_503(
    ingest_client: TestClient, sink: InMemoryRecordSink, route: str
) -> None:
    """When storage refuses rows the sender is told to retry later."""
    sink.unavailable = True

    response = ingest_client.post(route, content=_body(route), headers=PROTOBUF)

    assert response.status_code == 503
    assert response.headers["retry-after"] == "5"
    assert _status(response.content).code == code_pb2.UNAVAILABLE


@pytest.mark.parametrize("route", ROUTES)
def test_more_items_than_the_cap_are_refused_whole_with_413(
    ingest_client: TestClient, sink: InMemoryRecordSink, route: str
) -> None:
    """A request of 10,001 empty records or spans is refused as a whole rather than amplified into rows."""
    if route == "/v1/logs":
        logs = logs_request()
        logs.resource_logs[0].scope_logs[0].log_records.extend(LogRecord() for _ in range(MAX_ITEMS_PER_REQUEST - 1))
        body = logs.SerializeToString()
    else:
        traces = traces_request()
        traces.resource_spans[0].scope_spans[0].spans.extend(Span() for _ in range(MAX_ITEMS_PER_REQUEST - 1))
        body = traces.SerializeToString()

    response = ingest_client.post(route, content=body, headers=PROTOBUF)

    assert response.status_code == 413
    assert _status(response.content).code == code_pb2.INVALID_ARGUMENT
    assert "10001" in _status(response.content).message
    assert sink.logs == []
    assert sink.spans == []


def test_exactly_the_item_cap_is_accepted(ingest_client: TestClient, sink: InMemoryRecordSink) -> None:
    """A request at the cap is stored in full."""
    logs = logs_request()
    logs.resource_logs[0].scope_logs[0].log_records.extend(LogRecord() for _ in range(MAX_ITEMS_PER_REQUEST - 2))

    response = ingest_client.post("/v1/logs", content=logs.SerializeToString(), headers=PROTOBUF)

    assert response.status_code == 200
    assert len(sink.logs) == MAX_ITEMS_PER_REQUEST


def _widest_resource() -> list[KeyValue]:
    """Build the largest resource the per-item caps still keep whole: 128 attributes of 16 KiB.

    Returns:
        The resource attributes, about 2 MiB.
    """
    return [
        KeyValue(key=f"r{index}", value=AnyValue(string_value="r" * MAX_ATTRIBUTE_VALUE_BYTES))
        for index in range(MAX_ATTRIBUTES_PER_ITEM)
    ]


@pytest.mark.parametrize("route", ROUTES)
def test_a_wide_resource_repeated_across_many_rows_is_refused_whole_with_413(
    ingest_client: TestClient, sink: InMemoryRecordSink, route: str
) -> None:
    """A 2 MiB resource over 10,000 rows would carry 20 GiB of attributes, so the byte budget refuses it."""
    if route == "/v1/logs":
        logs = logs_request()
        logs.resource_logs[0].resource.attributes.extend(_widest_resource())
        logs.resource_logs[0].scope_logs[0].log_records.extend(LogRecord() for _ in range(MAX_ITEMS_PER_REQUEST - 2))
        body = logs.SerializeToString()
    else:
        traces = traces_request()
        traces.resource_spans[0].resource.attributes.extend(_widest_resource())
        template = traces.resource_spans[0].scope_spans[0].spans[1]
        traces.resource_spans[0].scope_spans[0].spans.extend(
            Span(trace_id=template.trace_id, span_id=template.span_id, start_time_unix_nano=1)
            for _ in range(MAX_ITEMS_PER_REQUEST - 2)
        )
        body = traces.SerializeToString()
    assert len(body) < 3 * 1024 * 1024

    response = ingest_client.post(route, content=body, headers=PROTOBUF)

    assert response.status_code == 413
    assert _status(response.content).code == code_pb2.INVALID_ARGUMENT
    assert "attribute and body bytes" in _status(response.content).message
    assert sink.logs == []
    assert sink.spans == []


def test_a_wide_resource_over_few_rows_is_accepted(ingest_client: TestClient, sink: InMemoryRecordSink) -> None:
    """The same 2 MiB resource is within budget when only a handful of rows carry it."""
    logs = logs_request()
    logs.resource_logs[0].resource.attributes.extend(_widest_resource())

    response = ingest_client.post("/v1/logs", content=logs.SerializeToString(), headers=PROTOBUF)

    assert response.status_code == 200
    assert len(sink.logs) == 2
