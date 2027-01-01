"""The browser routes the deployed suite declares, and what its redirect checks can prove with them."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from webbpulse.e2e import E2EEnvironment, LoginForm, RouteSpec

from e2e import conftest

CONSOLE_PATHS = Path(__file__).resolve().parents[2] / "frontend" / "src" / "account" / "paths.ts"


@pytest.fixture
def env() -> E2EEnvironment:
    """Describe an environment; the declarations are the same in all of them.

    Returns:
        The environment.
    """
    return E2EEnvironment(
        api_base_url="https://api.example.test",
        web_base_url="https://console.example.test",
        environment="staging",
        api_id="",
        aws_region="us-west-2",
        access_log_group="",
        user_email="",
        user_password="",
        run_id="routes",
    )


@pytest.fixture
def routes(env: E2EEnvironment) -> list[RouteSpec]:
    """Declare the console's routes.

    Args:
        env: The environment.

    Returns:
        The routes.
    """
    return conftest.pytest_e2e_routes(env)


@pytest.fixture
def form(env: E2EEnvironment) -> LoginForm:
    """Declare the console's sign-in form.

    Args:
        env: The environment.

    Returns:
        The form.
    """
    return conftest.pytest_e2e_login_form(env)


def _paths(routes: list[RouteSpec], access: str) -> set[str]:
    """Pick the declared paths with one access level.

    Args:
        routes: The declared routes.
        access: The access level.

    Returns:
        The paths.
    """
    return {route.path for route in routes if route.access == access}


def test_the_guarded_pages_are_declared(routes: list[RouteSpec]) -> None:
    """Each redirect check has the pages its guard covers."""
    assert _paths(routes, "protected") == {"/", "/orgs/first", "/orgs/new"}
    assert _paths(routes, "guest-only") == {"/login", "/register", "/forgot-password"}


def test_every_path_the_console_names_is_declared(routes: list[RouteSpec]) -> None:
    """A page added to the console's own list of paths has to be declared here too."""
    named = set(re.findall(r"^export const \w+_PATH = '([^']+)';$", CONSOLE_PATHS.read_text(), re.MULTILINE))
    assert named
    assert {route.path for route in routes} == named | {"/"}


def test_no_page_already_matches_the_redirect_it_should_make(routes: list[RouteSpec], form: LoginForm) -> None:
    """The plugin compares by prefix, so a page matching its own redirect would pass with no guard."""
    assert not [path for path in _paths(routes, "protected") if path.startswith(form.anonymous_redirect)]
    assert not [path for path in _paths(routes, "guest-only") if path.startswith(form.guest_redirect)]
