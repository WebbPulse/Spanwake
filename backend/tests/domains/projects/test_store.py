"""The DynamoDB project store and usage ledger on the main table."""

from __future__ import annotations

import asyncio
from datetime import date
from typing import TYPE_CHECKING

from app.db import repository
from app.domains.projects.models import DailyUsage, OrgLimits
from app.domains.projects.store import DynamoProjectStore, DynamoUsageLedger
from app.settings import get_settings

if TYPE_CHECKING:
    from mypy_boto3_dynamodb.service_resource import Table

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
