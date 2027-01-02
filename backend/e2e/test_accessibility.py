"""Check every console screen with axe in both themes, and walk the console by keyboard.

The API's answers are stubbed in the browser, so the cases need no account and write nothing,
and run the same against a local stack and a deployed console.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Final, Literal

import pytest
from playwright.sync_api import expect

from e2e.accessibility import blocking_violations, press, require_visible_focus, tab_to
from e2e.console_stub import FAILED_SPAN_ID, ORG_ID, TRACE_ID, ApiStub

if TYPE_CHECKING:
    from collections.abc import Callable

    from playwright.sync_api import Page, Request
    from webbpulse.e2e import E2EEnvironment

PHONE: Final = {"width": 390, "height": 844}
TRACE: Final = f"/?view=trace&trace={TRACE_ID}"
TRACES: Final = "/?view=traces"
PROJECTS: Final = f"/?view=projects&org={ORG_ID}"
PROJECT: Final = f"{PROJECTS}&project=prj_checkout"


def _stay(page: Page) -> None:
    """Leave the screen as it loaded.

    Args:
        page: The page, unused.
    """
    _ = page


def _open_log(page: Page) -> None:
    """Expand the newest log record.

    Args:
        page: The page.
    """
    page.locator(".sw-log__row").first.click()


def _open_filters(page: Page) -> None:
    """Show the phone layout's filters, with one severity picked.

    Args:
        page: The page.
    """
    page.set_viewport_size({"width": PHONE["width"], "height": PHONE["height"]})
    page.get_by_role("button", name="Filters").click()
    page.get_by_text("ERROR", exact=True).first.click()


def _open_trace_filters(page: Page) -> None:
    """Show the phone layout's trace filters, with a duration range the form refuses.

    Args:
        page: The page.
    """
    page.set_viewport_size({"width": PHONE["width"], "height": PHONE["height"]})
    page.get_by_role("button", name="Filters").click()
    page.get_by_text("Errors only", exact=True).click()
    page.get_by_label("Min duration (ms)").fill("20")
    page.get_by_label("Max duration (ms)").fill("10")
    page.get_by_role("button", name="Search", exact=True).click()
    page.get_by_role("alert").wait_for()


def _sign_in_unverified(page: Page) -> None:
    """Sign in to an account whose address is not verified, which offers a new link.

    Args:
        page: The page.
    """
    page.get_by_label("Email").fill("ada@example.test")
    page.get_by_label("Password").fill("placeholder")
    page.get_by_role("button", name="Sign in").click()


def _sign_up(page: Page) -> None:
    """Create an account, which then waits for its address to be verified.

    Args:
        page: The page.
    """
    page.get_by_label("Email").fill("ada@example.test")
    page.get_by_label("Password").fill("placeholder")
    page.get_by_role("button", name="Create account").click()


def _sign_up_and_resend(page: Page) -> None:
    """Ask for another verification link after signing up, which starts the cooldown.

    Args:
        page: The page.
    """
    _sign_up(page)
    page.get_by_role("button", name="Send a new link").click()


def _request_reset(page: Page) -> None:
    """Ask for a password reset link.

    Args:
        page: The page.
    """
    page.get_by_label("Email").fill("ada@example.test")
    page.get_by_role("button", name="Send a reset link").click()


def _choose_password(page: Page) -> None:
    """Submit a new password through a reset link.

    Args:
        page: The page.
    """
    page.get_by_label("New password", exact=True).fill("placeholder")
    page.get_by_label("Repeat the new password").fill("placeholder")
    page.get_by_role("button", name="Change password").click()


def _choose_different_passwords(page: Page) -> None:
    """Submit a new password whose repeat does not match.

    Args:
        page: The page.
    """
    page.get_by_label("New password", exact=True).fill("placeholder")
    page.get_by_label("Repeat the new password").fill("something else")
    page.get_by_role("button", name="Change password").click()


def _submit_bad_org(page: Page) -> None:
    """Submit an org short name the form refuses.

    Args:
        page: The page.
    """
    page.get_by_label("Name", exact=True).fill("Acme")
    page.get_by_label("Short name").fill("Not a slug!")
    page.get_by_role("button", name="Create org").click()


def _mint_and_revoke(page: Page) -> None:
    """Show a new key's one-time reveal beside a revoke confirmation.

    Args:
        page: The page.
    """
    page.get_by_role("button", name="Mint key").click()
    page.get_by_test_id("one-time-key").wait_for()
    page.get_by_role("button", name="Revoke", exact=True).click()


@dataclass(frozen=True)
class Screen:
    """One state of one console route.

    Attributes:
        name: The test id.
        path: The route's path and query string.
        ready: The selector that shows the state has rendered.
        stub: How the API answers.
        arrange: What to do on the page before checking it.
    """

    name: str
    path: str
    ready: str
    stub: ApiStub = field(default_factory=ApiStub)
    arrange: Callable[[Page], None] = _stay


EMPTY: Final = ApiStub("empty")
FAILING: Final = ApiStub("failing")
VISITOR: Final = ApiStub(user="visitor")
SCREENS: Final = (
    Screen("sign-in", "/login?notice=verified", "form[aria-label='Sign in']", VISITOR),
    Screen("sign-in-unverified", "/login", "form + form", VISITOR, _sign_in_unverified),
    Screen("sign-up", "/register", ".sw-account__form", VISITOR),
    Screen("forgot-password", "/forgot-password", ".sw-account__form", VISITOR),
    Screen("reset-password", "/reset-password?token=placeholder", ".sw-account__form", VISITOR),
    Screen("reset-password-incomplete", "/reset-password", ".sw-error", VISITOR),
    Screen("verify-email-refused", "/verify-email?token=placeholder", ".sw-error", VISITOR),
    Screen("first-org", "/", ".sw-error", ApiStub(user="no-org"), _submit_bad_org),
    Screen("new-org", "/orgs/new", ".sw-account__form"),
    Screen("orgs-unavailable", "/", ".sw-error", ApiStub(user="orgs-refused")),
    Screen("org-not-found", "/?view=projects&org=01JABCDEFGHJKMNPQRSTVWXYZ2", "[data-testid=page-org-not-found]"),
    Screen("logs", "/", ".sw-log__detail", arrange=_open_log),
    Screen("logs-phone-filters", "/", ".sw-search__filters--open", arrange=_open_filters),
    Screen("logs-empty", "/", ".sw-scene, .sw-empty", EMPTY),
    Screen("logs-loading", "/", ".sw-loading", ApiStub("pending")),
    Screen("logs-error", "/", ".sw-error", FAILING),
    Screen("traces", TRACES, ".sw-trace-row"),
    Screen("traces-phone-filters", TRACES, ".sw-search__filters--open", arrange=_open_trace_filters),
    Screen("traces-empty", TRACES, ".sw-scene", EMPTY),
    Screen("traces-loading", TRACES, ".sw-loading", ApiStub("pending")),
    Screen("traces-error", TRACES, ".sw-error", FAILING),
    Screen("trace", TRACE, ".sw-trace__logs .sw-log__row"),
    Screen("trace-failed-span", f"{TRACE}&span={FAILED_SPAN_ID}", "[data-testid=span-detail] .sw-log__row"),
    Screen("trace-empty", TRACE, ".sw-empty", EMPTY),
    Screen("trace-error", TRACE, ".sw-error", FAILING),
    Screen("projects", PROJECTS, ".sw-project-list"),
    Screen("projects-empty", PROJECTS, ".sw-projects__list .sw-empty", EMPTY),
    Screen("projects-error", PROJECTS, ".sw-error", FAILING),
    Screen("project-new-key", PROJECT, ".sw-button--danger", arrange=_mint_and_revoke),
)

REFUSED: Final = ApiStub(user="visitor", identity="refused")
UNREACHABLE: Final = ApiStub(user="visitor", identity="unreachable")
CONFIRMING: Final = ApiStub(user="visitor", identity="pending")
RESET_LINK: Final = "/reset-password?token=placeholder"
ACCOUNT_SCREENS: Final = (
    Screen("sign-in-refused", "/login", ".sw-error", REFUSED, _sign_in_unverified),
    Screen("sign-in-after-reset", "/login?notice=reset", "[role=status]", VISITOR),
    Screen("sign-up-check-email", "/register", "[role=status]", VISITOR, _sign_up),
    Screen("sign-up-link-resent", "/register", ".sw-muted", VISITOR, _sign_up_and_resend),
    Screen("reset-requested", "/forgot-password", "[role=status]", VISITOR, _request_reset),
    Screen("reset-passwords-differ", RESET_LINK, ".sw-error", VISITOR, _choose_different_passwords),
    Screen("reset-link-refused", RESET_LINK, ".sw-error", REFUSED, _choose_password),
    Screen("verify-email-confirming", "/verify-email?token=placeholder", ".sw-loading", CONFIRMING),
    Screen("verify-email-unreachable", "/verify-email?token=placeholder", ".sw-error button", UNREACHABLE),
)
"""What the account screens show once something has been submitted or a link opened."""


@pytest.fixture
def console_url(e2e_env: E2EEnvironment) -> str:
    """Name the console under test.

    Args:
        e2e_env: The environment under test.

    Returns:
        The console's origin.
    """
    return e2e_env.web_base_url.rstrip("/")


@pytest.mark.parametrize("theme", ["dark", "light"])
@pytest.mark.parametrize("screen", [*SCREENS, *ACCOUNT_SCREENS], ids=lambda screen: screen.name)
def test_screen_has_no_blocking_violation(
    page: Page, console_url: str, screen: Screen, theme: Literal["dark", "light"]
) -> None:
    """Every screen passes axe with nothing serious or critical, in both themes.

    Args:
        page: A fresh page.
        console_url: Where the console is served.
        screen: The screen to check.
        theme: The colour scheme the browser asks for.
    """
    page.emulate_media(color_scheme=theme, reduced_motion="reduce")
    screen.stub.install(page)
    page.goto(console_url + screen.path)
    screen.arrange(page)
    page.locator(screen.ready).first.wait_for()
    violations = blocking_violations(page)
    if violations:
        pytest.fail("\n".join(violations))


@pytest.mark.parametrize(
    "screen",
    [screen for screen in (*SCREENS, *ACCOUNT_SCREENS) if screen.stub.user == "visitor"],
    ids=lambda screen: screen.name,
)
def test_account_screen_fits_a_phone(page: Page, console_url: str, screen: Screen) -> None:
    """Every account screen passes axe at phone width and needs no sideways scrolling.

    Args:
        page: A fresh page.
        console_url: Where the console is served.
        screen: The screen to check.
    """
    page.set_viewport_size({"width": PHONE["width"], "height": PHONE["height"]})
    page.emulate_media(reduced_motion="reduce")
    screen.stub.install(page)
    page.goto(console_url + screen.path)
    screen.arrange(page)
    page.locator(screen.ready).first.wait_for()
    width = page.evaluate("() => document.documentElement.scrollWidth")
    if width > PHONE["width"]:
        pytest.fail(f"The screen is {width}px wide on a {PHONE['width']}px phone.")
    violations = blocking_violations(page)
    if violations:
        pytest.fail("\n".join(violations))


def test_password_reset_works_by_keyboard(page: Page, console_url: str) -> None:
    """Choose a new password through a reset link and land on sign in, with no mouse.

    Args:
        page: A fresh page.
        console_url: Where the console is served.
    """
    ApiStub(user="visitor", identity="accepted").install(page)
    page.goto(console_url + RESET_LINK)
    tab_to(page, page.get_by_label("New password", exact=True))
    page.keyboard.type("placeholder")
    tab_to(page, page.get_by_label("Repeat the new password"))
    page.keyboard.type("placeholder")
    page.keyboard.press("Enter")
    expect(page.get_by_role("status")).to_contain_text("Your password is changed.")
    tab_to(page, page.get_by_label("Email"))


def test_sign_in_works_by_keyboard(page: Page, console_url: str) -> None:
    """Fill in and submit the sign-in form, then ask for a new link, with no mouse.

    Args:
        page: A fresh page.
        console_url: Where the console is served.
    """
    VISITOR.install(page)
    page.goto(console_url)
    tab_to(page, page.get_by_label("Email"))
    page.keyboard.type("ada@example.test")
    tab_to(page, page.get_by_label("Password"))
    page.keyboard.type("placeholder")
    page.keyboard.press("Enter")
    resend = page.locator("form + form")
    tab_to(page, resend.get_by_role("button"))
    with page.expect_request(re.compile("/api/auth/verify-email$")):
        page.keyboard.press("Enter")


def test_log_search_works_by_keyboard(page: Page, console_url: str) -> None:
    """Search, filter, zoom the chart, read a record and open its trace with no mouse.

    Args:
        page: A fresh page.
        console_url: Where the console is served.
    """
    ApiStub().install(page)
    page.goto(f"{console_url}/")
    tab_to(page, page.get_by_label("Message contains"))
    page.keyboard.type("payment")
    tab_to(page, page.get_by_role("checkbox", name="ERROR"))
    press(page, "Space")
    tab_to(page, page.get_by_role("button", name="Search"))
    page.keyboard.press("Enter")
    expect(page).to_have_url(re.compile("q=payment"))
    tab_to(page, page.get_by_test_id("histogram-plot"))
    press(page, "ArrowRight")
    expect(page.get_by_test_id("histogram-readout")).to_contain_text("240 logs")
    page.keyboard.press("Enter")
    expect(page).to_have_url(re.compile("since="))
    rows = page.locator(".sw-log__row")
    tab_to(page, rows.first)
    press(page, "ArrowDown")
    expect(rows.nth(1)).to_be_focused()
    press(page, "Enter")
    tab_to(page, page.get_by_role("link", name="Open trace"))
    page.keyboard.press("Enter")
    page.get_by_test_id("page-trace").wait_for()


def _searches_failed_checkouts(request: Request) -> bool:
    """Tell whether a request searches for checkout's failed traces.

    Args:
        request: A request the page made.

    Returns:
        Whether it is a trace search with both filters set.
    """
    sent = request.post_data or ""
    return request.url.endswith("/query/trace-search") and '"services":["checkout"]' in sent and '"error":true' in sent


def test_trace_list_opens_a_waterfall_and_returns_by_keyboard(page: Page, console_url: str) -> None:
    """Filter the trace list, open a trace, select a span and go back to the same list with no mouse.

    Args:
        page: A fresh page.
        console_url: Where the console is served.
    """
    ApiStub().install(page)
    page.goto(f"{console_url}{TRACES}&service=checkout")
    rows = page.locator(".sw-trace-row")
    rows.first.wait_for()
    tab_to(page, page.get_by_role("checkbox", name="Errors only"))
    press(page, "Space")
    tab_to(page, page.get_by_role("button", name="Search", exact=True))
    with page.expect_request(_searches_failed_checkouts):
        page.keyboard.press("Enter")
    expect(page).to_have_url(re.compile("errors=1"))
    filtered = page.url
    tab_to(page, rows.first)
    press(page, "ArrowDown")
    expect(rows.nth(1)).to_be_focused()
    page.keyboard.press("Enter")
    page.get_by_test_id("page-trace").wait_for()
    expect(page).to_have_url(re.compile(f"trace={TRACE_ID}"))
    spans = page.locator(".sw-span")
    tab_to(page, spans.first)
    page.keyboard.press("Enter")
    page.get_by_test_id("span-detail").wait_for()
    page.get_by_role("link", name="← Traces").focus()
    page.keyboard.press("Enter")
    expect(page).to_have_url(filtered)
    expect(rows).to_have_count(2)


def test_waterfall_and_error_detail_work_by_keyboard(page: Page, console_url: str) -> None:
    """Move through the waterfall, open the failed span and read its error and logs with no mouse.

    Args:
        page: A fresh page.
        console_url: Where the console is served.
    """
    ApiStub().install(page)
    page.goto(console_url + TRACE)
    spans = page.locator(".sw-span")
    tab_to(page, spans.first)
    press(page, "ArrowDown")
    expect(spans.nth(1)).to_be_focused()
    page.keyboard.press("Enter")
    detail = page.get_by_test_id("span-detail")
    expect(detail).to_contain_text("The bank did not answer.")
    require_visible_focus(page)
    tab_to(page, detail.locator(".sw-log__row").first)
    press(page, "Enter")
    expect(detail.locator(".sw-log__detail")).to_be_visible()


def test_project_keys_work_by_keyboard(page: Page, console_url: str) -> None:
    """Open the projects and one of them, mint a key, dismiss it and revoke one with no mouse.

    Args:
        page: A fresh page.
        console_url: Where the console is served.
    """
    ApiStub().install(page)
    page.goto(f"{console_url}/")
    tab_to(page, page.get_by_role("link", name="Projects"))
    page.keyboard.press("Enter")
    tab_to(page, page.get_by_role("link", name="checkout-api"))
    page.keyboard.press("Enter")
    tab_to(page, page.get_by_role("button", name="Mint key"))
    page.keyboard.press("Enter")
    tab_to(page, page.get_by_role("button", name="I have copied it"))
    page.keyboard.press("Enter")
    expect(page.get_by_test_id("one-time-key")).to_be_hidden()
    tab_to(page, page.get_by_role("button", name="Revoke", exact=True))
    page.keyboard.press("Enter")
    tab_to(page, page.get_by_role("button", name="Confirm revoke"))
    with page.expect_request(lambda request: request.method == "DELETE"):
        page.keyboard.press("Enter")
