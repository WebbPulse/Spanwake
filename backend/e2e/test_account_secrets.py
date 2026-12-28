"""Check that signing in, signing up, verifying and resetting never expose a password or token.

The API's answers are stubbed in the browser, so the cases need no account and write nothing, and
run on every pull request. The values are made up here.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

import pytest
from playwright.sync_api import expect

from e2e.console_stub import FAKE_SESSION, ApiStub
from e2e.leaks import LeakWatch

if TYPE_CHECKING:
    from playwright.sync_api import Page
    from webbpulse.e2e import E2EEnvironment

EMAIL: Final = "ada@example.test"
TYPED: Final = "made-up passphrase/+1"
LINK_VALUE: Final = "made-up.link/token+1"
LINK_QUERY: Final = "token=made-up.link%2Ftoken%2B1"

ACCEPTED: Final = ApiStub(user="visitor", identity="accepted")
REFUSED: Final = ApiStub(user="visitor", identity="refused")
PENDING: Final = ApiStub(user="visitor", identity="pending")
UNVERIFIED: Final = ApiStub(user="visitor")


@pytest.fixture
def console_url(e2e_env: E2EEnvironment) -> str:
    """Name the console under test.

    Args:
        e2e_env: The environment under test.

    Returns:
        The console's origin.
    """
    return e2e_env.web_base_url.rstrip("/")


@pytest.fixture
def watch(page: Page) -> LeakWatch:
    """Watch the page for the made-up password, link token and session.

    Args:
        page: A fresh page.

    Returns:
        The watch.
    """
    return LeakWatch(page, TYPED, LINK_VALUE, FAKE_SESSION)


@pytest.mark.parametrize("stub", [ACCEPTED, REFUSED, UNVERIFIED], ids=lambda stub: stub.identity)
def test_signing_in_exposes_nothing(page: Page, console_url: str, watch: LeakWatch, stub: ApiStub) -> None:
    """The password and the session stay hidden whether sign-in is accepted, refused or unverified.

    Args:
        page: A fresh page.
        console_url: Where the console is served.
        watch: Watches the page.
        stub: How the API answers.
    """
    stub.install(page)
    page.goto(f"{console_url}/login")
    page.get_by_label("Email").fill(EMAIL)
    page.get_by_label("Password").fill(TYPED)
    page.get_by_role("button", name="Sign in").click()
    settled = page.get_by_role("button", name="Sign out") if stub is ACCEPTED else page.locator(".sw-error")
    expect(settled.first).to_be_visible()
    watch.require_none()


def test_signing_up_exposes_nothing(page: Page, console_url: str, watch: LeakWatch) -> None:
    """The chosen password stays hidden once the account waits for its address to be verified.

    Args:
        page: A fresh page.
        console_url: Where the console is served.
        watch: Watches the page.
    """
    UNVERIFIED.install(page)
    page.goto(f"{console_url}/register")
    page.get_by_label("Email").fill(EMAIL)
    page.get_by_label("Password").fill(TYPED)
    page.get_by_role("button", name="Create account").click()
    expect(page.get_by_role("heading", name="Check your email")).to_be_visible()
    watch.require_none()


@pytest.mark.parametrize("stub", [ACCEPTED, REFUSED], ids=lambda stub: stub.identity)
def test_a_verification_link_exposes_nothing(page: Page, console_url: str, watch: LeakWatch, stub: ApiStub) -> None:
    """The link's token stays out of referrers, storage, the console and the settled address.

    Args:
        page: A fresh page.
        console_url: Where the console is served.
        watch: Watches the page.
        stub: How the API answers.
    """
    stub.install(page)
    page.goto(f"{console_url}/verify-email?{LINK_QUERY}")
    settled = page.get_by_text("Your email address is verified.") if stub is ACCEPTED else page.locator(".sw-error")
    expect(settled).to_be_visible()
    watch.require_none()


@pytest.mark.parametrize("stub", [ACCEPTED, REFUSED], ids=lambda stub: stub.identity)
def test_a_reset_link_exposes_nothing(page: Page, console_url: str, watch: LeakWatch, stub: ApiStub) -> None:
    """The link's token and the new password stay hidden whether the reset is accepted or refused.

    Args:
        page: A fresh page.
        console_url: Where the console is served.
        watch: Watches the page.
        stub: How the API answers.
    """
    stub.install(page)
    page.goto(f"{console_url}/reset-password?{LINK_QUERY}")
    page.get_by_label("New password", exact=True).fill(TYPED)
    page.get_by_label("Repeat the new password").fill(TYPED)
    watch.require_none()
    page.get_by_role("button", name="Change password").click()
    settled = page.get_by_text("Your password is changed.") if stub is ACCEPTED else page.locator(".sw-error")
    expect(settled).to_be_visible()
    watch.require_none()


@pytest.mark.parametrize("path", ["/verify-email", "/reset-password"])
def test_an_opened_link_leaves_the_address_and_history(
    page: Page, console_url: str, watch: LeakWatch, path: str
) -> None:
    """Loading a mailed link rewrites its own history entry, before the token has been answered.

    Args:
        page: A fresh page.
        console_url: Where the console is served.
        watch: Watches the page.
        path: The page the link opens.
    """
    PENDING.install(page)
    page.goto(f"{console_url}/login")
    page.goto(f"{console_url}{path}?{LINK_QUERY}&from=mail")
    expect(page.get_by_role("heading").first).to_be_visible()
    addresses = page.evaluate("() => navigation.entries().map((entry) => entry.url)")
    if addresses != [f"{console_url}/login", f"{console_url}{path}?from=mail"]:
        pytest.fail("The history does not hold exactly the page before and the link without its token.")
    watch.require_none()


def test_the_watch_sees_a_planted_leak(page: Page, console_url: str, watch: LeakWatch) -> None:
    """A secret logged, stored, shown, requested and left in the address is reported by place only.

    Args:
        page: A fresh page.
        console_url: Where the console is served.
        watch: Watches the page.
    """
    UNVERIFIED.install(page)
    page.goto(f"{console_url}/login")
    page.evaluate(
        """([secret, path]) => {
          console.debug(secret);
          localStorage.setItem('planted', secret);
          document.body.append(secret);
          history.replaceState(null, '', `/login?planted=${encodeURIComponent(secret)}`);
          return fetch(path + encodeURIComponent(secret), { referrerPolicy: 'unsafe-url' }).then(() => null);
        }""",
        [TYPED, "/planted?value="],
    )
    found = watch.findings()
    expected = {
        "console output",
        "browser storage",
        "the page's text",
        "the page's address",
        "the browser's history",
        "the URL of GET /planted",
        "the Referer of GET /planted",
    }
    if set(found) != expected:
        pytest.fail(f"The watch reported {found}.")
