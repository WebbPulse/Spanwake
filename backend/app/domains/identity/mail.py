"""The sender for the issuer's mail: SES, behind a per-recipient cap.

The cap counts on the `<prefix>-rate-limits` table the issuer's own rate limits use, one row per
recipient, kind of mail and hour. Mail anyone can request by naming an address and notices of a
completed account change are counted apart, so a flood of link requests cannot use up the
allowance that tells an owner their password changed. It fails closed: a send that cannot be
counted is skipped, because the cap is what stops a stranger flooding an address.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

from webbpulse.email_cap import EmailCapLimits, EmailCapPolicy, EmailSendCap
from webbpulse.identity.email import CappedEmailSender, build_email_sender

if TYPE_CHECKING:
    from webbpulse.identity import EmailSender, IdentitySettings

    from app.settings import Settings

REQUESTED_EMAILS_PER_RECIPIENT: Final = 5
"""How many requested emails, such as verification and reset links, one address may receive per window."""

NOTICES_PER_RECIPIENT: Final = 20
"""How many notices of a completed account change one address may receive per window."""

EMAIL_WINDOW_SECONDS: Final = 3_600
"""The length of one counting window."""

NOTICE_PURPOSES: Final[frozenset[str]] = frozenset({"password_changed", "email_changed"})
"""The `purpose` tags counted as notices. Every other purpose counts as requested mail, a new one included."""

EMAIL_CAP_POLICY: Final = EmailCapPolicy(
    standard=EmailCapLimits(
        per_recipient=REQUESTED_EMAILS_PER_RECIPIENT, per_recipient_window_seconds=EMAIL_WINDOW_SECONDS
    ),
    transactional=EmailCapLimits(
        per_recipient=NOTICES_PER_RECIPIENT, per_recipient_window_seconds=EMAIL_WINDOW_SECONDS
    ),
)
"""The limits every identity email is checked against: requested mail as standard, notices as transactional."""


def build_capped_email_sender(settings: Settings, identity_settings: IdentitySettings) -> EmailSender | None:
    """Build the SES sender, creating its client on the call and never at import.

    Args:
        settings: Names the table prefix and any local endpoint.
        identity_settings: Names the from address and the SES configuration set.

    Returns:
        The sender, or None when `IDENTITY_EMAIL_FROM` is empty.

    Raises:
        webbpulse.ratelimit.RateLimitTableUnavailableError: On Lambda, when the rate-limits table
            is missing or not granted.
    """
    sender = build_email_sender(identity_settings)
    if sender is None:
        return None
    cap = EmailSendCap(
        EMAIL_CAP_POLICY,
        on_error="closed",
        prefix=settings.dynamodb_table_prefix,
        endpoint_url=settings.dynamodb_endpoint_url,
    )
    return CappedEmailSender(sender, cap, transactional_purposes=NOTICE_PURPOSES)
