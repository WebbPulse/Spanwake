"""Cross-tenant isolation: every route, called as one org's owner on another org's resources, is refused.

The shared kit in `webbpulse.e2e.isolation` walks every route the full app serves, so a route
added later is covered with no change here. What is local is the seeding, which creates a
project, an ingest key, a stored trace and a started query in each org through the API, and
the bridge from an org's bearer token to the org membership every `/v1/orgs/{org_id}` route
checks.

Spanwake names its tenant `org_id` in every tenant-scoped path, so the kit is given that
parameter explicitly (PLAT-806), and every route naming the org and a resource is also probed
with the intruder's own org in the path and the owner's resource ids.

This runs in-process rather than in the deployed e2e suite because Spanwake has no sign-in yet:
a deployed run has no principal to act as, and every signed-in e2e case is skipped.
"""

from __future__ import annotations

import asyncio
import json
import time
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Annotated, Final

import pytest
from fastapi import Header, HTTPException, status
from fastapi.testclient import TestClient
from webbpulse.e2e.isolation import (
    IsolationCase,
    IsolationOrg,
    IsolationReport,
    IsolationSeed,
    IsolationSeeding,
    JsonValue,
    Requester,
    SeededResource,
    Tenant,
    assert_isolated,
)
from webbpulse.identity.api_keys import API_KEY_TABLE
from webbpulse.tenancy import Org, OrgContext, OrgId

from app.domains.alert_rules.dependencies import get_alert_rule_store
from app.domains.analysis.dependencies import get_analysis_settings, get_model_client
from app.domains.analysis.settings import AnalysisSettings
from app.domains.catalog.dependencies import get_catalog_store
from app.domains.catalog.models import CatalogSighting
from app.domains.connections.dependencies import get_connection_service, get_connection_store
from app.domains.error_groups.dependencies import get_error_group_store
from app.domains.error_groups.grouping import aggregate, log_occurrences
from app.domains.ingest.dependencies import get_key_resolver, get_record_sink
from app.domains.ingest.sentry_router import ENVELOPE_PATH, SDK_ENVELOPE_PATH
from app.domains.projects.dependencies import (
    get_api_key_store,
    get_deletion_context,
    get_org_context,
    get_project_store,
    get_usage_counter,
)
from app.domains.projects.settings import get_projects_settings
from app.domains.query.dependencies import (
    get_clock,
    get_query_engine,
    get_query_registry,
    get_scan_meter,
)
from app.domains.query.duckdb_engine import DuckDBQueryEngine
from app.domains.query.memory import InMemoryQueryRegistry, InMemoryScanMeter
from app.domains.query.page_tokens import PageTokenCodec
from app.domains.query.retired import require_signed_in
from app.domains.saved_searches.dependencies import get_saved_search_store
from app.settings import get_settings
from app.wiring import build_app
from tests.domains.analysis.conftest import FakeModel
from tests.domains.connections.conftest import (
    WEBHOOK_URL,
    FakeServices,
    build_service,
    create_key_settings,
)
from tests.domains.error_groups.conftest import PYTHON_TRACEBACK_V1, exception_log
from tests.domains.query.conftest import BASE, PAGE_TOKEN_KEY, Log, Span, Store

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Mapping
    from pathlib import Path

    from fastapi import FastAPI
    from mypy_boto3_dynamodb.service_resource import DynamoDBServiceResource, Table

pytest_plugins = ["webbpulse.e2e.isolation"]

TENANT_PARAM: Final = "org_id"
"""The path parameter every tenant-scoped Spanwake route names its org with."""

ORGS: Final = (
    Org(
        org_id=OrgId("01JF00000000000000000000CA"),
        slug="isolation-a",
        name="Isolation Org A",
        status="active",
        created_at=datetime(2026, 12, 1, tzinfo=UTC),
    ),
    Org(
        org_id=OrgId("01JF00000000000000000000CB"),
        slug="isolation-b",
        name="Isolation Org B",
        status="active",
        created_at=datetime(2026, 12, 1, tzinfo=UTC),
    ),
)
"""The two orgs the kit runs as."""

TRACE_IDS: Final[Mapping[str, str]] = {
    ORGS[0].org_id: "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa1",
    ORGS[1].org_id: "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb2",
}
"""Each org's stored trace, distinct so the intruder-org probe cannot find its own."""

LOG_QUERY: Final[JsonValue] = {
    "time_range": {
        "start": BASE.isoformat().replace("+00:00", "Z"),
        "end": (BASE + timedelta(hours=1)).isoformat().replace("+00:00", "Z"),
    }
}
"""A log search over the hour the seeded telemetry falls in."""

KEYS_PATH: Final = "/v1/orgs/{org_id}/projects/{project_id}/api-keys"
"""Where a project's ingest keys are listed and minted."""

KEY_REQUEST: Final[JsonValue] = {"name": "ci", "scopes": ["ingest:write"]}
"""A key request that passes validation."""

SEARCHES_PATH: Final = "/v1/orgs/{org_id}/saved-searches"
"""Where an org's saved searches are listed and created."""

SEARCH_PATH: Final = "/v1/orgs/{org_id}/saved-searches/{search_id}"
"""The route that renames or edits a saved search."""

RULES_PATH: Final = "/v1/orgs/{org_id}/alert-rules"
"""Where an org's alert rules are listed and created."""

RULE_PATH: Final = "/v1/orgs/{org_id}/alert-rules/{rule_id}"
"""The route that edits an alert rule."""

RULE_REQUEST: Final[JsonValue] = {"name": "probe", "condition": {"kind": "error_group"}}
"""An alert rule request that passes validation."""

CONNECTIONS_PATH: Final = "/v1/orgs/{org_id}/integrations"
"""Where an org's integration connections are listed and made."""

GROUP_PATH: Final = "/v1/orgs/{org_id}/error-groups/{group_id}"
"""The route that changes an error group's state."""

INGEST_HOST: Final = "ingest.staging.spanwake.dev"
"""The ingest host the projects domain needs configured."""

_CACHED: Final[tuple[Callable[..., object], ...]] = (
    get_api_key_store,
    get_project_store,
    get_usage_counter,
    get_projects_settings,
    get_key_resolver,
    get_record_sink,
    get_error_group_store,
    get_catalog_store,
    get_saved_search_store,
    get_alert_rule_store,
    get_connection_store,
    get_connection_service,
)
"""Process-wide stores rebuilt over each test's own mocked tables."""


def token_for(org: Org) -> str:
    """Name the bearer token that acts as an org's owner.

    Args:
        org: The org.

    Returns:
        The token.
    """
    return f"isolation-{org.org_id}"


def _clear_caches() -> None:
    """Drop every process-wide store, so the app builds its own over this test's mocks."""
    for function in _CACHED:
        cache_clear = getattr(function, "cache_clear", None)
        if callable(cache_clear):
            cache_clear()


def _org_by_token() -> dict[str, Org]:
    """Map each isolation org's bearer token to the org.

    Returns:
        The tokens and their orgs.
    """
    return {token_for(org): org for org in ORGS}


def membership(org_id: str, authorization: Annotated[str, Header()] = "") -> OrgContext:
    """Resolve the caller's membership from its bearer token, as the deployed sign-in will.

    Args:
        org_id: The org the path names.
        authorization: The request's Authorization header.

    Returns:
        The caller's owner membership of the org.

    Raises:
        HTTPException: 401 for an unknown token, 404 when the path names an org the caller is not in.
    """
    _, _, token = authorization.partition(" ")
    org = _org_by_token().get(token)
    if org is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED)
    if org.org_id != org_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)
    return OrgContext(org=org, user_id=f"owner-{org.org_id}", role="owner")


def signed_in(authorization: Annotated[str, Header()] = "") -> None:
    """Verify the caller's bearer token, for the retired routes, which name no org.

    Args:
        authorization: The request's Authorization header.

    Raises:
        HTTPException: 401 for an unknown token.
    """
    if authorization.removeprefix("Bearer ") not in _org_by_token():
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED)


@pytest.fixture
def store(tmp_path: Path) -> Store:
    """Provide an empty Parquet root for the seeded telemetry.

    Args:
        tmp_path: The pytest temporary directory.

    Returns:
        The store.
    """
    return Store(tmp_path / "telemetry")


@pytest.fixture
def isolation_app(
    monkeypatch: pytest.MonkeyPatch,
    table: Table,
    dynamodb_resource: DynamoDBServiceResource,
    store: Store,
) -> Iterator[FastAPI]:
    """Serve every domain over mocked tables and a DuckDB engine, with each org's token resolving to it.

    Args:
        monkeypatch: The pytest monkeypatch fixture.
        table: The main table.
        dynamodb_resource: The mocked DynamoDB service resource.
        store: The Parquet root the engine reads.

    Yields:
        The app.
    """
    _ = table
    dynamodb_resource.create_table(
        **API_KEY_TABLE.create_table_request(get_settings().dynamodb_table_prefix)
    ).wait_until_exists()
    monkeypatch.setenv("PROJECTS_INGEST_HOST", INGEST_HOST)
    _clear_caches()
    app = build_app()
    engine = DuckDBQueryEngine(str(store.root), page_tokens=PageTokenCodec(PAGE_TOKEN_KEY), threads=2)
    registry = InMemoryQueryRegistry()
    meter = InMemoryScanMeter()
    model = FakeModel()
    connections = build_service(create_key_settings(dynamodb_resource), FakeServices(), time.time_ns)
    app.dependency_overrides[get_org_context] = membership
    app.dependency_overrides[get_deletion_context] = membership
    app.dependency_overrides[require_signed_in] = signed_in
    app.dependency_overrides[get_query_engine] = lambda: engine
    app.dependency_overrides[get_query_registry] = lambda: registry
    app.dependency_overrides[get_scan_meter] = lambda: meter
    app.dependency_overrides[get_clock] = lambda: lambda: BASE + timedelta(hours=1)
    app.dependency_overrides[get_analysis_settings] = lambda: AnalysisSettings(
        enabled=True, trace_poll_interval_seconds=0
    )
    app.dependency_overrides[get_model_client] = lambda: model
    app.dependency_overrides[get_connection_service] = lambda: connections
    yield app
    _clear_caches()


@pytest.fixture
def isolation_orgs() -> tuple[IsolationOrg, ...]:
    """Provide the two fixed orgs; Spanwake has no org directory to provision in yet.

    Returns:
        The orgs, each marked with its display name.
    """
    return tuple(IsolationOrg(org=org, owner_user_id=f"owner-{org.org_id}", markers=(org.name,)) for org in ORGS)


@pytest.fixture
def isolation_requester(isolation_app: FastAPI) -> Callable[[IsolationOrg], Requester]:
    """Build a client that sends each org's bearer token.

    Args:
        isolation_app: The app under test.

    Returns:
        The factory.
    """

    def requester(org: IsolationOrg) -> Requester:
        """Build the client acting as one org's owner.

        Args:
            org: The org.

        Returns:
            The client.
        """
        return TestClient(isolation_app, headers={"Authorization": f"Bearer {token_for(org.org)}"})

    return requester


@pytest.fixture
def isolation_org_params() -> frozenset[str]:
    """Name Spanwake's tenant path parameter.

    Returns:
        The one parameter.
    """
    return frozenset({TENANT_PARAM})


@pytest.fixture
def sentry_project_ids() -> dict[str, str]:
    """Collect each org's numeric Sentry project id as the seed creates its project.

    Returns:
        An empty table, keyed by org id, that the seed fills.
    """
    return {}


@pytest.fixture
def isolation_overrides(sentry_project_ids: dict[str, str]) -> tuple[IsolationCase, ...]:
    """Aim the Sentry envelope routes at the owner's numeric Sentry id, not its project ULID.

    The envelope's `{project_id}` is the DSN's numeric id, so the hook's ULID `project_id`
    would be refused as a malformed id before the key check the probe is meant to reach.

    Args:
        sentry_project_ids: Each org's numeric Sentry project id.

    Returns:
        One case per envelope route.
    """

    def owner_sentry_project(owner: Tenant) -> SeededResource:
        """Name the owner's numeric Sentry project id.

        Args:
            owner: The owning org.

        Returns:
            The path parameter.
        """
        return SeededResource(path_params={"project_id": sentry_project_ids[owner.org.org_id]})

    return tuple(
        IsolationCase(method="POST", path=path, seed=owner_sentry_project, body=lambda _: {})
        for path in (ENVELOPE_PATH, SDK_ENVELOPE_PATH)
    )


@pytest.fixture
def isolation_seed(store: Store, sentry_project_ids: dict[str, str]) -> IsolationSeed:
    """Create one of every resource Spanwake names by id in one org.

    Args:
        store: The Parquet root the engine reads.
        sentry_project_ids: Filled with each org's numeric Sentry project id.

    Returns:
        The seeding hook.
    """

    def seed(tenant: Tenant) -> IsolationSeeding:
        """Seed one org through the API and its telemetry store.

        Args:
            tenant: The org and its requester.

        Returns:
            The org's ids by path parameter name, and a valid key request so a probe that
            got past the org check would reach the mint.
        """
        org_id = tenant.org.org_id
        trace_id = TRACE_IDS[org_id]
        at = BASE + timedelta(minutes=1)
        store.spans(org_id, [Span(at=at, span_id="00f067aa0ba902b7", name="checkout", trace_id=trace_id)])
        store.logs(org_id, [Log(at=at, body=f"secret for {tenant.org.name}", trace_id=trace_id)])
        project = tenant.requester.request("POST", f"/v1/orgs/{org_id}/projects", json={"name": tenant.org.slug})
        assert project.status_code == status.HTTP_201_CREATED, project.text
        project_id = _field(project.text, "project_id")
        sentry_project_ids[org_id] = str(json.loads(project.text)["sentry_project_id"])
        key = tenant.requester.request(
            "POST",
            KEYS_PATH.format(org_id=org_id, project_id=project_id),
            json=KEY_REQUEST,
        )
        assert key.status_code == status.HTTP_201_CREATED, key.text
        groups = get_error_group_store()
        error = exception_log("KeyError", f"secret for {tenant.org.name}", PYTHON_TRACEBACK_V1, tenant_id=org_id)
        asyncio.run(groups.record(aggregate(log_occurrences([replace(error, project_id=project_id)]))))
        [group] = asyncio.run(groups.list(org_id, limit=10)).items
        sighting = CatalogSighting(
            org_id=org_id, kind="service", value=f"service of {tenant.org.name}", service="", retention_days=30
        )
        asyncio.run(get_catalog_store().upsert(sighting, seen_unix_nano=time.time_ns()))
        saved = tenant.requester.request(
            "POST",
            SEARCHES_PATH.format(org_id=org_id),
            json={"name": f"search of {tenant.org.name}", "range": {"kind": "relative", "duration_seconds": 3600}},
        )
        assert saved.status_code == status.HTTP_201_CREATED, saved.text
        rule = tenant.requester.request(
            "POST",
            RULES_PATH.format(org_id=org_id),
            json={"name": f"rule of {tenant.org.name}", "condition": {"kind": "error_group"}},
        )
        assert rule.status_code == status.HTTP_201_CREATED, rule.text
        connection = tenant.requester.request(
            "POST",
            f"{CONNECTIONS_PATH.format(org_id=org_id)}/webhooks",
            json={"name": f"connection of {tenant.org.name}", "url": WEBHOOK_URL},
        )
        assert connection.status_code == status.HTTP_201_CREATED, connection.text
        query = tenant.requester.request("POST", f"/v1/orgs/{org_id}/query/logs", json=LOG_QUERY)
        assert query.status_code == status.HTTP_202_ACCEPTED, query.text
        return IsolationSeeding(
            params={
                "project_id": project_id,
                "key_id": _field(key.text, "key_id"),
                "query_id": _field(query.text, "query_id"),
                "trace_id": trace_id,
                "group_id": group.group_id,
                "search_id": _field(saved.text, "search_id"),
                "rule_id": _field(rule.text, "rule_id"),
                "connection_id": json.loads(connection.text)["connection"]["connection_id"],
            },
            bodies={
                ("POST", KEYS_PATH): KEY_REQUEST,
                ("PATCH", GROUP_PATH): {"state": "resolved"},
                ("POST", SEARCHES_PATH): {"name": "probe", "range": {"kind": "relative", "duration_seconds": 60}},
                ("PATCH", SEARCH_PATH): {"name": "renamed"},
                ("POST", RULES_PATH): RULE_REQUEST,
                ("PATCH", RULE_PATH): {"name": "renamed"},
                ("PUT", f"{RULE_PATH}/mute"): {"muted_until": None},
                ("POST", f"{CONNECTIONS_PATH}/webhooks"): {"name": "probe", "url": WEBHOOK_URL},
                ("POST", f"{CONNECTIONS_PATH}/oauth/start"): {"kind": "linear", "name": "probe"},
                ("POST", f"{CONNECTIONS_PATH}/oauth/complete"): {"state": f"{org_id}.probe", "code": "probe"},
            },
        )

    return seed


def _field(body: str, name: str) -> str:
    """Read one string field from a JSON object response.

    Args:
        body: The response text.
        name: The field.

    Returns:
        The field's value.
    """
    value = json.loads(body)[name]
    assert isinstance(value, str)
    return value


def test_no_route_lets_one_org_reach_another_orgs_resources(isolation_report: IsolationReport) -> None:
    """Every route Spanwake serves refuses a foreign org's owner and leaks none of the owner's identifiers."""
    assert_isolated(isolation_report)
