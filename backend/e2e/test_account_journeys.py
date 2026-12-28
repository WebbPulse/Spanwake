"""Journeys through the deployed console's account screens: sign up, verify, sign in and out, reset.

They run on staging only. A production or local run is read-only, which skips every case marked
`e2e_writes`. Nothing is mailed, so two steps stop short of a mailbox. The verification token comes
from the admin-only route that issues the one a mail would carry, and no such route exists for a
reset token, so an accepted reset is covered against the stubbed API in `test_account_secrets`.
"""

from __future__ import annotations

import secrets
from http import HTTPStatus
from typing import TYPE_CHECKING, Final
from urllib.parse import quote, urlsplit

import pytest
from webbpulse.e2e.browser import register_trace_secret, sign_out
from webbpulse.e2e.ephemeral import ephemeral_email, generate_password

from e2e.accounts import mailed_token, sign_up_is_testable, unverified_user
from e2e.leaks import LeakWatch, quietly

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    from playwright.sync_api import Page
    from webbpulse.e2e import E2EEnvironment, LoginForm
    from webbpulse.e2e.client import E2EClient
    from webbpulse.e2e.ephemeral import EphemeralUser

    from e2e.staging import StagingIdentity

pytestmark = pytest.mark.e2e_writes

DEEP_LINK: Final = "/orgs/new"
"""A guarded page other than the one a user with no org lands on without a deep link."""

VERIFY_FIRST: Final = "Verify your email address before signing in."
SIGN_UP_SKIPPED: Final = (
    "The deployed webbpulse still mails the reserved e2e addresses, which staging's mail sandbox refuses, "
    "so signing up cannot succeed. The case runs from webbpulse 0.250.0."
)


@pytest.fixture
def newcomer(
    request: pytest.FixtureRequest,
    e2e_env: E2EEnvironment,
    anon: E2EClient,
    staging_identity: StagingIdentity,
    mask: Callable[[str], None],
) -> Iterator[EphemeralUser]:
    """Create a user who has not verified their address, and delete them at the end.

    Args:
        request: The fixture request.
        e2e_env: The environment under test.
        anon: A client carrying no identity.
        staging_identity: Staging's identity key.
        mask: Hides each credential in the log.

    Yields:
        The user.
    """

    def report(failure: str) -> None:
        """Warn that the user is left for a later run's sweep.

        Args:
            failure: Why the deletion failed.
        """
        request.config.issue_config_time_warning(
            UserWarning(f"{failure} A later run's sweep deletes the user."), stacklevel=2
        )

    with unverified_user(
        anon.unrecorded(None),
        f"{e2e_env.run_id}-verify",
        mint_admin=staging_identity.mint_admin,
        mask=mask,
        report=report,
    ) as user:
        yield user


def submit_sign_in(page: Page, form: LoginForm, email: str, password: str) -> None:
    """Fill in and submit the sign-in form on screen.

    Args:
        page: The page.
        form: The form's locators.
        email: The address.
        password: The password.
    """
    with quietly("Submitting the sign-in form"):
        page.fill(form.email, email)
        page.fill(form.password, password)
        page.click(form.submit)


def require_text(page: Page, text: str) -> None:
    """Fail the running case unless a sentence shows up.

    Args:
        page: The page.
        text: How the sentence starts.
    """
    with quietly(f"Waiting for {text!r}"):
        page.get_by_text(text).first.wait_for()


def require_path(page: Page, path: str) -> None:
    """Fail the running case unless the page has settled on a path.

    Args:
        page: The page.
        path: The path.
    """
    settled = urlsplit(page.url).path
    if settled != path:
        pytest.fail(f"The console settled on {settled}, not {path}.", pytrace=False)


def test_a_mailed_link_verifies_the_address_and_sign_in_returns_to_the_deep_link(  # noqa: PLR0913, PLR0917
    page: Page,
    e2e_env: E2EEnvironment,
    login_form: LoginForm,
    anon: E2EClient,
    newcomer: EphemeralUser,
    staging_identity: StagingIdentity,
    mask: Callable[[str], None],
) -> None:
    """An unverified user is refused, verifies, signs in to the page they asked for and signs out.

    Args:
        page: A fresh page.
        e2e_env: The environment under test.
        login_form: The sign-in form's locators.
        anon: A client carrying no identity.
        newcomer: The unverified user.
        staging_identity: Staging's identity key.
        mask: Hides the link's token in the log.
    """
    email, password = newcomer.credentials.email, newcomer.credentials.password
    token = mailed_token(anon.unrecorded(None), newcomer, mint_admin=staging_identity.mint_admin, mask=mask)
    for secret in (password, token):
        register_trace_secret(page, secret)
    watch = LeakWatch(page, password, token)

    page.goto(DEEP_LINK)
    submit_sign_in(page, login_form, email, password)
    require_text(page, VERIFY_FIRST)

    with quietly("Opening the verification link"):
        page.goto(f"/verify-email?token={quote(token, safe='')}")
    require_text(page, "Your email address is verified.")
    require_path(page, login_form.path)
    watch.require_none()

    page.goto(DEEP_LINK)
    submit_sign_in(page, login_form, email, password)
    with quietly("Waiting for the signed-in page"):
        page.locator(login_form.signed_in_marker).wait_for()
    require_path(page, DEEP_LINK)
    watch.require_none()

    with quietly("Signing out"):
        sign_out(page, login_form, e2e_env)
    require_path(page, login_form.path)
    watch.require_none()


@pytest.mark.skipif(not sign_up_is_testable(), reason=SIGN_UP_SKIPPED)
def test_signing_up_creates_an_account_that_must_be_verified(
    page: Page, e2e_env: E2EEnvironment, login_form: LoginForm, mask: Callable[[str], None]
) -> None:
    """A visitor signs up, is told to check their email, and cannot sign in before verifying.

    The refusal proves the account exists with that password, because a wrong one is refused
    differently. Nothing tells the case the account's id, so it is left to a later run's sweep.

    Args:
        page: A fresh page.
        e2e_env: The environment under test.
        login_form: The sign-in form's locators.
        mask: Hides the password in the log.
    """
    email, password = ephemeral_email(f"{e2e_env.run_id}-signup"), generate_password()
    mask(password)
    register_trace_secret(page, password)
    watch = LeakWatch(page, password)

    page.goto(login_form.path)
    with quietly("Submitting the sign-up form"):
        page.get_by_role("link", name="Create an account").click()
        form = page.get_by_role("form", name="Create an account")
        form.get_by_label("Email").fill(email)
        form.get_by_label("Password").fill(password)
        form.get_by_role("button", name="Create account").click()
    require_text(page, "Open the link we sent to verify your address")
    watch.require_none()

    with quietly("Returning to sign in"):
        page.get_by_role("link", name="Go to sign in").click()
    submit_sign_in(page, login_form, email, password)
    require_text(page, VERIFY_FIRST)
    watch.require_none()


def test_a_reset_is_requested_and_an_unknown_link_is_refused(
    page: Page, e2e_env: E2EEnvironment, login_form: LoginForm, mask: Callable[[str], None]
) -> None:
    """A visitor asks for a reset link, and a link that was never issued changes no password.

    The address has no account, so nothing is mailed; the answer is the same as for one that has.

    Args:
        page: A fresh page.
        e2e_env: The environment under test.
        login_form: The sign-in form's locators.
        mask: Hides the password and token in the log.
    """
    password, token = generate_password(), secrets.token_urlsafe(32)
    for secret in (password, token):
        mask(secret)
        register_trace_secret(page, secret)
    watch = LeakWatch(page, password, token)

    page.goto(login_form.path)
    with quietly("Requesting a reset link"):
        page.get_by_role("link", name="Forgot your password?").click()
        form = page.get_by_role("form", name="Request a password reset link")
        form.get_by_label("Email").fill(ephemeral_email(f"{e2e_env.run_id}-reset"))
        with page.expect_response(lambda response: urlsplit(response.url).path == "/api/auth/reset") as requested:
            form.get_by_role("button", name="Send a reset link").click()
        page.get_by_role("status").wait_for()
    if requested.value.status != HTTPStatus.OK:
        pytest.fail(f"Requesting a reset link answered {requested.value.status}.", pytrace=False)

    with quietly("Opening and submitting a reset link"):
        page.goto(f"/reset-password?token={token}")
        page.get_by_label("New password", exact=True).fill(password)
        page.get_by_label("Repeat the new password").fill(password)
        with page.expect_response(
            lambda response: urlsplit(response.url).path == "/api/auth/reset/confirm"
        ) as confirmed:
            page.get_by_role("button", name="Change password").click()
        page.locator(".sw-error").wait_for()
    if confirmed.value.status != HTTPStatus.BAD_REQUEST:
        pytest.fail(f"An unknown reset link answered {confirmed.value.status}.", pytrace=False)
    require_path(page, "/reset-password")
    watch.require_none()
