"""The security requirement every route behind the identity JWT authorizer declares.

API Gateway verifies the identity token before a request reaches the application, and
`infra/apigateway.tf` decides which routes it guards. The OpenAPI document cannot see that, so
each guarded router declares it with `APIRouter(..., dependencies=[REQUIRES_IDENTITY])`. Clients
and the shared e2e suite read the declaration to tell a protected operation from a public one.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

from fastapi import Security
from fastapi.security import HTTPBearer

if TYPE_CHECKING:
    from fastapi.params import Depends

IDENTITY_BEARER_SCHEME: Final = "IdentityBearer"
"""The scheme's name in the OpenAPI document."""

IDENTITY_BEARER: Final = HTTPBearer(
    auto_error=False,
    scheme_name=IDENTITY_BEARER_SCHEME,
    description="An identity access token, sent as `Authorization: Bearer <token>`.",
)
"""The identity bearer scheme. It refuses nothing: the authorizer and each route judge the caller."""

REQUIRES_IDENTITY: Final[Depends] = Security(IDENTITY_BEARER)
"""The router dependency declaring that every route on the router needs an identity token."""
