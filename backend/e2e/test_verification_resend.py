"""Journey through the deployed console: sign up, then ask for a second verification link.

It runs on staging only. A production or local run is read-only, which skips every case marked
`e2e_writes`.
"""

from __future__ import annotations

from http import HTTPStatus
from importlib.metadata import version
from typing import TYPE_CHECKING, Final
from urllib.parse import urlsplit

import pytest
from packaging.version import Version
from webbpulse.e2e.browser import register_trace_secret
from webbpulse.e2e.ephemeral import ephemeral_email, generate_password

from e2e.tenant import guarded

if TYPE_CHECKING:
    from collections.abc import Callable

    from playwright.sync_api import Page
    from webbpulse.e2e import E2EEnvironment, LoginForm

pytestmark = pytest.mark.e2e_writes

RESEND_PATH: Final = "/api/auth/verify-email"
"""The route the button calls."""

MAIL_SKIPPED_FROM: Final = Version("0.250.0")
"""The first webbpulse release that sends no mail to the reserved e2e addresses."""

SIGN_UP_SKIPPED: Final = (
    "Needs webbpulse 0.250.0, the first release that sends no mail to the reserved e2e addresses. "
    "An older one mails them, and each such send can bounce against the SES account."
)


@pytest.mark.skipif(Version(version("webbpulse")) < MAIL_SKIPPED_FROM, reason=SIGN_UP_SKIPPED)
def test_a_new_account_can_ask_for_another_link(
    page: Page, e2e_env: E2EEnvironment, login_form: LoginForm, mask: Callable[[str], None]
) -> None:
    """A visitor signs up, presses "Send a new link" and is told it is on its way.

    Nothing tells the case the account's id, so it is left to a later run's sweep.

    Args:
        page: A fresh page.
        e2e_env: The environment under test.
        login_form: The sign-in form's locators.
        mask: Hides the password in the log.
    """
    password = generate_password()
    mask(password)
    register_trace_secret(page, password)

    page.goto(login_form.path)
    with guarded("Signing up"):
        page.get_by_role("link", name="Create an account").click()
        form = page.get_by_role("form", name="Create an account")
        form.get_by_label("Email").fill(ephemeral_email(f"{e2e_env.run_id}-resend"))
        form.get_by_label("Password").fill(password)
        form.get_by_role("button", name="Create account").click()
        page.get_by_text("Open the link we sent to verify your address").wait_for()

    with page.expect_response(lambda response: urlsplit(response.url).path == RESEND_PATH) as resent:
        page.get_by_role("button", name="Send a new link").click()
    if resent.value.status != HTTPStatus.OK:
        pytest.fail(f"Asking for a new link answered {resent.value.status}.", pytrace=False)
    page.get_by_text("a new link is on its way").wait_for()
    if page.locator(".sw-error").count():
        pytest.fail("The console showed an error beside the new link notice.", pytrace=False)
