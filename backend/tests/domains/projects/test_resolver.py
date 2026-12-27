"""The ingest key resolver: project keys, DSN keys, revocation and the daily quotas."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import UTC, datetime
from typing import TYPE_CHECKING

import pytest
from webbpulse.billing.metering import UsageBatch
from webbpulse.identity.api_keys import InMemoryApiKeyStore, KeyFormat, mint, revoke
from webbpulse.tenancy import parse_org_id

from app.domains.billing.catalogue import quotas_for
from app.domains.billing.meters import INGEST_METER, build_usage_counter
from app.domains.projects.memory import InMemoryProjectStore
from app.domains.projects.models import INGEST_SCOPE, OrgLimits, Project
from app.domains.projects.resolver import CacheWindows, ProjectKeyResolver, TtlCache, default_limits
from app.settings import get_settings

if TYPE_CHECKING:
    from mypy_boto3_dynamodb.service_resource import Table

START_AT = datetime(2026, 12, 9, 10, 0, tzinfo=UTC)
START = START_AT.timestamp()
SECONDS_TO_MIDNIGHT = 14 * 3_600
WINDOWS = CacheWindows(key_seconds=30, miss_seconds=5, max_entries=100)
ORG_ID = "01JF00000000000000000000AA"
PROJECT = Project(
    org_id=ORG_ID,
    project_id="01PROJECT",
    sentry_project_id=4507,
    name="checkout",
    created_at="2026-12-09T00:00:00Z",
    created_by="user-1",
)


class Clock:
    """A clock tests move by hand."""

    def __init__(self) -> None:
        """Start at `START`."""
        self.now = START

    def __call__(self) -> float:
        """Read the clock.

        Returns:
            The current Unix seconds.
        """
        return self.now


class Harness:
    """A resolver over in-memory stores holding `PROJECT` and the shared usage counter."""

    def __init__(self) -> None:
        """Build the stores, the clock and the resolver."""
        self.keys = InMemoryApiKeyStore()
        self.projects = InMemoryProjectStore()
        self.usage = build_usage_counter(get_settings(), total_cache_seconds=0)
        self.clock = Clock()
        self.resolver = ProjectKeyResolver(
            keys=self.keys, projects=self.projects, usage=self.usage, windows=WINDOWS, clock=self.clock
        )
        asyncio.run(self.projects.create(PROJECT))

    def mint(self, key_format: KeyFormat = KeyFormat.HEX32, scopes: tuple[str, ...] = (INGEST_SCOPE,)) -> str:
        """Mint a key for `PROJECT`.

        Args:
            key_format: The key's shape.
            scopes: The key's scopes.

        Returns:
            The plaintext.
        """
        return mint(
            user_id="user-1",
            tenant_id=PROJECT.org_id,
            scopes=scopes,
            store=self.keys,
            key_format=key_format,
            owner_id=PROJECT.project_id,
        ).plaintext

    def ingest(self, size: int, scope: str | None = None) -> None:
        """Count ingested bytes for `PROJECT`'s org, or one of its projects, in the current hour.

        Args:
            size: The bytes.
            scope: The project the bytes are counted under, or None for the org's counter.
        """
        batch = UsageBatch(
            org_id=parse_org_id(ORG_ID),
            meter=INGEST_METER.name,
            batch_id=f"test-{scope}-{size}",
            value=size,
            event_count=1,
            window_start=START_AT,
            scope=scope,
        )
        asyncio.run(self.usage.add(batch))


@pytest.fixture
def harness(table: Table) -> Harness:
    """Provide a fresh harness over the mocked tables.

    Args:
        table: The mocked main table, created beside the usage table.

    Returns:
        The harness.
    """
    del table
    return Harness()


def test_a_hex_key_resolves_to_its_project_with_its_sentry_id(harness: Harness) -> None:
    """A hex key is a DSN key, so the tenancy carries the project's numeric Sentry id."""
    tenancy = asyncio.run(harness.resolver.resolve(harness.mint()))

    assert tenancy is not None
    assert (tenancy.tenant_id, tenancy.project_id) == (ORG_ID, "01PROJECT")
    assert tenancy.retention_days == 30
    assert tenancy.sentry_project_id == 4507
    assert tenancy.rate_limit is None


def test_a_prefixed_key_is_an_otlp_key_only(harness: Harness) -> None:
    """A prefixed key resolves but carries no Sentry id, so the Sentry route refuses it."""
    tenancy = asyncio.run(harness.resolver.resolve(harness.mint(KeyFormat.PREFIXED)))

    assert tenancy is not None
    assert tenancy.sentry_project_id is None


@pytest.mark.parametrize("key", ["0123456789abcdef0123456789abcdef", "wpk_unknown", "not-a-key"])
def test_unknown_keys_do_not_resolve(harness: Harness, key: str) -> None:
    """A key never minted, or not key-shaped at all, resolves to nothing."""
    assert asyncio.run(harness.resolver.resolve(key)) is None


def test_a_key_without_the_ingest_scope_does_not_resolve(harness: Harness) -> None:
    """A key minted for something else cannot send telemetry."""
    assert asyncio.run(harness.resolver.resolve(harness.mint(scopes=("query:read",)))) is None


def test_a_key_for_a_deleted_project_does_not_resolve(harness: Harness) -> None:
    """Once its project is gone, a key stops resolving."""
    key = harness.mint()
    harness.projects.projects.clear()

    assert asyncio.run(harness.resolver.resolve(key)) is None


def test_a_revoked_key_stops_resolving_once_its_cache_entry_expires(harness: Harness) -> None:
    """Revocation takes effect within the key cache window, well inside a minute."""
    key = harness.mint()
    assert asyncio.run(harness.resolver.resolve(key)) is not None
    revoke(key, harness.keys)

    harness.clock.now += WINDOWS.key_seconds - 1
    assert asyncio.run(harness.resolver.resolve(key)) is not None
    harness.clock.now += 1
    assert asyncio.run(harness.resolver.resolve(key)) is None


def test_org_limits_set_the_retention_tier(harness: Harness) -> None:
    """An org given its own limits ingests under its own retention tier."""
    harness.projects.limits[ORG_ID] = OrgLimits(retention_days=90, daily_quota_bytes=1_000)

    tenancy = asyncio.run(harness.resolver.resolve(harness.mint()))

    assert tenancy is not None
    assert tenancy.retention_days == 90


def test_default_limits_give_a_fifth_of_the_monthly_included_ingest_per_day() -> None:
    """Without its own limits an org is on 30 days and a fifth of the month's ingest per day."""
    limits = default_limits()

    assert limits.retention_days == 30
    assert limits.daily_quota_bytes == quotas_for(30).included_ingest_bytes // 5


def test_under_both_quotas_ingest_is_allowed(harness: Harness) -> None:
    """Bytes short of the org's and the project's quotas leave the key unlimited."""
    harness.projects.limits[ORG_ID] = OrgLimits(retention_days=30, daily_quota_bytes=1_000)
    harness.projects.projects[ORG_ID, PROJECT.project_id] = replace(PROJECT, daily_quota_bytes=500)
    harness.ingest(999)
    harness.ingest(499, scope=PROJECT.project_id)

    tenancy = asyncio.run(harness.resolver.resolve(harness.mint()))

    assert tenancy is not None
    assert tenancy.rate_limit is None


def test_an_org_at_its_daily_quota_is_rate_limited_until_utc_midnight(harness: Harness) -> None:
    """Reaching the org's quota refuses every project, naming the organization, until midnight."""
    harness.projects.limits[ORG_ID] = OrgLimits(retention_days=30, daily_quota_bytes=1_000)
    harness.projects.projects[ORG_ID, PROJECT.project_id] = replace(PROJECT, daily_quota_bytes=500)
    harness.ingest(1_000)
    harness.ingest(1_000, scope=PROJECT.project_id)

    tenancy = asyncio.run(harness.resolver.resolve(harness.mint()))

    assert tenancy is not None
    assert tenancy.rate_limit is not None
    assert tenancy.rate_limit.scope == "organization"
    assert tenancy.rate_limit.reason == "quota_exceeded"
    assert tenancy.rate_limit.retry_after_seconds == SECONDS_TO_MIDNIGHT


def test_a_project_at_its_own_daily_quota_is_rate_limited_until_utc_midnight(harness: Harness) -> None:
    """A project's own quota refuses it, naming the project, while its org has room."""
    harness.projects.limits[ORG_ID] = OrgLimits(retention_days=30, daily_quota_bytes=1_000)
    harness.projects.projects[ORG_ID, PROJECT.project_id] = replace(PROJECT, daily_quota_bytes=500)
    harness.ingest(500)
    harness.ingest(500, scope=PROJECT.project_id)
    harness.clock.now += 30 * 60

    tenancy = asyncio.run(harness.resolver.resolve(harness.mint()))

    assert tenancy is not None
    assert tenancy.rate_limit is not None
    assert tenancy.rate_limit.scope == "project"
    assert tenancy.rate_limit.reason == "quota_exceeded"
    assert tenancy.rate_limit.retry_after_seconds == SECONDS_TO_MIDNIGHT - 30 * 60


def test_another_projects_bytes_do_not_count_against_a_project_quota(harness: Harness) -> None:
    """A project's quota reads only its own scoped counter."""
    harness.projects.limits[ORG_ID] = OrgLimits(retention_days=30, daily_quota_bytes=10_000)
    harness.projects.projects[ORG_ID, PROJECT.project_id] = replace(PROJECT, daily_quota_bytes=500)
    harness.ingest(900)
    harness.ingest(900, scope="01OTHER")

    tenancy = asyncio.run(harness.resolver.resolve(harness.mint()))

    assert tenancy is not None
    assert tenancy.rate_limit is None


def test_the_cache_evicts_its_oldest_entry_when_full() -> None:
    """A full cache drops the entry stored first."""
    cache: TtlCache[str, int] = TtlCache(max_entries=2, clock=lambda: 0.0)
    cache.put("a", 1, 10)
    cache.put("b", 2, 10)
    cache.put("c", 3, 10)

    assert cache.get("a") == (False, None)
    assert cache.get("b") == (True, 2)
    assert cache.get("c") == (True, 3)
