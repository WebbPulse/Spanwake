"""An org's ingested bytes and events by signal, counted per UTC day on the main table.

One item per org, UTC day and signal: `INGEST_SIGNAL#<org_id>` / `DAY#<YYYY-MM-DD>#<signal>`,
holding `ingested_bytes` and `events`. Everything counted for an org is in its own partition.

The split explains the billed total and is never billed itself. Ingest counts it once a batch is
stored and drops a count that fails, so a day's split can add up to less than its billed bytes,
as it does for the day this counting began. An item expires `KEPT_FOR` after its day.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import TYPE_CHECKING, Final, Literal, Protocol, get_args

from boto3.dynamodb.conditions import Key
from webbpulse.dynamodb import ttl_at

from app.db import TTL_ATTRIBUTE

if TYPE_CHECKING:
    from collections.abc import Mapping

    from webbpulse.dynamodb import Repository
    from webbpulse.tenancy import OrgId

type UsageSignal = Literal["logs", "spans", "errors"]
"""What an ingested row counts as; an error log counts as an error only, so the signals never overlap."""

USAGE_SIGNALS: Final[tuple[UsageSignal, ...]] = get_args(UsageSignal.__value__)
"""Every usage signal."""

KEPT_FOR: Final = timedelta(days=400)
"""How long a day's counts are kept after it: over a year, well past the two months the usage route reads."""


@dataclass(frozen=True, slots=True, kw_only=True)
class SignalCount:
    """One signal's ingest.

    Attributes:
        ingested_bytes: The stored size of its rows.
        events: How many rows it had.
    """

    ingested_bytes: int = 0
    events: int = 0

    def __add__(self, other: SignalCount) -> SignalCount:
        """Add two counts.

        Args:
            other: The other count.

        Returns:
            The sum.
        """
        return SignalCount(ingested_bytes=self.ingested_bytes + other.ingested_bytes, events=self.events + other.events)


class SignalCounter(Protocol):
    """Counts stored batches by signal."""

    async def record(self, org_id: OrgId, counts: Mapping[UsageSignal, SignalCount], *, at: datetime) -> None:
        """Add one batch's counts to its org's day.

        Args:
            org_id: The org the ingest key belongs to.
            counts: The batch's count by signal.
            at: The aware time the batch was counted for billing.
        """
        ...


class DynamoSignalUsage:
    """Counts and reads each org's ingest by signal, in DynamoDB."""

    def __init__(self, repo: Repository) -> None:
        """Bind the table.

        Args:
            repo: The repository over the main table.
        """
        self._repo = repo

    async def record(self, org_id: OrgId, counts: Mapping[UsageSignal, SignalCount], *, at: datetime) -> None:
        """Add one batch's counts to its org's day, one atomic add per signal.

        Args:
            org_id: The org the ingest key belongs to.
            counts: The batch's count by signal.
            at: The aware time the batch was counted for billing.
        """
        await asyncio.to_thread(self._add, org_id, counts, at.astimezone(UTC))

    def _add(self, org_id: OrgId, counts: Mapping[UsageSignal, SignalCount], at: datetime) -> None:
        """Write each signal's counts.

        Args:
            org_id: The org.
            counts: The count by signal.
            at: The UTC time counted.
        """
        midnight = at.replace(hour=0, minute=0, second=0, microsecond=0)
        for signal, count in counts.items():
            self._repo.update(
                {"PK": _partition(org_id), "SK": f"{_day_prefix(at.date())}{signal}"},
                update_expression="SET #expires = :expires ADD ingested_bytes :bytes, events :events",
                expression_values={
                    ":bytes": count.ingested_bytes,
                    ":events": count.events,
                    ":expires": ttl_at(midnight + KEPT_FOR),
                },
                expression_names={"#expires": TTL_ATTRIBUTE},
            )

    async def daily(
        self, org_id: OrgId, *, first: date, last: date
    ) -> Mapping[date, Mapping[UsageSignal, SignalCount]]:
        """Read an org's counts for a range of UTC days.

        Args:
            org_id: The org.
            first: The first day.
            last: The last day, inclusive.

        Returns:
            The count by signal of each day that has any, leaving out signals that day had none of.
        """
        return await asyncio.to_thread(self._daily, org_id, first, last)

    def _daily(self, org_id: OrgId, first: date, last: date) -> Mapping[date, Mapping[UsageSignal, SignalCount]]:
        """Query the range in one page, since a month holds under a hundred small items.

        Args:
            org_id: The org.
            first: The first day.
            last: The last day, inclusive.

        Returns:
            The count by signal of each day.
        """
        condition = Key("PK").eq(_partition(org_id)) & Key("SK").between(
            _day_prefix(first), _day_prefix(last + timedelta(days=1))
        )
        days: dict[date, dict[UsageSignal, SignalCount]] = {}
        for item in self._repo.query(condition, limit=None, consistent=True).items:
            _, day, stored_signal = str(item["SK"]).split("#")
            count = SignalCount(ingested_bytes=int(item["ingested_bytes"]), events=int(item["events"]))
            days.setdefault(date.fromisoformat(day), {}).update(
                {signal: count for signal in USAGE_SIGNALS if signal == stored_signal}
            )
        return days


def _partition(org_id: OrgId) -> str:
    """Build the partition key an org's counts are kept under.

    Args:
        org_id: The org.

    Returns:
        The partition key.
    """
    return f"INGEST_SIGNAL#{org_id}"


def _day_prefix(day: date) -> str:
    """Build the sort key prefix of a day's counts.

    Args:
        day: The UTC day.

    Returns:
        The prefix.
    """
    return f"DAY#{day.isoformat()}#"
