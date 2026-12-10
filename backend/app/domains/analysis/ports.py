"""The boundaries the analysis domain depends on.

`ContextSource` turns one subject, such as a trace or later an error group, into the bounded,
redacted context a model reads. `ModelClient` runs one model call and returns a structured
explanation. `AnalysisCache` makes repeat clicks free, and `UsageMeter` records every call's
tokens so fast and escalated analyses are metered apart.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from app.domains.analysis.models import Analysis, Depth, Explanation, ModelId, SubjectKind, TokenUsage
    from app.domains.query.compiler import Caller


class ModelUnavailableError(Exception):
    """The model could not produce an explanation: an API failure, a refusal or unparseable output."""


@dataclass(frozen=True, slots=True, kw_only=True)
class AnalysisContext:
    """The bounded text a model reads about one subject.

    Attributes:
        kind: What the subject is.
        subject_id: The trace or error group id.
        text: The rendered, redacted context, within the token budget it was built for.
        truncated: Whether items were dropped to fit the budget.
    """

    kind: SubjectKind
    subject_id: str
    text: str
    truncated: bool


@dataclass(frozen=True, slots=True, kw_only=True)
class ModelResult:
    """One model call's explanation and what it cost in tokens.

    Attributes:
        model: The model that served the call.
        explanation: The parsed explanation.
        usage: The call's tokens.
    """

    model: ModelId
    explanation: Explanation
    usage: TokenUsage


@dataclass(frozen=True, slots=True, kw_only=True)
class CacheKey:
    """What a cached analysis is keyed on: one subject, one tier, one hour.

    Attributes:
        tenant_id: The owning tenant.
        kind: What the subject is.
        subject_id: The trace or error group id.
        depth: Which tier was asked for.
        hour: The hour bucket, `YYYY-MM-DDTHH` in UTC.
    """

    tenant_id: str
    kind: SubjectKind
    subject_id: str
    depth: Depth
    hour: str


class ContextSource(Protocol):
    """Builds the context for one kind of subject."""

    async def build(self, *, caller: Caller, subject_id: str, token_budget: int) -> AnalysisContext | None:
        """Read a subject and render it within a token budget.

        Args:
            caller: The tenant the subject is read for.
            subject_id: The trace or error group id.
            token_budget: The most tokens the rendered context may take.

        Returns:
            The context, or None when the tenant has no such subject.

        Raises:
            ContextUnavailableError: When the subject cannot be read right now.
        """
        ...


class ContextUnavailableError(Exception):
    """The subject's data cannot be read right now."""


class ModelClient(Protocol):
    """Runs one structured explanation call."""

    async def explain(self, *, model: ModelId, system: str, context: str, max_output_tokens: int) -> ModelResult:
        """Ask a model to explain a context.

        Args:
            model: The model to run.
            system: The static system prompt, cached across calls.
            context: The subject's rendered context.
            max_output_tokens: The output cap, thinking included.

        Returns:
            The explanation and its usage.

        Raises:
            ModelUnavailableError: When no explanation could be produced.
        """
        ...


class AnalysisCache(Protocol):
    """Holds finished analyses so repeat requests make no model call."""

    async def get(self, key: CacheKey) -> Analysis | None:
        """Look a finished analysis up.

        Args:
            key: The cache key.

        Returns:
            The analysis, or None when there is none.
        """
        ...

    async def put(self, key: CacheKey, analysis: Analysis) -> None:
        """Store a finished analysis.

        Args:
            key: The cache key.
            analysis: The analysis.
        """
        ...


class UsageMeter(Protocol):
    """Records each model call's tokens, per tenant and tier."""

    async def record(
        self, *, tenant_id: str, kind: SubjectKind, depth: Depth, model: ModelId, usage: TokenUsage
    ) -> None:
        """Record one model call.

        Args:
            tenant_id: The tenant billed.
            kind: What was explained.
            depth: The tier the call ran in; escalations are `deep`.
            model: The model that served it.
            usage: Its tokens.
        """
        ...
