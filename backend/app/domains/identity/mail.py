"""The sender for verification and reset mail: SES, behind a per-recipient cap and a sandbox gate.

The cap counts on the `<prefix>-rate-limits` table the issuer's own rate limits use, one row per
recipient and hour. It fails open, so a DynamoDB outage does not stop anyone signing in.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

from webbpulse.email_cap import EmailCapLimits, EmailCapPolicy, EmailSendCap
from webbpulse.identity.email import build_email_sender

if TYPE_CHECKING:
    from webbpulse.identity import EmailSender, IdentitySettings

    from app.settings import Settings

EMAILS_PER_RECIPIENT: Final = 20
"""How many emails one address may receive per window, far above what a person asks for."""

EMAIL_WINDOW_SECONDS: Final = 3_600
"""The length of one counting window."""

_LIMITS: Final = EmailCapLimits(per_recipient=EMAILS_PER_RECIPIENT, per_recipient_window_seconds=EMAIL_WINDOW_SECONDS)

EMAIL_CAP_POLICY: Final = EmailCapPolicy(standard=_LIMITS, transactional=_LIMITS)
"""The limits every identity email is checked against."""


def build_capped_email_sender(settings: Settings, identity_settings: IdentitySettings) -> EmailSender | None:
    """Build the SES sender, creating its client on the call and never at import.

    Args:
        settings: Names the table prefix, any local endpoint and the sandbox's verified recipients.
        identity_settings: Names the from address and the SES configuration set.

    Returns:
        The sender, or None when `IDENTITY_EMAIL_FROM` is empty.
    """
    verified = settings.ses_verified_recipients
    return build_email_sender(
        identity_settings,
        cap=EmailSendCap(
            EMAIL_CAP_POLICY,
            prefix=settings.dynamodb_table_prefix,
            endpoint_url=settings.dynamodb_endpoint_url,
        ),
        verified_recipients=lambda: verified,
    )
