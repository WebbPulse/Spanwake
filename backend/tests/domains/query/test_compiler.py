"""SQL generation for each query shape, and the limits the compiler enforces."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from pydantic import ValidationError

from app.domains.query.compiler import (
    Caller,
    PartitionHour,
    PartitionWindow,
    QueryRejectedError,
    compile_error_counts,
    compile_histogram,
    compile_latency,
    compile_log_search,
    compile_trace,
    to_unix_nano,
)
from app.domains.query.filters import (
    AttributeFilter,
    ErrorCountsRequest,
    HistogramRequest,
    LatencyRequest,
    LogFilter,
    LogSearchRequest,
    SpanFilter,
    TimeRange,
    TraceRequest,
)

START = datetime(2026, 12, 9, 7, 30, tzinfo=UTC)
END = datetime(2026, 12, 9, 8, 15, tzinfo=UTC)
CALLER = Caller(tenant_id="tenant-a")
PIN = '(tenant = ? AND signal = ? AND dt BETWEEN ? AND ? AND "timestamp" >= ? AND "timestamp" < ?)'
LOG_COLUMNS = (
    "\"timestamp\" AS timestamp_unix_nano, coalesce(project_id, '') AS project_id, service, environment, severity, "
    "body, trace_id, span_id, coalesce(scope_name, '') AS scope_name, coalesce(scope_version, '') AS scope_version, "
    "attributes, resource"
)
SPAN_COLUMNS = (
    "\"timestamp\" AS timestamp_unix_nano, duration_ns, coalesce(project_id, '') AS project_id, service, environment, "
    "trace_id, span_id, parent_span_id, coalesce(trace_state, '') AS trace_state, name, "
    "coalesce(kind, 'unspecified') AS kind, status, coalesce(status_message, '') AS status_message, "
    "coalesce(scope_name, '') AS scope_name, coalesce(scope_version, '') AS scope_version, "
    "coalesce(events, '[]') AS events, coalesce(links, '[]') AS links, attributes, resource"
)


def _range() -> TimeRange:
    """Build the 45 minute range most tests use.

    Returns:
        The range.
    """
    return TimeRange(start=START, end=END)


def _pin_parameters(signal: str) -> tuple[str | int, ...]:
    """Build the parameters the pin binds for the default range.

    Args:
        signal: The signal read.

    Returns:
        The pin parameters.
    """
    return ("tenant-a", signal, "2026-12-09", "2026-12-09", to_unix_nano(START), to_unix_nano(END))


def test_log_search_with_no_filter_is_only_the_pin() -> None:
    """An unfiltered search selects the log columns under the pin, newest first, capped by the limit."""
    compiled = compile_log_search(LogSearchRequest(time_range=_range(), limit=50), CALLER)

    assert compiled.sql == (
        f'SELECT {LOG_COLUMNS} FROM logs WHERE {PIN} ORDER BY "timestamp" DESC, span_id DESC LIMIT ?'  # noqa: S608
    )
    assert compiled.parameters == (*_pin_parameters("logs"), 50)
    assert compiled.shape == "log_search"
    assert compiled.signal == "logs"


def test_log_search_binds_every_filter_value() -> None:
    """Each filter adds one parenthesised condition, every value bound, and repeated severities once."""
    log_filter = LogFilter(
        services=("checkout", "cart"),
        environments=("production",),
        severities=("WARN", "ERROR", "WARN"),
        attributes=(
            AttributeFilter(key="http.route", value="/pay"),
            AttributeFilter(scope="resource", key="host.name", op="contains", value="web-"),
        ),
        text="Timed OUT",
    )
    compiled = compile_log_search(LogSearchRequest(time_range=_range(), filter=log_filter), CALLER)

    assert compiled.sql == (
        f"SELECT {LOG_COLUMNS} FROM logs WHERE {PIN} AND (service = ? OR service = ?) AND (environment = ?) "  # noqa: S608
        "AND (severity = ? OR severity = ?) AND (attributes[?] = ?) "
        "AND (strpos(coalesce(resource[?], ''), ?) > 0) AND (strpos(lower(body), ?) > 0) "
        'ORDER BY "timestamp" DESC, span_id DESC LIMIT ?'
    )
    assert compiled.parameters == (
        *_pin_parameters("logs"),
        "checkout",
        "cart",
        "production",
        "WARN",
        "ERROR",
        "http.route",
        "/pay",
        "host.name",
        "web-",
        "timed out",
        1000,
    )


def test_athena_dialect_reads_maps_with_element_at() -> None:
    """Athena's map read returns NULL for a missing key, so it uses element_at rather than a subscript."""
    log_filter = LogFilter(attributes=(AttributeFilter(key="http.route", value="/pay"),))
    compiled = compile_log_search(LogSearchRequest(time_range=_range(), filter=log_filter), CALLER, dialect="athena")

    assert "AND (element_at(attributes, ?) = ?)" in compiled.sql
    assert compiled.dialect == "athena"


def test_athena_dialect_returns_maps_as_json() -> None:
    """Athena renders a map as ambiguous text, so whole maps come back as JSON under their own names."""
    logs = compile_log_search(LogSearchRequest(time_range=_range()), CALLER, dialect="athena")
    spans = compile_trace(TraceRequest(trace_id="0" * 31 + "1"), CALLER, now=END, dialect="athena")

    for compiled in (logs, spans):
        assert "json_format(CAST(attributes AS JSON)) AS attributes" in compiled.sql
        assert "json_format(CAST(resource AS JSON)) AS resource" in compiled.sql


def test_trace_lookup_selects_spans_by_trace_id_oldest_first() -> None:
    """A trace lookup reads spans under the pin and matches the bound trace id."""
    trace_id = "0af7651916cd43dd8448eb211c80319c"
    compiled = compile_trace(TraceRequest(trace_id=trace_id, time_range=_range()), CALLER, now=END)

    assert compiled.sql == (
        f"SELECT {SPAN_COLUMNS} FROM spans WHERE {PIN} AND (trace_id = ?) "  # noqa: S608
        'ORDER BY "timestamp" ASC, span_id ASC LIMIT ?'
    )
    assert compiled.parameters == (*_pin_parameters("spans"), trace_id, 10_000)


def test_trace_lookup_binds_its_projects_after_the_trace_id() -> None:
    """A trace lookup narrowed to projects matches any of them, each bound."""
    trace_id = "0af7651916cd43dd8448eb211c80319c"
    request = TraceRequest(trace_id=trace_id, time_range=_range(), projects=("web", "api"))
    compiled = compile_trace(request, CALLER, now=END)

    assert f"WHERE {PIN} AND (trace_id = ?) AND (project_id = ? OR project_id = ?) ORDER BY" in compiled.sql
    assert compiled.parameters == (*_pin_parameters("spans"), trace_id, "web", "api", 10_000)


def test_log_search_binds_projects_before_the_other_filters() -> None:
    """A log search narrowed to projects matches any of them, right after the pin."""
    log_filter = LogFilter(projects=("web",), services=("checkout",))
    compiled = compile_log_search(LogSearchRequest(time_range=_range(), filter=log_filter), CALLER)

    assert f"WHERE {PIN} AND (project_id = ?) AND (service = ?) ORDER BY" in compiled.sql
    assert compiled.parameters == (*_pin_parameters("logs"), "web", "checkout", 1000)


def test_trace_lookup_without_a_range_looks_back_a_day_from_now() -> None:
    """With no range the lookup covers the 24 hours ending at the clock's now."""
    compiled = compile_trace(TraceRequest(trace_id="0" * 31 + "1"), CALLER, now=END)

    assert compiled.end_unix_nano == to_unix_nano(END)
    assert compiled.start_unix_nano == to_unix_nano(END - timedelta(hours=24))


def test_trace_lookup_default_range_shrinks_to_the_plan_maximum() -> None:
    """A plan narrower than a day gets a default lookback of its own maximum, not a rejection."""
    caller = Caller(tenant_id="tenant-a", max_range=timedelta(hours=2))
    compiled = compile_trace(TraceRequest(trace_id="0" * 31 + "1"), caller, now=END)

    assert compiled.start_unix_nano == to_unix_nano(END - timedelta(hours=2))


def test_histogram_buckets_by_bound_width() -> None:
    """A histogram groups by the timestamp floored to the bound bucket width."""
    request = HistogramRequest(time_range=_range(), filter=LogFilter(services=("checkout",)), bucket="1m")
    compiled = compile_histogram(request, CALLER)

    assert compiled.sql == (
        'SELECT "timestamp" - ("timestamp" % ?) AS bucket_start_unix_nano, count(*) AS count '  # noqa: S608
        f"FROM logs WHERE {PIN} AND (service = ?) GROUP BY 1 ORDER BY 1"
    )
    assert compiled.parameters == (60_000_000_000, *_pin_parameters("logs"), "checkout")


def test_histogram_grouped_by_severity_counts_each_severity_per_bucket() -> None:
    """Grouping by severity adds the severity column to the select, the grouping and the order."""
    request = HistogramRequest(time_range=_range(), bucket="1m", group_by="severity")
    compiled = compile_histogram(request, CALLER)

    assert compiled.sql == (
        'SELECT "timestamp" - ("timestamp" % ?) AS bucket_start_unix_nano, severity, count(*) AS count '  # noqa: S608
        f"FROM logs WHERE {PIN} GROUP BY 1, 2 ORDER BY 1, 2"
    )
    assert compiled.parameters == (60_000_000_000, *_pin_parameters("logs"))


def test_error_counts_group_spans_by_service_most_errors_first() -> None:
    """An unfiltered error count reads spans under the pin and counts error and total spans per service."""
    compiled = compile_error_counts(ErrorCountsRequest(time_range=_range()), CALLER)

    assert compiled.sql == (
        "SELECT service, count_if(status = 'error') AS error_count, count(*) AS span_count "  # noqa: S608
        f"FROM spans WHERE {PIN} GROUP BY service ORDER BY error_count DESC, service ASC LIMIT ?"
    )
    assert compiled.parameters == (*_pin_parameters("spans"), 1_000)
    assert compiled.shape == "error_counts"
    assert compiled.signal == "spans"


def test_error_counts_bind_every_span_filter_value() -> None:
    """Each span filter adds one parenthesised condition after the pin, with every value bound."""
    span_filter = SpanFilter(
        projects=("web",),
        services=("checkout", "cart"),
        environments=("production",),
        operations=("GET /pay",),
        attributes=(AttributeFilter(key="http.route", value="/pay"),),
    )
    compiled = compile_error_counts(ErrorCountsRequest(time_range=_range(), filter=span_filter), CALLER)

    assert (
        f"WHERE {PIN} AND (project_id = ?) AND (service = ? OR service = ?) AND (environment = ?) AND (name = ?) "
        in compiled.sql
    )
    assert "AND (attributes[?] = ?) GROUP BY service" in compiled.sql
    assert compiled.parameters == (
        *_pin_parameters("spans"),
        "web",
        "checkout",
        "cart",
        "production",
        "GET /pay",
        "http.route",
        "/pay",
        1_000,
    )


def test_latency_uses_approx_quantile_on_duckdb() -> None:
    """A latency query groups spans by service and operation and takes three approximate quantiles."""
    request = LatencyRequest(time_range=_range(), filter=SpanFilter(services=("checkout",)))
    compiled = compile_latency(request, CALLER)

    assert compiled.sql == (
        "SELECT service, name AS operation, count(*) AS span_count, "  # noqa: S608
        "approx_quantile(duration_ns, 0.5) AS p50_ns, approx_quantile(duration_ns, 0.95) AS p95_ns, "
        f"approx_quantile(duration_ns, 0.99) AS p99_ns FROM spans WHERE {PIN} AND (service = ?) "
        "GROUP BY service, name ORDER BY p99_ns DESC, service ASC, operation ASC LIMIT ?"
    )
    assert compiled.parameters == (*_pin_parameters("spans"), "checkout", 1_000)
    assert compiled.shape == "latency_percentiles"
    assert compiled.signal == "spans"


def test_latency_uses_approx_percentile_on_athena() -> None:
    """Athena has no approx_quantile; the same quantiles render with approx_percentile and element_at."""
    span_filter = SpanFilter(attributes=(AttributeFilter(scope="resource", key="host.name", value="web-1"),))
    compiled = compile_latency(LatencyRequest(time_range=_range(), filter=span_filter), CALLER, dialect="athena")

    assert "approx_percentile(duration_ns, 0.5) AS p50_ns" in compiled.sql
    assert "approx_percentile(duration_ns, 0.95) AS p95_ns" in compiled.sql
    assert "approx_percentile(duration_ns, 0.99) AS p99_ns" in compiled.sql
    assert "approx_quantile" not in compiled.sql
    assert f"WHERE {PIN} AND (element_at(resource, ?) = ?) GROUP BY" in compiled.sql
    assert compiled.dialect == "athena"


def test_aggregates_over_the_plan_maximum_are_rejected() -> None:
    """Both aggregates hold to the caller's maximum range like every other shape."""
    caller = Caller(tenant_id="tenant-a", max_range=timedelta(hours=1))
    time_range = TimeRange(start=START, end=START + timedelta(hours=1, seconds=1))

    with pytest.raises(QueryRejectedError, match="at most"):
        compile_error_counts(ErrorCountsRequest(time_range=time_range), caller)
    with pytest.raises(QueryRejectedError, match="at most"):
        compile_latency(LatencyRequest(time_range=time_range), caller)


def test_span_filters_refuse_unknown_fields_and_too_many_values() -> None:
    """A span filter refuses severities, raw SQL and oversized lists."""
    with pytest.raises(ValidationError):
        SpanFilter.model_validate({"severities": ["ERROR"]})
    with pytest.raises(ValidationError):
        LatencyRequest.model_validate(
            {"time_range": {"start": START.isoformat(), "end": END.isoformat()}, "sql": "SELECT 1"}
        )
    with pytest.raises(ValidationError):
        SpanFilter(operations=tuple(f"op-{index}" for index in range(21)))


def test_histogram_with_too_many_buckets_is_rejected() -> None:
    """More than 2,000 buckets is refused before any SQL is built."""
    request = HistogramRequest(
        time_range=TimeRange(start=START, end=START + timedelta(days=2)),
        bucket="1m",
    )
    with pytest.raises(QueryRejectedError, match="buckets"):
        compile_histogram(request, CALLER)


def test_range_over_the_plan_maximum_is_rejected() -> None:
    """A range wider than the caller's plan allows is refused."""
    caller = Caller(tenant_id="tenant-a", max_range=timedelta(hours=1))
    request = LogSearchRequest(time_range=TimeRange(start=START, end=START + timedelta(hours=1, seconds=1)))

    with pytest.raises(QueryRejectedError, match="at most"):
        compile_log_search(request, caller)


def test_range_at_the_plan_maximum_is_allowed() -> None:
    """A range exactly at the maximum compiles."""
    caller = Caller(tenant_id="tenant-a", max_range=timedelta(hours=1))
    request = LogSearchRequest(time_range=TimeRange(start=START, end=START + timedelta(hours=1)))

    assert compile_log_search(request, caller).shape == "log_search"


def test_partitions_widen_by_the_window_on_both_sides() -> None:
    """Partitions run from the hour of start minus skew to the hour of end plus delay, in UTC."""
    window = PartitionWindow(clock_skew=timedelta(minutes=45), arrival_delay=timedelta(hours=2))
    compiled = compile_log_search(LogSearchRequest(time_range=_range()), CALLER, window=window)

    assert compiled.partitions == (
        PartitionHour(dt="2026-12-09", hour="06"),
        PartitionHour(dt="2026-12-09", hour="07"),
        PartitionHour(dt="2026-12-09", hour="08"),
        PartitionHour(dt="2026-12-09", hour="09"),
        PartitionHour(dt="2026-12-09", hour="10"),
    )
    assert compiled.partition_prefixes()[0] == "tenant=tenant-a/signal=logs/dt=2026-12-09/hour=06"


def test_partitions_cross_midnight_and_pin_both_dates() -> None:
    """A range over midnight reads both dates, and the dt bounds cover them."""
    time_range = TimeRange(
        start=datetime(2026, 12, 9, 23, 30, tzinfo=UTC), end=datetime(2026, 12, 10, 0, 30, tzinfo=UTC)
    )
    compiled = compile_log_search(
        LogSearchRequest(time_range=time_range),
        CALLER,
        window=PartitionWindow(clock_skew=timedelta(0), arrival_delay=timedelta(0)),
    )

    assert [(p.dt, p.hour) for p in compiled.partitions] == [("2026-12-09", "23"), ("2026-12-10", "00")]
    assert compiled.parameters[2:4] == ("2026-12-09", "2026-12-10")


def test_non_utc_range_partitions_in_utc() -> None:
    """A range given in another timezone is partitioned by its UTC hours."""
    start = datetime.fromisoformat("2026-12-09T09:30:00+02:00")
    end = datetime.fromisoformat("2026-12-09T09:45:00+02:00")
    compiled = compile_log_search(
        LogSearchRequest(time_range=TimeRange(start=start, end=end)),
        CALLER,
        window=PartitionWindow(clock_skew=timedelta(0), arrival_delay=timedelta(0)),
    )

    assert compiled.partitions == (PartitionHour(dt="2026-12-09", hour="07"),)


@pytest.mark.parametrize("key", ["http.route'; DROP TABLE logs; --", "a b", "", "x" * 129, "*", "../etc"])
def test_attribute_keys_outside_the_allowlist_are_refused(key: str) -> None:
    """A key that is not a plain dotted name never reaches the compiler."""
    with pytest.raises(ValidationError):
        AttributeFilter(key=key, value="v")


@pytest.mark.parametrize("tenant", ["", "a/b", "a*", "../x", "tenant=b", "a b", "x" * 65])
def test_unsafe_tenant_ids_are_refused(tenant: str) -> None:
    """A tenant id that could escape its partition path cannot become a caller."""
    with pytest.raises(ValueError, match="tenant id"):
        Caller(tenant_id=tenant)


def test_inverted_and_naive_ranges_are_refused() -> None:
    """A range must have a timezone and end after it starts."""
    with pytest.raises(ValidationError):
        TimeRange(start=END, end=START)
    with pytest.raises(ValidationError):
        TimeRange.model_validate({"start": "2026-12-09T07:00:00", "end": "2026-12-09T08:00:00"})


def test_unknown_filter_fields_are_refused() -> None:
    """A raw SQL field, or any other unknown field, is refused rather than ignored."""
    with pytest.raises(ValidationError):
        LogSearchRequest.model_validate(
            {"time_range": {"start": START.isoformat(), "end": END.isoformat()}, "sql": "SELECT 1"}
        )
