"""Check every console screen with axe in both themes, and walk the console by keyboard.

The API's answers are stubbed in the browser, so the cases need no account and write nothing,
and run the same against a local stack and a deployed console.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Final, Literal

import pytest
from playwright.sync_api import expect

from e2e.accessibility import blocking_violations, press, require_visible_focus, tab_to
from e2e.console_stub import ORG_ID, OTHER_ORG_ID, PAGE_ROWS, PAGES, TRACE_ID, ApiStub
from e2e.screens import HELD, LIST_ROWS, PHONE, PROJECTS, SCREENS, TRACE, TRACES, VISITOR, Screen

if TYPE_CHECKING:
    from playwright.sync_api import Page, Request

DESKTOP: Final = {"width": 1280, "height": 800}
CONTACT: Final = "support@spanwake.dev"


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
    page.goto(console_url + screen.path)
    screen.arrange(page)
    page.locator(screen.ready).first.wait_for()
    violations = blocking_violations(page)
    if violations:
        pytest.fail("\n".join(violations))


@pytest.mark.parametrize("size", [DESKTOP, PHONE], ids=["desktop", "phone"])
def test_a_visitor_can_reach_the_contact_address(page: Page, console_url: str, size: dict[str, int]) -> None:
    """Find the contact address in the signed-out footer with no mouse, fully inside the screen's width.

    Args:
        page: A fresh page.
        console_url: Where the console is served.
        size: The viewport.
    """
    page.set_viewport_size({"width": size["width"], "height": size["height"]})
    VISITOR.install(page)
    page.goto(f"{console_url}/login")
    contact = page.get_by_role("contentinfo").get_by_role("link", name=CONTACT)
    tab_to(page, contact)
    expect(contact).to_have_attribute("href", f"mailto:{CONTACT}")
    expect(contact).to_be_in_viewport(ratio=1)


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


@pytest.mark.parametrize(("system", "choice"), [("dark", "light"), ("light", "dark")])
def test_chosen_theme_beats_the_system_and_survives_a_reload(
    page: Page, console_url: str, system: Literal["dark", "light"], choice: str
) -> None:
    """Pick the theme the system does not ask for, with no mouse, and find it again after a reload.

    Args:
        page: A fresh page.
        console_url: Where the console is served.
        system: The colour scheme the browser asks for.
        choice: The theme to pick.
    """
    page.emulate_media(color_scheme=system)
    ApiStub().install(page)
    page.goto(f"{console_url}/")
    root = page.locator("html")
    topbar = page.locator(".sw-topbar")
    expect(root).to_have_attribute("data-theme", system)
    before = topbar.evaluate("bar => getComputedStyle(bar).backgroundColor")
    tab_to(page, page.get_by_role("button", name=re.compile(r"^System theme")))
    page.keyboard.press("Enter")
    expect(root).to_have_attribute("data-theme", choice)
    page.reload()
    expect(root).to_have_attribute("data-theme", choice)
    expect(topbar).not_to_have_css("background-color", before)


def test_phone_navigation_works_by_keyboard(page: Page, console_url: str) -> None:
    """Unfold the navigation at phone width, go to the traces and see it fold away, with no mouse.

    Args:
        page: A fresh page.
        console_url: Where the console is served.
    """
    page.set_viewport_size({"width": PHONE["width"], "height": PHONE["height"]})
    ApiStub().install(page)
    page.goto(f"{console_url}/")
    traces = page.get_by_role("link", name="Traces")
    expect(traces).to_be_hidden()
    tab_to(page, page.get_by_role("button", name="Menu"))
    page.keyboard.press("Enter")
    tab_to(page, traces)
    page.keyboard.press("Enter")
    page.get_by_test_id("page-traces").wait_for()
    expect(traces).to_be_hidden()


def test_switching_org_by_keyboard_moves_the_url_and_searches_again(page: Page, console_url: str) -> None:
    """Pick another org at phone width with no mouse, then go back to the first one.

    Args:
        page: A fresh page.
        console_url: Where the console is served.
    """
    page.set_viewport_size({"width": PHONE["width"], "height": PHONE["height"]})
    ApiStub().install(page)
    page.goto(console_url + TRACES)
    page.locator(".sw-trace-row").first.wait_for()
    switcher = page.get_by_role("combobox", name="Org")
    tab_to(page, switcher)
    with page.expect_request(re.compile(f"/v1/orgs/{OTHER_ORG_ID}/query/trace-search$")):
        page.keyboard.type("G")
    expect(page).to_have_url(re.compile(r"/o/globex\?view=traces$"))
    with page.expect_request(re.compile(f"/v1/orgs/{ORG_ID}/query/trace-search$")):
        page.go_back()
    expect(page).to_have_url(re.compile(r"/o/acme\?view=traces$"))
    expect(switcher).to_have_value(ORG_ID)


def test_a_first_org_is_created_by_keyboard(page: Page, console_url: str) -> None:
    """Create a first org with no mouse and land in it at its own URL.

    Args:
        page: A fresh page.
        console_url: Where the console is served.
    """
    ApiStub(user="no-org").install(page)
    page.goto(f"{console_url}/")
    tab_to(page, page.get_by_label("Name", exact=True))
    page.keyboard.type("Initech")
    page.keyboard.press("Enter")
    page.get_by_test_id("page-projects").wait_for()
    expect(page).to_have_url(re.compile(r"/o/initech\?view=projects$"))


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


@pytest.mark.parametrize(
    ("path", "counts"),
    [
        ("/", (r"showing 100$", r"showing 300$")),
        (TRACES, (r"^100\+ matching traces", r"^300 matching traces")),
        (PROJECTS, (r"^100\+ projects$", r"^300 projects$")),
    ],
    ids=["logs", "traces", "projects"],
)
def test_a_list_reads_on_as_it_scrolls_until_its_end(
    page: Page, console_url: str, path: str, counts: tuple[str, str]
) -> None:
    """Hold a list at its first page, then scroll it through all three to its end.

    Args:
        page: A fresh page.
        console_url: Where the console is served.
        path: The list's route.
        counts: The count shown with one page read, and the one at the end.
    """
    first_page, every_page = counts
    content = page.locator("main")
    rows = page.locator(LIST_ROWS)
    HELD.install(page)
    page.goto(console_url + path)
    expect(content.get_by_text(re.compile(first_page)).first).to_be_visible()
    expect(rows).to_have_count(PAGE_ROWS)
    page.unroute_all(behavior="ignoreErrors")
    ApiStub(pages="many").install(page)
    page.reload()
    for pages_read in range(1, PAGES + 1):
        rows.nth(pages_read * PAGE_ROWS - 1).scroll_into_view_if_needed()
    expect(rows).to_have_count(PAGES * PAGE_ROWS)
    expect(page.locator(".sw-list-end")).to_have_count(0)
    expect(content.get_by_text(re.compile(every_page)).first).to_be_visible()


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
