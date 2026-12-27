"""Creating an org through `POST /v1/orgs`, with the caller resolved from verified claims only."""

from __future__ import annotations

import asyncio
import time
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

ORGS_PATH: Final = "/v1/orgs"
"""The org collection."""

ALICE: Final = "user-alice"
"""A signed-in user who creates an org."""

BOB: Final = "user-bob"
"""Another signed-in user."""

ACME: Final = {"name": "Acme", "slug": "acme"}
"""A create request body."""


def signed_in(user_id: str, **extra_claims: str) -> dict[str, str]:
    """Build the request context header a JWT authorizer leaves for a signed-in user.

    Args:
        user_id: The verified `sub`.
        **extra_claims: Further verified claims.

    Returns:
        The headers.
    """
    claims = {"sub": user_id, "exp": str(int(time.time()) + 3600), **extra_claims}
    return make_request_context_headers(extra={"authorizer": {"jwt": {"claims": claims}}})


@pytest.fixture
def client(
    monkeypatch: pytest.MonkeyPatch,
    dynamodb_resource: DynamoDBServiceResource,
    table: Table,
    api_keys_table: Table,
) -> Iterator[TestClient]:
    """Serve the projects domain over the mocked tables, with an empty org directory.

    Args:
        monkeypatch: The pytest monkeypatch fixture.
        dynamodb_resource: The mocked DynamoDB service resource.
        table: The main table.
        api_keys_table: The `api-keys` table.

    Yields:
        A test client.
    """
    _ = (table, api_keys_table)
    monkeypatch.setenv("PROJECTS_INGEST_HOST", INGEST_HOST)
    prefix = get_settings().dynamodb_table_prefix
    for spec in (ORG_DIRECTORY_TABLE_SPEC, ORG_MEMBERS_TABLE_SPEC):
        dynamodb_resource.create_table(**spec.create_table_request(prefix)).wait_until_exists()
    get_org_directory.cache_clear()
    with TestClient(build_app([DOMAINS["projects"]])) as served:
        yield served
    get_org_directory.cache_clear()


def _create(client: TestClient, user_id: str, body: dict[str, str] = ACME) -> OrgId:
    """Create an org as a user and return its id.

    Args:
        client: The test client.
        user_id: The signed-in user.
        body: The create request.

    Returns:
        The org id.
    """
    response = client.post(ORGS_PATH, json=body, headers=signed_in(user_id))
    assert response.status_code == 201, response.text
    org_id: OrgId = response.json()["org_id"]
    return org_id


def test_a_signed_in_user_creates_an_org_and_becomes_its_owner(client: TestClient) -> None:
    """The creator is written as the org's only owner, in the directory the org routes read."""
    response = client.post(ORGS_PATH, json=ACME, headers=signed_in(ALICE))

    body = response.json()
    directory = get_org_directory()
    org = asyncio.run(directory.org_by_slug("acme"))
    members = asyncio.run(directory.list_members(body["org_id"]))
    assert response.status_code == 201, response.text
    assert (body["slug"], body["name"], body["role"]) == ("acme", "Acme", "owner")
    assert org is not None
    assert org.org_id == body["org_id"]
    assert [(member.user_id, member.role) for member in members] == [(ALICE, "owner")]


def test_the_new_owner_creates_a_project_in_the_org(client: TestClient) -> None:
    """The owner membership is enough for the project routes to admit the creator."""
    org_id = _create(client, ALICE)

    created = client.post(f"/v1/orgs/{org_id}/projects", json={"name": "checkout"}, headers=signed_in(ALICE))
    outsider = client.get(f"/v1/orgs/{org_id}/projects", headers=signed_in(BOB))

    assert created.status_code == 201, created.text
    assert outsider.status_code == 404


def test_a_retry_by_the_creator_answers_the_same_org(client: TestClient) -> None:
    """Repeating an identical create returns the org already made and writes nothing new."""
    org_id = _create(client, ALICE)

    retried = client.post(ORGS_PATH, json=ACME, headers=signed_in(ALICE))

    memberships = asyncio.run(get_org_directory().orgs_for_user(ALICE))
    assert retried.status_code == 200, retried.text
    assert retried.json()["org_id"] == org_id
    assert retried.json()["role"] == "owner"
    assert [membership.org_id for membership in memberships] == [org_id]


def test_another_user_claiming_a_taken_slug_gets_409(client: TestClient) -> None:
    """A second create of the slug by someone else conflicts and grants no membership."""
    org_id = _create(client, ALICE)

    conflict = client.post(ORGS_PATH, json=ACME, headers=signed_in(BOB))

    assert conflict.status_code == 409
    assert asyncio.run(get_org_directory().get_membership(org_id, BOB)) is None


def test_the_creator_reusing_a_slug_under_another_name_gets_409(client: TestClient) -> None:
    """Only an identical request replays; a different name on the same slug conflicts."""
    _create(client, ALICE)

    conflict = client.post(ORGS_PATH, json={"name": "Acme Two", "slug": "acme"}, headers=signed_in(ALICE))

    assert conflict.status_code == 409


def test_the_slug_of_a_deleted_org_is_never_reissued(client: TestClient) -> None:
    """Even its former owner cannot recreate a deleted org's slug."""
    org_id = _create(client, ALICE)
    asyncio.run(get_org_directory().set_status(org_id, "deleted"))

    conflict = client.post(ORGS_PATH, json=ACME, headers=signed_in(ALICE))

    assert conflict.status_code == 409


def test_a_request_no_authorizer_verified_is_unauthenticated(client: TestClient) -> None:
    """Without verified claims there is no caller, so nothing is created."""
    response = client.post(ORGS_PATH, json=ACME)

    assert response.status_code == 401
    assert asyncio.run(get_org_directory().org_by_slug("acme")) is None


def test_an_ingest_key_cannot_create_an_org(client: TestClient) -> None:
    """A real ingest key minted by an owner is refused, as the route has no key path."""
    org_id = _create(client, ALICE)
    project = client.post(f"/v1/orgs/{org_id}/projects", json={"name": "checkout"}, headers=signed_in(ALICE))
    minted = client.post(
        f"/v1/orgs/{org_id}/projects/{project.json()['project_id']}/api-keys",
        json={"name": "ci", "scopes": ["ingest:write"]},
        headers=signed_in(ALICE),
    )
    secret = minted.json()["secret"]

    response = client.post(
        ORGS_PATH, json={"name": "Keyed", "slug": "keyed"}, headers={"Authorization": f"Bearer {secret}"}
    )

    assert minted.status_code == 201, minted.text
    assert response.status_code == 401
    assert asyncio.run(get_org_directory().org_by_slug("keyed")) is None


def test_a_credential_bound_to_an_org_cannot_create_one(client: TestClient) -> None:
    """Verified claims carrying a tenant binding are refused with 403."""
    response = client.post(ORGS_PATH, json=ACME, headers=signed_in(ALICE, tenant_id="01JF00000000000000000000AA"))

    assert response.status_code == 403
    assert asyncio.run(get_org_directory().org_by_slug("acme")) is None


@pytest.mark.parametrize(
    "body",
    [
        {"name": "Acme", "slug": "Acme"},
        {"name": "Acme", "slug": "-acme"},
        {"name": "Acme", "slug": "ac"},
        {"name": "   ", "slug": "acme"},
        {"name": "Acme"},
        {"name": "Acme", "slug": "acme", "owner": BOB},
    ],
)
def test_a_malformed_request_is_refused(client: TestClient, body: dict[str, str]) -> None:
    """A bad slug, a blank name, a missing field or an extra one answers 422 and creates nothing."""
    response = client.post(ORGS_PATH, json=body, headers=signed_in(ALICE))

    assert response.status_code == 422
    assert asyncio.run(get_org_directory().orgs_for_user(ALICE)) == ()
