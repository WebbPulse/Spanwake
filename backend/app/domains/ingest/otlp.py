"""OTLP/HTTP wire handling: decoding export requests, normalising them, and encoding replies.

Protobuf and JSON both decode into the generated request messages. OTLP JSON differs from
the canonical protobuf JSON mapping in one way that matters here: trace and span ids are
hex, not base64, so they are rewritten before parsing.
"""

from __future__ import annotations

import base64
import json
import re
from dataclasses import dataclass, field, replace
from itertools import islice
from types import MappingProxyType
from typing import TYPE_CHECKING, Final, Literal

from fastapi import Response, status
from google.protobuf import json_format
from google.protobuf.message import DecodeError, Message
from google.rpc import code_pb2, status_pb2
from opentelemetry.proto.collector.logs.v1.logs_service_pb2 import ExportLogsServiceRequest
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest

from app.domains.ingest.dependencies import (
    MAX_ATTRIBUTES_PER_ITEM,
    MAX_EVENTS_PER_SPAN,
    MAX_ITEMS_PER_REQUEST,
    MAX_LINKS_PER_SPAN,
    MAX_LOG_BODY_BYTES,
    MAX_ROW_BYTES_PER_REQUEST,
)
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
from app.domains.ingest.values import (
    any_value_to_text,
    attribute_bytes,
    flatten_attributes,
    text_bytes,
    truncate_text,
)

if TYPE_CHECKING:
    from collections.abc import Collection, Mapping

    from opentelemetry.proto.common.v1.common_pb2 import InstrumentationScope, KeyValue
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

_TRACE_ID_PATTERN: Final = re.compile(f"(?:[0-9a-fA-F]{{{TRACE_ID_BYTES * 2}}})?")
"""An OTLP JSON trace id: empty, or hex of exactly the id's length in either case."""

_SPAN_ID_PATTERN: Final = re.compile(f"(?:[0-9a-fA-F]{{{SPAN_ID_BYTES * 2}}})?")
"""An OTLP JSON span id: empty, or hex of exactly the id's length in either case."""

_ID_PATTERNS: Final = {
    "traceId": _TRACE_ID_PATTERN,
    "trace_id": _TRACE_ID_PATTERN,
    "spanId": _SPAN_ID_PATTERN,
    "span_id": _SPAN_ID_PATTERN,
    "parentSpanId": _SPAN_ID_PATTERN,
    "parent_span_id": _SPAN_ID_PATTERN,
}
"""OTLP JSON fields whose values are hex ids, each with the form it must take."""

ATTRIBUTES_DROPPED: Final = f"attributes past {MAX_ATTRIBUTES_PER_ITEM} per item were dropped"
"""The partial-success warning sent when an item carried more attributes than are kept."""

LOG_BODIES_TRUNCATED: Final = f"log bodies past {MAX_LOG_BODY_BYTES} bytes were truncated"
"""The partial-success warning sent when a log body was cut to the cap."""

SPAN_EVENTS_DROPPED: Final = f"span events past {MAX_EVENTS_PER_SPAN} per span were dropped"
"""The partial-success warning, after a count, sent when spans carried more events than are kept."""

SPAN_LINKS_DROPPED: Final = f"span links past {MAX_LINKS_PER_SPAN} per span were dropped"
"""The partial-success warning, after a count, sent when spans carried more links than are kept."""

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


def check_item_count(count: int, items: str) -> None:
    """Refuse a request that carries more items than one request may.

    Args:
        count: How many items the request carries.
        items: What the items are, such as `log records`.

    Raises:
        OtlpError: A 413 when `count` is over `MAX_ITEMS_PER_REQUEST`.
    """
    if count > MAX_ITEMS_PER_REQUEST:
        message = f"The request carries {count} {items}; at most {MAX_ITEMS_PER_REQUEST} are accepted per request."
        raise OtlpError(status.HTTP_413_CONTENT_TOO_LARGE, code_pb2.INVALID_ARGUMENT, message)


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
        reasons: Why, one entry per distinct reason, plus any warnings about accepted items.
        dropped: How many parts of accepted items were dropped, by warning.
        row_bytes: The attribute and body bytes the rows carry so far, a resource's once per row.
    """

    rows: list[RowT] = field(default_factory=list[RowT])
    rejected: int = 0
    reasons: set[str] = field(default_factory=set[str])
    dropped: dict[str, int] = field(default_factory=dict[str, int])
    row_bytes: int = 0

    def reject(self, reason: str) -> None:
        """Count one rejected item.

        Args:
            reason: Why it was rejected.
        """
        self.rejected += 1
        self.reasons.add(reason)

    def warn(self, warning: str) -> None:
        """Note something changed in an accepted item without rejecting it.

        Args:
            warning: What was changed.
        """
        self.reasons.add(warning)

    def drop(self, warning: str, count: int) -> None:
        """Count parts of an accepted item dropped under a cap, without rejecting the item.

        Args:
            warning: What was dropped, such as `SPAN_EVENTS_DROPPED`.
            count: How many were dropped.
        """
        self.dropped[warning] = self.dropped.get(warning, 0) + count

    def charge(self, size: int) -> None:
        """Count bytes a row will carry against the request's budget.

        Args:
            size: The UTF-8 bytes being added.

        Raises:
            OtlpError: A 413 once the rows carry more than `MAX_ROW_BYTES_PER_REQUEST`.
        """
        self.row_bytes += size
        if self.row_bytes > MAX_ROW_BYTES_PER_REQUEST:
            message = (
                f"The request's rows carry more than {MAX_ROW_BYTES_PER_REQUEST} attribute and body bytes, "
                "counting resource attributes once per row; send fewer items per request or a smaller resource."
            )
            raise OtlpError(status.HTTP_413_CONTENT_TOO_LARGE, code_pb2.INVALID_ARGUMENT, message)

    @property
    def error_message(self) -> str:
        """The partial-success message summarising every rejection, warning and drop count."""
        counted = {f"{count} {warning}" for warning, count in self.dropped.items()}
        return "; ".join(sorted(self.reasons | counted))

    def cap(self, attributes: Collection[KeyValue]) -> dict[str, str]:
        """Flatten attributes under the per-item caps, warning when some are dropped, without charging them.

        Args:
            attributes: The OTLP attributes.

        Returns:
            The capped string map.
        """
        if len(attributes) > MAX_ATTRIBUTES_PER_ITEM:
            self.warn(ATTRIBUTES_DROPPED)
        return flatten_attributes(attributes)

    def flatten(self, attributes: Collection[KeyValue]) -> dict[str, str]:
        """Flatten one item's attributes under the caps and charge them to the request's budget.

        Args:
            attributes: The OTLP attributes.

        Returns:
            The capped string map.

        Raises:
            OtlpError: A 413 when the request passes `MAX_ROW_BYTES_PER_REQUEST`.
        """
        flattened = self.cap(attributes)
        self.charge(attribute_bytes(flattened))
        return flattened

    def body(self, text: str) -> str:
        """Cut a log body to `MAX_LOG_BODY_BYTES`, warning when it was longer, and charge it.

        Args:
            text: The body's text form, structured bodies already JSON-encoded.

        Returns:
            The body as stored.

        Raises:
            OtlpError: A 413 when the request passes `MAX_ROW_BYTES_PER_REQUEST`.
        """
        stored = truncate_text(text, MAX_LOG_BODY_BYTES)
        if len(stored) != len(text):
            self.warn(LOG_BODIES_TRUNCATED)
        self.charge(text_bytes(stored))
        return stored


@dataclass(frozen=True, slots=True, kw_only=True)
class _ResourceContext:
    """What every row under one resource and scope shares; the resource is flattened once for all its scopes.

    Attributes:
        resource: The read-only flattened attributes every row under the resource references.
        resource_bytes: Their stored size, charged once per row.
        service: The resource's `service.name`.
        environment: The resource's deployment environment, or empty.
        scope_name: The instrumentation scope name.
        scope_version: The instrumentation scope version.
    """

    resource: Mapping[str, str]
    resource_bytes: int
    service: str
    environment: str
    scope_name: str = ""
    scope_version: str = ""

    def for_scope(self, scope: InstrumentationScope) -> _ResourceContext:
        """Pair this resource with one of its scopes, sharing the resource map.

        Args:
            scope: The OTLP instrumentation scope.

        Returns:
            The context for rows under that scope.
        """
        return replace(self, scope_name=scope.name, scope_version=scope.version)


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
    except (ValueError, RecursionError) as error:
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
    except RecursionError as error:
        reason = "The body is nested too deeply."
        raise bad_request(reason) from error


def _hex_ids_to_base64(node: object) -> object:
    """Rewrite OTLP JSON's hex trace and span ids, anywhere in a value, into base64.

    Args:
        node: A parsed JSON value.

    Returns:
        The same value with every id field rewritten.

    Raises:
        OtlpError: A 400 when an id field is not hex of its id's length.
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
        OtlpError: A 400 when an id field is not hex of its id's length.
    """
    rewritten: dict[str, object] = {}
    for key, value in node.items():
        pattern = _ID_PATTERNS.get(key)
        if pattern is not None and isinstance(value, str):
            if pattern.fullmatch(value) is None:
                reason = f"{key} must be empty or hex of the id's exact length."
                raise bad_request(reason)
            rewritten[key] = base64.b64encode(bytes.fromhex(value)).decode("ascii")
        else:
            rewritten[key] = _hex_ids_to_base64(value)
    return rewritten


def _hex_id(raw: bytes) -> str:
    """Render a trace or span id as hex, storing an all-zero id as empty, as OTel defines it invalid.

    Args:
        raw: The id bytes.

    Returns:
        The lower-case hex id, or empty when every byte is zero.
    """
    return raw.hex() if any(raw) else ""


def _resource_context[RowT](resource: Resource, result: Normalized[RowT]) -> _ResourceContext:
    """Flatten a resource once into what every row under it shares.

    Args:
        resource: The OTLP resource.
        result: The export's result, warned when the resource's attributes are capped.

    Returns:
        The shared context.
    """
    attributes = result.cap(resource.attributes)
    environment = next((attributes[name] for name in ENVIRONMENT_ATTRIBUTES if attributes.get(name)), "")
    return _ResourceContext(
        resource=MappingProxyType(attributes),
        resource_bytes=attribute_bytes(attributes),
        service=attributes.get("service.name") or UNKNOWN_SERVICE,
        environment=environment,
    )


def normalize_logs(export: ExportLogsServiceRequest, tenancy: Tenancy, received_unix_nano: int) -> Normalized[LogRow]:
    """Turn a logs export into log rows, rejecting records that cannot be stored.

    Args:
        export: The decoded export request.
        tenancy: Who sent it.
        received_unix_nano: When it arrived, which picks every row's partition and is the timestamp of last resort.

    Returns:
        The rows and the rejections.

    Raises:
        OtlpError: A 413 when the export carries more than `MAX_ITEMS_PER_REQUEST` records, or its rows more
            than `MAX_ROW_BYTES_PER_REQUEST`.
    """
    check_item_count(
        sum(len(scope.log_records) for resource in export.resource_logs for scope in resource.scope_logs),
        "log records",
    )
    partition = partition_key(
        retention_days=tenancy.retention_days,
        tenant_id=tenancy.tenant_id,
        signal=LogRow.signal,
        timestamp_unix_nano=received_unix_nano,
    )
    result = Normalized[LogRow]()
    for resource_logs in export.resource_logs:
        resource_context = _resource_context(resource_logs.resource, result)
        for scope_logs in resource_logs.scope_logs:
            context = resource_context.for_scope(scope_logs.scope)
            for record in scope_logs.log_records:
                if len(record.trace_id) not in {0, TRACE_ID_BYTES}:
                    result.reject("log trace_id must be 16 bytes")
                    continue
                if len(record.span_id) not in {0, SPAN_ID_BYTES}:
                    result.reject("log span_id must be 8 bytes")
                    continue
                observed = record.observed_time_unix_nano or received_unix_nano
                timestamp = record.time_unix_nano or observed
                result.charge(context.resource_bytes)
                attributes = result.flatten(record.attributes)
                if record.event_name:
                    attributes["event.name"] = record.event_name
                result.rows.append(
                    LogRow(
                        tenant_id=tenancy.tenant_id,
                        project_id=tenancy.project_id,
                        retention_days=tenancy.retention_days,
                        partition=partition,
                        timestamp_unix_nano=timestamp,
                        observed_timestamp_unix_nano=observed,
                        service=context.service,
                        environment=context.environment,
                        severity_number=record.severity_number,
                        severity_text=record.severity_text or severity_text_for(record.severity_number),
                        body=result.body(any_value_to_text(record.body)),
                        trace_id=_hex_id(record.trace_id),
                        span_id=_hex_id(record.span_id),
                        scope_name=context.scope_name,
                        scope_version=context.scope_version,
                        attributes=attributes,
                        resource=context.resource,
                    )
                )
    return result


def normalize_traces(
    export: ExportTraceServiceRequest, tenancy: Tenancy, received_unix_nano: int
) -> Normalized[SpanRow]:
    """Turn a traces export into span rows, rejecting spans that cannot be stored.

    Args:
        export: The decoded export request.
        tenancy: Who sent it.
        received_unix_nano: When it arrived, which picks every row's partition.

    Returns:
        The rows and the rejections.

    Raises:
        OtlpError: A 413 when the export carries more than `MAX_ITEMS_PER_REQUEST` spans, or its rows more
            than `MAX_ROW_BYTES_PER_REQUEST`.
    """
    check_item_count(
        sum(len(scope.spans) for resource in export.resource_spans for scope in resource.scope_spans), "spans"
    )
    partition = partition_key(
        retention_days=tenancy.retention_days,
        tenant_id=tenancy.tenant_id,
        signal=SpanRow.signal,
        timestamp_unix_nano=received_unix_nano,
    )
    result = Normalized[SpanRow]()
    for resource_spans in export.resource_spans:
        resource_context = _resource_context(resource_spans.resource, result)
        for scope_spans in resource_spans.scope_spans:
            context = resource_context.for_scope(scope_spans.scope)
            for span in scope_spans.spans:
                reason = _span_rejection(span)
                if reason is not None:
                    result.reject(reason)
                    continue
                result.charge(context.resource_bytes)
                result.rows.append(_span_row(span, context, tenancy, partition, result))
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


def _span_row(
    span: Span, context: _ResourceContext, tenancy: Tenancy, partition: str, result: Normalized[SpanRow]
) -> SpanRow:
    """Build the row for one storable span.

    Args:
        span: The OTLP span, already checked by `_span_rejection`.
        context: Its resource and scope.
        tenancy: Who sent it.
        partition: The storage prefix the export lands under.
        result: The export's result, warned when the span's attributes, events or links are capped.

    Returns:
        The span row.

    Raises:
        OtlpError: A 413 when the request passes `MAX_ROW_BYTES_PER_REQUEST`.
    """
    start = span.start_time_unix_nano
    end = span.end_time_unix_nano
    return SpanRow(
        tenant_id=tenancy.tenant_id,
        project_id=tenancy.project_id,
        retention_days=tenancy.retention_days,
        partition=partition,
        timestamp_unix_nano=start,
        end_timestamp_unix_nano=end,
        duration_ns=max(end - start, 0),
        service=context.service,
        environment=context.environment,
        trace_id=span.trace_id.hex(),
        span_id=span.span_id.hex(),
        parent_span_id=_hex_id(span.parent_span_id),
        trace_state=span.trace_state,
        name=span.name,
        kind=_SPAN_KINDS[span.kind] if 0 <= span.kind < len(_SPAN_KINDS) else "unspecified",
        status=_SPAN_STATUSES[span.status.code] if 0 <= span.status.code < len(_SPAN_STATUSES) else "unset",
        status_message=span.status.message,
        scope_name=context.scope_name,
        scope_version=context.scope_version,
        attributes=result.flatten(span.attributes),
        resource=context.resource,
        events=_span_events(span, result),
        links=_span_links(span, result),
    )


def _span_events(span: Span, result: Normalized[SpanRow]) -> tuple[SpanEvent, ...]:
    """Keep a span's first `MAX_EVENTS_PER_SPAN` events, counting the rest as dropped.

    Args:
        span: The OTLP span.
        result: The export's result, which counts drops and charges attributes.

    Returns:
        The kept events.

    Raises:
        OtlpError: A 413 when the request passes `MAX_ROW_BYTES_PER_REQUEST`.
    """
    if len(span.events) > MAX_EVENTS_PER_SPAN:
        result.drop(SPAN_EVENTS_DROPPED, len(span.events) - MAX_EVENTS_PER_SPAN)
    return tuple(
        SpanEvent(
            timestamp_unix_nano=event.time_unix_nano, name=event.name, attributes=result.flatten(event.attributes)
        )
        for event in islice(span.events, MAX_EVENTS_PER_SPAN)
    )


def _span_links(span: Span, result: Normalized[SpanRow]) -> tuple[SpanLink, ...]:
    """Keep a span's first `MAX_LINKS_PER_SPAN` links, counting the rest as dropped.

    Args:
        span: The OTLP span.
        result: The export's result, which counts drops and charges attributes.

    Returns:
        The kept links.

    Raises:
        OtlpError: A 413 when the request passes `MAX_ROW_BYTES_PER_REQUEST`.
    """
    if len(span.links) > MAX_LINKS_PER_SPAN:
        result.drop(SPAN_LINKS_DROPPED, len(span.links) - MAX_LINKS_PER_SPAN)
    return tuple(
        SpanLink(
            trace_id=_hex_id(link.trace_id),
            span_id=_hex_id(link.span_id),
            trace_state=link.trace_state,
            attributes=result.flatten(link.attributes),
        )
        for link in islice(span.links, MAX_LINKS_PER_SPAN)
    )
