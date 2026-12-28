"""The bytes billing reads for a tenant, summed from the shared hourly usage counters."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import pytest
from webbpulse.billing.metering import DynamoUsageCounter, UsageBatch
from webbpulse.tenancy import parse_org_id

from app.db import usage_repository
from app.domains.billing.meters import INGEST_METER, SPANWAKE_METERS
from app.domains.billing.usage import IngestUsageSource
from app.settings import get_settings

if TYPE_CHECKING:
    from mypy_boto3_dynamodb.service_resource import Table

NOW = datetime(2026, 12, 9, 12, 5, tzinfo=UTC)
MONTH_START = datetime(2026, 12, 1, tzinfo=UTC)
ORG_ID = "01JF00000000000000000000AA"
OTHER_ORG_ID = "01JF00000000000000000000BB"


@pytest.fixture
def source(table: Table) -> IngestUsageSource:
    """Provide a source over counters in two months, two orgs and one project scope.

    Args:
        table: The mocked main table, created beside the usage table.

    Returns:
        The source.
    """
    del table
    counter = DynamoUsageCounter(usage_repository(get_settings()), SPANWAKE_METERS, clock=lambda: NOW)
    counted: list[tuple[str, datetime, int, str | None]] = [
        (ORG_ID, MONTH_START - timedelta(hours=1), 1, None),
        (ORG_ID, MONTH_START, 10, None),
        (ORG_ID, NOW - timedelta(hours=1), 100, None),
        (ORG_ID, NOW, 1_000, None),
        (ORG_ID, NOW, 1_000, "01A"),
        (OTHER_ORG_ID, NOW, 10_000, None),
    ]
    for org_id, window, size, scope in counted:
        batch = UsageBatch(
            org_id=parse_org_id(org_id),
            meter=INGEST_METER.name,
            batch_id="batch",
            value=size,
            event_count=1,
            window_start=window,
            scope=scope,
        )
        asyncio.run(counter.add(batch))
    return IngestUsageSource(counter)


def test_month_to_date_counts_only_the_tenants_own_month(source: IngestUsageSource) -> None:
    """Last month, other tenants and the project copies of the same bytes are left out."""
    assert asyncio.run(source.month_bytes(ORG_ID, at=NOW)) == 1_110


def test_a_range_sums_its_hours_up_to_an_exclusive_end(source: IngestUsageSource) -> None:
    """A range may cross months, and the hour starting at its end is not in it."""
    hour = NOW.replace(minute=0)

    total = asyncio.run(source.ingested_bytes(ORG_ID, start=MONTH_START - timedelta(hours=1), end=hour))

    assert total == 111


def test_a_tenant_that_ingested_nothing_has_zero_bytes(source: IngestUsageSource) -> None:
    """No counters read as zero, not as an error."""
    assert asyncio.run(source.month_bytes("01JF00000000000000000000CC", at=NOW)) == 0
