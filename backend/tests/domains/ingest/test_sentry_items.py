"""Sentry envelope items become the same log and span rows OTLP produces."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Final

import pytest

from app.domains.ingest.dependencies import (
    MAX_ATTRIBUTE_VALUE_BYTES,
    MAX_ATTRIBUTES_PER_ITEM,
    MAX_ITEMS_PER_REQUEST,
    MAX_LOG_BODY_BYTES,
)
from app.domains.ingest.ports import ClientOutcome
from app.domains.ingest.rows import LogRow, SpanRow
from tests.domains.ingest.conftest import DSN_KEY, RECEIVED_UNIX_NANO, SENTRY_PROJECT, fixture_bytes

if TYPE_CHECKING:
    from fastapi.testclient import TestClient

    from app.domains.ingest.memory import InMemoryRecordSink

ENVELOPE_URL: Final = f"/api/{SENTRY_PROJECT}/envelope/"
"""The envelope route for the known project."""

AUTH: Final = {
    "X-Sentry-Auth": f"Sentry sentry_version=7, sentry_key={DSN_KEY}, sentry_client=sentry.javascript/10.5.0"
}
"""An auth header naming the known key."""

LOG_PARTITION: Final = "ret=90/tenant=01TENANT/signal=logs/dt=2026-12-09/hour=10"
"""Where log rows from the fixtures land: the hour they arrived."""

SPAN_PARTITION: Final = "ret=90/tenant=01TENANT/signal=spans/dt=2026-12-09/hour=10"
"""Where span rows from the fixtures land: the hour they arrived."""

TRACE_ID: Final = "0af7651916cd43dd8448eb211c80319c"
"""A valid trace id, which every log entry needs."""


def _invalid(category: str, quantity: int) -> ClientOutcome:
    """Build the outcome recorded for entries of one category that could not be stored.

    Args:
        category: The Sentry data category.
        quantity: How many entries were rejected.

    Returns:
        The outcome.
    """
    return ClientOutcome(
        tenant_id="01TENANT",
        project_id="01PROJECT",
        timestamp_unix_nano=RECEIVED_UNIX_NANO,
        reason="invalid",
        category=category,
        quantity=quantity,
    )


EXCEPTION_VALUES: Final = [
    {
        "type": "KeyError",
        "value": "'sku'",
        "stacktrace": {"frames": [{"filename": "cart.py", "function": "lookup", "lineno": 12}]},
    },
    {
        "type": "CardDeclined",
        "value": "card declined",
        "stacktrace": {"frames": [{"filename": "pay.py", "function": "charge", "lineno": 40}]},
    },
]
"""The exception chain in the event fixture."""

EVENT_ROW: Final = LogRow(
    tenant_id="01TENANT",
    project_id="01PROJECT",
    retention_days=90,
    partition=LOG_PARTITION,
    timestamp_unix_nano=1_796_801_400_250_000_000,
    observed_timestamp_unix_nano=RECEIVED_UNIX_NANO,
    service="unknown_service",
    environment="production",
    severity_number=17,
    severity_text="ERROR",
    body="CardDeclined: card declined",
    trace_id="5b8efff798038103d269b633813fc60c",
    span_id="eee19b7ec3c1b174",
    scope_name="sentry.python",
    scope_version="2.40.0",
    attributes={
        "tag.region": "us-west-2",
        "exception.type": "CardDeclined",
        "exception.message": "card declined",
        "sentry.exception": json.dumps(EXCEPTION_VALUES, separators=(",", ":"), sort_keys=True),
        "sentry.frames": '[["pay.py","charge",null]]',
        "sentry.frame_locations": '[["pay.py",40,""]]',
        "sentry.event_id": "9ec79c33ec9942ab8353589fcb2e04dc",
    },
    resource={
        "service.version": "checkout@2.1.0",
        "deployment.environment.name": "production",
        "host.name": "web-1",
    },
)
"""The log row the event fixture's error event becomes."""

TRANSACTION_RESOURCE: Final = {"service.version": "web@5.0.0", "deployment.environment.name": "staging"}
"""The resource every transaction span carries."""

ROOT_SPAN: Final = SpanRow(
    tenant_id="01TENANT",
    project_id="01PROJECT",
    retention_days=90,
    partition=SPAN_PARTITION,
    timestamp_unix_nano=1_796_801_400_000_000_000,
    end_timestamp_unix_nano=1_796_801_400_250_000_000,
    duration_ns=250_000_000,
    service="unknown_service",
    environment="staging",
    trace_id="0af7651916cd43dd8448eb211c80319c",
    span_id="b7ad6b7169203331",
    parent_span_id="",
    trace_state="",
    name="GET /checkout",
    kind="server",
    status="ok",
    status_message="",
    scope_name="sentry.javascript.browser",
    scope_version="10.5.0",
    attributes={
        "sentry.event_id": "0f1e2d3c4b5a69788796a5b4c3d2e1f0",
        "http.response.status_code": "200",
        "sentry.op": "http.server",
    },
    resource=TRANSACTION_RESOURCE,
    events=(),
    links=(),
)
"""The root span the transaction's trace context becomes."""

CHILD_SPAN: Final = SpanRow(
    tenant_id="01TENANT",
    project_id="01PROJECT",
    retention_days=90,
    partition=SPAN_PARTITION,
    timestamp_unix_nano=1_796_801_400_010_000_000,
    end_timestamp_unix_nano=1_796_801_400_030_000_000,
    duration_ns=20_000_000,
    service="unknown_service",
    environment="staging",
    trace_id="0af7651916cd43dd8448eb211c80319c",
    span_id="93564f51e1abe1c2",
    parent_span_id="b7ad6b7169203331",
    trace_state="",
    name="SELECT orders",
    kind="client",
    status="error",
    status_message="internal_error",
    scope_name="sentry.javascript.browser",
    scope_version="10.5.0",
    attributes={
        "db.system": "postgresql",
        "sentry.op": "db.query",
    },
    resource=TRANSACTION_RESOURCE,
    events=(),
    links=(),
)
"""The child span the transaction's database span becomes; the event id stays on the root."""

V2_SPAN: Final = SpanRow(
    tenant_id="01TENANT",
    project_id="01PROJECT",
    retention_days=90,
    partition=SPAN_PARTITION,
    timestamp_unix_nano=1_796_801_400_100_000_000,
    end_timestamp_unix_nano=1_796_801_400_200_000_000,
    duration_ns=100_000_000,
    service="unknown_service",
    environment="staging",
    trace_id="0af7651916cd43dd8448eb211c80319c",
    span_id="a1b2c3d4e5f60718",
    parent_span_id="b7ad6b7169203331",
    trace_state="",
    name="render cart",
    kind="internal",
    status="ok",
    status_message="",
    scope_name="sentry.javascript.browser",
    scope_version="10.5.0",
    attributes={"sentry.op": "ui.render", "items.count": "3", "sentry.is_segment": "false"},
    resource={"service.version": "web@5.0.1", "deployment.environment.name": "staging"},
    events=(),
    links=(),
)
"""The span the v2 span item becomes: its own release wins, the environment comes from the DSC."""

LOG_ITEM_ROW: Final = LogRow(
    tenant_id="01TENANT",
    project_id="01PROJECT",
    retention_days=90,
    partition=LOG_PARTITION,
    timestamp_unix_nano=1_796_801_400_500_000_000,
    observed_timestamp_unix_nano=RECEIVED_UNIX_NANO,
    service="unknown_service",
    environment="staging",
    severity_number=13,
    severity_text="WARN",
    body="cart slow",
    trace_id="0af7651916cd43dd8448eb211c80319c",
    span_id="",
    scope_name="sentry.javascript.browser",
    scope_version="10.5.0",
    attributes={"cart.size": "4", "cart.ratio": "0.5", "cart.cached": "true"},
    resource={"deployment.environment.name": "staging"},
)
"""The log row the valid entry of the log item becomes."""


def test_an_error_event_becomes_a_log_row_and_its_client_report_is_counted(
    ingest_client: TestClient, sink: InMemoryRecordSink
) -> None:
    """An event keyed by the envelope's own DSN is stored; the attachment is dropped."""
    response = ingest_client.post(
        ENVELOPE_URL, content=fixture_bytes("sentry_event.envelope"), headers={"Content-Type": "text/plain"}
    )

    assert response.status_code == 200
    assert response.json() == {"id": "9ec79c33ec9942ab8353589fcb2e04dc"}
    assert sink.logs == [EVENT_ROW]
    assert sink.spans == []
    assert sink.outcomes == [
        ClientOutcome(
            tenant_id="01TENANT",
            project_id="01PROJECT",
            timestamp_unix_nano=1_796_801_401_000_000_000,
            reason="queue_overflow",
            category="error",
            quantity=3,
        )
    ]


def test_transactions_spans_and_logs_map_and_other_items_are_dropped(
    ingest_client: TestClient, sink: InMemoryRecordSink
) -> None:
    """Every storable item maps; malformed entries are counted as invalid and unsupported types dropped."""
    response = ingest_client.post(
        ENVELOPE_URL,
        content=fixture_bytes("sentry_mixed.envelope"),
        headers={**AUTH, "Content-Type": "application/x-sentry-envelope"},
    )

    assert response.status_code == 200
    assert response.json() == {"id": "0f1e2d3c4b5a69788796a5b4c3d2e1f0"}
    assert sink.spans == [ROOT_SPAN, CHILD_SPAN, V2_SPAN]
    assert sink.logs == [LOG_ITEM_ROW]
    assert sink.outcomes == [_invalid("span", 1), _invalid("log_item", 1)]


def test_a_message_event_uses_its_formatted_message_and_defaults(
    ingest_client: TestClient, sink: InMemoryRecordSink
) -> None:
    """An event without an exception or timestamp uses its message and the arrival time."""
    envelope = (
        b'{"event_id":"aaaabbbbccccddddeeeeffff00001111"}\n'
        b'{"type":"event"}\n'
        b'{"level":"info","logentry":{"message":"user %s","formatted":"user 7"},"tags":[["plan","pro"],["bad"]]}\n'
    )

    response = ingest_client.post(ENVELOPE_URL, content=envelope, headers=AUTH)

    assert response.status_code == 200
    [row] = sink.logs
    assert row.body == "user 7"
    assert (row.severity_number, row.severity_text) == (9, "INFO")
    assert row.timestamp_unix_nano == RECEIVED_UNIX_NANO
    assert row.partition == "ret=90/tenant=01TENANT/signal=logs/dt=2026-12-09/hour=10"
    assert row.attributes == {"tag.plan": "pro"}
    assert (row.trace_id, row.span_id, row.environment, row.scope_name) == ("", "", "", "")


def test_event_timestamps_may_be_rfc3339_text(ingest_client: TestClient, sink: InMemoryRecordSink) -> None:
    """Older SDKs send timestamps as RFC 3339 text, with or without an offset."""
    envelope = (
        b"{}\n"
        b'{"type":"event"}\n{"timestamp":"2026-12-09T07:30:00.25Z","message":"zoned"}\n'
        b'{"type":"event"}\n{"timestamp":"2026-12-09T07:30:00","message":"naive"}\n'
        b'{"type":"event"}\n{"timestamp":"yesterday","message":{"formatted":"unparsed"}}\n'
    )

    response = ingest_client.post(ENVELOPE_URL, content=envelope, headers=AUTH)

    assert response.status_code == 200
    assert response.json() == {}
    assert [(row.body, row.timestamp_unix_nano) for row in sink.logs] == [
        ("zoned", 1_796_801_400_250_000_000),
        ("naive", 1_796_801_400_000_000_000),
        ("unparsed", RECEIVED_UNIX_NANO),
    ]


def test_unstorable_items_are_dropped_without_failing_the_envelope(
    ingest_client: TestClient, sink: InMemoryRecordSink
) -> None:
    """Bad ids, missing start times and non-JSON payloads drop only their own item, counted as invalid."""
    envelope = (
        b"{}\n"
        b'{"type":"event"}\nnot json\n'
        b'{"type":"event"}\n{"contexts":{"trace":{"trace_id":"00000000000000000000000000000000"}}}\n'
        b'{"type":"transaction"}\n{"contexts":{"trace":{"trace_id":"0af7651916cd43dd8448eb211c80319c",'
        b'"span_id":"b7ad6b7169203331"}},"start_timestamp":1e300}\n'
        b'{"type":"span","content_type":"application/vnd.sentry.items.span.v2+json"}\n'
        b'{"trace_id":"0af7651916cd43dd8448eb211c80319c","span_id":"a1b2c3d4e5f60718",'
        b'"start_timestamp":1796801400,"status":"error","is_segment":true}\n'
        b'{"type":"client_report"}\n{"discarded_events":[{"reason":"x","category":"y","quantity":true}]}\n'
    )

    response = ingest_client.post(ENVELOPE_URL, content=envelope, headers=AUTH)

    assert response.status_code == 200
    assert sink.logs == []
    assert sink.outcomes == [_invalid("error", 2), _invalid("transaction", 1)]
    [span] = sink.spans
    assert (span.status, span.attributes, span.end_timestamp_unix_nano) == (
        "error",
        {"sentry.is_segment": "true"},
        1_796_801_400_000_000_000,
    )


def _post(ingest_client: TestClient, *items: tuple[str, object]) -> int:
    """Post an envelope built from item headers and JSON payloads.

    Args:
        ingest_client: The test client.
        *items: Each item's header and payload, which is JSON-encoded.

    Returns:
        The response status code.
    """
    lines = [b"{}"]
    for header, payload in items:
        lines.extend((header.encode(), json.dumps(payload).encode()))
    return ingest_client.post(ENVELOPE_URL, content=b"\n".join(lines) + b"\n", headers=AUTH).status_code


def _transaction(tags: object, children: int) -> dict[str, object]:
    """Build a transaction payload with tags and numbered child spans.

    Args:
        tags: The transaction's `tags` value.
        children: How many child spans it holds.

    Returns:
        The payload.
    """
    return {
        "event_id": "0f1e2d3c4b5a69788796a5b4c3d2e1f0",
        "start_timestamp": 1796801400,
        "tags": tags,
        "contexts": {"trace": {"trace_id": "0af7651916cd43dd8448eb211c80319c", "span_id": "b7ad6b7169203331"}},
        "spans": [{"span_id": f"{index + 1:016x}", "start_timestamp": 1796801400} for index in range(children)],
    }


def test_transaction_tags_and_event_id_are_stored_once_on_the_root_span(
    ingest_client: TestClient, sink: InMemoryRecordSink
) -> None:
    """Children carry only their own tags and data, so a transaction's tags are not copied per span."""
    payload = _transaction({"region": "eu"}, 0)
    payload["spans"] = [
        {"span_id": "0000000000000001", "start_timestamp": 1796801400, "tags": {"cached": "yes"}},
        {"span_id": "0000000000000002", "start_timestamp": 1796801400},
    ]

    assert _post(ingest_client, ('{"type":"transaction"}', payload)) == 200

    root, first, second = sink.spans
    assert root.attributes == {"tag.region": "eu", "sentry.event_id": "0f1e2d3c4b5a69788796a5b4c3d2e1f0"}
    assert (first.attributes, second.attributes) == ({"tag.cached": "yes"}, {})


def test_a_transaction_keeps_at_most_1000_child_spans(ingest_client: TestClient, sink: InMemoryRecordSink) -> None:
    """Child spans past the per-transaction cap are not stored."""
    assert _post(ingest_client, ('{"type":"transaction"}', _transaction({}, 1_005))) == 200

    assert len(sink.spans) == 1 + 1_000


def test_attributes_are_capped_per_item_and_the_fixed_ones_survive(
    ingest_client: TestClient, sink: InMemoryRecordSink
) -> None:
    """Tags and data past the attribute cap are dropped, values are cut, and the event id is kept."""
    long_value = "v" * (MAX_ATTRIBUTE_VALUE_BYTES + 10)
    tags = [[f"t{index}", long_value] for index in range(300)]
    event = {"event_id": "aaaabbbbccccddddeeeeffff00001111", "message": "wide", "tags": tags}

    assert _post(ingest_client, ('{"type":"event"}', event)) == 200

    [row] = sink.logs
    assert len(row.attributes) == MAX_ATTRIBUTES_PER_ITEM
    assert row.attributes["sentry.event_id"] == "aaaabbbbccccddddeeeeffff00001111"
    assert row.attributes["tag.t0"] == "v" * MAX_ATTRIBUTE_VALUE_BYTES


def test_v2_span_and_log_attributes_are_capped(ingest_client: TestClient, sink: InMemoryRecordSink) -> None:
    """Typed attributes on span and log entries obey the same per-item cap."""
    typed = {f"a{index}": {"value": index, "type": "integer"} for index in range(200)}
    span = {
        "trace_id": "0af7651916cd43dd8448eb211c80319c",
        "span_id": "a1b2c3d4e5f60718",
        "start_timestamp": 1796801400,
        "attributes": typed,
    }

    status_code = _post(
        ingest_client,
        ('{"type":"span","content_type":"application/vnd.sentry.items.span.v2+json"}', {"items": [span]}),
        ('{"type":"log"}', {"items": [{"trace_id": TRACE_ID, "body": "x", "attributes": typed}]}),
    )

    assert status_code == 200
    assert len(sink.spans[0].attributes) == MAX_ATTRIBUTES_PER_ITEM
    assert len(sink.logs[0].attributes) == MAX_ATTRIBUTES_PER_ITEM


def test_event_and_log_bodies_and_resources_are_truncated(ingest_client: TestClient, sink: InMemoryRecordSink) -> None:
    """Bodies are cut to the log body cap and resource values to the attribute value cap."""
    long_text = "b" * (MAX_LOG_BODY_BYTES + 100)

    status_code = _post(
        ingest_client,
        ('{"type":"event"}', {"message": long_text, "release": long_text}),
        ('{"type":"log"}', {"items": [{"trace_id": TRACE_ID, "body": long_text}]}),
    )

    assert status_code == 200
    event_row, log_row = sink.logs
    assert event_row.body == log_row.body == "b" * MAX_LOG_BODY_BYTES
    assert event_row.resource["service.version"] == "b" * MAX_ATTRIBUTE_VALUE_BYTES


def test_rows_are_partitioned_by_arrival_not_by_their_own_timestamp(
    ingest_client: TestClient, sink: InMemoryRecordSink
) -> None:
    """A row claiming a time years away still lands in the arrival hour's partition."""
    event = {"message": "old", "timestamp": "2001-01-01T00:00:00Z"}

    assert _post(ingest_client, ('{"type":"event"}', event)) == 200

    [row] = sink.logs
    assert row.timestamp_unix_nano == 978_307_200_000_000_000
    assert row.partition == LOG_PARTITION


def test_a_v1_standalone_span_item_maps_like_a_transaction_child(
    ingest_client: TestClient, sink: InMemoryRecordSink
) -> None:
    """A `span` item without the v2 content type is one span in the legacy shape."""
    span = {
        "trace_id": "0af7651916cd43dd8448eb211c80319c",
        "span_id": "a1b2c3d4e5f60718",
        "parent_span_id": "b7ad6b7169203331",
        "op": "db.query",
        "description": "SELECT carts",
        "start_timestamp": 1796801400.1,
        "timestamp": 1796801400.2,
        "status": "ok",
        "tags": {"shard": "2"},
        "data": {"db.system": "postgresql", "sentry.release": "web@5.0.2", "sentry.environment": "staging"},
    }

    assert _post(ingest_client, ('{"type":"span"}', span)) == 200

    [row] = sink.spans
    assert (row.name, row.kind, row.status, row.duration_ns) == ("SELECT carts", "client", "ok", 100_000_000)
    assert row.attributes == {"tag.shard": "2", "db.system": "postgresql", "sentry.op": "db.query"}
    assert row.resource == {"service.version": "web@5.0.2", "deployment.environment.name": "staging"}
    assert row.environment == "staging"


def test_client_report_values_are_clamped(ingest_client: TestClient, sink: InMemoryRecordSink) -> None:
    """Quantities, text, entry counts and timestamps from a client report are bounded."""
    entries = [{"reason": "r" * 500, "category": "error", "quantity": 10**12}]
    entries += [{"reason": "x", "category": "span", "quantity": 1}] * 300
    report = {"timestamp": 4102444800, "discarded_events": entries}

    assert _post(ingest_client, ('{"type":"client_report"}', report)) == 200

    assert len(sink.outcomes) == 200
    first = sink.outcomes[0]
    assert (first.reason, first.quantity) == ("r" * 200, 1_000_000)
    assert {outcome.timestamp_unix_nano for outcome in sink.outcomes} == {RECEIVED_UNIX_NANO}


def test_a_log_severity_number_outside_the_otel_range_falls_back_to_its_level(
    ingest_client: TestClient, sink: InMemoryRecordSink
) -> None:
    """Only severity numbers 1 to 24 are kept; anything else uses the level."""
    entries = [
        {"trace_id": TRACE_ID, "body": "low", "level": "warn", "severity_number": 0},
        {"trace_id": TRACE_ID, "body": "high", "level": "error", "severity_number": 99},
        {"trace_id": TRACE_ID, "body": "kept", "level": "error", "severity_number": 24},
    ]

    assert _post(ingest_client, ('{"type":"log"}', {"items": entries})) == 200

    assert [(row.body, row.severity_number) for row in sink.logs] == [("low", 13), ("high", 17), ("kept", 24)]


def test_span_kind_matches_whole_op_segments(ingest_client: TestClient, sink: InMemoryRecordSink) -> None:
    """`db` and `http.client` ops are clients; ops that only share a prefix are internal."""
    ops = ["db", "db.query", "dbt.run", "http.client", "http.client.fetch", "http.clientside"]
    spans = [{"span_id": f"{index + 1:016x}", "start_timestamp": 1796801400, "op": op} for index, op in enumerate(ops)]
    payload = {**_transaction({}, 0), "spans": spans}

    assert _post(ingest_client, ('{"type":"transaction"}', payload)) == 200

    assert [row.kind for row in sink.spans[1:]] == ["client", "client", "internal", "client", "client", "internal"]


def test_log_entries_without_a_trace_id_are_rejected_as_invalid(
    ingest_client: TestClient, sink: InMemoryRecordSink
) -> None:
    """Sentry's log protocol requires a trace id, so entries without one are counted, not stored."""
    entries = [{"body": "orphan"}, {"trace_id": "", "body": "blank"}, {"trace_id": TRACE_ID, "body": "kept"}]

    assert _post(ingest_client, ('{"type":"log"}', {"items": entries})) == 200

    assert [row.body for row in sink.logs] == ["kept"]
    assert sink.outcomes == [_invalid("log_item", 2)]


@pytest.mark.parametrize(
    "entry",
    [{}, {"trace_id": TRACE_ID, "body": "x"}],
    ids=["rejected-entries", "stored-entries"],
)
def test_more_entries_than_the_request_cap_are_refused_whole_with_413(
    ingest_client: TestClient, sink: InMemoryRecordSink, entry: dict[str, object]
) -> None:
    """Stored rows and rejected entries both count toward the cap, and nothing is kept past it."""
    entries = [entry] * (MAX_ITEMS_PER_REQUEST + 1)

    assert _post(ingest_client, ('{"type":"log"}', {"items": entries})) == 413

    assert (sink.logs, sink.outcomes) == ([], [])


def test_entries_up_to_the_request_cap_are_stored(ingest_client: TestClient, sink: InMemoryRecordSink) -> None:
    """Exactly `MAX_ITEMS_PER_REQUEST` rows and rejections together are accepted."""
    entries = [{"trace_id": TRACE_ID, "body": "x"}] * (MAX_ITEMS_PER_REQUEST - 1) + [{}]

    assert _post(ingest_client, ('{"type":"log"}', {"items": entries})) == 200

    assert len(sink.logs) == MAX_ITEMS_PER_REQUEST - 1
    assert sink.outcomes == [_invalid("log_item", 1)]


def test_a_payload_nested_too_deeply_to_parse_is_rejected_as_invalid(
    ingest_client: TestClient, sink: InMemoryRecordSink
) -> None:
    """A payload that exhausts the JSON parser's recursion drops only its own item."""
    envelope = b'{}\n{"type":"event"}\n' + b"[" * 100_000 + b'\n{"type":"event"}\n{"message":"kept"}\n'

    response = ingest_client.post(ENVELOPE_URL, content=envelope, headers=AUTH)

    assert response.status_code == 200
    assert [row.body for row in sink.logs] == ["kept"]
    assert sink.outcomes == [_invalid("error", 1)]
