"""Mapping Sentry envelope items onto the same log and span rows OTLP produces.

`event` becomes a log row, `transaction` a root span plus one child per entry in `spans`,
`span` items (v2 containers, or v1 single spans in the transaction-child shape) and `log`
items map field for field, and `client_report` becomes outcome counts. Every other item type
is accepted and dropped. Items are untrusted JSON, so every field is narrowed before use and
an item that cannot be stored is counted as rejected, and recorded as an `invalid` outcome in
its Sentry data category. A `log` entry needs a trace id, as Sentry's log protocol requires.

The OTLP caps apply to every row: attributes per item, value and body lengths, and the row
byte budget per request, which counts each row's resource, and at most
`MAX_ITEMS_PER_REQUEST` rows and rejected entries per envelope. A transaction's tags and event id
go on its root span only, and it keeps at most `MAX_SPANS_PER_TRANSACTION` children, so one
small item cannot multiply into many large rows. Rows are partitioned by arrival time.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from itertools import chain, islice
from types import MappingProxyType
from typing import TYPE_CHECKING, Final

from app.domains.error_groups.fingerprint import line_number
from app.domains.ingest.dependencies import (
    MAX_ATTRIBUTE_VALUE_BYTES,
    MAX_ATTRIBUTES_PER_ITEM,
    MAX_ITEMS_PER_REQUEST,
    MAX_LOG_BODY_BYTES,
    MAX_ROW_BYTES_PER_REQUEST,
)
from app.domains.ingest.otlp import UNKNOWN_SERVICE
from app.domains.ingest.ports import ClientOutcome
from app.domains.ingest.rows import (
    NANOS_PER_SECOND,
    LogRow,
    Signal,
    SpanKind,
    SpanRow,
    SpanStatus,
    partition_key,
    severity_text_for,
)
from app.domains.ingest.values import attribute_bytes, text_bytes, truncate_text

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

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

MAX_COMPACT_FRAMES: Final = 50
"""The most frames `sentry.frames` keeps for grouping, innermost first."""

MAX_FRAME_PATH: Final = 200
"""The most characters of a frame's path `sentry.frame_locations` keeps, from its end."""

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

SPAN_V2_CONTENT_TYPE: Final = "application/vnd.sentry.items.span.v2+json"
"""The content type marking a `span` item as a v2 container; without it the item is one v1 span."""

MAX_SPANS_PER_TRANSACTION: Final = 1_000
"""The most child spans read from one transaction, matching Sentry's own SDK limit."""

MAX_TAGS_PER_ITEM: Final = 200
"""The most tags read from one event, transaction or span."""

MAX_OUTCOMES_PER_REPORT: Final = 200
"""The most discarded-event entries read from one client report."""

MAX_OUTCOME_QUANTITY: Final = 1_000_000
"""The largest quantity one client report entry may claim."""

MAX_OUTCOME_TEXT_BYTES: Final = 200
"""The longest reason or category a client report entry may carry."""

OUTCOME_PAST_NANOS: Final = 5 * 86_400 * NANOS_PER_SECOND
"""How far before arrival a client report's timestamp may be."""

OUTCOME_FUTURE_NANOS: Final = 60 * NANOS_PER_SECOND
"""How far after arrival a client report's timestamp may be."""

SEVERITY_RANGE: Final = range(1, 25)
"""The OTel severity numbers a log entry may set directly."""

CLIENT_OPS: Final = frozenset({"http.client", "db"})
"""Sentry ops, and op families by prefix, that make a span an outgoing call."""

EPOCH: Final = datetime(1970, 1, 1, tzinfo=UTC)
"""The Unix epoch."""

LATEST_NANOS: Final = int((datetime(9999, 12, 31, 23, 59, 59, tzinfo=UTC) - EPOCH).total_seconds()) * NANOS_PER_SECOND
"""The last timestamp a Sentry item may claim."""


REJECTED_REASON: Final = "invalid"
"""The outcome reason recorded for entries that could not be stored, as Relay names it."""

CATEGORY_BY_ITEM_TYPE: Final = MappingProxyType(
    {
        "event": "error",
        "transaction": "transaction",
        "span": "span",
        "log": "log_item",
        "client_report": "internal",
    }
)
"""The Sentry data category an unparseable item of each stored type is counted in."""


class EnvelopeTooLargeError(Exception):
    """The envelope's rows would carry more bytes than the row byte budget, or be too many."""


@dataclass(slots=True)
class MappedEnvelope:
    """What an envelope's items became.

    Attributes:
        logs: Log rows from `event` and `log` items.
        spans: Span rows from `transaction` and `span` items.
        outcomes: Counts from `client_report` items, then the rejected entries.
        rejections: How many items or entries could not be stored, by Sentry data category.
        entries: The rows and rejected entries counted so far.
        row_bytes: The attribute, resource and body bytes the rows carry so far.
    """

    logs: list[LogRow] = field(default_factory=list[LogRow])
    spans: list[SpanRow] = field(default_factory=list[SpanRow])
    outcomes: list[ClientOutcome] = field(default_factory=list[ClientOutcome])
    rejections: Counter[str] = field(default_factory=Counter[str])
    entries: int = 0
    row_bytes: int = 0

    @property
    def rejected(self) -> int:
        """How many items or entries could not be stored, in every category."""
        return self.rejections.total()

    def count_entry(self) -> None:
        """Count one row or rejected entry against the per-envelope cap.

        Raises:
            EnvelopeTooLargeError: When the envelope holds more than `MAX_ITEMS_PER_REQUEST`.
        """
        self.entries += 1
        if self.entries > MAX_ITEMS_PER_REQUEST:
            message = (
                f"The envelope carries more than {MAX_ITEMS_PER_REQUEST} logs, spans and events; "
                "send fewer per envelope."
            )
            raise EnvelopeTooLargeError(message)

    def reject(self, category: str) -> None:
        """Count one item or entry that cannot be stored.

        Args:
            category: The Sentry data category it belongs to.

        Raises:
            EnvelopeTooLargeError: When the envelope holds more than `MAX_ITEMS_PER_REQUEST`.
        """
        self.count_entry()
        self.rejections[category] += 1

    def charge(self, attributes: Mapping[str, str], resource: Mapping[str, str], body: str = "") -> None:
        """Count one row's stored bytes against the per-request budget.

        Args:
            attributes: The row's attributes.
            resource: The row's resource, counted again for every row that carries it.
            body: The row's log body, if any.

        Raises:
            EnvelopeTooLargeError: When the rows so far carry more than the budget.
        """
        self.row_bytes += attribute_bytes(attributes) + attribute_bytes(resource) + text_bytes(body)
        if self.row_bytes > MAX_ROW_BYTES_PER_REQUEST:
            message = (
                f"The envelope's rows carry more than {MAX_ROW_BYTES_PER_REQUEST} attribute and body bytes, "
                "counting resource attributes once per row; send fewer items per envelope."
            )
            raise EnvelopeTooLargeError(message)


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
    resource: Mapping[str, str]
    scope: dict[str, object]


def map_envelope(envelope: Envelope, tenancy: Tenancy, received_unix_nano: int) -> MappedEnvelope:
    """Map every item of an envelope.

    Args:
        envelope: The parsed envelope.
        tenancy: Who sent it.
        received_unix_nano: When it arrived.

    Returns:
        The rows, the client report outcomes followed by one `invalid` outcome per category
        with rejected entries, and how many entries were rejected.

    Raises:
        EnvelopeTooLargeError: When the rows would carry more than the row byte budget, or the
            rows and rejected entries number more than `MAX_ITEMS_PER_REQUEST`.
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
    result.outcomes.extend(
        ClientOutcome(
            tenant_id=tenancy.tenant_id,
            project_id=tenancy.project_id,
            timestamp_unix_nano=received_unix_nano,
            reason=REJECTED_REASON,
            category=category,
            quantity=quantity,
        )
        for category, quantity in result.rejections.items()
    )
    return result


def _map_item(item: EnvelopeItem, origin: _Origin, result: MappedEnvelope) -> None:
    """Map one item into the result, dropping types that are not stored.

    Args:
        item: The envelope item.
        origin: What the envelope's rows share.
        result: Where rows, outcomes and rejections go.

    Raises:
        EnvelopeTooLargeError: When the envelope passes its row or row byte cap.
    """
    category = CATEGORY_BY_ITEM_TYPE.get(item.type)
    if category is None:
        return
    payload = _load(item.payload)
    if payload is None:
        result.reject(category)
        return
    match item.type:
        case "event":
            _append_log(result, _event_row(payload, origin), category)
        case "transaction":
            _transaction_rows(payload, origin, result)
        case "span" if item.content_type == SPAN_V2_CONTENT_TYPE:
            for entry in _entries(payload):
                _append_span(result, _span_v2_fields(entry, origin), origin, category)
        case "span":
            _append_span(result, _span_v1_fields(payload, origin), origin, category)
        case "log":
            for entry in _entries(payload):
                _append_log(result, _log_row(entry, origin), category)
        case _:
            result.outcomes.extend(_client_outcomes(payload, origin))


def _append_log(result: MappedEnvelope, row: LogRow | None, category: str) -> None:
    """Keep a log row, or count it as rejected.

    Args:
        result: Where the row or rejection goes.
        row: The row, or None for an entry that cannot be stored.
        category: The Sentry data category a rejection is counted in.

    Raises:
        EnvelopeTooLargeError: When the envelope passes its row or row byte cap.
    """
    if row is None:
        result.reject(category)
    else:
        result.count_entry()
        result.charge(row.attributes, row.resource, row.body)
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
    fixed = _event_id_attribute(event)
    if last:
        fixed["exception.type"] = _string(last.get("type"))
        fixed["exception.message"] = _string(last.get("value"))
        fixed["sentry.exception"] = _text(values)
        frames = _compact_frames(last)
        if frames:
            fixed["sentry.frames"] = frames
            fixed["sentry.frame_locations"] = _frame_locations(last)
    fingerprint = _list(event.get("fingerprint"))
    if fingerprint:
        fixed["sentry.fingerprint"] = _text([_text(entry) for entry in fingerprint])
    severity = SEVERITY_BY_LEVEL.get(_string(event.get("level")).lower() or DEFAULT_EVENT_LEVEL, 17)
    resource = _event_resource(event)
    timestamp = _nanos(event.get("timestamp")) or origin.received_unix_nano
    scope = _object(event.get("sdk")) or origin.sdk
    return LogRow(
        tenant_id=origin.tenancy.tenant_id,
        project_id=origin.tenancy.project_id,
        retention_days=origin.tenancy.retention_days,
        partition=_partition(origin, LogRow.signal),
        timestamp_unix_nano=timestamp,
        observed_timestamp_unix_nano=origin.received_unix_nano,
        service=UNKNOWN_SERVICE,
        environment=resource.get(ENVIRONMENT_RESOURCE, ""),
        severity_number=severity,
        severity_text=severity_text_for(severity),
        body=truncate_text(_event_body(event, last), MAX_LOG_BODY_BYTES),
        trace_id=trace_id,
        span_id=span_id,
        scope_name=_string(scope.get("name")),
        scope_version=_string(scope.get("version")),
        attributes=_capped(fixed, _tag_attributes(event.get("tags"))),
        resource=resource,
    )


def _compact_frames(exception: dict[str, object]) -> str:
    """Render an exception's frames compactly for grouping, innermost first.

    `sentry.exception` keeps the whole chain but can be cut at the attribute size cap, which
    loses the innermost frames first; this keeps only what a fingerprint reads.

    Args:
        exception: One exception value.

    Returns:
        A JSON list of `[module, function, in_app]`, at most `MAX_COMPACT_FRAMES` long, the
        module falling back to the file name; empty when the exception has no frames.
    """
    frames = [_object(frame) for frame in _list(_object(exception.get("stacktrace")).get("frames"))]
    entries = [
        [
            _string(frame.get("module")) or _string(frame.get("filename")) or _string(frame.get("abs_path")),
            _string(frame.get("function")),
            in_app if isinstance(in_app := frame.get("in_app"), bool) else None,
        ]
        for frame in reversed(frames)
    ][:MAX_COMPACT_FRAMES]
    return _text(entries) if entries else ""


def _frame_locations(exception: dict[str, object]) -> str:
    """Render where an exception's frames are, for display beside `sentry.frames`.

    This is apart from `sentry.frames` so that a long path can never cut the frames a
    fingerprint reads. The outermost entries are dropped to fit the attribute value cap.

    Args:
        exception: One exception value.

    Returns:
        A JSON list of `[filename, lineno, location]`, one per `sentry.frames` entry, innermost
        first. The location is given only when the SDK did not say whether the frame is in-app.
    """
    frames = [_object(frame) for frame in _list(_object(exception.get("stacktrace")).get("frames"))]
    entries: list[str] = []
    size = len("[]")
    for frame in list(reversed(frames))[:MAX_COMPACT_FRAMES]:
        filename = _string(frame.get("filename")) or _string(frame.get("abs_path"))
        location = "" if isinstance(frame.get("in_app"), bool) else _string(frame.get("abs_path"))
        entry = _text([filename[-MAX_FRAME_PATH:], line_number(frame.get("lineno")), location[-MAX_FRAME_PATH:]])
        size += len(entry) + len(",")
        if size > MAX_ATTRIBUTE_VALUE_BYTES:
            break
        entries.append(entry)
    return f"[{','.join(entries)}]"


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

    The transaction's tags and event id go on the root only, and children past
    `MAX_SPANS_PER_TRANSACTION` are not read.

    Args:
        event: The transaction payload.
        origin: What the envelope's rows share.
        result: Where the spans and rejections go.

    Raises:
        EnvelopeTooLargeError: When the envelope passes its row or row byte cap.
    """
    trace = _object(_object(event.get("contexts")).get("trace"))
    resource = MappingProxyType(_event_resource(event))
    scope = _object(event.get("sdk")) or origin.sdk
    root = {
        **trace,
        "tags": event.get("tags"),
        "description": _string(event.get("transaction")) or _string(trace.get("op")),
        "start_timestamp": event.get("start_timestamp"),
        "timestamp": event.get("timestamp"),
    }
    _append_span(
        result,
        _legacy_span_fields(root, _event_id_attribute(event), _text_map(trace.get("data")), resource, scope),
        origin,
        CATEGORY_BY_ITEM_TYPE["transaction"],
    )
    for entry in islice(_list(event.get("spans")), MAX_SPANS_PER_TRANSACTION):
        child = _object(entry)
        child.setdefault("trace_id", trace.get("trace_id"))
        _append_span(
            result,
            _legacy_span_fields(child, {}, _text_map(child.get("data")), resource, scope),
            origin,
            CATEGORY_BY_ITEM_TYPE["span"],
        )


def _span_v1_fields(span: dict[str, object], origin: _Origin) -> _SpanFields | None:
    """Narrow a v1 standalone span item, which has the shape of a transaction's child span.

    Args:
        span: The `span` item payload.
        origin: What the envelope's rows share.

    Returns:
        The fields, or None when an id or the start time is missing or malformed.
    """
    data = _text_map(span.get("data"))
    resource = _promote(data, origin.dsc)
    return _legacy_span_fields(span, {}, data, resource, _object(span.get("sdk")) or origin.sdk)


def _legacy_span_fields(
    span: dict[str, object],
    fixed: dict[str, str],
    data: dict[str, str],
    resource: Mapping[str, str],
    scope: dict[str, object],
) -> _SpanFields | None:
    """Narrow a transaction's trace context, a child span or a v1 span item to span fields.

    Args:
        span: The trace context or span, with its `trace_id` and `tags`.
        fixed: Attributes kept ahead of the span's own tags and data, such as the event id.
        data: The span's `data`, as text.
        resource: The resource attributes.
        scope: The SDK object naming the instrumentation scope.

    Returns:
        The fields, or None when an id or the start time is missing or malformed.
    """
    trace = _hex_id(span.get("trace_id"), TRACE_ID_HEX)
    span_id = _hex_id(span.get("span_id"), SPAN_ID_HEX)
    parent = _hex_id(span.get("parent_span_id"), SPAN_ID_HEX)
    start = _nanos(span.get("start_timestamp"))
    if not trace or not span_id or parent is None or start is None:
        return None
    op = _string(span.get("op"))
    if op:
        fixed = {**fixed, "sentry.op": op}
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
        attributes=_capped(fixed, data, _tag_attributes(span.get("tags"))),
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
    fixed = {"sentry.is_segment": _text(is_segment)} if isinstance(is_segment, bool) else {}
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
        attributes=_capped(fixed, attributes),
        resource=resource,
        scope=origin.sdk,
    )


def _append_span(result: MappedEnvelope, fields: _SpanFields | None, origin: _Origin, category: str) -> None:
    """Build a span row from narrowed fields, or count the span as rejected.

    Args:
        result: Where the row or rejection goes.
        fields: The narrowed fields, or None for a span that cannot be stored.
        origin: What the envelope's rows share.
        category: The Sentry data category a rejection is counted in.

    Raises:
        EnvelopeTooLargeError: When the envelope passes its row or row byte cap.
    """
    if fields is None:
        result.reject(category)
        return
    result.count_entry()
    result.charge(fields.attributes, fields.resource)
    result.spans.append(
        SpanRow(
            tenant_id=origin.tenancy.tenant_id,
            project_id=origin.tenancy.project_id,
            retention_days=origin.tenancy.retention_days,
            partition=_partition(origin, SpanRow.signal),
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
        The row, or None when its trace id is missing or either id is malformed.
    """
    trace_id = _hex_id(log.get("trace_id"), TRACE_ID_HEX)
    span_id = _hex_id(log.get("span_id"), SPAN_ID_HEX)
    if not trace_id or span_id is None:
        return None
    severity = log.get("severity_number")
    if not isinstance(severity, int) or isinstance(severity, bool) or severity not in SEVERITY_RANGE:
        severity = SEVERITY_BY_LEVEL.get(_string(log.get("level")).lower(), 0)
    attributes = _typed_attributes(log.get("attributes"))
    resource = _promote(attributes, {})
    timestamp = _nanos(log.get("timestamp")) or origin.received_unix_nano
    return LogRow(
        tenant_id=origin.tenancy.tenant_id,
        project_id=origin.tenancy.project_id,
        retention_days=origin.tenancy.retention_days,
        partition=_partition(origin, LogRow.signal),
        timestamp_unix_nano=timestamp,
        observed_timestamp_unix_nano=origin.received_unix_nano,
        service=UNKNOWN_SERVICE,
        environment=resource.get(ENVIRONMENT_RESOURCE, ""),
        severity_number=severity,
        severity_text=severity_text_for(severity),
        body=truncate_text(_text(log.get("body")), MAX_LOG_BODY_BYTES),
        trace_id=trace_id,
        span_id=span_id,
        scope_name=_string(origin.sdk.get("name")),
        scope_version=_string(origin.sdk.get("version")),
        attributes=_capped({}, attributes),
        resource=resource,
    )


def _client_outcomes(report: dict[str, object], origin: _Origin) -> list[ClientOutcome]:
    """Read the discarded-event counts from a client report, clamped to sane bounds.

    At most `MAX_OUTCOMES_PER_REPORT` entries are read, each quantity is capped at
    `MAX_OUTCOME_QUANTITY`, reasons and categories are cut to `MAX_OUTCOME_TEXT_BYTES`, and a
    timestamp outside the window around arrival is replaced by the arrival time.

    Args:
        report: The client report payload.
        origin: What the envelope's rows share.

    Returns:
        One outcome per entry with a positive quantity.
    """
    received = origin.received_unix_nano
    timestamp = _nanos(report.get("timestamp"))
    if timestamp is None or not received - OUTCOME_PAST_NANOS <= timestamp <= received + OUTCOME_FUTURE_NANOS:
        timestamp = received
    outcomes: list[ClientOutcome] = []
    for entry in islice(_list(report.get("discarded_events")), MAX_OUTCOMES_PER_REPORT):
        discarded = _object(entry)
        quantity = discarded.get("quantity")
        if not isinstance(quantity, int) or isinstance(quantity, bool) or quantity <= 0:
            continue
        outcomes.append(
            ClientOutcome(
                tenant_id=origin.tenancy.tenant_id,
                project_id=origin.tenancy.project_id,
                timestamp_unix_nano=timestamp,
                reason=truncate_text(_string(discarded.get("reason")), MAX_OUTCOME_TEXT_BYTES),
                category=truncate_text(_string(discarded.get("category")), MAX_OUTCOME_TEXT_BYTES),
                quantity=min(quantity, MAX_OUTCOME_QUANTITY),
            )
        )
    return outcomes


def _partition(origin: _Origin, signal: Signal) -> str:
    """Build the partition key for a row, from the envelope's arrival time.

    Args:
        origin: What the envelope's rows share.
        signal: The row's signal, `logs` or `spans`.

    Returns:
        The partition key.
    """
    return partition_key(
        retention_days=origin.tenancy.retention_days,
        tenant_id=origin.tenancy.tenant_id,
        signal=signal,
        timestamp_unix_nano=origin.received_unix_nano,
    )


def _event_id_attribute(event: dict[str, object]) -> dict[str, str]:
    """Carry an event's id as an attribute.

    Args:
        event: The event or transaction payload.

    Returns:
        `sentry.event_id`, or empty when the event names none.
    """
    event_id = _string(event.get("event_id"))
    return {"sentry.event_id": event_id} if event_id else {}


def _capped(fixed: Mapping[str, str], *sources: Mapping[str, str]) -> dict[str, str]:
    """Merge attributes under the per-item cap, cutting every value to the value cap.

    Fixed attributes are always kept. Sources fill what room is left, earlier sources
    winning a repeated key.

    Args:
        fixed: Attributes the mapping itself sets.
        *sources: Attributes from the item, in order of precedence.

    Returns:
        At most `MAX_ATTRIBUTES_PER_ITEM` attributes.
    """
    capped = {key: truncate_text(value) for key, value in fixed.items()}
    for key, value in chain.from_iterable(source.items() for source in sources):
        if len(capped) >= MAX_ATTRIBUTES_PER_ITEM:
            break
        capped.setdefault(key, truncate_text(value))
    return capped


def _event_resource(event: dict[str, object]) -> dict[str, str]:
    """Promote an event's release, environment and server name to OTel resource attributes.

    Args:
        event: The event or transaction payload.

    Returns:
        The resource attributes.
    """
    return {
        name: truncate_text(_string(event.get(source)))
        for source, name in RESOURCE_FIELDS
        if _string(event.get(source))
    }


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
            resource[name] = truncate_text(value)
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
    if op in CLIENT_OPS or op.startswith(tuple(f"{family}." for family in CLIENT_OPS)):
        return "client"
    return "internal"


def _tag_attributes(tags: object) -> dict[str, str]:
    """Turn Sentry tags, an object or a list of pairs, into `tag.<key>` attributes.

    Args:
        tags: The `tags` value.

    Returns:
        The attributes of the first `MAX_TAGS_PER_ITEM` tags.
    """
    if isinstance(tags, dict):
        pairs: Iterable[tuple[str, object]] = ((str(key), value) for key, value in tags.items())
    else:
        pairs = (
            (_string(pair[0]), pair[1])
            for pair in _list(tags)
            if isinstance(pair, list) and len(pair) == TAG_PAIR_LENGTH
        )
    return {f"tag.{key}": _text(value) for key, value in islice(pairs, MAX_TAGS_PER_ITEM) if key}


def _text_map(value: object) -> dict[str, str]:
    """Render a JSON object's values as text.

    Args:
        value: The object, such as a span's `data`.

    Returns:
        Each key and its text value, or empty when the value is not an object.
    """
    return {key: _text(item) for key, item in _object(value).items()}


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
        The object, or None when the payload is not a JSON object or nests too deeply to parse.
    """
    try:
        value: object = json.loads(payload)
    except (UnicodeDecodeError, ValueError, RecursionError):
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
