"""Counts the scans of queries nobody asked about after they finished.

A scan is normally counted when a client reads its query's status. A client that stops polling
first leaves the scan uncounted though the engine billed it, so each time an org starts a query,
a batch of its earlier uncounted ones is read from the engine and counted. The meter counts a
query once however it is reached, so settling can race a late status read.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Final

from botocore.exceptions import BotoCoreError, ClientError
from webbpulse.dynamodb import DynamoError
from webbpulse.logging import get_logger

from app.domains.query.ports import TERMINAL_STATES, UnknownExecutionError

if TYPE_CHECKING:
    from app.domains.query.ports import OutstandingScan, QueryEngine, QueryStatus, ScanMeter

SETTLE_TIMEOUT_SECONDS: Final = 2.0
"""The longest settling may hold up the request it runs in."""

logger: Final = get_logger(__name__)
"""This module's logger."""


async def _settle(
    tenant_id: str, scan: OutstandingScan, outcome: QueryStatus | BaseException, *, meter: ScanMeter
) -> None:
    """Count one scan if its query has finished, or drop it if the engine no longer knows it.

    Args:
        tenant_id: The org the scan was listed for.
        scan: The uncounted scan.
        outcome: What polling its execution answered or raised.
        meter: The scan meter.
    """
    if isinstance(outcome, UnknownExecutionError):
        logger.warning("Query scan can no longer be counted", extra={"query_id": scan.query_id})
        await meter.forget(tenant_id=tenant_id, query_id=scan.query_id)
    elif isinstance(outcome, BaseException):
        logger.warning("Query scan was not settled", extra={"error_type": type(outcome).__name__})
    elif outcome.state in TERMINAL_STATES:
        await meter.record(
            tenant_id=tenant_id,
            query_id=scan.query_id,
            shape=scan.shape,
            bytes_scanned=outcome.bytes_scanned,
            started_at=scan.started_at,
        )


async def settle_scans(tenant_id: str, *, engine: QueryEngine, meter: ScanMeter) -> None:
    """Count a batch of an org's finished queries whose status was never read.

    The engine is polled for the whole batch at once, but scans are counted one at a time: they
    all add to the same total, and concurrent transactions on one item cancel each other.

    An engine or database failure never reaches the caller: a scan that cannot be settled now
    stays outstanding and is tried again the next time.

    Args:
        tenant_id: The org; only its own queries are read, and only it is credited.
        engine: The query engine.
        meter: The scan meter.
    """
    try:
        async with asyncio.timeout(SETTLE_TIMEOUT_SECONDS):
            scans = await meter.outstanding(tenant_id)
            outcomes = await asyncio.gather(*(engine.poll(scan.execution_id) for scan in scans), return_exceptions=True)
            for scan, outcome in zip(scans, outcomes, strict=True):
                await _settle(tenant_id, scan, outcome, meter=meter)
    except (TimeoutError, BotoCoreError, ClientError, DynamoError) as error:
        logger.warning("Query scans were not settled", extra={"error_type": type(error).__name__})
