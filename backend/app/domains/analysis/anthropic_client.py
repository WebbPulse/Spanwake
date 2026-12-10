"""The model client over the Anthropic API.

The SDK client is built on first use, so a deployment with the feature off never reads an API
key or opens a connection. The static system prompt carries a cache breakpoint, so every call
after the first within five minutes reads it from the prompt cache.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import anthropic
import pydantic

from app.domains.analysis.models import Explanation, TokenUsage
from app.domains.analysis.ports import ModelResult, ModelUnavailableError

if TYPE_CHECKING:
    from collections.abc import Callable

    from app.domains.analysis.models import ModelId


class AnthropicModelClient:
    """Runs explanation calls on the Anthropic Messages API with structured output."""

    def __init__(self, factory: Callable[[], anthropic.AsyncAnthropic] = anthropic.AsyncAnthropic) -> None:
        """Hold the factory that builds the SDK client on first use.

        Args:
            factory: Builds the SDK client; the default reads `ANTHROPIC_API_KEY`.
        """
        self._factory = factory
        self._client: anthropic.AsyncAnthropic | None = None

    def _sdk(self) -> anthropic.AsyncAnthropic:
        """Return the SDK client, building it on first use.

        Returns:
            The SDK client.
        """
        if self._client is None:
            self._client = self._factory()
        return self._client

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
            ModelUnavailableError: When the API fails, the model refuses or stops early, or the output does not parse.
        """
        try:
            response = await self._sdk().messages.parse(
                model=model,
                max_tokens=max_output_tokens,
                thinking={"type": "adaptive"},
                system=[{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
                messages=[{"role": "user", "content": context}],
                output_format=Explanation,
            )
        except (anthropic.APIError, pydantic.ValidationError) as error:
            msg = f"The model call failed: {type(error).__name__}."
            raise ModelUnavailableError(msg) from error
        if response.stop_reason != "end_turn":
            msg = f"The model stopped with {response.stop_reason}."
            raise ModelUnavailableError(msg)
        explanation = response.parsed_output
        if explanation is None:
            msg = "The model returned no explanation."
            raise ModelUnavailableError(msg)
        usage = response.usage
        return ModelResult(
            model=model,
            explanation=explanation,
            usage=TokenUsage(
                input_tokens=usage.input_tokens,
                output_tokens=usage.output_tokens,
                cache_read_input_tokens=usage.cache_read_input_tokens or 0,
                cache_creation_input_tokens=usage.cache_creation_input_tokens or 0,
            ),
        )
