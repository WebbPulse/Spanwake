"""The hourly usage push: what it sends, what it skips, and that a rerun never double bills."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone

import pytest

from app.domains.billing.catalogue import INGEST, RETENTION_90D, RETENTION_365D, RetentionDays, quotas_for
from app.domains.billing.memory import InMemoryBillingAccountStore, InMemoryUsageReportLedger
from app.domains.billing.ports import BillingAccount, SubscriptionStatus
from app.domains.billing.reporter import HourNotFinishedError, UsageReporter, hour_start
from tests.domains.billing.conftest import FakeUsageSource, FixedClock, RecordingSink

HOUR = datetime(2026, 12, 9, 10, tzinfo=UTC)
MB = 1_000_000


def _account(tenant_id: str, *, retention: RetentionDays = 30, status: SubscriptionStatus = "active") -> BillingAccount:
    """Build an account for a tenant.

    Args:
        tenant_id: The tenant.
        retention: Its retention tier.
        status: Its subscription status.

    Returns:
        The account, its customer named after the tenant.
    """
    return BillingAccount(
        tenant_id=tenant_id,
        customer_id=f"cus_{tenant_id}",
        subscription_id=f"sub_{tenant_id}",
        status=status,
        quotas=quotas_for(retention),
    )


class Harness:
    """A reporter wired to in-memory stores and the test fakes."""

    def __init__(self) -> None:
        """Wire the reporter."""
        self.accounts = InMemoryBillingAccountStore()
        self.usage = FakeUsageSource()
        self.sink = RecordingSink()
        self.ledger = InMemoryUsageReportLedger()
        self.clock = FixedClock()
        self.reporter = UsageReporter(
            accounts=self.accounts, usage=self.usage, sink=self.sink, ledger=self.ledger, clock=self.clock
        )


@pytest.fixture
def harness() -> Harness:
    """Build a fresh harness.

    Returns:
        The harness.
    """
    return Harness()


def test_sends_whole_megabytes_to_the_ingest_meter(harness: Harness) -> None:
    """A tenant's hour is sent once, in whole megabytes, under the deterministic identifier."""
    harness.accounts.put(_account("t1"))
    harness.usage.add("t1", HOUR + timedelta(minutes=5), 3 * MB + 400_000)

    report = harness.reporter.report_hour(HOUR + timedelta(minutes=30))

    assert report.hour == HOUR
    assert [(e.event_name, e.customer_id, e.value, e.identifier, e.timestamp) for e in harness.sink.events] == [
        (INGEST.event_name, "cus_t1", 3, "t1:ingest:2026-12-09T10", HOUR),
    ]


def test_rerunning_an_hour_does_not_double_bill(harness: Harness) -> None:
    """A second run of the same hour sends nothing and counts the skipped figures."""
    harness.accounts.put(_account("t1", retention=90))
    harness.usage.add("t1", HOUR, 5 * MB)

    first = harness.reporter.report_hour(HOUR)
    second = harness.reporter.report_hour(HOUR)

    assert len(first.sent) == 2
    assert second.sent == ()
    assert second.already_reported == 2
    assert len(harness.sink.events) == 2


def test_a_run_that_failed_midway_resends_only_what_was_not_recorded(harness: Harness) -> None:
    """After a failure, the rerun sends the remaining figures and never the ones already recorded."""
    harness.accounts.put(_account("t1"))
    harness.accounts.put(_account("t2"))
    harness.usage.add("t1", HOUR, 2 * MB)
    harness.usage.add("t2", HOUR, 7 * MB)
    harness.sink.fail_after = 1

    with pytest.raises(ConnectionError):
        harness.reporter.report_hour(HOUR)
    harness.sink.fail_after = None
    rerun = harness.reporter.report_hour(HOUR)

    assert [(e.customer_id, e.value) for e in harness.sink.events] == [("cus_t1", 2), ("cus_t2", 7)]
    assert rerun.already_reported == 1


def test_identifiers_are_stable_across_runs_so_stripe_deduplicates_a_lost_record(harness: Harness) -> None:
    """When the ledger loses a record, the resent event carries the same identifier Stripe already saw."""
    harness.accounts.put(_account("t1"))
    harness.usage.add("t1", HOUR, MB)
    harness.reporter.report_hour(HOUR)

    other = UsageReporter(
        accounts=harness.accounts,
        usage=harness.usage,
        sink=harness.sink,
        ledger=InMemoryUsageReportLedger(),
        clock=harness.clock,
    )
    other.report_hour(HOUR)

    assert [e.identifier for e in harness.sink.events] == ["t1:ingest:2026-12-09T10"] * 2


def test_retention_add_on_meters_follow_the_tier(harness: Harness) -> None:
    """Every megabyte also goes to the tenant's retention add-on meter, and only that one."""
    harness.accounts.put(_account("short"))
    harness.accounts.put(_account("mid", retention=90))
    harness.accounts.put(_account("long", retention=365))
    for tenant in ("short", "mid", "long"):
        harness.usage.add(tenant, HOUR, 4 * MB)

    harness.reporter.report_hour(HOUR)

    assert sorted((e.customer_id, e.event_name) for e in harness.sink.events) == sorted(
        [
            ("cus_short", INGEST.event_name),
            ("cus_mid", INGEST.event_name),
            ("cus_mid", RETENTION_90D.event_name),
            ("cus_long", INGEST.event_name),
            ("cus_long", RETENTION_365D.event_name),
        ]
    )


def test_zero_usage_sends_nothing(harness: Harness) -> None:
    """A tenant with less than a whole new megabyte sends no event."""
    harness.accounts.put(_account("t1"))
    harness.usage.add("t1", HOUR, MB - 1)

    report = harness.reporter.report_hour(HOUR)

    assert report.sent == ()


def test_sub_megabyte_remainders_carry_into_the_next_hour(harness: Harness) -> None:
    """Fractions of a megabyte are not lost hour by hour; the month-to-date total decides."""
    harness.accounts.put(_account("t1"))
    harness.usage.add("t1", HOUR, 600_000)
    harness.usage.add("t1", HOUR + timedelta(hours=1), 600_000)
    harness.clock.now = HOUR + timedelta(hours=3)

    harness.reporter.report_hour(HOUR)
    harness.reporter.report_hour(HOUR + timedelta(hours=1))

    assert [(e.timestamp, e.value) for e in harness.sink.events] == [(HOUR + timedelta(hours=1), 1)]


def test_unmetered_tenants_are_skipped(harness: Harness) -> None:
    """Cancelled and unpaid subscriptions report nothing; past due ones still do."""
    harness.accounts.put(_account("gone", status="canceled"))
    harness.accounts.put(_account("unpaid", status="unpaid"))
    harness.accounts.put(_account("late", status="past_due"))
    for tenant in ("gone", "unpaid", "late"):
        harness.usage.add(tenant, HOUR, 2 * MB)

    harness.reporter.report_hour(HOUR)

    assert [e.customer_id for e in harness.sink.events] == ["cus_late"]


def test_an_unfinished_hour_is_refused(harness: Harness) -> None:
    """The hour still in progress cannot be reported, so its partial usage is never sealed."""
    harness.accounts.put(_account("t1"))

    with pytest.raises(HourNotFinishedError):
        harness.reporter.report_hour(harness.clock.now)


def test_hour_start_needs_a_timezone() -> None:
    """A naive moment is refused rather than guessed at."""
    with pytest.raises(ValueError, match="timezone"):
        hour_start(datetime(2026, 12, 9, 10))  # noqa: DTZ001


def test_hour_start_converts_to_utc() -> None:
    """A moment in another zone lands in its UTC hour."""
    eastern = datetime(2026, 12, 9, 0, 45, tzinfo=timezone(timedelta(hours=-5)))
    assert hour_start(eastern) == datetime(2026, 12, 9, 5, tzinfo=UTC)
