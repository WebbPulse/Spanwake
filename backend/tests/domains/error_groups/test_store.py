"""The DynamoDB error group store: counting, triage states, hourly counts and tenant isolation."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from typing import TYPE_CHECKING

from app.domains.error_groups.grouping import aggregate, hour_bucket, log_occurrences
from app.domains.error_groups.models import GroupFilters
from tests.domains.error_groups.conftest import (
    NANOS,
    ORG_ID,
    OTHER_ORG_ID,
    PYTHON_TRACEBACK_V1,
    PYTHON_TRACEBACK_V2,
    STATE_CHANGE_NANOS,
    exception_log,
)

if TYPE_CHECKING:
    from app.domains.error_groups.models import ErrorGroup
    from app.domains.error_groups.store import DynamoErrorGroupStore
    from app.domains.ingest.rows import LogRow

HOUR_NANOS = 3_600 * 1_000_000_000


def _key_error(*, tenant_id: str = ORG_ID, offset_hours: int = 0, stacktrace: str = PYTHON_TRACEBACK_V1) -> LogRow:
    """Build one occurrence of the fixture KeyError.

    Args:
        tenant_id: The org it belongs to.
        offset_hours: Hours after `NOW` it happens.
        stacktrace: Its stack trace.

    Returns:
        The row.
    """
    row = exception_log("KeyError", "'price'", stacktrace, tenant_id=tenant_id)
    timestamp = NANOS + offset_hours * HOUR_NANOS
    return replace(row, timestamp_unix_nano=timestamp, observed_timestamp_unix_nano=timestamp)


def _ingest(store: DynamoErrorGroupStore, *rows: LogRow) -> None:
    """Group one batch of log rows into the store.

    Args:
        store: The store.
        *rows: The batch.
    """
    asyncio.run(store.record(aggregate(log_occurrences(rows))))


def _only_group(store: DynamoErrorGroupStore, org_id: str = ORG_ID) -> ErrorGroup:
    """Read the single group an org has.

    Args:
        store: The store.
        org_id: The org.

    Returns:
        The group.
    """
    page = asyncio.run(store.list(org_id, limit=50))
    assert len(page.items) == 1
    return page.items[0]


def test_a_batch_counts_every_occurrence_once(group_store: DynamoErrorGroupStore) -> None:
    """Occurrences across deployments land in one unresolved group with first and last seen."""
    _ingest(group_store, _key_error(), _key_error(offset_hours=2, stacktrace=PYTHON_TRACEBACK_V2), _key_error())
    group = _only_group(group_store)
    assert group.event_count == 3
    assert group.state == "unresolved"
    assert group.first_seen_unix_nano == NANOS
    assert group.last_seen_unix_nano == NANOS + 2 * HOUR_NANOS
    assert group.title == "KeyError: 'price'"
    assert group.culprit == "app.pricing in total"
    assert group.sample.service == "checkout"
    assert group.sample.release == "checkout@2.1.0"


def test_later_batches_add_to_the_count_and_keep_first_seen(group_store: DynamoErrorGroupStore) -> None:
    """A second batch increments the counter and moves only last seen."""
    _ingest(group_store, _key_error(offset_hours=1))
    _ingest(group_store, _key_error(offset_hours=3), _key_error(offset_hours=3))
    group = _only_group(group_store)
    assert group.event_count == 3
    assert group.first_seen_unix_nano == NANOS + HOUR_NANOS
    assert group.last_seen_unix_nano == NANOS + 3 * HOUR_NANOS


def test_hourly_counts_bucket_by_event_hour(group_store: DynamoErrorGroupStore) -> None:
    """Each UTC hour of event time gets its own count."""
    _ingest(group_store, _key_error(), _key_error(), _key_error(offset_hours=1))
    _ingest(group_store, _key_error(offset_hours=1))
    group = _only_group(group_store)
    counts = asyncio.run(group_store.hourly(ORG_ID, group.group_id, since_hour=hour_bucket(NANOS)))
    assert [(count.hour, count.count) for count in counts] == [
        (hour_bucket(NANOS), 2),
        (hour_bucket(NANOS + HOUR_NANOS), 2),
    ]
    later = asyncio.run(group_store.hourly(ORG_ID, group.group_id, since_hour=hour_bucket(NANOS + HOUR_NANOS)))
    assert [count.count for count in later] == [2]


def test_a_resolved_group_reopens_on_recurrence(group_store: DynamoErrorGroupStore) -> None:
    """A new occurrence of a resolved group moves it back to unresolved and keeps counting."""
    _ingest(group_store, _key_error())
    group_id = _only_group(group_store).group_id
    resolved = asyncio.run(group_store.set_state(ORG_ID, group_id, "resolved"))
    assert resolved is not None
    assert resolved.state == "resolved"
    assert resolved.state_changed_at_unix_nano == STATE_CHANGE_NANOS
    _ingest(group_store, _key_error(offset_hours=1))
    reopened = _only_group(group_store)
    assert reopened.state == "unresolved"
    assert reopened.event_count == 2


def test_an_ignored_group_stays_ignored(group_store: DynamoErrorGroupStore) -> None:
    """Recurrence counts against an ignored group without reopening it."""
    _ingest(group_store, _key_error())
    group_id = _only_group(group_store).group_id
    asyncio.run(group_store.set_state(ORG_ID, group_id, "ignored"))
    _ingest(group_store, _key_error())
    group = _only_group(group_store)
    assert group.state == "ignored"
    assert group.event_count == 2


def test_listing_filters_by_state_and_project(group_store: DynamoErrorGroupStore) -> None:
    """The list narrows to one state or one project."""
    _ingest(group_store, _key_error())
    group_id = _only_group(group_store).group_id
    asyncio.run(group_store.set_state(ORG_ID, group_id, "resolved"))
    assert [
        group.group_id
        for group in asyncio.run(group_store.list(ORG_ID, filters=GroupFilters(state="resolved"), limit=50)).items
    ] == [group_id]
    assert asyncio.run(group_store.list(ORG_ID, filters=GroupFilters(state="unresolved"), limit=50)).items == []
    assert (
        asyncio.run(
            group_store.list(ORG_ID, filters=GroupFilters(project_id="01JF0000000000000000000P99"), limit=50)
        ).items
        == []
    )


def test_set_state_on_an_unknown_group_creates_nothing(group_store: DynamoErrorGroupStore) -> None:
    """A state change for a group the org does not have answers None."""
    assert asyncio.run(group_store.set_state(ORG_ID, "0" * 32, "resolved")) is None
    assert asyncio.run(group_store.get(ORG_ID, "0" * 32)) is None


def test_groups_are_isolated_per_org(group_store: DynamoErrorGroupStore) -> None:
    """One org never reads, lists or changes another org's group, even for the same bug."""
    _ingest(group_store, _key_error())
    group_id = _only_group(group_store).group_id
    assert asyncio.run(group_store.get(OTHER_ORG_ID, group_id)) is None
    assert asyncio.run(group_store.list(OTHER_ORG_ID, limit=50)).items == []
    assert asyncio.run(group_store.set_state(OTHER_ORG_ID, group_id, "ignored")) is None
    assert asyncio.run(group_store.hourly(OTHER_ORG_ID, group_id, since_hour=hour_bucket(NANOS))) == []
    _ingest(group_store, _key_error(tenant_id=OTHER_ORG_ID))
    assert _only_group(group_store).event_count == 1
    assert _only_group(group_store, OTHER_ORG_ID).event_count == 1
