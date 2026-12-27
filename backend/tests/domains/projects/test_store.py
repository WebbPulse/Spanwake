"""The DynamoDB project store on the main table."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

import pytest
from webbpulse.dynamodb import InvalidStartKey

from app.db import repository
from app.domains.projects.memory import InMemoryProjectStore
from app.domains.projects.models import OrgLimits, Project
from app.domains.projects.store import DynamoProjectStore
from app.settings import get_settings

if TYPE_CHECKING:
    from mypy_boto3_dynamodb.service_resource import Table

    from app.domains.projects.ports import ProjectStore


def test_org_limits_are_read_when_set_and_ignored_for_an_unknown_tier(table: Table) -> None:
    """An org's limits item overrides the plan; one naming no known tier is ignored."""
    store = DynamoProjectStore(repository(get_settings()))
    table.put_item(Item={"PK": "ORG#01A", "SK": "LIMITS", "retention_days": 90, "daily_quota_bytes": 5_000})
    table.put_item(Item={"PK": "ORG#01B", "SK": "LIMITS", "retention_days": 45, "daily_quota_bytes": 5_000})

    assert asyncio.run(store.org_limits("01A")) == OrgLimits(retention_days=90, daily_quota_bytes=5_000)
    assert asyncio.run(store.org_limits("01B")) is None
    assert asyncio.run(store.org_limits("01C")) is None


def _project(org_id: str, project_id: str) -> Project:
    """Build a project of an org.

    Args:
        org_id: The org.
        project_id: The project's id.

    Returns:
        The project.
    """
    return Project(
        org_id=org_id,
        project_id=project_id,
        sentry_project_id=1,
        name=project_id,
        created_at="2026-12-17T00:00:00+00:00",
        created_by="user-1",
        daily_quota_bytes=None,
    )


def _stores() -> list[ProjectStore]:
    """Build the DynamoDB store and the in-memory one, which must page alike.

    Returns:
        Both stores.
    """
    return [DynamoProjectStore(repository(get_settings())), InMemoryProjectStore()]


@pytest.mark.usefixtures("table")
@pytest.mark.parametrize("index", [0, 1], ids=["dynamodb", "memory"])
def test_projects_are_read_one_page_at_a_time(index: int) -> None:
    """A list reads one page, oldest first, and only the cursor leads to the next one."""
    store = _stores()[index]
    for project_id in ("01C", "01A", "01B"):
        asyncio.run(store.create(_project("01X", project_id)))
    asyncio.run(store.create(_project("01Y", "01D")))

    first = asyncio.run(store.list("01X", limit=2))
    assert [project.project_id for project in first.items] == ["01A", "01B"]
    assert first.next_cursor is not None

    rest = asyncio.run(store.list("01X", cursor=first.next_cursor, limit=2))
    assert [project.project_id for project in rest.items] == ["01C"]
    assert rest.next_cursor is None


@pytest.mark.usefixtures("table")
@pytest.mark.parametrize("index", [0, 1], ids=["dynamodb", "memory"])
def test_a_project_cursor_is_refused_under_another_org(index: int) -> None:
    """A cursor issued for one org's list cannot resume another org's."""
    store = _stores()[index]
    for project_id in ("01A", "01B"):
        asyncio.run(store.create(_project("01X", project_id)))
    cursor = asyncio.run(store.list("01X", limit=1)).next_cursor

    with pytest.raises(InvalidStartKey):
        asyncio.run(store.list("01Y", cursor=cursor))


@pytest.mark.usefixtures("table")
@pytest.mark.parametrize("index", [0, 1], ids=["dynamodb", "memory"])
def test_marking_an_orgs_projects_deleted_hides_only_that_orgs_projects(index: int) -> None:
    """Marked projects are no longer read or listed, another org's are untouched, and a repeat marks none."""
    store = _stores()[index]
    for org_id, project_id in (("01X", "01A"), ("01X", "01B"), ("01Y", "01C")):
        asyncio.run(store.create(_project(org_id, project_id)))

    first = asyncio.run(store.mark_all_deleted("01X", deleted_at="2026-12-27T00:00:00+00:00"))
    second = asyncio.run(store.mark_all_deleted("01X", deleted_at="2026-12-28T00:00:00+00:00"))

    assert (first, second) == (2, 0)
    assert asyncio.run(store.get("01X", "01A")) is None
    assert asyncio.run(store.list("01X")).items == []
    assert asyncio.run(store.get("01Y", "01C")) is not None


def test_a_deleted_project_stays_stored(table: Table) -> None:
    """Deleting marks the item with when it happened and erases nothing."""
    store = DynamoProjectStore(repository(get_settings()))
    asyncio.run(store.create(_project("01X", "01A")))

    asyncio.run(store.mark_all_deleted("01X", deleted_at="2026-12-27T00:00:00+00:00"))

    item = table.get_item(Key={"PK": "ORG#01X", "SK": "PROJECT#01A"}).get("Item")
    assert item is not None
    assert (item["name"], item["deleted_at"]) == ("01A", "2026-12-27T00:00:00+00:00")
