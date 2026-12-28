"""Creating an org: `POST /v1/orgs`, the first thing a signed-in user does in Spanwake.

The org is written through the shared directory's `create_org`, which claims the slug, writes the
org and makes the caller its only owner in one transaction. The caller is the `sub` of the claims
an authorizer verified; there is no API key path, so an ingest key can never create an org, and a
credential bound to one org is refused. A retry by the org's owner with the same slug and name
answers the org it already created; any other claim on a taken slug answers 409.
"""

from __future__ import annotations

from datetime import datetime  # noqa: TC003
from typing import Annotated, Final

from fastapi import APIRouter, Depends, HTTPException, Response, status
from pydantic import AfterValidator, BaseModel, ConfigDict, Field, StringConstraints
from webbpulse.identity import AuthorizerClaims, claims_tenant
from webbpulse.tenancy import OrgDirectory  # noqa: TC002
from webbpulse.tenancy.core import Org, OrgRole, OrgStatus, SlugUnavailable, validate_slug

from app.domains.projects.dependencies import caller_claims, get_org_directory
from app.identity_bearer import REQUIRES_IDENTITY

PREFIX: Final = "/v1/orgs"
"""Where the org collection is mounted."""

CREATOR_ROLE: Final[OrgRole] = "owner"
"""The role the creating user holds in the new org."""

MAX_NAME_LENGTH: Final = 100
"""The longest org display name accepted."""

GONE_STATUSES: Final[frozenset[OrgStatus]] = frozenset({"deleting", "deleted"})
"""The statuses of an org whose slug a retry can never resolve to."""

SLUG_TAKEN: Final = "That slug is already taken."
"""The detail of the 409 for a slug some other create holds."""

Slug = Annotated[str, AfterValidator(validate_slug)]
"""An org slug: 3 to 40 lowercase letters, digits and inner hyphens."""

NO_CONTROL_CHARACTERS: Final = r"^[^\x00-\x1f\x7f-\x9f\u061c\u200e\u200f\u2028-\u202e\u2066-\u2069]*$"
"""Matches text with no C0, C1 or delete character, no bidi control and no line or paragraph separator.

The zero-width joiner, U+200D, is accepted because joined emoji need it.
"""

Name = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_NAME_LENGTH, pattern=NO_CONTROL_CHARACTERS),
]
"""An org display name, trimmed, with no control, bidi control or line separator characters."""


class OrgCreateRequest(BaseModel):
    """The body of `POST /v1/orgs`.

    Attributes:
        name: The org's display name.
        slug: The org's immutable URL slug, never reused once claimed.
    """

    model_config = ConfigDict(extra="forbid")

    name: Name
    slug: Slug = Field(description="3 to 40 lowercase letters, digits and inner hyphens.")


class OrgView(BaseModel):
    """An org, with the caller's role in it.

    Attributes:
        org_id: The org's id.
        slug: Its slug.
        name: Its display name.
        status: Where it is in its lifecycle.
        created_at: When it was created.
        role: The caller's role in it.
    """

    org_id: str
    slug: str
    name: str
    status: OrgStatus
    created_at: datetime
    role: OrgRole

    @classmethod
    def of(cls, org: Org, role: OrgRole) -> OrgView:
        """Render an org for the API.

        Args:
            org: The org.
            role: The caller's role in it.

        Returns:
            The view.
        """
        return cls(
            org_id=str(org.org_id),
            slug=org.slug,
            name=org.name,
            status=org.status,
            created_at=org.created_at,
            role=role,
        )


def creating_user(claims: Annotated[AuthorizerClaims, Depends(caller_claims)]) -> str:
    """Read the signed-in user from verified claims, refusing a credential bound to one org.

    Args:
        claims: The claims an authorizer verified.

    Returns:
        The `sub` claim.

    Raises:
        HTTPException: 401 when the claims name no subject, and 403 when they are bound to an org.
    """
    subject = claims.get("sub")
    if not isinstance(subject, str) or not subject:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Authentication is required.")
    if claims_tenant(claims):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="A credential bound to an org cannot create orgs."
        )
    return subject


async def _replayed(directory: OrgDirectory, body: OrgCreateRequest, user_id: str) -> Org | None:
    """Find the org an earlier identical create by the same user already made.

    Args:
        directory: The org directory.
        body: The create request.
        user_id: The caller.

    Returns:
        The org when the slug resolves to a live org named as requested that the caller owns,
        otherwise None.
    """
    org = await directory.org_by_slug(body.slug)
    if org is None or org.status in GONE_STATUSES or org.name != body.name:
        return None
    membership = await directory.get_membership(org.org_id, user_id)
    if membership is None or membership.role != CREATOR_ROLE:
        return None
    return org


orgs_router = APIRouter(prefix=PREFIX, tags=["orgs"], dependencies=[REQUIRES_IDENTITY])
"""The routes over the org collection, outside any one org's scope."""


@orgs_router.post(
    "",
    status_code=status.HTTP_201_CREATED,
    responses={
        status.HTTP_200_OK: {"description": "A retry of a create that already succeeded.", "model": OrgView},
        status.HTTP_401_UNAUTHORIZED: {"description": "No verified session."},
        status.HTTP_403_FORBIDDEN: {"description": "The credential is bound to an org."},
        status.HTTP_409_CONFLICT: {"description": "The slug is held by another org, live or deleted."},
    },
)
async def create_org(
    body: OrgCreateRequest,
    response: Response,
    user_id: Annotated[str, Depends(creating_user)],
    directory: Annotated[OrgDirectory, Depends(get_org_directory)],
) -> OrgView:
    """Create an org and make the caller its owner.

    Args:
        body: The new org's name and slug.
        response: The response, whose status a replayed create sets to 200.
        user_id: The signed-in caller.
        directory: The org directory.

    Returns:
        The org, with the caller's owner role.

    Raises:
        HTTPException: 409 when the slug is held by an org this request did not already create.
    """
    try:
        org = await directory.create_org(slug=body.slug, name=body.name, owner_user_id=user_id)
    except SlugUnavailable as error:
        existing = await _replayed(directory, body, user_id)
        if existing is None:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=SLUG_TAKEN) from error
        response.status_code = status.HTTP_200_OK
        return OrgView.of(existing, CREATOR_ROLE)
    return OrgView.of(org, CREATOR_ROLE)
