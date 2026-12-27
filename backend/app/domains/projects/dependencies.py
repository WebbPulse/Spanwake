"""FastAPI dependencies and process-wide singletons for the projects domain.

The caller's org membership is not wired yet: `get_org_context` refuses every request until
Spanwake's sign-in and org directory land, so the management routes are closed rather than
open. Tests and that later wiring override it.
"""

from __future__ import annotations

from functools import lru_cache
from typing import TYPE_CHECKING

from fastapi import HTTPException, status
from webbpulse.dynamodb import Repository
from webbpulse.identity.api_keys import API_KEYS_TABLE, ApiKeyStore, DynamoApiKeyStore
from webbpulse.tenancy import OrgContext  # noqa: TC002

from app.db import repository
from app.domains.billing.meters import build_usage_counter
from app.domains.projects.resolver import CacheWindows, ProjectKeyResolver
from app.domains.projects.settings import get_projects_settings
from app.domains.projects.store import DynamoProjectStore
from app.settings import get_settings

if TYPE_CHECKING:
    from webbpulse.billing.metering import DynamoUsageCounter

    from app.domains.projects.ports import ProjectStore


@lru_cache(maxsize=1)
def get_api_key_store() -> ApiKeyStore:
    """Return the shared API key store, over this environment's `api-keys` table.

    Returns:
        The store.
    """
    settings = get_settings()
    return DynamoApiKeyStore(
        Repository(
            API_KEYS_TABLE,
            prefix=settings.dynamodb_table_prefix,
            endpoint_url=settings.dynamodb_endpoint_url,
        )
    )


@lru_cache(maxsize=1)
def get_project_store() -> ProjectStore:
    """Return the project store, over the main table.

    Returns:
        The store.
    """
    return DynamoProjectStore(repository(get_settings()))


@lru_cache(maxsize=1)
def get_usage_counter() -> DynamoUsageCounter:
    """Return the shared usage counter, over the usage table.

    Returns:
        The counter, trusting the open hour's total for `usage_cache_seconds`.
    """
    return build_usage_counter(get_settings(), total_cache_seconds=get_projects_settings().usage_cache_seconds)


def build_key_resolver() -> ProjectKeyResolver:
    """Build the ingest key resolver over the process-wide stores.

    Returns:
        The resolver, with cache windows from the projects settings.
    """
    settings = get_projects_settings()
    return ProjectKeyResolver(
        keys=get_api_key_store(),
        projects=get_project_store(),
        usage=get_usage_counter(),
        windows=CacheWindows(
            key_seconds=settings.key_cache_seconds,
            miss_seconds=settings.miss_cache_seconds,
            max_entries=settings.cache_entries,
        ),
    )


def get_org_context(org_id: str) -> OrgContext:
    """Resolve the caller's membership of the org the path names.

    Args:
        org_id: The org the path names.

    Raises:
        HTTPException: Always 401, until sign-in and the org directory are wired.
    """
    _ = org_id
    raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Sign-in is required.")
