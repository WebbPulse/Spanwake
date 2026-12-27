"""One org, under `/v1/orgs/{org_id}`: read it, rename it, delete it.

Any member may read the org. Only its owner may rename or delete it. A caller outside the org gets
the same 404 as for an org that does not exist.

`DELETE` closes the org first, in one transaction with the check that the caller still owns it, so a
caller who lost ownership meanwhile changes nothing. Closing hides the org from every other route, so
no key can be minted behind the delete. It then revokes every ingest key of the org, marks its
projects deleted and marks the org deleted. Nothing is erased: the org, its projects, its revoked keys and its stored
telemetry all remain, marked. A delete that stopped part way is finished by sending it again, and
deleting an already deleted org succeeds without changing it.

A running ingest process trusts a key it has already read for `key_cache_seconds`, so a key may
still be accepted for that long after the delete answers.
"""

from __future__ import annotations

import asyncio
from typing import Annotated, Final

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, ConfigDict
from webbpulse.dynamodb import now_iso
from webbpulse.identity.api_keys import ApiKeyStore  # noqa: TC002
from webbpulse.logging import get_logger
from webbpulse.tenancy import OrgContext, OrgDirectory  # noqa: TC002
from webbpulse.tenancy.core import OrgNotFound

from app.domains.projects.dependencies import (
    get_api_key_store,
    get_deletion_context,
    get_org_closure,
    get_org_context,
    get_org_directory,
    get_org_names,
    get_project_store,
    org_not_found,
)
from app.domains.projects.org_closure import NotOwnerError, OrgClosure
from app.domains.projects.org_names import OrgNames  # noqa: TC001
from app.domains.projects.orgs import Name, OrgView
from app.domains.projects.ports import ProjectStore  # noqa: TC001
from app.identity_bearer import REQUIRES_IDENTITY

PREFIX: Final = "/v1/orgs/{org_id}"
"""Where one org's routes are mounted."""

logger: Final = get_logger(__name__)
"""This module's logger."""

org_router = APIRouter(prefix=PREFIX, tags=["orgs"], dependencies=[REQUIRES_IDENTITY])
"""The routes over one org."""


class OrgRenameRequest(BaseModel):
    """The body of `PATCH /v1/orgs/{org_id}`.

    Attributes:
        name: The org's new display name. Its slug never changes.
    """

    model_config = ConfigDict(extra="forbid")

    name: Name


def _not_owner() -> HTTPException:
    """Build the refusal of a member who does not own the org.

    Returns:
        The 403.
    """
    return HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Only an owner of the org can do this.")


def _require_owner(ctx: OrgContext) -> None:
    """Refuse a member who does not own the org.

    Args:
        ctx: The caller's membership.

    Raises:
        HTTPException: 403 when the caller is not an owner.
    """
    if ctx.role != "owner":
        raise _not_owner()


@org_router.get("")
async def read_org(ctx: Annotated[OrgContext, Depends(get_org_context)]) -> OrgView:
    """Read an org the caller belongs to.

    Args:
        ctx: The caller's membership.

    Returns:
        The org, with the caller's role in it.
    """
    return OrgView.of(ctx.org, ctx.role)


@org_router.patch("", responses={status.HTTP_403_FORBIDDEN: {"description": "The caller does not own the org."}})
async def rename_org(
    body: OrgRenameRequest,
    ctx: Annotated[OrgContext, Depends(get_org_context)],
    names: Annotated[OrgNames, Depends(get_org_names)],
) -> OrgView:
    """Change an org's display name.

    Args:
        body: The new name.
        ctx: The caller's membership.
        names: Writes the name in the org directory.

    Returns:
        The renamed org, with the caller's role in it.

    Raises:
        HTTPException: 403 when the caller is not an owner, and 404 when the org was deleted meanwhile.
    """
    _require_owner(ctx)
    if not await names.rename(ctx.org_id, body.name):
        raise org_not_found()
    return OrgView.of(ctx.org.model_copy(update={"name": body.name}), ctx.role)


@org_router.delete(
    "",
    status_code=status.HTTP_204_NO_CONTENT,
    responses={
        status.HTTP_403_FORBIDDEN: {"description": "The caller does not own the org."},
        status.HTTP_404_NOT_FOUND: {"description": "No such org, or the caller is not in it."},
    },
)
async def delete_org(
    ctx: Annotated[OrgContext, Depends(get_deletion_context)],
    directory: Annotated[OrgDirectory, Depends(get_org_directory)],
    closure: Annotated[OrgClosure, Depends(get_org_closure)],
    keys: Annotated[ApiKeyStore, Depends(get_api_key_store)],
    projects: Annotated[ProjectStore, Depends(get_project_store)],
) -> None:
    """Delete an org: close it, revoke its ingest keys, then mark its projects and itself deleted.

    Safe to repeat. A delete that failed part way resumes, and one that finished answers 204 again.

    Args:
        ctx: The caller's membership, resolved whatever the org's status.
        directory: The org directory.
        closure: Closes the org while the caller still owns it.
        keys: The store holding every project's ingest keys.
        projects: The project store.

    Raises:
        HTTPException: 403 when the caller is not an owner, or stopped being one before the org closed.
    """
    _require_owner(ctx)
    if ctx.org.status == "deleted":
        return
    try:
        await closure.close(ctx.org_id, ctx.user_id)
        revoked = await asyncio.to_thread(keys.revoke_all_for_tenant, ctx.org_id)
        marked = await projects.mark_all_deleted(ctx.org_id, deleted_at=now_iso())
        await directory.set_status(ctx.org_id, "deleted")
    except NotOwnerError as error:
        raise _not_owner() from error
    except OrgNotFound:
        logger.info("Org was already deleted by a concurrent request", extra={"org_id": ctx.org_id})
        return
    logger.info(
        "Org deleted",
        extra={
            "audit": True,
            "org_id": ctx.org_id,
            "actor": ctx.user_id,
            "keys_revoked": revoked,
            "projects_deleted": marked,
        },
    )
