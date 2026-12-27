"""Fixtures the `webbpulse.e2e` plugin cannot know about Spanwake.

The OpenAPI document is built from the same factory the deployed function uses, so it
describes exactly the commit under test. The suite has no Spanwake test user yet, so every case
that signs in, mints a token or writes is skipped in every environment.
"""

from __future__ import annotations

import os
from typing import TYPE_CHECKING, Final

import pytest
from webbpulse.e2e import ExpectVisible, Goto, Journey, RouteSpec

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from webbpulse.e2e import E2EEnvironment

pytest_plugins = ["webbpulse.e2e"]

DOCUMENT_ENVIRONMENT: Final = {
    "TESTING": "1",
    "AWS_DEFAULT_REGION": "us-west-2",
    "DYNAMODB_TABLE_PREFIX": "spanwake-e2e-document",
    "ENVIRONMENT": "test",
    "LOG_LEVEL": "WARNING",
}
"""Settings that let the app factory build without AWS."""

NO_SIGN_IN_REASON: Final = (
    "The suite has no Spanwake test user yet, so there is no one to sign in as and nothing to write."
)

SIGN_IN_FIXTURES: Final = frozenset(
    {"api", "user_session", "stepped_up_session", "credentials", "ephemeral_user", "admin_mint_token", "minted_subject"}
)
"""Plugin fixtures that sign in or mint."""

NO_SIGN_IN_GROUPS: Final = frozenset({"TestIdentity"})
"""Plugin groups that need a test user in the identity service."""

SCHEMA_ONLY_PATHS: Final = frozenset({"/docs", "/docs/oauth2-redirect", "/redoc", "/openapi.json"})
"""Paths FastAPI adds for its own documentation, which the gateway does not route."""


def e2e_openapi_document() -> dict[str, object]:
    """Build the deployed commit's OpenAPI document, read at collection time.

    Returns:
        The document, without FastAPI's own documentation paths.
    """
    for name, value in DOCUMENT_ENVIRONMENT.items():
        os.environ.setdefault(name, value)

    from app.wiring import build_app  # noqa: PLC0415

    document = build_app().openapi()
    paths = {path: item for path, item in document.get("paths", {}).items() if path not in SCHEMA_ONLY_PATHS}
    return {"openapi": "3.1.0", "info": dict(document.get("info", {})), "paths": paths}


@pytest.fixture(scope="session")
def openapi_document() -> Mapping[str, object]:
    """Return the deployed commit's OpenAPI document.

    Returns:
        The document.
    """
    return e2e_openapi_document()


@pytest.fixture(scope="session")
def cors_request_headers() -> tuple[str, ...]:
    """Return the header names `@webbpulse/api-client` sends on a cross-origin request.

    Returns:
        The lower-case header names.
    """
    return ("authorization", "content-type", "x-request-id", "x-retry-attempt")


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    """Skip every plugin case that signs in, mints or writes.

    Args:
        config: The pytest configuration, unused.
        items: The collected cases.
    """
    _ = config
    skip = pytest.mark.skip(reason=NO_SIGN_IN_REASON)
    for item in items:
        group = getattr(getattr(item, "cls", None), "__name__", "")
        fixtures = set(getattr(item, "fixturenames", ()))
        if group in NO_SIGN_IN_GROUPS or fixtures & SIGN_IN_FIXTURES or item.get_closest_marker("e2e_writes"):
            item.add_marker(skip)


def pytest_e2e_cleanup(env: E2EEnvironment, phase: str, created: Sequence[object]) -> None:
    """Clean up nothing, because no case writes.

    Args:
        env: The environment under test, unused.
        phase: The cleanup phase, unused.
        created: What the run created, always empty.
    """
    _ = (env, phase, created)


def pytest_e2e_routes(env: E2EEnvironment) -> list[RouteSpec]:
    """Declare the console's root, which shows a signed-out visitor the sign-in page.

    Args:
        env: The environment under test, unused.

    Returns:
        The console's routes.
    """
    _ = env
    return [RouteSpec(path="/", access="public", root_locator="[data-testid=page-console]")]


def pytest_e2e_journeys(env: E2EEnvironment) -> list[Journey]:
    """Declare the one flow a signed-out visitor takes: opening the console asks them to sign in.

    The shared suite already exempts the 401 the session probe gets on a cold load.

    Args:
        env: The environment under test, unused.

    Returns:
        The journeys.
    """
    _ = env
    return [
        Journey(
            name="a signed-out visitor is asked to sign in",
            signed_in=False,
            steps=[
                Goto("/"),
                ExpectVisible("[data-testid=page-console]"),
                ExpectVisible("form[aria-label='Sign in']"),
            ],
        ),
    ]
