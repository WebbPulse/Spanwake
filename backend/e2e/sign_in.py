"""The throwaway user the sign-in journey uses, on staging and on a local stack."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Final, Protocol
from urllib.parse import urlsplit

from webbpulse.e2e.ephemeral import EphemeralUser, attempt_ephemeral_user, describe_delete_failure
from webbpulse.e2e.identity import mint
from webbpulse.identity.local_signer import LocalSigner

from e2e.tenant import ADMIN_TOKEN_SECONDS, TenantError, guarded

if TYPE_CHECKING:
    from collections.abc import Callable

    from webbpulse.e2e.client import E2EClient

    from e2e.tenant import Mask

LOCAL: Final = "local"
"""The environment name of a stack on this machine or a CI runner."""

LOCAL_KEY_ID: Final = "local"
"""The one entry of `IDENTITY_SIGNING_KEY_ARNS` in the local stack's settings."""

LOCAL_AUDIENCE: Final = "spanwake-local-api"
"""`IDENTITY_AUDIENCE` in the local stack's settings."""

LOOPBACK_HOSTS: Final = frozenset({"127.0.0.1", "localhost", "::1"})
"""The hosts a local stack's API may answer on."""


class AdminMinter(Protocol):
    """Mints the token that creates and deletes a throwaway user."""

    def mint_admin(self) -> str:
        """Mint a short-lived admin token.

        Returns:
            The token.
        """
        ...


@dataclass(frozen=True, kw_only=True)
class LocalIdentity:
    """A local stack's issuer, whose key is derived from a published development seed.

    Attributes:
        environment: The environment under test.
        api_base_url: Where its API answers.
    """

    environment: str
    api_base_url: str

    def __post_init__(self) -> None:
        """Refuse any environment but a local one on this machine.

        Raises:
            TenantError: When the environment is not local or its API is on another host.
        """
        if self.environment != LOCAL:
            msg = f"The local signer is only for a local stack, not {self.environment or 'an unnamed environment'}."
            raise TenantError(msg)
        if urlsplit(self.api_base_url).hostname not in LOOPBACK_HOSTS:
            msg = "The local signer is only for an API on this machine."
            raise TenantError(msg)

    def mint_admin(self) -> str:
        """Mint a short-lived admin token the local API accepts.

        Returns:
            The token.

        Raises:
            TenantError: When the token cannot be minted.
        """
        with guarded("Minting the local admin token"):
            return mint(
                kms_client=LocalSigner(environment=self.environment),
                key_id=LOCAL_KEY_ID,
                environment=self.environment,
                issuer=f"{self.api_base_url.rstrip('/')}/api/auth",
                audience=LOCAL_AUDIENCE,
                subject="e2e-admin",
                expires_in=ADMIN_TOKEN_SECONDS,
                extra_claims={"roles": ["admin"]},
            )


def choose_identity(
    *, environment: str, read_only: bool, api_base_url: str, staging: Callable[[], AdminMinter]
) -> AdminMinter:
    """Choose who mints the admin token, refusing every run that may not create a user.

    Args:
        environment: The environment under test.
        read_only: Whether the run may only read. A local stack is thrown away with its run, so there
            this keeps the shared suite's writes off without stopping the sign-in journey.
        api_base_url: Where the API answers.
        staging: Builds staging's minter, which refuses any other environment.

    Returns:
        The minter.

    Raises:
        TenantError: When the run may not create a user.
    """
    if environment == LOCAL:
        return LocalIdentity(environment=environment, api_base_url=api_base_url)
    if read_only:
        msg = f"A read-only run against {environment} cannot create the sign-in journey's user."
        raise TenantError(msg)
    return staging()


def create_user(client: E2EClient, run_id: str, *, identity: AdminMinter, mask: Mask) -> EphemeralUser:
    """Create a verified throwaway user.

    Args:
        client: A client carrying no identity.
        run_id: Names the user.
        identity: Mints the token that creates it.
        mask: Hides each credential in the log.

    Returns:
        The user.

    Raises:
        TenantError: When the user could not be created, or the route is not offered.
    """
    admin = identity.mint_admin()
    mask(admin)
    with guarded("Creating the sign-in journey's user"):
        created = attempt_ephemeral_user(client, run_id=run_id, admin_token=admin)
        if isinstance(created, str):
            raise TenantError(created)
        mask(created.credentials.password)
        return created


def delete_user(client: E2EClient, user: EphemeralUser, *, identity: AdminMinter, mask: Mask) -> str:
    """Delete a throwaway user.

    Args:
        client: A client carrying no identity.
        user: The user.
        identity: Mints the token that deletes it.
        mask: Hides each credential in the log.

    Returns:
        What failed, or an empty string.
    """
    try:
        admin = identity.mint_admin()
        mask(admin)
        with guarded("Deleting the sign-in journey's user"):
            return describe_delete_failure(client, user, admin_token=admin) or ""
    except TenantError as error:
        return str(error)
