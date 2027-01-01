"""The DynamoDB error group store, on the single main table.

Groups live under their org, `ORG#<org_id>` / `GROUP#<group_id>`, beside the org's projects.
Each group's hourly counts live under the same partition at
`GROUPHOUR#<group_id>#<YYYY-MM-DDTHH>` and expire after `HOURLY_RETENTION_DAYS`.

One ingest batch costs one update per group it touched and one per group and hour, whatever
the number of occurrences: `event_count` and the hourly `event_count` are atomic `ADD`s, and
`first_seen` is written only when absent. A resolved group's update is refused by its
condition and retried as a reopen, so recurrence moves it back to `unresolved`.

Each group carries `origins`, the set of every service and environment it was seen in, and two
numbers only groups have, `group_last_seen` and `group_event_count`. Those are the sort keys of
two sparse indexes partitioned by the org, which hold the filterable attributes, so a list reads
in order and filters without touching other items of the org. A batch from an origin the group
already has costs no extra write; a new origin costs one.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import time
from collections.abc import Callable, Iterable, Mapping
from collections.abc import Set as AbstractSet
from dataclasses import astuple
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING, Final, cast, get_args

from boto3.dynamodb.conditions import Attr, Key
from webbpulse.dynamodb import ConditionFailed, InvalidStartKey, decode_start_key, encode_start_key
from webbpulse.listing import ListTotal, count_within_budget
from webbpulse.pagination import PageResult

from app.db import (
    GROUP_EVENT_COUNT_ATTRIBUTE,
    GROUP_EVENT_COUNT_INDEX,
    GROUP_LAST_SEEN_ATTRIBUTE,
    GROUP_LAST_SEEN_INDEX,
    TTL_ATTRIBUTE,
)
from app.domains.catalog.models import MAX_VALUE_BYTES
from app.domains.error_groups.models import (
    NO_FILTERS,
    ErrorGroup,
    ErrorSample,
    ErrorSignal,
    GroupFilters,
    GroupSort,
    GroupState,
    GroupUpdate,
    HourlyCount,
    SortOrder,
)

if TYPE_CHECKING:
    from collections.abc import Sequence

    from boto3.dynamodb.conditions import ConditionBase
    from webbpulse.dynamodb import IndexSpec, Repository

GROUP_PREFIX: Final = "GROUP#"
"""The sort key prefix of a group item."""

HOURLY_PREFIX: Final = "GROUPHOUR#"
"""The sort key prefix of a group's hourly count items."""

HOURLY_RETENTION_DAYS: Final = 15
"""How long an hourly count is kept, a little over the longest sparkline window."""

MAX_HOURLY_ITEMS: Final = HOURLY_RETENTION_DAYS * 24
"""The most hourly items one group can hold."""

WRITE_CONCURRENCY: Final = 8
"""The most updates one batch has in flight at once."""

REOPEN_ATTEMPTS: Final = 3
"""How many times an update alternates between the normal and the reopen path before giving up."""

MAX_ORIGINS: Final = 100
"""The most origin tokens a group keeps, which bounds its item and index entries. Later ones are dropped."""

PAGE_READ_BUDGET: Final = 10
"""The most index queries one filtered page makes before answering short with a cursor."""

FILTERED_READ_SIZE: Final = 1000
"""How many index entries each query of a filtered list reads."""

COUNT_PAGE_BUDGET: Final = 5
"""The most count pages a first page reads for its total before answering a lower bound."""

_SORT_INDEXES: Final[dict[GroupSort, IndexSpec]] = {
    "last_seen": GROUP_LAST_SEEN_INDEX,
    "event_count": GROUP_EVENT_COUNT_INDEX,
}
"""The index that keeps each order."""

_STATES: Final[frozenset[str]] = frozenset(get_args(GroupState))
_SIGNALS: Final[frozenset[str]] = frozenset(get_args(ErrorSignal))

_NAMES: Final[dict[str, str]] = {
    "#org": "org_id",
    "#project": "project_id",
    "#gid": "group_id",
    "#signal": "signal",
    "#type": "exception_type",
    "#title": "title",
    "#culprit": "culprit",
    "#sample": "sample",
    "#first": "first_seen_unix_nano",
    "#last": "last_seen_unix_nano",
    "#state": "state",
    "#changed": "state_changed_at_unix_nano",
    "#count": "event_count",
    "#bylast": GROUP_LAST_SEEN_ATTRIBUTE,
    "#bycount": GROUP_EVENT_COUNT_ATTRIBUTE,
}
"""Aliases for every group attribute an update names, since several are reserved words."""

_COMMON_SET: Final = (
    "#org = :org, #project = :project, #gid = :gid, #signal = :signal, #type = :type, #title = :title, "
    "#culprit = :culprit, #sample = :sample, #last = :last, #first = if_not_exists(#first, :first), "
    "#bylast = :last, #bycount = if_not_exists(#count, :zero) + :n"
)
"""The `SET` clauses every group update shares."""

_ORIGINS_SET: Final = "#origins = if_not_exists(#origins, :origins), "
"""The `SET` clause that gives a new group its origins."""

_RECORD_EXPRESSION: Final = (
    f"{_COMMON_SET}, #state = if_not_exists(#state, :unresolved), "
    "#changed = if_not_exists(#changed, :now) ADD #count :n"
)
"""Counts a batch against a group that is new, unresolved or ignored."""

_RECORD_CONDITION: Final = "attribute_not_exists(PK) OR #state <> :resolved"
"""Holds unless the group is resolved."""

_REOPEN_EXPRESSION: Final = f"{_COMMON_SET}, #state = :unresolved, #changed = :now ADD #count :n"
"""Counts a batch against a resolved group and reopens it."""

_REOPEN_CONDITION: Final = "#state = :resolved"
"""Holds only while the group is resolved."""


def org_pk(org_id: str) -> str:
    """Build the partition key every item of an org shares.

    Args:
        org_id: The org.

    Returns:
        The partition key.
    """
    return f"ORG#{org_id}"


def group_key(org_id: str, group_id: str) -> dict[str, str]:
    """Build a group item's key.

    Args:
        org_id: The org.
        group_id: The group.

    Returns:
        The key.
    """
    return {"PK": org_pk(org_id), "SK": f"{GROUP_PREFIX}{group_id}"}


def origin_token(service: str | None, environment: str | None) -> str:
    """Encode where a group was seen as one element of its `origins` set.

    Args:
        service: The service, or None for any.
        environment: The environment, or None for any.

    Returns:
        A JSON pair, which no other service and environment encode to.
    """
    return json.dumps([service, environment], ensure_ascii=False, separators=(",", ":"))


def _nameable(value: str) -> bool:
    """Tell whether a service or environment can be filtered on.

    Args:
        value: The value.

    Returns:
        True when the catalog would list it: non-empty and at most `MAX_VALUE_BYTES` long.
    """
    return bool(value) and len(value.encode()) <= MAX_VALUE_BYTES


def origin_tokens(origins: Iterable[tuple[str, str]]) -> list[str]:
    """Encode service and environment pairs as every token a filter may ask for.

    Args:
        origins: The pairs.

    Returns:
        The distinct tokens, at most `MAX_ORIGINS`: services, then environments, then pairs.
    """
    pairs = sorted(origins)
    services = [origin_token(service, None) for service, _ in pairs if _nameable(service)]
    environments = [origin_token(None, environment) for _, environment in pairs if _nameable(environment)]
    both = [
        origin_token(service, environment)
        for service, environment in pairs
        if _nameable(service) and _nameable(environment)
    ]
    return list(dict.fromkeys([*services, *environments, *both]))[:MAX_ORIGINS]


def stored_origins(item: Mapping[str, object]) -> frozenset[str]:
    """Read a group item's origin tokens.

    Args:
        item: The item.

    Returns:
        The tokens, or its latest sample's when the item predates the attribute.
    """
    stored = item.get("origins")
    if isinstance(stored, AbstractSet):
        return frozenset(str(token) for token in cast("AbstractSet[object]", stored))
    sample = _sample_from(item.get("sample"))
    return frozenset(origin_tokens([(sample.service, sample.environment)]))


def _origin_names(tokens: Iterable[str]) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Decode origin tokens to the services and environments they name.

    Args:
        tokens: The tokens.

    Returns:
        The services and the environments, each sorted.
    """
    services: set[str] = set()
    environments: set[str] = set()
    for token in tokens:
        service, environment = cast("tuple[str | None, str | None]", json.loads(token))
        services.update([service] if service is not None else [])
        environments.update([environment] if environment is not None else [])
    return tuple(sorted(services)), tuple(sorted(environments))


def _filter_expression(filters: GroupFilters) -> ConditionBase | None:
    """Build the filter an index read applies.

    Args:
        filters: Which groups the list holds.

    Returns:
        The filter, or None when every group matches.
    """
    clauses: list[ConditionBase] = []
    if filters.project_id is not None:
        clauses.append(Attr("project_id").eq(filters.project_id))
    if filters.state is not None:
        clauses.append(Attr("state").eq(filters.state))
    if filters.service is not None or filters.environment is not None:
        clauses.append(Attr("origins").contains(origin_token(filters.service, filters.environment)))
    combined: ConditionBase | None = None
    for clause in clauses:
        combined = clause if combined is None else combined & clause
    return combined


def _index_key_names(index: IndexSpec) -> frozenset[str]:
    """Name the attributes a cursor into an index holds.

    Args:
        index: The index.

    Returns:
        The table's keys and the index's.
    """
    return frozenset({"PK", "SK", *(attribute.name for attribute in index.key_attributes)})


def _cursor_scope(org_id: str, filters: GroupFilters, sort: GroupSort, order: SortOrder) -> str:
    """Name the one list a cursor may resume.

    Args:
        org_id: The org.
        filters: Which groups the list holds.
        sort: What the list is ordered by.
        order: Which end of the order comes first.

    Returns:
        A digest that differs when any of them does.
    """
    identity = json.dumps(["error-groups", org_id, sort, order, *astuple(filters)])
    return hashlib.sha256(identity.encode()).hexdigest()


def _decode_cursor(cursor: str | None, *, scope: str, org_id: str, index: IndexSpec) -> dict[str, object] | None:
    """Decode a cursor, refusing one that does not point into the org's own partition of the index.

    Cursors are not signed, so the key inside is checked as well as the scope.

    Args:
        cursor: The cursor, or None for the first page.
        scope: The list it must have been issued for.
        org_id: The org.
        index: The index the list reads.

    Returns:
        The index key to resume after, or None for the first page.

    Raises:
        InvalidStartKey: When the cursor was not issued for this list.
    """
    start = decode_start_key(cursor, scope=scope)
    if start is None:
        return None
    ranks = [start.get(attribute.name) for attribute in index.key_attributes if attribute.type == "N"]
    if (
        frozenset(start) != _index_key_names(index)
        or start["PK"] != org_pk(org_id)
        or not str(start["SK"]).startswith(GROUP_PREFIX)
        or not all(isinstance(rank, Decimal) for rank in ranks)
    ):
        raise InvalidStartKey
    return start


def _hour_expiry(hour: str) -> int:
    """Name when an hourly count expires.

    Args:
        hour: The hour, `YYYY-MM-DDTHH`.

    Returns:
        Epoch seconds `HOURLY_RETENTION_DAYS` after the hour starts.
    """
    start = datetime.strptime(hour, "%Y-%m-%dT%H").replace(tzinfo=UTC)
    return int((start + timedelta(days=HOURLY_RETENTION_DAYS)).timestamp())


def _sample_item(sample: ErrorSample) -> dict[str, object]:
    """Encode a sample as a DynamoDB map.

    Args:
        sample: The sample.

    Returns:
        The map.
    """
    return {
        "timestamp_unix_nano": sample.timestamp_unix_nano,
        "trace_id": sample.trace_id,
        "span_id": sample.span_id,
        "service": sample.service,
        "environment": sample.environment,
        "release": sample.release,
        "message": sample.message,
        "stacktrace": sample.stacktrace,
        "event_id": sample.event_id,
    }


def _as_int(value: object) -> int:
    """Read a DynamoDB number, which the resource layer returns as a Decimal.

    Args:
        value: The attribute value.

    Returns:
        The integer, 0 when the attribute is not a number.
    """
    if isinstance(value, bool) or not isinstance(value, (int, Decimal)):
        return 0
    return int(value)


def _sample_from(value: object) -> ErrorSample:
    """Decode a sample map.

    Args:
        value: The stored map.

    Returns:
        The sample; missing fields read as empty.
    """
    item = cast("Mapping[str, object]", value) if isinstance(value, Mapping) else {}
    return ErrorSample(
        timestamp_unix_nano=_as_int(item.get("timestamp_unix_nano")),
        trace_id=str(item.get("trace_id", "")),
        span_id=str(item.get("span_id", "")),
        service=str(item.get("service", "")),
        environment=str(item.get("environment", "")),
        release=str(item.get("release", "")),
        message=str(item.get("message", "")),
        stacktrace=str(item.get("stacktrace", "")),
        event_id=str(item.get("event_id", "")),
    )


def _group_from(item: Mapping[str, object]) -> ErrorGroup:
    """Decode a group item.

    Args:
        item: The item.

    Returns:
        The group.
    """
    state = str(item.get("state", "unresolved"))
    signal = str(item.get("signal", "logs"))
    services, environments = _origin_names(stored_origins(item))
    return ErrorGroup(
        org_id=str(item["org_id"]),
        project_id=str(item["project_id"]),
        group_id=str(item["group_id"]),
        signal=cast("ErrorSignal", signal) if signal in _SIGNALS else "logs",
        exception_type=str(item.get("exception_type", "")),
        title=str(item.get("title", "")),
        culprit=str(item.get("culprit", "")),
        state=cast("GroupState", state) if state in _STATES else "unresolved",
        event_count=_as_int(item.get("event_count")),
        first_seen_unix_nano=_as_int(item.get("first_seen_unix_nano")),
        last_seen_unix_nano=_as_int(item.get("last_seen_unix_nano")),
        state_changed_at_unix_nano=_as_int(item.get("state_changed_at_unix_nano")),
        sample=_sample_from(item.get("sample")),
        services=services,
        environments=environments,
    )


class DynamoErrorGroupStore:
    """Keeps error groups and their hourly counts on the main table."""

    def __init__(self, repository: Repository, clock: Callable[[], int] = time.time_ns) -> None:
        """Bind the store to the main table.

        Args:
            repository: The repository over the main table.
            clock: The current time in Unix nanoseconds, which stamps state changes.
        """
        self._repo = repository
        self._clock = clock

    async def record(self, updates: Sequence[GroupUpdate]) -> None:
        """Apply one batch's group updates and hourly counts, a bounded number at a time.

        Every update is attempted even when one fails.

        Args:
            updates: One update per group.

        Raises:
            Exception: The first failure, once every update has been attempted.
        """
        gate = asyncio.Semaphore(WRITE_CONCURRENCY)

        async def bounded(call: Callable[[], None]) -> None:
            """Run one blocking write under the concurrency gate.

            Args:
                call: The write.
            """
            async with gate:
                await asyncio.to_thread(call)

        calls: list[Callable[[], None]] = []
        for update in updates:
            calls.append(lambda update=update: self._record_group(update))
            calls.extend(
                lambda update=update, hour=hour, count=count: self._record_hour(update, hour, count)
                for hour, count in update.hourly.items()
            )
        results = await asyncio.gather(*(bounded(call) for call in calls), return_exceptions=True)
        failure = next((result for result in results if isinstance(result, BaseException)), None)
        if failure is not None:
            raise failure

    def _record_group(self, update: GroupUpdate) -> None:
        """Count a batch against its group, reopening the group if it was resolved.

        A new group is written with the batch's origins. An existing one gains the origins it
        lacks in a second update, made only when there are any.

        Args:
            update: The update.

        Raises:
            ConditionFailed: When the group's state kept changing under every attempt.
        """
        values: dict[str, object] = {
            ":org": update.org_id,
            ":project": update.project_id,
            ":gid": update.group_id,
            ":signal": update.signal,
            ":type": update.exception_type,
            ":title": update.title,
            ":culprit": update.culprit,
            ":sample": _sample_item(update.sample),
            ":first": update.first_seen_unix_nano,
            ":last": update.last_seen_unix_nano,
            ":unresolved": "unresolved",
            ":resolved": "resolved",
            ":now": self._clock(),
            ":n": update.count,
            ":zero": 0,
        }
        names = dict(_NAMES)
        origins = ""
        tokens = origin_tokens(update.origins)
        if tokens:
            names["#origins"] = "origins"
            values[":origins"] = set(tokens)
            origins = _ORIGINS_SET
        key = group_key(update.org_id, update.group_id)
        paths = ((_RECORD_EXPRESSION, _RECORD_CONDITION), (_REOPEN_EXPRESSION, _REOPEN_CONDITION))
        for attempt in range(REOPEN_ATTEMPTS * len(paths)):
            expression, condition = paths[attempt % len(paths)]
            try:
                item = self._repo.update(
                    key,
                    update_expression=f"SET {origins}{expression}",
                    expression_values=values,
                    expression_names=names,
                    condition=condition,
                    return_values="ALL_NEW",
                )
            except ConditionFailed:
                if attempt == REOPEN_ATTEMPTS * len(paths) - 1:
                    raise
                continue
            self._add_origins(key, item or {}, tokens)
            return

    def _add_origins(self, key: dict[str, str], item: Mapping[str, object], tokens: list[str]) -> None:
        """Add the origins a group was not seen in before, up to `MAX_ORIGINS`.

        Args:
            key: The group's key.
            item: The group as last written.
            tokens: The batch's origin tokens.
        """
        stored = stored_origins(item)
        missing = [token for token in tokens if token not in stored][: max(0, MAX_ORIGINS - len(stored))]
        if not missing:
            return
        try:
            self._repo.update(
                key,
                update_expression="ADD #origins :missing",
                expression_values={":missing": set(missing)},
                expression_names={"#origins": "origins"},
                condition="attribute_exists(PK)",
            )
        except ConditionFailed:
            return

    def _record_hour(self, update: GroupUpdate, hour: str, count: int) -> None:
        """Add a batch's occurrences in one hour to the group's hourly count.

        Args:
            update: The group's update.
            hour: The hour, `YYYY-MM-DDTHH`.
            count: The occurrences in that hour.
        """
        self._repo.update(
            {"PK": org_pk(update.org_id), "SK": f"{HOURLY_PREFIX}{update.group_id}#{hour}"},
            update_expression="SET #hour = :hour, #expires = if_not_exists(#expires, :expires) ADD #count :n",
            expression_values={":hour": hour, ":expires": _hour_expiry(hour), ":n": count},
            expression_names={"#hour": "hour", "#expires": TTL_ATTRIBUTE, "#count": "event_count"},
        )

    async def get(self, org_id: str, group_id: str) -> ErrorGroup | None:
        """Read one of an org's groups.

        Args:
            org_id: The org.
            group_id: The group.

        Returns:
            The group, or None.
        """
        item = await asyncio.to_thread(self._repo.get, group_key(org_id, group_id))
        return None if item is None else _group_from(item)

    def _read_page(  # noqa: PLR0913
        self,
        org_id: str,
        *,
        filters: GroupFilters,
        index: IndexSpec,
        ascending: bool,
        start: dict[str, object] | None,
        limit: int,
    ) -> tuple[list[dict[str, object]], Mapping[str, object] | None]:
        """Read index entries until a page is full, the index ends or the read budget is spent.

        Args:
            org_id: The org.
            filters: Which groups the list holds.
            index: The index that orders the list.
            ascending: Whether the lowest value comes first.
            start: The index key to resume after, or None.
            limit: The most entries to answer.

        Returns:
            The matching entries, and the index key the next page resumes after, None at the end.
        """
        entries: list[dict[str, object]] = []
        for _ in range(PAGE_READ_BUDGET):
            page = self._repo.query(
                Key("PK").eq(org_pk(org_id)),
                index_name=index.name,
                filter_expression=_filter_expression(filters),
                limit=limit + 1 if filters == NO_FILTERS else max(limit + 1, FILTERED_READ_SIZE),
                start_key=start,
                ascending=ascending,
            )
            entries.extend(page.items)
            if len(entries) > limit:
                kept = entries[:limit]
                return kept, {name: kept[-1][name] for name in _index_key_names(index)}
            start = page.last_evaluated_key
            if start is None:
                break
        return entries, start

    async def list(  # noqa: PLR0913
        self,
        org_id: str,
        *,
        filters: GroupFilters = NO_FILTERS,
        sort: GroupSort = "last_seen",
        order: SortOrder = "desc",
        cursor: str | None = None,
        limit: int,
    ) -> PageResult[ErrorGroup, str]:
        """Read one page of an org's groups, in the order one of the group indexes keeps.

        The index partition is the org's own, so no other org's group is ever read. Groups
        that tie keep one fixed order. The index names the page's groups and the groups
        themselves are then read consistently, so a group whose state just changed drops out
        of a list its new state does not belong in. A page is short while a cursor remains
        only for that, or when `PAGE_READ_BUDGET` reads did not fill it.

        Args:
            org_id: The org.
            filters: Which groups the list holds.
            sort: What the list is ordered by.
            order: Which end of the order comes first.
            cursor: The `next_cursor` of the page before, or None.
            limit: The most groups the page holds.

        Returns:
            The page and the cursor for the next, None at the end.

        Raises:
            InvalidStartKey: When `cursor` was not issued for this org, order and set of filters.
        """
        index = _SORT_INDEXES[sort]
        scope = _cursor_scope(org_id, filters, sort, order)
        start = _decode_cursor(cursor, scope=scope, org_id=org_id, index=index)
        entries, last_key = await asyncio.to_thread(
            self._read_page,
            org_id,
            filters=filters,
            index=index,
            ascending=order == "asc",
            start=start,
            limit=limit,
        )
        keys = [{"PK": org_pk(org_id), "SK": str(entry["SK"])} for entry in entries]
        items = {str(item["SK"]): item for item in await asyncio.to_thread(self._repo.batch_get, keys, consistent=True)}
        groups = [_group_from(items[key["SK"]]) for key in keys if key["SK"] in items]
        return PageResult(
            items=[group for group in groups if filters.state in {None, group.state}],
            next_cursor=encode_start_key(last_key, scope=scope),
        )

    async def count(self, org_id: str, *, filters: GroupFilters = NO_FILTERS) -> ListTotal:
        """Count an org's groups that match the filters, within a bounded read budget.

        Args:
            org_id: The org.
            filters: Which groups the list holds.

        Returns:
            The count, exact within `COUNT_PAGE_BUDGET` pages of up to 1 MB and a lower bound
            past it.
        """
        source = self._repo.count_pages(
            Key("PK").eq(org_pk(org_id)),
            index_name=GROUP_LAST_SEEN_INDEX.name,
            filter_expression=_filter_expression(filters),
        )
        return await asyncio.to_thread(count_within_budget, source, max_pages=COUNT_PAGE_BUDGET)

    async def set_state(self, org_id: str, group_id: str, state: GroupState) -> ErrorGroup | None:
        """Move one of an org's groups to a triage state.

        Args:
            org_id: The org.
            group_id: The group.
            state: The new state.

        Returns:
            The updated group, or None when the org has no such group.
        """
        try:
            item = await asyncio.to_thread(
                self._repo.update,
                group_key(org_id, group_id),
                update_expression="SET #state = :state, #changed = :now",
                expression_values={":state": state, ":now": self._clock()},
                expression_names={"#state": "state", "#changed": "state_changed_at_unix_nano"},
                condition="attribute_exists(PK)",
                return_values="ALL_NEW",
            )
        except ConditionFailed:
            return None
        return None if item is None else _group_from(item)

    async def hourly(self, org_id: str, group_id: str, *, since_hour: str) -> list[HourlyCount]:
        """Read a group's hourly counts from an hour onwards.

        Args:
            org_id: The org.
            group_id: The group.
            since_hour: The first hour, `YYYY-MM-DDTHH`.

        Returns:
            The hours that had occurrences, oldest first.
        """
        prefix = f"{HOURLY_PREFIX}{group_id}#"
        condition = Key("PK").eq(org_pk(org_id)) & Key("SK").between(f"{prefix}{since_hour}", f"{prefix}~")
        page = await asyncio.to_thread(self._repo.query, condition, limit=MAX_HOURLY_ITEMS)
        return [
            HourlyCount(hour=str(item["hour"]), count=_as_int(item.get("event_count")))
            for item in page.items
            if "hour" in item
        ]
