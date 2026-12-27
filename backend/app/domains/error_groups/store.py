"""The DynamoDB error group store, on the single main table.

Groups live under their org, `ORG#<org_id>` / `GROUP#<group_id>`, beside the org's projects.
Each group's hourly counts live under the same partition at
`GROUPHOUR#<group_id>#<YYYY-MM-DDTHH>` and expire after `HOURLY_RETENTION_DAYS`.

One ingest batch costs one update per group it touched and one per group and hour, whatever
the number of occurrences: `event_count` and the hourly `event_count` are atomic `ADD`s, and
`first_seen` is written only when absent. A resolved group's update is refused by its
condition and retried as a reopen, so recurrence moves it back to `unresolved`.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING, Final, cast, get_args

from boto3.dynamodb.conditions import Attr, Key
from webbpulse.dynamodb import ConditionFailed, decode_start_key, encode_start_key
from webbpulse.pagination import PageResult

from app.db import TTL_ATTRIBUTE
from app.domains.error_groups.models import (
    ErrorGroup,
    ErrorSample,
    ErrorSignal,
    GroupState,
    GroupUpdate,
    HourlyCount,
)

if TYPE_CHECKING:
    from collections.abc import Sequence

    from webbpulse.dynamodb import Repository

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
}
"""Aliases for every group attribute an update names, since several are reserved words."""

_COMMON_SET: Final = (
    "#org = :org, #project = :project, #gid = :gid, #signal = :signal, #type = :type, #title = :title, "
    "#culprit = :culprit, #sample = :sample, #last = :last, #first = if_not_exists(#first, :first)"
)
"""The `SET` clauses every group update shares."""

_RECORD_EXPRESSION: Final = (
    f"SET {_COMMON_SET}, #state = if_not_exists(#state, :unresolved), "
    "#changed = if_not_exists(#changed, :now) ADD #count :n"
)
"""Counts a batch against a group that is new, unresolved or ignored."""

_RECORD_CONDITION: Final = "attribute_not_exists(PK) OR #state <> :resolved"
"""Holds unless the group is resolved."""

_REOPEN_EXPRESSION: Final = f"SET {_COMMON_SET}, #state = :unresolved, #changed = :now ADD #count :n"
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
        }
        key = group_key(update.org_id, update.group_id)
        paths = ((_RECORD_EXPRESSION, _RECORD_CONDITION), (_REOPEN_EXPRESSION, _REOPEN_CONDITION))
        for attempt in range(REOPEN_ATTEMPTS * len(paths)):
            expression, condition = paths[attempt % len(paths)]
            try:
                self._repo.update(
                    key,
                    update_expression=expression,
                    expression_values=values,
                    expression_names=_NAMES,
                    condition=condition,
                )
            except ConditionFailed:
                if attempt == REOPEN_ATTEMPTS * len(paths) - 1:
                    raise
                continue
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

    async def list(
        self,
        org_id: str,
        *,
        project_id: str | None = None,
        state: GroupState | None = None,
        cursor: str | None = None,
        limit: int,
    ) -> PageResult[ErrorGroup, str]:
        """Read one page of an org's groups, in group id order.

        The filters apply after the page is read, so a page may hold fewer than `limit`
        groups while a cursor for the next one is still issued. The cursor is scoped to the
        org's partition, so one org's cursor is refused under another's.

        Args:
            org_id: The org.
            project_id: Only this project's groups, or None.
            state: Only groups in this state, or None.
            cursor: The `next_cursor` of the page before, or None.
            limit: The most groups the page reads.

        Returns:
            The page and the cursor for the next, None at the end.

        Raises:
            InvalidStartKey: When `cursor` was not issued for this org's group list.
        """
        partition = org_pk(org_id)
        start = decode_start_key(cursor, scope=partition)
        condition = Key("PK").eq(partition) & Key("SK").begins_with(GROUP_PREFIX)
        filters = [
            *([Attr("project_id").eq(project_id)] if project_id is not None else []),
            *([Attr("state").eq(state)] if state is not None else []),
        ]
        filter_expression = None
        for clause in filters:
            filter_expression = clause if filter_expression is None else filter_expression & clause
        page = await asyncio.to_thread(
            self._repo.query, condition, filter_expression=filter_expression, limit=limit, start_key=start
        )
        return PageResult(
            items=[_group_from(item) for item in page.items],
            next_cursor=encode_start_key(page.last_evaluated_key, scope=partition),
        )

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
