"""An org's usage route: metered bytes by day, the plan's limits, the throttle and who may read it."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Final

import pytest
from fastapi.testclient import TestClient
from webbpulse.billing.metering import DynamoUsageCounter, UsageBatch

from app.db import repository, usage_repository
from app.domains.billing.meters import INGEST_METER, SPANWAKE_METERS
from app.domains.billing.org_usage import get_now, get_usage_source
from app.domains.billing.signal_usage import DynamoSignalUsage, SignalCount, UsageSignal
from app.domains.billing.usage import IngestUsageSource
from app.domains.projects.dependencies import (
    ORG_DIRECTORY_TABLE_SPEC,
    ORG_MEMBERS_TABLE_SPEC,
    get_org_directory,
    get_project_store,
)
from app.domains.projects.memory import InMemoryProjectStore
from app.domains.projects.models import OrgLimits
from app.settings import get_settings
from app.wiring import DOMAINS, build_app
from tests.domains.projects.test_orgs import signed_in

if TYPE_CHECKING:
    from collections.abc import Iterator

    from mypy_boto3_dynamodb.service_resource import DynamoDBServiceResource, Table
    from webbpulse.tenancy import OrgId, OrgRole

NOW: Final = datetime(2026, 12, 9, 12, 5, tzinfo=UTC)
"""The time every request is made at."""

GIGABYTE: Final = 1_000_000_000
"""Bytes in one billed gigabyte."""

DEFAULT_DAILY_QUOTA: Final = 10 * GIGABYTE
"""The daily quota of an org without its own limits."""

OWNER: Final = "user-owner"
"""The owner of the org under test."""

OTHER_OWNER: Final = "user-other"
"""The owner of another org."""


@pytest.fixture
def counter(table: Table) -> DynamoUsageCounter:
    """Provide the counters ingest writes, over the mocked usage table.

    Args:
        table: The mocked main table, created beside the usage table.

    Returns:
        The counter.
    """
    _ = table
    return DynamoUsageCounter(usage_repository(get_settings()), SPANWAKE_METERS, clock=lambda: NOW)


@pytest.fixture
def projects() -> InMemoryProjectStore:
    """Provide the store holding each org's own limits.

    Returns:
        An empty store.
    """
    return InMemoryProjectStore()


@pytest.fixture
def usage_client(
    counter: DynamoUsageCounter, projects: InMemoryProjectStore, dynamodb_resource: DynamoDBServiceResource
) -> Iterator[TestClient]:
    """Serve the billing domain at a fixed time, resolving callers through the real org directory.

    Args:
        counter: The counters.
        projects: The project store.
        dynamodb_resource: The mocked DynamoDB service resource.

    Yields:
        A test client.
    """
    prefix = get_settings().dynamodb_table_prefix
    for spec in (ORG_DIRECTORY_TABLE_SPEC, ORG_MEMBERS_TABLE_SPEC):
        dynamodb_resource.create_table(**spec.create_table_request(prefix)).wait_until_exists()
    get_org_directory.cache_clear()
    app = build_app([DOMAINS["billing"]])
    app.dependency_overrides[get_usage_source] = lambda: IngestUsageSource(counter)
    app.dependency_overrides[get_project_store] = lambda: projects
    app.dependency_overrides[get_now] = lambda: NOW
    with TestClient(app) as client:
        yield client
    get_org_directory.cache_clear()


def _org(owner: str, slug: str) -> OrgId:
    """Create an org in the directory.

    Args:
        owner: Its owner.
        slug: Its slug and name.

    Returns:
        The org id.
    """
    return asyncio.run(get_org_directory().create_org(slug=slug, name=slug, owner_user_id=owner)).org_id


def _count(counter: DynamoUsageCounter, org_id: OrgId, size: int, *, at: datetime, scope: str | None = None) -> None:
    """Meter one ingested batch.

    Args:
        counter: The counters.
        org_id: The org.
        size: The batch's bytes.
        at: When it was ingested.
        scope: The project scope, or None for the org's own count.
    """
    batch = UsageBatch(
        org_id=org_id,
        meter=INGEST_METER.name,
        batch_id="batch",
        value=size,
        event_count=1,
        window_start=at,
        scope=scope,
    )
    asyncio.run(counter.add(batch))


def test_usage_matches_the_metered_bytes_day_by_day(usage_client: TestClient, counter: DynamoUsageCounter) -> None:
    """Both months total only the org's own bytes, and every day that has begun is listed."""
    org_id = _org(OWNER, "acme")
    other = _org(OTHER_OWNER, "globex")
    _count(counter, org_id, 7, at=datetime(2026, 10, 31, 23, tzinfo=UTC))
    _count(counter, org_id, 1, at=datetime(2026, 11, 30, 23, tzinfo=UTC))
    _count(counter, org_id, 10, at=datetime(2026, 12, 1, tzinfo=UTC))
    _count(counter, org_id, 100, at=NOW - timedelta(hours=1))
    _count(counter, org_id, 1_000, at=NOW)
    _count(counter, org_id, 1_000, at=NOW, scope="01A")
    _count(counter, other, 50_000, at=NOW)

    response = usage_client.get(f"/v1/orgs/{org_id}/usage", headers=signed_in(OWNER))

    assert response.status_code == 200, response.text
    body = response.json()
    current, previous = body["current"], body["previous"]
    assert (current["start"], current["end"]) == ("2026-12-01T00:00:00Z", "2027-01-01T00:00:00Z")
    assert (previous["start"], previous["end"]) == ("2026-11-01T00:00:00Z", "2026-12-01T00:00:00Z")
    assert (current["ingested_bytes"], previous["ingested_bytes"]) == (1_110, 1)
    assert [day["ingested_bytes"] for day in current["days"]] == [10, 0, 0, 0, 0, 0, 0, 0, 1_100]
    assert current["days"][-1]["date"] == "2026-12-09"
    assert len(previous["days"]) == 30
    assert (previous["days"][-1]["date"], previous["days"][-1]["ingested_bytes"]) == ("2026-11-30", 1)


def _split(org_id: OrgId, counts: dict[UsageSignal, SignalCount], *, at: datetime) -> None:
    """Count one stored batch by signal.

    Args:
        org_id: The org.
        counts: The batch's count by signal.
        at: When it was counted.
    """
    asyncio.run(DynamoSignalUsage(repository(get_settings())).record(org_id, counts, at=at))


def test_each_day_and_month_splits_the_orgs_own_bytes_and_events(
    usage_client: TestClient, counter: DynamoUsageCounter
) -> None:
    """Batches add up by signal within their day and month, and another org's never appear."""
    org_id, other = _org(OWNER, "acme"), _org(OTHER_OWNER, "globex")
    first = datetime(2026, 12, 1, tzinfo=UTC)
    _count(counter, org_id, 10, at=first)
    _split(org_id, {"spans": SignalCount(ingested_bytes=10, events=1)}, at=first)
    _count(counter, org_id, 100, at=NOW)
    _split(org_id, {"logs": SignalCount(ingested_bytes=30, events=2)}, at=NOW)
    _split(
        org_id,
        {"logs": SignalCount(ingested_bytes=20, events=1), "errors": SignalCount(ingested_bytes=50, events=4)},
        at=NOW,
    )
    _split(other, {"logs": SignalCount(ingested_bytes=9_000, events=900)}, at=NOW)

    body = usage_client.get(f"/v1/orgs/{org_id}/usage", headers=signed_in(OWNER)).json()

    nothing = {"ingested_bytes": 0, "events": 0}
    logs, errors = {"ingested_bytes": 50, "events": 3}, {"ingested_bytes": 50, "events": 4}
    spans = {"ingested_bytes": 10, "events": 1}
    current = body["current"]
    assert current["days"][0]["signals"] == {"logs": nothing, "spans": spans, "errors": nothing}
    assert current["days"][1]["signals"] == {"logs": nothing, "spans": nothing, "errors": nothing}
    assert current["days"][-1]["signals"] == {"logs": logs, "spans": nothing, "errors": errors}
    assert current["signals"] == {"logs": logs, "spans": spans, "errors": errors}


def test_bytes_ingested_before_the_split_was_counted_have_no_split(
    usage_client: TestClient, counter: DynamoUsageCounter
) -> None:
    """A day and a month with billed bytes and no counts by signal report null, not zero."""
    org_id = _org(OWNER, "acme")
    yesterday = NOW - timedelta(days=1)
    _count(counter, org_id, 5, at=datetime(2026, 11, 30, 23, tzinfo=UTC))
    _count(counter, org_id, 70, at=yesterday)
    _count(counter, org_id, 30, at=NOW)
    _split(org_id, {"logs": SignalCount(ingested_bytes=30, events=1)}, at=NOW)

    body = usage_client.get(f"/v1/orgs/{org_id}/usage", headers=signed_in(OWNER)).json()

    current, previous = body["current"], body["previous"]
    assert (previous["signals"], previous["days"][-1]["signals"]) == (None, None)
    assert current["days"][-2]["signals"] is None
    assert current["days"][-1]["signals"]["logs"] == {"ingested_bytes": 30, "events": 1}
    assert (current["ingested_bytes"], current["signals"]["logs"]["ingested_bytes"]) == (100, 30)


def test_an_org_that_ingested_nothing_reads_zero_under_the_plans_limits(usage_client: TestClient) -> None:
    """A new org gets the base plan's allowance, quota and retention, and is not throttled."""
    org_id = _org(OWNER, "acme")

    body = usage_client.get(f"/v1/orgs/{org_id}/usage", headers=signed_in(OWNER)).json()

    assert (body["org_id"], body["as_of"]) == (org_id, "2026-12-09T12:05:00Z")
    assert (body["current"]["ingested_bytes"], body["previous"]["ingested_bytes"]) == (0, 0)
    assert body["included_ingest_bytes"] == 50 * GIGABYTE
    assert (body["daily_quota_bytes"], body["retention_days"]) == (DEFAULT_DAILY_QUOTA, 30)
    assert (body["is_ingest_throttled"], body["throttled_until"]) == (False, None)


@pytest.mark.parametrize(("today", "throttled"), [(499, False), (500, True), (501, True)])
def test_the_throttle_follows_todays_quota(
    usage_client: TestClient,
    counter: DynamoUsageCounter,
    projects: InMemoryProjectStore,
    today: int,
    throttled: bool,  # noqa: FBT001
) -> None:
    """An org's own limits apply, yesterday's bytes do not count, and it lifts at UTC midnight."""
    org_id = _org(OWNER, "acme")
    projects.limits[org_id] = OrgLimits(retention_days=90, daily_quota_bytes=500)
    _count(counter, org_id, 10_000, at=NOW - timedelta(days=1))
    _count(counter, org_id, today, at=NOW)

    body = usage_client.get(f"/v1/orgs/{org_id}/usage", headers=signed_in(OWNER)).json()

    assert (body["daily_quota_bytes"], body["retention_days"]) == (500, 90)
    assert body["is_ingest_throttled"] is throttled
    assert body["throttled_until"] == ("2026-12-10T00:00:00Z" if throttled else None)


@pytest.mark.parametrize("role", ["admin", "billing", "member", "viewer"])
def test_every_member_reads_usage(usage_client: TestClient, role: OrgRole) -> None:
    """No role is left out, since usage carries no payment detail."""
    org_id = _org(OWNER, "acme")
    asyncio.run(get_org_directory().set_role(org_id, "user-member", role))

    assert usage_client.get(f"/v1/orgs/{org_id}/usage", headers=signed_in("user-member")).status_code == 200


def test_a_caller_outside_the_org_cannot_read_its_usage(usage_client: TestClient) -> None:
    """Another org's owner, a user in no org and a credential bound elsewhere all get a 404."""
    org_id = _org(OWNER, "acme")
    other = _org(OTHER_OWNER, "globex")
    callers = [
        signed_in(OTHER_OWNER),
        signed_in("user-stranger"),
        signed_in(OWNER, tenant_id=str(other)),
    ]

    responses = [usage_client.get(f"/v1/orgs/{org_id}/usage", headers=headers) for headers in callers]

    assert [response.status_code for response in responses] == [404, 404, 404]
    assert not any("ingested_bytes" in response.text for response in responses)


@pytest.mark.parametrize("headers", [{}, {"Authorization": "Bearer forged"}], ids=["no-credential", "forged-bearer"])
def test_an_unverified_request_is_refused(usage_client: TestClient, headers: dict[str, str]) -> None:
    """Without verified claims there is no caller, whatever bearer token is presented."""
    response = usage_client.get(f"/v1/orgs/{_org(OWNER, 'acme')}/usage", headers=headers)

    assert response.status_code == 401
    assert "ingested_bytes" not in response.text
