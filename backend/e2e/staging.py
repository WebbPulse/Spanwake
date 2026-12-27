"""The AWS-backed parts the suite and the cleanup job share: the identity key and its tokens."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

from webbpulse.e2e.identity import mint
from webbpulse.identity.tokens import KmsSigner

from e2e.tenant import ADMIN_TOKEN_SECONDS, TenantError, guarded

if TYPE_CHECKING:
    from webbpulse.identity.tokens import KmsClient

STAGING: Final = "staging"
"""The one environment that may hold throwaway users."""

SUITE_ADMIN_TOKEN_SECONDS: Final = 3600
"""How long the shared suite's own admin token lives, which has to cover a whole run."""


@dataclass(frozen=True, kw_only=True)
class StagingIdentity:
    """Staging's identity key and what its tokens must say.

    Attributes:
        kms: The KMS client.
        key_id: The signing key's id or alias.
        environment: The environment under test.
        issuer: The token issuer.
        audience: The token audience.
    """

    kms: KmsClient
    key_id: str
    environment: str
    issuer: str
    audience: str

    def __post_init__(self) -> None:
        """Refuse any environment but staging, and an incomplete configuration.

        Raises:
            TenantError: When the environment is not staging or a value is empty.
        """
        if self.environment != STAGING:
            msg = f"Throwaway users exist only on staging, not on {self.environment or 'an unnamed environment'}."
            raise TenantError(msg)
        if not (self.key_id and self.issuer and self.audience):
            msg = "The identity key, issuer and audience must all be set."
            raise TenantError(msg)

    def signer(self) -> KmsSigner:
        """Return the signer the run's password is derived with.

        Returns:
            The signer.
        """
        return KmsSigner(self.kms, self.key_id)

    def mint_admin(self, *, expires_in: int = ADMIN_TOKEN_SECONDS) -> str:
        """Mint an admin token, by default one that lives just long enough to create or delete a user.

        Args:
            expires_in: The token's lifetime in seconds.

        Returns:
            The token.

        Raises:
            TenantError: When the key cannot sign.
        """
        with guarded("Minting the admin token"):
            return mint(
                kms_client=self.kms,
                key_id=self.key_id,
                environment=self.environment,
                issuer=self.issuer,
                audience=self.audience,
                subject="e2e-admin",
                expires_in=expires_in,
                extra_claims={"roles": ["admin"]},
            )
