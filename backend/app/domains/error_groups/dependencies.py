"""FastAPI dependencies and process-wide singletons for the error group domain."""

from __future__ import annotations

import time
from collections.abc import Callable
from functools import lru_cache

from app.db import repository
from app.domains.error_groups.ports import ErrorGroupStore  # noqa: TC001
from app.domains.error_groups.store import DynamoErrorGroupStore
from app.settings import get_settings

Clock = Callable[[], int]
"""Returns the current time in Unix nanoseconds."""


@lru_cache(maxsize=1)
def get_error_group_store() -> ErrorGroupStore:
    """Return the process-wide error group store, over the main table.

    Returns:
        The store.
    """
    return DynamoErrorGroupStore(repository(get_settings()))


def get_clock() -> Clock:
    """Return the clock the hourly window ends at.

    Returns:
        The wall clock in Unix nanoseconds.
    """
    return time.time_ns
