"""The boundaries the billing domain depends on.

`BillingAccountStore` keeps each tenant's Stripe customer, subscription state and quotas.
Usage counting and the hourly Stripe meter report are the shared
`webbpulse.billing.metering` module's; see `app.domains.billing.meters`.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Final, Literal, Protocol

if TYPE_CHECKING:
    from collections.abc import Sequence

    from app.domains.billing.catalogue import Quotas

SubscriptionStatus = Literal[
    "incomplete",
    "incomplete_expired",
    "trialing",
    "active",
    "past_due",
    "canceled",
    "unpaid",
    "paused",
]
"""A Stripe subscription's status."""

METERED_STATUSES: Final[frozenset[SubscriptionStatus]] = frozenset({"trialing", "active", "past_due"})
"""The statuses whose usage is reported to Stripe."""


@dataclass(frozen=True, slots=True, kw_only=True)
class BillingAccount:
    """A tenant's Stripe subscription and what it entitles the tenant to.

    Attributes:
        tenant_id: The tenant.
        customer_id: Its Stripe customer.
        subscription_id: Its Stripe subscription.
        status: The subscription's status.
        quotas: What its plan gives it each month.
    """

    tenant_id: str
    customer_id: str
    subscription_id: str
    status: SubscriptionStatus
    quotas: Quotas

    @property
    def metered(self) -> bool:
        """Whether the tenant's usage is reported to Stripe."""
        return self.status in METERED_STATUSES


class BillingAccountStore(Protocol):
    """Keeps each tenant's billing account."""

    def get(self, tenant_id: str) -> BillingAccount | None:
        """Look a tenant's account up.

        Args:
            tenant_id: The tenant.

        Returns:
            The account, or None when the tenant has never subscribed.
        """
        ...

    def put(self, account: BillingAccount) -> None:
        """Store an account, replacing the tenant's previous one.

        Args:
            account: The account.
        """
        ...

    def metered(self) -> Sequence[BillingAccount]:
        """List the accounts whose usage is reported.

        Returns:
            Every account whose subscription status is metered.
        """
        ...
