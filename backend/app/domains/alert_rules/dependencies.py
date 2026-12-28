"""FastAPI dependencies and process-wide singletons for the alert rules domain."""

from __future__ import annotations

import time
from collections.abc import Callable
from functools import lru_cache

from app.db import repository
from app.domains.alert_rules.store import DynamoAlertRuleStore
from app.settings import get_settings

Clock = Callable[[], int]
"""Returns the current time in Unix nanoseconds."""


@lru_cache(maxsize=1)
def get_alert_rule_store() -> DynamoAlertRuleStore:
    """Return the process-wide alert rule store, over the main table.

    Returns:
        The store.
    """
    return DynamoAlertRuleStore(repository(get_settings()))


def get_clock() -> Clock:
    """Return the clock alert rules are stamped with.

    Returns:
        The wall clock in Unix nanoseconds.
    """
    return time.time_ns
