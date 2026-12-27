"""The project management routes, and each project's ingest keys through the shared key router.

Projects live under `/v1/orgs/{org_id}/projects`. A project's keys are managed by
`webbpulse.identity.api_key_routes` under `/v1/orgs/{org_id}/projects/{project_id}/api-keys`,
minted as hex keys by default so one key serves as both the OTLP key and the Sentry DSN's
public key. Creating projects and managing keys needs `org:manage`; reading needs `org:read`.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Annotated, Final

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field
from webbpulse.dynamodb import InvalidStartKey, new_ulid, now_iso
from webbpulse.http import CursorPage
from webbpulse.identity import api_key_routes
from webbpulse.identity.api_keys import KeyFormat
from webbpulse.logging import get_logger
from webbpulse.tenancy import OrgContext  # noqa: TC002

from app.domains.projects.dependencies import get_api_key_store, get_org_context, get_project_store
from app.domains.projects.dsn import dsn_template, otlp_endpoint
from app.domains.projects.models import INGEST_SCOPE, INGEST_SCOPES, PROJECT_PAGE_SIZE, Project
from app.domains.projects.org_lifecycle import org_router
from app.domains.projects.orgs import orgs_router
from app.domains.projects.ports import ProjectStore  # noqa: TC001
from app.domains.projects.resolver import INGEST_KEY_FORMATS
from app.domains.projects.settings import get_projects_settings
from app.identity_bearer import REQUIRES_IDENTITY

if TYPE_CHECKING:
    from collections.abc import Sequence

    from webbpulse.identity.api_key_routes import ApiKeyEvent, ApiKeyPrincipal
    from webbpulse.tenancy import OrgPermission

logger: Final = get_logger(__name__)
"""This module's logger."""

PREFIX: Final = "/v1/orgs/{org_id}/projects"
"""Where the project routes are mounted."""

SCOPES_BY_ROLE: Final[dict[str, frozenset[str]]] = {
    "owner": INGEST_SCOPES,
    "admin": INGEST_SCOPES,
}
"""The scopes each org role may put on a key; roles not listed may grant none."""

MAX_NAME_LENGTH: Final = 100
"""The longest project name accepted."""


class ProjectCreateRequest(BaseModel):
    """A request to create a project.

    Attributes:
        name: The project's name.
        daily_quota_bytes: The most bytes it may ingest per UTC day, or None to be bound only
            by its org's quota.
    """

    name: str = Field(min_length=1, max_length=MAX_NAME_LENGTH)
    daily_quota_bytes: int | None = Field(default=None, gt=0)


class ProjectView(BaseModel):
    """A project, with the addresses its SDKs are configured with.

    Attributes:
        project_id: The project's id.
        name: Its name.
        sentry_project_id: The numeric id its Sentry DSNs carry.
        daily_quota_bytes: Its own daily quota, or None.
        created_at: When it was created.
        otlp_endpoint: The base URL OpenTelemetry exporters send to, with a key in the
            `Authorization: Bearer` header.
        dsn_template: The Sentry DSN for its keys, with `{public_key}` where a hex key goes.
    """

    project_id: str
    name: str
    sentry_project_id: int
    daily_quota_bytes: int | None
    created_at: str
    otlp_endpoint: str
    dsn_template: str

    @classmethod
    def of(cls, project: Project) -> ProjectView:
        """Render a project for the API.

        Args:
            project: The project.

        Returns:
            The view.
        """
        host = get_projects_settings().ingest_host
        return cls(
            project_id=project.project_id,
            name=project.name,
            sentry_project_id=project.sentry_project_id,
            daily_quota_bytes=project.daily_quota_bytes,
            created_at=project.created_at,
            otlp_endpoint=otlp_endpoint(host),
            dsn_template=dsn_template(host=host, sentry_project_id=project.sentry_project_id),
        )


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


projects_router = APIRouter(prefix=PREFIX, tags=["projects"], dependencies=[REQUIRES_IDENTITY])


@projects_router.post("", status_code=status.HTTP_201_CREATED)
async def create_project(
    body: ProjectCreateRequest,
    ctx: Annotated[OrgContext, Depends(get_org_context)],
    store: Annotated[ProjectStore, Depends(get_project_store)],
) -> ProjectView:
    """Create a project and allocate its numeric Sentry id.

    Args:
        body: The project's name and optional quota.
        ctx: The caller's membership.
        store: The project store.

    Returns:
        The new project.
    """
    _require(ctx, "org:manage")
    project = Project(
        org_id=str(ctx.org_id),
        project_id=new_ulid(),
        sentry_project_id=await store.next_sentry_project_id(),
        name=body.name,
        created_at=now_iso(),
        created_by=ctx.user_id,
        daily_quota_bytes=body.daily_quota_bytes,
    )
    await store.create(project)
    return ProjectView.of(project)


@projects_router.get("")
async def list_projects(
    ctx: Annotated[OrgContext, Depends(get_org_context)],
    store: Annotated[ProjectStore, Depends(get_project_store)],
    cursor: str | None = None,
    limit: Annotated[int, Query(ge=1, le=PROJECT_PAGE_SIZE)] = PROJECT_PAGE_SIZE,
) -> CursorPage[ProjectView]:
    """Read one page of the org's projects, oldest first.

    Args:
        ctx: The caller's membership.
        store: The project store.
        cursor: The `next_cursor` of the page before, or None for the first page.
        limit: The most projects the page holds.

    Returns:
        The page's projects and the cursor for the next page, None at the end.

    Raises:
        HTTPException: 400 when `cursor` was not issued for this org's project list.
    """
    _require(ctx, "org:read")
    try:
        page = await store.list(str(ctx.org_id), cursor=cursor, limit=limit)
    except InvalidStartKey as error:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="The cursor is not valid.") from error
    return CursorPage[ProjectView](
        items=[ProjectView.of(project) for project in page.items], next_cursor=page.next_cursor
    )


@projects_router.get("/{project_id}")
async def get_project(
    project_id: str,
    ctx: Annotated[OrgContext, Depends(get_org_context)],
    store: Annotated[ProjectStore, Depends(get_project_store)],
) -> ProjectView:
    """Read one of the org's projects.

    Args:
        project_id: The project.
        ctx: The caller's membership.
        store: The project store.

    Returns:
        The project.

    Raises:
        HTTPException: 404 when the org has no such project.
    """
    _require(ctx, "org:read")
    project = await store.get(str(ctx.org_id), project_id)
    if project is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="No such project.")
    return ProjectView.of(project)


def key_principal(ctx: Annotated[OrgContext, Depends(get_org_context)]) -> ApiKeyPrincipal:
    """Resolve who is managing keys, holding the ingest scope only as an owner or admin.

    Args:
        ctx: The caller's membership.

    Returns:
        The principal.
    """
    return api_key_routes.principal_from_org_context(ctx, scopes_by_role=SCOPES_BY_ROLE)


async def project_in_tenant(principal: ApiKeyPrincipal, owner_id: str) -> bool:
    """Confirm the project a key path names belongs to the caller's org.

    Args:
        principal: The resolved principal.
        owner_id: The project id from the path.

    Returns:
        True when the org has the project.
    """
    return await get_project_store().get(principal.tenant_id, owner_id) is not None


async def audit_key_change(event: ApiKeyEvent) -> None:
    """Record a key change in the structured log, until Waxtrail receives audit events.

    Args:
        event: The change, which never carries a plaintext.
    """
    logger.info(
        "Ingest key changed",
        extra={
            "audit": True,
            "change": event.change,
            "org_id": event.tenant_id,
            "project_id": event.owner_id,
            "key_id": event.key_id,
            "actor": event.principal.user_id,
            "grace_seconds": event.grace_seconds,
        },
    )


def build_routers() -> Sequence[APIRouter]:
    """Build the org creation route, the project routes and the key routes over this process's key store.

    Returns:
        The routers.
    """
    keys = APIRouter(prefix=f"{PREFIX}/{{project_id}}", tags=["projects"], dependencies=[REQUIRES_IDENTITY])
    keys.include_router(
        api_key_routes.router(
            store=get_api_key_store(),
            principal=key_principal,
            scopes=frozenset({INGEST_SCOPE}),
            owner_param="project_id",
            owner_check=project_in_tenant,
            on_change=audit_key_change,
            default_format=KeyFormat.HEX32,
            allowed_formats=INGEST_KEY_FORMATS,
        )
    )
    return [orgs_router, org_router, projects_router, keys]
