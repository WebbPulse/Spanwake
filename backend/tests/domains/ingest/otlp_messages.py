"""Protobuf export requests carrying the same data as the JSON fixtures, built field by field."""

from __future__ import annotations

from opentelemetry.proto.collector.logs.v1.logs_service_pb2 import ExportLogsServiceRequest
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest
from opentelemetry.proto.common.v1.common_pb2 import AnyValue, ArrayValue, KeyValue, KeyValueList
from opentelemetry.proto.logs.v1.logs_pb2 import LogRecord, SeverityNumber
from opentelemetry.proto.trace.v1.trace_pb2 import Span, Status


def _string(key: str, value: str) -> KeyValue:
    """Build a string attribute.

    Args:
        key: The attribute key.
        value: The string value.

    Returns:
        The attribute.
    """
    return KeyValue(key=key, value=AnyValue(string_value=value))


def logs_request() -> ExportLogsServiceRequest:
    """Build the protobuf twin of `otlp_logs.json`.

    Returns:
        The logs export request.
    """
    request = ExportLogsServiceRequest()
    resource_logs = request.resource_logs.add()
    resource_logs.resource.attributes.extend(
        [
            _string("service.name", "checkout"),
            _string("deployment.environment.name", "production"),
            KeyValue(key="host.cpu.count", value=AnyValue(int_value=4)),
        ]
    )
    scope_logs = resource_logs.scope_logs.add()
    scope_logs.scope.name = "checkout.payments"
    scope_logs.scope.version = "2.1.0"
    scope_logs.log_records.extend(
        [
            LogRecord(
                time_unix_nano=1_796_801_400_000_000_000,
                observed_time_unix_nano=1_796_801_400_250_000_000,
                severity_number=SeverityNumber.SEVERITY_NUMBER_ERROR,
                severity_text="ERROR",
                body=AnyValue(string_value="card declined"),
                trace_id=bytes.fromhex("5b8efff798038103d269b633813fc60c"),
                span_id=bytes.fromhex("eee19b7ec3c1b174"),
                attributes=[
                    KeyValue(key="payment.retry", value=AnyValue(bool_value=True)),
                    KeyValue(key="payment.amount", value=AnyValue(double_value=12.5)),
                    KeyValue(
                        key="payment.tags",
                        value=AnyValue(
                            array_value=ArrayValue(values=[AnyValue(string_value="visa"), AnyValue(int_value=3)])
                        ),
                    ),
                ],
            ),
            LogRecord(
                observed_time_unix_nano=1_796_806_799_000_000_000,
                severity_number=SeverityNumber.SEVERITY_NUMBER_INFO,
                body=AnyValue(kvlist_value=KeyValueList(values=[_string("order", "A-17")])),
            ),
        ]
    )
    return request


def traces_request() -> ExportTraceServiceRequest:
    """Build the protobuf twin of `otlp_traces.json`.

    Returns:
        The traces export request.
    """
    request = ExportTraceServiceRequest()
    resource_spans = request.resource_spans.add()
    resource_spans.resource.attributes.extend(
        [_string("service.name", "checkout"), _string("deployment.environment", "staging")]
    )
    scope_spans = resource_spans.scope_spans.add()
    scope_spans.scope.name = "opentelemetry.instrumentation.fastapi"
    scope_spans.scope.version = "0.60b0"
    scope_spans.spans.extend(
        [
            Span(
                trace_id=bytes.fromhex("5b8efff798038103d269b633813fc60c"),
                span_id=bytes.fromhex("eee19b7ec3c1b174"),
                trace_state="vendor=1",
                name="POST /checkout",
                kind=Span.SpanKind.SPAN_KIND_SERVER,
                start_time_unix_nano=1_796_801_400_000_000_000,
                end_time_unix_nano=1_796_801_400_250_000_000,
                attributes=[KeyValue(key="http.response.status_code", value=AnyValue(int_value=500))],
                events=[
                    Span.Event(
                        time_unix_nano=1_796_801_400_100_000_000,
                        name="exception",
                        attributes=[_string("exception.type", "CardDeclined")],
                    )
                ],
                links=[
                    Span.Link(
                        trace_id=bytes.fromhex("0af7651916cd43dd8448eb211c80319c"),
                        span_id=bytes.fromhex("b7ad6b7169203331"),
                        attributes=[_string("link.reason", "retry")],
                    )
                ],
                status=Status(code=Status.StatusCode.STATUS_CODE_ERROR, message="card declined"),
            ),
            Span(
                trace_id=bytes.fromhex("5b8efff798038103d269b633813fc60c"),
                span_id=bytes.fromhex("93564f51e1abe1c2"),
                parent_span_id=bytes.fromhex("eee19b7ec3c1b174"),
                name="SELECT orders",
                kind=Span.SpanKind.SPAN_KIND_CLIENT,
                start_time_unix_nano=1_796_801_400_010_000_000,
                end_time_unix_nano=1_796_801_400_030_000_000,
            ),
        ]
    )
    return request
