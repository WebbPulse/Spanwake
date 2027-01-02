"""Counts the scans of queries nobody asked about after they finished.

A scan is normally counted when a client reads its query's status. A client that stops polling
first leaves the scan uncounted though the engine billed it. Each time an org starts a query, some
of its earlier uncounted ones are read from the engine and counted, and a scheduled sweep counts
every org's, whether or not it ever queries again. The meter counts a query once however it is
reached, so settling can race a late status read or another settlement.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from secrets import SystemRandom
from typing import TYPE_CHECKING, Final

from botocore.exceptions import BotoCoreError, ClientError
from webbpulse.dynamodb import DynamoError
from webbpulse.logging import get_logger

from app.domains.query.ports import TERMINAL_STATES, UnknownExecutionError

if TYPE_CHECKING:
    from collections.abc import Callable

    from app.domains.query.ports import OutstandingScan, QueryEngine, QueryStatus, ScanBacklog, ScanMeter, WaitingTenant

SETTLE_TIMEOUT_SECONDS: Final = 2.0
"""The longest settling may hold up the request it runs in."""

SETTLE_COUNT: Final = 10
"""How many finished queries a request settles before it stops looking for more."""

SETTLE_PAGES: Final = 3
"""The most batches a request reads, so many running queries cannot make it flood the engine."""

SWEEP_ORG_SECONDS: Final = 30.0
"""The longest a sweep spends on one org, so one backlog cannot use up the run."""

_FAILURES: Final = (TimeoutError, BotoCoreError, ClientError, DynamoError)
"""What stops settling an org for now; its scans stay outstanding."""

logger: Final = get_logger(__name__)
"""This module's logger."""


async def _settle(
    tenant_id: str, scan: OutstandingScan, outcome: QueryStatus | BaseException, *, meter: ScanMeter
) -> bool:
    """Count one scan if its query has finished, or drop it if the engine no longer knows it.

    Args:
        tenant_id: The org the scan was listed for.
        scan: The uncounted scan.
        outcome: What polling its execution answered or raised.
        meter: The scan meter.

    Returns:
        Whether the scan is no longer outstanding.
    """
    if isinstance(outcome, UnknownExecutionError):
        logger.warning("Query scan can no longer be counted", extra={"query_id": scan.query_id})
        await meter.forget(tenant_id=tenant_id, query_id=scan.query_id)
        return True
    if isinstance(outcome, BaseException):
        logger.warning("Query scan was not settled", extra={"error_type": type(outcome).__name__})
        return False
    if outcome.state not in TERMINAL_STATES:
        return False
    await meter.record(
        tenant_id=tenant_id,
        query_id=scan.query_id,
        shape=scan.shape,
        bytes_scanned=outcome.bytes_scanned,
        started_at=scan.started_at,
    )
    return True


async def _settle_page(
    tenant_id: str, after: str | None, *, engine: QueryEngine, meter: ScanMeter
) -> tuple[int, str | None]:
    """Settle one batch of an org's outstanding scans.

    The engine is polled for the whole batch at once, but scans are counted one at a time: they
    all add to the same total, and concurrent transactions on one item cancel each other.

    Args:
        tenant_id: The org.
        after: Where the batch starts, or None for the first.
        engine: The query engine.
        meter: The scan meter.

    Returns:
        How many scans were settled, and where the next batch starts or None after the last.
    """
    page = await meter.outstanding(tenant_id, after=after)
    outcomes = await asyncio.gather(*(engine.poll(scan.execution_id) for scan in page.scans), return_exceptions=True)
    settled = 0
    for scan, outcome in zip(page.scans, outcomes, strict=True):
        settled += await _settle(tenant_id, scan, outcome, meter=meter)
    return settled, page.after


async def settle_scans(tenant_id: str, *, engine: QueryEngine, meter: ScanMeter) -> None:
    """Count some of an org's finished queries whose status was never read.

    Batches of queries still running are read past, so they do not hold back finished ones.

    An engine or database failure never reaches the caller: a scan that cannot be settled now
    stays outstanding and is tried again the next time.

    Args:
        tenant_id: The org; only its own queries are read, and only it is credited.
        engine: The query engine.
        meter: The scan meter.
    """
    settled = 0
    after: str | None = None
    try:
        async with asyncio.timeout(SETTLE_TIMEOUT_SECONDS):
            for _ in range(SETTLE_PAGES):
                count, after = await _settle_page(tenant_id, after, engine=engine, meter=meter)
                settled += count
                if after is None or settled >= SETTLE_COUNT:
                    return
    except _FAILURES as error:
        logger.warning("Query scans were not settled", extra={"error_type": type(error).__name__})


@dataclass(frozen=True, slots=True, kw_only=True)
class SweepSummary:
    """What one sweep did.

    Attributes:
        orgs: How many orgs were listed as having uncounted scans.
        settled: How many scans were counted or dropped, in the orgs that were not cut short.
        cleared: How many orgs have none left.
        failed: How many orgs were cut short by a failure or their time limit.
        deferred: How many orgs were left for the next sweep for lack of time.
    """

    orgs: int
    settled: int
    cleared: int
    failed: int
    deferred: int


async def _sweep_org(tenant: WaitingTenant, *, engine: QueryEngine, meter: ScanBacklog) -> tuple[int, bool]:
    """Settle every outstanding scan of one org, then stop listing it if none is left.

    Args:
        tenant: The org.
        engine: The query engine.
        meter: The scan meter.

    Returns:
        How many scans were settled, and whether the org has none left.
    """
    settled = 0
    after: str | None = None
    while True:
        count, after = await _settle_page(tenant.tenant_id, after, engine=engine, meter=meter)
        settled += count
        if after is None:
            return settled, await meter.clear(tenant)


async def sweep_scans(*, engine: QueryEngine, meter: ScanBacklog, has_time: Callable[[], bool]) -> SweepSummary:
    """Settle the outstanding scans of every org that has any.

    Orgs are taken one at a time in a random order, so when time runs out no org is always last.
    One org's failure never stops the others.

    Args:
        engine: The query engine.
        meter: The scan meter.
        has_time: Called before each org; False leaves the rest for the next sweep.

    Returns:
        The sweep's summary.
    """
    tenants = list(await meter.waiting())
    SystemRandom().shuffle(tenants)
    settled = cleared = failed = swept = 0
    for tenant in tenants:
        if not has_time():
            break
        swept += 1
        try:
            async with asyncio.timeout(SWEEP_ORG_SECONDS):
                count, is_cleared = await _sweep_org(tenant, engine=engine, meter=meter)
        except _FAILURES as error:
            failed += 1
            logger.warning(
                "An org's query scans were not all settled",
                extra={"org_id": tenant.tenant_id, "error_type": type(error).__name__},
            )
        else:
            settled += count
            cleared += is_cleared
    return SweepSummary(
        orgs=len(tenants), settled=settled, cleared=cleared, failed=failed, deferred=len(tenants) - swept
    )
