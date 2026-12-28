"""The analysis service: tiers, escalation, context rebuilds, caching and cost."""

from __future__ import annotations

import json
import logging
from collections import deque
from datetime import timedelta
from decimal import Decimal
from typing import TYPE_CHECKING

import pytest
from webbpulse.logging import JsonFormatter

from app.domains.analysis.memory import InMemoryAnalysisCache, InMemoryUsageMeter
from app.domains.analysis.models import PRICES, TokenUsage
from app.domains.analysis.ports import AnalysisContext, CacheKey
from app.domains.analysis.service import SYSTEM_PROMPT, AnalysisService, Tier
from app.domains.analysis.trace_context import estimate_tokens
from tests.domains.analysis.conftest import NOW, TENANT, TRACE_ID, FakeModel

if TYPE_CHECKING:
    from datetime import datetime

    from app.domains.query.compiler import Caller

pytestmark = pytest.mark.anyio

FAST = Tier(model="claude-haiku-5-5", context_tokens=100, max_output_tokens=1_000)
DEEP = Tier(model="claude-sonnet-5-5", context_tokens=400, max_output_tokens=2_000)


class ScriptedSource:
    """A context source whose truncation depends on the budget it is given."""

    def __init__(self, *, full_tokens: int = 50, missing: bool = False) -> None:
        """Hold the script.

        Args:
            full_tokens: The budget at which the subject fits whole.
            missing: Whether the subject does not exist.
        """
        self.full_tokens = full_tokens
        self.missing = missing
        self.budgets: list[int] = []

    async def build(self, *, caller: Caller, subject_id: str, token_budget: int) -> AnalysisContext | None:
        """Build a context recording the budget.

        Args:
            caller: The tenant, unused.
            subject_id: The subject id.
            token_budget: The budget.

        Returns:
            The context, or None when missing.
        """
        _ = caller
        self.budgets.append(token_budget)
        if self.missing:
            return None
        return AnalysisContext(
            kind="trace",
            subject_id=subject_id,
            text=f"budget={token_budget}",
            truncated=token_budget < self.full_tokens,
        )


def _service(
    source: ScriptedSource,
    model: FakeModel,
    meter: InMemoryUsageMeter | None = None,
    clock: list[datetime] | None = None,
) -> AnalysisService:
    """Build a service over scripted ports.

    Args:
        source: The trace source.
        model: The model.
        meter: The usage meter.
        clock: A one-element list holding the current time, so tests can move it.

    Returns:
        The service.
    """
    now = clock or [NOW]
    return AnalysisService(
        sources={"trace": source},
        model=model,
        cache=InMemoryAnalysisCache(),
        meter=meter or InMemoryUsageMeter(),
        fast=FAST,
        deep=DEEP,
        clock=lambda: now[0],
    )


async def test_confident_fast_answer_stops_at_the_fast_model(caller: Caller) -> None:
    """A confident fast answer runs once at the fast budget with the shared system prompt."""
    model = FakeModel()
    source = ScriptedSource()

    analysis = await _service(source, model).explain(caller=caller, kind="trace", subject_id=TRACE_ID, deep=False)

    assert analysis is not None
    assert analysis.depth == "fast"
    assert source.budgets == [FAST.context_tokens]
    assert [(request.model, request.max_output_tokens) for request in model.requests] == [("claude-haiku-5-5", 1_000)]
    assert model.requests[0].system == SYSTEM_PROMPT


async def test_escalation_rebuilds_a_truncated_context_at_the_deep_budget(caller: Caller) -> None:
    """Escalating rebuilds a truncated context at the deep budget and meters both tiers."""
    model = FakeModel(confidences={"claude-haiku-5-5": deque(["low"])})
    source = ScriptedSource(full_tokens=300)
    meter = InMemoryUsageMeter()

    analysis = await _service(source, model, meter).explain(
        caller=caller, kind="trace", subject_id=TRACE_ID, deep=False
    )

    assert analysis is not None
    assert analysis.escalated
    assert not analysis.context_truncated
    assert source.budgets == [FAST.context_tokens, DEEP.context_tokens]
    assert [request.context for request in model.requests] == ["budget=100", "budget=400"]
    assert [(call.tenant_id, call.depth) for call in meter.calls] == [(TENANT, "fast"), (TENANT, "deep")]


async def test_escalation_reuses_a_whole_context(caller: Caller) -> None:
    """Escalating reuses a context that already fit whole."""
    model = FakeModel(confidences={"claude-haiku-5-5": deque(["low"])})
    source = ScriptedSource(full_tokens=50)

    analysis = await _service(source, model).explain(caller=caller, kind="trace", subject_id=TRACE_ID, deep=False)

    assert analysis is not None
    assert analysis.escalated
    assert source.budgets == [FAST.context_tokens]


async def test_a_low_confidence_deep_answer_is_returned_as_is(caller: Caller) -> None:
    """A deep answer is final whatever its confidence."""
    model = FakeModel(confidences={"claude-sonnet-5-5": deque(["low"])})

    analysis = await _service(ScriptedSource(), model).explain(
        caller=caller, kind="trace", subject_id=TRACE_ID, deep=True
    )

    assert analysis is not None
    assert analysis.explanation.confidence == "low"
    assert not analysis.escalated
    assert len(model.requests) == 1


async def test_a_missing_subject_is_none_and_not_cached(caller: Caller) -> None:
    """A missing subject is reported each time and never cached."""
    model = FakeModel()
    source = ScriptedSource(missing=True)
    service = _service(source, model)

    for _ in range(2):
        assert await service.explain(caller=caller, kind="trace", subject_id=TRACE_ID, deep=False) is None

    assert model.requests == []
    assert len(source.budgets) == 2


async def test_the_cache_expires_with_the_hour(caller: Caller) -> None:
    """A cached analysis is reused within its hour and recomputed after it."""
    model = FakeModel()
    clock = [NOW]
    service = _service(ScriptedSource(), model, clock=clock)

    await service.explain(caller=caller, kind="trace", subject_id=TRACE_ID, deep=False)
    await service.explain(caller=caller, kind="trace", subject_id=TRACE_ID, deep=False)
    clock[0] = NOW + timedelta(hours=1)
    await service.explain(caller=caller, kind="trace", subject_id=TRACE_ID, deep=False)

    assert len(model.requests) == 2


async def test_fast_and_deep_are_cached_apart(caller: Caller) -> None:
    """A fast analysis does not answer a deep request."""
    model = FakeModel()
    service = _service(ScriptedSource(), model)

    await service.explain(caller=caller, kind="trace", subject_id=TRACE_ID, deep=False)
    await service.explain(caller=caller, kind="trace", subject_id=TRACE_ID, deep=True)

    assert [request.model for request in model.requests] == ["claude-haiku-5-5", "claude-sonnet-5-5"]


async def test_an_unsupported_kind_is_refused(caller: Caller) -> None:
    """A kind with no context source is refused."""
    with pytest.raises(KeyError):
        await _service(ScriptedSource(), FakeModel()).explain(
            caller=caller, kind="error_group", subject_id="g", deep=False
        )


async def test_cost_sums_every_call(caller: Caller) -> None:
    """An escalated analysis costs both of its calls."""
    model = FakeModel(confidences={"claude-haiku-5-5": deque(["low"])})

    analysis = await _service(ScriptedSource(), model).explain(
        caller=caller, kind="trace", subject_id=TRACE_ID, deep=False
    )

    assert analysis is not None
    usage = TokenUsage(input_tokens=1_000, output_tokens=200, cache_read_input_tokens=1_500)
    expected = PRICES["claude-haiku-5-5"].cost(usage) + PRICES["claude-sonnet-5-5"].cost(usage)
    assert analysis.cost_usd == expected


def test_prices_are_per_million_tokens() -> None:
    """Prices apply per million tokens across every usage kind."""
    usage = TokenUsage(
        input_tokens=1_000_000,
        output_tokens=1_000_000,
        cache_read_input_tokens=1_000_000,
        cache_creation_input_tokens=1_000_000,
    )

    assert PRICES["claude-haiku-5-5"].cost(usage) == Decimal("0.735")
    assert PRICES["claude-sonnet-5-5"].cost(usage) == Decimal("14.60")


def test_the_system_prompt_is_long_enough_to_cache() -> None:
    """The system prompt is past the minimum cacheable prefix."""
    assert estimate_tokens(SYSTEM_PROMPT) >= 512


async def test_the_cache_drops_the_least_recently_used(caller: Caller) -> None:
    """Past its bound the cache drops the least recently used analysis."""
    cache = InMemoryAnalysisCache(max_entries=2)
    keys = [CacheKey(tenant_id=TENANT, kind="trace", subject_id=str(i), depth="fast", hour="h") for i in range(3)]
    service = _service(ScriptedSource(), FakeModel())
    analysis = await service.explain(caller=caller, kind="trace", subject_id=TRACE_ID, deep=False)
    assert analysis is not None

    await cache.put(keys[0], analysis)
    await cache.put(keys[1], analysis)
    await cache.get(keys[0])
    await cache.put(keys[2], analysis)

    assert await cache.get(keys[0]) is analysis
    assert await cache.get(keys[1]) is None
    assert await cache.get(keys[2]) is analysis


async def test_the_log_line_keeps_its_usage_readable(caller: Caller, caplog: pytest.LogCaptureFixture) -> None:
    """The deployed formatter masks none of the usage and cost the log line reports."""
    with caplog.at_level(logging.INFO, logger="app.domains.analysis.service"):
        await _service(ScriptedSource(), FakeModel()).explain(
            caller=caller, kind="trace", subject_id=TRACE_ID, deep=False
        )

    [record] = [record for record in caplog.records if record.getMessage() == "Explained a subject"]
    line = JsonFormatter().format(record)
    logged = json.loads(line)
    assert (logged["model_input_size"], logged["model_output_size"]) == (1_000, 200)
    assert "redacted" not in line
