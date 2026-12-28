"""FastAPI dependencies and process-wide singletons for the saved searches domain."""

from __future__ import annotations

import time
from collections.abc import Callable
from functools import lru_cache

from app.db import repository
from app.domains.saved_searches.store import DynamoSavedSearchStore
from app.settings import get_settings

Clock = Callable[[], int]
"""Returns the current time in Unix nanoseconds."""


@lru_cache(maxsize=1)
def get_saved_search_store() -> DynamoSavedSearchStore:
    """Return the process-wide saved search store, over the main table.

    Returns:
        The store.
    """
    return DynamoSavedSearchStore(repository(get_settings()))


def get_clock() -> Clock:
    """Return the clock saved searches are stamped with.

    Returns:
        The wall clock in Unix nanoseconds.
    """
    return time.time_ns
