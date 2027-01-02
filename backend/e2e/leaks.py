"""Watch a console page for a password or token turning up anywhere it should not be.

A finding names the place a secret was seen, never the secret or the text around it, so it can be
printed in a public workflow log.
"""

from __future__ import annotations

from contextlib import contextmanager
from typing import TYPE_CHECKING, Final
from urllib.parse import quote, urlsplit

import pytest
from playwright.sync_api import Error as PlaywrightError

if TYPE_CHECKING:
    from collections.abc import Iterator

    from playwright.sync_api import ConsoleMessage, Page, Request

IDENTITY_PREFIX: Final = "/api/auth/"
"""The routes whose request bodies may carry a password or a link's token."""

STORAGE_SCRIPT: Final = "() => JSON.stringify([Object.entries(localStorage), Object.entries(sessionStorage)])"
"""Reads everything the page keeps in the browser that its scripts can read back."""

HISTORY_SCRIPT: Final = "() => JSON.stringify([navigation.entries().map((entry) => entry.url), history.state])"
"""Reads the address of every history entry the site has in this tab, and the current one's state."""


@contextmanager
def quietly(step: str) -> Iterator[None]:
    """Report a browser step that failed without Playwright's message, which quotes what it typed.

    Args:
        step: What was being done.

    Yields:
        Nothing.
    """
    try:
        yield
    except PlaywrightError as error:
        failure = f"{step} failed with {type(error).__name__}."
    else:
        return
    pytest.fail(failure, pytrace=False)


class LeakWatch:
    """Records where a page's secrets are seen from the moment it is made.

    A mailed link has to be opened with its token in the address, so the page's own navigation
    requests are not judged on their URL. Everything else is: later requests, `Referer` headers,
    console output, script-readable storage, the tab's history, the settled address and the text on screen.
    """

    def __init__(self, page: Page, *secrets: str) -> None:
        """Start watching a page, before it opens anything.

        Args:
            page: The page.
            secrets: The values that must stay hidden.
        """
        self._page = page
        self._secrets = tuple(form for secret in secrets for form in {secret, quote(secret, safe="")})
        self._found: list[str] = []
        page.on("console", self._read_console)
        page.on("pageerror", lambda error: self._look("an uncaught page error", str(error)))
        page.on("request", self._read_request)

    def findings(self) -> list[str]:
        """Inspect the page as it stands and list every place a secret has been seen so far.

        Returns:
            The places, without repeats, in the order they were seen.
        """
        with quietly("Reading the page's storage, history and text"):
            self._look("browser storage", str(self._page.evaluate(STORAGE_SCRIPT)))
            self._look("the browser's history", str(self._page.evaluate(HISTORY_SCRIPT)))
            self._look("the page's text", self._page.locator("body").inner_text())
        self._look("the page's address", self._page.url)
        return list(dict.fromkeys(self._found))

    def require_none(self) -> None:
        """Fail the running case when a secret has been seen."""
        found = self.findings()
        if found:
            pytest.fail(f"A password or token was seen in: {'; '.join(found)}.", pytrace=False)

    def _look(self, place: str, text: str) -> None:
        """Note a place when its text holds a secret.

        Args:
            place: What the text is.
            text: The text.
        """
        if any(secret in text for secret in self._secrets):
            self._found.append(place)

    def _read_console(self, message: ConsoleMessage) -> None:
        """Judge one console message of any level.

        Args:
            message: The message.
        """
        self._look("console output", message.text)

    def _read_request(self, request: Request) -> None:
        """Judge one request's URL, referrer and body.

        Args:
            request: The request.
        """
        path = urlsplit(request.url).path
        name = f"{request.method} {path}"
        if not request.is_navigation_request():
            self._look(f"the URL of {name}", request.url)
        self._look(f"the Referer of {name}", request.headers.get("referer", ""))
        if not path.startswith(IDENTITY_PREFIX):
            self._look(f"the body of {name}", request.post_data or "")
