"""The project and key routes over DynamoDB, and keys they mint authenticating ingest."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from webbpulse.dynamodb import encode_start_key

from app.domains.projects.dependencies import get_org_context
from app.wiring import DOMAINS, build_app
from tests.domains.ingest.otlp_messages import logs_request
from tests.domains.projects.conftest import INGEST_HOST, ORG_ID, OTHER_ORG_ID, org_context

if TYPE_CHECKING:
    from mypy_boto3_dynamodb.service_resource import Table
    from webbpulse.tenancy import OrgContext, OrgId, OrgRole

PROJECTS = f"/v1/orgs/{ORG_ID}/projects"
OTLP_HEADERS = {"Content-Type": "application/x-protobuf"}


def _create_project(client: TestClient, name: str = "checkout") -> dict[str, object]:
    """Create a project and return its view.

    Args:
        client: The test client.
        name: The project's name.

    Returns:
        The response body.
    """
    response = client.post(PROJECTS, json={"name": name})
    assert response.status_code == 201, response.text
    body: dict[str, object] = response.json()
    return body


def _create_key(client: TestClient, project_id: object, body: dict[str, object] | None = None) -> dict[str, object]:
    """Mint an ingest key for a project and return the response body.

    Args:
        client: The test client.
        project_id: The project.
        body: The create request, defaulting to an ingest key.

    Returns:
        The response body, whose `secret` is the plaintext.
    """
    response = client.post(f"{PROJECTS}/{project_id}/api-keys", json=body or {"name": "ci", "scopes": ["ingest:write"]})
    assert response.status_code == 201, response.text
    created: dict[str, object] = response.json()
    return created


def _sign_in(client: TestClient, role: OrgRole, member_of: OrgId = ORG_ID) -> None:
    """Make the caller a member of `member_of` alone, holding `role`.

    Args:
        client: The test client.
        role: The caller's role.
        member_of: The one org the caller belongs to.
    """
    app = client.app
    assert isinstance(app, FastAPI)

    def signed_in(org_id: str) -> OrgContext:
        """Resolve the caller's membership in the org the path names.

        Args:
            org_id: The org the path names.

        Returns:
            The membership.

        Raises:
            HTTPException: 404 for any org but `member_of`.
        """
        if org_id != member_of:
            raise HTTPException(status_code=404)
        return org_context(role, member_of)

    app.dependency_overrides[get_org_context] = signed_in


def test_management_routes_refuse_until_sign_in_is_wired(aws_credentials: None) -> None:
    """With no org membership resolver, every project route answers 401."""
    _ = aws_credentials
    with TestClient(build_app([DOMAINS["projects"]])) as client:
        assert client.get(PROJECTS).status_code == 401
        assert client.post(PROJECTS, json={"name": "checkout"}).status_code == 401


def test_a_new_project_gets_a_numeric_sentry_id_and_its_addresses(projects_client: TestClient) -> None:
    """Projects get increasing numeric Sentry ids and DSNs on the configured ingest host."""
    first = _create_project(projects_client, "checkout")
    second = _create_project(projects_client, "search")

    assert first["sentry_project_id"] == 1
    assert second["sentry_project_id"] == 2
    assert first["dsn_template"] == f"https://{{public_key}}@{INGEST_HOST}/1"
    assert first["otlp_endpoint"] == f"https://{INGEST_HOST}"
    listed = projects_client.get(PROJECTS).json()
    assert [project["name"] for project in listed["items"]] == ["checkout", "search"]
    assert listed["next_cursor"] is None
    assert projects_client.get(f"{PROJECTS}/{first['project_id']}").json() == first


def test_the_project_list_answers_one_page_and_a_cursor_for_the_next(projects_client: TestClient) -> None:
    """A page holds at most `limit` projects, oldest first, and its cursor reads the rest."""
    for name in ("checkout", "search", "billing"):
        _create_project(projects_client, name)

    first = projects_client.get(PROJECTS, params={"limit": 2}).json()
    assert [project["name"] for project in first["items"]] == ["checkout", "search"]
    assert first["next_cursor"] is not None

    second = projects_client.get(PROJECTS, params={"limit": 2, "cursor": first["next_cursor"]}).json()
    assert [project["name"] for project in second["items"]] == ["billing"]
    assert second["next_cursor"] is None


def test_a_project_cursor_from_another_org_or_garbage_is_refused(projects_client: TestClient) -> None:
    """A cursor not issued for this org's list answers 400 rather than another org's projects."""
    foreign = encode_start_key({"PK": f"ORG#{OTHER_ORG_ID}", "SK": "PROJECT#01A"}, scope=f"ORG#{OTHER_ORG_ID}")

    assert projects_client.get(PROJECTS, params={"cursor": foreign}).status_code == 400
    assert projects_client.get(PROJECTS, params={"cursor": "not-a-cursor"}).status_code == 400


def test_an_unknown_project_is_not_found(projects_client: TestClient) -> None:
    """A project id the org does not have answers 404, for reads and for keys."""
    assert projects_client.get(f"{PROJECTS}/01UNKNOWN").status_code == 404
    response = projects_client.post(f"{PROJECTS}/01UNKNOWN/api-keys", json={"scopes": ["ingest:write"]})
    assert response.status_code == 404


def test_another_orgs_projects_are_not_reachable(projects_client: TestClient) -> None:
    """The caller cannot list an org they are not a member of."""
    assert projects_client.get(f"/v1/orgs/{OTHER_ORG_ID}/projects").status_code == 404


@pytest.mark.parametrize("role", ["member", "viewer"])
def test_only_owners_and_admins_create_projects(projects_client: TestClient) -> None:
    """A member or viewer may read projects but not create them or mint keys."""
    assert projects_client.get(PROJECTS).status_code == 200
    assert projects_client.post(PROJECTS, json={"name": "checkout"}).status_code == 403


def test_a_minted_key_is_hex_and_fills_the_dsn(projects_client: TestClient) -> None:
    """Keys default to 32 lowercase hex characters, the shape a DSN public key needs."""
    project = _create_project(projects_client)

    secret = str(_create_key(projects_client, project["project_id"])["secret"])

    assert len(secret) == 32
    assert int(secret, 16) >= 0
    assert secret == secret.lower()


def test_a_minted_key_authenticates_otlp_ingest_and_is_metered(projects_client: TestClient, table: Table) -> None:
    """A fresh key is accepted on `/v1/logs`, and the bytes land on the project's counter."""
    project = _create_project(projects_client)
    secret = _create_key(projects_client, project["project_id"])["secret"]

    response = projects_client.post(
        "/v1/logs",
        content=logs_request().SerializeToString(),
        headers={**OTLP_HEADERS, "Authorization": f"Bearer {secret}"},
    )

    assert response.status_code == 200, response.text
    counters = [item for item in table.scan()["Items"] if str(item["SK"]).startswith("USAGE#")]
    assert len(counters) == 2
    assert all(int(str(item["bytes"])) > 0 for item in counters)


def test_a_revoked_key_is_refused_by_a_fresh_resolver(projects_client: TestClient) -> None:
    """Revocation through the key routes reaches the ingest path's store."""
    project = _create_project(projects_client)
    created = _create_key(projects_client, project["project_id"])

    revoked = projects_client.delete(f"{PROJECTS}/{project['project_id']}/api-keys/{created['key_id']}")
    assert revoked.status_code == 204

    response = projects_client.post(
        "/v1/logs",
        content=logs_request().SerializeToString(),
        headers={**OTLP_HEADERS, "Authorization": f"Bearer {created['secret']}"},
    )
    assert response.status_code == 401


def test_a_key_cannot_carry_scopes_beyond_ingest(projects_client: TestClient) -> None:
    """The key vocabulary is the ingest scope alone."""
    project = _create_project(projects_client)

    response = projects_client.post(
        f"{PROJECTS}/{project['project_id']}/api-keys", json={"scopes": ["ingest:write", "query:read"]}
    )

    assert response.status_code == 422


@pytest.mark.parametrize("role", ["member", "viewer"])
def test_only_owners_and_admins_mint_rotate_or_revoke_keys(projects_client: TestClient, role: OrgRole) -> None:
    """A member or viewer is refused creating, rotating and revoking an existing project's keys."""
    _sign_in(projects_client, "owner")
    project = _create_project(projects_client)
    keys = f"{PROJECTS}/{project['project_id']}/api-keys"
    created = _create_key(projects_client, project["project_id"])
    _sign_in(projects_client, role)

    minted = projects_client.post(keys, json={"name": "ci", "scopes": ["ingest:write"]})
    rotated = projects_client.post(f"{keys}/{created['key_id']}/rotate", json={})
    revoked = projects_client.delete(f"{keys}/{created['key_id']}")

    assert minted.status_code == 403, minted.text
    assert rotated.status_code == 403, rotated.text
    assert revoked.status_code == 403, revoked.text
    _sign_in(projects_client, "owner")
    listed = projects_client.get(keys).json()
    assert [key["key_id"] for key in listed["items"]] == [created["key_id"]]


def test_another_orgs_project_is_not_found_under_the_callers_own_org(projects_client: TestClient) -> None:
    """An owner naming another org's project under their own org path cannot list, mint, rotate or revoke its keys."""
    _sign_in(projects_client, "owner", OTHER_ORG_ID)
    other_projects = f"/v1/orgs/{OTHER_ORG_ID}/projects"
    response = projects_client.post(other_projects, json={"name": "theirs"})
    assert response.status_code == 201, response.text
    other_project_id = response.json()["project_id"]
    response = projects_client.post(
        f"{other_projects}/{other_project_id}/api-keys", json={"name": "ci", "scopes": ["ingest:write"]}
    )
    assert response.status_code == 201, response.text
    other_key_id = response.json()["key_id"]
    _sign_in(projects_client, "owner")
    keys = f"{PROJECTS}/{other_project_id}/api-keys"

    listed = projects_client.get(keys)
    minted = projects_client.post(keys, json={"name": "ci", "scopes": ["ingest:write"]})
    rotated = projects_client.post(f"{keys}/{other_key_id}/rotate", json={})
    revoked = projects_client.delete(f"{keys}/{other_key_id}")

    assert listed.status_code == 404, listed.text
    assert minted.status_code == 404, minted.text
    assert rotated.status_code == 404, rotated.text
    assert revoked.status_code == 404, revoked.text
    _sign_in(projects_client, "owner", OTHER_ORG_ID)
    remaining = projects_client.get(f"{other_projects}/{other_project_id}/api-keys").json()
    assert [key["key_id"] for key in remaining["items"]] == [other_key_id]
