"""The integration connection routes, under `/v1/orgs/{org_id}/integrations`.

Every route resolves the caller's membership of the path's org through `get_org_context` and
touches only that org's partition. Reading needs `data:read`. Connecting, testing and disconnecting
need `org:manage`, which admins and owners hold.

Shapes, for the console:

- `GET ""` answers a `PagedResponse` of `ConnectionView`, oldest first, with a total on the first page.
- `GET "/{connection_id}"` answers one `ConnectionView`.
- `POST "/webhooks"` takes `WebhookCreate` and answers 201 with a `WebhookCreatedView`, the only
  answer that ever carries the signing secret.
- `POST "/oauth/start"` takes `OAuthStart` and answers the `authorize_url` to send the caller to.
  The service returns the caller to the console's callback page with `code` and `state`; the part of
  `state` before the first dot is the org id.
- `POST "/oauth/complete"` takes `OAuthComplete` and answers 201 with the `ConnectionView`. The same
  user must finish within ten minutes, once.
- `POST "/{connection_id}/test"` answers a `ConnectionTestView`; a failed test is still a 200.
- `DELETE "/{connection_id}"` answers 204 and ends an OAuth grant at the service.

No view carries a token, a signing secret or a webhook's full URL. A 503 means this deployment is
not set up for that kind of connection.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated, Final

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Response, status
from pydantic import BaseModel
from webbpulse.dynamodb import InvalidStartKey
from webbpulse.listing import PagedResponse
from webbpulse.pagination import PageResult
from webbpulse.tenancy import OrgContext, OrgPermission

from app.domains.alert_rules.store import NANOS_PER_SECOND
from app.domains.connections.dependencies import get_connection_service, get_connection_store
from app.domains.connections.models import (
    CONNECTION_ID_PATTERN,
    CONNECTION_PAGE_SIZE,
    MAX_CONNECTION_PAGE_SIZE,
    Connection,
    ConnectionKind,
    ConnectionStatus,
    OAuthComplete,
    OAuthStart,
    TestError,
    WebhookCreate,
)
from app.domains.connections.outbound import OutboundError
from app.domains.connections.service import (
    BlockedWebhookUrlError,
    ConnectionNotFoundError,
    ConnectionService,
    InvalidSignInError,
)
from app.domains.connections.store import DynamoConnectionStore
from app.domains.connections.vault import ConnectionsNotConfiguredError
from app.domains.projects.dependencies import get_org_context
from app.identity_bearer import REQUIRES_IDENTITY

PREFIX: Final = "/v1/orgs/{org_id}/integrations"
"""Where the connection routes are mounted."""

router = APIRouter(prefix=PREFIX, tags=["integrations"], dependencies=[REQUIRES_IDENTITY])

ConnectionId = Annotated[str, Path(pattern=CONNECTION_ID_PATTERN)]
"""A connection id path parameter."""

Store = Annotated[DynamoConnectionStore, Depends(get_connection_store)]
"""The connection store."""

Service = Annotated[ConnectionService, Depends(get_connection_service)]
"""The connection service."""

Membership = Annotated[OrgContext, Depends(get_org_context)]
"""The caller's membership of the path's org."""

Limit = Annotated[int, Query(ge=1, le=MAX_CONNECTION_PAGE_SIZE)]
"""A page size query parameter."""


def _iso(timestamp_unix_nano: int) -> str:
    """Render a Unix nanosecond timestamp as ISO 8601 UTC.

    Args:
        timestamp_unix_nano: The moment.

    Returns:
        The moment, to the millisecond, ending in `Z`.
    """
    moment = datetime.fromtimestamp(timestamp_unix_nano / NANOS_PER_SECOND, tz=UTC)
    return moment.isoformat(timespec="milliseconds").replace("+00:00", "Z")


class ConnectionView(BaseModel):
    """A connection, without its credential.

    Attributes:
        connection_id: The id, which an alert rule's sink names.
        kind: The service.
        name: The display name.
        target: The connected workspace's name, or a webhook's host; empty when the service did not say.
        status: `needs_reconnect` once the service has refused to renew the grant.
        created_by: The user who connected it.
        created_at: When it was connected.
        updated_at: When it, or its credential, last changed.
    """

    connection_id: str
    kind: ConnectionKind
    name: str
    target: str
    status: ConnectionStatus
    created_by: str
    created_at: str
    updated_at: str

    @classmethod
    def of(cls, connection: Connection) -> ConnectionView:
        """Render a connection.

        Args:
            connection: The connection.

        Returns:
            The view.
        """
        return cls(
            connection_id=connection.connection_id,
            kind=connection.kind,
            name=connection.name,
            target=connection.target,
            status=connection.status,
            created_by=connection.created_by,
            created_at=_iso(connection.created_at_unix_nano),
            updated_at=_iso(connection.updated_at_unix_nano),
        )


class WebhookCreatedView(BaseModel):
    """A new webhook, with the only copy of its signing secret.

    Attributes:
        connection: The connection.
        signing_secret: The secret its deliveries are signed with, never shown again.
    """

    connection: ConnectionView
    signing_secret: str


class OAuthStartedView(BaseModel):
    """A sign-in to continue at the service.

    Attributes:
        authorize_url: Where to send the caller.
        expires_at: When it can no longer be finished.
    """

    authorize_url: str
    expires_at: str


class ConnectionTestView(BaseModel):
    """What a connection test found.

    Attributes:
        ok: Whether the service accepted it.
        error: Why not, or None.
        http_status: The status the service answered with, when that is what failed.
    """

    ok: bool
    error: TestError | None
    http_status: int | None


def _require(ctx: OrgContext, permission: OrgPermission) -> None:
    """Refuse a caller whose role lacks a permission.

    Args:
        ctx: The caller's membership.
        permission: The permission needed.

    Raises:
        HTTPException: 403 when the role lacks it.
    """
    if not ctx.can(permission):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Your role cannot do this.")


def _not_found() -> HTTPException:
    """Build the answer for a connection the org does not have.

    Returns:
        A 404.
    """
    return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="No such connection.")


def _not_configured() -> HTTPException:
    """Build the answer where this deployment cannot make the connection.

    Returns:
        A 503.
    """
    return HTTPException(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="This integration is not available yet."
    )


def _no_store(response: Response) -> None:
    """Keep an answer out of every cache.

    Args:
        response: The answer.
    """
    response.headers["Cache-Control"] = "no-store"


@router.get("")
async def list_connections(
    *,
    ctx: Membership,
    store: Store,
    cursor: str | None = None,
    limit: Limit = CONNECTION_PAGE_SIZE,
    include_total: bool = True,
) -> PagedResponse[ConnectionView]:
    """Read one page of the org's connections, oldest first, without their credentials.

    Args:
        ctx: The caller's membership.
        store: The connection store.
        cursor: The `next_cursor` of the page before.
        limit: The most connections the page holds.
        include_total: Whether the first page counts the list.

    Returns:
        The page, with the list's total on the first page.

    Raises:
        HTTPException: 403 when the role cannot read data, 400 when `cursor` was not issued for
            this org's list.
    """
    _require(ctx, "data:read")
    org_id = str(ctx.org_id)
    try:
        page = await store.list(org_id, cursor=cursor, limit=limit)
    except InvalidStartKey as error:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="The cursor is not valid.") from error
    total = await store.count(org_id) if cursor is None and include_total else None
    views = PageResult(items=[ConnectionView.of(item) for item in page.items], next_cursor=page.next_cursor)
    return PagedResponse[ConnectionView].from_result(
        views, request_cursor=cursor, total=lambda: total, include_total=include_total
    )


@router.post("/webhooks", status_code=status.HTTP_201_CREATED)
async def create_webhook(
    body: WebhookCreate, ctx: Membership, service: Service, response: Response
) -> WebhookCreatedView:
    """Connect a webhook and answer its signing secret, this once.

    Args:
        body: The webhook.
        ctx: The caller's membership.
        service: The connection service.
        response: The answer, marked not to be cached.

    Returns:
        The connection and its secret.

    Raises:
        HTTPException: 403 when the caller does not manage the org, 400 when the URL is not a public
            https address, 503 where credentials cannot be sealed.
    """
    _require(ctx, "org:manage")
    _no_store(response)
    try:
        created = await service.create_webhook(str(ctx.org_id), ctx.user_id, name=body.name, url=body.url)
    except BlockedWebhookUrlError as error:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="The URL must be https and resolve to a public address."
        ) from error
    except ConnectionsNotConfiguredError as error:
        raise _not_configured() from error
    return WebhookCreatedView(connection=ConnectionView.of(created.connection), signing_secret=created.signing_secret)


@router.post("/oauth/start")
async def start_oauth(body: OAuthStart, ctx: Membership, service: Service, response: Response) -> OAuthStartedView:
    """Start connecting Standupless or Linear.

    Args:
        body: The service and the connection's name.
        ctx: The caller's membership.
        service: The connection service.
        response: The answer, marked not to be cached.

    Returns:
        Where to send the caller.

    Raises:
        HTTPException: 403 when the caller does not manage the org, 503 where the service is not set up.
    """
    _require(ctx, "org:manage")
    _no_store(response)
    try:
        started = await service.start_sign_in(str(ctx.org_id), ctx.user_id, kind=body.kind, name=body.name)
    except ConnectionsNotConfiguredError as error:
        raise _not_configured() from error
    return OAuthStartedView(authorize_url=started.authorize_url, expires_at=_iso(started.expires_at_unix_nano))


@router.post("/oauth/complete", status_code=status.HTTP_201_CREATED)
async def complete_oauth(body: OAuthComplete, ctx: Membership, service: Service) -> ConnectionView:
    """Finish connecting Standupless or Linear with what it sent back.

    Args:
        body: The state and code.
        ctx: The caller's membership.
        service: The connection service.

    Returns:
        The connection.

    Raises:
        HTTPException: 403 when the caller does not manage the org, 400 when the sign-in is not theirs,
            expired or refused, 502 when the service cannot be reached, 503 where it is not set up.
    """
    _require(ctx, "org:manage")
    try:
        connection = await service.complete_sign_in(str(ctx.org_id), ctx.user_id, state=body.state, code=body.code)
    except InvalidSignInError as error:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="This sign-in has expired. Start again."
        ) from error
    except ConnectionsNotConfiguredError as error:
        raise _not_configured() from error
    except OutboundError as error:
        if error.code == "credential_rejected":
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST, detail="The service refused the sign-in. Start again."
            ) from error
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY, detail="The service could not be reached. Start again."
        ) from error
    return ConnectionView.of(connection)


@router.get("/{connection_id}")
async def get_connection(connection_id: ConnectionId, ctx: Membership, store: Store) -> ConnectionView:
    """Read one of the org's connections, without its credential.

    Args:
        connection_id: The connection.
        ctx: The caller's membership.
        store: The connection store.

    Returns:
        The connection.

    Raises:
        HTTPException: 403 when the role cannot read data, 404 when the org has no such connection.
    """
    _require(ctx, "data:read")
    connection = await store.get(str(ctx.org_id), connection_id)
    if connection is None:
        raise _not_found()
    return ConnectionView.of(connection)


@router.post("/{connection_id}/test")
async def check_connection(connection_id: ConnectionId, ctx: Membership, service: Service) -> ConnectionTestView:
    """Check that one of the org's connections works.

    Args:
        connection_id: The connection.
        ctx: The caller's membership.
        service: The connection service.

    Returns:
        What happened.

    Raises:
        HTTPException: 403 when the caller does not manage the org, 404 when the org has no such
            connection, 503 where credentials cannot be opened.
    """
    _require(ctx, "org:manage")
    try:
        outcome = await service.test(str(ctx.org_id), connection_id)
    except ConnectionNotFoundError as error:
        raise _not_found() from error
    except ConnectionsNotConfiguredError as error:
        raise _not_configured() from error
    return ConnectionTestView(ok=outcome.error is None, error=outcome.error, http_status=outcome.http_status)


@router.delete("/{connection_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_connection(connection_id: ConnectionId, ctx: Membership, service: Service) -> Response:
    """Disconnect one of the org's connections.

    Args:
        connection_id: The connection.
        ctx: The caller's membership.
        service: The connection service.

    Returns:
        An empty 204.

    Raises:
        HTTPException: 403 when the caller does not manage the org, 404 when the org has no such connection.
    """
    _require(ctx, "org:manage")
    try:
        await service.disconnect(str(ctx.org_id), connection_id)
    except ConnectionNotFoundError as error:
        raise _not_found() from error
    return Response(status_code=status.HTTP_204_NO_CONTENT)
