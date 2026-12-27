"""The daily ingest quota: what an org gets by default, and whether a project is over it."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Final

from app.domains.billing.catalogue import quotas_for
from app.domains.ingest.ports import RateLimit
from app.domains.projects.models import OrgLimits

if TYPE_CHECKING:
    from app.domains.ingest.ports import RateLimitScope
    from app.domains.ingest.rows import RetentionDays
    from app.domains.projects.models import DailyUsage, Project

DEFAULT_RETENTION_DAYS: Final[RetentionDays] = 30
"""The retention tier an org without its own limits ingests under."""

DAILY_SHARE_OF_MONTHLY_INGEST: Final = 5
"""The default daily quota is the plan's monthly included ingest divided by this.

A fifth of the month in one day is far past any steady workload yet stops a runaway client
from spending the month's allowance, and the bill past it, in an afternoon.
"""


def default_limits(retention_days: RetentionDays = DEFAULT_RETENTION_DAYS) -> OrgLimits:
    """Return the limits an org gets from its plan when it has none of its own.

    Args:
        retention_days: The org's retention tier.

    Returns:
        The tier's retention and a daily quota of a fifth of its monthly included ingest.
    """
    included = quotas_for(retention_days).included_ingest_bytes
    return OrgLimits(retention_days=retention_days, daily_quota_bytes=included // DAILY_SHARE_OF_MONTHLY_INGEST)


def seconds_until_next_day(now: datetime) -> int:
    """Return the whole seconds until the next UTC midnight, when daily quotas reset.

    Args:
        now: The current time, timezone aware.

    Returns:
        At least one second.
    """
    current = now.astimezone(UTC)
    midnight = datetime(current.year, current.month, current.day, tzinfo=UTC) + timedelta(days=1)
    return max(1, int((midnight - current).total_seconds()))


def over_quota(*, project: Project, limits: OrgLimits, usage: DailyUsage, now: datetime) -> RateLimit | None:
    """Decide whether a project may ingest more today.

    The org's quota is checked first, since it binds every project at once and is what the
    response should name when both are spent.

    Args:
        project: The project the key belongs to.
        limits: The org's limits.
        usage: What the org and the project have ingested today.
        now: The current time, for when the quota resets.

    Returns:
        A quota-exceeded rate limit naming the org or the project, or None while under both.
    """
    scope: RateLimitScope
    if usage.org_bytes >= limits.daily_quota_bytes:
        scope = "organization"
    elif project.daily_quota_bytes is not None and usage.project_bytes >= project.daily_quota_bytes:
        scope = "project"
    else:
        return None
    return RateLimit(retry_after_seconds=seconds_until_next_day(now), scope=scope, reason="quota_exceeded")
