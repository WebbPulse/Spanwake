"""Sentry envelope items become the same log and span rows OTLP produces."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Final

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

LOG_PARTITION: Final = "ret=90/tenant=01TENANT/signal=logs/dt=2026-12-09/hour=07"
"""Where log rows from the fixtures land."""

SPAN_PARTITION: Final = "ret=90/tenant=01TENANT/signal=spans/dt=2026-12-09/hour=07"
"""Where span rows from the fixtures land."""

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
        "sentry.event_id": "0f1e2d3c4b5a69788796a5b4c3d2e1f0",
        "db.system": "postgresql",
        "sentry.op": "db.query",
    },
    resource=TRANSACTION_RESOURCE,
    events=(),
    links=(),
)
"""The child span the transaction's database span becomes."""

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
    """Every storable item maps; malformed entries and unsupported item types are dropped."""
    response = ingest_client.post(
        ENVELOPE_URL,
        content=fixture_bytes("sentry_mixed.envelope"),
        headers={**AUTH, "Content-Type": "application/x-sentry-envelope"},
    )

    assert response.status_code == 200
    assert response.json() == {"id": "0f1e2d3c4b5a69788796a5b4c3d2e1f0"}
    assert sink.spans == [ROOT_SPAN, CHILD_SPAN, V2_SPAN]
    assert sink.logs == [LOG_ITEM_ROW]
    assert sink.outcomes == []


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
    """Bad ids, missing start times and non-JSON payloads drop only their own item."""
    envelope = (
        b"{}\n"
        b'{"type":"event"}\nnot json\n'
        b'{"type":"event"}\n{"contexts":{"trace":{"trace_id":"00000000000000000000000000000000"}}}\n'
        b'{"type":"transaction"}\n{"contexts":{"trace":{"trace_id":"0af7651916cd43dd8448eb211c80319c",'
        b'"span_id":"b7ad6b7169203331"}},"start_timestamp":1e300}\n'
        b'{"type":"span"}\n{"trace_id":"0af7651916cd43dd8448eb211c80319c","span_id":"a1b2c3d4e5f60718",'
        b'"start_timestamp":1796801400,"status":"error","is_segment":true}\n'
        b'{"type":"client_report"}\n{"discarded_events":[{"reason":"x","category":"y","quantity":true}]}\n'
    )

    response = ingest_client.post(ENVELOPE_URL, content=envelope, headers=AUTH)

    assert response.status_code == 200
    assert sink.logs == []
    assert sink.outcomes == []
    [span] = sink.spans
    assert (span.status, span.attributes, span.end_timestamp_unix_nano) == (
        "error",
        {"sentry.is_segment": "true"},
        1_796_801_400_000_000_000,
    )
