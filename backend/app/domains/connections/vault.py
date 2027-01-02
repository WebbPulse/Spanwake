"""Seals connection credentials under the owning org's own key.

Each value is sealed by the shared `TenantKeyring`, whose per-org key is wrapped by the pooled tenant
KMS key and destroyed with the org. The purpose names the connection, so a sealed value copied onto
another org or another connection does not open.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

from pydantic import TypeAdapter
from webbpulse.tenancy import OrgId

from app.domains.connections.models import Credential, OAuthCredential, WebhookCredential

if TYPE_CHECKING:
    from webbpulse.tenancy import SealedSecret, TenantKeyring

_CREDENTIAL: Final[TypeAdapter[OAuthCredential | WebhookCredential]] = TypeAdapter(Credential)
"""Reads an opened credential."""


class ConnectionsNotConfiguredError(Exception):
    """This deployment has no key to seal credentials with, or no client id for the service."""


class CredentialVault:
    """Seals and opens connection credentials and PKCE verifiers."""

    def __init__(self, keyring: TenantKeyring | None) -> None:
        """Bind the vault to a keyring.

        Args:
            keyring: The tenant keyring, or None where this deployment has no key.
        """
        self._keyring = keyring

    def _require_keyring(self) -> TenantKeyring:
        """Return the keyring.

        Returns:
            The keyring.

        Raises:
            ConnectionsNotConfiguredError: When there is none.
        """
        if self._keyring is None:
            raise ConnectionsNotConfiguredError
        return self._keyring

    async def seal(
        self, org_id: str, connection_id: str, credential: OAuthCredential | WebhookCredential
    ) -> SealedSecret:
        """Seal a connection's credential.

        Args:
            org_id: The owning org.
            connection_id: The connection.
            credential: The credential.

        Returns:
            The sealed credential.

        Raises:
            ConnectionsNotConfiguredError: When this deployment has no key.
        """
        plaintext = credential.model_dump_json().encode()
        return await self._require_keyring().encrypt(OrgId(org_id), plaintext, purpose=_purpose(connection_id))

    async def open(self, org_id: str, connection_id: str, sealed: SealedSecret) -> OAuthCredential | WebhookCredential:
        """Open a connection's credential.

        Args:
            org_id: The org the caller acts for.
            connection_id: The connection.
            sealed: The sealed credential.

        Returns:
            The credential.

        Raises:
            ConnectionsNotConfiguredError: When this deployment has no key.
            EnvelopeOpenFailed: When it was sealed for another org or connection.
        """
        plaintext = await self._require_keyring().decrypt(OrgId(org_id), sealed, purpose=_purpose(connection_id))
        return _CREDENTIAL.validate_json(plaintext)

    async def seal_verifier(self, org_id: str, state_hash: str, verifier: str) -> SealedSecret:
        """Seal the PKCE verifier of a started sign-in.

        Args:
            org_id: The org connecting.
            state_hash: The sign-in's state hash.
            verifier: The verifier.

        Returns:
            The sealed verifier.

        Raises:
            ConnectionsNotConfiguredError: When this deployment has no key.
        """
        return await self._require_keyring().encrypt(
            OrgId(org_id), verifier.encode(), purpose=f"connection-sign-in/{state_hash}"
        )

    async def open_verifier(self, org_id: str, state_hash: str, sealed: SealedSecret) -> str:
        """Open the PKCE verifier of a started sign-in.

        Args:
            org_id: The org connecting.
            state_hash: The sign-in's state hash.
            sealed: The sealed verifier.

        Returns:
            The verifier.

        Raises:
            ConnectionsNotConfiguredError: When this deployment has no key.
            EnvelopeOpenFailed: When it was sealed for another org or sign-in.
        """
        plaintext = await self._require_keyring().decrypt(
            OrgId(org_id), sealed, purpose=f"connection-sign-in/{state_hash}"
        )
        return plaintext.decode()


def _purpose(connection_id: str) -> str:
    """Name what a connection's credential is sealed for.

    Args:
        connection_id: The connection.

    Returns:
        The purpose bound into the sealed value.
    """
    return f"connection/{connection_id}/credential"
