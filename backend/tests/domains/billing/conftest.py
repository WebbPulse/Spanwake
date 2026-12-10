"""Fakes for the billing domain's seams: an ingest usage source, a meter event sink and a clock."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from app.domains.billing.ports import MeterEvent


@dataclass(frozen=True, slots=True)
class Ingested:
    """Bytes a tenant ingested at one moment.

    Attributes:
        tenant_id: The tenant.
        at: When they arrived.
        size: How many bytes.
    """

    tenant_id: str
    at: datetime
    size: int


@dataclass
class FakeUsageSource:
    """An ingest usage source over a list of ingested records.

    Attributes:
        records: Every ingested record.
    """

    records: list[Ingested] = field(default_factory=list)

    def add(self, tenant_id: str, at: datetime, size: int) -> None:
        """Record bytes ingested.

        Args:
            tenant_id: The tenant.
            at: When they arrived.
            size: How many bytes.
        """
        self.records.append(Ingested(tenant_id, at, size))

    def ingested_bytes(self, tenant_id: str, *, start: datetime, end: datetime) -> int:
        """Total a tenant's bytes in a half-open range.

        Args:
            tenant_id: The tenant.
            start: The inclusive start.
            end: The exclusive end.

        Returns:
            The bytes ingested.
        """
        return sum(r.size for r in self.records if r.tenant_id == tenant_id and start <= r.at < end)


@dataclass
class RecordingSink:
    """A meter event sink that keeps what it was sent and can fail on demand.

    Attributes:
        events: Every event sent, in order.
        fail_after: Raise on the send after this many succeed, or None never to fail.
    """

    events: list[MeterEvent] = field(default_factory=list)
    fail_after: int | None = None

    def send(self, event: MeterEvent) -> None:
        """Keep an event, or fail when the failure point is reached.

        Args:
            event: The event.

        Raises:
            ConnectionError: When the failure point is reached.
        """
        if self.fail_after is not None and len(self.events) >= self.fail_after:
            msg = "Stripe is unreachable"
            raise ConnectionError(msg)
        self.events.append(event)


@dataclass
class FixedClock:
    """A clock that answers one moment until moved.

    Attributes:
        now: The moment it answers.
    """

    now: datetime = field(default_factory=lambda: datetime(2026, 12, 9, 12, 5, tzinfo=UTC))

    def __call__(self) -> datetime:
        """Read the clock.

        Returns:
            The current moment.
        """
        return self.now
