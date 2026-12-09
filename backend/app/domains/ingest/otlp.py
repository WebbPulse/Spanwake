"""OTLP/HTTP wire handling: decoding export requests, normalising them, and encoding replies.

Protobuf and JSON both decode into the generated request messages. OTLP JSON differs from
the canonical protobuf JSON mapping in one way that matters here: trace and span ids are
hex, not base64, so they are rewritten before parsing.
"""

from __future__ import annotations

import base64
import json
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Final, Literal

from fastapi import Response, status
from google.protobuf import json_format
from google.protobuf.message import DecodeError, Message
from google.rpc import code_pb2, status_pb2
from opentelemetry.proto.collector.logs.v1.logs_service_pb2 import ExportLogsServiceRequest
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest

from app.domains.ingest.rows import (
    LogRow,
    SpanEvent,
    SpanKind,
    SpanLink,
    SpanRow,
    SpanStatus,
    partition_key,
    severity_text_for,
)
from app.domains.ingest.values import any_value_to_text, flatten_attributes

if TYPE_CHECKING:
    from collections.abc import Mapping

    from opentelemetry.proto.resource.v1.resource_pb2 import Resource
    from opentelemetry.proto.trace.v1.trace_pb2 import Span

    from app.domains.ingest.ports import Tenancy

WireFormat = Literal["protobuf", "json"]
"""The two OTLP/HTTP body encodings."""

PROTOBUF_MEDIA_TYPE: Final = "application/x-protobuf"
"""The OTLP/HTTP binary protobuf media type."""

JSON_MEDIA_TYPE: Final = "application/json"
"""The OTLP/HTTP JSON media type."""

TRACE_ID_BYTES: Final = 16
"""Length of a W3C trace id."""

SPAN_ID_BYTES: Final = 8
"""Length of a W3C span id."""

UNKNOWN_SERVICE: Final = "unknown_service"
"""The service name OTel prescribes when a resource carries none."""

ENVIRONMENT_ATTRIBUTES: Final = ("deployment.environment.name", "deployment.environment")
"""Resource attributes naming the environment, current semantic convention first."""

_ID_FIELDS: Final = frozenset({"traceId", "spanId", "parentSpanId", "trace_id", "span_id", "parent_span_id"})
"""OTLP JSON fields whose values are hex ids."""

_SPAN_KINDS: Final[tuple[SpanKind, ...]] = ("unspecified", "internal", "server", "client", "producer", "consumer")
"""Span kinds, indexed by their OTLP enum value."""

_SPAN_STATUSES: Final[tuple[SpanStatus, ...]] = ("unset", "ok", "error")
"""Span status codes, indexed by their OTLP enum value."""


class OtlpError(Exception):
    """A request OTLP/HTTP answers with an error status and a `google.rpc.Status` body."""

    def __init__(self, status_code: int, code: int, message: str, *, headers: Mapping[str, str] | None = None) -> None:
        """Describe the error response.

        Args:
            status_code: The HTTP status.
            code: The `google.rpc.Code` value.
            message: A message for the sender.
            headers: Extra response headers, such as Retry-After.
        """
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.headers: dict[str, str] = dict(headers or {})

    def render(self, wire: WireFormat) -> Response:
        """Encode this error as an OTLP/HTTP response.

        Args:
            wire: The body encoding to answer in.

        Returns:
            The error response.
        """
        body = status_pb2.Status(code=self.code, message=self.message)
        return render(body, wire, self.status_code, self.headers)


def bad_request(message: str) -> OtlpError:
    """Build a non-retryable 400 error.

    Args:
        message: What was wrong with the request.

    Returns:
        The error.
    """
    return OtlpError(status.HTTP_400_BAD_REQUEST, code_pb2.INVALID_ARGUMENT, message)


@dataclass(slots=True)
class Normalized[RowT]:
    """The rows an export produced and the items it had to reject.

    Attributes:
        rows: The accepted rows.
        rejected: How many items were rejected.
        reasons: Why, one entry per distinct reason.
    """

    rows: list[RowT] = field(default_factory=list[RowT])
    rejected: int = 0
    reasons: set[str] = field(default_factory=set[str])

    def reject(self, reason: str) -> None:
        """Count one rejected item.

        Args:
            reason: Why it was rejected.
        """
        self.rejected += 1
        self.reasons.add(reason)

    @property
    def error_message(self) -> str:
        """The partial-success message summarising every rejection."""
        return "; ".join(sorted(self.reasons))


@dataclass(frozen=True, slots=True, kw_only=True)
class _ResourceContext:
    """What every row under one resource and scope shares."""

    resource: dict[str, str]
    service: str
    environment: str
    scope_name: str
    scope_version: str


def wire_format(content_type: str) -> WireFormat | None:
    """Pick the body encoding from a Content-Type header.

    Args:
        content_type: The Content-Type header, possibly with parameters.

    Returns:
        The wire format, or None when the media type is not an OTLP one.
    """
    media_type = content_type.split(";", 1)[0].strip().lower()
    if media_type == PROTOBUF_MEDIA_TYPE:
        return "protobuf"
    if media_type == JSON_MEDIA_TYPE:
        return "json"
    return None


def render(message: Message, wire: WireFormat, status_code: int, headers: Mapping[str, str] | None = None) -> Response:
    """Encode a protobuf message as an OTLP/HTTP response body.

    Args:
        message: The message to send.
        wire: The body encoding to answer in.
        status_code: The HTTP status.
        headers: Extra response headers.

    Returns:
        The response.
    """
    if wire == "json":
        content = json_format.MessageToJson(message, indent=None).encode()
        media_type = JSON_MEDIA_TYPE
    else:
        content = message.SerializeToString()
        media_type = PROTOBUF_MEDIA_TYPE
    return Response(content=content, status_code=status_code, media_type=media_type, headers=dict(headers or {}))


def decode_logs(body: bytes, wire: WireFormat) -> ExportLogsServiceRequest:
    """Decode a logs export request.

    Args:
        body: The decoded request body.
        wire: Its encoding.

    Returns:
        The export request.
    """
    message = ExportLogsServiceRequest()
    _decode_into(message, body, wire)
    return message


def decode_traces(body: bytes, wire: WireFormat) -> ExportTraceServiceRequest:
    """Decode a traces export request.

    Args:
        body: The decoded request body.
        wire: Its encoding.

    Returns:
        The export request.
    """
    message = ExportTraceServiceRequest()
    _decode_into(message, body, wire)
    return message


def _decode_into(message: Message, body: bytes, wire: WireFormat) -> None:
    """Parse a body into a message in place.

    Args:
        message: The empty message to fill.
        body: The decoded request body.
        wire: Its encoding.

    Raises:
        OtlpError: A 400 when the body does not parse.
    """
    if wire == "protobuf":
        try:
            message.ParseFromString(body)
        except DecodeError as error:
            reason = "The body is not a valid OTLP protobuf message."
            raise bad_request(reason) from error
        return
    try:
        document: object = json.loads(body)
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        reason = "The body is not valid JSON."
        raise bad_request(reason) from error
    if not isinstance(document, dict):
        reason = "The body must be a JSON object."
        raise bad_request(reason)
    try:
        json_format.ParseDict(_rewrite_ids(document), message, ignore_unknown_fields=True)
    except json_format.ParseError as error:
        reason = f"The body is not a valid OTLP JSON message: {error}"
        raise bad_request(reason) from error


def _hex_ids_to_base64(node: object) -> object:
    """Rewrite OTLP JSON's hex trace and span ids, anywhere in a value, into base64.

    Args:
        node: A parsed JSON value.

    Returns:
        The same value with every id field rewritten.
    """
    if isinstance(node, list):
        return [_hex_ids_to_base64(item) for item in node]
    if isinstance(node, dict):
        return _rewrite_ids(node)
    return node


def _rewrite_ids(node: dict[str, object]) -> dict[str, object]:
    """Rewrite the hex id fields of one JSON object, and of everything inside it, into base64.

    Args:
        node: A parsed JSON object.

    Returns:
        A copy with every id field rewritten, as protobuf JSON expects bytes.

    Raises:
        OtlpError: A 400 when an id field is not hex.
    """
    rewritten: dict[str, object] = {}
    for key, value in node.items():
        if key in _ID_FIELDS and isinstance(value, str):
            try:
                rewritten[key] = base64.b64encode(bytes.fromhex(value)).decode("ascii")
            except ValueError as error:
                reason = f"{key} must be hex."
                raise bad_request(reason) from error
        else:
            rewritten[key] = _hex_ids_to_base64(value)
    return rewritten


def _resource_context(resource: Resource, scope_name: str, scope_version: str) -> _ResourceContext:
    """Extract what rows under one resource and scope share.

    Args:
        resource: The OTLP resource.
        scope_name: The instrumentation scope name.
        scope_version: The instrumentation scope version.

    Returns:
        The shared context.
    """
    attributes = flatten_attributes(resource.attributes)
    environment = next((attributes[name] for name in ENVIRONMENT_ATTRIBUTES if attributes.get(name)), "")
    return _ResourceContext(
        resource=attributes,
        service=attributes.get("service.name") or UNKNOWN_SERVICE,
        environment=environment,
        scope_name=scope_name,
        scope_version=scope_version,
    )


def normalize_logs(export: ExportLogsServiceRequest, tenancy: Tenancy, received_unix_nano: int) -> Normalized[LogRow]:
    """Turn a logs export into log rows, rejecting records that cannot be stored.

    Args:
        export: The decoded export request.
        tenancy: Who sent it.
        received_unix_nano: When it arrived, the timestamp of last resort.

    Returns:
        The rows and the rejections.
    """
    result = Normalized[LogRow]()
    for resource_logs in export.resource_logs:
        for scope_logs in resource_logs.scope_logs:
            context = _resource_context(resource_logs.resource, scope_logs.scope.name, scope_logs.scope.version)
            for record in scope_logs.log_records:
                if len(record.trace_id) not in {0, TRACE_ID_BYTES}:
                    result.reject("log trace_id must be 16 bytes")
                    continue
                if len(record.span_id) not in {0, SPAN_ID_BYTES}:
                    result.reject("log span_id must be 8 bytes")
                    continue
                observed = record.observed_time_unix_nano or received_unix_nano
                timestamp = record.time_unix_nano or observed
                attributes = flatten_attributes(record.attributes)
                if record.event_name:
                    attributes["event.name"] = record.event_name
                result.rows.append(
                    LogRow(
                        tenant_id=tenancy.tenant_id,
                        project_id=tenancy.project_id,
                        retention_days=tenancy.retention_days,
                        partition=partition_key(
                            retention_days=tenancy.retention_days,
                            tenant_id=tenancy.tenant_id,
                            signal=LogRow.signal,
                            timestamp_unix_nano=timestamp,
                        ),
                        timestamp_unix_nano=timestamp,
                        observed_timestamp_unix_nano=observed,
                        service=context.service,
                        environment=context.environment,
                        severity_number=record.severity_number,
                        severity_text=record.severity_text or severity_text_for(record.severity_number),
                        body=any_value_to_text(record.body),
                        trace_id=record.trace_id.hex(),
                        span_id=record.span_id.hex(),
                        scope_name=context.scope_name,
                        scope_version=context.scope_version,
                        attributes=attributes,
                        resource=context.resource,
                    )
                )
    return result


def normalize_traces(export: ExportTraceServiceRequest, tenancy: Tenancy) -> Normalized[SpanRow]:
    """Turn a traces export into span rows, rejecting spans that cannot be stored.

    Args:
        export: The decoded export request.
        tenancy: Who sent it.

    Returns:
        The rows and the rejections.
    """
    result = Normalized[SpanRow]()
    for resource_spans in export.resource_spans:
        for scope_spans in resource_spans.scope_spans:
            context = _resource_context(resource_spans.resource, scope_spans.scope.name, scope_spans.scope.version)
            for span in scope_spans.spans:
                reason = _span_rejection(span)
                if reason is not None:
                    result.reject(reason)
                    continue
                result.rows.append(_span_row(span, context, tenancy))
    return result


def _span_rejection(span: Span) -> str | None:
    """Say why a span cannot be stored, if it cannot.

    Args:
        span: The OTLP span.

    Returns:
        The reason, or None when the span is storable.
    """
    if len(span.trace_id) != TRACE_ID_BYTES or not any(span.trace_id):
        return "span trace_id must be 16 non-zero bytes"
    if len(span.span_id) != SPAN_ID_BYTES or not any(span.span_id):
        return "span span_id must be 8 non-zero bytes"
    if len(span.parent_span_id) not in {0, SPAN_ID_BYTES}:
        return "span parent_span_id must be 8 bytes"
    if not span.start_time_unix_nano:
        return "span start time is required"
    return None


def _span_row(span: Span, context: _ResourceContext, tenancy: Tenancy) -> SpanRow:
    """Build the row for one storable span.

    Args:
        span: The OTLP span, already checked by `_span_rejection`.
        context: Its resource and scope.
        tenancy: Who sent it.

    Returns:
        The span row.
    """
    start = span.start_time_unix_nano
    end = span.end_time_unix_nano
    return SpanRow(
        tenant_id=tenancy.tenant_id,
        project_id=tenancy.project_id,
        retention_days=tenancy.retention_days,
        partition=partition_key(
            retention_days=tenancy.retention_days,
            tenant_id=tenancy.tenant_id,
            signal=SpanRow.signal,
            timestamp_unix_nano=start,
        ),
        timestamp_unix_nano=start,
        end_timestamp_unix_nano=end,
        duration_ns=max(end - start, 0),
        service=context.service,
        environment=context.environment,
        trace_id=span.trace_id.hex(),
        span_id=span.span_id.hex(),
        parent_span_id=span.parent_span_id.hex(),
        trace_state=span.trace_state,
        name=span.name,
        kind=_SPAN_KINDS[span.kind] if 0 <= span.kind < len(_SPAN_KINDS) else "unspecified",
        status=_SPAN_STATUSES[span.status.code] if 0 <= span.status.code < len(_SPAN_STATUSES) else "unset",
        status_message=span.status.message,
        scope_name=context.scope_name,
        scope_version=context.scope_version,
        attributes=flatten_attributes(span.attributes),
        resource=context.resource,
        events=tuple(
            SpanEvent(
                timestamp_unix_nano=event.time_unix_nano,
                name=event.name,
                attributes=flatten_attributes(event.attributes),
            )
            for event in span.events
        ),
        links=tuple(
            SpanLink(
                trace_id=link.trace_id.hex(),
                span_id=link.span_id.hex(),
                trace_state=link.trace_state,
                attributes=flatten_attributes(link.attributes),
            )
            for link in span.links
        ),
    )
