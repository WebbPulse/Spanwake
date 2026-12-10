"""Keeps each tenant's billing account in step with its Stripe subscription.

A plan change, made through Checkout or the customer portal, arrives as a subscription event.
`SubscriptionSync` re-fetches the subscription from Stripe rather than trusting the event body,
reads the retention tier from the prices on it, and stores the tenant's account with that
tier's quotas, so the reporter and quota checks follow the plan the tenant now pays for.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from pydantic import BaseModel, ConfigDict, ValidationError

from app.domains.billing.catalogue import (
    BASE_PRICE,
    TENANT_METADATA_KEY,
    quotas_for,
    retention_from_lookup_keys,
)
from app.domains.billing.ports import BillingAccount, SubscriptionStatus

if TYPE_CHECKING:
    from collections.abc import Mapping

    from webbpulse.integrations.stripe import BillingGateway

    from app.domains.billing.ports import BillingAccountStore


class NotSpanwakeSubscriptionError(ValueError):
    """The subscription is not a Spanwake plan, or does not name its tenant."""


class _Price(BaseModel):
    """The part of a Stripe price the sync reads."""

    model_config = ConfigDict(extra="ignore")

    lookup_key: str | None = None


class _Item(BaseModel):
    """The part of a Stripe subscription item the sync reads."""

    model_config = ConfigDict(extra="ignore")

    price: _Price


class _Items(BaseModel):
    """A Stripe subscription's item list."""

    model_config = ConfigDict(extra="ignore")

    data: list[_Item]


class _Subscription(BaseModel):
    """The part of a Stripe subscription the sync reads."""

    model_config = ConfigDict(extra="ignore")

    id: str
    customer: str
    status: SubscriptionStatus
    metadata: dict[str, str]
    items: _Items


def account_from_subscription(subscription: Mapping[str, object]) -> BillingAccount:
    """Build a tenant's billing account from a Stripe subscription.

    Args:
        subscription: The subscription as a plain dict, as Stripe returns it.

    Returns:
        The account, with the quotas of the retention tier its prices put it on.

    Raises:
        NotSpanwakeSubscriptionError: When the subscription does not parse, carries no Spanwake base
            price, or names no tenant.
    """
    try:
        parsed = _Subscription.model_validate(subscription)
    except ValidationError:
        msg = "the subscription is not in the shape Stripe sends"
        raise NotSpanwakeSubscriptionError(msg) from None
    lookup_keys = [item.price.lookup_key for item in parsed.items.data if item.price.lookup_key is not None]
    if BASE_PRICE.lookup_key not in lookup_keys:
        msg = f"subscription {parsed.id} carries no Spanwake base price"
        raise NotSpanwakeSubscriptionError(msg)
    tenant_id = parsed.metadata.get(TENANT_METADATA_KEY, "")
    if not tenant_id:
        msg = f"subscription {parsed.id} names no tenant"
        raise NotSpanwakeSubscriptionError(msg)
    return BillingAccount(
        tenant_id=tenant_id,
        customer_id=parsed.customer,
        subscription_id=parsed.id,
        status=parsed.status,
        quotas=quotas_for(retention_from_lookup_keys(lookup_keys)),
    )


class SubscriptionSync:
    """Re-reads a subscription from Stripe and stores the tenant's account from it."""

    def __init__(self, *, gateway: BillingGateway, accounts: BillingAccountStore) -> None:
        """Hold the Stripe gateway and the account store.

        Args:
            gateway: The shared Stripe billing gateway.
            accounts: Where accounts are stored.
        """
        self._gateway = gateway
        self._accounts = accounts

    def sync(self, subscription_id: str) -> BillingAccount:
        """Fetch a subscription and store its tenant's account.

        Args:
            subscription_id: The Stripe subscription id an event named.

        Returns:
            The stored account.

        Raises:
            NotSpanwakeSubscriptionError: When the subscription is not a Spanwake plan.
        """
        account = account_from_subscription(self._gateway.retrieve_subscription(subscription_id))
        self._accounts.put(account)
        return account
