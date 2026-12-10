"""The boundaries the billing domain depends on: usage, Stripe meter events, and what it remembers.

`IngestUsageSource` reads how many bytes a tenant ingested in a time range, from whatever
counters ingest keeps. `MeterEventSink` sends one usage figure to a Stripe meter.
`UsageReportLedger` remembers which (tenant, hour, meter) figures were already sent, so a
rerun of an hour never bills twice. `BillingAccountStore` keeps each tenant's Stripe customer,
subscription state and quotas.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Final, Literal, Protocol

if TYPE_CHECKING:
    from collections.abc import Sequence
    from datetime import datetime

    from app.domains.billing.catalogue import MeterKey, Quotas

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
class MeterEvent:
    """One usage figure for one Stripe meter.

    Attributes:
        event_name: The Stripe meter's event name.
        customer_id: The Stripe customer the usage belongs to.
        value: The usage, a whole number of the meter's units.
        identifier: The deterministic identifier Stripe deduplicates the event on.
        timestamp: When the usage happened, with a timezone.
    """

    event_name: str
    customer_id: str
    value: int
    identifier: str
    timestamp: datetime


@dataclass(frozen=True, slots=True, kw_only=True)
class ReportKey:
    """The unit of idempotency for usage reporting: one tenant, one UTC hour, one meter.

    Attributes:
        tenant_id: The tenant.
        hour: The start of the UTC hour.
        meter: The meter.
    """

    tenant_id: str
    hour: datetime
    meter: MeterKey

    @property
    def identifier(self) -> str:
        """The Stripe meter event identifier for this key, `<tenant>:<meter>:<YYYY-MM-DDTHH>`."""
        return f"{self.tenant_id}:{self.meter}:{self.hour:%Y-%m-%dT%H}"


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


class IngestUsageSource(Protocol):
    """Reads how many bytes each tenant ingested."""

    def ingested_bytes(self, tenant_id: str, *, start: datetime, end: datetime) -> int:
        """Total the bytes a tenant ingested in a range.

        Args:
            tenant_id: The tenant.
            start: The inclusive start of the range, with a timezone.
            end: The exclusive end of the range, with a timezone.

        Returns:
            The bytes ingested, never negative.
        """
        ...


class MeterEventSink(Protocol):
    """Sends usage to Stripe meters."""

    def send(self, event: MeterEvent) -> None:
        """Send one meter event; sending the same identifier again must not count twice.

        Args:
            event: The event.
        """
        ...


class UsageReportLedger(Protocol):
    """Remembers which usage figures were already sent to Stripe."""

    def is_reported(self, key: ReportKey) -> bool:
        """Check whether a figure was sent.

        Args:
            key: The tenant, hour and meter.

        Returns:
            True when it was sent and recorded.
        """
        ...

    def mark_reported(self, key: ReportKey) -> None:
        """Record that a figure was sent.

        Args:
            key: The tenant, hour and meter.
        """
        ...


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
