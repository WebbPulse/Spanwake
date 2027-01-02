"""Answer the console's API requests with data made up here.

The page under test is the deployed or previewed console itself. Every request it makes to
the API is intercepted in the browser, so a case can show any screen signed in without an
account, and nothing reaches a real API.
"""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Final, Literal

import httpx

if TYPE_CHECKING:
    from playwright.sync_api import Page, Route

type Json = str | int | list[Json] | dict[str, Json] | None

API_REQUEST: Final = re.compile(r"^https?://[^/]+/(api/auth|v1)/")
ORG_ID: Final = "01JABCDEFGHJKMNPQRSTVWXYZ0"
OTHER_ORG_ID: Final = "01JABCDEFGHJKMNPQRSTVWXYZ1"
FAKE_SESSION: Final = "e30.eyJzdWIiOiJ1c2VyLTEifQ.unsigned"
TRACE_ID: Final = "a" * 32
FAILED_SPAN_ID: Final = "2" * 16
MINUTE_NS: Final = 60 * 10**9
SEVERITIES: Final = ("TRACE", "DEBUG", "INFO", "WARN", "ERROR", "FATAL")
SHAPES: Final[dict[str, str]] = {
    "logs": "log_search",
    "histograms": "histogram",
    "traces": "trace",
    "trace-search": "trace_search",
}
CATALOG: Final[dict[str, tuple[str, ...]]] = {
    "service": ("checkout", "search"),
    "environment": ("production",),
    "operation": ("GET /find", "POST /pay"),
}
ERROR_ID: Final = "e" * 32
"""The error group whose state can be changed."""
HOSTILE_MESSAGE: Final = "<img src=x onerror=\"document.title='injected'\">The bank did not answer."
"""An error message that would run script if it were ever rendered as HTML."""
LOCKED_ERROR_ID: Final = "f" * 32
"""The error group whose state changes are refused."""


@dataclass
class ApiStub:
    """How the stubbed API answers.

    Attributes:
        data: `full` for populated screens, `empty` for screens with nothing to list,
            `failing` for requests that are refused and `pending` for queries and error lists that
            never finish.
        user: `member` for a user with two orgs, `no-org` for one with none, `orgs-refused` for
            one whose orgs cannot be read and `visitor` for nobody signed in.
    """

    data: Literal["full", "empty", "failing", "pending"] = "full"
    user: Literal["member", "no-org", "orgs-refused", "visitor"] = "member"

    def install(self, page: Page) -> None:
        """Answer the page's API requests.

        Args:
            page: The page that will open the console.
        """
        page.route(API_REQUEST, self._answer)

    def _answer(self, route: Route) -> None:
        """Answer one request.

        Args:
            route: The intercepted request.
        """
        method = route.request.method
        url = httpx.URL(route.request.url)
        path = url.path
        parts = path.strip("/").split("/")
        if parts[0] == "api":
            self._answer_identity(route, path)
        elif path == "/v1/me":
            self._answer_profile(route)
        elif self.data == "failing":
            route.fulfill(status=503, json=_refusal(503, "UNAVAILABLE"))
        elif method == "DELETE":
            route.fulfill(status=204)
        elif parts[3:4] == ["query"]:
            route.fulfill(json=self._query(method, parts[4:]))
        elif parts[3:4] == ["catalog"]:
            route.fulfill(json=self._catalog(url.params["kind"]))
        elif parts[3:4] == ["error-groups"]:
            self._answer_error_groups(route, method, parts[4:])
        elif path == "/v1/orgs":
            route.fulfill(status=201, json=_org(ORG_ID, "Acme"))
        else:
            route.fulfill(json=self._projects(method, parts[3:]))

    def _answer_identity(self, route: Route, path: str) -> None:
        """Answer an identity request: the session, and refusals of everything a visitor sends.

        Args:
            route: The intercepted request.
            path: The request's path.
        """
        if path == "/api/auth/refresh" and self.user != "visitor":
            route.fulfill(json={"access_token": FAKE_SESSION, "token_type": "Bearer", "expires_in": 900})
        elif path in {"/api/auth/verify-email", "/api/auth/reset"}:
            route.fulfill(json={"sent": True})
        elif path == "/api/auth/login":
            route.fulfill(status=403, json=_refusal(403, "EMAIL_VERIFICATION_REQUIRED"))
        else:
            route.fulfill(status=401, json=_refusal(401, "NO_SESSION"))

    def _answer_profile(self, route: Route) -> None:
        """Answer the signed-in user's profile and orgs.

        Args:
            route: The intercepted request.
        """
        if self.user == "orgs-refused":
            route.fulfill(status=403, json=_refusal(403, "FORBIDDEN"))
            return
        orgs: list[Json] = [] if self.user == "no-org" else [_org(ORG_ID, "Acme"), _org(OTHER_ORG_ID, "Globex")]
        route.fulfill(json={"id": "user-1", "email": "ada@example.test", "display_name": "Ada", "orgs": orgs})

    def _query(self, method: str, parts: list[str]) -> Json:
        """Answer a query API request; a query's id is the name of its endpoint.

        Args:
            method: The HTTP method.
            parts: The path below the org's `query`.

        Returns:
            The response body.
        """
        name = parts[0]
        shape = SHAPES[name]
        if parts[-1] == "results":
            items = {"logs": _logs, "histograms": _buckets, "traces": _spans, "trace-search": _traces}[name]()
            return {"shape": shape, "items": items if self.data == "full" else [], "next_page_token": None}
        accepted: dict[str, Json] = {"query_id": name, "shape": shape, "state": "queued"}
        if method == "POST":
            return accepted
        state = "running" if self.data == "pending" else "succeeded"
        return accepted | {"state": state, "bytes_scanned": 0, "error": None}

    def _catalog(self, kind: str) -> Json:
        """Answer a catalog request.

        Args:
            kind: What the request lists.

        Returns:
            The response body.
        """
        items: list[Json] = [
            {"kind": kind, "value": value, "service": None, "last_seen": "2026-12-26T12:00:00Z"}
            for value in CATALOG[kind]
        ]
        return {"items": items if self.data == "full" else [], "next_cursor": None}

    def _answer_error_groups(self, route: Route, method: str, parts: list[str]) -> None:
        """Answer an error groups request, or leave it waiting when the stub is pending.

        Args:
            route: The intercepted request.
            method: The HTTP method.
            parts: The path below the org's `error-groups`.
        """
        if self.data == "pending":
            return
        if parts[1:] == ["hourly"]:
            route.fulfill(json=_hourly(parts[0]))
        elif method == "PATCH" and parts[0] == LOCKED_ERROR_ID:
            route.fulfill(status=403, json=_refusal(403, "FORBIDDEN"))
        elif method == "PATCH":
            changed: dict[str, Json] = json.loads(route.request.post_data or "{}")
            route.fulfill(json=_error_group(parts[0]) | changed)
        elif parts:
            route.fulfill(json=_error_detail(parts[0]))
        else:
            items: list[Json] = [_error_group(ERROR_ID), _error_group(LOCKED_ERROR_ID)] if self.data == "full" else []
            route.fulfill(
                json={"items": items, "next_cursor": None, "total": len(items), "total_is_lower_bound": False}
            )

    def _projects(self, method: str, parts: list[str]) -> Json:
        """Answer a projects or ingest key request.

        Args:
            method: The HTTP method.
            parts: The path below the org.

        Returns:
            The response body.
        """
        listing = parts[-1] in {"projects", "api-keys"}
        if "api-keys" in parts:
            if method == "POST":
                return _key("new", revoked=False) | {"secret": "feedface" * 4}
            items: list[Json] = [_key("live", revoked=False), _key("old", revoked=True)]
        else:
            items = [_project("prj_checkout", "checkout-api"), _project("prj_search", "search-api")]
        if listing and method == "GET":
            return {"items": items if self.data == "full" else [], "next_cursor": None}
        return items[0]


def _log(index: int, severity: str) -> Json:
    """Build one log record.

    Args:
        index: How many minutes old it is, less one.
        severity: Its severity.

    Returns:
        The record as the API sends it.
    """
    return {
        "timestamp_unix_nano": time.time_ns() - (index + 1) * MINUTE_NS,
        "project_id": "prj_checkout",
        "service": "checkout",
        "environment": "production",
        "severity": severity,
        "body": f"payment attempt {index} was logged",
        "trace_id": TRACE_ID,
        "span_id": FAILED_SPAN_ID,
        "scope_name": "payments",
        "attributes": {"http.route": "/pay"},
        "resource": {"service.name": "checkout"},
    }


def _logs() -> list[Json]:
    """Build one record of each severity.

    Returns:
        The records, newest first.
    """
    return [_log(index, severity) for index, severity in enumerate(SEVERITIES)]


def _buckets() -> list[Json]:
    """Build histogram rows covering every severity.

    Returns:
        The rows, oldest first.
    """
    minute = time.time_ns() // MINUTE_NS
    return [
        {"bucket_start_unix_nano": (minute - age) * MINUTE_NS, "count": age, "severity": severity}
        for age in (40, 30, 20)
        for severity in SEVERITIES
    ]


def _span(span_id: str, parent: str, name: str, status: str) -> dict[str, Json]:
    """Build one span.

    Args:
        span_id: Its id.
        parent: Its parent's id, or empty.
        name: Its operation name.
        status: Its status.

    Returns:
        The span as the API sends it.
    """
    return {
        "timestamp_unix_nano": (time.time_ns() // MINUTE_NS - 5) * MINUTE_NS,
        "duration_ns": 120_000_000,
        "service": "checkout",
        "environment": "production",
        "trace_id": TRACE_ID,
        "span_id": span_id,
        "parent_span_id": parent,
        "name": name,
        "kind": "server",
        "status": status,
        "status_message": "",
        "attributes": {"http.route": "/pay"},
        "resource": {"service.name": "checkout"},
        "events": [],
        "links": [],
    }


def _spans() -> list[Json]:
    """Build a trace whose middle span failed with an exception.

    Returns:
        The spans.
    """
    failed = _span(FAILED_SPAN_ID, "1" * 16, "charge card", "error")
    exception: Json = {
        "timestamp_unix_nano": failed["timestamp_unix_nano"],
        "name": "exception",
        "attributes": {"exception.type": "TimeoutError", "exception.message": "The bank did not answer."},
    }
    return [
        _span("1" * 16, "", "POST /pay", "ok"),
        failed
        | {
            "status_message": "timed out",
            "events": [exception],
            "links": [{"trace_id": "b" * 32, "span_id": "4" * 16}],
        },
        _span("3" * 16, "9" * 16, "write receipt", "ok"),
    ]


def _trace(trace_id: str, service: str, operation: str, duration_ns: int, error_count: int) -> Json:
    """Build one trace search result.

    Args:
        trace_id: Its id.
        service: Its root span's service.
        operation: Its root span's name.
        duration_ns: How long its root span ran.
        error_count: How many of its spans failed.

    Returns:
        The trace as the API sends it.
    """
    return {
        "trace_id": trace_id,
        "root_service": service,
        "root_operation": operation,
        "start_unix_nano": (time.time_ns() // MINUTE_NS - 5) * MINUTE_NS,
        "duration_ns": duration_ns,
        "span_count": 3,
        "error_count": error_count,
    }


def _traces() -> list[Json]:
    """Build a fast trace and the slower, failed one that `_spans` describes.

    Returns:
        The traces.
    """
    return [
        _trace("b" * 32, "search", "GET /find", 30_000_000, 0),
        _trace(TRACE_ID, "checkout", "POST /pay", 120_000_000, 1),
    ]


def _error_group(group_id: str) -> dict[str, Json]:
    """Build one unresolved error group.

    Args:
        group_id: Its id.

    Returns:
        The group as the API lists it.
    """
    locked = group_id == LOCKED_ERROR_ID
    return {
        "group_id": group_id,
        "project_id": "prj_checkout",
        "signal": "spans",
        "exception_type": "ValueError" if locked else "TimeoutError",
        "title": "ValueError: The query was empty." if locked else "TimeoutError: The bank did not answer.",
        "culprit": "search.find in parse" if locked else "payments.charge in charge_card",
        "state": "unresolved",
        "event_count": 7 if locked else 1234,
        "first_seen": "2026-12-20T10:00:00Z",
        "last_seen": "2026-12-27T09:30:00Z",
        "state_changed_at": None,
        "sample": None,
        "services": ["search" if locked else "checkout"],
        "environments": ["production"],
    }


def _frame(function: str, place: str, lineno: int, *, in_app: bool) -> Json:
    """Build one stack frame.

    Args:
        function: The function it is in.
        place: The module, whose path names the file.
        lineno: The line.
        in_app: Whether it is the tenant's own code.

    Returns:
        The frame as the API sends it.
    """
    filename = f"{place.replace('.', '/')}.py"
    return {"module": place, "function": function, "filename": filename, "lineno": lineno, "in_app": in_app}


def _error_detail(group_id: str) -> Json:
    """Build an error group with its latest event, whose message tries to inject markup.

    Args:
        group_id: Its id.

    Returns:
        The group as the API sends it on its own.
    """
    seen = "2026-12-27T09:30:00Z"
    sample: dict[str, Json] = {
        "timestamp": seen,
        "trace_id": TRACE_ID,
        "span_id": FAILED_SPAN_ID,
        "service": "checkout",
        "environment": "production",
        "release": "1.4.2",
        "message": HOSTILE_MESSAGE,
        "stacktrace": "Traceback (most recent call last):\n  TimeoutError: The bank did not answer.",
        "event_id": "",
        "frames": [
            _frame("read", "httpx._transports.default", 101, in_app=False),
            _frame("charge_card", "payments.charge", 42, in_app=True),
            _frame("run", "uvicorn.server", 67, in_app=False),
        ],
        "tags": {"region": "us-west-2", "customer.tier": "enterprise"},
    }
    return _error_group(group_id) | {
        "sample": sample,
        "release_counts": {"values": [{"value": "1.4.2", "count": 1200, "last_seen": seen}], "other": 34},
        "environment_counts": {"values": [{"value": "production", "count": 1234, "last_seen": seen}], "other": 0},
    }


def _hourly(group_id: str) -> Json:
    """Build a day of hourly counts that ends in the current hour.

    Args:
        group_id: The group they belong to.

    Returns:
        The response body.
    """
    now = datetime.now(UTC).replace(minute=0, second=0, microsecond=0)
    hours: list[Json] = [
        {"hour": (now - timedelta(hours=age)).isoformat().replace("+00:00", "Z"), "count": age % 5}
        for age in range(23, -1, -1)
    ]
    return {"group_id": group_id, "hours": hours}


def _project(project_id: str, name: str) -> Json:
    """Build one project.

    Args:
        project_id: Its id.
        name: Its name.

    Returns:
        The project as the API sends it.
    """
    return {
        "project_id": project_id,
        "name": name,
        "sentry_project_id": 42,
        "daily_quota_bytes": None,
        "created_at": "2026-12-01T00:00:00Z",
        "otlp_endpoint": "https://ingest.example.com",
        "dsn_template": "https://{public_key}@ingest.example.com/42",
    }


def _key(name: str, *, revoked: bool) -> dict[str, Json]:
    """Build one obviously fake ingest key.

    Args:
        name: Its label, also its id.
        revoked: Whether it has been revoked.

    Returns:
        The key as the API sends it.
    """
    return {
        "key_id": name,
        "name": name,
        "prefix": "feedface",
        "key_format": "hex32",
        "scopes": ["ingest"],
        "created_at": "2026-12-01T00:00:00Z",
        "expires_at": None,
        "last_used_at": "",
        "revoked_at": "2026-12-02T00:00:00Z" if revoked else "",
    }


def _org(org_id: str, name: str) -> Json:
    """Build one org the user owns.

    Args:
        org_id: Its id.
        name: Its name.

    Returns:
        The org as the API sends it.
    """
    return {
        "org_id": org_id,
        "slug": name.lower(),
        "name": name,
        "status": "active",
        "role": "owner",
        "created_at": "2026-12-01T00:00:00Z",
    }


def _refusal(status: int, code: str) -> Json:
    """Build a refusal in the shared error envelope.

    Args:
        status: The HTTP status.
        code: The error code.

    Returns:
        The response body.
    """
    return {
        "success": False,
        "status": status,
        "message": "The request was refused.",
        "request_id": "stubbed",
        "error_code": code,
    }
