"""The scan settlement function's entrypoint, the zip's `app.scan_settlement_lambda.handler`.

EventBridge Scheduler invokes it to count the scans of finished queries whose status nobody read,
for every org, so an org's total is complete even if it never queries again. Overlapping runs are
safe: the meter counts each query once.
"""

from __future__ import annotations

import asyncio
from dataclasses import asdict
from functools import lru_cache
from typing import TYPE_CHECKING, Final

from webbpulse.logging import configure_logging, get_logger

from app.db import repository
from app.domains.query.dependencies import get_query_engine
from app.domains.query.settlement import SWEEP_ORG_SECONDS, sweep_scans
from app.domains.query.store import DynamoScanMeter
from app.settings import get_settings

if TYPE_CHECKING:
    from collections.abc import Mapping

    from app.domains.compaction.handler import LambdaContext
    from app.domains.query.ports import QueryEngine

SERVICE_NAME: Final = "spanwake-scan-settlement"
"""The service name the function's logs carry."""

SAFETY_MARGIN_SECONDS: Final = SWEEP_ORG_SECONDS + 10
"""The time left in an invocation below which no further org is started."""

logger: Final = get_logger(__name__)
"""This module's logger."""


class QueryEngineUnsetError(RuntimeError):
    """The function runs with no query engine configured."""


@lru_cache(maxsize=1)
def build_engine() -> QueryEngine:
    """Build the process-wide query engine, refusing to run without a real one.

    An unconfigured engine knows no execution, so sweeping with it would drop every scan uncounted.

    Returns:
        The Athena engine.

    Raises:
        QueryEngineUnsetError: When the Athena workgroup or the Glue database is not set.
    """
    settings = get_settings()
    if not settings.telemetry_athena_workgroup or not settings.telemetry_glue_database:
        msg = "TELEMETRY_ATHENA_WORKGROUP and TELEMETRY_GLUE_DATABASE must be set"
        raise QueryEngineUnsetError(msg)
    configure_logging(service=SERVICE_NAME, environment=settings.environment)
    return get_query_engine()


def handler(event: Mapping[str, object], context: LambdaContext) -> dict[str, int]:
    """Settle every org's outstanding query scans.

    Args:
        event: The schedule's input, unused.
        context: The invocation's Lambda context.

    Returns:
        The sweep's summary.

    Raises:
        QueryEngineUnsetError: When no query engine is configured.
    """
    _ = event
    engine = build_engine()
    meter = DynamoScanMeter(repository(get_settings()))

    def has_time() -> bool:
        """Check that another org fits in the invocation.

        Returns:
            True while more than the margin remains.
        """
        return context.get_remaining_time_in_millis() > SAFETY_MARGIN_SECONDS * 1000

    summary: dict[str, int] = asdict(asyncio.run(sweep_scans(engine=engine, meter=meter, has_time=has_time)))
    logger.info("scan settlement finished", extra={"summary": summary})
    return summary
