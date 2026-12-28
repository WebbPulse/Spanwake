"""FastAPI dependencies for the query routes: the engine, the registry and the scan meter.

Queries run on Athena where the settings name a workgroup and a Glue database. Anywhere else
the engine refuses every query. Who is calling is not decided here: the routes take it from the
org the path names.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from functools import lru_cache
from typing import TYPE_CHECKING

from app.db import repository
from app.domains.query.athena import AthenaQueryEngine, athena_client
from app.domains.query.compiler import PartitionWindow
from app.domains.query.memory import UnconfiguredQueryEngine
from app.domains.query.store import DynamoPageCursors, DynamoQueryRegistry, DynamoScanMeter
from app.settings import get_settings

if TYPE_CHECKING:
    from app.domains.query.ports import QueryEngine, QueryRegistry, ScanMeter

Clock = Callable[[], datetime]
"""Returns the current time, with a timezone."""


@lru_cache(maxsize=1)
def get_query_engine() -> QueryEngine:
    """Return the process-wide query engine.

    Returns:
        The Athena engine, or one that refuses every query where no workgroup and database are set.
    """
    settings = get_settings()
    if not settings.telemetry_athena_workgroup or not settings.telemetry_glue_database:
        return UnconfiguredQueryEngine()
    return AthenaQueryEngine(
        athena_client(),
        workgroup=settings.telemetry_athena_workgroup,
        database=settings.telemetry_glue_database,
        cursors=DynamoPageCursors(repository(settings)),
    )


@lru_cache(maxsize=1)
def get_query_registry() -> QueryRegistry:
    """Return the process-wide query registry.

    Returns:
        The registry over the main table, shared by every instance of the function.
    """
    return DynamoQueryRegistry(repository(get_settings()))


@lru_cache(maxsize=1)
def get_scan_meter() -> ScanMeter:
    """Return the process-wide scan meter.

    Returns:
        The meter over the main table, shared by every instance of the function.
    """
    return DynamoScanMeter(repository(get_settings()))


def get_partition_window() -> PartitionWindow:
    """Return how far partition lists reach past a query's event range.

    Returns:
        The default window.
    """
    return PartitionWindow()


def get_clock() -> Clock:
    """Return the clock that ends a trace lookup's default range.

    Returns:
        The wall clock in UTC.
    """
    return _utc_now


def _utc_now() -> datetime:
    """Read the wall clock.

    Returns:
        The current time in UTC.
    """
    return datetime.now(tz=UTC)
