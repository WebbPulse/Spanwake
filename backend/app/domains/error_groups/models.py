"""The error group domain's values: frames, occurrences, the per-batch update and the stored group."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Final, Literal

GroupState = Literal["unresolved", "resolved", "ignored"]
"""Where a group stands in triage. A resolved group reopens to unresolved when it recurs."""

ErrorSignal = Literal["logs", "spans"]
"""The storage signal an occurrence was read from."""

GroupSort = Literal["last_seen", "event_count"]
"""What a list of groups is ordered by."""

SortOrder = Literal["desc", "asc"]
"""Which end of the order a list starts from."""

GROUP_PAGE_SIZE: Final = 50
"""The most groups one list page holds by default."""

MAX_GROUP_PAGE_SIZE: Final = 100
"""The most groups one list page may hold."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Frame:
    """One normalised stack frame, free of line numbers and deployment-specific paths.

    Attributes:
        module: The module, or the file path reduced to its last stable segments.
        function: The function name, `<anonymous>` when the frame has none.
        in_app: Whether the frame is the application's own code, None when unknown.
    """

    module: str
    function: str
    in_app: bool | None


@dataclass(frozen=True, slots=True, kw_only=True)
class ErrorSample:
    """The latest event a group saw, kept so a developer can read one without a query.

    Attributes:
        timestamp_unix_nano: When the event happened.
        trace_id: The correlated trace id, or empty.
        span_id: The correlated span id, or empty.
        service: The emitting service.
        environment: The deployment environment, or empty.
        release: The resource's `service.version`, or empty.
        message: The event's message as sent.
        stacktrace: The stack trace text, cut to a bounded size, or empty.
        event_id: The Sentry event id, or empty for OTLP data.
    """

    timestamp_unix_nano: int
    trace_id: str
    span_id: str
    service: str
    environment: str
    release: str
    message: str
    stacktrace: str
    event_id: str


@dataclass(frozen=True, slots=True, kw_only=True)
class ErrorOccurrence:
    """One error event, fingerprinted and ready to be counted against its group.

    Attributes:
        org_id: The owning org, the ingest tenant.
        project_id: The owning project.
        group_id: The fingerprint, 32 lower-case hex characters.
        signal: Whether it came from a log or a span.
        exception_type: The exception type, or empty.
        title: A one-line summary, such as `KeyError: 'sku'`.
        culprit: Where it was raised, such as `app.cart in lookup`, or empty.
        sample: The event itself.
    """

    org_id: str
    project_id: str
    group_id: str
    signal: ErrorSignal
    exception_type: str
    title: str
    culprit: str
    sample: ErrorSample


@dataclass(frozen=True, slots=True, kw_only=True)
class GroupUpdate:
    """Everything one ingest batch adds to one group, applied as one atomic update.

    Attributes:
        org_id: The owning org.
        project_id: The owning project.
        group_id: The fingerprint.
        signal: The signal of the latest occurrence.
        exception_type: The latest occurrence's exception type.
        title: The latest occurrence's title.
        culprit: The latest occurrence's culprit.
        count: How many occurrences the batch carried.
        first_seen_unix_nano: The earliest occurrence in the batch.
        last_seen_unix_nano: The latest occurrence in the batch.
        sample: The latest occurrence.
        hourly: The batch's occurrences per UTC hour, keyed `YYYY-MM-DDTHH`.
        origins: Every service and environment pair the batch's occurrences came from.
    """

    org_id: str
    project_id: str
    group_id: str
    signal: ErrorSignal
    exception_type: str
    title: str
    culprit: str
    count: int
    first_seen_unix_nano: int
    last_seen_unix_nano: int
    sample: ErrorSample
    hourly: dict[str, int]
    origins: frozenset[tuple[str, str]] = field(default_factory=frozenset[tuple[str, str]])


@dataclass(frozen=True, slots=True, kw_only=True)
class ErrorGroup:
    """A stored error group.

    Attributes:
        org_id: The owning org.
        project_id: The owning project.
        group_id: The fingerprint.
        signal: The signal of the latest occurrence.
        exception_type: The latest exception type.
        title: The latest title.
        culprit: The latest culprit.
        state: Its triage state.
        event_count: Every occurrence ever counted.
        first_seen_unix_nano: The earliest occurrence.
        last_seen_unix_nano: The latest occurrence.
        state_changed_at_unix_nano: When its state last changed, by a person or by a reopen.
        sample: The latest occurrence.
        services: Every service it was seen in, sorted.
        environments: Every environment it was seen in, sorted.
    """

    org_id: str
    project_id: str
    group_id: str
    signal: ErrorSignal
    exception_type: str
    title: str
    culprit: str
    state: GroupState
    event_count: int
    first_seen_unix_nano: int
    last_seen_unix_nano: int
    state_changed_at_unix_nano: int
    sample: ErrorSample
    services: tuple[str, ...]
    environments: tuple[str, ...]


@dataclass(frozen=True, slots=True, kw_only=True)
class GroupFilters:
    """Which of an org's groups a list holds. Every filter given must match.

    Attributes:
        project_id: Only this project's groups, or None for every project.
        state: Only groups in this state, or None for every state.
        service: Only groups ever seen in this service, or None for every service.
        environment: Only groups ever seen in this environment, or None for every environment.
            With `service` too, the group must have been seen in both at once.
    """

    project_id: str | None = None
    state: GroupState | None = None
    service: str | None = None
    environment: str | None = None


NO_FILTERS: Final = GroupFilters()
"""Every group of the org."""


@dataclass(frozen=True, slots=True, kw_only=True)
class HourlyCount:
    """How many occurrences a group had in one UTC hour.

    Attributes:
        hour: The hour, `YYYY-MM-DDTHH`.
        count: The occurrences.
    """

    hour: str
    count: int
