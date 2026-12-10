"""The analysis domain's values: the structured explanation a model returns, token usage and its cost."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Final, Literal

from pydantic import BaseModel

ModelId = Literal["claude-haiku-5-5", "claude-sonnet-5-5"]
"""The models an analysis may run on, by exact id."""

Confidence = Literal["low", "medium", "high"]
"""How sure the model is of its root cause."""

SubjectKind = Literal["trace", "error_group"]
"""What an analysis explains."""

Depth = Literal["fast", "deep"]
"""Which tier an analysis ran on: the fast model alone, or the deep model."""

_PER_MILLION: Final = Decimal(1_000_000)
"""Prices are quoted per million tokens."""


class EvidenceRef(BaseModel):
    """One piece of evidence the explanation rests on.

    Attributes:
        ref: The evidence id exactly as it appeared in the context, such as `span:00f067aa0ba902b7`.
        why: What this evidence shows.
    """

    ref: str
    why: str


class Explanation(BaseModel):
    """A model's account of what went wrong, the structured output every analysis returns.

    Attributes:
        root_cause: The most likely root cause, in a few sentences.
        confidence: How sure the model is.
        evidence: The context items that support the root cause.
        suggested_fix: What to change to fix it.
    """

    root_cause: str
    confidence: Confidence
    evidence: list[EvidenceRef]
    suggested_fix: str


@dataclass(frozen=True, slots=True, kw_only=True)
class TokenUsage:
    """The tokens one model call used.

    Attributes:
        input_tokens: Uncached input tokens.
        output_tokens: Output tokens, thinking included.
        cache_read_input_tokens: Input tokens served from the prompt cache.
        cache_creation_input_tokens: Input tokens written to the prompt cache.
    """

    input_tokens: int
    output_tokens: int
    cache_read_input_tokens: int = 0
    cache_creation_input_tokens: int = 0


@dataclass(frozen=True, slots=True, kw_only=True)
class ModelPrice:
    """A model's first-party list prices, in US dollars per million tokens.

    Attributes:
        input: Uncached input.
        output: Output.
        cache_read: Cache reads.
        cache_write: Five-minute cache writes.
    """

    input: Decimal
    output: Decimal
    cache_read: Decimal
    cache_write: Decimal

    def cost(self, usage: TokenUsage) -> Decimal:
        """Price one call's usage.

        Args:
            usage: The call's tokens.

        Returns:
            Its cost in US dollars.
        """
        total = (
            self.input * usage.input_tokens
            + self.output * usage.output_tokens
            + self.cache_read * usage.cache_read_input_tokens
            + self.cache_write * usage.cache_creation_input_tokens
        )
        return total / _PER_MILLION


PRICES: Final[dict[ModelId, ModelPrice]] = {
    "claude-haiku-5-5": ModelPrice(
        input=Decimal("0.10"), output=Decimal("0.50"), cache_read=Decimal("0.01"), cache_write=Decimal("0.125")
    ),
    "claude-sonnet-5-5": ModelPrice(
        input=Decimal("2.00"), output=Decimal("10.00"), cache_read=Decimal("0.10"), cache_write=Decimal("2.50")
    ),
}
"""List prices as of 2026-11; Haiku's apply to prompts of 100K tokens or fewer, which every budget here is."""


@dataclass(frozen=True, slots=True, kw_only=True)
class ModelCall:
    """One model call an analysis made.

    Attributes:
        model: The model that served it.
        usage: Its tokens.
        cost_usd: Its cost in US dollars.
    """

    model: ModelId
    usage: TokenUsage
    cost_usd: Decimal


@dataclass(frozen=True, slots=True, kw_only=True)
class Analysis:
    """A finished analysis.

    Attributes:
        kind: What it explains.
        subject_id: The trace or error group id.
        explanation: The final explanation.
        depth: Whether it ended on the fast or the deep model.
        escalated: Whether the fast model's low confidence moved it to the deep model.
        calls: Every model call it made, in order.
        context_truncated: Whether the context had to be cut to fit the token budget.
    """

    kind: SubjectKind
    subject_id: str
    explanation: Explanation
    depth: Depth
    escalated: bool
    calls: tuple[ModelCall, ...]
    context_truncated: bool

    @property
    def cost_usd(self) -> Decimal:
        """The analysis's total cost in US dollars."""
        return sum((call.cost_usd for call in self.calls), Decimal(0))
