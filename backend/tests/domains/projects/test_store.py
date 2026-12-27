"""The DynamoDB project store and usage ledger on the main table."""

from __future__ import annotations

import asyncio
from datetime import date
from typing import TYPE_CHECKING

import pytest
from webbpulse.dynamodb import InvalidStartKey

from app.db import repository
from app.domains.projects.memory import InMemoryProjectStore
from app.domains.projects.models import DailyUsage, OrgLimits, Project
from app.domains.projects.store import DynamoProjectStore, DynamoUsageLedger
from app.settings import get_settings

if TYPE_CHECKING:
    from mypy_boto3_dynamodb.service_resource import Table

    from app.domains.projects.ports import ProjectStore

DAY = date(2026, 12, 9)


def test_org_limits_are_read_when_set_and_ignored_for_an_unknown_tier(table: Table) -> None:
    """An org's limits item overrides the plan; one naming no known tier is ignored."""
    store = DynamoProjectStore(repository(get_settings()))
    table.put_item(Item={"PK": "ORG#01A", "SK": "LIMITS", "retention_days": 90, "daily_quota_bytes": 5_000})
    table.put_item(Item={"PK": "ORG#01B", "SK": "LIMITS", "retention_days": 45, "daily_quota_bytes": 5_000})

    assert asyncio.run(store.org_limits("01A")) == OrgLimits(retention_days=90, daily_quota_bytes=5_000)
    assert asyncio.run(store.org_limits("01B")) is None
    assert asyncio.run(store.org_limits("01C")) is None


def test_usage_adds_up_per_org_and_per_project_and_expires(table: Table) -> None:
    """Counters start at zero, add per project and per org, and carry a TTL."""
    ledger = DynamoUsageLedger(repository(get_settings()))
    assert asyncio.run(ledger.usage("01A", "01P", DAY)) == DailyUsage(org_bytes=0, project_bytes=0)

    asyncio.run(ledger.add("01A", "01P", DAY, 100))
    asyncio.run(ledger.add("01A", "01P", DAY, 50))
    asyncio.run(ledger.add("01A", "01Q", DAY, 25))
    asyncio.run(ledger.add("01A", "01Q", DAY, 0))

    assert asyncio.run(ledger.usage("01A", "01P", DAY)) == DailyUsage(org_bytes=175, project_bytes=150)
    assert asyncio.run(ledger.usage("01A", "01Q", DAY)) == DailyUsage(org_bytes=175, project_bytes=25)
    assert all("expires_at" in item for item in table.scan()["Items"])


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
