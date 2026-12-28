"""List every state of every console route, for the checks that visit them all."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Final

from e2e.console_stub import FAILED_SPAN_ID, TRACE_ID, ApiStub

if TYPE_CHECKING:
    from collections.abc import Callable

    from playwright.sync_api import Page

PHONE: Final = {"width": 390, "height": 844}
TRACE: Final = f"/o/acme?view=trace&trace={TRACE_ID}"
TRACES: Final = "/o/acme?view=traces"
PROJECTS: Final = "/o/acme?view=projects"
PROJECT: Final = f"{PROJECTS}&project=prj_checkout"
LIST_ROWS: Final = ".sw-log__row, .sw-trace-row, .sw-project-link"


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
