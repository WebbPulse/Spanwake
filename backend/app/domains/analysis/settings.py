"""The analysis domain's own settings, read from `ANALYSIS_`-prefixed environment variables.

The feature is off unless `ANALYSIS_ENABLED` is set, so each environment turns it on separately.
"""

from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.domains.analysis.models import ModelId


class AnalysisSettings(BaseSettings):
    """How explanations run, and whether they run at all.

    Attributes:
        enabled: Whether the explain routes call a model; off by default.
        fast_model: The model every analysis starts on.
        deep_model: The model an escalated or deep analysis runs on.
        fast_context_tokens: The context budget for the fast model.
        deep_context_tokens: The context budget for the deep model.
        fast_max_output_tokens: The output cap for the fast model, thinking included.
        deep_max_output_tokens: The output cap for the deep model, thinking included.
        trace_poll_attempts: How many times to poll a trace lookup before giving up.
        trace_poll_interval_seconds: The wait between trace lookup polls.
    """

    model_config = SettingsConfigDict(env_prefix="ANALYSIS_", case_sensitive=False, extra="ignore")

    enabled: bool = False
    fast_model: ModelId = "claude-haiku-5-5"
    deep_model: ModelId = "claude-sonnet-5-5"
    fast_context_tokens: int = Field(default=20_000, gt=0)
    deep_context_tokens: int = Field(default=40_000, gt=0)
    fast_max_output_tokens: int = Field(default=4_000, gt=0)
    deep_max_output_tokens: int = Field(default=8_000, gt=0)
    trace_poll_attempts: int = Field(default=30, gt=0)
    trace_poll_interval_seconds: float = Field(default=0.5, ge=0)


@lru_cache(maxsize=1)
def get_analysis_settings() -> AnalysisSettings:
    """Return the process-wide analysis settings, built on first use.

    Returns:
        The cached settings.
    """
    return AnalysisSettings()
