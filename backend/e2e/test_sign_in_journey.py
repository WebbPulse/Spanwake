"""The session a password sign-in starts: a reload keeps it, and its token is renewed in time.

The same journey runs against staging and a local stack, with a throwaway user, the real API and
the real issuer. The cases that alter a token run on a local stack only, because the issuer never
answers one that leaves its account out.
"""

from __future__ import annotations

import base64
import json
from dataclasses import dataclass, field
from http import HTTPStatus
from typing import TYPE_CHECKING, Final
from urllib.parse import urlsplit

import pytest
from playwright.sync_api import expect
from webbpulse.e2e.browser import sign_in

from e2e.sign_in import LOCAL

if TYPE_CHECKING:
    from playwright.sync_api import Page, Request, Response, Route
    from webbpulse.e2e import E2EEnvironment, LoginForm
    from webbpulse.e2e.client import E2EClient
    from webbpulse.e2e.ephemeral import EphemeralUser

LOGIN_PATH: Final = "/api/auth/login"
"""Where the console sends an email and password."""

REFRESH_PATH: Final = "/api/auth/refresh"
"""Where the console renews its access token."""

ORGS_PATH: Final = "/v1/orgs"
"""A product route that needs a signed-in user."""

ACCOUNT_UNKNOWN: Final = (
    "Sign-in could not be completed because the account could not be confirmed. Try signing in again."
)
"""What the console says when a token names no account, as `account/session.ts` words it."""

SETTLE_MS: Final = 3000
"""How long a page is watched for loads or calls it should not make."""


@dataclass
class Traffic:
    """What one page has asked for since it was watched.

    Attributes:
        documents: How many times the page itself was loaded.
        paths: The path of every other request, in order.
    """

    documents: int = 0
    paths: list[str] = field(default_factory=list)

    def record(self, request: Request) -> None:
        """Count one request.

        Args:
            request: The request.
        """
        if request.method == "OPTIONS":
            return
        if request.is_navigation_request():
            self.documents += 1
            return
        self.paths.append(urlsplit(request.url).path)

    def count(self, path: str) -> int:
        """Count the requests for one path.

        Args:
            path: The path.

        Returns:
            How many there were.
        """
        return self.paths.count(path)

    def product_calls(self) -> list[str]:
        """List the product requests, which all carry the access token.

        Returns:
            Their paths.
        """
        return [path for path in self.paths if path.startswith("/v1/")]


def watch(page: Page) -> Traffic:
    """Start counting what a page asks for.

    Args:
        page: The page.

    Returns:
        The running count.
    """
    traffic = Traffic()
    page.on("request", traffic.record)
    return traffic


def is_refresh(response: Response) -> bool:
    """Tell the token renewal from any other answer.

    Args:
        response: The answer.

    Returns:
        Whether it answers a renewal.
    """
    return response.request.method == "POST" and urlsplit(response.url).path == REFRESH_PATH


def without_account(token: str) -> str:
    """Take the account out of a token, keeping everything else it says.

    Args:
        token: A signed access token.

    Returns:
        The token without its `sub` claim.
    """
    header, payload, signature = token.split(".")
    claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    del claims["sub"]
    altered = base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=")
    return f"{header}.{altered}.{signature}"


def answer_without_account(route: Route) -> None:
    """Pass a session call to the real API and take the account out of the token it answers.

    Args:
        route: The intercepted call.
    """
    if route.request.method != "POST":
        route.continue_()
        return
    answer = route.fetch()
    body = answer.json()
    body["access_token"] = without_account(body["access_token"])
    route.fulfill(response=answer, json=body)


@pytest.fixture
def local_stack(e2e_env: E2EEnvironment) -> None:
    """Keep a case that alters a token on a local stack.

    Args:
        e2e_env: The environment under test.
    """
    if e2e_env.environment != LOCAL:
        pytest.skip("Only a local stack runs the cases that alter a token.")


def test_a_password_sign_in_survives_a_reload_and_a_renewal(
    page: Page, anon: E2EClient, login_form: LoginForm, e2e_env: E2EEnvironment, sign_in_user: EphemeralUser
) -> None:
    """Sign in through the form, reload, then pass the token's expiry, and stay signed in throughout."""
    page.clock.install()
    traffic = watch(page)
    sign_in(page, login_form, e2e_env, sign_in_user.credentials)
    marker = page.locator(login_form.signed_in_marker)
    loads = traffic.documents

    with page.expect_response(is_refresh) as reloaded:
        page.reload()
    expect(marker).to_be_visible()
    page.wait_for_timeout(SETTLE_MS)
    assert traffic.documents == loads + 1
    assert reloaded.value.status == HTTPStatus.OK
    session = reloaded.value.json()

    with page.expect_response(is_refresh) as renewed:
        page.clock.fast_forward(int(session["expires_in"]) * 1000)
    assert renewed.value.status == HTTPStatus.OK
    renewed_token = renewed.value.json()["access_token"]
    replaced = renewed_token != session["access_token"]
    assert replaced
    accepted = anon.unrecorded(None).with_token(renewed_token).get(ORGS_PATH).status_code
    assert accepted == HTTPStatus.OK

    page.wait_for_timeout(SETTLE_MS)
    expect(marker).to_be_visible()
    expect(page.locator(login_form.submit)).to_have_count(0)
    assert traffic.documents == loads + 1


@pytest.mark.usefixtures("local_stack")
def test_a_sign_in_naming_no_account_is_refused_once(
    page: Page, login_form: LoginForm, sign_in_user: EphemeralUser
) -> None:
    """The form says why, sends nothing with the token, and neither reloads nor retries."""
    page.route(f"**{LOGIN_PATH}", answer_without_account)
    traffic = watch(page)
    page.goto(login_form.path)
    page.fill(login_form.email, sign_in_user.credentials.email)
    page.fill(login_form.password, sign_in_user.credentials.password)
    page.wait_for_timeout(SETTLE_MS)
    renewals = traffic.count(REFRESH_PATH)
    page.click(login_form.submit)

    expect(page.get_by_text(ACCOUNT_UNKNOWN)).to_be_visible()
    page.wait_for_timeout(SETTLE_MS)
    expect(page.locator(login_form.submit)).to_be_visible()
    assert traffic.documents == 1
    assert traffic.count(LOGIN_PATH) == 1
    assert traffic.count(REFRESH_PATH) == renewals
    assert traffic.product_calls() == []


@pytest.mark.usefixtures("local_stack")
def test_a_renewal_naming_no_account_ends_at_sign_in(
    page: Page, login_form: LoginForm, e2e_env: E2EEnvironment, sign_in_user: EphemeralUser
) -> None:
    """A page load whose renewal names no account shows the sign-in page and why, once."""
    sign_in(page, login_form, e2e_env, sign_in_user.credentials)
    page.wait_for_timeout(SETTLE_MS)
    page.route(f"**{REFRESH_PATH}", answer_without_account)
    traffic = watch(page)
    page.reload()

    expect(page.get_by_text(ACCOUNT_UNKNOWN)).to_be_visible()
    page.wait_for_timeout(SETTLE_MS)
    expect(page.locator(login_form.submit)).to_be_visible()
    assert traffic.documents == 1
    assert traffic.count(REFRESH_PATH) == 1
    assert traffic.product_calls() == []
