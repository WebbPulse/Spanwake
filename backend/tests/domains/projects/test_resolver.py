"""The ingest key resolver: project keys, DSN keys, revocation and the daily quota."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime

import pytest
from webbpulse.identity.api_keys import InMemoryApiKeyStore, KeyFormat, mint, revoke

from app.domains.projects.memory import InMemoryProjectStore, InMemoryUsageLedger
from app.domains.projects.models import INGEST_SCOPE, OrgLimits, Project
from app.domains.projects.resolver import CacheWindows, ProjectKeyResolver, TtlCache

START = datetime(2026, 12, 9, 10, 0, tzinfo=UTC).timestamp()
WINDOWS = CacheWindows(key_seconds=30, miss_seconds=5, usage_seconds=10, max_entries=100)
PROJECT = Project(
    org_id="01ORG",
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
    """A resolver over in-memory stores holding `PROJECT`."""

    def __init__(self) -> None:
        """Build the stores, the clock and the resolver."""
        self.keys = InMemoryApiKeyStore()
        self.projects = InMemoryProjectStore()
        self.usage = InMemoryUsageLedger()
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


@pytest.fixture
def harness() -> Harness:
    """Provide a fresh harness.

    Returns:
        The harness.
    """
    return Harness()


def test_a_hex_key_resolves_to_its_project_with_its_sentry_id(harness: Harness) -> None:
    """A hex key is a DSN key, so the tenancy carries the project's numeric Sentry id."""
    tenancy = asyncio.run(harness.resolver.resolve(harness.mint()))

    assert tenancy is not None
    assert (tenancy.tenant_id, tenancy.project_id) == ("01ORG", "01PROJECT")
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
    harness.projects.limits["01ORG"] = OrgLimits(retention_days=90, daily_quota_bytes=1_000)

    tenancy = asyncio.run(harness.resolver.resolve(harness.mint()))

    assert tenancy is not None
    assert tenancy.retention_days == 90


def test_an_org_over_its_daily_quota_is_rate_limited_once_usage_is_reread(harness: Harness) -> None:
    """Usage is cached briefly; after the window the quota hit is reported with a reset time."""
    harness.projects.limits["01ORG"] = OrgLimits(retention_days=30, daily_quota_bytes=1_000)
    key = harness.mint()
    assert asyncio.run(harness.resolver.resolve(key)) is not None

    day = datetime.fromtimestamp(START, tz=UTC).date()
    asyncio.run(harness.usage.add("01ORG", "01PROJECT", day, 1_000))
    cached = asyncio.run(harness.resolver.resolve(key))
    assert cached is not None
    assert cached.rate_limit is None

    harness.clock.now += WINDOWS.usage_seconds
    tenancy = asyncio.run(harness.resolver.resolve(key))

    assert tenancy is not None
    assert tenancy.rate_limit is not None
    assert tenancy.rate_limit.scope == "organization"
    assert tenancy.rate_limit.reason == "quota_exceeded"
    assert tenancy.rate_limit.retry_after_seconds == 14 * 3_600 - WINDOWS.usage_seconds


def test_the_cache_evicts_its_oldest_entry_when_full() -> None:
    """A full cache drops the entry stored first."""
    cache: TtlCache[str, int] = TtlCache(max_entries=2, clock=lambda: 0.0)
    cache.put("a", 1, 10)
    cache.put("b", 2, 10)
    cache.put("c", 3, 10)

    assert cache.get("a") == (False, None)
    assert cache.get("b") == (True, 2)
    assert cache.get("c") == (True, 3)
