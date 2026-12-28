"""The structured query language a client sends: filters, time ranges and the six query shapes.

Nothing here is SQL. Every field is a value the compiler binds as a parameter, or a closed
choice the compiler maps to a fixed SQL fragment. Attribute keys are also bound, and are held
to an allowlist pattern so that a key can never carry anything but a plain dotted name.
"""

from __future__ import annotations

from typing import Annotated, Final, Literal, Self

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StringConstraints, model_validator

Severity = Literal["TRACE", "DEBUG", "INFO", "WARN", "ERROR", "FATAL"]
"""An OTel severity name, each covering a band of four severity numbers."""

AttributeScope = Literal["attributes", "resource"]
"""Which map an attribute filter reads: the record's own attributes or its resource's."""

AttributeOperator = Literal["equals", "contains"]
"""How an attribute filter compares: exact match, or case-sensitive substring."""

BucketWidth = Literal["1m", "5m", "15m", "1h", "6h", "1d"]
"""The histogram bucket widths a client may ask for."""

TraceSort = Literal["newest", "slowest"]
"""How trace search orders its traces: latest root start first, or longest root duration first."""

ATTRIBUTE_KEY_PATTERN: Final = r"^[A-Za-z0-9_][A-Za-z0-9_.:/@-]{0,127}$"
"""The allowlist an attribute key must match: an OTel-style dotted name, at most 128 characters."""

TRACE_ID_PATTERN: Final = r"^[0-9a-f]{32}$"
"""A trace id as ingest stores it: 32 lower-case hex characters."""

MAX_FILTER_VALUES: Final = 20
"""The most values one project, service, environment or severity list may hold."""

MAX_ATTRIBUTE_FILTERS: Final = 10
"""The most attribute filters one query may carry."""

MAX_SEARCH_LIMIT: Final = 10_000
"""The most rows a log search or trace lookup returns across all its pages."""

DEFAULT_SEARCH_LIMIT: Final = 1_000
"""The row cap a log search uses when the client names none."""

MAX_TRACE_SEARCH_LIMIT: Final = 1_000
"""The most traces one trace search returns across all its pages."""

DEFAULT_TRACE_SEARCH_LIMIT: Final = 100
"""The trace cap a trace search uses when the client names none."""

FilterValue = Annotated[str, StringConstraints(min_length=1, max_length=256)]
"""A project id, service, environment or operation name to match exactly."""

AttributeKey = Annotated[str, StringConstraints(pattern=ATTRIBUTE_KEY_PATTERN)]
"""An attribute or resource key, held to the allowlist pattern."""

AttributeValue = Annotated[str, StringConstraints(max_length=1024)]
"""An attribute value to compare against."""

SearchText = Annotated[str, StringConstraints(min_length=1, max_length=512)]
"""Free text to find in a log body, case-insensitively."""

TraceId = Annotated[str, StringConstraints(pattern=TRACE_ID_PATTERN)]
"""A trace id, 32 lower-case hex characters."""


class _Model(BaseModel):
    """Base for every request model: immutable, and unknown fields are refused."""

    model_config = ConfigDict(frozen=True, extra="forbid")


class TimeRange(_Model):
    """A half-open time range over event timestamps, `[start, end)`.

    Attributes:
        start: The inclusive start, with a timezone.
        end: The exclusive end, with a timezone, after `start`.
    """

    start: AwareDatetime
    end: AwareDatetime

    @model_validator(mode="after")
    def _end_after_start(self) -> Self:
        """Refuse an empty or inverted range.

        Returns:
            The validated range.

        Raises:
            ValueError: When `end` is not after `start`.
        """
        if self.end <= self.start:
            msg = "end must be after start"
            raise ValueError(msg)
        return self


class AttributeFilter(_Model):
    """One comparison against an attribute or resource map entry.

    Attributes:
        scope: Which map to read.
        key: The map key, held to the allowlist pattern.
        op: Exact match or substring.
        value: The value to compare against.
    """

    scope: AttributeScope = "attributes"
    key: AttributeKey
    op: AttributeOperator = "equals"
    value: AttributeValue


class LogFilter(_Model):
    """Conditions a log record must meet, all of them; each list matches any of its values.

    Attributes:
        projects: Project ids to keep, or empty for every project of the tenant.
        services: Service names to keep, or empty for every service.
        environments: Deployment environments to keep, or empty for every environment.
        severities: Severity bands to keep, or empty for every severity.
        attributes: Attribute comparisons, every one of which must hold.
        text: Free text the body must contain, case-insensitively, or None.
    """

    projects: tuple[FilterValue, ...] = Field(default=(), max_length=MAX_FILTER_VALUES)
    services: tuple[FilterValue, ...] = Field(default=(), max_length=MAX_FILTER_VALUES)
    environments: tuple[FilterValue, ...] = Field(default=(), max_length=MAX_FILTER_VALUES)
    severities: tuple[Severity, ...] = Field(default=(), max_length=MAX_FILTER_VALUES)
    attributes: tuple[AttributeFilter, ...] = Field(default=(), max_length=MAX_ATTRIBUTE_FILTERS)
    text: SearchText | None = None


class LogSearchRequest(_Model):
    """A filtered log search over a time range, newest first.

    Attributes:
        time_range: The event time range to search.
        filter: The conditions a record must meet.
        limit: The most records to return across every page.
    """

    time_range: TimeRange
    filter: LogFilter = LogFilter()
    limit: int = Field(default=DEFAULT_SEARCH_LIMIT, ge=1, le=MAX_SEARCH_LIMIT)


class TraceRequest(_Model):
    """Every span of one trace, oldest first.

    Attributes:
        trace_id: The trace to fetch.
        time_range: Where to look, or None for the default lookback ending now.
        projects: Project ids to keep spans from, or empty for every project of the tenant.
    """

    trace_id: TraceId
    time_range: TimeRange | None = None
    projects: tuple[FilterValue, ...] = Field(default=(), max_length=MAX_FILTER_VALUES)


class HistogramRequest(_Model):
    """Counts of matching log records per fixed-width time bucket.

    Attributes:
        time_range: The event time range to count over.
        filter: The conditions a record must meet.
        bucket: The bucket width.
        group_by: `severity` to count each severity separately within a bucket, or None for one count per bucket.
    """

    time_range: TimeRange
    filter: LogFilter = LogFilter()
    bucket: BucketWidth = "5m"
    group_by: Literal["severity"] | None = None


class SpanFilter(_Model):
    """Conditions a span must meet, all of them; each list matches any of its values.

    Attributes:
        projects: Project ids to keep, or empty for every project of the tenant.
        services: Service names to keep, or empty for every service.
        environments: Deployment environments to keep, or empty for every environment.
        operations: Span names to keep, or empty for every operation.
        attributes: Attribute comparisons, every one of which must hold.
    """

    projects: tuple[FilterValue, ...] = Field(default=(), max_length=MAX_FILTER_VALUES)
    services: tuple[FilterValue, ...] = Field(default=(), max_length=MAX_FILTER_VALUES)
    environments: tuple[FilterValue, ...] = Field(default=(), max_length=MAX_FILTER_VALUES)
    operations: tuple[FilterValue, ...] = Field(default=(), max_length=MAX_FILTER_VALUES)
    attributes: tuple[AttributeFilter, ...] = Field(default=(), max_length=MAX_ATTRIBUTE_FILTERS)


class ErrorCountsRequest(_Model):
    """Counts of error spans and all spans per service over a time range.

    Attributes:
        time_range: The event time range to count over.
        filter: The conditions a span must meet.
    """

    time_range: TimeRange
    filter: SpanFilter = SpanFilter()


class LatencyRequest(_Model):
    """The p50, p95 and p99 span duration per service and operation over a time range.

    Attributes:
        time_range: The event time range to measure over.
        filter: The conditions a span must meet.
    """

    time_range: TimeRange
    filter: SpanFilter = SpanFilter()


class TraceSearchFilter(_Model):
    """Conditions a trace must meet, all of them; each list matches any of its values.

    The service, environment, operation and duration conditions are on the trace's root span.

    Attributes:
        projects: Project ids to keep, or empty for every project of the tenant.
        services: Root service names to keep, or empty for every service.
        environments: Root deployment environments to keep, or empty for every environment.
        operations: Root span names to keep, or empty for every operation.
        min_duration_ns: The shortest root duration to keep, inclusive, or None.
        max_duration_ns: The longest root duration to keep, inclusive, or None.
        error: True for traces with at least one error span, False for traces with none, None for both.
    """

    projects: tuple[FilterValue, ...] = Field(default=(), max_length=MAX_FILTER_VALUES)
    services: tuple[FilterValue, ...] = Field(default=(), max_length=MAX_FILTER_VALUES)
    environments: tuple[FilterValue, ...] = Field(default=(), max_length=MAX_FILTER_VALUES)
    operations: tuple[FilterValue, ...] = Field(default=(), max_length=MAX_FILTER_VALUES)
    min_duration_ns: int | None = Field(default=None, ge=0)
    max_duration_ns: int | None = Field(default=None, ge=0)
    error: bool | None = None

    @model_validator(mode="after")
    def _ordered_durations(self) -> Self:
        """Refuse a minimum duration above the maximum.

        Returns:
            The validated filter.

        Raises:
            ValueError: When both bounds are set and the minimum exceeds the maximum.
        """
        if (
            self.min_duration_ns is not None
            and self.max_duration_ns is not None
            and self.min_duration_ns > self.max_duration_ns
        ):
            msg = "min_duration_ns must not exceed max_duration_ns"
            raise ValueError(msg)
        return self


class TraceSearchRequest(_Model):
    """A search for traces whose root span started in a time range, one row per trace.

    Attributes:
        time_range: The range the root span must start in.
        filter: The conditions a trace must meet.
        sort: Newest root first, or slowest root first.
        limit: The most traces to return across every page.
    """

    time_range: TimeRange
    filter: TraceSearchFilter = TraceSearchFilter()
    sort: TraceSort = "newest"
    limit: int = Field(default=DEFAULT_TRACE_SEARCH_LIMIT, ge=1, le=MAX_TRACE_SEARCH_LIMIT)
