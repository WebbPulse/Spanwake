"""The status domain's router: `GET /` and `GET /health`, unprefixed and public."""

from __future__ import annotations

from functools import cache
from typing import Final, Literal

from botocore.exceptions import BotoCoreError, ClientError
from fastapi import APIRouter, Response, status
from pydantic import BaseModel
from webbpulse.http import deployed_commit

from app.db import repository
from app.settings import get_settings
from app.version import VERSION

router = APIRouter()

SERVICE_NAME: Final = "spanwake-api"
"""The service `/health` reports, as the shared health router names it."""

DatabaseStatus = Literal["healthy", "unavailable"]


class RootResponse(BaseModel):
    """The service name and version."""

    service: str
    version: str


class HealthResponse(BaseModel):
    """Liveness, the state of the DynamoDB table, and the deployed commit."""

    status: Literal["healthy"]
    service: str
    database: DatabaseStatus
    version: str
    commit: str | None


@cache
def serving_commit() -> str | None:
    """Resolve the git commit this deployment was built from, once per process.

    Returns:
        The 40 character commit sha the deploy stamped, or `None` when none was stamped.
    """
    return deployed_commit()


def database_status() -> DatabaseStatus:
    """Describe the single table and report whether it can be reached.

    Returns:
        `healthy` when the table describes as active, otherwise `unavailable`.
    """
    try:
        table_status = repository(get_settings()).table.table_status
    except (BotoCoreError, ClientError):
        return "unavailable"
    return "healthy" if table_status == "ACTIVE" else "unavailable"


@router.get("/")
async def root() -> RootResponse:
    """Return the service name and version, for a quick reachability check.

    Returns:
        The service name and version.
    """
    return RootResponse(service="spanwake", version=VERSION)


@router.get("/health", responses={status.HTTP_503_SERVICE_UNAVAILABLE: {"model": HealthResponse}})
def health(response: Response) -> HealthResponse:
    """Report liveness and the table's state, answering 503 when the table is unreachable.

    Args:
        response: The outgoing response, whose status code drops to 503 on failure.

    Returns:
        The liveness, database status and deployed commit.
    """
    database = database_status()
    if database != "healthy":
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    return HealthResponse(
        status="healthy", service=SERVICE_NAME, database=database, version=VERSION, commit=serving_commit()
    )
