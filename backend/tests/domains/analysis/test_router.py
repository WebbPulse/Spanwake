"""The explain route: the feature flag, authentication, not-found, escalation and caching."""

from __future__ import annotations

from collections import deque
from typing import TYPE_CHECKING

from app.domains.analysis.router import DISABLED_CODE, NOT_FOUND_CODE, UNAVAILABLE_CODE
from app.domains.analysis.settings import AnalysisSettings
from tests.domains.analysis.conftest import BEARER, TENANT, TRACE_ID

if TYPE_CHECKING:
    from collections.abc import Callable

    import pytest
    from fastapi.testclient import TestClient

    from app.domains.analysis.memory import InMemoryUsageMeter
    from tests.domains.analysis.conftest import FakeModel, FakeQueryEngine

ENABLED = AnalysisSettings(enabled=True)
DISABLED = AnalysisSettings(enabled=False)
PATH = f"/v1/orgs/{TENANT}/analysis/traces/{TRACE_ID}/explain"
AUTH = {"Authorization": f"Bearer {BEARER}"}


def test_disabled_answers_503_and_calls_nothing(
    make_client: Callable[[AnalysisSettings], TestClient], model: FakeModel, engine: FakeQueryEngine
) -> None:
    """With the flag off the route answers 503 ANALYSIS_DISABLED and touches neither the store nor the model."""
    response = make_client(DISABLED).post(PATH, headers=AUTH)

    assert response.status_code == 503
    assert response.json()["error_code"] == DISABLED_CODE
    assert model.requests == []
    assert engine.started == []


def test_flag_defaults_off() -> None:
    """Analysis is off unless the environment turns it on."""
    assert AnalysisSettings().enabled is False


def test_flag_reads_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """`ANALYSIS_ENABLED` turns analysis on for one environment."""
    monkeypatch.setenv("ANALYSIS_ENABLED", "true")

    assert AnalysisSettings().enabled is True


def test_requires_a_bearer_token(make_client: Callable[[AnalysisSettings], TestClient], model: FakeModel) -> None:
    """A request without a credential gets 401 before any model call."""
    response = make_client(ENABLED).post(PATH)

    assert response.status_code == 401
    assert model.requests == []


def test_a_caller_outside_the_org_is_refused(
    make_client: Callable[[AnalysisSettings], TestClient], model: FakeModel, engine: FakeQueryEngine
) -> None:
    """A member of one org gets 404 on another's path, before any query or model call."""
    path = f"/v1/orgs/01JF00000000000000000000BB/analysis/traces/{TRACE_ID}/explain"

    response = make_client(ENABLED).post(path, headers=AUTH)

    assert response.status_code == 404
    assert model.requests == []
    assert engine.started == []


def test_rejects_a_malformed_trace_id(make_client: Callable[[AnalysisSettings], TestClient]) -> None:
    """A trace id that is not 32 hex characters is refused with 422."""
    response = make_client(ENABLED).post(f"/v1/orgs/{TENANT}/analysis/traces/not-a-trace/explain", headers=AUTH)

    assert response.status_code == 422


def test_fast_explanation(
    make_client: Callable[[AnalysisSettings], TestClient], model: FakeModel, meter: InMemoryUsageMeter
) -> None:
    """A confident fast answer comes from the fast model alone and is metered as fast."""
    response = make_client(ENABLED).post(PATH, headers=AUTH)

    assert response.status_code == 200
    body = response.json()
    assert body["depth"] == "fast"
    assert body["escalated"] is False
    assert body["explanation"]["confidence"] == "high"
    assert [call["model"] for call in body["calls"]] == ["claude-haiku-5-5"]
    assert body["calls"][0]["input_tokens"] == 2_500
    assert [request.model for request in model.requests] == ["claude-haiku-5-5"]
    assert [(call.depth, call.model) for call in meter.calls] == [("fast", "claude-haiku-5-5")]


def test_low_confidence_escalates_to_the_deep_model(
    make_client: Callable[[AnalysisSettings], TestClient], model: FakeModel, meter: InMemoryUsageMeter
) -> None:
    """A low-confidence fast answer is retried on the deep model, both calls metered."""
    model.confidences["claude-haiku-5-5"] = deque(["low"])

    body = make_client(ENABLED).post(PATH, headers=AUTH).json()

    assert body["depth"] == "deep"
    assert body["escalated"] is True
    assert [call["model"] for call in body["calls"]] == ["claude-haiku-5-5", "claude-sonnet-5-5"]
    assert [(call.depth, call.model) for call in meter.calls] == [
        ("fast", "claude-haiku-5-5"),
        ("deep", "claude-sonnet-5-5"),
    ]


def test_deep_goes_straight_to_the_deep_model(
    make_client: Callable[[AnalysisSettings], TestClient], model: FakeModel
) -> None:
    """`deep=true` skips the fast model."""
    body = make_client(ENABLED).post(PATH, headers=AUTH, params={"deep": "true"}).json()

    assert body["depth"] == "deep"
    assert body["escalated"] is False
    assert [request.model for request in model.requests] == ["claude-sonnet-5-5"]


def test_repeat_requests_are_served_from_the_cache(
    make_client: Callable[[AnalysisSettings], TestClient], model: FakeModel, engine: FakeQueryEngine
) -> None:
    """A repeat request within the hour reads neither the store nor the model."""
    client = make_client(ENABLED)

    first = client.post(PATH, headers=AUTH)
    second = client.post(PATH, headers=AUTH)

    assert first.json() == second.json()
    assert len(model.requests) == 1
    assert len(engine.started) == 1


def test_unknown_trace_answers_404(
    make_client: Callable[[AnalysisSettings], TestClient], model: FakeModel, engine: FakeQueryEngine
) -> None:
    """A trace the tenant has no spans under answers 404 SUBJECT_NOT_FOUND without a model call."""
    engine.rows = []

    response = make_client(ENABLED).post(PATH, headers=AUTH)

    assert response.status_code == 404
    assert response.json()["error_code"] == NOT_FOUND_CODE
    assert model.requests == []


def test_failed_lookup_answers_503(
    make_client: Callable[[AnalysisSettings], TestClient], model: FakeModel, engine: FakeQueryEngine
) -> None:
    """A failed trace lookup answers 503 ANALYSIS_UNAVAILABLE without a model call."""
    engine.states = ["failed"]

    response = make_client(ENABLED).post(PATH, headers=AUTH)

    assert response.status_code == 503
    assert response.json()["error_code"] == UNAVAILABLE_CODE
    assert model.requests == []


def test_model_failure_answers_503(make_client: Callable[[AnalysisSettings], TestClient], model: FakeModel) -> None:
    """A model failure answers 503 ANALYSIS_UNAVAILABLE."""
    model.fail = True

    response = make_client(ENABLED).post(PATH, headers=AUTH)

    assert response.status_code == 503
    assert response.json()["error_code"] == UNAVAILABLE_CODE


def test_context_is_redacted_before_the_model_sees_it(
    make_client: Callable[[AnalysisSettings], TestClient], model: FakeModel
) -> None:
    """Personal data in span attributes is replaced before the model reads the context."""
    make_client(ENABLED).post(PATH, headers=AUTH)

    context = model.requests[0].context
    assert "ada@example.com" not in context
    assert "[EMAIL]" in context
    assert "span:00000000000000b2" in context
