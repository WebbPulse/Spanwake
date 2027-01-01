"""Searches through the deployed query routes, repeated until ingested telemetry is searchable.

Firehose holds a batch before writing it, so an early search may truthfully find nothing. Only an
empty page is tried again: a refused request or a failed execution ends the journey at once.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import timedelta
from http import HTTPStatus
from typing import TYPE_CHECKING, Final

from pydantic import ValidationError

from app.domains.query.ports import TERMINAL_STATES
from app.domains.query.router import (
    LogEntry,
    LogSearchResults,
    QueryAccepted,
    QueryStatusResponse,
    SpanEntry,
    TraceResults,
)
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


@dataclass(frozen=True, kw_only=True)
class Timing:
    """How a search waits and tells the time.

    Attributes:
        sleep: Waits.
        clock: Reads a monotonic clock, in seconds.
    """

    sleep: Callable[[float], None] = time.sleep
    clock: Callable[[], float] = time.monotonic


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
    search = _Search(
        tenant=tenant, route="logs", results=LogSearchResults, body=body, timing=Timing(sleep=sleep, clock=clock)
    )
    return search.find(1).items[0]


def find_spans(
    tenant: Tenant,
    trace_id: str,
    *,
    at: datetime,
    wanted: int,
    timing: Timing | None = None,
) -> list[SpanEntry]:
    """Look up one ingested trace until all of its spans are found.

    Args:
        tenant: The run's tenant.
        trace_id: The trace.
        at: When its spans started.
        wanted: How many spans it has.
        timing: How to wait, or None for real time.

    Returns:
        The spans.

    Raises:
        TenantError: When a request or an execution fails, the trace has more spans than wanted, or
            it still has fewer after `SEARCHABLE_SECONDS`.
    """
    body: dict[str, object] = {
        "trace_id": trace_id,
        "time_range": {"start": (at - SEARCH_MARGIN).isoformat(), "end": (at + SEARCH_MARGIN).isoformat()},
        "projects": [tenant.project_id],
    }
    search = _Search(tenant=tenant, route="traces", results=TraceResults, body=body, timing=timing or Timing())
    return search.find(wanted).items


@dataclass(frozen=True, kw_only=True)
class _Search[R: (LogSearchResults, TraceResults)]:
    """One search that can be run again until ingested telemetry is searchable.

    Attributes:
        tenant: The run's tenant.
        route: The query route that starts it.
        results: The shape of its results.
        body: What it searches for.
        timing: How it waits.
    """

    tenant: Tenant
    route: str
    results: type[R]
    body: dict[str, object]
    timing: Timing

    def find(self, wanted: int) -> R:
        """Repeat the search until it finds as many records as were sent.

        Args:
            wanted: How many records were sent.

        Returns:
            The page holding exactly those records.

        Raises:
            TenantError: When a request or an execution fails, or the count is never right.
        """
        deadline = self.timing.clock() + SEARCHABLE_SECONDS
        searches = 0
        while True:
            page = self._run()
            searches += 1
            if len(page.items) == wanted:
                return page
            if len(page.items) > wanted:
                msg = f"The search matched {len(page.items)} records instead of {wanted}."
                raise TenantError(msg)
            if self.timing.clock() + SEARCH_GAP_SECONDS > deadline:
                msg = f"{searches} searches succeeded but none found {wanted} within {SEARCHABLE_SECONDS:.0f} seconds."
                raise TenantError(msg)
            self.timing.sleep(SEARCH_GAP_SECONDS)

    def _run(self) -> R:
        """Run the search once to its end and read its first page.

        Returns:
            The page.

        Raises:
            TenantError: When a request fails, or the search does not succeed in time.
        """
        prefix = f"/v1/orgs/{self.tenant.org_id}/query"
        started = self.tenant.call("POST", f"{prefix}/{self.route}", accepted=HTTPStatus.ACCEPTED, body=self.body)
        path = f"{prefix}/{_parse(QueryAccepted, started).query_id}"
        deadline = self.timing.clock() + EXECUTION_SECONDS
        while True:
            current = _parse(QueryStatusResponse, self.tenant.call("GET", path, accepted=HTTPStatus.OK))
            if current.state in TERMINAL_STATES:
                break
            if self.timing.clock() > deadline:
                msg = f"The search was still {current.state} after {EXECUTION_SECONDS:.0f} seconds."
                raise TenantError(msg)
            self.timing.sleep(POLL_SECONDS)
        if current.state != "succeeded":
            msg = f"The search {current.state}: {current.error}"
            raise TenantError(msg)
        return _parse(self.results, self.tenant.call("GET", f"{path}/results", accepted=HTTPStatus.OK))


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
