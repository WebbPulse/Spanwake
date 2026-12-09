"""Mapping Sentry envelope items onto the same log and span rows OTLP produces.

`event` becomes a log row, `transaction` a root span plus one child per entry in `spans`,
`span` (v2) and `log` items map field for field, and `client_report` becomes outcome counts.
Every other item type is accepted and dropped. Items are untrusted JSON, so every field is
narrowed before use and an item that cannot be stored is counted as rejected.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from typing import TYPE_CHECKING, Final

from app.domains.ingest.otlp import UNKNOWN_SERVICE
from app.domains.ingest.ports import ClientOutcome
from app.domains.ingest.rows import (
    NANOS_PER_SECOND,
    LogRow,
    SpanKind,
    SpanRow,
    SpanStatus,
    partition_key,
    severity_text_for,
)

if TYPE_CHECKING:
    from app.domains.ingest.ports import Tenancy
    from app.domains.ingest.sentry_envelope import Envelope, EnvelopeItem

SEVERITY_BY_LEVEL: Final[dict[str, int]] = {
    "trace": 1,
    "debug": 5,
    "info": 9,
    "log": 9,
    "warn": 13,
    "warning": 13,
    "error": 17,
    "fatal": 21,
    "critical": 21,
}
"""The OTel severity number for each Sentry level."""

DEFAULT_EVENT_LEVEL: Final = "error"
"""The level Sentry assumes for an event that names none."""

RESOURCE_FIELDS: Final = (
    ("release", "service.version"),
    ("environment", "deployment.environment.name"),
    ("server_name", "host.name"),
)
"""Each event field promoted to the resource, and the OTel attribute it becomes."""

PROMOTED_ATTRIBUTES: Final = (
    ("sentry.release", "release", "service.version"),
    ("sentry.environment", "environment", "deployment.environment.name"),
)
"""Each typed attribute moved to the resource, its dynamic sampling context key, and its OTel name."""

ENVIRONMENT_RESOURCE: Final = "deployment.environment.name"
"""The resource attribute a row's environment column comes from."""

TRACE_ID_HEX: Final = 32
"""The length of a hex trace id."""

SPAN_ID_HEX: Final = 16
"""The length of a hex span id."""

_HEX: Final = re.compile(r"[0-9a-fA-F]+")
"""Matches a run of hex digits."""

TAG_PAIR_LENGTH: Final = 2
"""The length of one `[key, value]` entry in a list of tags."""

EPOCH: Final = datetime(1970, 1, 1, tzinfo=UTC)
"""The Unix epoch."""

LATEST_NANOS: Final = int((datetime(9999, 12, 31, 23, 59, 59, tzinfo=UTC) - EPOCH).total_seconds()) * NANOS_PER_SECOND
"""The last timestamp a partition date can express."""


@dataclass(slots=True)
class MappedEnvelope:
    """What an envelope's items became.

    Attributes:
        logs: Log rows from `event` and `log` items.
        spans: Span rows from `transaction` and `span` items.
        outcomes: Counts from `client_report` items.
        rejected: Items or entries that could not be stored.
    """

    logs: list[LogRow] = field(default_factory=list[LogRow])
    spans: list[SpanRow] = field(default_factory=list[SpanRow])
    outcomes: list[ClientOutcome] = field(default_factory=list[ClientOutcome])
    rejected: int = 0


@dataclass(frozen=True, slots=True, kw_only=True)
class _Origin:
    """What every row from one envelope shares.

    Attributes:
        tenancy: Who sent the envelope.
        received_unix_nano: When it arrived, the timestamp of last resort.
        sdk: The envelope header's `sdk` object.
        dsc: The envelope header's dynamic sampling context, `trace`.
    """

    tenancy: Tenancy
    received_unix_nano: int
    sdk: dict[str, object]
    dsc: dict[str, object]


@dataclass(frozen=True, slots=True, kw_only=True)
class _SpanFields:
    """The fields a span row is built from, once narrowed from any Sentry span shape.

    Attributes:
        trace_id: The hex trace id.
        span_id: The hex span id.
        parent_span_id: The hex parent span id, or empty for a root.
        name: The span name.
        kind: The span kind.
        status: The span status.
        status_message: The Sentry status when it is an error, or empty.
        start: The start time in Unix nanoseconds.
        end: The end time in Unix nanoseconds.
        attributes: The span attributes.
        resource: The resource attributes.
        scope: The SDK object naming the instrumentation scope.
    """

    trace_id: str
    span_id: str
    parent_span_id: str
    name: str
    kind: SpanKind
    status: SpanStatus
    status_message: str
    start: int
    end: int
    attributes: dict[str, str]
    resource: dict[str, str]
    scope: dict[str, object]


def map_envelope(envelope: Envelope, tenancy: Tenancy, received_unix_nano: int) -> MappedEnvelope:
    """Map every item of an envelope.

    Args:
        envelope: The parsed envelope.
        tenancy: Who sent it.
        received_unix_nano: When it arrived.

    Returns:
        The rows and outcomes, and how many entries were rejected.
    """
    origin = _Origin(
        tenancy=tenancy,
        received_unix_nano=received_unix_nano,
        sdk=_object(envelope.headers.get("sdk")),
        dsc=_object(envelope.headers.get("trace")),
    )
    result = MappedEnvelope()
    for item in envelope.items:
        _map_item(item, origin, result)
    return result


def _map_item(item: EnvelopeItem, origin: _Origin, result: MappedEnvelope) -> None:
    """Map one item into the result, dropping types that are not stored.

    Args:
        item: The envelope item.
        origin: What the envelope's rows share.
        result: Where rows, outcomes and rejections go.
    """
    if item.type not in {"event", "transaction", "span", "log", "client_report"}:
        return
    payload = _load(item.payload)
    if payload is None:
        result.rejected += 1
        return
    match item.type:
        case "event":
            _append_log(result, _event_row(payload, origin))
        case "transaction":
            _transaction_rows(payload, origin, result)
        case "span":
            for entry in _entries(payload):
                _append_span(result, _span_v2_fields(entry, origin), origin)
        case "log":
            for entry in _entries(payload):
                _append_log(result, _log_row(entry, origin))
        case _:
            result.outcomes.extend(_client_outcomes(payload, origin))


def _append_log(result: MappedEnvelope, row: LogRow | None) -> None:
    """Keep a log row, or count it as rejected.

    Args:
        result: Where the row or rejection goes.
        row: The row, or None for an entry that cannot be stored.
    """
    if row is None:
        result.rejected += 1
    else:
        result.logs.append(row)


def _event_row(event: dict[str, object], origin: _Origin) -> LogRow | None:
    """Map an error or message event to a log row.

    Args:
        event: The event payload.
        origin: What the envelope's rows share.

    Returns:
        The row, or None when its trace context ids are malformed.
    """
    trace = _object(_object(event.get("contexts")).get("trace"))
    trace_id = _hex_id(trace.get("trace_id"), TRACE_ID_HEX)
    span_id = _hex_id(trace.get("span_id"), SPAN_ID_HEX)
    if trace_id is None or span_id is None:
        return None
    exception = event.get("exception")
    values = _list(exception) if isinstance(exception, list) else _list(_object(exception).get("values"))
    last = _object(values[-1]) if values else {}
    attributes = _tag_attributes(event.get("tags"))
    if last:
        attributes["exception.type"] = _string(last.get("type"))
        attributes["exception.message"] = _string(last.get("value"))
        attributes["sentry.exception"] = _text(values)
    event_id = _string(event.get("event_id"))
    if event_id:
        attributes["sentry.event_id"] = event_id
    severity = SEVERITY_BY_LEVEL.get(_string(event.get("level")).lower() or DEFAULT_EVENT_LEVEL, 17)
    resource = _event_resource(event)
    timestamp = _nanos(event.get("timestamp")) or origin.received_unix_nano
    scope = _object(event.get("sdk")) or origin.sdk
    return LogRow(
        tenant_id=origin.tenancy.tenant_id,
        project_id=origin.tenancy.project_id,
        retention_days=origin.tenancy.retention_days,
        partition=_log_partition(origin, timestamp),
        timestamp_unix_nano=timestamp,
        observed_timestamp_unix_nano=origin.received_unix_nano,
        service=UNKNOWN_SERVICE,
        environment=resource.get(ENVIRONMENT_RESOURCE, ""),
        severity_number=severity,
        severity_text=severity_text_for(severity),
        body=_event_body(event, last),
        trace_id=trace_id,
        span_id=span_id,
        scope_name=_string(scope.get("name")),
        scope_version=_string(scope.get("version")),
        attributes=attributes,
        resource=resource,
    )


def _event_body(event: dict[str, object], exception: dict[str, object]) -> str:
    """Choose an event's log body: the last exception, else its formatted message.

    Args:
        event: The event payload.
        exception: The last exception value, or empty.

    Returns:
        `Type: value` for an exception, otherwise the message.
    """
    if exception:
        parts = [_string(exception.get("type")), _string(exception.get("value"))]
        return ": ".join(part for part in parts if part)
    logentry = _object(event.get("logentry"))
    message = event.get("message")
    return (
        _string(logentry.get("formatted"))
        or _string(logentry.get("message"))
        or _string(message)
        or _string(_object(message).get("formatted"))
    )


def _transaction_rows(event: dict[str, object], origin: _Origin, result: MappedEnvelope) -> None:
    """Map a transaction to its root span and one child span per entry in `spans`.

    Args:
        event: The transaction payload.
        origin: What the envelope's rows share.
        result: Where the spans and rejections go.
    """
    trace = _object(_object(event.get("contexts")).get("trace"))
    resource = _event_resource(event)
    scope = _object(event.get("sdk")) or origin.sdk
    shared = _tag_attributes(event.get("tags"))
    event_id = _string(event.get("event_id"))
    if event_id:
        shared["sentry.event_id"] = event_id
    root = {
        **trace,
        "description": _string(event.get("transaction")) or _string(trace.get("op")),
        "start_timestamp": event.get("start_timestamp"),
        "timestamp": event.get("timestamp"),
    }
    _append_span(result, _legacy_span_fields(root, shared, resource, scope, trace.get("trace_id")), origin)
    for child in _list(event.get("spans")):
        fields = _legacy_span_fields(_object(child), shared, resource, scope, trace.get("trace_id"))
        _append_span(result, fields, origin)


def _legacy_span_fields(
    span: dict[str, object],
    shared: dict[str, str],
    resource: dict[str, str],
    scope: dict[str, object],
    trace_id: object,
) -> _SpanFields | None:
    """Narrow a transaction's trace context or child span to span fields.

    Args:
        span: The trace context or child span.
        shared: Attributes every span of the transaction carries.
        resource: The transaction's resource.
        scope: The SDK object naming the instrumentation scope.
        trace_id: The transaction's trace id, used when the span names none.

    Returns:
        The fields, or None when an id or the start time is missing or malformed.
    """
    trace = _hex_id(span.get("trace_id") or trace_id, TRACE_ID_HEX)
    span_id = _hex_id(span.get("span_id"), SPAN_ID_HEX)
    parent = _hex_id(span.get("parent_span_id"), SPAN_ID_HEX)
    start = _nanos(span.get("start_timestamp"))
    if not trace or not span_id or parent is None or start is None:
        return None
    op = _string(span.get("op"))
    attributes = {**shared, **_tag_attributes(span.get("tags"))}
    attributes.update({key: _text(value) for key, value in _object(span.get("data")).items()})
    if op:
        attributes["sentry.op"] = op
    sentry_status = _string(span.get("status"))
    status: SpanStatus = "unset" if not sentry_status else "ok" if sentry_status == "ok" else "error"
    return _SpanFields(
        trace_id=trace,
        span_id=span_id,
        parent_span_id=parent,
        name=_string(span.get("description")) or op,
        kind=_kind_for(op),
        status=status,
        status_message=sentry_status if status == "error" else "",
        start=start,
        end=_nanos(span.get("timestamp")) or start,
        attributes=attributes,
        resource=resource,
        scope=scope,
    )


def _span_v2_fields(span: dict[str, object], origin: _Origin) -> _SpanFields | None:
    """Narrow a v2 span item entry to span fields.

    Args:
        span: One entry of a `span` item.
        origin: What the envelope's rows share.

    Returns:
        The fields, or None when an id or the start time is missing or malformed.
    """
    trace = _hex_id(span.get("trace_id"), TRACE_ID_HEX)
    span_id = _hex_id(span.get("span_id"), SPAN_ID_HEX)
    parent = _hex_id(span.get("parent_span_id"), SPAN_ID_HEX)
    start = _nanos(span.get("start_timestamp"))
    if not trace or not span_id or parent is None or start is None:
        return None
    attributes = _typed_attributes(span.get("attributes"))
    resource = _promote(attributes, origin.dsc)
    is_segment = span.get("is_segment")
    if isinstance(is_segment, bool):
        attributes["sentry.is_segment"] = _text(is_segment)
    sentry_status = _string(span.get("status"))
    status: SpanStatus = "ok" if sentry_status == "ok" else "error" if sentry_status == "error" else "unset"
    return _SpanFields(
        trace_id=trace,
        span_id=span_id,
        parent_span_id=parent,
        name=_string(span.get("name")),
        kind=_kind_for(attributes.get("sentry.op", "")),
        status=status,
        status_message="",
        start=start,
        end=_nanos(span.get("end_timestamp")) or start,
        attributes=attributes,
        resource=resource,
        scope=origin.sdk,
    )


def _append_span(result: MappedEnvelope, fields: _SpanFields | None, origin: _Origin) -> None:
    """Build a span row from narrowed fields, or count the span as rejected.

    Args:
        result: Where the row or rejection goes.
        fields: The narrowed fields, or None for a span that cannot be stored.
        origin: What the envelope's rows share.
    """
    if fields is None:
        result.rejected += 1
        return
    result.spans.append(
        SpanRow(
            tenant_id=origin.tenancy.tenant_id,
            project_id=origin.tenancy.project_id,
            retention_days=origin.tenancy.retention_days,
            partition=partition_key(
                retention_days=origin.tenancy.retention_days,
                tenant_id=origin.tenancy.tenant_id,
                signal=SpanRow.signal,
                timestamp_unix_nano=fields.start,
            ),
            timestamp_unix_nano=fields.start,
            end_timestamp_unix_nano=fields.end,
            duration_ns=max(fields.end - fields.start, 0),
            service=UNKNOWN_SERVICE,
            environment=fields.resource.get(ENVIRONMENT_RESOURCE, ""),
            trace_id=fields.trace_id,
            span_id=fields.span_id,
            parent_span_id=fields.parent_span_id,
            trace_state="",
            name=fields.name,
            kind=fields.kind,
            status=fields.status,
            status_message=fields.status_message,
            scope_name=_string(fields.scope.get("name")),
            scope_version=_string(fields.scope.get("version")),
            attributes=fields.attributes,
            resource=fields.resource,
            events=(),
            links=(),
        )
    )


def _log_row(log: dict[str, object], origin: _Origin) -> LogRow | None:
    """Map one entry of a `log` item to a log row.

    Args:
        log: The log entry.
        origin: What the envelope's rows share.

    Returns:
        The row, or None when its ids are malformed.
    """
    trace_id = _hex_id(log.get("trace_id"), TRACE_ID_HEX)
    span_id = _hex_id(log.get("span_id"), SPAN_ID_HEX)
    if trace_id is None or span_id is None:
        return None
    severity = log.get("severity_number")
    if not isinstance(severity, int) or isinstance(severity, bool):
        severity = SEVERITY_BY_LEVEL.get(_string(log.get("level")).lower(), 0)
    attributes = _typed_attributes(log.get("attributes"))
    resource = _promote(attributes, {})
    timestamp = _nanos(log.get("timestamp")) or origin.received_unix_nano
    return LogRow(
        tenant_id=origin.tenancy.tenant_id,
        project_id=origin.tenancy.project_id,
        retention_days=origin.tenancy.retention_days,
        partition=_log_partition(origin, timestamp),
        timestamp_unix_nano=timestamp,
        observed_timestamp_unix_nano=origin.received_unix_nano,
        service=UNKNOWN_SERVICE,
        environment=resource.get(ENVIRONMENT_RESOURCE, ""),
        severity_number=severity,
        severity_text=severity_text_for(severity),
        body=_text(log.get("body")),
        trace_id=trace_id,
        span_id=span_id,
        scope_name=_string(origin.sdk.get("name")),
        scope_version=_string(origin.sdk.get("version")),
        attributes=attributes,
        resource=resource,
    )


def _client_outcomes(report: dict[str, object], origin: _Origin) -> list[ClientOutcome]:
    """Read the discarded-event counts from a client report.

    Args:
        report: The client report payload.
        origin: What the envelope's rows share.

    Returns:
        One outcome per entry with a positive quantity.
    """
    timestamp = _nanos(report.get("timestamp")) or origin.received_unix_nano
    outcomes: list[ClientOutcome] = []
    for entry in _list(report.get("discarded_events")):
        discarded = _object(entry)
        quantity = discarded.get("quantity")
        if not isinstance(quantity, int) or isinstance(quantity, bool) or quantity <= 0:
            continue
        outcomes.append(
            ClientOutcome(
                tenant_id=origin.tenancy.tenant_id,
                project_id=origin.tenancy.project_id,
                timestamp_unix_nano=timestamp,
                reason=_string(discarded.get("reason")),
                category=_string(discarded.get("category")),
                quantity=quantity,
            )
        )
    return outcomes


def _log_partition(origin: _Origin, timestamp_unix_nano: int) -> str:
    """Build the partition key for a log row.

    Args:
        origin: What the envelope's rows share.
        timestamp_unix_nano: The row's timestamp.

    Returns:
        The partition key.
    """
    return partition_key(
        retention_days=origin.tenancy.retention_days,
        tenant_id=origin.tenancy.tenant_id,
        signal=LogRow.signal,
        timestamp_unix_nano=timestamp_unix_nano,
    )


def _event_resource(event: dict[str, object]) -> dict[str, str]:
    """Promote an event's release, environment and server name to OTel resource attributes.

    Args:
        event: The event or transaction payload.

    Returns:
        The resource attributes.
    """
    return {name: _string(event.get(source)) for source, name in RESOURCE_FIELDS if _string(event.get(source))}


def _promote(attributes: dict[str, str], dsc: dict[str, object]) -> dict[str, str]:
    """Move release and environment out of typed attributes into the resource.

    Args:
        attributes: The item's attributes, which lose the promoted keys.
        dsc: The dynamic sampling context, which supplies a value the attributes lack.

    Returns:
        The resource attributes.
    """
    resource: dict[str, str] = {}
    for attribute, dsc_key, name in PROMOTED_ATTRIBUTES:
        value = attributes.pop(attribute, "") or _string(dsc.get(dsc_key))
        if value:
            resource[name] = value
    return resource


def _kind_for(op: str) -> SpanKind:
    """Infer an OTel span kind from a Sentry span operation.

    Args:
        op: The Sentry `op`, such as `http.server` or `db.query`.

    Returns:
        `server` for incoming HTTP, `client` for outgoing HTTP and database calls,
        `internal` otherwise.
    """
    if op == "http.server":
        return "server"
    if op.startswith(("http.client", "db")):
        return "client"
    return "internal"


def _tag_attributes(tags: object) -> dict[str, str]:
    """Turn Sentry tags, an object or a list of pairs, into `tag.<key>` attributes.

    Args:
        tags: The `tags` value.

    Returns:
        The attributes.
    """
    if isinstance(tags, dict):
        pairs = [(str(key), value) for key, value in tags.items()]
    else:
        pairs = [
            (_string(pair[0]), pair[1])
            for pair in _list(tags)
            if isinstance(pair, list) and len(pair) == TAG_PAIR_LENGTH
        ]
    return {f"tag.{key}": _text(value) for key, value in pairs if key}


def _typed_attributes(attributes: object) -> dict[str, str]:
    """Flatten Sentry typed attributes, `{key: {value, type}}`, to text.

    Args:
        attributes: The `attributes` value.

    Returns:
        Each key and its text value.
    """
    flattened: dict[str, str] = {}
    for key, entry in _object(attributes).items():
        typed = _object(entry)
        flattened[key] = _text(typed["value"]) if "value" in typed else _text(entry)
    return flattened


def _entries(payload: dict[str, object]) -> list[dict[str, object]]:
    """List the entries of a container item, or the payload itself when it is one entry.

    Args:
        payload: The item payload.

    Returns:
        The entries that are objects.
    """
    if "items" not in payload:
        return [payload]
    return [_object(entry) for entry in _list(payload["items"]) if isinstance(entry, dict)]


def _load(payload: bytes) -> dict[str, object] | None:
    """Parse an item payload as a JSON object.

    Args:
        payload: The raw payload.

    Returns:
        The object, or None when the payload is not a JSON object.
    """
    try:
        value: object = json.loads(payload)
    except (UnicodeDecodeError, ValueError):
        return None
    return _object(value) if isinstance(value, dict) else None


def _object(value: object) -> dict[str, object]:
    """Narrow a JSON value to an object.

    Args:
        value: The value.

    Returns:
        The object with string keys, or empty when the value is not an object.
    """
    if not isinstance(value, dict):
        return {}
    return {str(key): item for key, item in value.items()}


def _list(value: object) -> list[object]:
    """Narrow a JSON value to an array.

    Args:
        value: The value.

    Returns:
        The array, or empty when the value is not one.
    """
    return list(value) if isinstance(value, list) else []


def _string(value: object) -> str:
    """Narrow a JSON value to a string.

    Args:
        value: The value.

    Returns:
        The string, or empty when the value is not one.
    """
    return value if isinstance(value, str) else ""


def _text(value: object) -> str:
    """Render a JSON value as map-column text: strings as they are, anything else as JSON.

    Args:
        value: The value.

    Returns:
        The text form; null becomes empty.
    """
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    return json.dumps(value, separators=(",", ":"), sort_keys=True)


def _hex_id(value: object, length: int) -> str | None:
    """Narrow a hex trace or span id.

    Args:
        value: The value.
        length: The required number of hex characters.

    Returns:
        The id in lower case, empty when absent, or None when present but malformed.
    """
    if value is None or value == "":
        return ""
    if not isinstance(value, str) or len(value) != length or not _HEX.fullmatch(value) or not int(value, 16):
        return None
    return value.lower()


def _nanos(value: object) -> int | None:
    """Convert a Sentry timestamp, float seconds or RFC 3339 text, to Unix nanoseconds.

    Args:
        value: The timestamp.

    Returns:
        The nanoseconds, or None when the value is absent, malformed or not after the epoch.
    """
    nanos: int | None = None
    if isinstance(value, int | float) and not isinstance(value, bool):
        try:
            nanos = int(Decimal(repr(value)) * NANOS_PER_SECOND)
        except (InvalidOperation, ValueError, OverflowError):
            nanos = None
    elif isinstance(value, str):
        try:
            moment = datetime.fromisoformat(value)
        except ValueError:
            moment = None
        if moment is not None:
            aware = moment if moment.tzinfo is not None else moment.replace(tzinfo=UTC)
            delta = aware - EPOCH
            nanos = (delta.days * 86_400 + delta.seconds) * NANOS_PER_SECOND + delta.microseconds * 1_000
    return nanos if nanos is not None and 0 < nanos <= LATEST_NANOS else None
