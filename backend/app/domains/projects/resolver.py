"""The ingest key resolver: a presented key to its project, its retention and its quota state.

A key is looked up through the shared `webbpulse.identity.api_keys.resolve`, which reads the
key's hash with no cache of its own. Ingest runs per request, so this resolver keeps what it
read for a short while: a resolved key for `key_cache_seconds`, which is how long a revoked
key keeps ingesting, an unknown key for `miss_cache_seconds`, and the day's usage counters for
`usage_cache_seconds`, which is how far past its quota a tenant can run.
"""

from __future__ import annotations

import asyncio
import time
from collections import OrderedDict
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import TYPE_CHECKING, Final

from webbpulse.identity.api_keys import KeyFormat, hash_key, key_format_of, resolve

from app.domains.ingest.ports import Tenancy
from app.domains.projects.models import INGEST_SCOPE
from app.domains.projects.quota import default_limits, over_quota

if TYPE_CHECKING:
    from collections.abc import Callable

    from webbpulse.identity.api_keys import ApiKeyStore

    from app.domains.projects.models import DailyUsage, OrgLimits, Project
    from app.domains.projects.ports import ProjectStore, UsageLedger

INGEST_KEY_FORMATS: Final[frozenset[KeyFormat]] = frozenset({KeyFormat.HEX32, KeyFormat.PREFIXED})
"""The key shapes ingest accepts: hex keys double as DSN public keys, prefixed ones are OTLP only."""

type WallClock = Callable[[], float]
"""Returns the current time in Unix seconds."""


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
        usage_seconds: A project's usage counters for the day.
        max_entries: The most entries each cache holds.
    """

    key_seconds: float
    miss_seconds: float
    usage_seconds: float
    max_entries: int


class ProjectKeyResolver:
    """Resolves ingest keys minted for projects, and reports a project over its daily quota."""

    def __init__(
        self,
        *,
        keys: ApiKeyStore,
        projects: ProjectStore,
        usage: UsageLedger,
        windows: CacheWindows,
        clock: WallClock = time.time,
    ) -> None:
        """Bind the resolver to its stores.

        Args:
            keys: The shared API key store holding ingest keys.
            projects: The project store.
            usage: The daily usage ledger.
            windows: How long each read is trusted.
            clock: The time source, in Unix seconds.
        """
        self._keys = keys
        self._projects = projects
        self._usage = usage
        self._windows = windows
        self._clock = clock
        self._grants: TtlCache[str, KeyGrant | None] = TtlCache(max_entries=windows.max_entries, clock=clock)
        self._usage_cache: TtlCache[tuple[str, str, date], DailyUsage] = TtlCache(
            max_entries=windows.max_entries, clock=clock
        )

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
        usage = await self._day_usage(project, now.date())
        return Tenancy(
            tenant_id=project.org_id,
            project_id=project.project_id,
            retention_days=grant.limits.retention_days,
            rate_limit=over_quota(project=project, limits=grant.limits, usage=usage, now=now),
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

    async def _day_usage(self, project: Project, day: date) -> DailyUsage:
        """Read a project's usage for a day, from the cache while its entry is live.

        Args:
            project: The project.
            day: The UTC day.

        Returns:
            The org's and the project's bytes so far.
        """
        cache_key = (project.org_id, project.project_id, day)
        found, cached = self._usage_cache.get(cache_key)
        if found and cached is not None:
            return cached
        usage = await self._usage.usage(project.org_id, project.project_id, day)
        self._usage_cache.put(cache_key, usage, self._windows.usage_seconds)
        return usage
