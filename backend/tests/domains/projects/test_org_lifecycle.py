"""Reading, renaming and deleting one org, with the caller resolved through the real org directory."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Final

import pytest
from fastapi.testclient import TestClient

from app.domains.projects.dependencies import (
    ORG_DIRECTORY_TABLE_SPEC,
    ORG_MEMBERS_TABLE_SPEC,
    get_api_key_store,
    get_org_directory,
    get_project_store,
)
from app.settings import get_settings
from app.wiring import DOMAINS, build_app
from tests.domains.projects.test_orgs import signed_in

if TYPE_CHECKING:
    from collections.abc import Iterator

    from mypy_boto3_dynamodb.service_resource import DynamoDBServiceResource
    from webbpulse.tenancy import Membership, OrgId, OrgRole, OrgStatus

ALICE: Final = "user-alice"
"""The owner of the org under test."""

BOB: Final = "user-bob"
"""The owner of another org."""

ADMIN: Final = "user-admin"
"""An admin of Alice's org."""

STRANGER: Final = "user-stranger"
"""A signed-in user in no org."""

REFUSED_CHARACTERS: Final = tuple(
    chr(code)
    for code in (
        *range(0x20),
        *range(0x7F, 0xA0),
        0x061C,
        0x200E,
        0x200F,
        0x2028,
        0x2029,
        *range(0x202A, 0x202F),
        *range(0x2066, 0x206A),
    )
)
"""Every control character, bidi control and line or paragraph separator an org name refuses."""

MISSING_ORG: Final = "01JF00000000000000000000ZZ"
"""A well-formed org id the directory does not hold."""


@pytest.fixture
def client(
    monkeypatch: pytest.MonkeyPatch, projects_client: TestClient, dynamodb_resource: DynamoDBServiceResource
) -> Iterator[TestClient]:
    """Serve the projects and ingest domains over an empty org directory, with no org context override.

    Ingest keys are not cached, so a revoked key is seen on the next request.

    Args:
        monkeypatch: The pytest monkeypatch fixture.
        projects_client: The projects client, whose tables and cleared caches this one reuses.
        dynamodb_resource: The mocked DynamoDB service resource.

    Yields:
        A test client.
    """
    _ = projects_client
    monkeypatch.setenv("PROJECTS_KEY_CACHE_SECONDS", "0")
    monkeypatch.setenv("PROJECTS_MISS_CACHE_SECONDS", "0")
    prefix = get_settings().dynamodb_table_prefix
    for spec in (ORG_DIRECTORY_TABLE_SPEC, ORG_MEMBERS_TABLE_SPEC):
        dynamodb_resource.create_table(**spec.create_table_request(prefix)).wait_until_exists()
    with TestClient(build_app([DOMAINS["projects"], DOMAINS["ingest"]])) as served:
        yield served


def _create_org(client: TestClient, user_id: str, slug: str) -> OrgId:
    """Create an org through the API.

    Args:
        client: The test client.
        user_id: The signed-in creator.
        slug: The org's slug and name.

    Returns:
        The org id.
    """
    response = client.post("/v1/orgs", json={"name": slug, "slug": slug}, headers=signed_in(user_id))
    assert response.status_code == 201, response.text
    org_id: OrgId = response.json()["org_id"]
    return org_id


def _create_key(client: TestClient, user_id: str, org_id: OrgId) -> str:
    """Create a project in an org and mint an ingest key on it.

    Args:
        client: The test client.
        user_id: The signed-in owner.
        org_id: The org.

    Returns:
        The key's secret.
    """
    projects = f"/v1/orgs/{org_id}/projects"
    project = client.post(projects, json={"name": "checkout"}, headers=signed_in(user_id))
    assert project.status_code == 201, project.text
    minted = client.post(
        f"{projects}/{project.json()['project_id']}/api-keys",
        json={"name": "ci", "scopes": ["ingest:write"]},
        headers=signed_in(user_id),
    )
    assert minted.status_code == 201, minted.text
    secret: str = minted.json()["secret"]
    return secret


def _ingest(client: TestClient, secret: str) -> int:
    """Send an empty log batch with an ingest key.

    Args:
        client: The test client.
        secret: The key.

    Returns:
        The response status.
    """
    return client.post("/v1/logs", json={"resourceLogs": []}, headers={"Authorization": f"Bearer {secret}"}).status_code


def _status(org_id: OrgId) -> OrgStatus | None:
    """Read an org's status from the directory.

    Args:
        org_id: The org.

    Returns:
        The status, or None when there is no such org.
    """
    org = asyncio.run(get_org_directory().get_org(org_id))
    return None if org is None else org.status


def test_the_creator_deletes_a_fresh_org_and_its_keys_stop_ingesting(client: TestClient) -> None:
    """The creator needs nothing but their session, and every key of the org is refused afterwards."""
    org_id = _create_org(client, ALICE, "acme")
    secrets = [_create_key(client, ALICE, org_id), _create_key(client, ALICE, org_id)]
    assert [_ingest(client, secret) for secret in secrets] == [200, 200]

    deleted = client.delete(f"/v1/orgs/{org_id}", headers=signed_in(ALICE))

    assert deleted.status_code == 204, deleted.text
    assert deleted.content == b""
    assert [_ingest(client, secret) for secret in secrets] == [401, 401]
    assert _status(org_id) == "deleted"
    assert all(record.is_revoked for record in get_api_key_store().list_for_tenant(org_id))
    assert asyncio.run(get_project_store().list(org_id)).items == []


def test_a_deleted_org_is_gone_from_every_other_route(client: TestClient) -> None:
    """Its former owner gets the 404 of an org that never existed, and cannot take its slug back."""
    org_id = _create_org(client, ALICE, "acme")
    client.delete(f"/v1/orgs/{org_id}", headers=signed_in(ALICE))
    headers = signed_in(ALICE)

    responses = [
        client.get(f"/v1/orgs/{org_id}", headers=headers),
        client.patch(f"/v1/orgs/{org_id}", json={"name": "Back"}, headers=headers),
        client.get(f"/v1/orgs/{org_id}/projects", headers=headers),
        client.post(f"/v1/orgs/{org_id}/projects", json={"name": "new"}, headers=headers),
    ]

    assert [response.status_code for response in responses] == [404] * 4
    assert client.post("/v1/orgs", json={"name": "acme", "slug": "acme"}, headers=headers).status_code == 409


def test_repeating_a_delete_succeeds(client: TestClient) -> None:
    """A retry after success answers the same 204."""
    org_id = _create_org(client, ALICE, "acme")

    statuses = [client.delete(f"/v1/orgs/{org_id}", headers=signed_in(ALICE)).status_code for _ in range(3)]

    assert statuses == [204, 204, 204]


def test_an_interrupted_delete_is_finished_by_a_retry(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """When marking projects fails the keys are already revoked, and the owner's next delete completes."""
    org_id = _create_org(client, ALICE, "acme")
    secret = _create_key(client, ALICE, org_id)

    async def fail(_org_id: str, *, deleted_at: str) -> int:
        """Fail as DynamoDB being unavailable would.

        Args:
            _org_id: The org.
            deleted_at: When the org was deleted.

        Raises:
            ConnectionError: Always.
        """
        raise ConnectionError(deleted_at)

    with monkeypatch.context() as patched:
        patched.setattr(get_project_store(), "mark_all_deleted", fail)
        with pytest.raises(ConnectionError):
            client.delete(f"/v1/orgs/{org_id}", headers=signed_in(ALICE))
    assert _status(org_id) == "deleting"
    assert _ingest(client, secret) == 401

    retried = client.delete(f"/v1/orgs/{org_id}", headers=signed_in(ALICE))

    assert retried.status_code == 204
    assert _status(org_id) == "deleted"


def test_a_delete_that_failed_to_revoke_keys_is_finished_by_a_retry(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The org is already closed when revoking fails, and the owner's next delete revokes its keys."""
    org_id = _create_org(client, ALICE, "acme")
    secret = _create_key(client, ALICE, org_id)

    def fail(tenant_id: str) -> int:
        """Fail as DynamoDB being unavailable would.

        Args:
            tenant_id: The org.

        Raises:
            ConnectionError: Always.
        """
        raise ConnectionError(tenant_id)

    with monkeypatch.context() as patched:
        patched.setattr(get_api_key_store(), "revoke_all_for_tenant", fail)
        with pytest.raises(ConnectionError):
            client.delete(f"/v1/orgs/{org_id}", headers=signed_in(ALICE))
    assert _status(org_id) == "deleting"

    retried = client.delete(f"/v1/orgs/{org_id}", headers=signed_in(ALICE))

    assert retried.status_code == 204
    assert _status(org_id) == "deleted"
    assert _ingest(client, secret) == 401


@pytest.mark.parametrize("new_role", ["admin", None], ids=["demoted", "removed"])
def test_an_owner_who_loses_ownership_after_the_check_deletes_nothing(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, new_role: OrgRole | None
) -> None:
    """Ownership is checked again in the write that closes the org, before any key is revoked."""
    org_id = _create_org(client, ALICE, "acme")
    secret = _create_key(client, ALICE, org_id)
    directory = get_org_directory()
    asyncio.run(directory.set_role(org_id, BOB, "owner"))
    read_membership = directory.get_membership

    async def lose_ownership_after_reading(org: OrgId, user_id: str) -> Membership | None:
        """Read the membership, then take the caller's ownership away before the route acts on it.

        Args:
            org: The org.
            user_id: The caller.

        Returns:
            The membership as it was before the change.
        """
        membership = await read_membership(org, user_id)
        if new_role is None:
            await directory.remove_member(org, user_id)
        else:
            await directory.set_role(org, user_id, new_role)
        return membership

    with monkeypatch.context() as patched:
        patched.setattr(directory, "get_membership", lose_ownership_after_reading)
        response = client.delete(f"/v1/orgs/{org_id}", headers=signed_in(ALICE))

    assert response.status_code == 403, response.text
    assert _status(org_id) == "pending"
    assert _ingest(client, secret) == 200


def test_an_org_deleted_by_a_concurrent_request_answers_success(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A delete that loses the race to another delete still answers 204."""
    org_id = _create_org(client, ALICE, "acme")
    directory = get_org_directory()
    read_membership = directory.get_membership

    async def delete_after_reading(org: OrgId, user_id: str) -> Membership | None:
        """Read the membership, then finish another delete before the route acts on it.

        Args:
            org: The org.
            user_id: The caller.

        Returns:
            The membership.
        """
        membership = await read_membership(org, user_id)
        await directory.set_status(org, "deleted")
        return membership

    monkeypatch.setattr(directory, "get_membership", delete_after_reading)

    assert client.delete(f"/v1/orgs/{org_id}", headers=signed_in(ALICE)).status_code == 204
    assert _status(org_id) == "deleted"


def test_the_owner_of_a_suspended_org_can_delete_it(client: TestClient) -> None:
    """A suspension blocks other writes but never traps an owner in an org."""
    org_id = _create_org(client, ALICE, "acme")
    asyncio.run(get_org_directory().set_status(org_id, "suspended"))

    assert client.delete(f"/v1/orgs/{org_id}", headers=signed_in(ALICE)).status_code == 204
    assert _status(org_id) == "deleted"


@pytest.mark.parametrize("user_id", [BOB, STRANGER])
def test_a_caller_outside_the_org_cannot_reach_it(client: TestClient, user_id: str) -> None:
    """Another org's owner and a user in no org get the unknown org's 404, and nothing changes."""
    org_id = _create_org(client, ALICE, "acme")
    _create_org(client, BOB, "globex")
    secret = _create_key(client, ALICE, org_id)
    headers = signed_in(user_id)

    refused = [
        client.delete(f"/v1/orgs/{org_id}", headers=headers),
        client.patch(f"/v1/orgs/{org_id}", json={"name": "Mine"}, headers=headers),
        client.get(f"/v1/orgs/{org_id}", headers=headers),
        client.delete(f"/v1/orgs/{MISSING_ORG}", headers=headers),
        client.delete("/v1/orgs/not-an-org", headers=headers),
    ]

    assert [response.status_code for response in refused] == [404] * 5
    assert len({(body["message"], body["error_code"]) for body in (r.json() for r in refused)}) == 1
    assert client.get(f"/v1/orgs/{org_id}", headers=signed_in(ALICE)).json()["name"] == "acme"
    assert _ingest(client, secret) == 200


def test_deleting_one_org_leaves_the_others_alone(client: TestClient) -> None:
    """Another org keeps its status, its projects and its keys."""
    doomed = _create_org(client, ALICE, "acme")
    kept = _create_org(client, BOB, "globex")
    secret = _create_key(client, BOB, kept)

    client.delete(f"/v1/orgs/{doomed}", headers=signed_in(ALICE))

    listed = client.get(f"/v1/orgs/{kept}/projects", headers=signed_in(BOB)).json()["items"]
    assert len(listed) == 1
    assert _ingest(client, secret) == 200


@pytest.mark.parametrize("role", ["admin", "member", "billing", "viewer"])
def test_only_an_owner_renames_or_deletes(client: TestClient, role: OrgRole) -> None:
    """Every other role reads the org and gets 403 on both writes."""
    org_id = _create_org(client, ALICE, "acme")
    asyncio.run(get_org_directory().set_role(org_id, ADMIN, role))
    headers = signed_in(ADMIN)

    read = client.get(f"/v1/orgs/{org_id}", headers=headers)
    renamed = client.patch(f"/v1/orgs/{org_id}", json={"name": "Mine"}, headers=headers)
    deleted = client.delete(f"/v1/orgs/{org_id}", headers=headers)

    assert (read.status_code, read.json()["role"]) == (200, role)
    assert (renamed.status_code, deleted.status_code) == (403, 403)
    assert _status(org_id) == "pending"


def test_an_owner_renames_an_org(client: TestClient) -> None:
    """The new name is trimmed, returned and read back; the slug stays."""
    org_id = _create_org(client, ALICE, "acme")

    renamed = client.patch(f"/v1/orgs/{org_id}", json={"name": "  Acme Corp "}, headers=signed_in(ALICE))
    read = client.get(f"/v1/orgs/{org_id}", headers=signed_in(ALICE))

    assert renamed.status_code == 200, renamed.text
    assert (renamed.json()["name"], renamed.json()["slug"]) == ("Acme Corp", "acme")
    assert read.json() == renamed.json()


@pytest.mark.parametrize("body", [{}, {"name": "  "}, {"name": "x" * 101}, {"name": "Acme", "slug": "other"}])
def test_a_malformed_rename_is_refused(client: TestClient, body: dict[str, str]) -> None:
    """A missing, blank or overlong name, or an attempt to change the slug, answers 422."""
    org_id = _create_org(client, ALICE, "acme")

    assert client.patch(f"/v1/orgs/{org_id}", json=body, headers=signed_in(ALICE)).status_code == 422


@pytest.mark.parametrize("character", REFUSED_CHARACTERS, ids=lambda character: f"U+{ord(character):04X}")
def test_a_name_with_a_refused_character_is_refused(client: TestClient, character: str) -> None:
    """Neither creating nor renaming an org accepts a control, bidi control or separator inside its name."""
    org_id = _create_org(client, ALICE, "acme")
    name = f"Ac{character}me"

    created = client.post("/v1/orgs", json={"name": name, "slug": "other"}, headers=signed_in(ALICE))
    renamed = client.patch(f"/v1/orgs/{org_id}", json={"name": name}, headers=signed_in(ALICE))

    assert (created.status_code, renamed.status_code) == (422, 422)
    for response in (created, renamed):
        body = response.json()
        assert body["error_code"] == "VALIDATION_ERROR"
        assert [detail["field"] for detail in body["details"]] == ["name"]


@pytest.mark.parametrize(
    "name",
    ["Café 東京", "شركة النور", "חברת אור", "Acme شركة 42", "Acme 🚀", "Acme \U0001f469\u200d\U0001f4bb"],
    ids=["accents-and-cjk", "arabic", "hebrew", "mixed-direction", "emoji", "joined-emoji"],
)
def test_a_name_in_any_script_is_accepted(client: TestClient, name: str) -> None:
    """Creating and renaming an org accept accents, right-to-left scripts and joined emoji unchanged."""
    org_id = _create_org(client, ALICE, "acme")

    created = client.post("/v1/orgs", json={"name": name, "slug": "other"}, headers=signed_in(ALICE))
    renamed = client.patch(f"/v1/orgs/{org_id}", json={"name": name}, headers=signed_in(ALICE))

    assert (created.status_code, created.json()["name"]) == (201, name)
    assert (renamed.status_code, renamed.json()["name"]) == (200, name)


def test_an_unverified_request_or_an_ingest_key_cannot_delete(client: TestClient) -> None:
    """Without verified claims there is no caller, even with one of the org's own keys."""
    org_id = _create_org(client, ALICE, "acme")
    secret = _create_key(client, ALICE, org_id)

    bare = client.delete(f"/v1/orgs/{org_id}")
    keyed = client.delete(f"/v1/orgs/{org_id}", headers={"Authorization": f"Bearer {secret}"})

    assert (bare.status_code, keyed.status_code) == (401, 401)
    assert _status(org_id) == "pending"


def test_a_credential_bound_to_another_org_cannot_delete(client: TestClient) -> None:
    """An owner's credential bound to one org does not reach another org they own."""
    org_id = _create_org(client, ALICE, "acme")
    other = _create_org(client, ALICE, "globex")

    response = client.delete(f"/v1/orgs/{org_id}", headers=signed_in(ALICE, tenant_id=str(other)))

    assert response.status_code == 404
    assert _status(org_id) == "pending"
