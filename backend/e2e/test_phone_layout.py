"""Check how the console lays out at phone width.

The API's answers are stubbed in the browser, so the cases need no account and write nothing.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

import pytest

from e2e.console_stub import TRACE_ID, ApiStub

if TYPE_CHECKING:
    from playwright.sync_api import Page

PHONE_WIDTH: Final = 390
PHONE_HEIGHT: Final = 844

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


def test_waterfall_bars_and_durations_fill_the_row(page: Page, console_url: str) -> None:
    """Every bar starts at the row's left edge and every duration ends at its right edge.

    Args:
        page: A fresh page.
        console_url: Where the console is served.
    """
    page.set_viewport_size({"width": PHONE_WIDTH, "height": PHONE_HEIGHT})
    ApiStub().install(page)
    page.goto(f"{console_url}/o/acme?view=trace&trace={TRACE_ID}")
    spans = page.locator(".sw-span")
    spans.first.wait_for()
    unfilled: list[str] = spans.evaluate_all(UNFILLED_SPANS_SCRIPT)
    if unfilled:
        pytest.fail("\n".join(unfilled))
