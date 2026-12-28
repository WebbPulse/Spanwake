"""What billing reads of a tenant's ingest: the bytes counted on the shared hourly usage counter."""

from __future__ import annotations

from collections import Counter
from typing import TYPE_CHECKING

from webbpulse.tenancy import parse_org_id

from app.domains.billing.meters import INGEST_METER

if TYPE_CHECKING:
    from collections.abc import Mapping
    from datetime import date, datetime

    from webbpulse.billing.metering import UsageCounter


class IngestUsageSource:
    """Answers how many bytes a tenant ingested, from the counters ingest writes."""

    def __init__(self, counter: UsageCounter) -> None:
        """Bind the source to the counter.

        Args:
            counter: The usage counter ingest writes to.
        """
        self._counter = counter

    async def ingested_bytes(self, tenant_id: str, *, start: datetime, end: datetime) -> int:
        """Sum the hours of a range, counting every hour it touches in full.

        Args:
            tenant_id: The tenant.
            start: The aware start of the range.
            end: The aware, exclusive end of the range.

        Returns:
            The bytes, zero when nothing was ingested.

        Raises:
            ValueError: When `end` is not after `start`, a time is naive or the tenant is not
                an org id.
        """
        hours = await self._counter.hourly_totals(parse_org_id(tenant_id), INGEST_METER.name, start, end)
        return sum(hours.values())

    async def daily_bytes(self, tenant_id: str, *, start: datetime, end: datetime) -> Mapping[date, int]:
        """Total each UTC day of a range, counting every hour it touches in full.

        Args:
            tenant_id: The tenant.
            start: The aware start of the range.
            end: The aware, exclusive end of the range.

        Returns:
            The bytes by day, leaving out days when nothing was ingested.

        Raises:
            ValueError: When `end` is not after `start`, a time is naive or the tenant is not
                an org id.
        """
        hours = await self._counter.hourly_totals(parse_org_id(tenant_id), INGEST_METER.name, start, end)
        days: Counter[date] = Counter()
        for hour, size in hours.items():
            days[hour.date()] += size
        return days

    async def month_bytes(self, tenant_id: str, *, at: datetime) -> int:
        """Total the UTC month a time falls in, which for the current time is month to date.

        Args:
            tenant_id: The tenant.
            at: Any aware time in the month.

        Returns:
            The bytes, zero when nothing was ingested.

        Raises:
            ValueError: When `at` is naive or the tenant is not an org id.
        """
        return await self._counter.period_total(parse_org_id(tenant_id), INGEST_METER.name, period="month", at=at)
