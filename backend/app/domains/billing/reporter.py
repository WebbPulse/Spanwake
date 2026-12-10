"""The hourly push of each metered tenant's ingest to Stripe meters.

For one finished UTC hour, every metered tenant's ingest is turned into whole megabytes and
sent to the ingest meter, and to the retention add-on meter when the tenant is on a longer
tier. A figure is sent at most once per (tenant, hour, meter): the ledger skips figures
already recorded, and each event carries a deterministic identifier and idempotency key, so a
crash between sending and recording resends a figure Stripe has already deduplicated.

Megabytes are counted from the start of the UTC month: an hour's figure is the whole
megabytes through its end less those through its start, so sub-megabyte remainders carry
into the next hour instead of being dropped every hour.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Final

from app.domains.billing.catalogue import BYTES_PER_MEGABYTE, ingest_prices
from app.domains.billing.ports import MeterEvent, ReportKey

if TYPE_CHECKING:
    from app.domains.billing.ports import (
        BillingAccount,
        BillingAccountStore,
        IngestUsageSource,
        MeterEventSink,
        UsageReportLedger,
    )

Clock = Callable[[], datetime]
"""Returns the current time, with a timezone."""

HOUR: Final = timedelta(hours=1)
"""The reporting window."""


class HourNotFinishedError(ValueError):
    """The hour asked for has not ended, so its usage is not final."""


@dataclass(frozen=True, slots=True, kw_only=True)
class HourReport:
    """What one hour's run sent.

    Attributes:
        hour: The start of the UTC hour reported.
        sent: The events sent to Stripe.
        already_reported: How many figures the ledger skipped as sent by an earlier run.
    """

    hour: datetime
    sent: tuple[MeterEvent, ...]
    already_reported: int


def hour_start(moment: datetime) -> datetime:
    """Truncate a moment to the start of its UTC hour.

    Args:
        moment: The moment, with a timezone.

    Returns:
        The start of the UTC hour holding it.

    Raises:
        ValueError: When the moment has no timezone.
    """
    if moment.tzinfo is None:
        msg = "the moment needs a timezone"
        raise ValueError(msg)
    return moment.astimezone(UTC).replace(minute=0, second=0, microsecond=0)


class UsageReporter:
    """Sends each metered tenant's hourly ingest to Stripe, once."""

    def __init__(
        self,
        *,
        accounts: BillingAccountStore,
        usage: IngestUsageSource,
        sink: MeterEventSink,
        ledger: UsageReportLedger,
        clock: Clock,
    ) -> None:
        """Hold the seams the reporter reads and writes through.

        Args:
            accounts: Where metered tenants and their Stripe customers are listed.
            usage: Where ingested bytes are read.
            sink: Where meter events are sent.
            ledger: Where sent figures are remembered.
            clock: The current time, which an hour must have ended by.
        """
        self._accounts = accounts
        self._usage = usage
        self._sink = sink
        self._ledger = ledger
        self._clock = clock

    def report_hour(self, moment: datetime) -> HourReport:
        """Report the UTC hour holding a moment for every metered tenant.

        Args:
            moment: Any moment in the hour, with a timezone.

        Returns:
            What was sent and what was skipped.

        Raises:
            HourNotFinishedError: When the hour has not ended yet.
        """
        start = hour_start(moment)
        if start + HOUR > self._clock():
            msg = f"the hour starting {start.isoformat()} has not ended"
            raise HourNotFinishedError(msg)
        sent: list[MeterEvent] = []
        already_reported = 0
        for account in self._accounts.metered():
            keys = [
                (price, ReportKey(tenant_id=account.tenant_id, hour=start, meter=price.meter))
                for price in ingest_prices(account.quotas.retention_days)
            ]
            pending = [(price, key) for price, key in keys if not self._ledger.is_reported(key)]
            already_reported += len(keys) - len(pending)
            if not pending:
                continue
            megabytes = self._megabytes_in_hour(account, start)
            for price, key in pending:
                if megabytes > 0:
                    event = MeterEvent(
                        event_name=price.event_name,
                        customer_id=account.customer_id,
                        value=megabytes,
                        identifier=key.identifier,
                        timestamp=start,
                    )
                    self._sink.send(event)
                    sent.append(event)
                self._ledger.mark_reported(key)
        return HourReport(hour=start, sent=tuple(sent), already_reported=already_reported)

    def _megabytes_in_hour(self, account: BillingAccount, start: datetime) -> int:
        """Count the whole megabytes a tenant's month-to-date ingest gained in an hour.

        Args:
            account: The tenant's account.
            start: The start of the UTC hour.

        Returns:
            Whole megabytes through the hour's end less whole megabytes through its start.
        """
        month = start.replace(day=1, hour=0)
        before = self._usage.ingested_bytes(account.tenant_id, start=month, end=start)
        through = self._usage.ingested_bytes(account.tenant_id, start=month, end=start + HOUR)
        return through // BYTES_PER_MEGABYTE - before // BYTES_PER_MEGABYTE
