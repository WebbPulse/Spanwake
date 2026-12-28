"""The OpenAPI document declares the identity bearer on exactly the routes the JWT authorizer guards."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Final

import pytest

from app.identity_bearer import IDENTITY_BEARER_SCHEME
from app.wiring import build_app

if TYPE_CHECKING:
    from fastapi.testclient import TestClient

HTTP_METHODS: Final = frozenset({"get", "put", "post", "delete", "patch", "head", "options"})
"""The path item keys that hold an operation."""

PUBLIC_OPERATIONS: Final = frozenset({"GET /", "GET /health"})
"""The operations anyone may call."""

INGEST_OPERATIONS: Final = frozenset({"POST /v1/logs", "POST /v1/traces", "POST /api/{project_id}/envelope"})
"""The operations authenticated by an ingest key, which the gateway serves with no JWT authorizer."""


@pytest.fixture
def document() -> dict[str, Any]:
    """Build the OpenAPI document of the whole surface.

    Returns:
        The document.
    """
    return build_app().openapi()


def _security(document: dict[str, Any]) -> dict[str, list[dict[str, list[str]]]]:
    """Read each operation's security requirements.

    Args:
        document: An OpenAPI document.

    Returns:
        The requirements, empty where none is declared, keyed `METHOD /path`.
    """
    return {
        f"{method.upper()} {path}": operation.get("security", [])
        for path, item in document["paths"].items()
        for method, operation in item.items()
        if method in HTTP_METHODS
    }


def test_every_guarded_operation_declares_the_identity_bearer(document: dict[str, Any]) -> None:
    """Every operation that is neither public nor ingest requires the identity bearer."""
    security = _security(document)
    guarded = security.keys() - PUBLIC_OPERATIONS - INGEST_OPERATIONS

    assert guarded
    assert {key: security[key] for key in guarded} == {key: [{IDENTITY_BEARER_SCHEME: []}] for key in guarded}


@pytest.mark.parametrize("operation", sorted(PUBLIC_OPERATIONS | INGEST_OPERATIONS))
def test_operations_without_an_authorizer_declare_no_security(document: dict[str, Any], operation: str) -> None:
    """The public and ingest operations are served and declare no identity requirement."""
    assert _security(document)[operation] == []


def test_the_scheme_is_published_as_an_http_bearer(document: dict[str, Any]) -> None:
    """The document defines the scheme the guarded operations refer to."""
    scheme = document["components"]["securitySchemes"][IDENTITY_BEARER_SCHEME]

    assert (scheme["type"], scheme["scheme"]) == ("http", "bearer")


@pytest.mark.parametrize("headers", [{}, {"Authorization": "Basic Zm9vOmJhcg=="}])
def test_declaring_the_scheme_refuses_nothing(client: TestClient, headers: dict[str, str]) -> None:
    """A route with no check of its own still answers, so the declaration judges no request."""
    assert client.get("/v1/billing/plan", headers=headers).status_code == 200
