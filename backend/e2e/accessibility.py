"""Run axe-core against a console page, and check that keyboard focus can be seen.

A violation is reported by its rule, impact, help text and the CSS selectors of the elements
it found, never by their HTML, so a report can be printed in CI without echoing what a page
showed.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

import pytest
from axe_playwright_python.sync_playwright import Axe
from pydantic import BaseModel, TypeAdapter

if TYPE_CHECKING:
    from playwright.sync_api import Locator, Page

BLOCKING_IMPACTS: Final = frozenset({"serious", "critical"})
"""The axe impacts that fail a screen."""

MAX_TAB_STOPS: Final = 60
"""How many Tab presses a walk makes before it calls a control unreachable."""

FOCUS_PROBLEM_SCRIPT: Final = """() => {
  const focused = document.activeElement;
  if (focused === null || focused === document.body) return null;
  const shown = focused.matches('.sw-visually-hidden') ? focused.closest('label') : focused;
  const name = `${shown.tagName.toLowerCase()}.${shown.className} "${shown.textContent.slice(0, 40)}"`;
  const style = getComputedStyle(shown);
  const width = parseFloat(style.outlineWidth);
  if (style.outlineStyle === 'none' || width < 2) return `${name} shows no focus outline`;
  const reach = Math.max(0, width + parseFloat(style.outlineOffset));
  const box = shown.getBoundingClientRect();
  for (let parent = shown.parentElement; parent !== null; parent = parent.parentElement) {
    if (getComputedStyle(parent).overflow === 'visible') continue;
    const clip = parent.getBoundingClientRect();
    const across = box.left - reach < clip.left || box.right + reach > clip.right;
    const down = box.top - reach < clip.top || box.bottom + reach > clip.bottom;
    if (across || down) {
      return `${name} has its focus outline clipped by .${parent.className}`;
    }
  }
  return null;
}"""
"""Describes what hides the focused element's outline, or answers null when nothing does."""


class _Node(BaseModel):
    """One element a rule flagged, as axe reports it."""

    target: list[str | list[str]]


class _Violation(BaseModel):
    """One failed rule, as axe reports it."""

    id: str
    impact: str | None
    help: str
    nodes: list[_Node]


_VIOLATIONS: Final = TypeAdapter(list[_Violation])


def blocking_violations(page: Page) -> list[str]:
    """Run every axe rule against the page as it stands.

    Args:
        page: The page, already showing the state to check.

    Returns:
        One line per serious or critical violation, empty when the page passes.
    """
    results = Axe().run(page, options={"resultTypes": ["violations"]})
    return [
        f"{violation.id} ({violation.impact}) {violation.help}: "
        + ", ".join(str(target) for node in violation.nodes for target in node.target)
        for violation in _VIOLATIONS.validate_python(results.response["violations"])
        if violation.impact in BLOCKING_IMPACTS
    ]


def require_visible_focus(page: Page) -> None:
    """Fail the test when the focused element's outline is missing or clipped.

    Args:
        page: The page.
    """
    problem: str | None = page.evaluate(FOCUS_PROBLEM_SCRIPT)
    if problem is not None:
        pytest.fail(problem)


def press(page: Page, key: str) -> None:
    """Press a key and check that focus is still visible.

    Args:
        page: The page.
        key: The key, as Playwright names it.
    """
    page.keyboard.press(key)
    require_visible_focus(page)


def tab_to(page: Page, target: Locator) -> None:
    """Press Tab until a control has focus, checking focus is visible at every stop.

    Args:
        page: The page.
        target: The control to reach.
    """
    target.wait_for()
    for _ in range(MAX_TAB_STOPS):
        press(page, "Tab")
        if target.evaluate("element => element === document.activeElement"):
            return
    pytest.fail(f"{target} was not reached in {MAX_TAB_STOPS} Tab presses")
