"""Property tests: no request can make the compiler read another tenant's partition or an unbounded range."""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Final

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from app.domains.query.compiler import (
    Caller,
    CompiledQuery,
    PartitionWindow,
    QueryRejectedError,
    compile_error_counts,
    compile_histogram,
    compile_latency,
    compile_log_search,
    compile_trace,
    compile_trace_search,
    to_unix_nano,
)
from app.domains.query.filters import (
    ATTRIBUTE_KEY_PATTERN,
    AttributeFilter,
    ErrorCountsRequest,
    HistogramRequest,
    LatencyRequest,
    LogFilter,
    LogSearchRequest,
    SpanFilter,
    TimeRange,
    TraceRequest,
    TraceSearchFilter,
    TraceSearchRequest,
)

if TYPE_CHECKING:
    from collections.abc import Callable

PIN: Final = '(tenant = ? AND signal = ? AND dt BETWEEN ? AND ? AND "timestamp" >= ? AND "timestamp" < ?)'
"""The conjunction every statement must open its WHERE clause with."""

WHERE_BODY: Final = re.compile(r" WHERE (.*?)(?: ORDER BY | GROUP BY |\), \w+ AS \(|$)")
"""Captures each WHERE clause of a statement, a common table expression's ending at its closing parenthesis."""

tenants = st.from_regex(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", fullmatch=True)
hostile_text = st.text(min_size=1, max_size=64).filter(lambda value: value.strip() != "")
values = st.one_of(
    hostile_text,
    st.sampled_from(["' OR 1=1 --", "tenant-b", "x') OR (tenant = 'b", "*", "../", "?", "%"]),
)
attribute_filters = st.builds(
    AttributeFilter,
    scope=st.sampled_from(["attributes", "resource"]),
    key=st.from_regex(ATTRIBUTE_KEY_PATTERN, fullmatch=True),
    op=st.sampled_from(["equals", "contains"]),
    value=st.text(max_size=64),
)
log_filters = st.builds(
    LogFilter,
    services=st.lists(values, max_size=3).map(tuple),
    environments=st.lists(values, max_size=3).map(tuple),
    severities=st.lists(st.sampled_from(["TRACE", "DEBUG", "INFO", "WARN", "ERROR", "FATAL"]), max_size=3).map(tuple),
    attributes=st.lists(attribute_filters, max_size=3).map(tuple),
    text=st.one_of(st.none(), values),
)
span_filters = st.builds(
    SpanFilter,
    services=st.lists(values, max_size=3).map(tuple),
    environments=st.lists(values, max_size=3).map(tuple),
    operations=st.lists(values, max_size=3).map(tuple),
    attributes=st.lists(attribute_filters, max_size=3).map(tuple),
)
moments = st.datetimes(
    min_value=datetime(2020, 1, 1),  # noqa: DTZ001
    max_value=datetime(2035, 1, 1),  # noqa: DTZ001
    timezones=st.sampled_from([UTC]),
)
durations = st.timedeltas(min_value=timedelta(microseconds=1), max_value=timedelta(days=30))
max_ranges = st.timedeltas(min_value=timedelta(minutes=1), max_value=timedelta(days=14))
windows = st.builds(
    PartitionWindow,
    clock_skew=st.timedeltas(min_value=timedelta(0), max_value=timedelta(hours=6)),
    arrival_delay=st.timedeltas(min_value=timedelta(0), max_value=timedelta(hours=6)),
)


def _top_level_conjuncts(where: str) -> list[str]:
    """Split a WHERE clause on the ANDs outside every parenthesis.

    Args:
        where: The clause body.

    Returns:
        The top-level conjuncts.
    """
    parts: list[str] = []
    depth = 0
    start = 0
    index = 0
    while index < len(where):
        character = where[index]
        if character == "(":
            depth += 1
        elif character == ")":
            depth -= 1
        elif depth == 0 and where.startswith(" AND ", index):
            parts.append(where[start:index])
            index += len(" AND ")
            start = index
            continue
        index += 1
    parts.append(where[start:])
    return parts


def _compile(  # noqa: PLR0913
    shape: str,
    *,
    start: datetime,
    duration: timedelta,
    log_filter: LogFilter,
    span_filter: SpanFilter,
    window: PartitionWindow,
) -> Callable[[Caller], CompiledQuery]:
    """Build a compile call for one shape over one range and filter.

    Args:
        shape: The query shape.
        start: The range start.
        duration: The range length.
        log_filter: The filter, for the log shapes.
        span_filter: The filter, for the span aggregates.
        window: The partition window.

    Returns:
        A function compiling the request for a caller.
    """
    time_range = TimeRange(start=start, end=start + duration)
    if shape == "error_counts":
        errors = ErrorCountsRequest(time_range=time_range, filter=span_filter)
        return lambda caller: compile_error_counts(errors, caller, window=window)
    if shape == "latency_percentiles":
        latency = LatencyRequest(time_range=time_range, filter=span_filter)
        return lambda caller: compile_latency(latency, caller, window=window)
    if shape == "trace_search":
        search = TraceSearchRequest(
            time_range=time_range,
            filter=TraceSearchFilter(
                services=span_filter.services,
                environments=span_filter.environments,
                operations=span_filter.operations,
            ),
        )
        return lambda caller: compile_trace_search(search, caller, window=window)
    if shape == "log_search":
        request = LogSearchRequest(time_range=time_range, filter=log_filter)
        return lambda caller: compile_log_search(request, caller, window=window)
    if shape in {"histogram", "histogram_by_severity"}:
        histogram = HistogramRequest(
            time_range=time_range,
            filter=log_filter,
            bucket="1d",
            group_by="severity" if shape == "histogram_by_severity" else None,
        )
        return lambda caller: compile_histogram(histogram, caller, window=window)
    trace = TraceRequest(trace_id="ab" * 16, time_range=time_range)
    return lambda caller: compile_trace(trace, caller, now=start, window=window)


def _blank(log_filter: LogFilter) -> LogFilter:
    """Replace every client value in a filter with a constant, keeping its structure.

    Args:
        log_filter: The filter.

    Returns:
        The same filter with every free value set to `x`.
    """
    return LogFilter(
        services=tuple("x" for _ in log_filter.services),
        environments=tuple("x" for _ in log_filter.environments),
        severities=log_filter.severities,
        attributes=tuple(
            AttributeFilter(scope=item.scope, key="x", op=item.op, value="x") for item in log_filter.attributes
        ),
        text=None if log_filter.text is None else "x",
    )


def _blank_spans(span_filter: SpanFilter) -> SpanFilter:
    """Replace every client value in a span filter with a constant, keeping its structure.

    Args:
        span_filter: The filter.

    Returns:
        The same filter with every free value set to `x`.
    """
    return SpanFilter(
        services=tuple("x" for _ in span_filter.services),
        environments=tuple("x" for _ in span_filter.environments),
        operations=tuple("x" for _ in span_filter.operations),
        attributes=tuple(
            AttributeFilter(scope=item.scope, key="x", op=item.op, value="x") for item in span_filter.attributes
        ),
    )


@settings(max_examples=400, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(
    shape=st.sampled_from(
        [
            "log_search",
            "trace",
            "histogram",
            "histogram_by_severity",
            "error_counts",
            "latency_percentiles",
            "trace_search",
        ]
    ),
    tenant=tenants,
    start=moments,
    duration=durations,
    max_range=max_ranges,
    log_filter=log_filters,
    span_filter=span_filters,
    window=windows,
)
def test_compiled_queries_stay_inside_the_callers_tenant_and_a_bounded_range(  # noqa: PLR0913
    *,
    shape: str,
    tenant: str,
    start: datetime,
    duration: timedelta,
    max_range: timedelta,
    log_filter: LogFilter,
    span_filter: SpanFilter,
    window: PartitionWindow,
) -> None:
    """Whatever the request, the statement reads only the caller's partitions over at most the plan's range."""
    caller = Caller(tenant_id=tenant, max_range=max_range)
    compile_for = _compile(
        shape, start=start, duration=duration, log_filter=log_filter, span_filter=span_filter, window=window
    )
    if duration > max_range:
        with pytest.raises(QueryRejectedError):
            compile_for(caller)
        return
    compiled = compile_for(caller)

    assert compiled.shape == shape.removesuffix("_by_severity")
    pin_at = 1 if compiled.shape == "histogram" else 0
    pinned = compiled.parameters[pin_at : pin_at + 6]
    assert compiled.tenant_id == tenant
    assert pinned[0] == tenant
    assert pinned[1] == compiled.signal
    assert pinned[4] == compiled.start_unix_nano == to_unix_nano(start)
    assert pinned[5] == compiled.end_unix_nano == to_unix_nano(start + duration)
    assert (
        0 < compiled.end_unix_nano - compiled.start_unix_nano <= to_unix_nano(start + max_range) - to_unix_nano(start)
    )

    relation = f"FROM {compiled.signal}"
    reads = [match for match in WHERE_BODY.finditer(compiled.sql) if compiled.sql[: match.start()].endswith(relation)]
    assert reads
    assert compiled.sql.count(relation) == len(reads)
    for match in reads:
        conjuncts = _top_level_conjuncts(match.group(1))
        assert conjuncts[0] == PIN
        assert all(part.startswith("(") and part.endswith(")") for part in conjuncts)
    assert compiled.sql.count(" WHERE ") == len(reads) + (1 if compiled.shape == "trace_search" else 0)
    assert compiled.sql.count("?") == len(compiled.parameters)

    prefix = f"tenant={tenant}/signal={compiled.signal}/"
    assert compiled.partitions
    assert all(path.startswith(prefix) and "*" not in path for path in compiled.partition_prefixes())
    first = datetime.strptime(f"{compiled.partitions[0].dt} {compiled.partitions[0].hour}", "%Y-%m-%d %H").replace(
        tzinfo=UTC
    )
    last = datetime.strptime(f"{compiled.partitions[-1].dt} {compiled.partitions[-1].hour}", "%Y-%m-%d %H").replace(
        tzinfo=UTC
    )
    assert first > start - window.clock_skew - timedelta(hours=1)
    assert last <= start + duration + window.arrival_delay
    assert len(compiled.partitions) <= (max_range + window.clock_skew + window.arrival_delay) / timedelta(hours=1) + 2
    assert pinned[2] == compiled.partitions[0].dt
    assert pinned[3] == compiled.partitions[-1].dt

    blank = _compile(
        shape,
        start=start,
        duration=duration,
        log_filter=_blank(log_filter),
        span_filter=_blank_spans(span_filter),
        window=window,
    )(caller)
    assert blank.sql == compiled.sql
