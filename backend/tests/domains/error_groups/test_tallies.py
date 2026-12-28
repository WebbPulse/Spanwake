"""A group's occurrences per release and per environment: counting, caps and tenant isolation."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from typing import TYPE_CHECKING

from app.domains.error_groups.grouping import aggregate, log_occurrences
from app.domains.error_groups.models import GroupTallies, Tally
from app.domains.error_groups.store import MAX_BATCH_TALLIES, MAX_TALLIED_VALUES
from tests.domains.error_groups.conftest import NANOS, ORG_ID, OTHER_ORG_ID, exception_log

if TYPE_CHECKING:
    from app.domains.error_groups.store import DynamoErrorGroupStore
    from app.domains.ingest.rows import LogRow


def _error(release: str = "", environment: str = "", *, tenant_id: str = ORG_ID, second: int = 0) -> LogRow:
    """Build one occurrence of the same error.

    Args:
        release: Its release.
        environment: Its environment.
        tenant_id: The org it belongs to.
        second: Seconds after `NOW` it happens.

    Returns:
        The row.
    """
    row = exception_log("KeyError", "missing", "", tenant_id=tenant_id)
    return replace(
        row,
        environment=environment,
        resource={"service.version": release} if release else {},
        timestamp_unix_nano=NANOS + second * 1_000_000_000,
    )


def _ingest(store: DynamoErrorGroupStore, *rows: LogRow) -> str:
    """Group one batch of the same error into the store.

    Args:
        store: The store.
        *rows: The batch.

    Returns:
        The group's id.
    """
    updates = aggregate(log_occurrences(rows))
    asyncio.run(store.record(updates))
    return updates[0].group_id


def _tallies(store: DynamoErrorGroupStore, group_id: str, org_id: str = ORG_ID) -> GroupTallies:
    """Read a group's counts.

    Args:
        store: The store.
        group_id: The group.
        org_id: The org.

    Returns:
        The counts.
    """
    return asyncio.run(store.tallies(org_id, group_id))


def test_occurrences_count_per_release_and_environment(group_store: DynamoErrorGroupStore) -> None:
    """Batches add up per name, new names join, and unnamed occurrences count for none."""
    _ingest(group_store, _error("1.0", "staging", second=5), _error("1.0", "production"), _error())
    group_id = _ingest(group_store, _error("1.1", "production", second=9), _error("1.0", "production", second=7))
    tallies = _tallies(group_store, group_id)
    assert tallies.releases == {
        "1.0": Tally(count=3, last_seen_unix_nano=NANOS + 7_000_000_000),
        "1.1": Tally(count=1, last_seen_unix_nano=NANOS + 9_000_000_000),
    }
    assert list(tallies.releases) == ["1.0", "1.1"]
    assert {name: tally.count for name, tally in tallies.environments.items()} == {"production": 3, "staging": 1}


def test_names_that_cannot_be_filtered_on_are_not_counted(group_store: DynamoErrorGroupStore) -> None:
    """A name too long for the filters is left out while the rest of the batch counts."""
    group_id = _ingest(group_store, _error("x" * 129, "é" * 65), _error("1.0", "production"))
    tallies = _tallies(group_store, group_id)
    assert (list(tallies.releases), list(tallies.environments)) == (["1.0"], ["production"])


def test_one_batch_counts_its_most_frequent_names(group_store: DynamoErrorGroupStore) -> None:
    """A batch with too many names counts the busiest ones."""
    rows = [_error(f"r{n:03}", f"e{n:03}") for n in range(MAX_BATCH_TALLIES + 5)]
    tallies = _tallies(group_store, _ingest(group_store, *rows, _error("r024", "e024")))
    assert len(tallies.releases) == len(tallies.environments) == MAX_BATCH_TALLIES
    assert tallies.releases["r024"].count == tallies.environments["e024"].count == 2


def test_a_full_group_keeps_its_environments_and_its_newest_releases(group_store: DynamoErrorGroupStore) -> None:
    """Past the cap a new environment is refused, and a new release replaces the longest idle one."""
    for start in range(0, MAX_TALLIED_VALUES, MAX_BATCH_TALLIES):
        names = range(start, start + MAX_BATCH_TALLIES)
        _ingest(group_store, *(_error(f"r{n:03}", f"e{n:03}", second=n) for n in names))
    _ingest(group_store, _error("r000", "e000", second=500))
    group_id = _ingest(group_store, _error("new", "new", second=600), _error("new", "e001", second=601))
    tallies = _tallies(group_store, group_id)
    assert len(tallies.releases) == len(tallies.environments) == MAX_TALLIED_VALUES
    assert tallies.releases["new"].count == 2
    assert "r000" in tallies.releases
    assert "r001" not in tallies.releases
    assert "new" not in tallies.environments
    assert tallies.environments["e001"].count == 2


def test_counts_are_isolated_per_org(group_store: DynamoErrorGroupStore) -> None:
    """The same bug in two orgs counts apart, and neither reads the other's names."""
    group_id = _ingest(group_store, _error("mine", "production"))
    assert _tallies(group_store, group_id, OTHER_ORG_ID) == GroupTallies(releases={}, environments={})
    assert _ingest(group_store, _error("theirs", "staging", tenant_id=OTHER_ORG_ID)) == group_id
    assert list(_tallies(group_store, group_id).releases) == ["mine"]
    assert list(_tallies(group_store, group_id, OTHER_ORG_ID).releases) == ["theirs"]
