"""Check every console screen with axe in both themes, and walk the console by keyboard.

These cases test the commit's own frontend against stubbed answers, so they run on the local
stack only; a deployed run has no frontend install to serve.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Final, Literal

import pytest
from playwright.sync_api import expect

from e2e.accessibility import blocking_violations, press, require_visible_focus, tab_to
from e2e.console_stub import FAILED_SPAN_ID, TRACE_ID, ApiStub, serve_console

if TYPE_CHECKING:
    from collections.abc import Callable, Generator

    from playwright.sync_api import Page
    from webbpulse.e2e import E2EEnvironment

PHONE: Final = {"width": 390, "height": 844}
TRACE: Final = f"?view=trace&trace={TRACE_ID}"
PROJECT: Final = "?view=projects&org=acme&project=prj_checkout"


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


def _submit_bad_org(page: Page) -> None:
    """Submit an org id the form refuses.

    Args:
        page: The page.
    """
    page.get_by_label("Org id").fill("not an org")
    page.get_by_role("button", name="Open org").click()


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
        query: The route's query string.
        ready: The selector that shows the state has rendered.
        stub: How the API answers.
        arrange: What to do on the page before checking it.
    """

    name: str
    query: str
    ready: str
    stub: ApiStub = field(default_factory=ApiStub)
    arrange: Callable[[Page], None] = _stay


EMPTY: Final = ApiStub("empty")
FAILING: Final = ApiStub("failing")
SCREENS: Final = (
    Screen("logs", "", ".sw-log__detail", arrange=_open_log),
    Screen("logs-phone-filters", "", ".sw-search__filters--open", arrange=_open_filters),
    Screen("logs-empty", "", ".sw-scene, .sw-empty", EMPTY),
    Screen("logs-loading", "", ".sw-loading", ApiStub("pending")),
    Screen("logs-error", "", ".sw-error", FAILING),
    Screen("trace", TRACE, ".sw-trace__logs .sw-log__row"),
    Screen("trace-failed-span", f"{TRACE}&span={FAILED_SPAN_ID}", "[data-testid=span-detail] .sw-log__row"),
    Screen("trace-empty", TRACE, ".sw-empty", EMPTY),
    Screen("trace-error", TRACE, ".sw-error", FAILING),
    Screen("org-picker", "?view=projects", ".sw-error", arrange=_submit_bad_org),
    Screen("projects", "?view=projects&org=acme", ".sw-project-list"),
    Screen("projects-empty", "?view=projects&org=acme", ".sw-projects__list .sw-empty", EMPTY),
    Screen("projects-error", "?view=projects&org=acme", ".sw-error", FAILING),
    Screen("project-new-key", PROJECT, ".sw-button--danger", arrange=_mint_and_revoke),
)


@pytest.fixture(scope="module")
def console_url(e2e_env: E2EEnvironment) -> Generator[str]:
    """Serve the commit's own console.

    Args:
        e2e_env: The environment under test.

    Yields:
        The URL the console opens at.
    """
    if not e2e_env.is_local:
        pytest.skip("The console harness is served from the frontend install, which only a local run has.")
    yield from serve_console()


@pytest.mark.parametrize("theme", ["dark", "light"])
@pytest.mark.parametrize("screen", SCREENS, ids=lambda screen: screen.name)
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
    page.goto(console_url + screen.query)
    screen.arrange(page)
    page.locator(screen.ready).first.wait_for()
    violations = blocking_violations(page)
    if violations:
        pytest.fail("\n".join(violations))


@pytest.mark.parametrize("theme", ["dark", "light"])
def test_signed_out_console_has_no_blocking_violation(
    page: Page, e2e_env: E2EEnvironment, theme: Literal["dark", "light"]
) -> None:
    """The built console passes axe as a signed-out visitor sees it, wherever it is served.

    Args:
        page: A fresh page.
        e2e_env: The environment under test.
        theme: The colour scheme the browser asks for.
    """
    page.emulate_media(color_scheme=theme, reduced_motion="reduce")
    page.goto(f"{e2e_env.web_base_url}/")
    page.get_by_test_id("page-console").wait_for()
    violations = blocking_violations(page)
    if violations:
        pytest.fail("\n".join(violations))


def test_log_search_works_by_keyboard(page: Page, console_url: str) -> None:
    """Search, filter, zoom the chart, read a record and open its trace with no mouse.

    Args:
        page: A fresh page.
        console_url: Where the console is served.
    """
    ApiStub().install(page)
    page.goto(console_url)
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
    """Open an org and a project, mint a key, dismiss it and revoke one with no mouse.

    Args:
        page: A fresh page.
        console_url: Where the console is served.
    """
    ApiStub().install(page)
    page.goto(f"{console_url}?view=projects")
    tab_to(page, page.get_by_label("Org id"))
    page.keyboard.type("acme")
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
