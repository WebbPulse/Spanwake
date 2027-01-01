"""Check that every console screen fits a phone, at 390 by 844.

The API's answers are stubbed in the browser, so the cases need no account and write nothing.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

import pytest

from e2e.console_stub import ApiStub
from e2e.screens import PHONE, SCREENS, TRACE, Screen

if TYPE_CHECKING:
    from playwright.sync_api import Page

MIN_TEXT_PX: Final = 12
"""The smallest text a phone screen may show."""

LAYOUT_PROBLEMS_SCRIPT: Final = """async minimum => {
  const nextFrame = () => new Promise(resolve => requestAnimationFrame(resolve));
  await nextFrame();
  await nextFrame();
  const slack = 1;
  const width = document.documentElement.clientWidth;
  const name = element => {
    const classes = [...element.classList].map(value => `.${value}`).join('');
    return `${element.tagName.toLowerCase()}${classes} "${element.textContent.trim().slice(0, 40)}"`;
  };
  const shown = element =>
    element.checkVisibility({ visibilityProperty: true }) && element.closest('.sw-visually-hidden') === null;
  const all = [...document.body.querySelectorAll('*')].filter(shown);
  const problems = [];
  const scrolled = document.documentElement.scrollWidth - width;
  if (scrolled > 0) {
    const wide = all.filter(element => element.getBoundingClientRect().right > width + slack).map(name);
    problems.push(`the page scrolls ${scrolled}px sideways: ${wide.slice(0, 5).join(', ')}`);
  }
  for (const action of all.filter(element => element.matches('button, .sw-button'))) {
    const box = action.getBoundingClientRect();
    if (box.left < -slack || box.right > width + slack) problems.push(`${name(action)} leaves the screen`);
    if (action.scrollWidth > action.clientWidth + slack) problems.push(`${name(action)} is too narrow for its label`);
    for (let parent = action.parentElement; parent !== null; parent = parent.parentElement) {
      if (parent === document.body) break;
      if (!/hidden|clip/.test(getComputedStyle(parent).overflow)) continue;
      const clip = parent.getBoundingClientRect();
      const across = box.left < clip.left - slack || box.right > clip.right + slack;
      const down = box.top < clip.top - slack || box.bottom > clip.bottom + slack;
      if (across || down) problems.push(`${name(action)} is clipped by ${name(parent)}`);
    }
  }
  const small = new Set();
  for (const element of all) {
    const control = element.matches('input:not([type=checkbox], [type=radio]), select, textarea');
    const text = [...element.childNodes].some(node => node.nodeType === Node.TEXT_NODE && node.data.trim() !== '');
    const size = parseFloat(getComputedStyle(element).fontSize);
    if ((control || text) && size < minimum) small.add(`${name(element)} is ${size.toFixed(1)}px`);
  }
  return [...problems, ...small];
}"""
"""Describes sideways scrolling, clipped actions and text under a size.

It waits two frames first, because a list row that has just scrolled into view keeps its placeholder
height until the next one.
"""

UNFILLED_SPANS_SCRIPT: Final = """rows => rows.flatMap((row, index) => {
  const style = getComputedStyle(row);
  const box = row.getBoundingClientRect();
  const left = box.left + parseFloat(style.paddingLeft);
  const right = box.right - parseFloat(style.paddingRight);
  const track = row.querySelector('.sw-span__track').getBoundingClientRect();
  const duration = row.querySelector('.sw-span__duration').getBoundingClientRect();
  const short = right - duration.right;
  const late = track.left - left;
  return Math.abs(short) > 1 || Math.abs(late) > 1
    ? [`span ${index}: the bar starts ${late}px in and the duration ends ${short}px short`]
    : [];
})"""
"""Describes each waterfall row whose bar and duration do not span the row's content box."""


@pytest.mark.parametrize("screen", SCREENS, ids=lambda screen: screen.name)
def test_screen_fits_a_phone(page: Page, console_url: str, screen: Screen) -> None:
    """No screen scrolls sideways, clips an action or shows text too small to read.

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
    problems: list[str] = page.evaluate(LAYOUT_PROBLEMS_SCRIPT, MIN_TEXT_PX)
    if problems:
        pytest.fail("\n".join(problems))


def test_waterfall_bars_and_durations_fill_the_row(page: Page, console_url: str) -> None:
    """Every bar starts at the row's left edge and every duration ends at its right edge.

    Args:
        page: A fresh page.
        console_url: Where the console is served.
    """
    page.set_viewport_size({"width": PHONE["width"], "height": PHONE["height"]})
    ApiStub().install(page)
    page.goto(console_url + TRACE)
    spans = page.locator(".sw-span")
    spans.first.wait_for()
    unfilled: list[str] = spans.evaluate_all(UNFILLED_SPANS_SCRIPT)
    if unfilled:
        pytest.fail("\n".join(unfilled))
