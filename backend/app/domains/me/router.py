"""`GET /v1/me`: who the verified caller is and every org they belong to, with their role there.

The caller is the verified `sub` the gateway's authorizer forwards, never a header or a body
field. The profile is read from the identity `users` table and the orgs from the membership
mirror in the shared org directory, so the console starts from one call.
"""

from __future__ import annotations

import asyncio
from functools import lru_cache
from typing import TYPE_CHECKING, Annotated, Final

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, ConfigDict
from webbpulse.identity import AuthorizerClaims, DynamoUsersRepository, User
from webbpulse.tenancy import OrgDirectory, OrgId, OrgRole, OrgStatus  # noqa: TC002

from app.domains.projects.dependencies import caller_claims, get_org_directory
from app.domains.projects.orgs import GONE_STATUSES
from app.identity_bearer import REQUIRES_IDENTITY
from app.settings import get_settings

if TYPE_CHECKING:
    from collections.abc import Sequence

    from webbpulse.tenancy import Membership, Org

router = APIRouter(prefix="/v1", tags=["me"], dependencies=[REQUIRES_IDENTITY])
"""The signed-in user's own routes."""

NO_SESSION: Final = "No verified session."
"""The 401 detail for a caller with no verified, live user behind it."""


class OrgSummary(BaseModel):
    """One org the caller belongs to, and their role in it.

    Attributes:
        org_id: The org's ULID.
        slug: The org's immutable URL slug.
        name: The org's display name.
        status: Where the org is in its lifecycle.
        role: The caller's role in the org.
    """

    model_config = ConfigDict(frozen=True)

    org_id: OrgId
    slug: str
    name: str
    status: OrgStatus
    role: OrgRole


class MeResponse(BaseModel):
    """The signed-in user's profile and memberships.

    Attributes:
        id: The user's id, the verified `sub`.
        email: The user's sign-in address.
        display_name: The name the user chose, empty when they chose none.
        orgs: Every live org the user belongs to, oldest membership first.
    """

    model_config = ConfigDict(frozen=True)

    id: str
    email: str
    display_name: str
    orgs: list[OrgSummary]


@lru_cache(maxsize=1)
def get_users() -> DynamoUsersRepository[User]:
    """Build the identity users repository once per process.

    Returns:
        The repository over this environment's `users` table.
    """
    settings = get_settings()
    return DynamoUsersRepository(prefix=settings.dynamodb_table_prefix, endpoint_url=settings.dynamodb_endpoint_url)


def caller_subject(claims: Annotated[AuthorizerClaims, Depends(caller_claims)]) -> str:
    """Read the caller's user id from their verified claims.

    Args:
        claims: The verified claims the authorizer forwarded.

    Returns:
        The `sub` claim.

    Raises:
        HTTPException: 401 when the claims name no subject.
    """
    subject = claims.get("sub")
    if not isinstance(subject, str) or not subject:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=NO_SESSION)
    return subject


async def live_orgs(directory: OrgDirectory, memberships: Sequence[Membership]) -> list[OrgSummary]:
    """Pair each membership with its org, oldest membership first, leaving out deleting and deleted orgs.

    Args:
        directory: The org directory.
        memberships: The caller's memberships.

    Returns:
        One summary per live org.
    """
    ordered = sorted(memberships, key=lambda membership: membership.created_at)
    orgs: list[Org | None] = list(await asyncio.gather(*(directory.get_org(item.org_id) for item in ordered)))
    return [
        OrgSummary(org_id=org.org_id, slug=org.slug, name=org.name, status=org.status, role=membership.role)
        for org, membership in zip(orgs, ordered, strict=True)
        if org is not None and org.status not in GONE_STATUSES
    ]


@router.get("/me", responses={status.HTTP_401_UNAUTHORIZED: {"description": NO_SESSION}})
async def read_me(
    subject: Annotated[str, Depends(caller_subject)],
    directory: Annotated[OrgDirectory, Depends(get_org_directory)],
    users: Annotated[DynamoUsersRepository[User], Depends(get_users)],
) -> MeResponse:
    """Return the caller's profile and every org they belong to.

    Args:
        subject: The caller's verified user id.
        directory: The org directory holding the membership mirror.
        users: The identity users repository.

    Returns:
        The profile and org summaries.

    Raises:
        HTTPException: 401 when no live user holds the verified subject.
    """
    user, memberships = await asyncio.gather(asyncio.to_thread(users.get, subject), directory.orgs_for_user(subject))
    if user is None or user.disabled:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=NO_SESSION)
    return MeResponse(
        id=user.id,
        email=user.email,
        display_name=user.display_name,
        orgs=await live_orgs(directory, memberships),
    )
