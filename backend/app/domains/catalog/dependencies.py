"""FastAPI dependencies and process-wide singletons for the catalog domain."""

from __future__ import annotations

import time
from collections.abc import Callable
from functools import lru_cache

from app.db import repository
from app.domains.catalog.store import DynamoCatalogStore
from app.settings import get_settings

Clock = Callable[[], int]
"""Returns the current time in Unix nanoseconds."""


@lru_cache(maxsize=1)
def get_catalog_store() -> DynamoCatalogStore:
    """Return the process-wide catalog store, over the main table.

    Returns:
        The store.
    """
    return DynamoCatalogStore(repository(get_settings()))


def get_clock() -> Clock:
    """Return the clock expired entries are hidden before.

    Returns:
        The wall clock in Unix nanoseconds.
    """
    return time.time_ns
