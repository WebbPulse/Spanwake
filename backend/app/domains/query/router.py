"""The query API: start a log, trace, histogram, error count or latency query, then poll and page it.

Every route names an org in its path and checks the caller is a member who may read its data,
and every statement it runs is compiled pinned to that org. An ingest key opens none of them. A
query id belonging to another org answers the same 404 as an unknown one.
"""

import json
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Annotated, Final, Literal

from fastapi import APIRouter, Depends, HTTPException, Path, Query, status
from pydantic import BaseModel, Field, field_validator
from webbpulse.http import InvalidCursor
from webbpulse.tenancy import OrgContext

from app.domains.projects.dependencies import get_org_context
from app.domains.query.compiler import (
    Caller,
    CompiledQuery,
    PartitionWindow,
    QueryRejectedError,
    QueryShape,
    compile_error_counts,
    compile_histogram,
    compile_latency,
    compile_log_search,
    compile_trace,
    compile_trace_search,
)
from app.domains.query.dependencies import (
    Clock,
    get_clock,
    get_partition_window,
    get_query_engine,
    get_query_registry,
    get_scan_meter,
)
from app.domains.query.filters import (
    ErrorCountsRequest,
    HistogramRequest,
    LatencyRequest,
    LogSearchRequest,
    TraceRequest,
    TraceSearchRequest,
)
from app.domains.query.ports import (
    TERMINAL_STATES,
    Cell,
    EngineUnavailableError,
    InvalidPageTokenError,
    QueryEngine,
    QueryRecord,
    QueryRegistry,
    QueryState,
    QueryStatus,
    ScanMeter,
    UnknownExecutionError,
)
from app.domains.query.settlement import settle_scans
from app.identity_bearer import REQUIRES_IDENTITY

router = APIRouter(prefix="/v1/orgs/{org_id}/query", tags=["query"], dependencies=[REQUIRES_IDENTITY])

QUERY_ID_PATTERN: Final = r"^[0-9a-f]{32}$"
"""A public query id: 32 lower-case hex characters."""

MAX_PAGE_SIZE: Final = 1_000
"""The most rows one results page may hold."""

DEFAULT_PAGE_SIZE: Final = 100
"""The page size used when the client names none."""

QueryId = Annotated[str, Path(pattern=QUERY_ID_PATTERN)]
"""A query id path parameter."""


class QueryAccepted(BaseModel):
    """A started query.

    Attributes:
        query_id: The id to poll and page with.
        shape: The query shape.
        state: Its state when the response was sent.
    """

    query_id: str
    shape: QueryShape
    state: QueryState


class QueryStatusResponse(BaseModel):
    """A query's state and cost.

    Attributes:
        query_id: The query id.
        shape: The query shape.
        state: Where it is.
        bytes_scanned: The bytes the engine read or billed.
        error: Why it failed, when it did.
    """

    query_id: str
    shape: QueryShape
    state: QueryState
    bytes_scanned: int
    error: str | None = None


class LogEntry(BaseModel):
    """One log record in search results.

    Attributes:
        timestamp_unix_nano: When the event happened.
        project_id: The owning project, or empty for rows stored before projects were.
        service: The emitting service.
        environment: The deployment environment, or empty.
        severity: The OTel severity name, such as `WARN`, or the source's own name when it gave no number.
        body: The message.
        trace_id: The correlated trace id, or empty.
        span_id: The correlated span id, or empty.
        scope_name: The instrumentation scope that emitted it, or empty.
        scope_version: That scope's version, or empty.
        attributes: The record attributes.
        resource: The resource attributes.
    """

    timestamp_unix_nano: int
    project_id: str = ""
    service: str
    environment: str
    severity: str
    body: str
    trace_id: str
    span_id: str
    scope_name: str = ""
    scope_version: str = ""
    attributes: dict[str, str]
    resource: dict[str, str]


class SpanEventEntry(BaseModel):
    """One event recorded on a span.

    Attributes:
        timestamp_unix_nano: When the event happened.
        name: The event name, such as `exception`.
        attributes: The event attributes.
    """

    timestamp_unix_nano: int
    name: str
    attributes: dict[str, str]


class SpanLinkEntry(BaseModel):
    """One link from a span to another span.

    Attributes:
        trace_id: The linked trace id.
        span_id: The linked span id.
        trace_state: The linked span's W3C trace state.
        attributes: The link attributes.
    """

    trace_id: str
    span_id: str
    trace_state: str
    attributes: dict[str, str]


class SpanEntry(BaseModel):
    """One span of a trace.

    Attributes:
        timestamp_unix_nano: When the span started.
        duration_ns: How long it ran.
        project_id: The owning project, or empty for rows stored before projects were.
        service: The emitting service.
        environment: The deployment environment, or empty.
        trace_id: The trace id.
        span_id: The span id.
        parent_span_id: The parent span id, or empty for a root.
        trace_state: The W3C trace state, or empty.
        name: The operation name.
        kind: The span kind, such as `server`.
        status: The status code.
        status_message: The status description, or empty.
        scope_name: The instrumentation scope that emitted it, or empty.
        scope_version: That scope's version, or empty.
        attributes: The span attributes.
        resource: The resource attributes.
        events: The events recorded on the span, stored as a JSON array.
        links: The span's links, stored as a JSON array.
    """

    timestamp_unix_nano: int
    duration_ns: int
    project_id: str = ""
    service: str
    environment: str
    trace_id: str
    span_id: str
    parent_span_id: str
    trace_state: str = ""
    name: str
    kind: str = "unspecified"
    status: str
    status_message: str = ""
    scope_name: str = ""
    scope_version: str = ""
    attributes: dict[str, str]
    resource: dict[str, str]
    events: list[SpanEventEntry] = Field(default_factory=list)
    links: list[SpanLinkEntry] = Field(default_factory=list)

    @field_validator("events", "links", mode="before")
    @classmethod
    def _decode_json_column(cls, value: object) -> object:
        """Parse an events or links column, which the store holds as JSON text.

        Args:
            value: The stored JSON text, or an already decoded list.

        Returns:
            The decoded value, left for the field's own validation.
        """
        if isinstance(value, str):
            return json.loads(value)
        return value


class HistogramBucket(BaseModel):
    """One histogram bucket; buckets with no matching records are omitted.

    Attributes:
        bucket_start_unix_nano: The bucket's start.
        count: The matching records in it, or of this severity when the histogram is grouped.
        severity: The severity counted, when the histogram is grouped by severity; None otherwise.
    """

    bucket_start_unix_nano: int
    count: int
    severity: str | None = None


class ServiceErrorCount(BaseModel):
    """One service's error spans and all its spans over the range.

    Attributes:
        service: The emitting service.
        error_count: The spans whose status is error.
        span_count: Every span the service emitted that matched.
    """

    service: str
    error_count: int
    span_count: int


class OperationLatency(BaseModel):
    """Approximate duration percentiles for one operation of one service.

    Attributes:
        service: The emitting service.
        operation: The span name.
        span_count: The spans measured.
        p50_ns: The approximate median duration, in nanoseconds.
        p95_ns: The approximate 95th percentile duration, in nanoseconds.
        p99_ns: The approximate 99th percentile duration, in nanoseconds.
    """

    service: str
    operation: str
    span_count: int
    p50_ns: int
    p95_ns: int
    p99_ns: int


class TraceSummary(BaseModel):
    """One trace found by a trace search, described by its root span.

    Attributes:
        trace_id: The trace id.
        root_service: The service that emitted the root span.
        root_operation: The root span's name.
        start_unix_nano: When the root span started.
        duration_ns: How long the root span ran.
        span_count: The trace's spans that started in the searched range.
        error_count: Those spans whose status is error.
    """

    trace_id: str
    root_service: str
    root_operation: str
    start_unix_nano: int
    duration_ns: int
    span_count: int
    error_count: int


class LogSearchResults(BaseModel):
    """A page of log search results, newest first.

    Attributes:
        shape: Always `log_search`.
        items: The records.
        next_page_token: The token for the next page, or None on the last.
    """

    shape: Literal["log_search"] = "log_search"
    items: list[LogEntry]
    next_page_token: str | None = None


class TraceResults(BaseModel):
    """A page of a trace's spans, oldest first.

    Attributes:
        shape: Always `trace`.
        items: The spans.
        next_page_token: The token for the next page, or None on the last.
    """

    shape: Literal["trace"] = "trace"
    items: list[SpanEntry]
    next_page_token: str | None = None


class HistogramResults(BaseModel):
    """A page of histogram buckets, oldest first.

    Attributes:
        shape: Always `histogram`.
        items: The buckets.
        next_page_token: The token for the next page, or None on the last.
    """

    shape: Literal["histogram"] = "histogram"
    items: list[HistogramBucket]
    next_page_token: str | None = None


class ErrorCountResults(BaseModel):
    """A page of per-service error counts, most errors first.

    Attributes:
        shape: Always `error_counts`.
        items: The services.
        next_page_token: The token for the next page, or None on the last.
    """

    shape: Literal["error_counts"] = "error_counts"
    items: list[ServiceErrorCount]
    next_page_token: str | None = None


class LatencyResults(BaseModel):
    """A page of per-operation latency percentiles, slowest p99 first.

    Attributes:
        shape: Always `latency_percentiles`.
        items: The operations.
        next_page_token: The token for the next page, or None on the last.
    """

    shape: Literal["latency_percentiles"] = "latency_percentiles"
    items: list[OperationLatency]
    next_page_token: str | None = None


class TraceSearchResults(BaseModel):
    """A page of trace search results, in the search's sort order.

    Attributes:
        shape: Always `trace_search`.
        items: The traces.
        next_page_token: The token for the next page, or None on the last.
    """

    shape: Literal["trace_search"] = "trace_search"
    items: list[TraceSummary]
    next_page_token: str | None = None


AnyResults = (
    LogSearchResults | TraceResults | HistogramResults | ErrorCountResults | LatencyResults | TraceSearchResults
)
"""Any results page."""

QueryResults = Annotated[AnyResults, Field(discriminator="shape")]
"""A results page, its model picked by the query shape."""


async def current_caller(membership: Annotated[OrgContext, Depends(get_org_context)]) -> Caller:
    """Pin the request to the org its path names, once the caller's membership of it is checked.

    Args:
        membership: The caller's membership; its dependency answers 401 without a verified caller
            and 404 for an org the caller is not in.

    Returns:
        The org as the tenant every statement is pinned to.

    Raises:
        HTTPException: 403 when the caller's role cannot read data.
    """
    if not membership.can("data:read"):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Your role cannot do this.")
    return Caller(tenant_id=str(membership.org_id))


CurrentCaller = Annotated[Caller, Depends(current_caller)]
"""The org the path names, for a caller who may read its data."""

Engine = Annotated[QueryEngine, Depends(get_query_engine)]
"""The query engine."""

Registry = Annotated[QueryRegistry, Depends(get_query_registry)]
"""The query registry."""

Meter = Annotated[ScanMeter, Depends(get_scan_meter)]
"""The scan meter."""

Window = Annotated[PartitionWindow, Depends(get_partition_window)]
"""The partition window."""


@dataclass(frozen=True, slots=True, kw_only=True)
class QueryContext:
    """The ports every query route works through.

    Attributes:
        engine: The query engine.
        registry: The query registry.
        meter: The scan meter.
        window: The partition window.
    """

    engine: QueryEngine
    registry: QueryRegistry
    meter: ScanMeter
    window: PartitionWindow


def query_context(engine: Engine, registry: Registry, meter: Meter, window: Window) -> QueryContext:
    """Gather the query ports into one dependency.

    Args:
        engine: The query engine.
        registry: The query registry.
        meter: The scan meter.
        window: The partition window.

    Returns:
        The context.
    """
    return QueryContext(engine=engine, registry=registry, meter=meter, window=window)


Context = Annotated[QueryContext, Depends(query_context)]
"""The query ports."""

_REJECTED: Final = {status.HTTP_422_UNPROCESSABLE_CONTENT: {"description": "The query exceeds the caller's limits."}}
"""Documented responses for a rejected query."""

_UNAVAILABLE: Final = {status.HTTP_503_SERVICE_UNAVAILABLE: {"description": "No query engine can take the query."}}
"""Documented responses for an unavailable engine."""


def _rejected(error: QueryRejectedError) -> HTTPException:
    """Turn a compiler rejection into a 422.

    Args:
        error: The rejection.

    Returns:
        The HTTP error.
    """
    return HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(error))


def _unavailable() -> HTTPException:
    """Build the 503 for an engine that cannot take queries.

    Returns:
        The HTTP error.
    """
    return HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="The query engine is unavailable.")


def _not_found() -> HTTPException:
    """Build the 404 for an unknown query, or one another tenant owns.

    Returns:
        The HTTP error.
    """
    return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="No such query.")


async def _start(compiled: CompiledQuery, context: QueryContext) -> QueryAccepted:
    """Start a compiled statement, record who owns it and settle the org's earlier unread scans.

    Args:
        compiled: The statement.
        context: The query ports.

    Returns:
        The accepted query.

    Raises:
        HTTPException: 422 when the engine refuses a value, 503 when it cannot take the statement.
    """
    try:
        execution_id = await context.engine.start(compiled)
    except QueryRejectedError as error:
        raise _rejected(error) from error
    except EngineUnavailableError as error:
        raise _unavailable() from error
    record = QueryRecord(
        query_id=uuid.uuid4().hex, tenant_id=compiled.tenant_id, shape=compiled.shape, execution_id=execution_id
    )
    await context.meter.expect(record)
    await context.registry.register(record)
    await settle_scans(compiled.tenant_id, engine=context.engine, meter=context.meter)
    return QueryAccepted(query_id=record.query_id, shape=compiled.shape, state="queued")


async def _owned(query_id: str, caller: Caller, registry: QueryRegistry) -> QueryRecord:
    """Find a query the caller owns.

    Args:
        query_id: The public query id.
        caller: The authenticated caller.
        registry: The query registry.

    Returns:
        The record.

    Raises:
        HTTPException: 404 when it is unknown or belongs to another tenant.
    """
    record = await registry.get(query_id)
    if record is None or record.tenant_id != caller.tenant_id:
        raise _not_found()
    return record


async def _poll(record: QueryRecord, engine: QueryEngine, meter: ScanMeter) -> QueryStatus:
    """Poll an execution, metering its scan once it has finished.

    Args:
        record: The owned query.
        engine: The query engine.
        meter: The scan meter.

    Returns:
        The status.

    Raises:
        HTTPException: 404 when the engine has lost the execution, 503 when it is unavailable.
    """
    try:
        current = await engine.poll(record.execution_id)
    except UnknownExecutionError as error:
        raise _not_found() from error
    except EngineUnavailableError as error:
        raise _unavailable() from error
    if current.state in TERMINAL_STATES:
        await meter.record(
            tenant_id=record.tenant_id,
            query_id=record.query_id,
            shape=record.shape,
            bytes_scanned=current.bytes_scanned,
        )
    return current


def _results(shape: QueryShape, rows: Sequence[dict[str, Cell]], next_token: str | None) -> AnyResults:
    """Validate engine rows into the shape's result model.

    Args:
        shape: The query shape.
        rows: The engine's rows.
        next_token: The next page token.

    Returns:
        The results page.
    """
    if shape == "log_search":
        return LogSearchResults(items=[LogEntry.model_validate(row) for row in rows], next_page_token=next_token)
    if shape == "trace":
        return TraceResults(items=[SpanEntry.model_validate(row) for row in rows], next_page_token=next_token)
    if shape == "error_counts":
        return ErrorCountResults(
            items=[ServiceErrorCount.model_validate(row) for row in rows], next_page_token=next_token
        )
    if shape == "trace_search":
        return TraceSearchResults(items=[TraceSummary.model_validate(row) for row in rows], next_page_token=next_token)
    if shape == "latency_percentiles":
        return LatencyResults(items=[OperationLatency.model_validate(row) for row in rows], next_page_token=next_token)
    return HistogramResults(items=[HistogramBucket.model_validate(row) for row in rows], next_page_token=next_token)


@router.post("/logs", status_code=status.HTTP_202_ACCEPTED, responses={**_REJECTED, **_UNAVAILABLE})
async def start_log_search(body: LogSearchRequest, caller: CurrentCaller, context: Context) -> QueryAccepted:
    """Start a filtered log search over a time range, newest first.

    Args:
        body: The search.
        caller: The authenticated caller.
        context: The query ports.

    Returns:
        The accepted query.

    Raises:
        HTTPException: 422 when the search exceeds the caller's limits.
    """
    try:
        compiled = compile_log_search(body, caller, dialect=context.engine.dialect, window=context.window)
    except QueryRejectedError as error:
        raise _rejected(error) from error
    return await _start(compiled, context)


@router.post("/traces", status_code=status.HTTP_202_ACCEPTED, responses={**_REJECTED, **_UNAVAILABLE})
async def start_trace_lookup(
    body: TraceRequest,
    caller: CurrentCaller,
    context: Context,
    clock: Annotated[Clock, Depends(get_clock)],
) -> QueryAccepted:
    """Start a lookup of every span in one trace.

    Args:
        body: The lookup.
        caller: The authenticated caller.
        context: The query ports.
        clock: The clock ending the default lookback.

    Returns:
        The accepted query.

    Raises:
        HTTPException: 422 when the range exceeds the caller's limits.
    """
    try:
        compiled = compile_trace(body, caller, now=clock(), dialect=context.engine.dialect, window=context.window)
    except QueryRejectedError as error:
        raise _rejected(error) from error
    return await _start(compiled, context)


@router.post("/trace-search", status_code=status.HTTP_202_ACCEPTED, responses={**_REJECTED, **_UNAVAILABLE})
async def start_trace_search(body: TraceSearchRequest, caller: CurrentCaller, context: Context) -> QueryAccepted:
    """Start a search for traces whose root span started in a time range, newest or slowest first.

    Args:
        body: The search.
        caller: The authenticated caller.
        context: The query ports.

    Returns:
        The accepted query.

    Raises:
        HTTPException: 422 when the range exceeds the caller's limits.
    """
    try:
        compiled = compile_trace_search(body, caller, dialect=context.engine.dialect, window=context.window)
    except QueryRejectedError as error:
        raise _rejected(error) from error
    return await _start(compiled, context)


@router.post("/histograms", status_code=status.HTTP_202_ACCEPTED, responses={**_REJECTED, **_UNAVAILABLE})
async def start_histogram(body: HistogramRequest, caller: CurrentCaller, context: Context) -> QueryAccepted:
    """Start a count of matching log records per time bucket.

    Args:
        body: The histogram.
        caller: The authenticated caller.
        context: The query ports.

    Returns:
        The accepted query.

    Raises:
        HTTPException: 422 when the range exceeds the caller's limits or holds too many buckets.
    """
    try:
        compiled = compile_histogram(body, caller, dialect=context.engine.dialect, window=context.window)
    except QueryRejectedError as error:
        raise _rejected(error) from error
    return await _start(compiled, context)


@router.post("/errors", status_code=status.HTTP_202_ACCEPTED, responses={**_REJECTED, **_UNAVAILABLE})
async def start_error_counts(body: ErrorCountsRequest, caller: CurrentCaller, context: Context) -> QueryAccepted:
    """Start a count of error spans and all spans per service over a time range.

    Args:
        body: The error count.
        caller: The authenticated caller.
        context: The query ports.

    Returns:
        The accepted query.

    Raises:
        HTTPException: 422 when the range exceeds the caller's limits.
    """
    try:
        compiled = compile_error_counts(body, caller, dialect=context.engine.dialect, window=context.window)
    except QueryRejectedError as error:
        raise _rejected(error) from error
    return await _start(compiled, context)


@router.post("/latency", status_code=status.HTTP_202_ACCEPTED, responses={**_REJECTED, **_UNAVAILABLE})
async def start_latency(body: LatencyRequest, caller: CurrentCaller, context: Context) -> QueryAccepted:
    """Start a p50, p95 and p99 span duration query per service and operation over a time range.

    Args:
        body: The latency query.
        caller: The authenticated caller.
        context: The query ports.

    Returns:
        The accepted query.

    Raises:
        HTTPException: 422 when the range exceeds the caller's limits.
    """
    try:
        compiled = compile_latency(body, caller, dialect=context.engine.dialect, window=context.window)
    except QueryRejectedError as error:
        raise _rejected(error) from error
    return await _start(compiled, context)


@router.get("/{query_id}", responses={status.HTTP_404_NOT_FOUND: {"description": "No such query."}})
async def query_status(query_id: QueryId, caller: CurrentCaller, context: Context) -> QueryStatusResponse:
    """Report a query's state and the bytes it scanned.

    Args:
        query_id: The query id.
        caller: The authenticated caller.
        context: The query ports.

    Returns:
        The status.
    """
    record = await _owned(query_id, caller, context.registry)
    current = await _poll(record, context.engine, context.meter)
    return QueryStatusResponse(
        query_id=query_id,
        shape=record.shape,
        state=current.state,
        bytes_scanned=current.bytes_scanned,
        error=current.error,
    )


@router.get(
    "/{query_id}/results",
    responses={
        status.HTTP_400_BAD_REQUEST: {"description": "The page token is not valid."},
        status.HTTP_404_NOT_FOUND: {"description": "No such query."},
        status.HTTP_409_CONFLICT: {"description": "The query has not succeeded."},
    },
)
async def query_results(
    query_id: QueryId,
    caller: CurrentCaller,
    context: Context,
    page_token: Annotated[str | None, Query(max_length=1024)] = None,
    page_size: Annotated[int, Query(ge=1, le=MAX_PAGE_SIZE)] = DEFAULT_PAGE_SIZE,
) -> QueryResults:
    """Read one page of a succeeded query's results.

    Args:
        query_id: The query id.
        caller: The authenticated caller.
        context: The query ports.
        page_token: The previous page's `next_page_token`, or None for the first page.
        page_size: The most items to return.

    Returns:
        The page, its model picked by the query shape.

    Raises:
        HTTPException: 409 before the query succeeds, 400 for a bad page token.
    """
    record = await _owned(query_id, caller, context.registry)
    current = await _poll(record, context.engine, context.meter)
    if current.state != "succeeded":
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=f"The query is {current.state}.")
    try:
        page = await context.engine.page(record.execution_id, token=page_token, size=page_size)
    except (InvalidCursor, InvalidPageTokenError) as error:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="The page token is not valid.") from error
    except UnknownExecutionError as error:
        raise _not_found() from error
    except EngineUnavailableError as error:
        raise _unavailable() from error
    return _results(record.shape, page.rows, page.next_token)
