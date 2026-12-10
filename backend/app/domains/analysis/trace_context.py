"""Renders one trace into the bounded, redacted context a model reads.

Spans are kept in priority order until the token budget is spent: the errors, the critical
path from the root through the latest-ending child at each level, every ancestor of an error,
then the rest, slowest first. Kept spans are rendered oldest first, each line led by a `span:<id>` ref the
model cites as evidence.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

from app.domains.analysis.redaction import redact_attributes, redact_text

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence

    from app.domains.query.router import SpanEntry

CHARS_PER_TOKEN: Final = 3
"""A conservative characters-per-token ratio, so the estimate overshoots rather than undershoots."""

NANOS_PER_MILLISECOND: Final = 1_000_000
"""Nanoseconds in a millisecond."""

MAX_VALUE_CHARS: Final = 300
"""The longest attribute value rendered before it is cut."""


@dataclass(frozen=True, slots=True, kw_only=True)
class RenderedContext:
    """A rendered trace.

    Attributes:
        text: The context text.
        truncated: Whether spans were dropped to fit the budget.
    """

    text: str
    truncated: bool


def estimate_tokens(text: str) -> int:
    """Estimate the tokens a text takes, rounding up.

    Args:
        text: The text.

    Returns:
        The estimate.
    """
    return math.ceil(len(text) / CHARS_PER_TOKEN)


def _children(spans: Sequence[SpanEntry]) -> dict[str, list[SpanEntry]]:
    """Index spans by parent id.

    Args:
        spans: The trace's spans.

    Returns:
        Each parent id's children.
    """
    children: dict[str, list[SpanEntry]] = {}
    for span in spans:
        children.setdefault(span.parent_span_id, []).append(span)
    return children


def _end(span: SpanEntry) -> int:
    """Return when a span ended.

    Args:
        span: The span.

    Returns:
        Its end, in Unix nanoseconds.
    """
    return span.timestamp_unix_nano + span.duration_ns


def critical_path(spans: Sequence[SpanEntry]) -> list[SpanEntry]:
    """Follow the latest-ending child from the longest root down to a leaf.

    Args:
        spans: The trace's spans.

    Returns:
        The path, root first, or empty for no spans.
    """
    ids = {span.span_id for span in spans}
    roots = [span for span in spans if not span.parent_span_id or span.parent_span_id not in ids]
    if not roots:
        return []
    children = _children(spans)
    path = [max(roots, key=lambda span: (span.duration_ns, span.span_id))]
    seen = {path[0].span_id}
    while kids := [kid for kid in children.get(path[-1].span_id, []) if kid.span_id not in seen]:
        path.append(max(kids, key=lambda span: (_end(span), span.span_id)))
        seen.add(path[-1].span_id)
    return path


def _ancestors(span: SpanEntry, by_id: dict[str, SpanEntry]) -> list[SpanEntry]:
    """Walk a span's parents up to its root.

    Args:
        span: The span.
        by_id: Every span by id.

    Returns:
        Its ancestors, nearest first.
    """
    found: list[SpanEntry] = []
    seen = {span.span_id}
    current = by_id.get(span.parent_span_id)
    while current is not None and current.span_id not in seen:
        found.append(current)
        seen.add(current.span_id)
        current = by_id.get(current.parent_span_id)
    return found


def _priority(spans: Sequence[SpanEntry]) -> list[SpanEntry]:
    """Order every span by importance: errors, the critical path, the errors' ancestors, then the slowest.

    Args:
        spans: The trace's spans.

    Returns:
        Every span once, most important first.
    """
    by_id = {span.span_id: span for span in spans}
    errors = [span for span in spans if span.status == "error"]
    ranked: list[SpanEntry] = []
    seen: set[str] = set()
    ancestors = (ancestor for error in errors for ancestor in _ancestors(error, by_id))
    slowest = sorted(spans, key=lambda span: (-span.duration_ns, span.span_id))
    for span in (*errors, *critical_path(spans), *ancestors, *slowest):
        if span.span_id not in seen:
            seen.add(span.span_id)
            ranked.append(span)
    return ranked


def _clip(value: str) -> str:
    """Cut a long value.

    Args:
        value: The value.

    Returns:
        The value, at most `MAX_VALUE_CHARS` characters.
    """
    return value if len(value) <= MAX_VALUE_CHARS else f"{value[:MAX_VALUE_CHARS]}..."


def _render_map(values: dict[str, str]) -> str:
    """Render a redacted attribute map compactly.

    Args:
        values: The attributes.

    Returns:
        `{k=v, ...}`, or empty for no attributes.
    """
    redacted = redact_attributes(values)
    if not redacted:
        return ""
    return "{" + ", ".join(f"{key}={_clip(value)}" for key, value in redacted.items()) + "}"


def render_span(span: SpanEntry, trace_start: int) -> str:
    """Render one span as one evidence line.

    Args:
        span: The span.
        trace_start: The trace's first start, which offsets are measured from.

    Returns:
        The line.
    """
    parts = [
        f"span:{span.span_id}",
        f"parent={span.parent_span_id or '-'}",
        f"service={redact_text(span.service)}",
        f"name={redact_text(span.name)}",
        f"status={span.status}",
        f"start_ms=+{(span.timestamp_unix_nano - trace_start) / NANOS_PER_MILLISECOND:.1f}",
        f"duration_ms={span.duration_ns / NANOS_PER_MILLISECOND:.1f}",
    ]
    attributes = _render_map(span.attributes)
    if attributes:
        parts.append(f"attributes={attributes}")
    return " ".join(parts)


def _header(trace_id: str, spans: Sequence[SpanEntry], kept: int) -> str:
    """Summarise the whole trace above its kept spans.

    Args:
        trace_id: The trace id.
        spans: Every span.
        kept: How many spans are rendered below.

    Returns:
        The header lines.
    """
    start = min(span.timestamp_unix_nano for span in spans)
    end = max(_end(span) for span in spans)
    services = sorted({redact_text(span.service) for span in spans})
    errors = sum(1 for span in spans if span.status == "error")
    return "\n".join(
        (
            f"trace:{trace_id}",
            (
                f"spans_total={len(spans)} spans_shown={kept} errors={errors} "
                f"duration_ms={(end - start) / NANOS_PER_MILLISECOND:.1f}"
            ),
            f"services={', '.join(services)}",
            "Spans shown, oldest first, favour errors, the critical path, errors' ancestors, then the slowest:",
        )
    )


def render_trace(trace_id: str, spans: Iterable[SpanEntry], *, token_budget: int) -> RenderedContext:
    """Render a trace within a token budget.

    Args:
        trace_id: The trace id.
        spans: Every span of the trace.
        token_budget: The most tokens the text may take.

    Returns:
        The rendered context.

    Raises:
        ValueError: When there are no spans.
    """
    every = list(spans)
    if not every:
        msg = "a trace needs at least one span"
        raise ValueError(msg)
    trace_start = min(span.timestamp_unix_nano for span in every)
    candidates = _priority(every)
    header_tokens = estimate_tokens(_header(trace_id, every, len(every))) + 1
    remaining = token_budget - header_tokens
    kept: list[tuple[SpanEntry, str]] = []
    for span in candidates:
        line = render_span(span, trace_start)
        cost = estimate_tokens(line) + 1
        if cost > remaining:
            continue
        kept.append((span, line))
        remaining -= cost
    kept.sort(key=lambda pair: (pair[0].timestamp_unix_nano, pair[0].span_id))
    body = "\n".join(line for _, line in kept)
    text = _header(trace_id, every, len(kept)) + ("\n" + body if body else "")
    return RenderedContext(text=text, truncated=len(kept) < len(every))
