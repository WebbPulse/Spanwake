"""Compile the structured query language into parameterised SQL pinned to one tenant and time range.

Every compiled statement opens its WHERE clause with the same conjunction: the caller's
`tenant` partition, the shape's `signal` partition, the `dt` partitions the range can touch,
and the event timestamp range. Client conditions are only ever ANDed after it, each one in
its own parentheses and built from fixed fragments with `?` placeholders, so no client input
can widen what the pin selects. The same pin is also expressed as an explicit list of
`tenant=/signal=/dt=/hour=` partitions for engines that read files directly.

Partitions are cut on the server's arrival time while the range is over event time, so the
partition list is widened by a `PartitionWindow` on either side: clock skew before the range
and arrival delay after it. The timestamp predicate keeps the answer exact.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Final, Literal

from app.domains.query.filters import TimeRange

if TYPE_CHECKING:
    from app.domains.query.filters import (
        AttributeFilter,
        BucketWidth,
        ErrorCountsRequest,
        HistogramRequest,
        LatencyRequest,
        LogFilter,
        LogSearchRequest,
        Severity,
        SpanFilter,
        TraceRequest,
    )

Signal = Literal["logs", "spans"]
"""The storage signal a query reads, the `signal=` partition segment and the relation name."""

QueryShape = Literal["log_search", "trace", "histogram", "error_counts", "latency_percentiles"]
"""The query shapes the API answers."""

Dialect = Literal["duckdb", "athena"]
"""The SQL dialect a statement is rendered for; they differ only in map access and the quantile function."""

Parameter = str | int
"""A value bound to one `?` placeholder."""

TENANT_ID_PATTERN: Final = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
"""A tenant id safe to put in a partition path: no separators, no glob characters."""

DEFAULT_MAX_RANGE: Final = timedelta(days=7)
"""The widest time range a query may cover when the caller's plan names no other."""

DEFAULT_TRACE_LOOKBACK: Final = timedelta(hours=24)
"""How far back a trace lookup searches when the client gives no time range."""

MAX_HISTOGRAM_BUCKETS: Final = 2_000
"""The most buckets one histogram may produce."""

TRACE_SPAN_LIMIT: Final = 10_000
"""The most spans one trace lookup returns."""

MAX_AGGREGATE_GROUPS: Final = 1_000
"""The most groups an error count or latency query returns."""

LATENCY_QUANTILES: Final = ((0.5, "p50_ns"), (0.95, "p95_ns"), (0.99, "p99_ns"))
"""Each latency quantile and the column it is returned as."""

ERROR_STATUS: Final = "error"
"""The span status ingest writes for a failed operation."""

NANOS_PER_MICROSECOND: Final = 1_000
"""Nanoseconds in one microsecond."""

EPOCH: Final = datetime(1970, 1, 1, tzinfo=UTC)
"""The Unix epoch."""

_SEVERITY_BANDS: Final[dict[Severity, tuple[int, int]]] = {
    "TRACE": (1, 4),
    "DEBUG": (5, 8),
    "INFO": (9, 12),
    "WARN": (13, 16),
    "ERROR": (17, 20),
    "FATAL": (21, 24),
}
"""The OTel severity number band each severity name covers."""

_BUCKET_WIDTHS: Final[dict[BucketWidth, timedelta]] = {
    "1m": timedelta(minutes=1),
    "5m": timedelta(minutes=5),
    "15m": timedelta(minutes=15),
    "1h": timedelta(hours=1),
    "6h": timedelta(hours=6),
    "1d": timedelta(days=1),
}
"""The duration of each histogram bucket width."""

_LOG_COLUMNS: Final = (
    "timestamp_unix_nano, service, environment, severity_number, severity_text, body, "
    "trace_id, span_id, attributes, resource"
)
"""The log columns a search returns."""

_SPAN_COLUMNS: Final = (
    "timestamp_unix_nano, duration_ns, service, environment, trace_id, span_id, parent_span_id, "
    "name, status, attributes, resource"
)
"""The span columns a trace lookup returns."""

_PIN: Final = (
    "tenant = ? AND signal = ? AND dt BETWEEN ? AND ? AND timestamp_unix_nano >= ? AND timestamp_unix_nano < ?"
)
"""The conjunction every statement's WHERE clause starts with."""


class QueryRejectedError(ValueError):
    """The query is well formed but not allowed for this caller, such as a range over the plan's maximum."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Caller:
    """The authenticated tenant a query runs for, and its plan's limits.

    Attributes:
        tenant_id: The tenant every query is pinned to.
        max_range: The widest time range the tenant's plan allows one query to cover.
    """

    tenant_id: str
    max_range: timedelta = DEFAULT_MAX_RANGE

    def __post_init__(self) -> None:
        """Refuse a tenant id that could escape its partition path, or a non-positive range.

        Raises:
            ValueError: When the tenant id fails the pattern or the range is not positive.
        """
        if not TENANT_ID_PATTERN.fullmatch(self.tenant_id):
            msg = "tenant id is not a safe partition value"
            raise ValueError(msg)
        if self.max_range <= timedelta(0):
            msg = "max_range must be positive"
            raise ValueError(msg)


@dataclass(frozen=True, slots=True, kw_only=True)
class PartitionWindow:
    """How far the partition list reaches past the event range, since partitions use arrival time.

    Attributes:
        clock_skew: How far before the range to look, for senders whose clocks run fast.
        arrival_delay: How far after the range to look, for records that arrive late.
    """

    clock_skew: timedelta = timedelta(hours=1)
    arrival_delay: timedelta = timedelta(hours=1)


@dataclass(frozen=True, slots=True, kw_only=True)
class PartitionHour:
    """One `dt=/hour=` partition, in UTC.

    Attributes:
        dt: The date, `YYYY-MM-DD`.
        hour: The hour, two digits.
    """

    dt: str
    hour: str


@dataclass(frozen=True, slots=True, kw_only=True)
class CompiledQuery:
    """A statement ready for an engine, with the tenant and partitions it is pinned to.

    Attributes:
        shape: The query shape.
        tenant_id: The tenant the statement is pinned to.
        signal: The signal it reads, also the relation name in the SQL.
        dialect: The dialect it is rendered in.
        sql: The statement, with `?` placeholders only.
        parameters: The values for the placeholders, in order.
        start_unix_nano: The inclusive start of the event range.
        end_unix_nano: The exclusive end of the event range.
        partitions: Every hour partition the statement may read, oldest first.
    """

    shape: QueryShape
    tenant_id: str
    signal: Signal
    dialect: Dialect
    sql: str
    parameters: tuple[Parameter, ...]
    start_unix_nano: int
    end_unix_nano: int
    partitions: tuple[PartitionHour, ...] = field(default=())

    def partition_prefixes(self) -> tuple[str, ...]:
        """Name the storage prefixes this query may read, below the retention segment.

        Returns:
            One `tenant=/signal=/dt=/hour=` prefix per partition, without a trailing slash.
        """
        return tuple(
            f"tenant={self.tenant_id}/signal={self.signal}/dt={partition.dt}/hour={partition.hour}"
            for partition in self.partitions
        )


@dataclass(slots=True)
class _Where:
    """An accumulating WHERE clause and its parameters."""

    clauses: list[str] = field(default_factory=list)
    parameters: list[Parameter] = field(default_factory=list)

    def add(self, clause: str, *parameters: Parameter) -> None:
        """Append one parenthesised condition and its parameters.

        Args:
            clause: A fixed SQL fragment with `?` placeholders.
            *parameters: The values for its placeholders.
        """
        self.clauses.append(f"({clause})")
        self.parameters.extend(parameters)


def to_unix_nano(moment: datetime) -> int:
    """Convert an aware datetime to Unix nanoseconds, exactly.

    Args:
        moment: The moment to convert.

    Returns:
        Nanoseconds since the Unix epoch.
    """
    return (moment - EPOCH) // timedelta(microseconds=1) * NANOS_PER_MICROSECOND


def partition_hours(start: datetime, end: datetime, window: PartitionWindow) -> tuple[PartitionHour, ...]:
    """List the hour partitions that can hold events in `[start, end)`.

    Args:
        start: The inclusive event range start.
        end: The exclusive event range end.
        window: How far past the range arrival time can fall.

    Returns:
        The hour partitions, oldest first.
    """
    first = (start - window.clock_skew).astimezone(UTC).replace(minute=0, second=0, microsecond=0)
    last = (end - timedelta(microseconds=1) + window.arrival_delay).astimezone(UTC)
    hours: list[PartitionHour] = []
    current = first
    while current <= last:
        hours.append(PartitionHour(dt=f"{current:%Y-%m-%d}", hour=f"{current:%H}"))
        current += timedelta(hours=1)
    return tuple(hours)


def _map_value(dialect: Dialect, column: str) -> str:
    """Render a read of one map entry whose key is bound, as NULL when absent.

    Args:
        dialect: The target dialect.
        column: The fixed map column name.

    Returns:
        The SQL fragment, with one `?` for the key.
    """
    if dialect == "athena":
        return f"element_at({column}, ?)"
    return f"{column}[?]"


def _attribute_clause(where: _Where, dialect: Dialect, condition: AttributeFilter) -> None:
    """Add one attribute comparison.

    Args:
        where: The clause being built.
        dialect: The target dialect.
        condition: The comparison.
    """
    value = _map_value(dialect, condition.scope)
    if condition.op == "equals":
        where.add(f"{value} = ?", condition.key, condition.value)
    else:
        where.add(f"strpos(coalesce({value}, ''), ?) > 0", condition.key, condition.value)


def _any_of(where: _Where, column: str, values: tuple[str, ...]) -> None:
    """Add an exact match against any of the values, when there are any.

    Args:
        where: The clause being built.
        column: The fixed column name.
        values: The values to match.
    """
    if values:
        where.add(" OR ".join(f"{column} = ?" for _ in values), *values)


def _quantile(dialect: Dialect, column: str, quantile: float) -> str:
    """Render an approximate quantile of a column.

    Args:
        dialect: The target dialect.
        column: The fixed column name.
        quantile: The fixed quantile, between 0 and 1.

    Returns:
        The SQL fragment.
    """
    function = "approx_percentile" if dialect == "athena" else "approx_quantile"
    return f"{function}({column}, {quantile})"


def _span_filter(where: _Where, dialect: Dialect, span_filter: SpanFilter) -> None:
    """Add every condition of a span filter.

    Args:
        where: The clause being built.
        dialect: The target dialect.
        span_filter: The filter.
    """
    _any_of(where, "service", span_filter.services)
    _any_of(where, "environment", span_filter.environments)
    _any_of(where, "name", span_filter.operations)
    for condition in span_filter.attributes:
        _attribute_clause(where, dialect, condition)


def _log_filter(where: _Where, dialect: Dialect, log_filter: LogFilter) -> None:
    """Add every condition of a log filter.

    Args:
        where: The clause being built.
        dialect: The target dialect.
        log_filter: The filter.
    """
    _any_of(where, "service", log_filter.services)
    _any_of(where, "environment", log_filter.environments)
    if log_filter.severities:
        bands = [_SEVERITY_BANDS[severity] for severity in dict.fromkeys(log_filter.severities)]
        where.add(
            " OR ".join("severity_number BETWEEN ? AND ?" for _ in bands),
            *(bound for band in bands for bound in band),
        )
    for condition in log_filter.attributes:
        _attribute_clause(where, dialect, condition)
    if log_filter.text is not None:
        where.add("strpos(lower(body), ?) > 0", log_filter.text.lower())


def _pinned(
    caller: Caller,
    signal: Signal,
    time_range: TimeRange,
    window: PartitionWindow,
) -> tuple[_Where, tuple[PartitionHour, ...], int, int]:
    """Start a WHERE clause pinned to the caller's tenant, the signal and a bounded range.

    Args:
        caller: The tenant the query runs for.
        signal: The signal read.
        time_range: The requested event range.
        window: How far past the range arrival time can fall.

    Returns:
        The pinned clause, its partitions, and the range in Unix nanoseconds.

    Raises:
        QueryRejectedError: When the range is wider than the caller's plan allows.
    """
    if time_range.end - time_range.start > caller.max_range:
        msg = f"the time range may cover at most {caller.max_range}"
        raise QueryRejectedError(msg)
    partitions = partition_hours(time_range.start, time_range.end, window)
    start = to_unix_nano(time_range.start)
    end = to_unix_nano(time_range.end)
    where = _Where()
    where.add(_PIN, caller.tenant_id, signal, partitions[0].dt, partitions[-1].dt, start, end)
    return where, partitions, start, end


def compile_log_search(
    request: LogSearchRequest,
    caller: Caller,
    *,
    dialect: Dialect = "duckdb",
    window: PartitionWindow | None = None,
) -> CompiledQuery:
    """Compile a log search, newest first, capped at the request's limit.

    Args:
        request: The search.
        caller: The tenant it runs for.
        dialect: The target dialect.
        window: The partition window, or None for the default.

    Returns:
        The compiled statement.
    """
    where, partitions, start, end = _pinned(caller, "logs", request.time_range, window or PartitionWindow())
    _log_filter(where, dialect, request.filter)
    sql = (
        f"SELECT {_LOG_COLUMNS} FROM logs WHERE {' AND '.join(where.clauses)} "  # noqa: S608  # nosec B608
        "ORDER BY timestamp_unix_nano DESC, span_id DESC LIMIT ?"
    )
    return CompiledQuery(
        shape="log_search",
        tenant_id=caller.tenant_id,
        signal="logs",
        dialect=dialect,
        sql=sql,
        parameters=(*where.parameters, request.limit),
        start_unix_nano=start,
        end_unix_nano=end,
        partitions=partitions,
    )


def compile_trace(
    request: TraceRequest,
    caller: Caller,
    *,
    now: datetime,
    dialect: Dialect = "duckdb",
    window: PartitionWindow | None = None,
) -> CompiledQuery:
    """Compile a trace lookup, oldest span first.

    Args:
        request: The lookup.
        caller: The tenant it runs for.
        now: The current time, which ends the default lookback.
        dialect: The target dialect.
        window: The partition window, or None for the default.

    Returns:
        The compiled statement.
    """
    lookback = min(DEFAULT_TRACE_LOOKBACK, caller.max_range)
    time_range = request.time_range or TimeRange(start=now - lookback, end=now)
    where, partitions, start, end = _pinned(caller, "spans", time_range, window or PartitionWindow())
    where.add("trace_id = ?", request.trace_id)
    sql = (
        f"SELECT {_SPAN_COLUMNS} FROM spans WHERE {' AND '.join(where.clauses)} "  # noqa: S608  # nosec B608
        "ORDER BY timestamp_unix_nano ASC, span_id ASC LIMIT ?"
    )
    return CompiledQuery(
        shape="trace",
        tenant_id=caller.tenant_id,
        signal="spans",
        dialect=dialect,
        sql=sql,
        parameters=(*where.parameters, TRACE_SPAN_LIMIT),
        start_unix_nano=start,
        end_unix_nano=end,
        partitions=partitions,
    )


def compile_histogram(
    request: HistogramRequest,
    caller: Caller,
    *,
    dialect: Dialect = "duckdb",
    window: PartitionWindow | None = None,
) -> CompiledQuery:
    """Compile a count of matching log records per bucket, oldest bucket first.

    Args:
        request: The histogram.
        caller: The tenant it runs for.
        dialect: The target dialect.
        window: The partition window, or None for the default.

    Returns:
        The compiled statement.

    Raises:
        QueryRejectedError: When the range holds more buckets than allowed.
    """
    width = _BUCKET_WIDTHS[request.bucket]
    if (request.time_range.end - request.time_range.start) / width > MAX_HISTOGRAM_BUCKETS:
        msg = f"the range holds more than {MAX_HISTOGRAM_BUCKETS} buckets of {request.bucket}"
        raise QueryRejectedError(msg)
    where, partitions, start, end = _pinned(caller, "logs", request.time_range, window or PartitionWindow())
    _log_filter(where, dialect, request.filter)
    width_nanos = width // timedelta(microseconds=1) * NANOS_PER_MICROSECOND
    sql = (
        "SELECT timestamp_unix_nano - (timestamp_unix_nano % ?) AS bucket_start_unix_nano, count(*) AS count "  # noqa: S608  # nosec B608
        f"FROM logs WHERE {' AND '.join(where.clauses)} GROUP BY 1 ORDER BY 1"
    )
    return CompiledQuery(
        shape="histogram",
        tenant_id=caller.tenant_id,
        signal="logs",
        dialect=dialect,
        sql=sql,
        parameters=(width_nanos, *where.parameters),
        start_unix_nano=start,
        end_unix_nano=end,
        partitions=partitions,
    )


def compile_error_counts(
    request: ErrorCountsRequest,
    caller: Caller,
    *,
    dialect: Dialect = "duckdb",
    window: PartitionWindow | None = None,
) -> CompiledQuery:
    """Compile a count of error spans and all spans per service, most errors first.

    Args:
        request: The error count.
        caller: The tenant it runs for.
        dialect: The target dialect.
        window: The partition window, or None for the default.

    Returns:
        The compiled statement.
    """
    where, partitions, start, end = _pinned(caller, "spans", request.time_range, window or PartitionWindow())
    _span_filter(where, dialect, request.filter)
    sql = (
        f"SELECT service, count_if(status = '{ERROR_STATUS}') AS error_count, count(*) AS span_count "  # noqa: S608  # nosec B608
        f"FROM spans WHERE {' AND '.join(where.clauses)} "
        "GROUP BY service ORDER BY error_count DESC, service ASC LIMIT ?"
    )
    return CompiledQuery(
        shape="error_counts",
        tenant_id=caller.tenant_id,
        signal="spans",
        dialect=dialect,
        sql=sql,
        parameters=(*where.parameters, MAX_AGGREGATE_GROUPS),
        start_unix_nano=start,
        end_unix_nano=end,
        partitions=partitions,
    )


def compile_latency(
    request: LatencyRequest,
    caller: Caller,
    *,
    dialect: Dialect = "duckdb",
    window: PartitionWindow | None = None,
) -> CompiledQuery:
    """Compile approximate p50, p95 and p99 span durations per service and operation, slowest p99 first.

    Args:
        request: The latency query.
        caller: The tenant it runs for.
        dialect: The target dialect.
        window: The partition window, or None for the default.

    Returns:
        The compiled statement.
    """
    where, partitions, start, end = _pinned(caller, "spans", request.time_range, window or PartitionWindow())
    _span_filter(where, dialect, request.filter)
    quantiles = ", ".join(
        f"{_quantile(dialect, 'duration_ns', quantile)} AS {column}" for quantile, column in LATENCY_QUANTILES
    )
    sql = (
        f"SELECT service, name AS operation, count(*) AS span_count, {quantiles} "  # noqa: S608  # nosec B608
        f"FROM spans WHERE {' AND '.join(where.clauses)} "
        "GROUP BY service, name ORDER BY p99_ns DESC, service ASC, operation ASC LIMIT ?"
    )
    return CompiledQuery(
        shape="latency_percentiles",
        tenant_id=caller.tenant_id,
        signal="spans",
        dialect=dialect,
        sql=sql,
        parameters=(*where.parameters, MAX_AGGREGATE_GROUPS),
        start_unix_nano=start,
        end_unix_nano=end,
        partitions=partitions,
    )
