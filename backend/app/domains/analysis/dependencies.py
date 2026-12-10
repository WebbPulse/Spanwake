"""FastAPI dependencies that build the analysis domain's adapters.

Each is cached for the life of the process and overridden in tests. Building any of them makes no
model call, so resolving them while the feature is off is harmless.
"""

from functools import lru_cache
from typing import Annotated

from fastapi import Depends

from app.domains.analysis.anthropic_client import AnthropicModelClient
from app.domains.analysis.memory import InMemoryAnalysisCache, InMemoryUsageMeter
from app.domains.analysis.ports import AnalysisCache, ModelClient, UsageMeter
from app.domains.analysis.service import AnalysisService, Tier
from app.domains.analysis.settings import AnalysisSettings, get_analysis_settings
from app.domains.analysis.trace_source import QueryTraceSource
from app.domains.query.compiler import PartitionWindow
from app.domains.query.dependencies import Clock, get_clock, get_partition_window, get_query_engine, get_scan_meter
from app.domains.query.ports import QueryEngine, ScanMeter


@lru_cache(maxsize=1)
def get_model_client() -> ModelClient:
    """Return the process-wide model client.

    Returns:
        The Anthropic client, which builds its SDK client on first call.
    """
    return AnthropicModelClient()


@lru_cache(maxsize=1)
def get_analysis_cache() -> AnalysisCache:
    """Return the process-wide analysis cache.

    Returns:
        The in-memory cache.
    """
    return InMemoryAnalysisCache()


@lru_cache(maxsize=1)
def get_usage_meter() -> UsageMeter:
    """Return the process-wide usage meter.

    Returns:
        The in-memory meter.
    """
    return InMemoryUsageMeter()


def get_analysis_service(  # noqa: PLR0913
    *,
    settings: Annotated[AnalysisSettings, Depends(get_analysis_settings)],
    engine: Annotated[QueryEngine, Depends(get_query_engine)],
    scan_meter: Annotated[ScanMeter, Depends(get_scan_meter)],
    window: Annotated[PartitionWindow, Depends(get_partition_window)],
    clock: Annotated[Clock, Depends(get_clock)],
    model: Annotated[ModelClient, Depends(get_model_client)],
    cache: Annotated[AnalysisCache, Depends(get_analysis_cache)],
    meter: Annotated[UsageMeter, Depends(get_usage_meter)],
) -> AnalysisService:
    """Assemble the service from the settings, its own adapters and the query domain's.

    Building it makes no model call: the model client opens its connection on first use.

    Args:
        settings: The analysis settings.
        engine: The query engine traces are read through.
        scan_meter: The query domain's scan meter.
        window: The partition window.
        clock: The clock.
        model: The model client.
        cache: The analysis cache.
        meter: The usage meter.

    Returns:
        The service.
    """
    traces = QueryTraceSource(
        engine=engine,
        meter=scan_meter,
        window=window,
        clock=clock,
        poll_attempts=settings.trace_poll_attempts,
        poll_interval_seconds=settings.trace_poll_interval_seconds,
    )
    return AnalysisService(
        sources={"trace": traces},
        model=model,
        cache=cache,
        meter=meter,
        fast=Tier(
            model=settings.fast_model,
            context_tokens=settings.fast_context_tokens,
            max_output_tokens=settings.fast_max_output_tokens,
        ),
        deep=Tier(
            model=settings.deep_model,
            context_tokens=settings.deep_context_tokens,
            max_output_tokens=settings.deep_max_output_tokens,
        ),
        clock=clock,
    )
