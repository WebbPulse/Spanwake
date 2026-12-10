"""The scheduled run: input validation, hour choice, time budget and summary."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import pytest
from pydantic import ValidationError

from app.domains.compaction.handler import CompactionEvent, hours_to_compact, run_compaction, time_checker
from tests.domains.compaction.conftest import HOUR, NOW, TENANT_A, TENANT_B, partition

if TYPE_CHECKING:
    from app.domains.compaction.local import InMemoryTenantTombstones
    from app.domains.compaction.service import Compactor
    from tests.domains.compaction.conftest import Bucket


class FakeContext:
    """A Lambda context with a fixed time left."""

    def __init__(self, remaining_millis: int) -> None:
        """Hold the time left.

        Args:
            remaining_millis: Milliseconds until the timeout.
        """
        self.remaining_millis = remaining_millis

    def get_remaining_time_in_millis(self) -> int:
        """Report the time left.

        Returns:
            The fixed milliseconds.
        """
        return self.remaining_millis


def test_the_default_run_revisits_the_recent_closed_hours() -> None:
    """With no hours given, the lookback's closed hours are compacted."""
    hours = hours_to_compact(CompactionEvent(lookback_hours=2), NOW)

    assert hours == (HOUR - timedelta(hours=1), HOUR)


def test_explicit_hours_are_floored_deduplicated_and_never_open() -> None:
    """Backfill hours are normalised to hour starts, and an hour still open is dropped."""
    event = CompactionEvent.model_validate(
        {"hours": ["2026-12-09T07:40:00+00:00", "2026-12-09T07:05:00Z", "2026-12-09T08:30:00Z", "2026-12-09T09:00:00Z"]}
    )

    assert hours_to_compact(event, NOW) == (HOUR,)


@pytest.mark.parametrize(
    "payload",
    [
        {"lookback_hours": 0},
        {"lookback_hours": 49},
        {"hours": ["2026-12-09T07:00:00"]},
        {"hours": "soon"},
    ],
)
def test_malformed_input_is_refused(payload: dict[str, object], compactor: Compactor) -> None:
    """Out-of-range lookbacks, naive times and wrong shapes fail validation before any work."""
    with pytest.raises(ValidationError):
        run_compaction(payload, compactor=compactor, now=NOW, has_time=lambda: True)


def test_a_run_summarises_every_partition(
    bucket: Bucket, compactor: Compactor, tombstones: InMemoryTenantTombstones
) -> None:
    """The summary counts each partition's outcome and the files moved."""
    bucket.small_files(partition(TENANT_A), 6)
    bucket.small_files(partition(TENANT_B), 6)
    tombstones.tenants.add(TENANT_B)

    summary = run_compaction({"lookback_hours": 1}, compactor=compactor, now=NOW, has_time=lambda: True)

    assert summary == {
        "hours": ["2026-12-09T07:00Z"],
        "partitions": 2,
        "compacted": 1,
        "unchanged": 0,
        "tombstoned": 1,
        "failed": 0,
        "deferred": 0,
        "files_removed": 6,
        "files_written": 1,
    }


def test_an_open_hour_is_never_touched(bucket: Bucket, compactor: Compactor) -> None:
    """Files in the current hour stay as they are, however many there are."""
    open_hour = datetime(2026, 12, 9, 8, tzinfo=UTC)
    target = partition(hour=open_hour)
    bucket.small_files(target, 8)
    before = bucket.names(target)

    summary = run_compaction({}, compactor=compactor, now=NOW, has_time=lambda: True)

    assert open_hour.strftime("%Y-%m-%dT%H:00Z") not in summary["hours"]
    assert bucket.names(target) == before


def test_the_time_checker_stops_inside_the_safety_margin() -> None:
    """A run keeps starting partitions only while more than the margin remains."""
    margin = timedelta(minutes=3)

    assert time_checker(FakeContext(181_000), margin)()
    assert not time_checker(FakeContext(180_000), margin)()
