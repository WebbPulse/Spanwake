"""In-process adapters for the analysis cache and usage meter.

The cache lives for one Lambda instance and holds a bounded number of analyses. The meter keeps
every recorded call in memory; the per-tenant monthly budget store replaces it when metering
lands.
"""

from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    from app.domains.analysis.models import Analysis, Depth, ModelId, SubjectKind, TokenUsage
    from app.domains.analysis.ports import CacheKey

DEFAULT_CACHE_ENTRIES: Final = 512
"""How many analyses one process keeps before dropping the oldest."""


class InMemoryAnalysisCache:
    """A bounded, least-recently-used analysis cache."""

    def __init__(self, max_entries: int = DEFAULT_CACHE_ENTRIES) -> None:
        """Start empty.

        Args:
            max_entries: The most analyses kept.
        """
        self._max_entries = max_entries
        self._entries: OrderedDict[CacheKey, Analysis] = OrderedDict()

    async def get(self, key: CacheKey) -> Analysis | None:
        """Look a finished analysis up.

        Args:
            key: The cache key.

        Returns:
            The analysis, or None when there is none.
        """
        analysis = self._entries.get(key)
        if analysis is not None:
            self._entries.move_to_end(key)
        return analysis

    async def put(self, key: CacheKey, analysis: Analysis) -> None:
        """Store a finished analysis, dropping the least recently used past the bound.

        Args:
            key: The cache key.
            analysis: The analysis.
        """
        self._entries[key] = analysis
        self._entries.move_to_end(key)
        while len(self._entries) > self._max_entries:
            self._entries.popitem(last=False)


@dataclass(frozen=True, slots=True, kw_only=True)
class MeteredCall:
    """One recorded model call.

    Attributes:
        tenant_id: The tenant billed.
        kind: What was explained.
        depth: The tier the call ran in.
        model: The model that served it.
        usage: Its tokens.
    """

    tenant_id: str
    kind: SubjectKind
    depth: Depth
    model: ModelId
    usage: TokenUsage


class InMemoryUsageMeter:
    """Keeps every recorded call in memory."""

    def __init__(self) -> None:
        """Start with no calls."""
        self.calls: list[MeteredCall] = []

    async def record(
        self, *, tenant_id: str, kind: SubjectKind, depth: Depth, model: ModelId, usage: TokenUsage
    ) -> None:
        """Record one model call.

        Args:
            tenant_id: The tenant billed.
            kind: What was explained.
            depth: The tier the call ran in.
            model: The model that served it.
            usage: Its tokens.
        """
        self.calls.append(MeteredCall(tenant_id=tenant_id, kind=kind, depth=depth, model=model, usage=usage))
