"""Subscription sync: plan changes set the retention tier and quotas from the prices Stripe holds."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from webbpulse.testing import FakeStripeGateway

from app.domains.billing.catalogue import (
    BASE_PRICE,
    INCLUDED_STANDARD_ANALYSES,
    RETENTION_TIERS,
    TENANT_METADATA_KEY,
    RetentionDays,
    quotas_for,
    subscription_lookup_keys,
)
from app.domains.billing.memory import InMemoryBillingAccountStore
from app.domains.billing.subscriptions import NotSpanwakeSubscriptionError, SubscriptionSync, account_from_subscription

if TYPE_CHECKING:
    from collections.abc import Sequence


def _subscription(
    lookup_keys: Sequence[str | None],
    *,
    status: str = "active",
    metadata: dict[str, str] | None = None,
) -> dict[str, object]:
    """Build a subscription the way Stripe returns one.

    Args:
        lookup_keys: The lookup key of each item's price.
        status: The subscription status.
        metadata: The subscription metadata, naming tenant t1 by default.

    Returns:
        The subscription as a plain dict.
    """
    return {
        "id": "sub_1",
        "object": "subscription",
        "customer": "cus_1",
        "status": status,
        "metadata": {TENANT_METADATA_KEY: "t1"} if metadata is None else metadata,
        "items": {
            "object": "list",
            "data": [
                {"id": f"si_{i}", "price": {"id": f"price_{i}", "lookup_key": key}} for i, key in enumerate(lookup_keys)
            ],
        },
    }


@pytest.mark.parametrize("retention", RETENTION_TIERS)
def test_retention_tier_and_quotas_follow_the_subscribed_prices(retention: RetentionDays) -> None:
    """Each tier's prices give back that tier and its quotas."""
    account = account_from_subscription(_subscription(subscription_lookup_keys(retention)))

    assert account.quotas == quotas_for(retention)
    assert account.quotas.included_ingest_bytes == 50_000_000_000
    assert account.quotas.included_standard_analyses == INCLUDED_STANDARD_ANALYSES
    assert (account.tenant_id, account.customer_id, account.subscription_id) == ("t1", "cus_1", "sub_1")


def test_subscription_carries_base_ingest_and_analysis_prices() -> None:
    """Every subscription has the base price and the usage prices; only longer tiers add retention."""
    assert subscription_lookup_keys(30) == (
        "spanwake_base_monthly",
        "spanwake_ingest_monthly",
        "spanwake_analysis_standard_monthly",
        "spanwake_analysis_deep_monthly",
    )
    assert subscription_lookup_keys(365)[-1] == "spanwake_retention_365d_monthly"


def test_another_products_subscription_is_refused() -> None:
    """A subscription without the Spanwake base price is not ours."""
    with pytest.raises(NotSpanwakeSubscriptionError, match="base price"):
        account_from_subscription(_subscription(["flagvane_base_monthly", None]))


def test_a_subscription_naming_no_tenant_is_refused() -> None:
    """Without the tenant metadata there is no account to update."""
    with pytest.raises(NotSpanwakeSubscriptionError, match="no tenant"):
        account_from_subscription(_subscription([BASE_PRICE.lookup_key], metadata={}))


def test_a_malformed_subscription_is_refused() -> None:
    """An unknown status or missing field is refused without echoing the body."""
    with pytest.raises(NotSpanwakeSubscriptionError, match="shape"):
        account_from_subscription(_subscription([BASE_PRICE.lookup_key], status="exploded"))


def test_sync_refetches_and_stores_a_plan_change() -> None:
    """A plan change in Stripe moves the stored account to the new tier, and a cancel stops metering."""
    gateway = FakeStripeGateway()
    accounts = InMemoryBillingAccountStore()
    sync = SubscriptionSync(gateway=gateway, accounts=accounts)
    gateway.subscriptions["sub_1"] = _subscription(subscription_lookup_keys(30))

    assert sync.sync("sub_1").quotas.retention_days == 30

    gateway.subscriptions["sub_1"] = _subscription(subscription_lookup_keys(90))
    sync.sync("sub_1")
    stored = accounts.get("t1")
    assert stored is not None
    assert stored.quotas.retention_days == 90
    assert [a.tenant_id for a in accounts.metered()] == ["t1"]

    gateway.subscriptions["sub_1"] = _subscription(subscription_lookup_keys(90), status="canceled")
    sync.sync("sub_1")
    assert accounts.metered() == []
