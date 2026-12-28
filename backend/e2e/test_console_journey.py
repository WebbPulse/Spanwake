"""Journey through the deployed console: a new user makes an org, a project and a key, then searches.

The browser holds only what a visitor's would: the gate's cookies and its own session. The other
journeys call the API with the gate's header, so only this one proves the console's own requests
pass the gate. It runs on staging only. A production or local run is read-only, which skips every
case marked `e2e_writes`.
"""

from __future__ import annotations

import re
from http import HTTPStatus
from typing import TYPE_CHECKING, Final
from urllib.parse import urlsplit

import pytest
from playwright.sync_api import expect
from webbpulse.e2e import Credentials
from webbpulse.e2e.browser import register_trace_secret, sign_in
from webbpulse.e2e.client import GATE_HEADER

from e2e.query import EXECUTION_SECONDS

if TYPE_CHECKING:
    from collections.abc import Callable

    from playwright.sync_api import Locator, Page, Request
    from webbpulse.e2e import E2EEnvironment, LoginForm

    from e2e.tenant import RunAccount

pytestmark = pytest.mark.e2e_writes

ORGS: Final = "/v1/orgs"
PROJECTS: Final = rf"{ORGS}/[^/]+/projects"
KEYS: Final = rf"{PROJECTS}/[^/]+/api-keys"
LOG_SEARCH: Final = rf"{ORGS}/[^/]+/query/logs"

SEARCH_TIMEOUT_MS: Final = EXECUTION_SECONDS * 1000
"""How long the page may take to show a search's outcome."""


def press(page: Page, button: Locator, path: str, wanted: HTTPStatus) -> None:
    """Press a button and insist on the status of the API request it makes.

    Args:
        page: The page.
        button: The button.
        path: A pattern matching the whole path the button posts to.
        wanted: The one status that is not a failure.
    """
    with page.expect_response(
        lambda response: (
            response.request.method == "POST" and re.fullmatch(path, urlsplit(response.url).path) is not None
        )
    ) as answered:
        button.click()
    if answered.value.status != wanted:
        pytest.fail(f"The console's POST {path} answered {answered.value.status}.", pytrace=False)


def test_a_new_user_sets_up_an_org_and_searches_its_logs(
    page: Page,
    e2e_env: E2EEnvironment,
    login_form: LoginForm,
    console_account: RunAccount,
    mask: Callable[[str], None],
) -> None:
    """Every request the console makes on the way passes the gate on the browser's cookies alone.

    Args:
        page: A fresh page.
        e2e_env: The environment under test.
        login_form: The sign-in form's locators.
        console_account: A user with no org.
        mask: Hides the ingest key in the log.
    """
    sent: list[Request] = []
    page.on("request", sent.append)
    name = console_account.org_slug
    sign_in(page, login_form, e2e_env, Credentials(email=console_account.email, password=console_account.password))

    page.get_by_label("Name", exact=True).fill(name)
    press(page, page.get_by_role("button", name="Create org"), ORGS, HTTPStatus.CREATED)
    page.get_by_test_id("page-projects").wait_for()

    page.get_by_label("New project").fill(name)
    press(page, page.get_by_role("button", name="Create project"), PROJECTS, HTTPStatus.CREATED)
    page.get_by_test_id("project-detail").wait_for()

    page.get_by_label("Key name").fill(name)
    press(page, page.get_by_role("button", name="Mint key"), KEYS, HTTPStatus.CREATED)
    secret = page.get_by_test_id("secret-key").inner_text()
    register_trace_secret(page, secret)
    mask(secret)
    page.get_by_role("button", name="I have copied it").click()

    page.get_by_role("link", name="Logs", exact=True).click()
    page.get_by_label("Message contains").fill(name)
    press(page, page.get_by_role("button", name="Search", exact=True), LOG_SEARCH, HTTPStatus.ACCEPTED)
    expect(page.get_by_text("No logs match this search.")).to_be_visible(timeout=SEARCH_TIMEOUT_MS)

    if any(GATE_HEADER in request.all_headers() for request in sent):
        pytest.fail("The browser sent the gate's header, which no visitor has.", pytrace=False)
