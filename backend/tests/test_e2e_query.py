"""The deployed suite's log search: what it waits for, what it refuses, and when it gives up."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest
from webbpulse.e2e.client import E2EClient

from e2e.query import EXECUTION_SECONDS, SEARCHABLE_SECONDS, find_log
from e2e.tenant import SERVICE_NAME, Tenant, TenantError

AT = datetime(2026, 12, 27, 12, 0, tzinfo=UTC)
QUERY_ID = "a" * 32
RECORD = {
    "timestamp_unix_nano": 1,
    "service": SERVICE_NAME,
    "environment": "",
    "severity": "INFO",
    "body": "needle",
    "trace_id": "",
    "span_id": "",
    "attributes": {},
    "resource": {},
}


@dataclass
class FakeQueryApi:
    """The three query routes, over a clock that only sleeping moves."""

    pages: list[list[dict[str, Any]]] = field(default_factory=lambda: [[RECORD]])
    states: list[str] = field(default_factory=lambda: ["succeeded"])
    start_status: int = 202
    started: list[dict[str, Any]] = field(default_factory=list)
    seconds: float = 0.0

    def tenant(self) -> Tenant:
        """Return a tenant whose client reaches only this API."""
        client = E2EClient(
            base_url="https://api.test", gate_headers={}, transport=httpx.MockTransport(self.answer), per_minute=0
        )
        return Tenant(email="e", org_id="org", project_id="project", key_id="key", api=client, ingest=client)

    def answer(self, request: httpx.Request) -> httpx.Response:
        """Serve one request, repeating the last state and page once the others are used."""
        path = request.url.path
        if (request.method, path) == ("POST", "/v1/orgs/org/query/logs"):
            self.started.append(json.loads(request.content))
            answer = {"query_id": QUERY_ID, "shape": "log_search", "state": "queued"}
            return httpx.Response(self.start_status, json=answer)
        if path == f"/v1/orgs/org/query/{QUERY_ID}":
            state = self.states.pop(0) if len(self.states) > 1 else self.states[0]
            answer = {"query_id": QUERY_ID, "shape": "log_search", "state": state, "bytes_scanned": 1, "error": "why"}
            return httpx.Response(200, json=answer)
        if path == f"/v1/orgs/org/query/{QUERY_ID}/results":
            page = self.pages.pop(0) if len(self.pages) > 1 else self.pages[0]
            return httpx.Response(200, json={"shape": "log_search", "items": page})
        return httpx.Response(404, json={"detail": path})

    def sleep(self, seconds: float) -> None:
        """Move the clock."""
        self.seconds += seconds

    def find(self) -> str:
        """Search for the record and return its text."""
        return find_log(self.tenant(), "needle", at=AT, sleep=self.sleep, clock=lambda: self.seconds).body


def test_a_search_waits_for_its_execution_and_for_delivery() -> None:
    """A running execution is polled, and an empty page is searched again."""
    api = FakeQueryApi(pages=[[], [], [RECORD]], states=["queued", "running", "succeeded"])
    assert api.find() == "needle"
    assert len(api.started) == 3
    assert api.started[0]["filter"] == {"projects": ["project"], "services": [SERVICE_NAME], "text": "needle"}


def test_a_record_that_never_arrives_fails_within_the_bound() -> None:
    """Empty pages end in a failure that says the engine itself worked."""
    api = FakeQueryApi(pages=[[]])
    with pytest.raises(TenantError, match="searches succeeded but none found"):
        api.find()
    assert api.seconds <= SEARCHABLE_SECONDS


@pytest.mark.parametrize("state", ["failed", "cancelled"])
def test_an_execution_that_does_not_succeed_fails_at_once(state: str) -> None:
    """A broken engine is reported, not waited out."""
    api = FakeQueryApi(states=[state])
    with pytest.raises(TenantError, match=f"The search {state}: why"):
        api.find()
    assert (len(api.started), api.seconds) == (1, 0.0)


def test_an_execution_that_never_ends_fails_within_the_bound() -> None:
    """A search stuck in the queue is given up on."""
    api = FakeQueryApi(states=["queued"])
    with pytest.raises(TenantError, match="still queued"):
        api.find()
    assert api.seconds <= EXECUTION_SECONDS + 2


def test_a_refused_search_fails_at_once() -> None:
    """A 503, which is what an unconfigured or denied engine answers, is not retried."""
    api = FakeQueryApi(start_status=503)
    with pytest.raises(TenantError, match="query/logs answered 503"):
        api.find()
    assert len(api.started) == 1


def test_another_shape_or_a_second_match_fails() -> None:
    """A record missing a field, and a filter that matched too much, are both failures."""
    short = {key: value for key, value in RECORD.items() if key != "severity"}
    with pytest.raises(TenantError, match=r"not a LogSearchResults: items\.0\.severity"):
        FakeQueryApi(pages=[[short]]).find()
    with pytest.raises(TenantError, match="matched 2 records"):
        FakeQueryApi(pages=[[RECORD, RECORD]]).find()
