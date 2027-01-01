"""The sweeper finishing org deletions that stopped part way, over the API that starts them."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Final

import pytest

from app.domains.projects.dependencies import (
    ORG_DIRECTORY_TABLE_SPEC,
    get_api_key_store,
    get_org_closure,
    get_org_deletion,
    get_org_directory,
    get_project_store,
)
from app.domains.projects.org_deletion import SWEEP_AGE
from app.org_deletion_lambda import SweepIncompleteError, handler
from app.settings import get_settings
from tests.domains.projects.test_org_lifecycle import ALICE, BOB, _create_key, _create_org, _ingest, _status, client
from tests.domains.projects.test_orgs import signed_in

if TYPE_CHECKING:
    from fastapi.testclient import TestClient
    from mypy_boto3_dynamodb.service_resource import DynamoDBServiceResource, Table
    from webbpulse.tenancy import OrgId, OrgStatus

__all__ = ["client"]

EMPTY: Final = {"finished": 0, "waiting": 0, "failed": 0}
"""The summary of a sweep with nothing to do."""


@pytest.fixture
def directory_table(client: TestClient, dynamodb_resource: DynamoDBServiceResource) -> Table:
    """Return the org directory table the client's fixture created.

    Args:
        client: The test client.
        dynamodb_resource: The mocked DynamoDB service resource.

    Returns:
        The table.
    """
    _ = client
    return dynamodb_resource.Table(ORG_DIRECTORY_TABLE_SPEC.table_name(get_settings().dynamodb_table_prefix))


def _interrupt_delete(client: TestClient, user_id: str, org_id: OrgId, *, failing: str) -> None:
    """Delete an org while one step after closing it fails.

    Args:
        client: The test client.
        user_id: The org's owner.
        org_id: The org.
        failing: The step that fails: `keys`, `projects` or `complete`.
    """
    targets: dict[str, tuple[object, str]] = {
        "keys": (get_api_key_store(), "revoke_all_for_tenant"),
        "projects": (get_project_store(), "mark_all_deleted"),
        "complete": (get_org_closure(), "complete"),
    }

    def fail(*_args: object, **_kwargs: object) -> None:
        """Fail as DynamoDB being unavailable would.

        Args:
            _args: Ignored.
            _kwargs: Ignored.

        Raises:
            ConnectionError: Always.
        """
        raise ConnectionError(failing)

    with pytest.MonkeyPatch.context() as patched:
        target, name = targets[failing]
        patched.setattr(target, name, fail)
        with pytest.raises(ConnectionError):
            client.delete(f"/v1/orgs/{org_id}", headers=signed_in(user_id))
    assert _status(org_id) == "deleting"


def _age_marker(table: Table, org_id: str, age: timedelta = SWEEP_AGE) -> None:
    """Record that an org's deletion started some time ago.

    Args:
        table: The org directory table.
        org_id: The org.
        age: How long ago.
    """
    started_at = (datetime.now(UTC) - age).isoformat()
    table.put_item(Item={"pk": "DELETING", "sk": f"ORG#{org_id}", "started_at": started_at})


def _marker(table: Table, org_id: str) -> object:
    """Read when an org's unfinished deletion started.

    Args:
        table: The org directory table.
        org_id: The org.

    Returns:
        The stored time, or None when the org has no marker.
    """
    return table.get_item(Key={"pk": "DELETING", "sk": f"ORG#{org_id}"}).get("Item", {}).get("started_at")


@pytest.mark.parametrize("failing", ["keys", "projects", "complete"])
def test_a_delete_that_stopped_part_way_is_finished_without_its_owner(
    client: TestClient, directory_table: Table, failing: str
) -> None:
    """Whichever step failed, a sweep revokes the keys, marks the projects and deletes the org."""
    org_id = _create_org(client, ALICE, "acme")
    secret = _create_key(client, ALICE, org_id)
    _interrupt_delete(client, ALICE, org_id, failing=failing)
    _age_marker(directory_table, org_id)

    assert handler({}, None) == {**EMPTY, "finished": 1}

    assert _status(org_id) == "deleted"
    assert _ingest(client, secret) == 401
    assert asyncio.run(get_project_store().list(org_id)).items == []
    assert _marker(directory_table, org_id) is None
    assert handler({}, None) == EMPTY


def test_a_completed_delete_leaves_nothing_to_sweep(client: TestClient, directory_table: Table) -> None:
    """The request that finishes its own delete removes the marker with it."""
    org_id = _create_org(client, ALICE, "acme")

    client.delete(f"/v1/orgs/{org_id}", headers=signed_in(ALICE))

    assert _marker(directory_table, org_id) is None
    assert handler({}, None) == EMPTY


def test_a_recent_delete_is_left_to_its_request(client: TestClient, directory_table: Table) -> None:
    """A delete that may still be running is not taken over."""
    org_id = _create_org(client, ALICE, "acme")
    _interrupt_delete(client, ALICE, org_id, failing="projects")

    assert handler({}, None) == {**EMPTY, "waiting": 1}

    assert _status(org_id) == "deleting"
    assert _marker(directory_table, org_id) is not None


def test_repeating_an_interrupted_delete_keeps_when_it_started(client: TestClient, directory_table: Table) -> None:
    """An owner who keeps retrying a failing delete does not keep postponing the sweep."""
    org_id = _create_org(client, ALICE, "acme")
    _interrupt_delete(client, ALICE, org_id, failing="projects")
    _age_marker(directory_table, org_id, timedelta(hours=1))
    started_at = _marker(directory_table, org_id)

    _interrupt_delete(client, ALICE, org_id, failing="projects")

    assert _marker(directory_table, org_id) == started_at


def test_a_refused_delete_leaves_no_marker(client: TestClient, directory_table: Table) -> None:
    """The marker is written only when the org closes."""
    org_id = _create_org(client, ALICE, "acme")
    asyncio.run(get_org_directory().set_role(org_id, BOB, "admin"))

    assert client.delete(f"/v1/orgs/{org_id}", headers=signed_in(BOB)).status_code == 403

    assert _marker(directory_table, org_id) is None


def test_live_orgs_are_never_swept(client: TestClient) -> None:
    """An org nobody deleted keeps its keys and status, even when the event names it."""
    org_id = _create_org(client, ALICE, "acme")
    secret = _create_key(client, ALICE, org_id)
    asyncio.run(get_org_directory().set_status(org_id, "active"))

    assert handler({"org_id": org_id}, None) == EMPTY

    assert _status(org_id) == "active"
    assert _ingest(client, secret) == 200


@pytest.mark.parametrize("status", ["pending", "active", "suspended"])
def test_a_marker_on_an_org_that_is_not_deleting_changes_nothing(
    client: TestClient, directory_table: Table, status: OrgStatus
) -> None:
    """The org's own status decides: a stray marker is reported, and no key is revoked."""
    org_id = _create_org(client, ALICE, "acme")
    _create_key(client, ALICE, org_id)
    asyncio.run(get_org_directory().set_status(org_id, status))
    _age_marker(directory_table, org_id)

    with pytest.raises(SweepIncompleteError):
        handler({}, None)

    assert _status(org_id) == status
    assert not any(record.is_revoked for record in get_api_key_store().list_for_tenant(org_id))
    assert len(asyncio.run(get_project_store().list(org_id)).items) == 1


def test_an_org_that_leaves_deleting_during_the_sweep_is_not_deleted(
    client: TestClient, directory_table: Table, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The final write requires the org to still be deleting."""
    org_id = _create_org(client, ALICE, "acme")
    _interrupt_delete(client, ALICE, org_id, failing="projects")
    _age_marker(directory_table, org_id)
    mark_all_deleted = get_project_store().mark_all_deleted

    async def reopen(org: OrgId, *, deleted_at: str) -> int:
        """Mark the projects, then move the org to another status before the sweep's last write.

        Args:
            org: The org.
            deleted_at: When the org was deleted.

        Returns:
            How many projects were marked.
        """
        marked = await mark_all_deleted(org, deleted_at=deleted_at)
        await get_org_directory().set_status(org, "active")
        return marked

    monkeypatch.setattr(get_project_store(), "mark_all_deleted", reopen)

    assert asyncio.run(get_org_deletion().sweep(datetime.now(UTC))) == {**EMPTY, "failed": 1}

    assert _status(org_id) == "active"


def test_an_org_deleted_during_the_sweep_counts_as_finished(
    client: TestClient, directory_table: Table, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Losing the race to the owner's retry is not a failure, and the marker still goes."""
    org_id = _create_org(client, ALICE, "acme")
    _interrupt_delete(client, ALICE, org_id, failing="projects")
    _age_marker(directory_table, org_id)
    mark_all_deleted = get_project_store().mark_all_deleted

    async def finish_first(org: OrgId, *, deleted_at: str) -> int:
        """Mark the projects, then finish the delete before the sweep's last write.

        Args:
            org: The org.
            deleted_at: When the org was deleted.

        Returns:
            How many projects were marked.
        """
        marked = await mark_all_deleted(org, deleted_at=deleted_at)
        await get_org_directory().set_status(org, "deleted")
        return marked

    monkeypatch.setattr(get_project_store(), "mark_all_deleted", finish_first)

    assert handler({}, None) == {**EMPTY, "finished": 1}

    assert _status(org_id) == "deleted"
    assert _marker(directory_table, org_id) is None


def test_a_failure_on_one_org_does_not_stop_the_others(
    client: TestClient, directory_table: Table, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The orgs around a failing one are finished, the run fails, and the next one finishes the rest."""
    org_ids = sorted(_create_org(client, ALICE, slug) for slug in ("acme", "globex", "initech"))
    for org_id in org_ids:
        _interrupt_delete(client, ALICE, org_id, failing="projects")
        _age_marker(directory_table, org_id)
    stuck = org_ids[1]
    mark_all_deleted = get_project_store().mark_all_deleted

    async def fail_for_one(org: OrgId, *, deleted_at: str) -> int:
        """Fail for the middle org only.

        Args:
            org: The org.
            deleted_at: When the org was deleted.

        Returns:
            How many projects were marked.

        Raises:
            ConnectionError: For the middle org.
        """
        if org == stuck:
            raise ConnectionError(org)
        return await mark_all_deleted(org, deleted_at=deleted_at)

    with monkeypatch.context() as patched:
        patched.setattr(get_project_store(), "mark_all_deleted", fail_for_one)
        with pytest.raises(SweepIncompleteError):
            handler({}, None)

    assert [_status(org_id) for org_id in org_ids] == ["deleted", "deleting", "deleted"]
    assert handler({}, None) == {**EMPTY, "finished": 1}
    assert _status(stuck) == "deleted"


def test_a_malformed_marker_does_not_stop_the_others(client: TestClient, directory_table: Table) -> None:
    """A marker with no valid org id or time is reported, and the real one is still finished."""
    org_id = _create_org(client, ALICE, "acme")
    _interrupt_delete(client, ALICE, org_id, failing="projects")
    _age_marker(directory_table, org_id)
    _age_marker(directory_table, "!not-an-org")
    directory_table.put_item(Item={"pk": "DELETING", "sk": "ORG#!no-time"})

    assert asyncio.run(get_org_deletion().sweep(datetime.now(UTC))) == {**EMPTY, "finished": 1, "failed": 2}

    assert _status(org_id) == "deleted"
