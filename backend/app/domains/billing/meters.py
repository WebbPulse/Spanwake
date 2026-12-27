"""Spanwake's usage meters on the shared `webbpulse.billing.metering` counter.

Ingest is counted in bytes and billed in whole megabytes: each meter's `report_divisor` makes
the shared hourly reporter send the month-to-date floor difference, so a sub-megabyte
remainder carries into the next hour. Every accepted byte counts on `obs.ingest_bytes`, for
the org and, as a scoped counter, for its project; bytes stored on a longer retention tier
also count on that tier's add-on meter. The project counter is never billed: it exists for
the per-project daily quota.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING, Final

from webbpulse.billing.metering import DynamoUsageCounter, Meter, MeteringRuntime

from app.db import usage_repository
from app.domains.billing.catalogue import BYTES_PER_MEGABYTE, INGEST, RETENTION_90D, RETENTION_365D

if TYPE_CHECKING:
    from collections.abc import Callable

    from webbpulse.billing.metering import MeterEventGateway, UsageCounter, UsageDirectory

    from app.domains.ingest.rows import RetentionDays
    from app.settings import Settings

INGEST_METER: Final = Meter(
    name="obs.ingest_bytes",
    stripe_event_name=INGEST.event_name,
    aggregation="sum",
    report_divisor=BYTES_PER_MEGABYTE,
)
"""Every byte ingested, reported to the ingest price in megabytes."""

RETENTION_90D_METER: Final = Meter(
    name="obs.retention_90d_bytes",
    stripe_event_name=RETENTION_90D.event_name,
    aggregation="sum",
    report_divisor=BYTES_PER_MEGABYTE,
)
"""Bytes ingested on the 90-day tier, reported to its add-on in megabytes."""

RETENTION_365D_METER: Final = Meter(
    name="obs.retention_365d_bytes",
    stripe_event_name=RETENTION_365D.event_name,
    aggregation="sum",
    report_divisor=BYTES_PER_MEGABYTE,
)
"""Bytes ingested on the 365-day tier, reported to its add-on in megabytes."""

SPANWAKE_METERS: Final[tuple[Meter, ...]] = (INGEST_METER, RETENTION_90D_METER, RETENTION_365D_METER)
"""Every meter Spanwake counts."""

_RETENTION_METERS: Final[dict[RetentionDays, Meter]] = {90: RETENTION_90D_METER, 365: RETENTION_365D_METER}


def retention_meter(retention_days: RetentionDays) -> Meter | None:
    """Return the add-on meter bytes stored on a retention tier also count on.

    Args:
        retention_days: The tier the bytes are stored on.

    Returns:
        The tier's add-on meter, or None for the tier the base price includes.
    """
    return _RETENTION_METERS.get(retention_days)


def build_usage_counter(settings: Settings, *, total_cache_seconds: float) -> DynamoUsageCounter:
    """Build the shared usage counter over this environment's usage table.

    Args:
        settings: The settings naming the table prefix and endpoint.
        total_cache_seconds: How long a period total for the open hour is trusted before it
            is read again, which bounds how far past its quota a tenant can run.

    Returns:
        The counter, knowing every Spanwake meter.
    """
    return DynamoUsageCounter(usage_repository(settings), SPANWAKE_METERS, total_cache_seconds=total_cache_seconds)


def _utcnow() -> datetime:
    """Return the current time in UTC.

    Returns:
        The aware current time.
    """
    return datetime.now(UTC)


def build_metering_runtime(
    *,
    counter: UsageCounter,
    directory: UsageDirectory,
    gateway: MeterEventGateway,
    clock: Callable[[], datetime] = _utcnow,
) -> MeteringRuntime:
    """Bundle what the shared `report_usage_handler` needs to report Spanwake's meters.

    Args:
        counter: The usage counter.
        directory: Where metered orgs, their Stripe customers and report progress are read.
        gateway: The Stripe meter event gateway.
        clock: The current UTC time.

    Returns:
        The runtime over every Spanwake meter.
    """
    return MeteringRuntime(counter=counter, directory=directory, gateway=gateway, meters=SPANWAKE_METERS, clock=clock)
