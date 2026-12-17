"""The DynamoDB implementations of the projects ports, on the single main table.

Projects live under their org, `ORG#<org_id>` / `PROJECT#<project_id>`, beside the org's
limits at `LIMITS` and its daily usage counters at `USAGE#<day>` and
`USAGE#<day>#PROJECT#<project_id>`. Numeric Sentry ids come from one atomic counter at
`COUNTER` / `SENTRY_PROJECT`, so they are unique across every org.
"""

from __future__ import annotations

import asyncio
from decimal import Decimal
from typing import TYPE_CHECKING, Final, cast, get_args

from boto3.dynamodb.conditions import Attr, Key
from webbpulse.dynamodb import decode_start_key, encode_start_key, ttl_in
from webbpulse.pagination import PageResult

from app.domains.ingest.rows import RetentionDays
from app.domains.projects.models import PROJECT_PAGE_SIZE, DailyUsage, OrgLimits, Project

if TYPE_CHECKING:
    from collections.abc import Mapping
    from datetime import date

    from webbpulse.dynamodb import Repository

PROJECT_PREFIX: Final = "PROJECT#"
"""The sort key prefix of a project item."""

LIMITS_SK: Final = "LIMITS"
"""The sort key of an org's limits item."""

USAGE_PREFIX: Final = "USAGE#"
"""The sort key prefix of a daily usage counter."""

SENTRY_COUNTER_KEY: Final[dict[str, str]] = {"PK": "COUNTER", "SK": "SENTRY_PROJECT"}
"""The key of the counter numeric Sentry project ids are allocated from."""

USAGE_RETENTION_SECONDS: Final = 7 * 24 * 60 * 60
"""How long a daily usage counter is kept after it was last written."""

_RETENTION_TIERS: Final = frozenset(get_args(RetentionDays))


def org_pk(org_id: str) -> str:
    """Build the partition key every item of an org shares.

    Args:
        org_id: The org.

    Returns:
        The partition key.
    """
    return f"ORG#{org_id}"


def usage_sk(day: date, project_id: str | None = None) -> str:
    """Build the sort key of an org's, or one of its projects', usage counter for a day.

    Args:
        day: The UTC day.
        project_id: The project, or None for the org's counter.

    Returns:
        The sort key.
    """
    base = f"{USAGE_PREFIX}{day.isoformat()}"
    return base if project_id is None else f"{base}#{PROJECT_PREFIX}{project_id}"


def _project_item(project: Project) -> dict[str, object]:
    """Encode a project as its DynamoDB item.

    Args:
        project: The project.

    Returns:
        The item.
    """
    item: dict[str, object] = {
        "PK": org_pk(project.org_id),
        "SK": f"{PROJECT_PREFIX}{project.project_id}",
        "org_id": project.org_id,
        "project_id": project.project_id,
        "sentry_project_id": project.sentry_project_id,
        "name": project.name,
        "created_at": project.created_at,
        "created_by": project.created_by,
    }
    if project.daily_quota_bytes is not None:
        item["daily_quota_bytes"] = project.daily_quota_bytes
    return item


def _project_from_item(item: Mapping[str, object]) -> Project:
    """Decode a project from its DynamoDB item.

    Args:
        item: The item.

    Returns:
        The project.
    """
    quota = item.get("daily_quota_bytes")
    return Project(
        org_id=str(item["org_id"]),
        project_id=str(item["project_id"]),
        sentry_project_id=_as_int(item["sentry_project_id"]),
        name=str(item["name"]),
        created_at=str(item["created_at"]),
        created_by=str(item["created_by"]),
        daily_quota_bytes=None if quota is None else _as_int(quota),
    )


def _as_int(value: object) -> int:
    """Read a DynamoDB number, which the resource layer returns as a Decimal.

    Args:
        value: The attribute value.

    Returns:
        The integer.

    Raises:
        TypeError: When the attribute is not a number.
    """
    if isinstance(value, bool) or not isinstance(value, (int, Decimal)):
        message = f"expected a number, got {type(value).__name__}"
        raise TypeError(message)
    return int(value)


def _limits_from_item(item: Mapping[str, object]) -> OrgLimits | None:
    """Decode an org's limits item, ignoring one whose retention tier is not a known one.

    Args:
        item: The item.

    Returns:
        The limits, or None when the item names an unknown retention tier.
    """
    retention = _as_int(item["retention_days"])
    if retention not in _RETENTION_TIERS:
        return None
    return OrgLimits(
        retention_days=cast("RetentionDays", retention),
        daily_quota_bytes=_as_int(item["daily_quota_bytes"]),
    )


class DynamoProjectStore:
    """Keeps projects, org limits and the Sentry id counter on the main table."""

    def __init__(self, repository: Repository) -> None:
        """Bind the store to the main table.

        Args:
            repository: The repository over the main table.
        """
        self._repo = repository

    async def create(self, project: Project) -> None:
        """Store a new project, refusing to overwrite one with the same id.

        Args:
            project: The project.
        """
        await asyncio.to_thread(self._repo.put, _project_item(project), condition=Attr("PK").not_exists())

    async def get(self, org_id: str, project_id: str) -> Project | None:
        """Read one project of an org.

        Args:
            org_id: The org.
            project_id: The project.

        Returns:
            The project, or None.
        """
        item = await asyncio.to_thread(self._repo.get, {"PK": org_pk(org_id), "SK": f"{PROJECT_PREFIX}{project_id}"})
        return None if item is None else _project_from_item(item)

    async def list(
        self, org_id: str, *, cursor: str | None = None, limit: int = PROJECT_PAGE_SIZE
    ) -> PageResult[Project, str]:
        """Read one page of an org's projects, oldest first, since their ids are ULIDs.

        The cursor is scoped to the org's partition, so a cursor from one org's list is
        refused under another's.

        Args:
            org_id: The org.
            cursor: The `next_cursor` of the page before, or None for the first page.
            limit: The most projects the page holds.

        Returns:
            The page's projects and the cursor for the next page, None at the end.

        Raises:
            InvalidStartKey: When `cursor` was not issued for this org's project list.
        """
        partition = org_pk(org_id)
        start = decode_start_key(cursor, scope=partition)
        condition = Key("PK").eq(partition) & Key("SK").begins_with(PROJECT_PREFIX)
        page = await asyncio.to_thread(self._repo.query, condition, limit=limit, start_key=start)
        return PageResult(
            items=[_project_from_item(item) for item in page.items],
            next_cursor=encode_start_key(page.last_evaluated_key, scope=partition),
        )

    async def next_sentry_project_id(self) -> int:
        """Allocate the next numeric Sentry project id from the global counter.

        Returns:
            The id.
        """
        return await asyncio.to_thread(self._repo.increment, SENTRY_COUNTER_KEY, "value")

    async def org_limits(self, org_id: str) -> OrgLimits | None:
        """Read the limits an org has been given in place of its plan's.

        Args:
            org_id: The org.

        Returns:
            The limits, or None.
        """
        item = await asyncio.to_thread(self._repo.get, {"PK": org_pk(org_id), "SK": LIMITS_SK})
        return None if item is None else _limits_from_item(item)


class DynamoUsageLedger:
    """Counts ingested bytes per org and per project per UTC day on the main table."""

    def __init__(self, repository: Repository) -> None:
        """Bind the ledger to the main table.

        Args:
            repository: The repository over the main table.
        """
        self._repo = repository

    def _add(self, key: dict[str, str], size: int) -> None:
        """Add to one counter and push its expiry out.

        Args:
            key: The counter's key.
            size: The bytes to add.
        """
        self._repo.update(
            key,
            update_expression="ADD #bytes :size SET #expires = :expires",
            expression_names={"#bytes": "bytes", "#expires": "expires_at"},
            expression_values={":size": size, ":expires": ttl_in(USAGE_RETENTION_SECONDS)},
        )

    async def add(self, org_id: str, project_id: str, day: date, size: int) -> None:
        """Add ingested bytes to the org's and the project's counters for a day.

        Args:
            org_id: The org.
            project_id: The project.
            day: The UTC day.
            size: The bytes accepted.
        """
        if size <= 0:
            return
        pk = org_pk(org_id)
        await asyncio.gather(
            asyncio.to_thread(self._add, {"PK": pk, "SK": usage_sk(day)}, size),
            asyncio.to_thread(self._add, {"PK": pk, "SK": usage_sk(day, project_id)}, size),
        )

    async def usage(self, org_id: str, project_id: str, day: date) -> DailyUsage:
        """Read the org's and the project's counters for a day.

        Args:
            org_id: The org.
            project_id: The project.
            day: The UTC day.

        Returns:
            The bytes counted so far.
        """
        pk = org_pk(org_id)
        org_item, project_item = await asyncio.gather(
            asyncio.to_thread(self._repo.get, {"PK": pk, "SK": usage_sk(day)}),
            asyncio.to_thread(self._repo.get, {"PK": pk, "SK": usage_sk(day, project_id)}),
        )
        return DailyUsage(org_bytes=_counter(org_item), project_bytes=_counter(project_item))


def _counter(item: Mapping[str, object] | None) -> int:
    """Read a usage counter's bytes, zero when it has never been written.

    Args:
        item: The counter item, or None.

    Returns:
        The bytes.
    """
    if item is None:
        return 0
    value = item.get("bytes")
    return 0 if value is None else _as_int(value)
