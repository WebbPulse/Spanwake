"""Rendering a trace into a bounded context: priority, budget and redaction."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from app.domains.analysis.trace_context import critical_path, estimate_tokens, render_trace
from app.domains.query.router import SpanEntry
from tests.domains.analysis.conftest import TRACE_ID, span

if TYPE_CHECKING:
    from collections.abc import Mapping

    from app.domains.query.ports import Cell


def _spans(*rows: Mapping[str, Cell]) -> list[SpanEntry]:
    """Validate span rows.

    Args:
        rows: The rows.

    Returns:
        The spans.
    """
    return [SpanEntry.model_validate(row) for row in rows]


def _wide_trace(children: int) -> list[SpanEntry]:
    """Build a root with many fast children, one slow child and one failing grandchild.

    Args:
        children: How many fast children.

    Returns:
        The spans.
    """
    rows = [span("a" * 16, name="GET /", duration_ms=1_000)]
    rows += [
        span(f"{index:016x}", parent="a" * 16, name=f"cache.get {index}", offset_ms=index % 50, duration_ms=1)
        for index in range(1, children + 1)
    ]
    rows.append(span("b" * 16, parent="a" * 16, name="slow", offset_ms=100, duration_ms=900))
    rows.append(span("c" * 16, parent="b" * 16, name="db.query", offset_ms=200, status="error", duration_ms=5))
    return _spans(*rows)


def test_critical_path_follows_the_latest_ending_child() -> None:
    """The critical path descends through the child that ends last at each level."""
    path = critical_path(_wide_trace(5))

    assert [entry.span_id for entry in path] == ["a" * 16, "b" * 16, "c" * 16]


def test_critical_path_of_nothing_is_empty() -> None:
    """No spans have no critical path."""
    assert critical_path([]) == []


def test_small_trace_is_rendered_whole_oldest_first() -> None:
    """A trace that fits the budget is rendered whole, oldest span first."""
    rendered = render_trace(TRACE_ID, _wide_trace(3), token_budget=10_000)

    assert not rendered.truncated
    lines = rendered.text.splitlines()
    assert lines[0] == f"trace:{TRACE_ID}"
    assert "spans_total=6 spans_shown=6 errors=1" in lines[1]
    span_ids = [line.split()[0] for line in lines if line.startswith("span:")]
    assert span_ids == [
        f"span:{'a' * 16}",
        "span:0000000000000001",
        "span:0000000000000002",
        "span:0000000000000003",
        f"span:{'b' * 16}",
        f"span:{'c' * 16}",
    ]
    assert f"span:{'c' * 16} parent={'b' * 16} service=checkout name=db.query status=error" in rendered.text


def test_large_trace_keeps_errors_and_the_critical_path_within_budget() -> None:
    """A trace over budget keeps its error, critical path and ancestors and stays within the budget."""
    spans = _wide_trace(2_000)
    budget = 400

    rendered = render_trace(TRACE_ID, spans, token_budget=budget)

    assert estimate_tokens(rendered.text) <= budget
    assert f"span:{'c' * 16}" in rendered.text
    assert f"span:{'b' * 16}" in rendered.text
    assert f"span:{'a' * 16}" in rendered.text
    assert rendered.truncated
    assert "spans_total=2003" in rendered.text


def test_a_budget_too_small_for_any_span_is_truncated() -> None:
    """A budget with no room for spans keeps only the header and reports truncation."""
    rendered = render_trace(TRACE_ID, _wide_trace(1), token_budget=1)

    assert rendered.truncated
    assert "span:" not in rendered.text


def test_attributes_are_redacted_and_long_values_clipped() -> None:
    """Rendered attributes are redacted and long values are cut."""
    spans = _spans(
        span(
            "d" * 16,
            status="error",
            attributes={"db.password": "hunter2", "user.email": "ada@example.com", "note": "x" * 1_000},
        )
    )

    text = render_trace(TRACE_ID, spans, token_budget=10_000).text

    assert "hunter2" not in text
    assert "ada@example.com" not in text
    assert "db.password=[REDACTED]" in text
    assert "x" * 301 not in text


def test_no_spans_is_an_error() -> None:
    """Rendering an empty trace is refused."""
    with pytest.raises(ValueError, match="at least one span"):
        render_trace(TRACE_ID, [], token_budget=100)
