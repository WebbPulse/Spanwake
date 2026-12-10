"""The Anthropic model client, over a mock transport: no request leaves the process."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import anthropic
import httpx2
import pytest

from app.domains.analysis.anthropic_client import AnthropicModelClient
from app.domains.analysis.models import TokenUsage
from app.domains.analysis.ports import ModelUnavailableError
from tests.domains.analysis.conftest import explanation

if TYPE_CHECKING:
    from collections.abc import Callable

pytestmark = pytest.mark.anyio


def _message(*, text: str, stop_reason: str = "end_turn") -> dict[str, object]:
    """Build a Messages API response body.

    Args:
        text: The text block's content.
        stop_reason: The stop reason.

    Returns:
        The body.
    """
    return {
        "id": "msg_01",
        "type": "message",
        "role": "assistant",
        "model": "claude-haiku-5-5",
        "content": [{"type": "text", "text": text}],
        "stop_reason": stop_reason,
        "stop_sequence": None,
        "usage": {
            "input_tokens": 1_200,
            "output_tokens": 300,
            "cache_read_input_tokens": 900,
            "cache_creation_input_tokens": None,
        },
    }


def _client(
    handler: Callable[[httpx2.Request], httpx2.Response], built: list[int] | None = None
) -> AnthropicModelClient:
    """Build a model client whose SDK client talks to a mock transport.

    Args:
        handler: Answers each request.
        built: Counts SDK client constructions, when given.

    Returns:
        The model client.
    """

    def factory() -> anthropic.AsyncAnthropic:
        if built is not None:
            built.append(1)
        return anthropic.AsyncAnthropic(
            api_key="test-key",
            max_retries=0,
            http_client=anthropic.DefaultAsyncHttpxClient(transport=httpx2.MockTransport(handler)),
        )

    return AnthropicModelClient(factory)


async def test_parses_the_explanation_and_usage() -> None:
    """The client sends a cached system prompt and structured output, and maps the parsed reply and usage."""
    requests: list[dict[str, object]] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        requests.append(json.loads(request.content))
        return httpx2.Response(200, json=_message(text=explanation("medium").model_dump_json()))

    result = await _client(handler).explain(
        model="claude-haiku-5-5", system="system prompt", context="trace:abc", max_output_tokens=4_000
    )

    assert result.model == "claude-haiku-5-5"
    assert result.explanation == explanation("medium")
    assert result.usage == TokenUsage(input_tokens=1_200, output_tokens=300, cache_read_input_tokens=900)
    body = requests[0]
    assert body["model"] == "claude-haiku-5-5"
    assert body["max_tokens"] == 4_000
    assert body["thinking"] == {"type": "adaptive"}
    assert body["system"] == [{"type": "text", "text": "system prompt", "cache_control": {"type": "ephemeral"}}]
    assert body["messages"] == [{"role": "user", "content": "trace:abc"}]
    assert "output_config" in body


async def test_builds_the_sdk_client_lazily_and_once() -> None:
    """The SDK client is built on the first call, not at construction, and reused after."""
    built: list[int] = []

    def handler(_: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, json=_message(text=explanation().model_dump_json()))

    client = _client(handler, built)
    assert built == []

    for _ in range(2):
        await client.explain(model="claude-haiku-5-5", system="s", context="c", max_output_tokens=100)

    assert built == [1]


@pytest.mark.parametrize("stop_reason", ["refusal", "max_tokens"])
async def test_an_early_stop_is_unavailable(stop_reason: str) -> None:
    """A refusal or a cut-off reply is a model failure."""

    def handler(_: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, json=_message(text=explanation().model_dump_json(), stop_reason=stop_reason))

    with pytest.raises(ModelUnavailableError, match=stop_reason):
        await _client(handler).explain(model="claude-haiku-5-5", system="s", context="c", max_output_tokens=100)


async def test_unparseable_output_is_unavailable() -> None:
    """A reply that does not match the explanation schema is a model failure."""

    def handler(_: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, json=_message(text='{"root_cause": 1}'))

    with pytest.raises(ModelUnavailableError):
        await _client(handler).explain(model="claude-haiku-5-5", system="s", context="c", max_output_tokens=100)


@pytest.mark.parametrize("status_code", [429, 500, 529])
async def test_an_api_error_is_unavailable(status_code: int) -> None:
    """Rate limits, server errors and overload are model failures."""

    def handler(_: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(status_code, json={"type": "error", "error": {"type": "api_error", "message": "no"}})

    with pytest.raises(ModelUnavailableError):
        await _client(handler).explain(model="claude-sonnet-5-5", system="s", context="c", max_output_tokens=100)
