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
    is_app_frame,
    parse_stacktrace,
    sentry_fingerprint,
    sentry_frames,
    significant_frames,
    trim_stacktrace,
)
from app.domains.error_groups.models import (
    ErrorOccurrence,
    ErrorSample,
    ErrorSignal,
    GroupUpdate,
    SampleFrame,
    Tally,
)

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping, Sequence

    from app.domains.error_groups.models import Frame
    from app.domains.ingest.rows import LogRow, SpanRow

ERROR_SEVERITY: Final = 17
"""The lowest OTel severity number that is an error."""

MAX_TITLE_LENGTH: Final = 200
"""The longest title a group keeps."""

MAX_SAMPLE_TEXT: Final = 2048
"""The most characters of message, or bytes of stack trace, a sample keeps, which bounds each write's size."""

MAX_SAMPLE_FRAMES: Final = 30
"""The most frames a sample keeps, the innermost ones."""

MAX_FRAME_NAME_BYTES: Final = 128
"""The most bytes of a frame's module or function a sample keeps."""

MAX_FILENAME_BYTES: Final = 160
"""The most bytes of a frame's file name a sample keeps, from its end."""

MAX_SAMPLE_TAGS: Final = 50
"""The most tags a sample keeps."""

MAX_TAG_KEY_BYTES: Final = 128
"""The longest tag key a sample keeps; a tag with a longer one is left out."""

MAX_TAG_VALUE_BYTES: Final = 200
"""The most bytes of a tag's value a sample keeps."""

TAG_PREFIX: Final = "tag."
"""What ingest puts before a Sentry tag's key to store it as an attribute."""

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
    structured = sentry_frames(attributes.get("sentry.frames", ""), attributes.get("sentry.frame_locations", ""))
    return structured or parse_stacktrace(stacktrace)


def _cut(text: str, limit: int, *, keep_end: bool = False) -> str:
    """Cut text to a size without splitting a character.

    Args:
        text: The text.
        limit: The most UTF-8 bytes to keep.
        keep_end: Whether to keep the end rather than the start.

    Returns:
        The text, with anything UTF-8 cannot encode replaced.
    """
    raw = text.encode("utf-8", "replace")
    return (raw[-limit:] if keep_end else raw[:limit]).decode("utf-8", "ignore")


def _sample_frames(frames: Sequence[Frame]) -> tuple[SampleFrame, ...]:
    """Choose and bound the frames a sample shows.

    Args:
        frames: Every frame, innermost first.

    Returns:
        The innermost `MAX_SAMPLE_FRAMES`, innermost first.
    """
    return tuple(
        SampleFrame(
            module=_cut(frame.module, MAX_FRAME_NAME_BYTES),
            function=_cut(frame.function, MAX_FRAME_NAME_BYTES),
            filename=_cut(frame.filename, MAX_FILENAME_BYTES, keep_end=True),
            lineno=frame.lineno,
            in_app=is_app_frame(frame),
        )
        for frame in frames[:MAX_SAMPLE_FRAMES]
    )


def _sample_tags(attributes: Mapping[str, str]) -> dict[str, str]:
    """Read the Sentry tags a sample shows from a row's attributes.

    Args:
        attributes: The row's attributes.

    Returns:
        The first `MAX_SAMPLE_TAGS` tags by key, without their prefix.
    """
    tags: dict[str, str] = {}
    for name in sorted(attributes):
        key = name.removeprefix(TAG_PREFIX)
        if not key or key == name or len(key.encode("utf-8", "surrogatepass")) > MAX_TAG_KEY_BYTES:
            continue
        if len(tags) == MAX_SAMPLE_TAGS:
            break
        tags[_cut(key, MAX_TAG_KEY_BYTES)] = _cut(attributes[name], MAX_TAG_VALUE_BYTES)
    return tags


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
            stacktrace=trim_stacktrace(facts.stacktrace, MAX_SAMPLE_TEXT),
            event_id=row.attributes.get("sentry.event_id", ""),
            frames=_sample_frames(facts.frames),
            tags=_sample_tags(row.attributes),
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
            stacktrace=trim_stacktrace(facts.stacktrace, MAX_SAMPLE_TEXT),
            event_id="",
            frames=_sample_frames(facts.frames),
            tags=_sample_tags(row.attributes),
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


def _tallied(tallies: Mapping[str, Tally], name: str, moment: int) -> dict[str, Tally]:
    """Count one more occurrence of a name.

    Args:
        tallies: The counts so far.
        name: The release or environment, or empty, which is not counted.
        moment: When it happened.

    Returns:
        The counts with this one added.
    """
    counted = dict(tallies)
    if name:
        current = counted.get(name)
        counted[name] = (
            Tally(count=1, last_seen_unix_nano=moment)
            if current is None
            else Tally(count=current.count + 1, last_seen_unix_nano=max(current.last_seen_unix_nano, moment))
        )
    return counted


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
        updates[key] = _folded(updates.get(key), occurrence)
    return list(updates.values())


def _folded(current: GroupUpdate | None, occurrence: ErrorOccurrence) -> GroupUpdate:
    """Add one occurrence to its group's update.

    Args:
        current: The update so far, or None for the group's first occurrence.
        occurrence: The occurrence.

    Returns:
        The update, describing the later of the two.
    """
    sample = occurrence.sample
    moment = sample.timestamp_unix_nano
    hour = hour_bucket(moment)
    latest = GroupUpdate(
        org_id=occurrence.org_id,
        project_id=occurrence.project_id,
        group_id=occurrence.group_id,
        signal=occurrence.signal,
        exception_type=occurrence.exception_type,
        title=occurrence.title,
        culprit=occurrence.culprit,
        count=1,
        first_seen_unix_nano=moment,
        last_seen_unix_nano=moment,
        sample=sample,
        hourly={hour: 1},
        origins=frozenset({(sample.service, sample.environment)}),
        releases=_tallied({}, sample.release, moment),
        environments=_tallied({}, sample.environment, moment),
    )
    if current is None:
        return latest
    return replace(
        latest if moment >= current.last_seen_unix_nano else current,
        count=current.count + 1,
        first_seen_unix_nano=min(current.first_seen_unix_nano, moment),
        hourly={**current.hourly, hour: current.hourly.get(hour, 0) + 1},
        origins=current.origins | latest.origins,
        releases=_tallied(current.releases, sample.release, moment),
        environments=_tallied(current.environments, sample.environment, moment),
    )
