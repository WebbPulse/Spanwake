"""The Sentry envelope route, `POST /api/<project_id>/envelope/`, for unmodified Sentry SDKs.

Requests are routed by path alone: the Python SDK sends `application/x-sentry-envelope` and
the browser SDK `text/plain`, so the Content-Type is not checked. CORS for this path is
answered by `SentryCorsMiddleware`, outside the application's own CORS handling.
"""

from __future__ import annotations

from typing import Annotated, Any, Final

from fastapi import APIRouter, Depends, Request, Response, status
from fastapi.responses import JSONResponse

from app.domains.ingest.body import (
    BodyTooLargeError,
    MalformedBodyError,
    UnsupportedEncodingError,
    decode_content,
    read_capped_body,
)
from app.domains.ingest.dependencies import IngestLimits, IngestServices, get_services
from app.domains.ingest.ports import KeyResolver, RecordSink, SinkUnavailableError, Tenancy
from app.domains.ingest.sentry_envelope import (
    KEY_PARAMETER,
    AuthMismatchError,
    Envelope,
    MalformedEnvelopeError,
    agreed_key,
    auth_header_key,
    dsn_reference,
    is_dsn_key,
    parse_envelope,
)
from app.domains.ingest.sentry_items import MappedEnvelope, map_envelope

router = APIRouter(tags=["sentry"])

ENVELOPE_PATH: Final = "/api/{project_id}/envelope/"
"""The route Sentry SDKs post envelopes to."""

AUTH_HEADER: Final = "x-sentry-auth"
"""The header Sentry SDKs authenticate with."""

RATE_LIMITS_HEADER: Final = "X-Sentry-Rate-Limits"
"""The header telling an SDK which categories to stop sending, and for how long."""

ERROR_HEADER: Final = "X-Sentry-Error"
"""The header carrying an error's detail, readable by browser SDKs through CORS."""

UNSUPPORTED_CATEGORIES: Final = "300:replay;profile;profile_chunk;monitor;trace_metric:project:feature_disabled"
"""Sent on every success, so SDKs stop sending the item types Spanwake drops."""

SINK_RETRY_AFTER_SECONDS: Final = 5
"""The Retry-After sent when the sink is unavailable."""

_RESPONSES: Final[dict[int | str, dict[str, Any]]] = {
    status.HTTP_400_BAD_REQUEST: {"description": "The project id, encoding or envelope is malformed."},
    status.HTTP_403_FORBIDDEN: {"description": "The DSN key is missing, unknown, inconsistent or for another project."},
    status.HTTP_413_CONTENT_TOO_LARGE: {"description": "The body, raw or decoded, is over the cap."},
    status.HTTP_415_UNSUPPORTED_MEDIA_TYPE: {"description": "The content encoding is unsupported."},
    status.HTTP_429_TOO_MANY_REQUESTS: {"description": "Over quota; see Retry-After and X-Sentry-Rate-Limits."},
    status.HTTP_503_SERVICE_UNAVAILABLE: {"description": "Storage is unavailable; retry after Retry-After."},
}
"""The error statuses the route documents."""


class SentryError(Exception):
    """A refusal answered the way Relay answers: a JSON `detail` and `X-Sentry-Error`."""

    def __init__(self, status_code: int, detail: str, *, headers: dict[str, str] | None = None) -> None:
        """Hold the response to send.

        Args:
            status_code: The HTTP status.
            detail: What went wrong, for the body and `X-Sentry-Error`.
            headers: Extra response headers, such as Retry-After.
        """
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail
        self.headers = dict(headers or {})

    def render(self) -> Response:
        """Build the error response.

        Returns:
            The JSON response.
        """
        return JSONResponse(
            {"detail": self.detail},
            status_code=self.status_code,
            headers={**self.headers, ERROR_HEADER: self.detail},
        )


def _forbidden(detail: str) -> SentryError:
    """Build a 403 for an authentication failure.

    Args:
        detail: Why the request is refused.

    Returns:
        The error.
    """
    return SentryError(status.HTTP_403_FORBIDDEN, detail)


def _project_number(project_id: str) -> int:
    """Parse the path's project id, which Sentry DSNs always make numeric.

    Args:
        project_id: The path segment.

    Returns:
        The project number.

    Raises:
        SentryError: A 400 when the segment is not a decimal number.
    """
    if not (project_id.isascii() and project_id.isdigit()):
        raise SentryError(status.HTTP_400_BAD_REQUEST, "The project id must be numeric.")
    return int(project_id)


async def _read_envelope(request: Request, limits: IngestLimits) -> Envelope:
    """Read, decode and parse the envelope under the size caps.

    Args:
        request: The incoming request.
        limits: The size caps.

    Returns:
        The parsed envelope.

    Raises:
        SentryError: A 413 over the caps, a 415 for an unsupported encoding, or a 400
            for a corrupt encoding or malformed envelope.
    """
    try:
        raw = await read_capped_body(request, limits.max_body_bytes)
        body = decode_content(raw, request.headers.get("content-encoding", ""), limits.max_decoded_bytes)
        return parse_envelope(body)
    except BodyTooLargeError as error:
        raise SentryError(status.HTTP_413_CONTENT_TOO_LARGE, "The envelope is too large.") from error
    except UnsupportedEncodingError as error:
        detail = f"Content-Encoding {error} is not supported; use gzip, deflate, br or identity."
        raise SentryError(status.HTTP_415_UNSUPPORTED_MEDIA_TYPE, detail) from error
    except MalformedBodyError as error:
        raise SentryError(status.HTTP_400_BAD_REQUEST, "The body does not match its Content-Encoding.") from error
    except MalformedEnvelopeError as error:
        raise SentryError(status.HTTP_400_BAD_REQUEST, str(error)) from error


async def _authenticate(request: Request, envelope: Envelope, project: int, resolver: KeyResolver) -> Tenancy:
    """Resolve the DSN key from whichever carriers hold it, and check it is for this project.

    Args:
        request: The incoming request.
        envelope: The parsed envelope, whose header may carry a `dsn`.
        project: The project number from the path.
        resolver: The key resolver.

    Returns:
        The sender's tenancy.

    Raises:
        SentryError: A 403 when no carrier holds a key, the carriers disagree, or the key is
            unknown or for another project; a 429 when over quota.
    """
    dsn = dsn_reference(envelope.headers)
    try:
        key = agreed_key(
            auth_header_key(request.headers.get(AUTH_HEADER, "")),
            request.query_params.get(KEY_PARAMETER) or None,
            dsn.key if dsn is not None else None,
        )
    except AuthMismatchError as error:
        raise _forbidden(str(error)) from error
    if key is None or not is_dsn_key(key):
        detail = "A DSN public key is required."
        raise _forbidden(detail)
    if dsn is not None and dsn.project != str(project):
        detail = "The envelope's DSN is for another project."
        raise _forbidden(detail)
    tenancy = await resolver.resolve(key)
    if tenancy is None or tenancy.sentry_project_id != project:
        detail = "The DSN key is not valid for this project."
        raise _forbidden(detail)
    if tenancy.rate_limit is not None:
        limit = tenancy.rate_limit
        raise SentryError(
            status.HTTP_429_TOO_MANY_REQUESTS,
            f"Ingest is paused: {limit.reason}.",
            headers={
                "Retry-After": str(limit.retry_after_seconds),
                RATE_LIMITS_HEADER: f"{limit.retry_after_seconds}::{limit.scope}:{limit.reason}",
            },
        )
    return tenancy


async def _store(sink: RecordSink, mapped: MappedEnvelope) -> None:
    """Hand whatever the envelope produced to the sink.

    Args:
        sink: Where rows and outcomes go.
        mapped: What the envelope's items became.

    Raises:
        SentryError: A 503 with Retry-After when the sink refuses.
    """
    try:
        if mapped.logs:
            await sink.write_logs(mapped.logs)
        if mapped.spans:
            await sink.write_spans(mapped.spans)
        if mapped.outcomes:
            await sink.record_outcomes(mapped.outcomes)
    except SinkUnavailableError as error:
        raise SentryError(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "Storage is temporarily unavailable.",
            headers={"Retry-After": str(SINK_RETRY_AFTER_SECONDS)},
        ) from error


@router.post(ENVELOPE_PATH, response_class=JSONResponse, responses=_RESPONSES)
async def ingest_envelope(
    project_id: str,
    request: Request,
    services: Annotated[IngestServices, Depends(get_services)],
) -> Response:
    """Accept a Sentry envelope.

    Args:
        project_id: The project id from the DSN, which must be numeric.
        request: The incoming request.
        services: The resolver, sink, caps and clock.

    Returns:
        `{"id": <event_id>}`, or `{}` when the envelope names no event, with the header
        that stops SDKs sending unsupported categories; or a Relay-style error.
    """
    try:
        project = _project_number(project_id)
        envelope = await _read_envelope(request, services.limits)
        tenancy = await _authenticate(request, envelope, project, services.resolver)
        await _store(services.sink, map_envelope(envelope, tenancy, services.clock()))
    except SentryError as error:
        return error.render()
    body = {"id": envelope.event_id} if envelope.event_id else {}
    return JSONResponse(body, headers={RATE_LIMITS_HEADER: UNSUPPORTED_CATEGORIES})
