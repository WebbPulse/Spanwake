"""Partition selection: closed hours, partition discovery and file grouping."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import pytest

from app.domains.compaction.planning import CompactionPolicy, closed_hours, discover_partitions, plan_groups
from app.domains.compaction.ports import StoredObject
from tests.domains.compaction.conftest import HOUR, TENANT_A, TENANT_B, log_rows, partition

if TYPE_CHECKING:
    from tests.domains.compaction.conftest import Bucket, FaultyStore


def objects(*sizes: int, name: str = "part-{index}.parquet") -> list[StoredObject]:
    """Build objects of the given sizes under one prefix.

    Args:
        sizes: Each object's size.
        name: The name template, formatted with the object's index.

    Returns:
        The objects.
    """
    return [StoredObject(key=f"p/{name.format(index=index)}", size=size) for index, size in enumerate(sizes)]


@pytest.mark.parametrize(
    ("now", "latest"),
    [
        (datetime(2026, 12, 9, 8, 14, tzinfo=UTC), datetime(2026, 12, 9, 6, tzinfo=UTC)),
        (datetime(2026, 12, 9, 8, 15, tzinfo=UTC), datetime(2026, 12, 9, 7, tzinfo=UTC)),
        (datetime(2026, 12, 9, 0, 20, tzinfo=UTC), datetime(2026, 12, 8, 23, tzinfo=UTC)),
    ],
)
def test_an_hour_closes_only_after_the_grace_period(now: datetime, latest: datetime) -> None:
    """The newest closed hour is the one that ended at least the grace period ago."""
    assert closed_hours(now, lookback_hours=1, grace=timedelta(minutes=15)) == (latest,)


def test_closed_hours_are_listed_oldest_first() -> None:
    """A lookback lists consecutive hours ending at the newest closed one."""
    hours = closed_hours(datetime(2026, 12, 9, 9, 30, tzinfo=UTC), lookback_hours=3)

    assert hours == (
        datetime(2026, 12, 9, 6, tzinfo=UTC),
        datetime(2026, 12, 9, 7, tzinfo=UTC),
        datetime(2026, 12, 9, 8, tzinfo=UTC),
    )


def test_discovery_finds_each_tenant_signal_and_hour(bucket: Bucket, store: FaultyStore) -> None:
    """Every partition holding objects in the requested hours is found, and no other."""
    earlier = HOUR - timedelta(hours=1)
    bucket.write(partition(TENANT_A), "a.parquet", log_rows(TENANT_A, 1))
    bucket.write(partition(TENANT_B), "b.parquet", log_rows(TENANT_B, 1))
    bucket.write(partition(TENANT_A, hour=earlier), "old.parquet", log_rows(TENANT_A, 1))

    found = discover_partitions(store, [HOUR])

    assert found == [partition(TENANT_A), partition(TENANT_B)]
    assert discover_partitions(store, [earlier, HOUR]) == [
        partition(TENANT_A, hour=earlier),
        partition(TENANT_A),
        partition(TENANT_B),
    ]


def test_discovery_ignores_malformed_segments(bucket: Bucket, store: FaultyStore) -> None:
    """Prefixes that are not a valid retention, tenant or signal are never compacted."""
    bucket.write(partition(), "a.parquet", log_rows(TENANT_A, 1))
    for stray in ("ret=abc", "ret=30/tenant=*", "ret=30/tenant=tenant-a/signal=metrics", "scratch"):
        (store.root / stray / "dt=2026-12-09" / "hour=07").mkdir(parents=True, exist_ok=True)

    assert discover_partitions(store, [HOUR]) == [partition()]


def test_too_few_small_files_plan_nothing() -> None:
    """A partition at or under the small-file threshold is left alone."""
    policy = CompactionPolicy(min_small_files=3, small_file_bytes=100, target_bytes=1000)

    assert plan_groups(objects(10, 10, 10), policy) == ()


def test_large_files_and_other_objects_are_not_candidates() -> None:
    """Only Parquet files under the small-file size are merged."""
    policy = CompactionPolicy(min_small_files=1, small_file_bytes=100, target_bytes=1000)
    stored = [*objects(10, 500, 10), StoredObject(key="p/_compaction-x.json", size=5)]

    [group] = plan_groups(stored, policy)

    assert [item.key for item in group] == ["p/part-0.parquet", "p/part-2.parquet"]


def test_groups_stay_within_the_target_and_singletons_are_dropped() -> None:
    """Files pack into groups no larger than the target; a group of one is not rewritten."""
    policy = CompactionPolicy(min_small_files=1, small_file_bytes=100, target_bytes=200)

    groups = plan_groups(objects(90, 90, 90, 90, 90), policy)

    assert [[item.size for item in group] for group in groups] == [[90, 90], [90, 90]]


@pytest.mark.parametrize(
    "policy",
    [
        {"min_small_files": 0},
        {"small_file_bytes": 0},
        {"target_bytes": 0},
        {"small_file_bytes": 200, "target_bytes": 100},
    ],
)
def test_an_unusable_policy_is_refused(policy: dict[str, int]) -> None:
    """Thresholds that could never compact, or could loop, are rejected."""
    with pytest.raises(ValueError, match="must"):
        CompactionPolicy(**policy)
