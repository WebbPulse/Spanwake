"""Fixtures for the projects domain: both tables in mocked DynamoDB and a signed-in caller."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING, Final

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from webbpulse.identity.api_keys import API_KEY_TABLE
from webbpulse.tenancy import Org, OrgContext, OrgId, OrgRole

from app.domains.ingest.dependencies import get_key_resolver, get_record_sink
from app.domains.projects.dependencies import (
    get_api_key_store,
    get_org_closure,
    get_org_context,
    get_org_deletion,
    get_org_directory,
    get_org_names,
    get_project_store,
    get_usage_counter,
)
from app.domains.projects.settings import get_projects_settings
from app.settings import get_settings
from app.wiring import DOMAINS, build_app

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    from mypy_boto3_dynamodb.service_resource import DynamoDBServiceResource, Table

ORG_ID: Final = OrgId("01JF00000000000000000000AA")
"""The org the signed-in caller belongs to."""

OTHER_ORG_ID: Final = OrgId("01JF00000000000000000000BB")
"""An org the caller does not belong to."""

INGEST_HOST: Final = "ingest.staging.spanwake.dev"
"""The ingest host the tests configure."""

_CACHED: Final[tuple[Callable[..., object], ...]] = (
    get_api_key_store,
    get_org_closure,
    get_org_deletion,
    get_org_directory,
    get_org_names,
    get_project_store,
    get_usage_counter,
    get_projects_settings,
    get_key_resolver,
    get_record_sink,
)


def org_context(role: OrgRole = "owner", org_id: OrgId = ORG_ID) -> OrgContext:
    """Build a caller's membership.

    Args:
        role: The caller's role.
        org_id: The org.

    Returns:
        The membership.
    """
    org = Org(org_id=org_id, slug="acme", name="Acme", status="active", created_at=datetime(2026, 12, 1, tzinfo=UTC))
    return OrgContext(org=org, user_id="user-1", role=role)


def _clear_caches() -> None:
    """Drop every process-wide store, so each test builds its own over its own mock."""
    for function in _CACHED:
        cache_clear = getattr(function, "cache_clear", None)
        if callable(cache_clear):
            cache_clear()


@pytest.fixture
def api_keys_table(dynamodb_resource: DynamoDBServiceResource) -> Table:
    """Create the shared `api-keys` table in the mocked DynamoDB.

    Args:
        dynamodb_resource: The mocked DynamoDB service resource.

    Returns:
        The table.
    """
    request = API_KEY_TABLE.create_table_request(get_settings().dynamodb_table_prefix)
    created = dynamodb_resource.create_table(**request)
    created.wait_until_exists()
    return created


@pytest.fixture
def role() -> OrgRole:
    """Provide the signed-in caller's role; tests override it.

    Returns:
        The role.
    """
    return "owner"


@pytest.fixture
def projects_client(
    monkeypatch: pytest.MonkeyPatch, table: Table, api_keys_table: Table, role: OrgRole
) -> Iterator[TestClient]:
    """Serve the projects and ingest domains over both mocked tables, signed in as `role`.

    Args:
        monkeypatch: The pytest monkeypatch fixture.
        table: The main table.
        api_keys_table: The `api-keys` table.
        role: The caller's role in `ORG_ID`.

    Yields:
        A test client.
    """
    _ = (table, api_keys_table)
    monkeypatch.setenv("PROJECTS_INGEST_HOST", INGEST_HOST)
    _clear_caches()
    app = build_app([DOMAINS["projects"], DOMAINS["ingest"]])

    def signed_in(org_id: str) -> OrgContext:
        """Resolve the caller, a member of `ORG_ID` only.

        Args:
            org_id: The org the path names.

        Returns:
            The membership.

        Raises:
            HTTPException: 404 for any other org.
        """
        if org_id != ORG_ID:
            raise HTTPException(status_code=404)
        return org_context(role)

    app.dependency_overrides[get_org_context] = signed_in
    with TestClient(app) as client:
        yield client
    _clear_caches()
