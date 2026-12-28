"""The console's sign-in: the shared `webbpulse.identity` issuer, mounted on the Spanwake API.

The router carries the issuer's own path, `/api/auth`, so it is mounted with no prefix. Every
issuer setting arrives through an `IDENTITY_*` variable, and the signing client follows the
package's `IDENTITY_SIGNER` switch, so a local stack signs in process and a deployed one signs
with KMS. The identity tables share the environment's `DYNAMODB_TABLE_PREFIX`.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

from webbpulse.identity import DynamoUsersHooks, IdentitySettings, User, build_dynamo_router

from app.domains.identity.mail import build_capped_email_sender
from app.version import VERSION

if TYPE_CHECKING:
    from fastapi import APIRouter
    from webbpulse.identity import EmailSender

    from app.settings import Settings

IDENTITY_SERVICE: Final = "spanwake-identity"
"""The service name the identity routes report."""


def build_identity_settings() -> IdentitySettings:
    """Read the issuer's settings from the `IDENTITY_*` environment.

    Returns:
        The issuer settings.

    Raises:
        pydantic.ValidationError: When a required `IDENTITY_*` variable is missing or malformed.
    """
    return IdentitySettings()  # pyright: ignore[reportCallIssue]


def build_identity_router(
    settings: Settings,
    identity_settings: IdentitySettings | None = None,
    email_sender: EmailSender | None = None,
) -> APIRouter:
    """Build the identity router over this environment's identity tables.

    Args:
        settings: The application settings naming the table prefix and any local endpoint.
        identity_settings: The issuer settings, defaulting to the `IDENTITY_*` environment.
        email_sender: The sender for verification and reset links, defaulting to SES from
            `IDENTITY_EMAIL_FROM` behind the per-recipient cap; with neither, the issuer declares no email routes.

    Returns:
        The router, to be mounted with no prefix of its own.

    Raises:
        pydantic.ValidationError: When the issuer settings are read and the environment is incomplete.
    """
    resolved = identity_settings or build_identity_settings()
    sender = email_sender or build_capped_email_sender(settings, resolved)
    prefix = settings.dynamodb_table_prefix
    endpoint_url = settings.dynamodb_endpoint_url
    hooks: DynamoUsersHooks[User] = DynamoUsersHooks(prefix=prefix, endpoint_url=endpoint_url)
    return build_dynamo_router(
        resolved,
        hooks,
        prefix=prefix,
        endpoint_url=endpoint_url,
        service=IDENTITY_SERVICE,
        version=VERSION,
        email_sender=sender,
    )
