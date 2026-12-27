"""Fingerprinting: the same bug lands in one group across deployments; different bugs do not."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from app.domains.error_groups.fingerprint import message_template, parse_stacktrace
from app.domains.error_groups.grouping import log_occurrences, span_occurrences
from app.domains.error_groups.models import Frame
from tests.domains.error_groups.conftest import (
    CHROME_STACK_V1,
    CHROME_STACK_V2,
    FIREFOX_STACK,
    NODE_STACK_V1,
    NODE_STACK_V2,
    PYTHON_CHAINED,
    PYTHON_TRACEBACK_V1,
    PYTHON_TRACEBACK_V2,
    exception_log,
    log_row,
    span_row,
)

if TYPE_CHECKING:
    from app.domains.ingest.rows import LogRow


def _group_of(*rows: LogRow) -> set[str]:
    """Collect the group ids a set of log rows land in.

    Args:
        *rows: The log rows.

    Returns:
        The distinct group ids.
    """
    return {occurrence.group_id for occurrence in log_occurrences(rows)}


def test_python_tracebacks_parse_innermost_first_without_paths_or_lines() -> None:
    """A CPython traceback reads innermost first, with stable modules and library frames marked."""
    assert parse_stacktrace(PYTHON_TRACEBACK_V1) == [
        Frame(module="decimal_tools.sum", function="safe_sum", in_app=False),
        Frame(module="app.pricing", function="total", in_app=True),
        Frame(module="handlers.orders", function="create_order", in_app=True),
    ]


def test_a_chained_python_traceback_reads_only_the_last_exception() -> None:
    """Only the frames of the exception that was finally raised count."""
    assert parse_stacktrace(PYTHON_CHAINED) == [Frame(module="handlers.health", function="check", in_app=True)]


def test_node_frames_drop_async_aliases_and_runtime_internals() -> None:
    """V8 frames lose `async` and `[as ...]`, and node internals and node_modules are library code."""
    assert parse_stacktrace(NODE_STACK_V1) == [
        Frame(module="services.users", function="getUser", in_app=True),
        Frame(module="routes.api", function="Router.handle", in_app=True),
        Frame(module="router.layer", function="Layer.handle", in_app=False),
        Frame(module="process.task_queues", function="process.processTicksAndRejections", in_app=False),
    ]


def test_browser_frames_drop_origins_and_bundle_hashes() -> None:
    """Chromium and Firefox frames reduce a hashed bundle URL to the bundle's name."""
    chrome = parse_stacktrace(CHROME_STACK_V1)
    firefox = parse_stacktrace(FIREFOX_STACK)
    assert [frame.module for frame in chrome] == ["assets.index", "assets.index", "assets.vendor"]
    assert [frame.function for frame in chrome] == ["renderCart", "<anonymous>", "HTMLButtonElement.onClick"]
    assert [frame.function for frame in firefox] == ["renderCart", "<anonymous>", "onClick"]
    assert all(frame.in_app for frame in chrome)


def test_the_same_python_bug_from_two_deployments_is_one_group() -> None:
    """Different paths and line numbers do not split a group."""
    groups = _group_of(
        exception_log("KeyError", "'price'", PYTHON_TRACEBACK_V1),
        exception_log("KeyError", "'price'", PYTHON_TRACEBACK_V2),
    )
    assert len(groups) == 1


def test_the_same_node_bug_from_two_builds_is_one_group() -> None:
    """A release directory and new line numbers do not split a Node group."""
    message = "Cannot read properties of undefined (reading 'id')"
    groups = _group_of(
        exception_log("TypeError", message, NODE_STACK_V1),
        exception_log("TypeError", message, NODE_STACK_V2),
    )
    assert len(groups) == 1


def test_the_same_browser_bug_from_two_bundles_is_one_group() -> None:
    """New bundle hashes and column offsets do not split a browser group."""
    groups = _group_of(
        exception_log("TypeError", "cart.items is undefined", CHROME_STACK_V1),
        exception_log("TypeError", "cart.items is undefined", CHROME_STACK_V2),
    )
    assert len(groups) == 1


def test_a_different_exception_type_or_project_is_another_group() -> None:
    """The type and the project are both part of the fingerprint."""
    base = exception_log("KeyError", "'price'", PYTHON_TRACEBACK_V1)
    other_type = exception_log("ValueError", "'price'", PYTHON_TRACEBACK_V1)
    other_project = exception_log("KeyError", "'price'", PYTHON_TRACEBACK_V1, project_id="01JF0000000000000000000P02")
    assert len(_group_of(base, other_type, other_project)) == 3


def test_frames_outweigh_the_message() -> None:
    """With frames, the message is not part of the fingerprint, so varying values do not split a group."""
    groups = _group_of(
        exception_log("KeyError", "'price' for cart 17", PYTHON_TRACEBACK_V1),
        exception_log("KeyError", "'price' for cart 912", PYTHON_TRACEBACK_V1),
    )
    assert len(groups) == 1


def test_message_templates_strip_numbers_and_ids() -> None:
    """Numbers, UUIDs, ULIDs and hex ids become placeholders."""
    template = message_template(
        "User 4821 not found in 6f9619ff-8b86-d011-b42d-00cf4fc964ff (01JF00000000000000000000AA) at 0x7ffd3a"
    )
    assert template == "User <n> not found in <uuid> (<id>) at <hex>"


def test_a_message_only_error_groups_by_its_template() -> None:
    """Without a stack trace, messages that differ only in values share a group."""
    first = log_row(body="Payment 1823 declined for order 9f8e7d6c5b4a3921")
    second = log_row(body="Payment 77 declined for order 0a1b2c3d4e5f6789")
    third = log_row(body="Shipping label failed")
    assert len(_group_of(first, second)) == 1
    assert len(_group_of(first, third)) == 2


def test_only_errors_are_grouped() -> None:
    """Logs below ERROR without an exception, and spans that did not fail, are not occurrences."""
    assert log_occurrences([log_row(body="all good", severity_number=9)]) == []
    assert span_occurrences([span_row(status="ok"), span_row(status="unset")]) == []


def test_a_warning_with_an_exception_is_grouped() -> None:
    """An exception is an error whatever severity it was logged at."""
    row = log_row(attributes={"exception.type": "Timeout"}, body="slow", severity_number=13)
    assert len(log_occurrences([row])) == 1


def test_a_failed_span_uses_its_exception_event() -> None:
    """A failed span's exception event supplies type, message and frames."""
    exception = {
        "exception.type": "KeyError",
        "exception.message": "'price'",
        "exception.stacktrace": PYTHON_TRACEBACK_V1,
    }
    [span] = span_occurrences([span_row(exception=exception)])
    [log] = log_occurrences([exception_log("KeyError", "'price'", PYTHON_TRACEBACK_V2)])
    assert span.group_id == log.group_id
    assert span.title == "KeyError: 'price'"
    assert span.culprit == "app.pricing in total"
    assert span.signal == "spans"


def test_a_failed_span_without_an_exception_groups_by_name_and_status() -> None:
    """With no exception event, the span name and status message template make the fingerprint."""
    first, second, third = span_occurrences(
        [
            span_row(status_message="upstream 503"),
            span_row(status_message="upstream 502"),
            span_row(name="POST /pay", status_message="upstream 503"),
        ]
    )
    assert first.group_id == second.group_id
    assert first.group_id != third.group_id
    assert first.culprit == "GET /orders"


def test_a_sentry_fingerprint_replaces_the_default() -> None:
    """A Sentry `fingerprint` decides the group, even across different stack traces."""
    custom = {"sentry.fingerprint": json.dumps(["payments", "card-declined"])}
    first = log_row(attributes={**custom, "exception.type": "CardDeclined"}, body="a")
    second = log_row(attributes={**custom, "exception.type": "GatewayTimeout"}, body="b")
    plain = log_row(attributes={"exception.type": "CardDeclined"}, body="a")
    assert len(_group_of(first, second)) == 1
    assert len(_group_of(first, plain)) == 2


def test_a_sentry_default_marker_extends_the_default_fingerprint() -> None:
    """`{{ default }}` keeps the default components and adds the custom ones."""
    frames = json.dumps([["app.cart", "lookup", True]])

    def row(region: str) -> LogRow:
        """Build a Sentry event row split by region.

        Args:
            region: The custom fingerprint entry.

        Returns:
            The row.
        """
        attributes = {
            "exception.type": "KeyError",
            "sentry.frames": frames,
            "sentry.fingerprint": json.dumps(["{{ default }}", region]),
        }
        return log_row(attributes=attributes, body="KeyError: 'sku'")

    assert len(_group_of(row("eu"), row("eu"))) == 1
    assert len(_group_of(row("eu"), row("us"))) == 2


def test_sentry_frames_prefer_in_app_frames() -> None:
    """Library frames are skipped when the SDK marked in-app ones, so a library upgrade keeps the group."""

    def row(library_function: str) -> LogRow:
        """Build a Sentry event row whose innermost frame is a library one.

        Args:
            library_function: The library frame's function.

        Returns:
            The row.
        """
        frames = [["requests.adapters", library_function, False], ["app.billing", "charge", True]]
        attributes = {"exception.type": "ConnectionError", "sentry.frames": json.dumps(frames)}
        return log_row(attributes=attributes, body="ConnectionError")

    [occurrence] = log_occurrences([row("send")])
    assert occurrence.culprit == "app.billing in charge"
    assert len(_group_of(row("send"), row("send_v2"))) == 1
