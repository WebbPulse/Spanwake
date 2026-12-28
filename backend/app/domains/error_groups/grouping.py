"""Turning ingested rows into error occurrences, and a batch of occurrences into group updates.

A log row is an error when its severity is `ERROR` or above or it carries an
`exception.type`. A span row is an error when its status is `error`; its first `exception`
event, when it has one, supplies the type, message and stack trace.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Final

from app.domains.error_groups.fingerprint import (
    fingerprint_components,
    group_id,
    parse_stacktrace,
    sentry_fingerprint,
    sentry_frames,
    significant_frames,
)
from app.domains.error_groups.models import ErrorOccurrence, ErrorSample, ErrorSignal, GroupUpdate

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping, Sequence

    from app.domains.error_groups.models import Frame
    from app.domains.ingest.rows import LogRow, SpanRow

ERROR_SEVERITY: Final = 17
"""The lowest OTel severity number that is an error."""

MAX_TITLE_LENGTH: Final = 200
"""The longest title a group keeps."""

MAX_SAMPLE_TEXT: Final = 2048
"""The most characters of message or stack trace a sample keeps, which bounds each write's size."""

NANOS_PER_SECOND: Final = 1_000_000_000
"""Nanoseconds in one second."""

EXCEPTION_EVENT: Final = "exception"
"""The OTel span event name that records an exception."""

RELEASE_RESOURCE: Final = "service.version"
"""The resource attribute a release is read from."""


@dataclass(frozen=True, slots=True, kw_only=True)
class _ErrorFacts:
    """What fingerprinting reads from one row.

    Attributes:
        exception_type: The exception type, or empty.
        message: The message, or empty.
        stacktrace: The stack trace text, or empty.
        frames: The frames, innermost first.
        custom: The event's own Sentry fingerprint, or empty.
    """

    exception_type: str
    message: str
    stacktrace: str
    frames: list[Frame]
    custom: list[str] = field(default_factory=list[str])


def hour_bucket(timestamp_unix_nano: int) -> str:
    """Name the UTC hour a moment falls in.

    Args:
        timestamp_unix_nano: The moment.

    Returns:
        The hour, `YYYY-MM-DDTHH`.
    """
    return f"{datetime.fromtimestamp(timestamp_unix_nano // NANOS_PER_SECOND, tz=UTC):%Y-%m-%dT%H}"


def _frames(attributes: Mapping[str, str], stacktrace: str) -> list[Frame]:
    """Read a row's frames, preferring the structured Sentry ones.

    Args:
        attributes: The row's or exception event's attributes.
        stacktrace: The stack trace text.

    Returns:
        The frames, innermost first.
    """
    structured = sentry_frames(attributes.get("sentry.frames", ""))
    return structured or parse_stacktrace(stacktrace)


def _log_facts(row: LogRow) -> _ErrorFacts | None:
    """Read the error facts of a log row.

    Args:
        row: The row.

    Returns:
        The facts, or None when the row is not an error.
    """
    attributes = row.attributes
    exception_type = attributes.get("exception.type", "")
    if row.severity_number < ERROR_SEVERITY and not exception_type:
        return None
    stacktrace = attributes.get("exception.stacktrace", "")
    return _ErrorFacts(
        exception_type=exception_type,
        message=attributes.get("exception.message", "") or row.body,
        stacktrace=stacktrace,
        frames=_frames(attributes, stacktrace),
        custom=sentry_fingerprint(attributes.get("sentry.fingerprint", "")),
    )


def _span_facts(row: SpanRow) -> _ErrorFacts | None:
    """Read the error facts of a span row.

    Args:
        row: The row.

    Returns:
        The facts, or None when the span did not fail.
    """
    if row.status != "error":
        return None
    event = next((event for event in row.events if event.name == EXCEPTION_EVENT), None)
    attributes = event.attributes if event is not None else {}
    stacktrace = attributes.get("exception.stacktrace", "")
    message = attributes.get("exception.message", "") or row.status_message
    return _ErrorFacts(
        exception_type=attributes.get("exception.type", ""),
        message=message if attributes.get("exception.type") else f"{row.name}: {message}".rstrip(": "),
        stacktrace=stacktrace,
        frames=_frames(attributes, stacktrace),
    )


def _title(facts: _ErrorFacts) -> str:
    """Summarise an error in one line.

    Args:
        facts: The error's facts.

    Returns:
        `Type: message`, the message alone, or `<unknown error>`.
    """
    first_line = facts.message.strip().split("\n", 1)[0]
    parts = [part for part in (facts.exception_type, first_line) if part]
    return (": ".join(parts) or "<unknown error>")[:MAX_TITLE_LENGTH]


def _culprit(frames: Sequence[Frame]) -> str:
    """Name where an error was raised.

    Args:
        frames: The frames, innermost first.

    Returns:
        `module in function` for the innermost significant frame, or empty.
    """
    chosen = significant_frames(frames)
    if not chosen:
        return ""
    top = chosen[0]
    return f"{top.module} in {top.function}" if top.module else top.function


def _occurrence(  # noqa: PLR0913
    *,
    tenant_id: str,
    project_id: str,
    signal: ErrorSignal,
    facts: _ErrorFacts,
    sample: ErrorSample,
    fallback_culprit: str = "",
) -> ErrorOccurrence:
    """Fingerprint one error.

    Args:
        tenant_id: The owning tenant, which is the org.
        project_id: The owning project.
        signal: The signal it came from.
        facts: Its facts.
        sample: The event as a sample.
        fallback_culprit: The culprit to use when no frame names one.

    Returns:
        The occurrence.
    """
    components = fingerprint_components(facts.exception_type, facts.message, facts.frames, facts.custom)
    return ErrorOccurrence(
        org_id=tenant_id,
        project_id=project_id,
        group_id=group_id(project_id, components),
        signal=signal,
        exception_type=facts.exception_type,
        title=_title(facts),
        culprit=_culprit(facts.frames) or fallback_culprit,
        sample=sample,
    )


def log_occurrences(rows: Iterable[LogRow]) -> list[ErrorOccurrence]:
    """Fingerprint the error log rows of a batch.

    Args:
        rows: The batch's log rows.

    Returns:
        One occurrence per error row.
    """
    occurrences: list[ErrorOccurrence] = []
    for row in rows:
        facts = _log_facts(row)
        if facts is None:
            continue
        sample = ErrorSample(
            timestamp_unix_nano=row.timestamp_unix_nano,
            trace_id=row.trace_id,
            span_id=row.span_id,
            service=row.service,
            environment=row.environment,
            release=row.resource.get(RELEASE_RESOURCE, ""),
            message=facts.message[:MAX_SAMPLE_TEXT],
            stacktrace=facts.stacktrace[:MAX_SAMPLE_TEXT],
            event_id=row.attributes.get("sentry.event_id", ""),
        )
        occurrences.append(
            _occurrence(tenant_id=row.tenant_id, project_id=row.project_id, signal="logs", facts=facts, sample=sample)
        )
    return occurrences


def span_occurrences(rows: Iterable[SpanRow]) -> list[ErrorOccurrence]:
    """Fingerprint the failed spans of a batch.

    Args:
        rows: The batch's span rows.

    Returns:
        One occurrence per failed span.
    """
    occurrences: list[ErrorOccurrence] = []
    for row in rows:
        facts = _span_facts(row)
        if facts is None:
            continue
        sample = ErrorSample(
            timestamp_unix_nano=row.timestamp_unix_nano,
            trace_id=row.trace_id,
            span_id=row.span_id,
            service=row.service,
            environment=row.environment,
            release=row.resource.get(RELEASE_RESOURCE, ""),
            message=facts.message[:MAX_SAMPLE_TEXT],
            stacktrace=facts.stacktrace[:MAX_SAMPLE_TEXT],
            event_id="",
        )
        occurrences.append(
            _occurrence(
                tenant_id=row.tenant_id,
                project_id=row.project_id,
                signal="spans",
                facts=facts,
                sample=sample,
                fallback_culprit=row.name,
            )
        )
    return occurrences


def aggregate(occurrences: Iterable[ErrorOccurrence]) -> list[GroupUpdate]:
    """Fold a batch's occurrences into one update per group.

    The latest occurrence in each group supplies the title, culprit and sample.

    Args:
        occurrences: The batch's occurrences.

    Returns:
        One update per org, project and group, in the order each group first appeared.
    """
    updates: dict[tuple[str, str, str], GroupUpdate] = {}
    for occurrence in occurrences:
        key = (occurrence.org_id, occurrence.project_id, occurrence.group_id)
        moment = occurrence.sample.timestamp_unix_nano
        hour = hour_bucket(moment)
        origin = (occurrence.sample.service, occurrence.sample.environment)
        current = updates.get(key)
        if current is None:
            updates[key] = _update_from(
                occurrence, count=1, first=moment, hourly={hour: 1}, origins=frozenset({origin})
            )
            continue
        hourly = dict(current.hourly)
        hourly[hour] = hourly.get(hour, 0) + 1
        first = min(current.first_seen_unix_nano, moment)
        origins = current.origins | {origin}
        if moment >= current.last_seen_unix_nano:
            updates[key] = _update_from(
                occurrence, count=current.count + 1, first=first, hourly=hourly, origins=origins
            )
        else:
            updates[key] = replace(
                current, count=current.count + 1, first_seen_unix_nano=first, hourly=hourly, origins=origins
            )
    return list(updates.values())


def _update_from(
    occurrence: ErrorOccurrence,
    *,
    count: int,
    first: int,
    hourly: dict[str, int],
    origins: frozenset[tuple[str, str]],
) -> GroupUpdate:
    """Build a group update whose latest occurrence is the given one.

    Args:
        occurrence: The latest occurrence.
        count: The batch's occurrences of the group so far.
        first: The earliest occurrence's timestamp.
        hourly: The occurrences per hour so far.
        origins: The service and environment pairs so far.

    Returns:
        The update.
    """
    return GroupUpdate(
        org_id=occurrence.org_id,
        project_id=occurrence.project_id,
        group_id=occurrence.group_id,
        signal=occurrence.signal,
        exception_type=occurrence.exception_type,
        title=occurrence.title,
        culprit=occurrence.culprit,
        count=count,
        first_seen_unix_nano=first,
        last_seen_unix_nano=occurrence.sample.timestamp_unix_nano,
        sample=occurrence.sample,
        hourly=hourly,
        origins=origins,
    )
