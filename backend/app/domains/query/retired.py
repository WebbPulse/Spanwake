"""The query and analysis paths from before routes named their org, answered 404 for a signed-in caller.

The gateway keeps these route keys for one more release, since removing them deletes production
routes. Each still refuses a caller with no verified claims, so the paths are no more open than
the routes they were, and none of them reads anything. They are left out of the OpenAPI document.
"""

from __future__ import annotations

from typing import Annotated, Final, NoReturn

from fastapi import APIRouter, Depends, HTTPException, status
from webbpulse.identity import AuthorizerClaims  # noqa: TC002

from app.domains.projects.dependencies import caller_claims
from app.identity_bearer import REQUIRES_IDENTITY

RETIRED_ROUTES: Final = (
    ("POST", "/v1/query/logs"),
    ("POST", "/v1/query/traces"),
    ("POST", "/v1/query/histograms"),
    ("POST", "/v1/query/errors"),
    ("POST", "/v1/query/latency"),
    ("POST", "/v1/query/trace-search"),
    ("GET", "/v1/query/{query_id}"),
    ("GET", "/v1/query/{query_id}/results"),
    ("POST", "/v1/analysis/traces/{trace_id}/explain"),
)
"""Each retired route's method and path, as the gateway still declares them."""


def require_signed_in(_claims: Annotated[AuthorizerClaims, Depends(caller_claims)]) -> None:
    """Refuse a caller with no verified claims, which `caller_claims` answers with 401.

    Args:
        _claims: The caller's verified claims.
    """


router: Final = APIRouter(
    dependencies=[REQUIRES_IDENTITY, Depends(require_signed_in)], include_in_schema=False, tags=["query"]
)
"""The retired routes, mounted by the application registry."""


async def retired() -> NoReturn:
    """Refuse a request to a retired path.

    Raises:
        HTTPException: 404, always.
    """
    raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found.")


for _method, _path in RETIRED_ROUTES:
    router.add_api_route(_path, retired, methods=[_method], response_model=None)
