"""The ingest key resolver: a presented key to its project, its retention and its quota state.

A key is looked up through the shared `webbpulse.identity.api_keys.resolve`, which reads the
key's hash with no cache of its own. Ingest runs per request, so this resolver keeps what it
read for a short while: a resolved key for `key_cache_seconds`, which is how long a revoked
key keeps ingesting, and an unknown key for `miss_cache_seconds`. The daily quotas are the
shared `webbpulse.billing.metering.require_quota`, checked for the org and then for the
project; the shared counter caches the open hour's total, which bounds how far past its quota
a tenant can run.
"""

from __future__ import annotations

import asyncio
import time
from collections import OrderedDict
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Final

from webbpulse.billing import Entitlements
from webbpulse.billing.metering import QuotaWindowExceeded, require_quota
from webbpulse.identity.api_keys import KeyFormat, hash_key, key_format_of, resolve
from webbpulse.tenancy import Org, OrgContext, parse_org_id

from app.domains.billing.catalogue import quotas_for
from app.domains.billing.meters import INGEST_METER
from app.domains.ingest.ports import RateLimit, Tenancy
from app.domains.projects.models import INGEST_SCOPE, OrgLimits

if TYPE_CHECKING:
    from collections.abc import Callable

    from webbpulse.billing.metering import UsageCounter
    from webbpulse.identity.api_keys import ApiKeyStore

    from app.domains.ingest.rows import RetentionDays
    from app.domains.projects.models import Project
    from app.domains.projects.ports import ProjectStore

INGEST_KEY_FORMATS: Final[frozenset[KeyFormat]] = frozenset({KeyFormat.HEX32, KeyFormat.PREFIXED})
"""The key shapes ingest accepts: hex keys double as DSN public keys, prefixed ones are OTLP only."""

type WallClock = Callable[[], float]
"""Returns the current time in Unix seconds."""

DEFAULT_RETENTION_DAYS: Final[RetentionDays] = 30
"""The retention tier an org without its own limits ingests under."""

DAILY_SHARE_OF_MONTHLY_INGEST: Final = 5
"""The default daily quota is the plan's monthly included ingest divided by this.

A fifth of the month in one day is far past any steady workload yet stops a runaway client
from spending the month's allowance, and the bill past it, in an afternoon.
"""

NO_ENTITLEMENTS: Final = Entitlements(state="none", plan=None, features=frozenset(), limits={})
"""The entitlements the quota checks are given: each check passes its own allowance instead."""

INGEST_CALLER: Final = "ingest-key"
"""The caller an ingest key's quota check acts as, since no user signs ingest in."""


def default_limits(retention_days: RetentionDays = DEFAULT_RETENTION_DAYS) -> OrgLimits:
    """Return the limits an org gets from its plan when it has none of its own.

    Args:
        retention_days: The org's retention tier.

    Returns:
        The tier's retention and a daily quota of a fifth of its monthly included ingest.
    """
    included = quotas_for(retention_days).included_ingest_bytes
    return OrgLimits(retention_days=retention_days, daily_quota_bytes=included // DAILY_SHARE_OF_MONTHLY_INGEST)


def ingest_context(org_id: str) -> OrgContext:
    """Build the org context an ingest key's quota check runs in.

    The shared quota check reads only the org id from it; ingest has no signed-in member, so
    the org's other fields are placeholders that nothing reads.

    Args:
        org_id: The org the key belongs to.

    Returns:
        The context.
    """
    org = Org(
        org_id=parse_org_id(org_id),
        slug=INGEST_CALLER,
        name=INGEST_CALLER,
        status="active",
        created_at=datetime.fromtimestamp(0, tz=UTC),
    )
    return OrgContext(org=org, user_id=INGEST_CALLER, role="member")


class TtlCache[K, V]:
    """A bounded map whose entries expire, evicting the oldest entry when full."""

    def __init__(self, *, max_entries: int, clock: WallClock) -> None:
        """Start empty.

        Args:
            max_entries: The most entries held at once.
            clock: The time source expiries are measured against.
        """
        self._entries: OrderedDict[K, tuple[float, V]] = OrderedDict()
        self._max_entries = max_entries
        self._clock = clock

    def get(self, key: K) -> tuple[bool, V | None]:
        """Read an entry that has not expired.

        Args:
            key: The entry's key.

        Returns:
            Whether a live entry was found, and its value when it was.
        """
        entry = self._entries.get(key)
        if entry is None:
            return False, None
        expires, value = entry
        if self._clock() >= expires:
            del self._entries[key]
            return False, None
        return True, value

    def put(self, key: K, value: V, ttl_seconds: float) -> None:
        """Store an entry, evicting the oldest one when the map is full.

        Args:
            key: The entry's key.
            value: The value.
            ttl_seconds: How long the entry lives; zero or less stores nothing.
        """
        if ttl_seconds <= 0:
            return
        self._entries.pop(key, None)
        while len(self._entries) >= self._max_entries:
            self._entries.popitem(last=False)
        self._entries[key] = (self._clock() + ttl_seconds, value)


@dataclass(frozen=True, slots=True, kw_only=True)
class KeyGrant:
    """What a valid ingest key was found to allow, before today's usage is checked.

    Attributes:
        project: The project the key was issued for.
        limits: Its org's limits.
        is_dsn_key: Whether the key is a hex key, usable in a Sentry DSN.
    """

    project: Project
    limits: OrgLimits
    is_dsn_key: bool


@dataclass(frozen=True, slots=True, kw_only=True)
class CacheWindows:
    """How long the resolver trusts each thing it reads.

    Attributes:
        key_seconds: A resolved key.
        miss_seconds: An unknown, revoked or unusable key.
        max_entries: The most entries each cache holds.
    """

    key_seconds: float
    miss_seconds: float
    max_entries: int


class ProjectKeyResolver:
    """Resolves ingest keys minted for projects, and reports a project over its daily quota."""

    def __init__(
        self,
        *,
        keys: ApiKeyStore,
        projects: ProjectStore,
        usage: UsageCounter,
        windows: CacheWindows,
        clock: WallClock = time.time,
    ) -> None:
        """Bind the resolver to its stores.

        Args:
            keys: The shared API key store holding ingest keys.
            projects: The project store.
            usage: The shared usage counter the daily quotas read.
            windows: How long each read is trusted.
            clock: The time source, in Unix seconds.
        """
        self._keys = keys
        self._projects = projects
        self._usage = usage
        self._windows = windows
        self._clock = clock
        self._grants: TtlCache[str, KeyGrant | None] = TtlCache(max_entries=windows.max_entries, clock=clock)

    async def resolve(self, key: str) -> Tenancy | None:
        """Map a presented key to the tenancy its data is written under.

        Args:
            key: The presented key.

        Returns:
            The tenancy, with `rate_limit` set when the org or project is over its daily
            quota, or None for an unknown, revoked, expired or non-ingest key.
        """
        grant = await self._grant(key)
        if grant is None:
            return None
        project = grant.project
        now = datetime.fromtimestamp(self._clock(), tz=UTC)
        return Tenancy(
            tenant_id=project.org_id,
            project_id=project.project_id,
            retention_days=grant.limits.retention_days,
            rate_limit=await self._over_quota(grant, now),
            sentry_project_id=project.sentry_project_id if grant.is_dsn_key else None,
        )

    async def _grant(self, key: str) -> KeyGrant | None:
        """Look a key up, from the cache while its entry is live.

        Args:
            key: The presented key.

        Returns:
            The grant, or None when the key may not ingest.
        """
        cache_key = hash_key(key)
        found, cached = self._grants.get(cache_key)
        if found:
            return cached
        grant = await self._load_grant(key)
        ttl = self._windows.key_seconds if grant is not None else self._windows.miss_seconds
        self._grants.put(cache_key, grant, ttl)
        return grant

    async def _load_grant(self, key: str) -> KeyGrant | None:
        """Read a key, its project and its org's limits.

        Args:
            key: The presented key.

        Returns:
            The grant, or None when the key is unknown, carries no ingest scope, belongs to
            no project, or its project no longer exists.
        """
        resolved = await asyncio.to_thread(resolve, key, self._keys, formats=INGEST_KEY_FORMATS)
        if resolved is None or INGEST_SCOPE not in resolved.scopes or resolved.owner_id is None:
            return None
        project = await self._projects.get(resolved.tenant_id, resolved.owner_id)
        if project is None:
            return None
        limits = await self._projects.org_limits(project.org_id) or default_limits()
        return KeyGrant(project=project, limits=limits, is_dsn_key=key_format_of(key) is KeyFormat.HEX32)

    async def _over_quota(self, grant: KeyGrant, now: datetime) -> RateLimit | None:
        """Decide whether a key's project may ingest more today.

        The org's quota is checked first, since it binds every project at once and is what the
        response should name when both are spent.

        Args:
            grant: The key's project and its org's limits.
            now: The current time, which picks the UTC day and when its quota resets.

        Returns:
            A quota-exceeded rate limit naming the org or the project, lasting until the next
            UTC midnight, or None while under both.
        """
        project = grant.project
        context = ingest_context(project.org_id)
        checks: list[tuple[str | None, int]] = [(None, grant.limits.daily_quota_bytes)]
        if project.daily_quota_bytes is not None:
            checks.append((project.project_id, project.daily_quota_bytes))
        try:
            for scope, allowance in checks:
                await require_quota(
                    context,
                    self._usage,
                    NO_ENTITLEMENTS,
                    INGEST_METER.name,
                    now=now,
                    period="day",
                    scope=scope,
                    allowance=allowance,
                    refusal="rate_limited",
                )
        except QuotaWindowExceeded as refused:
            return RateLimit(
                retry_after_seconds=refused.retry_after_seconds,
                scope="organization" if refused.scope is None else "project",
                reason="quota_exceeded",
            )
        return None
