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
from e2e.console_stub import FAILED_SPAN_ID, ORG_ID, OTHER_ORG_ID, PAGE_ROWS, PAGES, TRACE_ID, ApiStub

if TYPE_CHECKING:
    from collections.abc import Callable

    from playwright.sync_api import Page, Request
    from webbpulse.e2e import E2EEnvironment

PHONE: Final = {"width": 390, "height": 844}
DESKTOP: Final = {"width": 1280, "height": 800}
CONTACT: Final = "support@spanwake.dev"
TRACE: Final = f"/o/acme?view=trace&trace={TRACE_ID}"
TRACES: Final = "/o/acme?view=traces"
PROJECTS: Final = "/o/acme?view=projects"
LIST_ROWS: Final = ".sw-log__row, .sw-trace-row, .sw-project-link"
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


def _open_phone_navigation(page: Page) -> None:
    """Unfold the navigation at phone width.

    Args:
        page: The page.
    """
    page.set_viewport_size({"width": PHONE["width"], "height": PHONE["height"]})
    page.get_by_role("button", name="Menu").click()


def _scroll_to_end(page: Page) -> None:
    """Bring the end of a list's first page into view.

    Args:
        page: The page.
    """
    page.locator(LIST_ROWS).last.scroll_into_view_if_needed()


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
HELD: Final = ApiStub(pages="held")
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
    Screen("org-not-found", "/o/initech", "[data-testid=page-org-not-found]"),
    Screen("not-found", "/nowhere", "[data-testid=page-not-found]"),
    Screen("phone-navigation", "/", ".sw-sidenav--open", arrange=_open_phone_navigation),
    Screen("logs", "/", ".sw-log__detail", arrange=_open_log),
    Screen("logs-phone-filters", "/", ".sw-search__filters--open", arrange=_open_filters),
    Screen("logs-empty", "/", ".sw-scene, .sw-empty", EMPTY),
    Screen("logs-loading", "/", ".sw-loading", ApiStub("pending")),
    Screen("logs-next-page", "/", ".sw-list-end .sw-loading", HELD, _scroll_to_end),
    Screen("logs-next-page-error", "/", ".sw-error", ApiStub(pages="refused"), _scroll_to_end),
    Screen("logs-error", "/", ".sw-error", FAILING),
    Screen("traces", TRACES, ".sw-trace-row"),
    Screen("traces-phone-filters", TRACES, ".sw-search__filters--open", arrange=_open_trace_filters),
    Screen("traces-empty", TRACES, ".sw-scene", EMPTY),
    Screen("traces-loading", TRACES, ".sw-loading", ApiStub("pending")),
    Screen("traces-next-page", TRACES, ".sw-list-end .sw-loading", HELD, _scroll_to_end),
    Screen("traces-error", TRACES, ".sw-error", FAILING),
    Screen("trace", TRACE, ".sw-trace__logs .sw-log__row"),
    Screen("trace-failed-span", f"{TRACE}&span={FAILED_SPAN_ID}", "[data-testid=span-detail] .sw-log__row"),
    Screen("trace-loading", TRACE, ".sw-loading", ApiStub("pending")),
    Screen("trace-empty", TRACE, ".sw-empty", EMPTY),
    Screen("trace-error", TRACE, ".sw-error", FAILING),
    Screen("projects", PROJECTS, ".sw-project-list"),
    Screen("projects-loading", PROJECTS, ".sw-loading", ApiStub("pending")),
    Screen("projects-next-page", PROJECTS, ".sw-list-end .sw-loading", HELD, _scroll_to_end),
    Screen("projects-empty", PROJECTS, ".sw-projects__list .sw-empty", EMPTY),
    Screen("projects-error", PROJECTS, ".sw-error", FAILING),
    Screen("project-loading", PROJECT, "[aria-label='Loading project']", ApiStub("pending")),
    Screen("project-new-key", PROJECT, ".sw-button--danger", arrange=_mint_and_revoke),
)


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
