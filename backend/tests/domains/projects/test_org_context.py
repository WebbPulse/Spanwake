"""The project and key routes resolving the caller through the shared org directory, not an override."""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

import pytest
from fastapi.testclient import TestClient
from webbpulse.testing import make_request_context_headers

from app.domains.projects.dependencies import (
    ORG_DIRECTORY_TABLE_SPEC,
    ORG_MEMBERS_TABLE_SPEC,
    get_org_directory,
)
from app.settings import get_settings
from app.wiring import DOMAINS, build_app
from tests.domains.projects.conftest import INGEST_HOST

if TYPE_CHECKING:
    from collections.abc import Iterator

    from mypy_boto3_dynamodb.service_resource import DynamoDBServiceResource, Table
    from webbpulse.tenancy import OrgId

OWNER_A: Final = "user-owner-a"
"""The owner of org A."""

ADMIN_A: Final = "user-admin-a"
"""An admin of org A."""

MEMBER_A: Final = "user-member-a"
"""A plain member of org A."""

OWNER_B: Final = "user-owner-b"
"""The owner of org B, a member of no other org."""

STRANGER: Final = "user-stranger"
"""A signed-in user who belongs to no org."""


@dataclass(frozen=True, slots=True)
class Orgs:
    """The two orgs the directory holds.

    Attributes:
        a: Org A, with an owner, an admin and a member.
        b: Org B, with only its owner.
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


def projects_path(org_id: OrgId) -> str:
    """Return the project collection path of an org.

    Args:
        org_id: The org.

    Returns:
        The path.
    """
    return f"/v1/orgs/{org_id}/projects"


async def _seed_orgs() -> Orgs:
    """Create orgs A and B in the directory, with A's admin and member added.

    Returns:
        The org ids.
    """
    directory = get_org_directory()
    a = await directory.create_org(slug="acme", name="Acme", owner_user_id=OWNER_A)
    b = await directory.create_org(slug="globex", name="Globex", owner_user_id=OWNER_B)
    for org in (a, b):
        await directory.set_status(org.org_id, "active")
    await directory.set_role(a.org_id, ADMIN_A, "admin")
    await directory.set_role(a.org_id, MEMBER_A, "member")
    return Orgs(a=a.org_id, b=b.org_id)


@pytest.fixture
def orgs(
    monkeypatch: pytest.MonkeyPatch,
    dynamodb_resource: DynamoDBServiceResource,
    table: Table,
    api_keys_table: Table,
) -> Iterator[Orgs]:
    """Create the directory tables and seed two orgs.

    Args:
        monkeypatch: The pytest monkeypatch fixture.
        dynamodb_resource: The mocked DynamoDB service resource.
        table: The main table.
        api_keys_table: The `api-keys` table.

    Yields:
        The seeded orgs.
    """
    _ = (table, api_keys_table)
    monkeypatch.setenv("PROJECTS_INGEST_HOST", INGEST_HOST)
    prefix = get_settings().dynamodb_table_prefix
    for spec in (ORG_DIRECTORY_TABLE_SPEC, ORG_MEMBERS_TABLE_SPEC):
        dynamodb_resource.create_table(**spec.create_table_request(prefix)).wait_until_exists()
    get_org_directory.cache_clear()
    yield asyncio.run(_seed_orgs())
    get_org_directory.cache_clear()


@pytest.fixture
def client(projects_client: TestClient, orgs: Orgs) -> Iterator[TestClient]:
    """Serve the projects and ingest domains with the real org context dependency.

    Args:
        projects_client: The projects client, whose org context override is dropped here.
        orgs: The seeded orgs.

    Yields:
        A test client.
    """
    _ = (projects_client, orgs)
    with TestClient(build_app([DOMAINS["projects"], DOMAINS["ingest"]])) as served:
        yield served


def _create_project(client: TestClient, org_id: OrgId, user_id: str) -> str:
    """Create a project as a user and return its id.

    Args:
        client: The test client.
        org_id: The org.
        user_id: The signed-in user.

    Returns:
        The project id.
    """
    response = client.post(projects_path(org_id), json={"name": "checkout"}, headers=signed_in(user_id))
    assert response.status_code == 201, response.text
    project_id: str = response.json()["project_id"]
    return project_id


def test_an_owner_creates_a_project_and_mints_an_ingest_key(client: TestClient, orgs: Orgs) -> None:
    """A signed-in owner creates a project, mints a key on it and reads both back."""
    project_id = _create_project(client, orgs.a, OWNER_A)
    path = f"{projects_path(orgs.a)}/{project_id}/api-keys"

    minted = client.post(path, json={"name": "ci", "scopes": ["ingest:write"]}, headers=signed_in(OWNER_A))
    listed = client.get(projects_path(orgs.a), headers=signed_in(OWNER_A))

    assert minted.status_code == 201, minted.text
    assert minted.json()["secret"]
    assert [project["project_id"] for project in listed.json()["items"]] == [project_id]


def test_an_admin_may_create_projects_and_mint_keys(client: TestClient, orgs: Orgs) -> None:
    """An admin holds the same management rights as an owner."""
    project_id = _create_project(client, orgs.a, ADMIN_A)

    minted = client.post(
        f"{projects_path(orgs.a)}/{project_id}/api-keys",
        json={"name": "ci", "scopes": ["ingest:write"]},
        headers=signed_in(ADMIN_A),
    )

    assert minted.status_code == 201, minted.text


def test_a_member_reads_projects_but_cannot_create_them_or_mint_keys(client: TestClient, orgs: Orgs) -> None:
    """A plain member gets 403 on every write and still reads the org's projects."""
    project_id = _create_project(client, orgs.a, OWNER_A)
    headers = signed_in(MEMBER_A)

    created = client.post(projects_path(orgs.a), json={"name": "other"}, headers=headers)
    minted = client.post(
        f"{projects_path(orgs.a)}/{project_id}/api-keys",
        json={"name": "ci", "scopes": ["ingest:write"]},
        headers=headers,
    )
    read = client.get(f"{projects_path(orgs.a)}/{project_id}", headers=headers)

    assert created.status_code == 403
    assert minted.status_code == 403
    assert read.status_code == 200


@pytest.mark.parametrize("user_id", [OWNER_B, STRANGER])
def test_a_caller_outside_the_org_sees_none_of_its_projects(client: TestClient, orgs: Orgs, user_id: str) -> None:
    """Another org's owner and a user in no org get the same 404 on every route of org A."""
    project_id = _create_project(client, orgs.a, OWNER_A)
    headers = signed_in(user_id)
    base = projects_path(orgs.a)

    responses = [
        client.get(base, headers=headers),
        client.get(f"{base}/{project_id}", headers=headers),
        client.post(base, json={"name": "intruder"}, headers=headers),
        client.get(f"{base}/{project_id}/api-keys", headers=headers),
        client.post(f"{base}/{project_id}/api-keys", json={"name": "x", "scopes": ["ingest:write"]}, headers=headers),
    ]

    assert [response.status_code for response in responses] == [404] * len(responses)
    assert len({(body["message"], body["error_code"]) for body in (r.json() for r in responses[:3])}) == 1


def test_each_org_lists_only_its_own_projects(client: TestClient, orgs: Orgs) -> None:
    """Projects created in org A never appear in org B's list, nor B's in A's."""
    in_a = _create_project(client, orgs.a, OWNER_A)
    in_b = _create_project(client, orgs.b, OWNER_B)

    listed_a = client.get(projects_path(orgs.a), headers=signed_in(OWNER_A)).json()["items"]
    listed_b = client.get(projects_path(orgs.b), headers=signed_in(OWNER_B)).json()["items"]
    cross = client.get(f"{projects_path(orgs.b)}/{in_a}", headers=signed_in(OWNER_B))

    assert [project["project_id"] for project in listed_a] == [in_a]
    assert [project["project_id"] for project in listed_b] == [in_b]
    assert cross.status_code == 404


def test_an_unknown_or_malformed_org_is_not_found(client: TestClient, orgs: Orgs) -> None:
    """An org id the directory does not hold answers the same 404 as one the caller cannot see."""
    _ = orgs
    unknown = client.get("/v1/orgs/01JF00000000000000000000ZZ/projects", headers=signed_in(OWNER_A))
    malformed = client.get("/v1/orgs/not-an-org/projects", headers=signed_in(OWNER_A))

    assert unknown.status_code == 404
    assert malformed.status_code == 404


def test_a_request_no_authorizer_verified_is_unauthenticated(client: TestClient, orgs: Orgs) -> None:
    """Without claims, the routes answer 401 rather than resolving any org."""
    assert client.get(projects_path(orgs.a)).status_code == 401
    assert client.post(projects_path(orgs.a), json={"name": "x"}).status_code == 401


def test_a_suspended_org_answers_reads_and_refuses_writes(client: TestClient, orgs: Orgs) -> None:
    """A suspended org's owner still lists projects but can no longer create them."""
    _create_project(client, orgs.a, OWNER_A)
    asyncio.run(get_org_directory().set_status(orgs.a, "suspended"))
    headers = signed_in(OWNER_A)

    listed = client.get(projects_path(orgs.a), headers=headers)
    created = client.post(projects_path(orgs.a), json={"name": "more"}, headers=headers)

    assert listed.status_code == 200
    assert created.status_code == 403
