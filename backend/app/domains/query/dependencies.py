"""FastAPI dependencies for the query routes, the seams later tickets swap implementations at.

The defaults are process-wide in-memory fakes. The resolver knows no tokens and the engine
refuses every query, so an unconfigured deployment reads nothing.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from functools import lru_cache
from typing import TYPE_CHECKING

from app.domains.query.compiler import PartitionWindow
from app.domains.query.memory import (
    InMemoryCallerResolver,
    InMemoryQueryRegistry,
    InMemoryScanMeter,
    UnconfiguredQueryEngine,
)

if TYPE_CHECKING:
    from app.domains.query.ports import CallerResolver, QueryEngine, QueryRegistry, ScanMeter

Clock = Callable[[], datetime]
"""Returns the current time, with a timezone."""


@lru_cache(maxsize=1)
def get_caller_resolver() -> CallerResolver:
    """Return the process-wide caller resolver.

    Returns:
        An in-memory resolver with no tokens, until tenant identity is wired.
    """
    return InMemoryCallerResolver()


@lru_cache(maxsize=1)
def get_query_engine() -> QueryEngine:
    """Return the process-wide query engine.

    Returns:
        An engine that refuses every query, until the telemetry store exists.
    """
    return UnconfiguredQueryEngine()


@lru_cache(maxsize=1)
def get_query_registry() -> QueryRegistry:
    """Return the process-wide query registry.

    Returns:
        An in-memory registry, until a DynamoDB one backs queries across invocations.
    """
    return InMemoryQueryRegistry()


@lru_cache(maxsize=1)
def get_scan_meter() -> ScanMeter:
    """Return the process-wide scan meter.

    Returns:
        An in-memory meter, until a DynamoDB counter backs it.
    """
    return InMemoryScanMeter()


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
