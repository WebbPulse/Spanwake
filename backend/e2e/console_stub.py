"""Serve the console from the commit under test, with every API answer made up here.

The console has no signed-in session to test with, so a page mounts it with a placeholder
token through `frontend/src/test/console.html` and these stubs answer its requests.
"""

from __future__ import annotations

import os
import re
import socket
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Final, Literal

import httpx

if TYPE_CHECKING:
    from collections.abc import Generator

    from playwright.sync_api import Page, Route

type Json = str | int | list[Json] | dict[str, Json] | None

FRONTEND: Final = Path(__file__).resolve().parents[2] / "frontend"
HARNESS_PATH: Final = "/src/test/console.html"
SERVER_START_SECONDS: Final = 60
TRACE_ID: Final = "a" * 32
FAILED_SPAN_ID: Final = "2" * 16
MINUTE_NS: Final = 60 * 10**9
SEVERITIES: Final = ("TRACE", "DEBUG", "INFO", "WARN", "ERROR", "FATAL")
SHAPES: Final[dict[str, str]] = {"logs": "log_search", "histograms": "histogram", "traces": "trace"}


@dataclass(frozen=True)
class ApiStub:
    """How the stubbed API answers.

    Attributes:
        data: `full` for populated screens, `empty` for screens with nothing to list,
            `failing` for requests that are refused and `pending` for queries that never finish.
    """

    data: Literal["full", "empty", "failing", "pending"] = "full"

    def install(self, page: Page) -> None:
        """Answer the page's API requests.

        Args:
            page: The page that will open the console.
        """
        page.route(re.compile(r"/v1/"), self._answer)

    def _answer(self, route: Route) -> None:
        """Answer one request.

        Args:
            route: The intercepted request.
        """
        if self.data == "failing":
            route.fulfill(status=503, json={"detail": "The service is busy. Try again in a minute."})
            return
        method = route.request.method
        parts = httpx.URL(route.request.url).path.strip("/").split("/")
        if method == "DELETE":
            route.fulfill(status=204)
        elif parts[1] == "query":
            route.fulfill(json=self._query(method, parts[2:]))
        else:
            route.fulfill(json=self._projects(method, parts[3:]))

    def _query(self, method: str, parts: list[str]) -> Json:
        """Answer a query API request; a query's id is the name of its endpoint.

        Args:
            method: The HTTP method.
            parts: The path below `/v1/query`.

        Returns:
            The response body.
        """
        name = parts[0]
        shape = SHAPES[name]
        if parts[-1] == "results":
            items = {"logs": _logs, "histograms": _buckets, "traces": _spans}[name]()
            return {"shape": shape, "items": items if self.data == "full" else [], "next_page_token": None}
        accepted: dict[str, Json] = {"query_id": name, "shape": shape, "state": "queued"}
        if method == "POST":
            return accepted
        state = "running" if self.data == "pending" else "succeeded"
        return accepted | {"state": state, "bytes_scanned": 0, "error": None}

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


def serve_console() -> Generator[str]:
    """Run the frontend's dev server on a free port until the caller is done.

    Yields:
        The URL the console opens at, without a query string.

    Raises:
        RuntimeError: When the server exits or does not answer in time.
    """
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port: int = probe.getsockname()[1]
    origin = f"http://127.0.0.1:{port}"
    command = [str(FRONTEND / "node_modules/.bin/vite"), "--host", "127.0.0.1", "--port", str(port), "--strictPort"]
    with subprocess.Popen(  # noqa: S603
        command, cwd=FRONTEND, env=os.environ | {"VITE_API_BASE_URL": origin}, stdout=subprocess.DEVNULL
    ) as server:
        try:
            _wait_until_served(server, origin + HARNESS_PATH)
            yield origin + HARNESS_PATH
        finally:
            server.terminate()


def _wait_until_served(server: subprocess.Popen[bytes], url: str) -> None:
    """Wait for the dev server to answer.

    Args:
        server: The server's process.
        url: The page to ask for.

    Raises:
        RuntimeError: When the server exits or does not answer in time.
    """
    deadline = time.monotonic() + SERVER_START_SECONDS
    while server.poll() is None and time.monotonic() < deadline:
        try:
            if httpx.get(url).is_success:
                return
        except httpx.TransportError:
            time.sleep(0.2)
    message = f"The console dev server did not serve {url}"
    raise RuntimeError(message)
