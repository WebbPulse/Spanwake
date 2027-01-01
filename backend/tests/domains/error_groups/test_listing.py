"""Listing error groups: both orders across pages, combined filters, totals, cursors and tenant isolation."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from functools import partial
from typing import TYPE_CHECKING

import pytest
from webbpulse.dynamodb import InvalidStartKey, decode_start_key, encode_start_key
from webbpulse.listing import ListTotal

from app.db import GROUP_EVENT_COUNT_ATTRIBUTE, GROUP_LAST_SEEN_ATTRIBUTE, repository
from app.domains.error_groups import store as store_module
from app.domains.error_groups.grouping import aggregate, log_occurrences
from app.domains.error_groups.models import NO_FILTERS, GroupFilters
from app.domains.error_groups.store import MAX_ORIGINS, group_key, org_pk
from app.settings import get_settings
from scripts.backfill_error_group_indexes import backfill
from tests.domains.error_groups.conftest import NANOS, ORG_ID, OTHER_ORG_ID, PROJECT_ID, exception_log

if TYPE_CHECKING:
    from app.domains.error_groups.models import ErrorGroup, GroupSort, SortOrder
    from app.domains.error_groups.store import DynamoErrorGroupStore

SECOND = 1_000_000_000
OTHER_PROJECT_ID = "01JF0000000000000000000P02"


def _seed(  # noqa: PLR0913
    store: DynamoErrorGroupStore,
    name: str,
    *,
    at: int = 0,
    count: int = 1,
    service: str = "checkout",
    environment: str = "production",
    org_id: str = ORG_ID,
    project_id: str = PROJECT_ID,
) -> None:
    """Ingest one batch of occurrences of the bug `name`.

    Args:
        store: The store.
        name: The exception type, which is also the group's identity.
        at: Seconds after `NOW` they happen.
        count: How many there are.
        service: The service they come from.
        environment: The environment they come from.
        org_id: The org they belong to.
        project_id: The project they belong to.
    """
    row = replace(
        exception_log(name, "", "", tenant_id=org_id, project_id=project_id),
        timestamp_unix_nano=NANOS + at * SECOND,
        service=service,
        environment=environment,
    )
    asyncio.run(store.record(aggregate(log_occurrences([row] * count))))


def _walk(  # noqa: PLR0913
    store: DynamoErrorGroupStore,
    *,
    filters: GroupFilters = NO_FILTERS,
    sort: GroupSort = "last_seen",
    order: SortOrder = "desc",
    limit: int = 2,
    org_id: str = ORG_ID,
) -> list[list[ErrorGroup]]:
    """Read every page of a list.

    Args:
        store: The store.
        filters: The filters.
        sort: The sort.
        order: The order.
        limit: The page size.
        org_id: The org.

    Returns:
        Each page's groups.
    """
    pages: list[list[ErrorGroup]] = []
    cursor: str | None = None
    while True:
        page = asyncio.run(store.list(org_id, filters=filters, sort=sort, order=order, cursor=cursor, limit=limit))
        pages.append(list(page.items))
        cursor = page.next_cursor
        if cursor is None:
            return pages


def _names(pages: list[list[ErrorGroup]]) -> list[str]:
    """Flatten pages to exception types.

    Args:
        pages: The pages.

    Returns:
        The exception types in list order.
    """
    return [group.exception_type for page in pages for group in page]


def _count(store: DynamoErrorGroupStore, filters: GroupFilters = NO_FILTERS, org_id: str = ORG_ID) -> ListTotal:
    """Total a list.

    Args:
        store: The store.
        filters: The filters.
        org_id: The org.

    Returns:
        The total.
    """
    return asyncio.run(store.count(org_id, filters=filters))


@pytest.fixture
def five(group_store: DynamoErrorGroupStore) -> DynamoErrorGroupStore:
    """Seed five groups whose last seen and count orders differ.

    Args:
        group_store: The store.

    Returns:
        The seeded store.
    """
    for name, at, count in (("A", 10, 12), ("B", 50, 2), ("C", 30, 100), ("D", 20, 9), ("E", 40, 1)):
        _seed(group_store, name, at=at, count=count)
    return group_store


@pytest.mark.parametrize(
    ("sort", "expected"), [("last_seen", ["B", "E", "C", "D", "A"]), ("event_count", ["C", "A", "D", "B", "E"])]
)
def test_both_sorts_hold_across_pages(five: DynamoErrorGroupStore, sort: GroupSort, expected: list[str]) -> None:
    """Pages of two follow one another in either order, newest or most frequent first."""
    pages = _walk(five, sort=sort)
    assert [len(page) for page in pages] == [2, 2, 1]
    assert _names(pages) == expected
    assert _names(_walk(five, sort=sort, order="asc")) == expected[::-1]


def test_an_even_final_page_has_no_cursor(five: DynamoErrorGroupStore) -> None:
    """A page that ends exactly at the last group does not offer an empty one after it."""
    assert [len(page) for page in _walk(five, limit=5)] == [5]


@pytest.mark.parametrize("sort", ["last_seen", "event_count"])
def test_ties_are_listed_once_in_a_fixed_order(group_store: DynamoErrorGroupStore, sort: GroupSort) -> None:
    """Groups with equal sort values are neither skipped nor repeated at a page boundary."""
    names = [f"Tied{number}" for number in range(7)]
    for name in names:
        _seed(group_store, name)
    listed = _names(_walk(group_store, sort=sort))
    assert sorted(listed) == names
    assert _names(_walk(group_store, sort=sort, limit=3)) == listed


def test_a_recurrence_moves_a_group_up_both_orders(five: DynamoErrorGroupStore) -> None:
    """A later batch updates the last seen and the running count the indexes sort by."""
    _seed(five, "E", at=60, count=100)
    assert _names(_walk(five))[0] == "E"
    assert _names(_walk(five, sort="event_count"))[:2] == ["E", "C"]


def test_filters_match_every_place_a_group_was_seen(group_store: DynamoErrorGroupStore) -> None:
    """A group matches a service or environment it was ever seen in, not only its latest."""
    _seed(group_store, "Both", at=1, service="api", environment="staging")
    _seed(group_store, "Both", at=2, service="web", environment="production")
    _seed(group_store, "Web", at=3, service="web", environment="production")
    for filters, expected in (
        (GroupFilters(service="api"), ["Both"]),
        (GroupFilters(service="web"), ["Web", "Both"]),
        (GroupFilters(environment="staging"), ["Both"]),
        (GroupFilters(service="api", environment="staging"), ["Both"]),
        (GroupFilters(service="api", environment="production"), []),
        (GroupFilters(service="ap"), []),
    ):
        assert _names(_walk(group_store, filters=filters)) == expected
        assert _count(group_store, filters) == ListTotal.exact(len(expected))
    [[both]] = _walk(group_store, filters=GroupFilters(service="api"))
    assert both.services == ("api", "web")
    assert both.environments == ("production", "staging")


def test_one_batch_records_every_origin(group_store: DynamoErrorGroupStore) -> None:
    """A batch that spans services keeps all of them, not only the latest occurrence's."""
    base = exception_log("Mixed", "", "")
    rows = [replace(base, service=service) for service in ("api", "web", "worker")]
    asyncio.run(group_store.record(aggregate(log_occurrences(rows))))
    [[group]] = _walk(group_store)
    assert group.services == ("api", "web", "worker")


def test_every_filter_combines_and_the_total_matches(group_store: DynamoErrorGroupStore) -> None:
    """Project, state, service and environment narrow together, across pages, with a matching total."""
    for number in range(5):
        _seed(group_store, f"Match{number}", at=number)
    _seed(group_store, "Project", project_id=OTHER_PROJECT_ID)
    _seed(group_store, "Service", service="web")
    _seed(group_store, "Environment", environment="staging")
    _seed(group_store, "State")
    [ignored] = [group for page in _walk(group_store) for group in page if group.exception_type == "State"]
    asyncio.run(group_store.set_state(ORG_ID, ignored.group_id, "ignored"))
    filters = GroupFilters(project_id=PROJECT_ID, state="unresolved", service="checkout", environment="production")
    pages = _walk(group_store, filters=filters)
    assert [len(page) for page in pages] == [2, 2, 1]
    assert _names(pages) == ["Match4", "Match3", "Match2", "Match1", "Match0"]
    assert _count(group_store, filters) == ListTotal.exact(5)
    assert _count(group_store) == ListTotal.exact(9)


def test_a_sparse_filter_fills_its_page(five: DynamoErrorGroupStore, monkeypatch: pytest.MonkeyPatch) -> None:
    """Reads continue past entries that do not match, so the page is not empty with a cursor."""
    monkeypatch.setattr(store_module, "FILTERED_READ_SIZE", 1)
    _seed(five, "Old", at=-10, service="rare")
    page = asyncio.run(five.list(ORG_ID, filters=GroupFilters(service="rare"), limit=1))
    assert [group.exception_type for group in page.items] == ["Old"]
    assert page.next_cursor is None


def test_a_spent_read_budget_resumes_from_its_cursor(
    five: DynamoErrorGroupStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A page that runs out of reads answers short, and the next one carries on without loss."""
    monkeypatch.setattr(store_module, "FILTERED_READ_SIZE", 1)
    monkeypatch.setattr(store_module, "PAGE_READ_BUDGET", 1)
    _seed(five, "Old", at=-10, service="rare")
    pages = _walk(five, filters=GroupFilters(service="rare"), limit=1)
    assert pages[0] == []
    assert _names(pages) == ["Old"]


def test_a_total_past_its_budget_is_a_lower_bound(five: DynamoErrorGroupStore, monkeypatch: pytest.MonkeyPatch) -> None:
    """A count that stops early says so."""
    repo = five._repo
    monkeypatch.setattr(repo, "count_pages", partial(repo.count_pages, page_size=1))
    monkeypatch.setattr(store_module, "COUNT_PAGE_BUDGET", 3)
    assert _count(five) == ListTotal.at_least(3)


def test_a_cursor_only_resumes_its_own_list(five: DynamoErrorGroupStore) -> None:
    """A cursor is refused under another org, sort, order or filter set."""
    cursor = asyncio.run(five.list(ORG_ID, limit=2)).next_cursor
    assert cursor is not None
    for call in (
        partial(five.list, OTHER_ORG_ID),
        partial(five.list, ORG_ID, sort="event_count"),
        partial(five.list, ORG_ID, order="asc"),
        partial(five.list, ORG_ID, filters=GroupFilters(project_id=PROJECT_ID)),
        partial(five.list, ORG_ID, filters=GroupFilters(state="unresolved")),
        partial(five.list, ORG_ID, filters=GroupFilters(service="checkout")),
        partial(five.list, ORG_ID, filters=GroupFilters(environment="checkout")),
    ):
        with pytest.raises(InvalidStartKey):
            asyncio.run(call(cursor=cursor, limit=2))


def test_a_cursor_forged_into_another_partition_is_refused(five: DynamoErrorGroupStore) -> None:
    """A cursor with the right scope but a key outside the org's groups is refused."""
    scope = store_module._cursor_scope(ORG_ID, NO_FILTERS, "last_seen", "desc")
    key = decode_start_key(asyncio.run(five.list(ORG_ID, limit=2)).next_cursor, scope=scope)
    assert key is not None
    for forged in (
        {**key, "PK": org_pk(OTHER_ORG_ID)},
        {**key, "SK": "PROJECT#1"},
        {**key, GROUP_LAST_SEEN_ATTRIBUTE: "1"},
        {"PK": key["PK"], "SK": key["SK"]},
    ):
        with pytest.raises(InvalidStartKey):
            asyncio.run(five.list(ORG_ID, cursor=encode_start_key(forged, scope=scope), limit=2))


@pytest.mark.parametrize("sort", ["last_seen", "event_count"])
def test_no_list_or_total_reaches_another_org(five: DynamoErrorGroupStore, sort: GroupSort) -> None:
    """Every order, filter and total sees only the path org's groups, even for the same bug and service."""
    _seed(five, "A", at=99, count=500, org_id=OTHER_ORG_ID)
    _seed(five, "Secret", at=98, count=400, org_id=OTHER_ORG_ID)
    for filters in (
        NO_FILTERS,
        GroupFilters(project_id=PROJECT_ID),
        GroupFilters(state="unresolved"),
        GroupFilters(service="checkout"),
        GroupFilters(environment="production"),
        GroupFilters(service="checkout", environment="production"),
    ):
        ours = [group for page in _walk(five, filters=filters, sort=sort) for group in page]
        theirs = [group for page in _walk(five, filters=filters, sort=sort, org_id=OTHER_ORG_ID) for group in page]
        assert sorted(group.exception_type for group in ours) == ["A", "B", "C", "D", "E"]
        assert {group.org_id for group in ours} == {ORG_ID}
        assert [group.exception_type for group in theirs] == ["A", "Secret"]
        assert {group.org_id for group in theirs} == {OTHER_ORG_ID}
        assert _count(five, filters) == ListTotal.exact(5)
        assert _count(five, filters, OTHER_ORG_ID) == ListTotal.exact(2)


def test_a_state_change_leaves_the_filtered_list(five: DynamoErrorGroupStore) -> None:
    """A resolved group moves from the unresolved list to the resolved one."""
    [group] = [group for page in _walk(five) for group in page if group.exception_type == "C"]
    asyncio.run(five.set_state(ORG_ID, group.group_id, "resolved"))
    assert _names(_walk(five, filters=GroupFilters(state="unresolved"))) == ["B", "E", "D", "A"]
    assert _names(_walk(five, filters=GroupFilters(state="resolved"))) == ["C"]


def test_origins_are_bounded(group_store: DynamoErrorGroupStore) -> None:
    """A group seen in endless or oversized services keeps counting without growing past the cap."""
    _seed(group_store, "Noisy", service="x" * 200, environment="")
    _seed(group_store, "Noisy", service="first")
    base = exception_log("Noisy", "", "")
    rows = [replace(base, service=f"service-{number}") for number in range(MAX_ORIGINS + 20)]
    asyncio.run(group_store.record(aggregate(log_occurrences(rows))))
    _seed(group_store, "Noisy", service="late")
    [[group]] = _walk(group_store)
    assert group.event_count == MAX_ORIGINS + 23
    assert "first" in group.services
    assert "late" not in group.services
    assert len(group.services) + len(group.environments) <= MAX_ORIGINS


def test_the_backfill_lists_groups_that_predate_the_indexes(five: DynamoErrorGroupStore) -> None:
    """Groups without the index attributes are listed, sorted and filterable after one run."""
    repo = repository(get_settings())
    groups = [group for page in _walk(five) for group in page]
    for group in groups:
        repo.update(
            group_key(ORG_ID, group.group_id),
            update_expression="REMOVE #seen, #count, #origins",
            expression_names={
                "#seen": GROUP_LAST_SEEN_ATTRIBUTE,
                "#count": GROUP_EVENT_COUNT_ATTRIBUTE,
                "#origins": "origins",
            },
        )
    _seed(five, "C", at=70)
    assert _names(_walk(five)) == ["C"]
    assert _walk(five)[0][0].event_count == 101
    assert backfill(repo) == 4
    assert backfill(repo) == 0
    assert _names(_walk(five, sort="event_count")) == ["C", "A", "D", "B", "E"]
    assert _count(five, GroupFilters(service="checkout", environment="production")) == ListTotal.exact(5)
