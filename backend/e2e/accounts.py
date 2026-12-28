"""Throwaway accounts for the journeys that sign up, verify an address and reset a password.

They are separate from the run's tenant, whose address is verified from the start. Each case
deletes its own account; the plugin's sweep, at the start of a later run, deletes what is left.
"""

from __future__ import annotations

from contextlib import contextmanager
from importlib.metadata import version
from typing import TYPE_CHECKING, Final

from packaging.version import Version
from webbpulse.e2e.ephemeral import create_ephemeral_user, describe_delete_failure, issue_verification_token

from e2e.tenant import TenantError, guarded

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    from webbpulse.e2e.client import E2EClient
    from webbpulse.e2e.ephemeral import EphemeralUser

    from e2e.tenant import Mask, MintAdmin

MAIL_SKIPPED_FROM: Final = Version("0.250.0")
"""The first webbpulse release that sends no mail to the reserved e2e addresses (PLAT-972)."""


def sign_up_is_testable(installed: str | None = None) -> bool:
    """Say whether signing up with an e2e address can succeed on the deployed commit.

    The suite installs the lockfile the function is built from. Before `MAIL_SKIPPED_FROM` the
    function tries to mail the undeliverable address and answers that email is unavailable.

    Args:
        installed: The webbpulse version, or None for the installed one.

    Returns:
        Whether it can.
    """
    return Version(installed or version("webbpulse")) >= MAIL_SKIPPED_FROM


@contextmanager
def unverified_user(
    client: E2EClient, run_id: str, *, mint_admin: MintAdmin, mask: Mask, report: Callable[[str], None]
) -> Iterator[EphemeralUser]:
    """Create a user whose address is not verified, and delete it afterwards.

    Args:
        client: A client carrying no identity.
        run_id: Names the user, and must differ from every other user's.
        mint_admin: Mints the token that creates and deletes the user.
        mask: Hides each credential in the log.
        report: Takes the reason a deletion failed.

    Yields:
        The user.

    Raises:
        TenantError: When the user cannot be created.
    """
    with guarded("Creating the unverified user"):
        admin = mint_admin()
        mask(admin)
        user = create_ephemeral_user(client, run_id=run_id, admin_token=admin, verified=False)
    if user is None:
        msg = "This deployment does not offer the ephemeral user route."
        raise TenantError(msg)
    mask(user.credentials.password)
    try:
        yield user
    finally:
        try:
            with guarded("Deleting the unverified user"):
                admin = mint_admin()
                mask(admin)
                failure = describe_delete_failure(client, user, admin_token=admin)
        except TenantError as error:
            failure = str(error)
        if failure:
            report(failure)


def mailed_token(client: E2EClient, user: EphemeralUser, *, mint_admin: MintAdmin, mask: Mask) -> str:
    """Issue the token a verification mail to the user would carry.

    Args:
        client: A client carrying no identity.
        user: The unverified user.
        mint_admin: Mints the token that authorizes the route.
        mask: Hides each credential in the log.

    Returns:
        The token.

    Raises:
        TenantError: When the route does not issue one.
    """
    with guarded("Issuing the verification token"):
        admin = mint_admin()
        mask(admin)
        token = issue_verification_token(client, user, admin_token=admin)
        mask(token)
        return token
