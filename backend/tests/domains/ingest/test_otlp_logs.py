"""`POST /v1/logs`: OTLP log exports become partitioned log rows."""

from __future__ import annotations

import gzip
from typing import TYPE_CHECKING, Final

import pytest
from opentelemetry.proto.collector.logs.v1.logs_service_pb2 import ExportLogsServiceResponse
from opentelemetry.proto.common.v1.common_pb2 import AnyValue, KeyValue, KeyValueList
from opentelemetry.proto.logs.v1.logs_pb2 import LogRecord

from app.domains.ingest.dependencies import MAX_ATTRIBUTE_VALUE_BYTES, MAX_ATTRIBUTES_PER_ITEM, MAX_LOG_BODY_BYTES
from app.domains.ingest.rows import LogRow
from tests.domains.ingest.conftest import INGEST_KEY, RECEIVED_UNIX_NANO, fixture_bytes
from tests.domains.ingest.otlp_messages import logs_request

if TYPE_CHECKING:
    from fastapi.testclient import TestClient

    from app.domains.ingest.memory import InMemoryRecordSink

PROTOBUF: Final = {"Content-Type": "application/x-protobuf", "Authorization": f"Bearer {INGEST_KEY}"}
"""Headers for an authenticated protobuf export."""

JSON: Final = {"Content-Type": "application/json", "Authorization": f"Bearer {INGEST_KEY}"}
"""Headers for an authenticated JSON export."""

RESOURCE: Final = {
    "service.name": "checkout",
    "deployment.environment.name": "production",
    "host.cpu.count": "4",
}
"""The fixtures' resource attributes, flattened."""

EXPECTED_ROWS: Final = [
    LogRow(
        tenant_id="01TENANT",
        project_id="01PROJECT",
        retention_days=90,
        partition="ret=90/tenant=01TENANT/signal=logs/dt=2026-12-09/hour=10",
        timestamp_unix_nano=1_796_801_400_000_000_000,
        observed_timestamp_unix_nano=1_796_801_400_250_000_000,
        service="checkout",
        environment="production",
        severity_number=17,
        severity_text="ERROR",
        body="card declined",
        trace_id="5b8efff798038103d269b633813fc60c",
        span_id="eee19b7ec3c1b174",
        scope_name="checkout.payments",
        scope_version="2.1.0",
        attributes={"payment.retry": "true", "payment.amount": "12.5", "payment.tags": '["visa",3]'},
        resource=RESOURCE,
    ),
    LogRow(
        tenant_id="01TENANT",
        project_id="01PROJECT",
        retention_days=90,
        partition="ret=90/tenant=01TENANT/signal=logs/dt=2026-12-09/hour=10",
        timestamp_unix_nano=1_796_806_799_000_000_000,
        observed_timestamp_unix_nano=1_796_806_799_000_000_000,
        service="checkout",
        environment="production",
        severity_number=9,
        severity_text="INFO",
        body='{"order":"A-17"}',
        trace_id="",
        span_id="",
        scope_name="checkout.payments",
        scope_version="2.1.0",
        attributes={},
        resource=RESOURCE,
    ),
]
"""The rows both fixtures normalise to."""


def test_protobuf_export_is_stored_and_answered_in_protobuf(
    ingest_client: TestClient, sink: InMemoryRecordSink
) -> None:
    """A protobuf export answers an empty protobuf response and stores every record."""
    response = ingest_client.post("/v1/logs", content=logs_request().SerializeToString(), headers=PROTOBUF)

    assert response.status_code == 200
    assert response.headers["content-type"] == "application/x-protobuf"
    assert not ExportLogsServiceResponse.FromString(response.content).HasField("partial_success")
    assert sink.logs == EXPECTED_ROWS


def test_json_export_is_stored_and_answered_in_json(ingest_client: TestClient, sink: InMemoryRecordSink) -> None:
    """A JSON export with hex ids, string enums and unknown fields stores the same rows."""
    response = ingest_client.post("/v1/logs", content=fixture_bytes("otlp_logs.json"), headers=JSON)

    assert response.status_code == 200
    assert response.headers["content-type"] == "application/json"
    assert response.json() == {}
    assert sink.logs == EXPECTED_ROWS


@pytest.mark.parametrize("encoding", ["gzip", "x-gzip"])
def test_gzip_bodies_are_decoded(ingest_client: TestClient, sink: InMemoryRecordSink, encoding: str) -> None:
    """A gzip-encoded body is decoded before parsing."""
    body = gzip.compress(logs_request().SerializeToString())

    response = ingest_client.post("/v1/logs", content=body, headers={**PROTOBUF, "Content-Encoding": encoding})

    assert response.status_code == 200
    assert sink.logs == EXPECTED_ROWS


def test_invalid_records_are_rejected_as_partial_success(ingest_client: TestClient, sink: InMemoryRecordSink) -> None:
    """Records with a malformed id are counted in partial_success and the rest are stored."""
    request = logs_request()
    records = request.resource_logs[0].scope_logs[0].log_records
    records.append(LogRecord(trace_id=b"short", body=records[0].body))
    records.append(LogRecord(span_id=b"short", body=records[0].body))

    response = ingest_client.post("/v1/logs", content=request.SerializeToString(), headers=PROTOBUF)

    assert response.status_code == 200
    partial = ExportLogsServiceResponse.FromString(response.content).partial_success
    assert partial.rejected_log_records == 2
    assert partial.error_message == "log span_id must be 8 bytes; log trace_id must be 16 bytes"
    assert sink.logs == EXPECTED_ROWS


def test_attributes_past_the_cap_are_dropped_with_a_warning(
    ingest_client: TestClient, sink: InMemoryRecordSink
) -> None:
    """Only the first 128 attributes of a record are kept, and a JSON sender is warned without a rejection."""
    attributes = ",".join(f'{{"key":"k{index}","value":{{"intValue":"{index}"}}}}' for index in range(200))
    body = f'{{"resourceLogs":[{{"scopeLogs":[{{"logRecords":[{{"attributes":[{attributes}]}}]}}]}}]}}'.encode()

    response = ingest_client.post("/v1/logs", content=body, headers=JSON)

    assert response.status_code == 200
    assert response.json() == {"partialSuccess": {"errorMessage": "attributes past 128 per item were dropped"}}
    [row] = sink.logs
    assert row.attributes == {f"k{index}": str(index) for index in range(MAX_ATTRIBUTES_PER_ITEM)}


def test_long_attribute_values_are_truncated(ingest_client: TestClient, sink: InMemoryRecordSink) -> None:
    """Attribute values, resource ones included, are cut at 16 KiB of UTF-8 without splitting a character."""
    request = logs_request()
    request.resource_logs[0].resource.attributes.append(
        KeyValue(key="huge", value=AnyValue(string_value="r" * 100_000))
    )
    record = request.resource_logs[0].scope_logs[0].log_records[0]
    record.attributes.append(KeyValue(key="wide", value=AnyValue(string_value="a" + "\u00e9" * 10_000)))
    record.attributes.append(KeyValue(key="fits", value=AnyValue(string_value="f" * 5_000)))

    response = ingest_client.post("/v1/logs", content=request.SerializeToString(), headers=PROTOBUF)

    assert response.status_code == 200
    assert not ExportLogsServiceResponse.FromString(response.content).HasField("partial_success")
    first = sink.logs[0]
    assert first.resource["huge"] == "r" * MAX_ATTRIBUTE_VALUE_BYTES
    assert first.attributes["fits"] == "f" * 5_000
    assert first.attributes["wide"] == "a" + "\u00e9" * ((MAX_ATTRIBUTE_VALUE_BYTES - 1) // 2)


def test_a_resource_is_flattened_once_and_shared_by_every_row_under_it(
    ingest_client: TestClient, sink: InMemoryRecordSink
) -> None:
    """Rows under one resource, across scopes, share one resource map rather than each holding a copy."""
    request = logs_request()
    resource_logs = request.resource_logs[0]
    second_scope = resource_logs.scope_logs.add()
    second_scope.scope.name = "checkout.ledger"
    second_scope.log_records.append(LogRecord(body=AnyValue(string_value="posted")))

    response = ingest_client.post("/v1/logs", content=request.SerializeToString(), headers=PROTOBUF)

    assert response.status_code == 200
    first, second, third = sink.logs
    assert third.scope_name == "checkout.ledger"
    assert first.resource is second.resource
    assert first.resource is third.resource
    assert dict(third.resource) == RESOURCE


def test_long_string_bodies_are_truncated_with_a_warning(ingest_client: TestClient, sink: InMemoryRecordSink) -> None:
    """A string body is cut at 16 KiB of UTF-8, and the sender is warned without a rejection."""
    request = logs_request()
    request.resource_logs[0].scope_logs[0].log_records[0].body.string_value = "b" * 100_000

    response = ingest_client.post("/v1/logs", content=request.SerializeToString(), headers=PROTOBUF)

    assert response.status_code == 200
    partial = ExportLogsServiceResponse.FromString(response.content).partial_success
    assert partial.rejected_log_records == 0
    assert partial.error_message == "log bodies past 16384 bytes were truncated"
    assert sink.logs[0].body == "b" * MAX_LOG_BODY_BYTES
    assert sink.logs[1].body == '{"order":"A-17"}'


def test_long_structured_bodies_are_truncated_after_serialising(
    ingest_client: TestClient, sink: InMemoryRecordSink
) -> None:
    """A structured body is JSON-encoded first, then cut at 16 KiB."""
    request = logs_request()
    body = request.resource_logs[0].scope_logs[0].log_records[1].body
    body.CopyFrom(
        AnyValue(kvlist_value=KeyValueList(values=[KeyValue(key="blob", value=AnyValue(string_value="x" * 50_000))]))
    )

    response = ingest_client.post("/v1/logs", content=request.SerializeToString(), headers=PROTOBUF)

    assert response.status_code == 200
    assert len(sink.logs[1].body.encode()) == MAX_LOG_BODY_BYTES
    assert sink.logs[1].body.startswith('{"blob":"xxx')
    partial = ExportLogsServiceResponse.FromString(response.content).partial_success
    assert partial.error_message == "log bodies past 16384 bytes were truncated"


def test_all_zero_ids_are_stored_as_empty(ingest_client: TestClient, sink: InMemoryRecordSink) -> None:
    """A record whose trace and span ids are all zero is stored as uncorrelated."""
    request = logs_request()
    record = request.resource_logs[0].scope_logs[0].log_records[0]
    record.trace_id = bytes(16)
    record.span_id = bytes(8)

    response = ingest_client.post("/v1/logs", content=request.SerializeToString(), headers=PROTOBUF)

    assert response.status_code == 200
    assert (sink.logs[0].trace_id, sink.logs[0].span_id) == ("", "")


def test_records_without_any_timestamp_use_the_arrival_time(
    ingest_client: TestClient, sink: InMemoryRecordSink
) -> None:
    """A bare record is stamped by arrival, and its bytes, empty and event-name attributes kept."""
    body = (
        b'{"resourceLogs":[{"scopeLogs":[{"logRecords":[{"body":{"stringValue":"hi"},'
        b'"eventName":"order.placed","attributes":[{"key":"raw","value":{"bytesValue":"AAE="}},'
        b'{"key":"empty","value":{}}]}]}]}]}'
    )

    response = ingest_client.post("/v1/logs", content=body, headers=JSON)

    assert response.status_code == 200
    [row] = sink.logs
    assert row.attributes == {"raw": "AAE=", "empty": "", "event.name": "order.placed"}
    assert row.timestamp_unix_nano == RECEIVED_UNIX_NANO
    assert row.observed_timestamp_unix_nano == RECEIVED_UNIX_NANO
    assert row.partition == "ret=90/tenant=01TENANT/signal=logs/dt=2026-12-09/hour=10"
    assert row.service == "unknown_service"
    assert row.environment == ""


def test_an_export_with_no_records_writes_nothing(ingest_client: TestClient, sink: InMemoryRecordSink) -> None:
    """An empty export succeeds without touching the sink."""
    sink.unavailable = True

    response = ingest_client.post("/v1/logs", content=b"{}", headers=JSON)

    assert response.status_code == 200
    assert sink.logs == []
