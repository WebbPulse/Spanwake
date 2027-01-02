"""The app itself refuses unauthenticated callers, with the identity routes off and no authorizer in front.

Production serves these routes with no gateway authorizer while `identity_jwt_enabled` is false,
so each route's own caller dependency is the only check on it.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

import pytest
from fastapi import status

from app.settings import get_settings, reset_settings_cache

if TYPE_CHECKING:
    from fastapi.testclient import TestClient

ORG: Final = "/v1/orgs/01JF00000000000000000000CA"
"""A well-formed org path."""

PROJECT: Final = f"{ORG}/projects/01JF00000000000000000000CB"
"""A well-formed project path."""

GROUP: Final = f"{ORG}/error-groups/{'a' * 32}"
"""A well-formed error group path."""

PROTECTED_REQUESTS: Final = (
    ("GET", "/v1/me"),
    ("POST", "/v1/query/logs"),
    ("POST", "/v1/query/traces"),
    ("POST", "/v1/query/histograms"),
    ("POST", "/v1/query/errors"),
    ("POST", "/v1/query/latency"),
    ("POST", "/v1/query/trace-search"),
    ("GET", "/v1/query/some-query"),
    ("GET", "/v1/query/some-query/results"),
    ("POST", f"/v1/analysis/traces/{'a' * 32}/explain"),
    ("POST", f"{ORG}/query/logs"),
    ("POST", f"{ORG}/query/traces"),
    ("POST", f"{ORG}/query/histograms"),
    ("POST", f"{ORG}/query/errors"),
    ("POST", f"{ORG}/query/latency"),
    ("POST", f"{ORG}/query/trace-search"),
    ("GET", f"{ORG}/query/some-query"),
    ("GET", f"{ORG}/query/some-query/results"),
    ("POST", f"{ORG}/analysis/traces/{'a' * 32}/explain"),
    ("POST", "/v1/orgs"),
    ("GET", ORG),
    ("PATCH", ORG),
    ("DELETE", ORG),
    ("GET", f"{ORG}/usage"),
    ("POST", f"{ORG}/projects"),
    ("GET", f"{ORG}/projects"),
    ("GET", PROJECT),
    ("POST", f"{PROJECT}/api-keys"),
    ("GET", f"{PROJECT}/api-keys"),
    ("POST", f"{PROJECT}/api-keys/some-key/rotate"),
    ("DELETE", f"{PROJECT}/api-keys/some-key"),
    ("GET", f"{ORG}/error-groups"),
    ("GET", GROUP),
    ("PATCH", GROUP),
    ("GET", f"{GROUP}/hourly"),
    ("GET", f"{ORG}/catalog"),
    ("GET", f"{ORG}/saved-searches"),
    ("POST", f"{ORG}/saved-searches"),
    ("GET", f"{ORG}/saved-searches/some-search"),
    ("PATCH", f"{ORG}/saved-searches/some-search"),
    ("DELETE", f"{ORG}/saved-searches/some-search"),
    ("GET", f"{ORG}/alert-rules"),
    ("POST", f"{ORG}/alert-rules"),
    ("GET", f"{ORG}/alert-rules/some-rule"),
    ("PATCH", f"{ORG}/alert-rules/some-rule"),
    ("DELETE", f"{ORG}/alert-rules/some-rule"),
    ("PUT", f"{ORG}/alert-rules/some-rule/mute"),
    ("GET", f"{ORG}/alert-rules/some-rule/firings"),
    ("GET", f"{ORG}/integrations"),
    ("POST", f"{ORG}/integrations/webhooks"),
    ("POST", f"{ORG}/integrations/oauth/start"),
    ("POST", f"{ORG}/integrations/oauth/complete"),
    ("GET", f"{ORG}/integrations/some-connection"),
    ("POST", f"{ORG}/integrations/some-connection/test"),
    ("DELETE", f"{ORG}/integrations/some-connection"),
)
"""One request per route the identity authorizer guards, retired paths included, except the public price list."""


@pytest.mark.parametrize("identity_enabled", [None, "false"], ids=["unset", "false"])
@pytest.mark.parametrize("headers", [{}, {"Authorization": "Bearer unverified"}], ids=["none", "unverified"])
@pytest.mark.parametrize(("method", "path"), PROTECTED_REQUESTS)
def test_a_caller_without_verified_claims_is_refused_while_identity_is_disabled(  # noqa: PLR0913
    *,
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    method: str,
    path: str,
    headers: dict[str, str],
    identity_enabled: str | None,
) -> None:
    """A protected route answers 401 when no authorizer verified the caller."""
    if identity_enabled is None:
        monkeypatch.delenv("IDENTITY_ENABLED", raising=False)
    else:
        monkeypatch.setenv("IDENTITY_ENABLED", identity_enabled)
    reset_settings_cache()

    response = client.request(method, path, headers=headers)

    assert get_settings().identity_enabled is False
    assert response.status_code == status.HTTP_401_UNAUTHORIZED
