"""The shared reporter's `UsageDirectory` over Spanwake's billing accounts.

Spanwake has no shared org directory yet, so the metered orgs and their Stripe customers come
from the `BillingAccountStore`, and the reporter's per-window progress is kept for the life of
the process, as the account store itself is. Stripe still deduplicates a resent window on its
event identifier.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from webbpulse.tenancy import parse_org_id

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from datetime import datetime

    from webbpulse.tenancy import OrgId

    from app.domains.billing.ports import BillingAccountStore


class AccountUsageDirectory:
    """Answers the shared reporter from the billing account store."""

    def __init__(self, accounts: BillingAccountStore) -> None:
        """Bind the directory to the accounts.

        Args:
            accounts: Where each tenant's Stripe customer and subscription state are kept.
        """
        self._accounts = accounts
        self._reports: dict[tuple[str, datetime], dict[str, object]] = {}

    async def metered_org_ids(self) -> Sequence[OrgId]:
        """List the orgs whose usage is reported.

        Returns:
            Every org whose subscription status is metered.
        """
        return [parse_org_id(account.tenant_id) for account in self._accounts.metered()]

    async def get_billing(self, org_id: OrgId) -> Mapping[str, object] | None:
        """Read an org's billing state in the shared `BillingState` shape.

        Args:
            org_id: The org.

        Returns:
            The org's Stripe customer, subscription and status, or None when it has never
            subscribed.
        """
        account = self._accounts.get(org_id)
        if account is None:
            return None
        return {
            "org_id": org_id,
            "stripe_customer_id": account.customer_id,
            "stripe_subscription_id": account.subscription_id,
            "status": account.status,
            "metered": account.metered,
        }

    async def put_usage_report(self, meter: str, window_start: datetime, report: Mapping[str, object]) -> None:
        """Record the reporter's progress for one meter window.

        Args:
            meter: The meter.
            window_start: The hour reported.
            report: The progress, replacing any earlier one.
        """
        self._reports[meter, window_start] = dict(report)

    async def get_usage_report(self, meter: str, window_start: datetime) -> Mapping[str, object] | None:
        """Read the reporter's progress for one meter window.

        Args:
            meter: The meter.
            window_start: The hour.

        Returns:
            The progress, or None before any org was reported.
        """
        return self._reports.get((meter, window_start))
