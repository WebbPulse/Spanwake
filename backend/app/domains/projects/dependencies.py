"""FastAPI dependencies and process-wide singletons for the projects domain.

`get_org_context` resolves the caller's membership of the org the path names through the shared
`webbpulse.tenancy.fastapi.org_context_dependency`, over a `DynamoOrgDirectory` on the
`org-directory` table with memberships on the org-scoped `org-members` table. The caller is the
`sub` of the claims an authorizer verified (the product JWT authorizer, or the staging access
gate); an ingest key never resolves a membership here.
"""

from __future__ import annotations

from functools import lru_cache
from typing import TYPE_CHECKING, Annotated, Final

from fastapi import Depends, HTTPException, Request, status
from webbpulse.dynamodb import Repository, TableSpec
from webbpulse.identity import AuthorizerClaims, claims_or_api_key, tenant_matches
from webbpulse.identity.api_keys import API_KEYS_TABLE, ApiKeyStore, DynamoApiKeyStore
from webbpulse.messages import not_found
from webbpulse.tenancy import OrgContext, OrgDirectory, parse_org_id
from webbpulse.tenancy.core import InvalidOrgId
from webbpulse.tenancy.fastapi import NOT_FOUND_ERROR_CODE, org_context_dependency
from webbpulse.tenancy.store import (
    DIRECTORY_TABLE_NAME,
    DynamoOrgDirectory,
    directory_table_spec,
    org_scoped_table_spec,
)

from app.db import repository
from app.domains.billing.meters import build_usage_counter
from app.domains.projects.org_closure import OrgClosure
from app.domains.projects.org_deletion import OrgDeletion
from app.domains.projects.org_names import OrgNames
from app.domains.projects.resolver import CacheWindows, ProjectKeyResolver
from app.domains.projects.settings import get_projects_settings
from app.domains.projects.store import DynamoProjectStore
from app.settings import get_settings

if TYPE_CHECKING:
    from webbpulse.billing.metering import DynamoUsageCounter

    from app.domains.projects.ports import ProjectStore
    from app.settings import Settings

ORG_MEMBERS_TABLE: Final = "org-members"
"""The logical name of the org-scoped table holding each org's `<org_id>#MEMBER` items."""

ORG_DIRECTORY_TABLE_SPEC: Final[TableSpec] = directory_table_spec(DIRECTORY_TABLE_NAME)
"""The org directory table: orgs, slugs, the membership mirror and billing state, keyed `pk` and `sk`."""

ORG_MEMBERS_TABLE_SPEC: Final[TableSpec] = org_scoped_table_spec(ORG_MEMBERS_TABLE)
"""The org-scoped memberships table, keyed `pk` and `sk`."""

caller_claims: Final = claims_or_api_key()
"""The dependency answering the claims an authorizer verified, with no API key path, or a 401."""


def _repository(logical_name: str, settings: Settings) -> Repository:
    """Return a repository over one of this environment's tables.

    Args:
        logical_name: The table's name without the environment prefix.
        settings: The settings naming the table prefix and endpoint.

    Returns:
        The repository.
    """
    return Repository(
        logical_name,
        prefix=settings.dynamodb_table_prefix,
        endpoint_url=settings.dynamodb_endpoint_url,
    )


@lru_cache(maxsize=1)
def get_org_directory() -> OrgDirectory:
    """Return the shared org directory, over the `org-directory` and `org-members` tables.

    Returns:
        The directory.
    """
    settings = get_settings()
    return DynamoOrgDirectory(
        _repository(ORG_DIRECTORY_TABLE_SPEC.logical_name, settings),
        _repository(ORG_MEMBERS_TABLE_SPEC.logical_name, settings),
    )


@lru_cache(maxsize=1)
def get_org_names() -> OrgNames:
    """Return the writer of org display names, over the `org-directory` table.

    Returns:
        The writer.
    """
    return OrgNames(_repository(ORG_DIRECTORY_TABLE_SPEC.logical_name, get_settings()))


@lru_cache(maxsize=1)
def get_org_closure() -> OrgClosure:
    """Return the writer that closes an org for deletion, over the `org-directory` table.

    Returns:
        The writer.
    """
    return OrgClosure(_repository(ORG_DIRECTORY_TABLE_SPEC.logical_name, get_settings()))


@lru_cache(maxsize=1)
def get_api_key_store() -> ApiKeyStore:
    """Return the shared API key store, over this environment's `api-keys` table.

    Returns:
        The store.
    """
    return DynamoApiKeyStore(_repository(API_KEYS_TABLE, get_settings()))


@lru_cache(maxsize=1)
def get_project_store() -> ProjectStore:
    """Return the project store, over the main table.

    Returns:
        The store.
    """
    return DynamoProjectStore(repository(get_settings()))


@lru_cache(maxsize=1)
def get_org_deletion() -> OrgDeletion:
    """Return the finisher of org deletions, over the org closure, the API key store and the project store.

    Returns:
        The finisher.
    """
    return OrgDeletion(closure=get_org_closure(), keys=get_api_key_store(), projects=get_project_store())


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


async def get_org_context(
    request: Request,
    claims: Annotated[AuthorizerClaims, Depends(caller_claims)],
) -> OrgContext:
    """Resolve the caller's membership of the org the path names.

    Every refusal is the shared dependency's: 401 without verified claims, and the same 404 for
    a malformed, unknown or deleted org and for a caller who is not a member, so a caller cannot
    learn which orgs exist. A write to a suspended org is refused as well.

    Args:
        request: The incoming request, whose `org_id` path parameter names the org.
        claims: The claims an authorizer verified.

    Returns:
        The caller's membership.
    """
    resolve = org_context_dependency(get_org_directory(), claims_dependency=caller_claims)
    return await resolve(request, claims)


def org_not_found() -> HTTPException:
    """Build the 404 the shared org context answers for every org a caller cannot see.

    Returns:
        The refusal.
    """
    return HTTPException(
        status_code=status.HTTP_404_NOT_FOUND,
        detail={"message": not_found("org"), "error_code": NOT_FOUND_ERROR_CODE},
    )


async def get_deletion_context(
    org_id: str,
    claims: Annotated[AuthorizerClaims, Depends(caller_claims)],
) -> OrgContext:
    """Resolve the caller's membership of the org the path names, whatever the org's status.

    `get_org_context` hides an org once its deletion starts and refuses writes to a suspended one,
    so it could neither finish an interrupted delete, answer a repeated one, nor let the owner of a
    suspended org delete it. The membership checks are the same: a malformed or unknown org, a
    credential bound to another org and a caller who is not a member all get one 404.

    Args:
        org_id: The org id from the path.
        claims: The claims an authorizer verified.

    Returns:
        The caller's membership.

    Raises:
        HTTPException: 401 when the claims name no subject, and 404 when the caller cannot see the org.
    """
    subject = claims.get("sub")
    if not isinstance(subject, str) or not subject:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Authentication is required.")
    try:
        parsed = parse_org_id(org_id)
    except InvalidOrgId as error:
        raise org_not_found() from error
    if not tenant_matches(claims, parsed):
        raise org_not_found()
    directory = get_org_directory()
    org = await directory.get_org(parsed)
    membership = await directory.get_membership(parsed, subject)
    if org is None or membership is None:
        raise org_not_found()
    return OrgContext(org=org, user_id=subject, role=membership.role)
