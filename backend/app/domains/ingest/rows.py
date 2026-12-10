"""The normalised log and span rows every ingest protocol produces, and their partition key.

The fields follow the storage schema in `app.storage_schema`: timestamp, tenant and project,
service, environment, severity, body, trace and span ids, name, duration, kind, status and its
message, trace state, instrumentation scope, attribute and resource maps, and span events and
links. Attribute values are flattened to strings so both maps are one Parquet `map<string, string>`
column; non-string values carry their JSON encoding.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, ClassVar, Final, Literal

if TYPE_CHECKING:
    from collections.abc import Mapping

Signal = Literal["logs", "spans"]
"""The storage signal a row lands under, the `signal=` partition segment."""

RetentionDays = Literal[30, 90, 365]
"""The retention tiers, the `ret=` partition segment and the bucket lifecycle rules."""

SpanKind = Literal["unspecified", "internal", "server", "client", "producer", "consumer"]
"""An OTel span kind, lower-cased."""

SpanStatus = Literal["unset", "ok", "error"]
"""An OTel span status code, lower-cased."""

NANOS_PER_SECOND: Final = 1_000_000_000
"""Nanoseconds in one second."""

_SEVERITY_NAMES: Final = ("TRACE", "DEBUG", "INFO", "WARN", "ERROR", "FATAL")
"""OTel severity names, one per band of four severity numbers starting at 1."""


@dataclass(frozen=True, slots=True, kw_only=True)
class SpanEvent:
    """A timestamped event recorded on a span.

    Attributes:
        timestamp_unix_nano: When the event happened.
        name: The event name, such as `exception`.
        attributes: The event attributes, flattened to strings.
    """

    timestamp_unix_nano: int
    name: str
    attributes: dict[str, str]


@dataclass(frozen=True, slots=True, kw_only=True)
class SpanLink:
    """A link from a span to another span, possibly in another trace.

    Attributes:
        trace_id: The linked trace id, 32 lower-case hex characters.
        span_id: The linked span id, 16 lower-case hex characters.
        trace_state: The linked span's W3C trace state.
        attributes: The link attributes, flattened to strings.
    """

    trace_id: str
    span_id: str
    trace_state: str
    attributes: dict[str, str]


@dataclass(frozen=True, slots=True, kw_only=True)
class LogRow:
    """One log record, ready for the logs stream.

    Attributes:
        tenant_id: The owning tenant.
        project_id: The owning project within the tenant.
        retention_days: The tenant's retention tier.
        partition: The storage prefix, from `partition_key` over the server's arrival time.
        timestamp_unix_nano: When the event happened, or when it was observed when unknown.
        observed_timestamp_unix_nano: When a collector or SDK observed it.
        service: The resource's `service.name`.
        environment: The resource's deployment environment, or empty.
        severity_number: The OTel severity number, 0 when unspecified.
        severity_text: The severity as the source named it.
        body: The message, with structured bodies JSON-encoded.
        trace_id: The correlated trace id, or empty when absent or all zero.
        span_id: The correlated span id, or empty when absent or all zero.
        scope_name: The instrumentation scope that emitted it.
        scope_version: That scope's version.
        attributes: The record attributes, flattened to strings.
        resource: The resource attributes, flattened to strings; one read-only map shared by every row under the
            resource rather than a copy per row.
    """

    signal: ClassVar[Signal] = "logs"

    tenant_id: str
    project_id: str
    retention_days: RetentionDays
    partition: str
    timestamp_unix_nano: int
    observed_timestamp_unix_nano: int
    service: str
    environment: str
    severity_number: int
    severity_text: str
    body: str
    trace_id: str
    span_id: str
    scope_name: str
    scope_version: str
    attributes: dict[str, str]
    resource: Mapping[str, str]


@dataclass(frozen=True, slots=True, kw_only=True)
class SpanRow:
    """One span, ready for the spans stream.

    Attributes:
        tenant_id: The owning tenant.
        project_id: The owning project within the tenant.
        retention_days: The tenant's retention tier.
        partition: The storage prefix, from `partition_key` over the server's arrival time.
        timestamp_unix_nano: When the span started.
        end_timestamp_unix_nano: When the span ended.
        duration_ns: End minus start, never negative.
        service: The resource's `service.name`.
        environment: The resource's deployment environment, or empty.
        trace_id: The trace id, 32 lower-case hex characters.
        span_id: The span id, 16 lower-case hex characters.
        parent_span_id: The parent span id, or empty for a root span or an all-zero id.
        trace_state: The W3C trace state.
        name: The operation name.
        kind: The span kind.
        status: The span status code.
        status_message: The status description, set for errors.
        scope_name: The instrumentation scope that emitted it.
        scope_version: That scope's version.
        attributes: The span attributes, flattened to strings.
        resource: The resource attributes, flattened to strings; one read-only map shared by every row under the
            resource rather than a copy per row.
        events: The events recorded on the span.
        links: The span's links.
    """

    signal: ClassVar[Signal] = "spans"

    tenant_id: str
    project_id: str
    retention_days: RetentionDays
    partition: str
    timestamp_unix_nano: int
    end_timestamp_unix_nano: int
    duration_ns: int
    service: str
    environment: str
    trace_id: str
    span_id: str
    parent_span_id: str
    trace_state: str
    name: str
    kind: SpanKind
    status: SpanStatus
    status_message: str
    scope_name: str
    scope_version: str
    attributes: dict[str, str]
    resource: Mapping[str, str]
    events: tuple[SpanEvent, ...]
    links: tuple[SpanLink, ...]


def partition_key(*, retention_days: RetentionDays, tenant_id: str, signal: Signal, timestamp_unix_nano: int) -> str:
    """Build the storage prefix a row lands under, `ret=/tenant=/signal=/dt=/hour=`, in UTC.

    Args:
        retention_days: The tenant's retention tier.
        tenant_id: The owning tenant.
        signal: The row's signal.
        timestamp_unix_nano: When the server received the row, which picks the date and hour.

    Returns:
        The partition prefix, without a trailing slash.
    """
    moment = datetime.fromtimestamp(timestamp_unix_nano // NANOS_PER_SECOND, tz=UTC)
    return f"ret={retention_days}/tenant={tenant_id}/signal={signal}/dt={moment:%Y-%m-%d}/hour={moment:%H}"


def severity_text_for(severity_number: int) -> str:
    """Name an OTel severity number when the source gave no text.

    Args:
        severity_number: The OTel severity number, 1 to 24.

    Returns:
        The short severity name, such as `INFO` or `ERROR`, or empty when unspecified.
    """
    if not 1 <= severity_number <= len(_SEVERITY_NAMES) * 4:
        return ""
    return _SEVERITY_NAMES[(severity_number - 1) // 4]
