"""The journeys from ingested logs and spans to finding them through the deployed query engine.

It runs on staging only, where the query routes reach Athena. A production or local run is
read-only, which skips every case marked `e2e_writes`.
"""

from __future__ import annotations

import json
import secrets
import uuid
from datetime import UTC, datetime
from http import HTTPStatus
from typing import TYPE_CHECKING

import pytest

from app.domains.ingest.otlp import decode_logs, decode_traces
from e2e.query import find_log, find_spans
from e2e.tenant import SERVICE_NAME, logs_body, spans_body

if TYPE_CHECKING:
    from e2e.tenant import Tenant

pytestmark = pytest.mark.e2e_writes


def test_an_ingested_log_is_found_by_an_org_scoped_search(tenant: Tenant) -> None:
    """The org's owner finds the record its ingest key sent, with every field it was sent with."""
    message = f"query journey {uuid.uuid4().hex}"
    at = datetime.now(UTC).replace(microsecond=0)

    sent = tenant.send_logs(logs_body([message], at=at))
    if sent.status_code != HTTPStatus.OK:
        pytest.fail(f"POST /v1/logs answered {sent.status_code}.")

    found = find_log(tenant, message, at=at)
    seen = (found.body, found.service, found.project_id, found.severity, found.timestamp_unix_nano)
    wanted = (message, SERVICE_NAME, tenant.project_id, "INFO", int(at.timestamp()) * 1_000_000_000)
    if seen != wanted:
        pytest.fail(f"The search returned {seen} instead of {wanted}.")


def test_a_log_sent_as_protobuf_is_found(tenant: Tenant) -> None:
    """A record in the binary encoding, which SDK exporters use, is stored like a JSON one."""
    message = f"protobuf journey {uuid.uuid4().hex}"
    at = datetime.now(UTC).replace(microsecond=0)

    batch = decode_logs(json.dumps(logs_body([message], at=at)).encode(), "json")
    sent = tenant.send_protobuf("/v1/logs", batch)
    if sent.status_code != HTTPStatus.OK:
        pytest.fail(f"POST /v1/logs answered {sent.status_code} to protobuf.")

    found = find_log(tenant, message, at=at)
    seen = (found.body, found.service, found.project_id, found.severity, found.timestamp_unix_nano)
    wanted = (message, SERVICE_NAME, tenant.project_id, "INFO", int(at.timestamp()) * 1_000_000_000)
    if seen != wanted:
        pytest.fail(f"The search returned {seen} instead of {wanted}.")


def test_a_trace_sent_in_both_encodings_is_found_whole(tenant: Tenant) -> None:
    """One span sent as JSON and one as protobuf are both found under their trace id."""
    trace_id = secrets.token_hex(16)
    json_span, protobuf_span = secrets.token_hex(8), secrets.token_hex(8)
    at = datetime.now(UTC).replace(microsecond=0)

    sent = tenant.send_traces(spans_body(trace_id, {json_span: "sent as json"}, at=at))
    if sent.status_code != HTTPStatus.OK:
        pytest.fail(f"POST /v1/traces answered {sent.status_code} to JSON.")
    batch = decode_traces(json.dumps(spans_body(trace_id, {protobuf_span: "sent as protobuf"}, at=at)).encode(), "json")
    sent = tenant.send_protobuf("/v1/traces", batch)
    if sent.status_code != HTTPStatus.OK:
        pytest.fail(f"POST /v1/traces answered {sent.status_code} to protobuf.")

    found = find_spans(tenant, trace_id, at=at, wanted=2)
    seen = {(span.span_id, span.name, span.service, span.project_id, span.duration_ns) for span in found}
    wanted = {
        (json_span, "sent as json", SERVICE_NAME, tenant.project_id, 1_000_000_000),
        (protobuf_span, "sent as protobuf", SERVICE_NAME, tenant.project_id, 1_000_000_000),
    }
    if seen != wanted:
        pytest.fail(f"The lookup returned {seen} instead of {wanted}.")
