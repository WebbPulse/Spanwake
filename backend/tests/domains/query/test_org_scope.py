"""The query routes behind the real org directory: who may query an org, and that nothing crosses orgs."""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass
from datetime import timedelta
from typing import TYPE_CHECKING, Final

import pytest
from fastapi.testclient import TestClient
from webbpulse.identity.api_keys import API_KEY_TABLE
from webbpulse.testing import make_request_context_headers

from app.domains.projects.dependencies import (
    ORG_DIRECTORY_TABLE_SPEC,
    ORG_MEMBERS_TABLE_SPEC,
    get_api_key_store,
    get_org_directory,
    get_project_store,
    get_usage_counter,
)
from app.domains.projects.settings import get_projects_settings
from app.domains.query.dependencies import get_clock, get_query_engine, get_query_registry
from app.settings import get_settings
from app.wiring import DOMAINS, build_app
from tests.domains.query.conftest import BASE, Log

if TYPE_CHECKING:
    from collections.abc import Iterator

    from mypy_boto3_dynamodb.service_resource import DynamoDBServiceResource, Table
    from webbpulse.tenancy import OrgId

    from app.domains.query.duckdb_engine import DuckDBQueryEngine
    from tests.domains.query.conftest import Store

OWNER_A: Final = "user-owner-a"
"""The owner of org A."""

VIEWER_A: Final = "user-viewer-a"
"""A viewer of org A."""

BILLING_A: Final = "user-billing-a"
"""A billing-only member of org A."""

OWNER_B: Final = "user-owner-b"
"""The owner of org B, a member of no other org."""

STRANGER: Final = "user-stranger"
"""A signed-in user who belongs to no org."""

SEARCH: Final = {"time_range": {"start": BASE.isoformat(), "end": (BASE + timedelta(hours=1)).isoformat()}}
"""A log search over the hour the seeded logs fall in."""

STARTS: Final = ("logs", "traces", "histograms", "errors", "latency", "trace-search")
"""Every route that starts a query."""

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
"""Each removed route's method and path, from before routes named their org."""


@dataclass(frozen=True, slots=True)
class Orgs:
    """The two orgs the directory holds.

    Attributes:
        a: Org A.
        b: Org B.
    """

    a: OrgId
    b: OrgId


def signed_in(user_id: str) -> dict[str, str]:
    """Build the request context header a JWT authorizer leaves for a signed-in user.

    Args:
        user_id: The verified `sub`.

    Returns:
        The headers.
    """
    claims = {"sub": user_id, "exp": str(int(time.time()) + 3600)}
    return make_request_context_headers(extra={"authorizer": {"jwt": {"claims": claims}}})


def query_path(org_id: str) -> str:
    """Return an org's query API prefix.

    Args:
        org_id: The org.

    Returns:
        The prefix.
    """
    return f"/v1/orgs/{org_id}/query"


async def _seed_orgs() -> Orgs:
    """Create orgs A and B in the directory, with A's viewer and billing member added.

    Returns:
        The org ids.
    """
    directory = get_org_directory()
    a = await directory.create_org(slug="acme", name="Acme", owner_user_id=OWNER_A)
    b = await directory.create_org(slug="globex", name="Globex", owner_user_id=OWNER_B)
    for org in (a, b):
        await directory.set_status(org.org_id, "active")
    await directory.set_role(a.org_id, VIEWER_A, "viewer")
    await directory.set_role(a.org_id, BILLING_A, "billing")
    return Orgs(a=a.org_id, b=b.org_id)


def _clear_caches() -> None:
    """Drop the process-wide stores, so each test builds its own over its own mock."""
    for function in (
        get_api_key_store,
        get_org_directory,
        get_project_store,
        get_projects_settings,
        get_query_registry,
        get_usage_counter,
    ):
        function.cache_clear()


@pytest.fixture
def orgs(
    monkeypatch: pytest.MonkeyPatch, dynamodb_resource: DynamoDBServiceResource, table: Table, store: Store
) -> Iterator[Orgs]:
    """Seed two orgs in a real directory, each with one stored log.

    Args:
        monkeypatch: The pytest monkeypatch fixture.
        dynamodb_resource: The mocked DynamoDB service resource.
        table: The main table.
        store: The Parquet root the engine reads.

    Yields:
        The orgs.
    """
    _ = table
    monkeypatch.setenv("PROJECTS_INGEST_HOST", "ingest.staging.spanwake.dev")
    prefix = get_settings().dynamodb_table_prefix
    for spec in (ORG_DIRECTORY_TABLE_SPEC, ORG_MEMBERS_TABLE_SPEC, API_KEY_TABLE):
        dynamodb_resource.create_table(**spec.create_table_request(prefix)).wait_until_exists()
    _clear_caches()
    seeded = asyncio.run(_seed_orgs())
    store.logs(seeded.a, [Log(at=BASE + timedelta(minutes=1), body="secret of A")])
    store.logs(seeded.b, [Log(at=BASE + timedelta(minutes=1), body="secret of B")])
    yield seeded
    _clear_caches()


@pytest.fixture
def client(orgs: Orgs, engine: DuckDBQueryEngine) -> Iterator[TestClient]:
    """Serve the query and projects domains, with only the engine and the clock replaced.

    Args:
        orgs: The seeded orgs.
        engine: The DuckDB engine over the seeded logs.

    Yields:
        A test client.
    """
    _ = orgs
    app = build_app([DOMAINS["query"], DOMAINS["projects"]])
    app.dependency_overrides[get_query_engine] = lambda: engine
    app.dependency_overrides[get_clock] = lambda: lambda: BASE + timedelta(hours=1)
    with TestClient(app) as served:
        yield served


def _start(client: TestClient, org_id: str, user_id: str) -> str:
    """Start a log search in an org and return its id.

    Args:
        client: The test client.
        org_id: The org.
        user_id: The signed-in user.

    Returns:
        The query id.
    """
    response = client.post(f"{query_path(org_id)}/logs", json=SEARCH, headers=signed_in(user_id))
    assert response.status_code == 202, response.text
    query_id: str = response.json()["query_id"]
    return query_id


def test_each_org_reads_only_its_own_logs(client: TestClient, orgs: Orgs) -> None:
    """The same search in two orgs returns each org's own log and nothing of the other's."""
    in_a = _start(client, orgs.a, VIEWER_A)
    in_b = _start(client, orgs.b, OWNER_B)

    from_a = client.get(f"{query_path(orgs.a)}/{in_a}/results", headers=signed_in(VIEWER_A)).json()["items"]
    from_b = client.get(f"{query_path(orgs.b)}/{in_b}/results", headers=signed_in(OWNER_B)).json()["items"]

    assert [log["body"] for log in from_a] == ["secret of A"]
    assert [log["body"] for log in from_b] == ["secret of B"]


@pytest.mark.parametrize("suffix", ["", "/results"])
def test_another_orgs_query_is_not_found(client: TestClient, orgs: Orgs, suffix: str) -> None:
    """Org B's owner gets 404 for org A's query, through A's path and through B's own."""
    query_id = _start(client, orgs.a, OWNER_A)
    headers = signed_in(OWNER_B)

    through_a = client.get(f"{query_path(orgs.a)}/{query_id}{suffix}", headers=headers)
    through_b = client.get(f"{query_path(orgs.b)}/{query_id}{suffix}", headers=headers)

    assert (through_a.status_code, through_b.status_code) == (404, 404)


@pytest.mark.parametrize("path", STARTS)
@pytest.mark.parametrize("user_id", [OWNER_B, STRANGER])
def test_a_non_member_cannot_start_a_query(client: TestClient, orgs: Orgs, path: str, user_id: str) -> None:
    """A caller outside the org gets the same 404 on every start route as for an org that does not exist."""
    headers = signed_in(user_id)

    refused = client.post(f"{query_path(orgs.a)}/{path}", json=SEARCH, headers=headers)
    unknown = client.post(f"{query_path('01JF00000000000000000000ZZ')}/{path}", json=SEARCH, headers=headers)

    assert (refused.status_code, unknown.status_code) == (404, 404)
    assert refused.json()["message"] == unknown.json()["message"]


def test_a_role_that_cannot_read_data_is_refused(client: TestClient, orgs: Orgs) -> None:
    """A billing member may not start a query, nor read one the owner started."""
    query_id = _start(client, orgs.a, OWNER_A)
    headers = signed_in(BILLING_A)

    started = client.post(f"{query_path(orgs.a)}/logs", json=SEARCH, headers=headers)
    read = client.get(f"{query_path(orgs.a)}/{query_id}/results", headers=headers)

    assert (started.status_code, read.status_code) == (403, 403)


def test_an_ingest_key_cannot_query(client: TestClient, orgs: Orgs) -> None:
    """A live ingest key of the org itself is refused on every query route."""
    headers = signed_in(OWNER_A)
    project = client.post(f"/v1/orgs/{orgs.a}/projects", json={"name": "checkout"}, headers=headers).json()
    minted = client.post(
        f"/v1/orgs/{orgs.a}/projects/{project['project_id']}/api-keys",
        json={"name": "ci", "scopes": ["ingest:write"]},
        headers=headers,
    )
    assert minted.status_code == 201, minted.text
    key = {"Authorization": f"Bearer {minted.json()['secret']}"}
    query_id = _start(client, orgs.a, OWNER_A)

    responses = [client.post(f"{query_path(orgs.a)}/{path}", json=SEARCH, headers=key) for path in STARTS]
    responses += [client.get(f"{query_path(orgs.a)}/{query_id}{end}", headers=key) for end in ("", "/results")]

    assert [response.status_code for response in responses] == [401] * len(responses)


@pytest.mark.parametrize(("method", "path"), RETIRED_ROUTES)
def test_a_retired_path_is_not_served(client: TestClient, orgs: Orgs, method: str, path: str) -> None:
    """A path that names no org is 404 with or without a verified caller, even for a real query."""
    query_id = _start(client, orgs.a, OWNER_A)
    url = path.format(query_id=query_id, trace_id="a" * 32)
    body = SEARCH if method == "POST" else None

    anonymous = client.request(method, url, json=body)
    member = client.request(method, url, json=body, headers=signed_in(OWNER_A))

    assert (anonymous.status_code, member.status_code) == (404, 404)


def test_no_retired_path_is_documented() -> None:
    """The OpenAPI document lists none of the paths that named no org."""
    documented = set(build_app().openapi()["paths"])

    assert documented.isdisjoint(path for _, path in RETIRED_ROUTES)
