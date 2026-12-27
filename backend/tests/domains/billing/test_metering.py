"""The hourly Stripe report of Spanwake's meters, through the shared metering module."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

from webbpulse.billing.metering import DynamoUsageCounter, UsageBatch, report_usage_handler
from webbpulse.tenancy import parse_org_id

from app.db import usage_repository
from app.domains.billing.catalogue import BYTES_PER_MEGABYTE, quotas_for
from app.domains.billing.directory import AccountUsageDirectory
from app.domains.billing.memory import InMemoryBillingAccountStore
from app.domains.billing.meters import INGEST_METER, SPANWAKE_METERS, build_metering_runtime
from app.domains.billing.ports import BillingAccount
from app.settings import get_settings

if TYPE_CHECKING:
    from mypy_boto3_dynamodb.service_resource import Table

NOW = datetime(2026, 12, 9, 12, 5, tzinfo=UTC)
TEN = datetime(2026, 12, 9, 10, tzinfo=UTC)
ELEVEN = TEN + timedelta(hours=1)
ORG_ID = "01JF00000000000000000000AA"
UNBILLED_ORG_ID = "01JF00000000000000000000BB"


@dataclass(frozen=True, slots=True, kw_only=True)
class SentEvent:
    """One meter event the gateway was asked to send.

    Attributes:
        event_name: The Stripe meter's event name.
        customer_id: The Stripe customer.
        value: The value.
        identifier: The identifier Stripe deduplicates on.
        timestamp: The event time.
    """

    event_name: str
    customer_id: str
    value: int
    identifier: str
    timestamp: datetime


@dataclass
class RecordingGateway:
    """A meter event gateway that keeps every event it is sent.

    Attributes:
        events: The events, in order.
    """

    events: list[SentEvent] = field(default_factory=list)

    def send_meter_event(
        self, *, event_name: str, customer_id: str, value: int, identifier: str, timestamp: datetime
    ) -> None:
        """Keep an event.

        Args:
            event_name: The Stripe meter's event name.
            customer_id: The Stripe customer.
            value: The value.
            identifier: The identifier Stripe deduplicates on.
            timestamp: The event time.
        """
        self.events.append(
            SentEvent(
                event_name=event_name, customer_id=customer_id, value=value, identifier=identifier, timestamp=timestamp
            )
        )

    def meter_event_total(self, *, event_name: str, customer_id: str, start: datetime, end: datetime) -> int:
        """Total the kept events of a customer's meter in a range.

        Args:
            event_name: The Stripe meter's event name.
            customer_id: The Stripe customer.
            start: The inclusive start.
            end: The exclusive end.

        Returns:
            The summed value.
        """
        return sum(
            event.value
            for event in self.events
            if event.event_name == event_name and event.customer_id == customer_id and start <= event.timestamp < end
        )


def _ingest(counter: DynamoUsageCounter, org_id: str, window: datetime, size: int) -> None:
    """Count ingested bytes for an org in an hour.

    Args:
        counter: The usage counter.
        org_id: The org.
        window: The hour.
        size: The bytes.
    """
    batch = UsageBatch(
        org_id=parse_org_id(org_id),
        meter=INGEST_METER.name,
        batch_id=f"test-{window.isoformat()}",
        value=size,
        event_count=1,
        window_start=window,
    )
    asyncio.run(counter.add(batch))


def test_each_hour_reports_the_whole_megabytes_the_month_crossed(table: Table) -> None:
    """Hours report whole MB of month-to-date usage, a part MB carries forward, unbilled orgs are skipped."""
    del table
    counter = DynamoUsageCounter(usage_repository(get_settings()), SPANWAKE_METERS, clock=lambda: NOW)
    accounts = InMemoryBillingAccountStore()
    accounts.put(
        BillingAccount(
            tenant_id=ORG_ID, customer_id="cus_1", subscription_id="sub_1", status="active", quotas=quotas_for(30)
        )
    )
    gateway = RecordingGateway()
    runtime = build_metering_runtime(
        counter=counter, directory=AccountUsageDirectory(accounts), gateway=gateway, clock=lambda: NOW
    )
    _ingest(counter, ORG_ID, TEN, BYTES_PER_MEGABYTE * 3 // 2)
    _ingest(counter, ORG_ID, ELEVEN, BYTES_PER_MEGABYTE)
    _ingest(counter, UNBILLED_ORG_ID, TEN, BYTES_PER_MEGABYTE * 5)

    first = asyncio.run(report_usage_handler({"window_start": TEN.isoformat()}, None, runtime=runtime))
    second = asyncio.run(report_usage_handler({"window_start": ELEVEN.isoformat()}, None, runtime=runtime))
    rerun = asyncio.run(report_usage_handler({"window_start": ELEVEN.isoformat()}, None, runtime=runtime))

    assert [(event.event_name, event.customer_id, event.value) for event in gateway.events] == [
        ("spanwake_ingest_mb", "cus_1", 1),
        ("spanwake_ingest_mb", "cus_1", 1),
    ]
    assert gateway.events[0].identifier == f"{ORG_ID}:obs.ingest_bytes:2026-12-09T10:00:00Z"
    assert (first.sent, second.sent, rerun.sent) == (1, 1, 0)
    assert rerun.already_reported == 1
