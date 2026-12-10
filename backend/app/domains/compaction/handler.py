"""The scheduled compaction run: read the EventBridge Scheduler input, compact, and summarise.

The schedule's input is untrusted JSON. With no `hours` it compacts the last `lookback_hours`
closed hours, so an hour a failed or skipped run missed is picked up by the next one; with
`hours` it compacts exactly those, for backfills, as long as each one is closed. The run stops
starting partitions once the invocation has less than a safety margin left, and the next run
resumes them.

The Lambda function binding this to the S3 store, its schedule and its IAM arrive with OBS-7's
storage infrastructure.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Final, Protocol, TypedDict

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from app.domains.compaction.planning import DEFAULT_GRACE, closed_hours

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from app.domains.compaction.service import Compactor

DEFAULT_LOOKBACK_HOURS: Final = 3
"""How many closed hours a scheduled run revisits."""

SAFETY_MARGIN: Final = timedelta(minutes=3)
"""The time left in an invocation below which no further partition is started."""


class CompactionEvent(BaseModel):
    """The schedule's input.

    Attributes:
        hours: Specific hours to compact, timezone-aware; None for the most recent closed hours.
        lookback_hours: How many of the most recent closed hours to compact when `hours` is None.
    """

    model_config = ConfigDict(frozen=True, extra="ignore")

    hours: tuple[AwareDatetime, ...] | None = Field(default=None, max_length=168)
    lookback_hours: int = Field(default=DEFAULT_LOOKBACK_HOURS, ge=1, le=48)


class CompactionSummary(TypedDict):
    """What a run did, returned as the invocation's result.

    Attributes:
        hours: The hours compacted, ISO 8601 in UTC.
        partitions: Partitions found.
        compacted: Partitions rewritten or recovered.
        unchanged: Partitions with nothing worth rewriting.
        tombstoned: Partitions skipped because their tenant is being deleted.
        failed: Partitions left as they were after an error.
        deferred: Partitions left for the next run for lack of time.
        files_removed: Small files deleted.
        files_written: Merged files written.
    """

    hours: list[str]
    partitions: int
    compacted: int
    unchanged: int
    tombstoned: int
    failed: int
    deferred: int
    files_removed: int
    files_written: int


class LambdaContext(Protocol):
    """The part of the Lambda context a run reads."""

    def get_remaining_time_in_millis(self) -> int:
        """Report the time left in the invocation.

        Returns:
            Milliseconds until the function times out.
        """
        ...


def hours_to_compact(
    event: CompactionEvent, now: datetime, *, grace: timedelta = DEFAULT_GRACE
) -> tuple[datetime, ...]:
    """Pick the hours a run compacts, never one that is still open.

    Args:
        event: The validated input.
        now: The current time, timezone-aware.
        grace: How long after an hour ends before it is closed.

    Returns:
        Each hour's start in UTC, oldest first, without duplicates.
    """
    if event.hours is None:
        return closed_hours(now, lookback_hours=event.lookback_hours, grace=grace)
    latest_closed = closed_hours(now, lookback_hours=1, grace=grace)[0]
    starts = {hour.astimezone(UTC).replace(minute=0, second=0, microsecond=0) for hour in event.hours}
    return tuple(sorted(start for start in starts if start <= latest_closed))


def time_checker(context: LambdaContext, margin: timedelta = SAFETY_MARGIN) -> Callable[[], bool]:
    """Build the check a run makes before starting each partition.

    Args:
        context: The invocation's Lambda context.
        margin: The time that must remain to start another partition.

    Returns:
        A function that is True while more than the margin remains.
    """
    margin_millis = margin.total_seconds() * 1000

    def has_time() -> bool:
        """Check the time left against the margin.

        Returns:
            True while more than the margin remains.
        """
        return context.get_remaining_time_in_millis() > margin_millis

    return has_time


def run_compaction(
    payload: Mapping[str, object], *, compactor: Compactor, now: datetime, has_time: Callable[[], bool]
) -> CompactionSummary:
    """Validate the schedule's input, compact the chosen hours, and summarise.

    Args:
        payload: The raw event the schedule delivered.
        compactor: The compactor over the partition store.
        now: The current time, timezone-aware.
        has_time: Called before each partition; False defers the rest.

    Returns:
        The run's summary.

    Raises:
        pydantic.ValidationError: When the input is malformed.
    """
    event = CompactionEvent.model_validate(payload)
    hours = hours_to_compact(event, now)
    results = compactor.run(hours, has_time=has_time) if hours else ()
    return CompactionSummary(
        hours=[f"{hour:%Y-%m-%dT%H:00Z}" for hour in hours],
        partitions=len(results),
        compacted=sum(result.outcome == "compacted" for result in results),
        unchanged=sum(result.outcome == "unchanged" for result in results),
        tombstoned=sum(result.outcome == "tombstoned" for result in results),
        failed=sum(result.outcome == "failed" for result in results),
        deferred=sum(result.outcome == "deferred" for result in results),
        files_removed=sum(result.files_removed for result in results),
        files_written=sum(result.files_written for result in results),
    )
