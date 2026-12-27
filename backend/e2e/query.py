"""A log search through the deployed query routes, repeated until ingested telemetry is searchable.

Firehose holds a batch before writing it, so an early search may truthfully find nothing. Only an
empty page is tried again: a refused request or a failed execution ends the journey at once.
"""

from __future__ import annotations

import time
from datetime import timedelta
from http import HTTPStatus
from typing import TYPE_CHECKING, Final

from pydantic import ValidationError

from app.domains.query.ports import TERMINAL_STATES
from app.domains.query.router import LogEntry, LogSearchResults, QueryAccepted, QueryStatusResponse
from e2e.tenant import SERVICE_NAME, TenantError

if TYPE_CHECKING:
    from collections.abc import Callable
    from datetime import datetime

    from pydantic import BaseModel

    from e2e.tenant import Tenant

SEARCHABLE_SECONDS: Final = 300.0
"""How long a batch may take to be found: staging's 60 second buffer, delivery, and a wide margin."""

SEARCH_GAP_SECONDS: Final = 15.0
"""The pause after a search that found nothing."""

EXECUTION_SECONDS: Final = 60.0
"""How long one search may take to finish."""

POLL_SECONDS: Final = 2.0
"""The pause between reads of a running search's state."""

SEARCH_MARGIN: Final = timedelta(minutes=5)
"""How far the searched range reaches either side of the record."""


def find_log(
    tenant: Tenant,
    message: str,
    *,
    at: datetime,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> LogEntry:
    """Search the run's org for one ingested record until it is found.

    Args:
        tenant: The run's tenant.
        message: The record's text, which no other record contains.
        at: When the record happened.
        sleep: Waits.
        clock: Reads a monotonic clock, in seconds.

    Returns:
        The record.

    Raises:
        TenantError: When a request or an execution fails, more than one record matches, or none
            does within `SEARCHABLE_SECONDS`.
    """
    body: dict[str, object] = {
        "time_range": {"start": (at - SEARCH_MARGIN).isoformat(), "end": (at + SEARCH_MARGIN).isoformat()},
        "filter": {"projects": [tenant.project_id], "services": [SERVICE_NAME], "text": message},
        "limit": 10,
    }
    deadline = clock() + SEARCHABLE_SECONDS
    searches = 0
    while True:
        items = _search(tenant, body, sleep=sleep, clock=clock)
        searches += 1
        if len(items) == 1:
            return items[0]
        if items:
            msg = f"The search matched {len(items)} records instead of one."
            raise TenantError(msg)
        if clock() + SEARCH_GAP_SECONDS > deadline:
            msg = f"{searches} searches succeeded but none found the record within {SEARCHABLE_SECONDS:.0f} seconds."
            raise TenantError(msg)
        sleep(SEARCH_GAP_SECONDS)


def _search(
    tenant: Tenant, body: dict[str, object], *, sleep: Callable[[float], None], clock: Callable[[], float]
) -> list[LogEntry]:
    """Run one log search to its end and read its first page.

    Args:
        tenant: The run's tenant.
        body: The search.
        sleep: Waits.
        clock: Reads a monotonic clock, in seconds.

    Returns:
        The records found.

    Raises:
        TenantError: When a request fails, or the search does not succeed in time.
    """
    prefix = f"/v1/orgs/{tenant.org_id}/query"
    accepted = _parse(QueryAccepted, tenant.call("POST", f"{prefix}/logs", accepted=HTTPStatus.ACCEPTED, body=body))
    path = f"{prefix}/{accepted.query_id}"
    deadline = clock() + EXECUTION_SECONDS
    while True:
        current = _parse(QueryStatusResponse, tenant.call("GET", path, accepted=HTTPStatus.OK))
        if current.state in TERMINAL_STATES:
            break
        if clock() > deadline:
            msg = f"The search was still {current.state} after {EXECUTION_SECONDS:.0f} seconds."
            raise TenantError(msg)
        sleep(POLL_SECONDS)
    if current.state != "succeeded":
        msg = f"The search {current.state}: {current.error}"
        raise TenantError(msg)
    return _parse(LogSearchResults, tenant.call("GET", f"{path}/results", accepted=HTTPStatus.OK)).items


def _parse[M: BaseModel](model: type[M], content: bytes) -> M:
    """Read an answer as the shape its route documents.

    Args:
        model: The documented shape.
        content: The answer's body.

    Returns:
        The parsed answer.

    Raises:
        TenantError: When the answer has another shape.
    """
    try:
        return model.model_validate_json(content)
    except ValidationError as error:
        fields = sorted({".".join(str(part) for part in detail["loc"]) for detail in error.errors()})
        msg = f"The answer is not a {model.__name__}: {', '.join(fields)}."
    raise TenantError(msg)
