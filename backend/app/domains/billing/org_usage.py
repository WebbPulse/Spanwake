"""An org's ingest against its plan: `GET /v1/orgs/{org_id}/usage`, which the console charts.

The bytes are the ones billing charges for, read from the hourly counters ingest writes before it
accepts a batch, so there is no reporting delay to wait out. Any member may read them: they carry
no price, invoice or payment detail.

The counters hold one total per org and hour, not one per signal, so the answer does not split
logs, spans and errors or count events.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from typing import Annotated, Self

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from webbpulse.billing.metering import quota_period_bounds
from webbpulse.tenancy import OrgContext  # noqa: TC002

from app.domains.billing.catalogue import RetentionDays, quotas_for
from app.domains.billing.usage import IngestUsageSource
from app.domains.projects.dependencies import get_org_context, get_project_store, get_usage_counter
from app.domains.projects.ports import ProjectStore  # noqa: TC001
from app.domains.projects.resolver import default_limits
from app.identity_bearer import REQUIRES_IDENTITY

org_usage_router = APIRouter(prefix="/v1/orgs/{org_id}/usage", tags=["billing"], dependencies=[REQUIRES_IDENTITY])
"""The route over one org's usage."""


class DayUsage(BaseModel):
    """One UTC day's ingest.

    Attributes:
        date: The day.
        ingested_bytes: The bytes ingested in it.
    """

    date: date
    ingested_bytes: int


class PeriodUsage(BaseModel):
    """One calendar month's ingest, in UTC.

    Attributes:
        start: When the month starts, inclusive.
        end: When the month ends, exclusive.
        ingested_bytes: The bytes ingested in it so far.
        days: Every day of the month that has begun, oldest first, the empty ones included.
    """

    start: datetime
    end: datetime
    ingested_bytes: int
    days: list[DayUsage]

    @classmethod
    async def read(cls, source: IngestUsageSource, org_id: str, *, month: datetime, now: datetime) -> Self:
        """Read one month of an org's ingest.

        Args:
            source: The metered ingest.
            org_id: The org.
            month: Any aware time in the month.
            now: The current time, past which no day is listed.

        Returns:
            The month.
        """
        start, end = quota_period_bounds("month", month)
        counted = await source.daily_bytes(org_id, start=start, end=end)
        begun = (min(end - timedelta(days=1), now) - start).days + 1
        dates = [(start + timedelta(days=offset)).date() for offset in range(begun)]
        return cls(
            start=start,
            end=end,
            ingested_bytes=sum(counted.values()),
            days=[DayUsage(date=day, ingested_bytes=counted.get(day, 0)) for day in dates],
        )


class OrgUsageView(BaseModel):
    """An org's ingest and the limits it runs under.

    Attributes:
        org_id: The org.
        as_of: When the usage was read.
        current: The month in progress.
        previous: The month before it.
        included_ingest_bytes: The ingest a month the plan's base price covers.
        daily_quota_bytes: The most the org may ingest in one UTC day.
        retention_days: How long the org's telemetry is kept.
        is_ingest_throttled: Whether ingest is refused because today's quota is spent.
        throttled_until: When ingest resumes, or None when it is not throttled.
    """

    org_id: str
    as_of: datetime
    current: PeriodUsage
    previous: PeriodUsage
    included_ingest_bytes: int
    daily_quota_bytes: int
    retention_days: RetentionDays
    is_ingest_throttled: bool
    throttled_until: datetime | None


def get_usage_source() -> IngestUsageSource:
    """Return the metered ingest, over the counters ingest writes.

    Returns:
        The source.
    """
    return IngestUsageSource(get_usage_counter())


def get_now() -> datetime:
    """Return the current time.

    Returns:
        The time, in UTC.
    """
    return datetime.now(UTC)


@org_usage_router.get("")
async def read_org_usage(
    ctx: Annotated[OrgContext, Depends(get_org_context)],
    source: Annotated[IngestUsageSource, Depends(get_usage_source)],
    projects: Annotated[ProjectStore, Depends(get_project_store)],
    now: Annotated[datetime, Depends(get_now)],
) -> OrgUsageView:
    """Read an org's ingest this month and last, with its plan's limits.

    Args:
        ctx: The caller's membership, which names the only org that is read.
        source: The metered ingest.
        projects: The project store, which holds an org's own limits.
        now: The current time.

    Returns:
        The usage and the limits.
    """
    month_start, _ = quota_period_bounds("month", now)
    current = await PeriodUsage.read(source, ctx.org_id, month=now, now=now)
    previous = await PeriodUsage.read(source, ctx.org_id, month=month_start - timedelta(hours=1), now=now)
    limits = await projects.org_limits(ctx.org_id) or default_limits()
    _, tomorrow = quota_period_bounds("day", now)
    is_throttled = current.days[-1].ingested_bytes >= limits.daily_quota_bytes
    return OrgUsageView(
        org_id=ctx.org_id,
        as_of=now,
        current=current,
        previous=previous,
        included_ingest_bytes=quotas_for(limits.retention_days).included_ingest_bytes,
        daily_quota_bytes=limits.daily_quota_bytes,
        retention_days=limits.retention_days,
        is_ingest_throttled=is_throttled,
        throttled_until=tomorrow if is_throttled else None,
    )
