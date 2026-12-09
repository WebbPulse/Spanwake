"""OTLP/HTTP ingest routes: `POST /v1/logs` and `POST /v1/traces`, unprefixed."""

from __future__ import annotations

from typing import Annotated, Any, Final

from fastapi import APIRouter, Depends, Request, Response, status
from google.rpc import code_pb2
from opentelemetry.proto.collector.logs.v1.logs_service_pb2 import ExportLogsServiceResponse
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceResponse

from app.domains.ingest.body import (
    BodyTooLargeError,
    MalformedBodyError,
    UnsupportedEncodingError,
    decode_content,
    read_capped_body,
)
from app.domains.ingest.dependencies import (
    Clock,
    IngestLimits,
    get_clock,
    get_key_resolver,
    get_limits,
    get_record_sink,
)
from app.domains.ingest.otlp import (
    OtlpError,
    WireFormat,
    bad_request,
    decode_logs,
    decode_traces,
    normalize_logs,
    normalize_traces,
    render,
    wire_format,
)
from app.domains.ingest.ports import KeyResolver, RecordSink, SinkUnavailableError, Tenancy

router = APIRouter(tags=["ingest"])

KEY_HEADER: Final = "x-spanwake-key"
"""The header carrying an ingest key, for senders that cannot set Authorization."""

BEARER_SCHEME: Final = "bearer"
"""The Authorization scheme an ingest key is sent under, lower-cased."""

SINK_RETRY_AFTER_SECONDS: Final = 5
"""The Retry-After sent when the sink is unavailable."""

ERROR_WIRE_FORMAT: Final[WireFormat] = "json"
"""The encoding errors are answered in when the request's own is not an OTLP one."""

_RESPONSES: Final[dict[int | str, dict[str, Any]]] = {
    status.HTTP_400_BAD_REQUEST: {"description": "The body does not parse."},
    status.HTTP_401_UNAUTHORIZED: {"description": "The ingest key is missing or unknown."},
    status.HTTP_413_CONTENT_TOO_LARGE: {"description": "The body, raw or decoded, is over the cap."},
    status.HTTP_415_UNSUPPORTED_MEDIA_TYPE: {"description": "The media type or content encoding is unsupported."},
    status.HTTP_429_TOO_MANY_REQUESTS: {"description": "The tenant or key is over its limit; see Retry-After."},
    status.HTTP_503_SERVICE_UNAVAILABLE: {"description": "Storage is unavailable; retry after Retry-After."},
}
"""The error statuses both routes document."""


def presented_key(request: Request) -> str | None:
    """Read the ingest key from `Authorization: Bearer` or the key header.

    Args:
        request: The incoming request.

    Returns:
        The key, or None when neither carrier holds one. An empty bearer token falls back to the key header.
    """
    scheme, _, token = request.headers.get("authorization", "").strip().partition(" ")
    if scheme.lower() == BEARER_SCHEME and token.strip():
        return token.strip()
    return request.headers.get(KEY_HEADER, "").strip() or None


async def _authenticate(request: Request, resolver: KeyResolver) -> Tenancy:
    """Resolve the request's ingest key and refuse it when over its limit.

    Args:
        request: The incoming request.
        resolver: The key resolver.

    Returns:
        The sender's tenancy.

    Raises:
        OtlpError: A 401 for a missing or unknown key, a 429 when over the limit.
    """
    key = presented_key(request)
    tenancy = await resolver.resolve(key) if key is not None else None
    if tenancy is None:
        raise OtlpError(status.HTTP_401_UNAUTHORIZED, code_pb2.UNAUTHENTICATED, "A valid ingest key is required.")
    if tenancy.rate_limit is not None:
        raise OtlpError(
            status.HTTP_429_TOO_MANY_REQUESTS,
            code_pb2.RESOURCE_EXHAUSTED,
            f"Ingest is paused: {tenancy.rate_limit.reason}.",
            headers={"Retry-After": str(tenancy.rate_limit.retry_after_seconds)},
        )
    return tenancy


def _require_wire(wire: WireFormat | None) -> WireFormat:
    """Refuse a request whose Content-Type is not an OTLP one.

    Args:
        wire: The wire format the Content-Type names, or None.

    Returns:
        The wire format.

    Raises:
        OtlpError: A 415 when the media type is unsupported.
    """
    if wire is None:
        raise OtlpError(
            status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            code_pb2.INVALID_ARGUMENT,
            "Content-Type must be application/x-protobuf or application/json.",
        )
    return wire


async def _read_payload(request: Request, limits: IngestLimits) -> bytes:
    """Read and decode the body under the caps.

    Args:
        request: The incoming request.
        limits: The size caps.

    Returns:
        The decoded body.

    Raises:
        OtlpError: A 415 for an unsupported encoding, a 413 over the caps, or a 400 for a
            corrupt encoding.
    """
    try:
        raw = await read_capped_body(request, limits.max_body_bytes)
        body = decode_content(raw, request.headers.get("content-encoding", ""), limits.max_decoded_bytes)
    except BodyTooLargeError as error:
        raise OtlpError(
            status.HTTP_413_CONTENT_TOO_LARGE, code_pb2.INVALID_ARGUMENT, "The request body is too large."
        ) from error
    except UnsupportedEncodingError as error:
        raise OtlpError(
            status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            code_pb2.INVALID_ARGUMENT,
            f"Content-Encoding {error} is not supported; use gzip, deflate, br or identity.",
        ) from error
    except MalformedBodyError as error:
        reason = "The body does not match its Content-Encoding."
        raise bad_request(reason) from error
    return body


def _sink_unavailable() -> OtlpError:
    """Build the retryable error for a sink that refused the rows.

    Returns:
        A 503 with Retry-After.
    """
    return OtlpError(
        status.HTTP_503_SERVICE_UNAVAILABLE,
        code_pb2.UNAVAILABLE,
        "Storage is temporarily unavailable.",
        headers={"Retry-After": str(SINK_RETRY_AFTER_SECONDS)},
    )


@router.post("/v1/logs", response_class=Response, responses=_RESPONSES)
async def export_logs(
    request: Request,
    resolver: Annotated[KeyResolver, Depends(get_key_resolver)],
    sink: Annotated[RecordSink, Depends(get_record_sink)],
    limits: Annotated[IngestLimits, Depends(get_limits)],
    clock: Annotated[Clock, Depends(get_clock)],
) -> Response:
    """Accept an OTLP logs export.

    Args:
        request: The incoming request.
        resolver: The key resolver.
        sink: Where accepted rows go.
        limits: The size caps.
        clock: The clock that stamps arrival, which partitions rows and dates records without a timestamp.

    Returns:
        An `ExportLogsServiceResponse`, with partial success when records were rejected,
        or an error status with a `google.rpc.Status` body.
    """
    requested = wire_format(request.headers.get("content-type", ""))
    try:
        tenancy = await _authenticate(request, resolver)
        wire = _require_wire(requested)
        body = await _read_payload(request, limits)
        result = normalize_logs(decode_logs(body, wire), tenancy, clock())
        if result.rows:
            await sink.write_logs(result.rows)
    except OtlpError as error:
        return error.render(requested or ERROR_WIRE_FORMAT)
    except SinkUnavailableError:
        return _sink_unavailable().render(requested or ERROR_WIRE_FORMAT)
    response = ExportLogsServiceResponse()
    if result.error_message:
        response.partial_success.rejected_log_records = result.rejected
        response.partial_success.error_message = result.error_message
    return render(response, wire, status.HTTP_200_OK)


@router.post("/v1/traces", response_class=Response, responses=_RESPONSES)
async def export_traces(
    request: Request,
    resolver: Annotated[KeyResolver, Depends(get_key_resolver)],
    sink: Annotated[RecordSink, Depends(get_record_sink)],
    limits: Annotated[IngestLimits, Depends(get_limits)],
    clock: Annotated[Clock, Depends(get_clock)],
) -> Response:
    """Accept an OTLP traces export.

    Args:
        request: The incoming request.
        resolver: The key resolver.
        sink: Where accepted rows go.
        limits: The size caps.
        clock: The clock that stamps arrival, which partitions rows.

    Returns:
        An `ExportTraceServiceResponse`, with partial success when spans were rejected,
        or an error status with a `google.rpc.Status` body.
    """
    requested = wire_format(request.headers.get("content-type", ""))
    try:
        tenancy = await _authenticate(request, resolver)
        wire = _require_wire(requested)
        body = await _read_payload(request, limits)
        result = normalize_traces(decode_traces(body, wire), tenancy, clock())
        if result.rows:
            await sink.write_spans(result.rows)
    except OtlpError as error:
        return error.render(requested or ERROR_WIRE_FORMAT)
    except SinkUnavailableError:
        return _sink_unavailable().render(requested or ERROR_WIRE_FORMAT)
    response = ExportTraceServiceResponse()
    if result.error_message:
        response.partial_success.rejected_spans = result.rejected
        response.partial_success.error_message = result.error_message
    return render(response, wire, status.HTTP_200_OK)
