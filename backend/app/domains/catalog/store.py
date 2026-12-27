"""The DynamoDB catalog store, on the single main table.

Entries live under their org, `ORG#<org_id>`, beside its projects and error groups:

- `CATALOG#service#<service>`
- `CATALOG#environment#<environment>`
- `CATALOG#operation#<service>#<operation>`

Each component is escaped, `%` as `%25` and `#` as `%23`, so a component never carries the
separator and the prefix `CATALOG#operation#<service>#` names exactly one service's operations.
Entries sort by value within a kind. Each expires `retention_days` after it was last seen, the
org's retention period, and a list hides an entry DynamoDB has not removed yet.
"""

from __future__ import annotations

import asyncio
from decimal import Decimal
from typing import TYPE_CHECKING, Final, cast, get_args

from boto3.dynamodb.conditions import Attr, Key
from webbpulse.dynamodb import ConditionFailed, decode_start_key, encode_start_key
from webbpulse.listing import ListTotal, count_within_budget
from webbpulse.pagination import PageResult

from app.db import TTL_ATTRIBUTE
from app.domains.catalog.models import CatalogEntry, CatalogKind, CatalogSighting

if TYPE_CHECKING:
    from collections.abc import Mapping

    from boto3.dynamodb.conditions import ConditionBase
    from webbpulse.dynamodb import Repository

CATALOG_PREFIX: Final = "CATALOG#"
"""The sort key prefix every catalog entry shares."""

NANOS_PER_SECOND: Final = 1_000_000_000
"""Nanoseconds in one second."""

SECONDS_PER_DAY: Final = 86_400
"""Seconds in one day."""

COUNT_PAGE_BUDGET: Final = 5
"""The most count pages a first catalog page reads for its total before answering a lower bound."""

_KINDS: Final[frozenset[str]] = frozenset(get_args(CatalogKind))

_UPSERT_EXPRESSION: Final = (
    "SET #kind = :kind, #value = :value, #service = :service, #seen = :seen, #expires = :expires"
)
"""Writes an entry's value and moves its last sighting and expiry forward."""

_UPSERT_CONDITION: Final = "attribute_not_exists(PK) OR #seen < :seen"
"""Holds unless the entry was already seen at or after this sighting."""

_NAMES: Final[dict[str, str]] = {
    "#kind": "kind",
    "#value": "value",
    "#service": "service",
    "#seen": "last_seen_unix_nano",
    "#expires": TTL_ATTRIBUTE,
}
"""Aliases for every attribute an upsert names, since several are reserved words."""


def org_pk(org_id: str) -> str:
    """Build the partition key every item of an org shares.

    Args:
        org_id: The org.

    Returns:
        The partition key.
    """
    return f"ORG#{org_id}"


def escape(component: str) -> str:
    """Escape one sort key component so it never contains the `#` separator.

    Args:
        component: A value or service name.

    Returns:
        The component with `%` written `%25` and `#` written `%23`.
    """
    return component.replace("%", "%25").replace("#", "%23")


def list_prefix(kind: CatalogKind, service: str | None = None) -> str:
    """Build the sort key prefix one catalog list reads.

    Args:
        kind: The kind listed.
        service: For operations, only this service's; None for every service.

    Returns:
        The prefix.
    """
    prefix = f"{CATALOG_PREFIX}{kind}#"
    return prefix if service is None else f"{prefix}{escape(service)}#"


def entry_sort_key(sighting: CatalogSighting) -> str:
    """Build the sort key of the entry a sighting updates.

    Args:
        sighting: The sighting.

    Returns:
        The sort key.
    """
    if sighting.kind == "operation":
        return f"{list_prefix('operation', sighting.service)}{escape(sighting.value)}"
    return f"{list_prefix(sighting.kind)}{escape(sighting.value)}"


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


def _entry_from(item: Mapping[str, object]) -> CatalogEntry:
    """Decode a catalog item.

    Args:
        item: The item.

    Returns:
        The entry.
    """
    kind = str(item.get("kind", "service"))
    return CatalogEntry(
        kind=cast("CatalogKind", kind) if kind in _KINDS else "service",
        value=str(item.get("value", "")),
        service=str(item.get("service", "")),
        last_seen_unix_nano=_as_int(item.get("last_seen_unix_nano")),
    )


class DynamoCatalogStore:
    """Keeps every org's catalog entries on the main table."""

    def __init__(self, repository: Repository) -> None:
        """Bind the store to the main table.

        Args:
            repository: The repository over the main table.
        """
        self._repo = repository

    async def upsert(self, sighting: CatalogSighting, *, seen_unix_nano: int) -> None:
        """Record that a value was seen, creating its entry or moving its last sighting forward.

        A sighting older than the stored one changes nothing.

        Args:
            sighting: The sighting.
            seen_unix_nano: When it was seen.
        """
        expires = seen_unix_nano // NANOS_PER_SECOND + sighting.retention_days * SECONDS_PER_DAY
        try:
            await asyncio.to_thread(
                self._repo.update,
                {"PK": org_pk(sighting.org_id), "SK": entry_sort_key(sighting)},
                update_expression=_UPSERT_EXPRESSION,
                expression_values={
                    ":kind": sighting.kind,
                    ":value": sighting.value,
                    ":service": sighting.service,
                    ":seen": seen_unix_nano,
                    ":expires": expires,
                },
                expression_names=_NAMES,
                condition=_UPSERT_CONDITION,
            )
        except ConditionFailed:
            return

    def _query(
        self, org_id: str, kind: CatalogKind, service: str | None, now_unix_nano: int
    ) -> tuple[str, ConditionBase, ConditionBase]:
        """Build the partition, key condition and filter one catalog list reads with.

        Args:
            org_id: The org.
            kind: The kind listed.
            service: For operations, only this service's.
            now_unix_nano: The current time, before which expired entries are hidden.

        Returns:
            The cursor scope, the key condition and the filter.
        """
        partition = org_pk(org_id)
        prefix = list_prefix(kind, service)
        condition = Key("PK").eq(partition) & Key("SK").begins_with(prefix)
        live = Attr(TTL_ATTRIBUTE).gt(now_unix_nano // NANOS_PER_SECOND)
        return f"{partition}/{prefix}", condition, live

    async def list(  # noqa: PLR0913
        self,
        org_id: str,
        *,
        kind: CatalogKind,
        service: str | None = None,
        cursor: str | None = None,
        limit: int,
        now_unix_nano: int,
    ) -> PageResult[CatalogEntry, str]:
        """Read one page of an org's entries of one kind, in value order.

        The cursor is scoped to the org, the kind and the service, so it is refused under any
        other list.

        Args:
            org_id: The org.
            kind: The kind listed.
            service: For operations, only this service's; None for every service.
            cursor: The `next_cursor` of the page before, or None for the first page.
            limit: The most entries the page reads.
            now_unix_nano: The current time, before which expired entries are hidden.

        Returns:
            The page and the cursor for the next, None at the end.

        Raises:
            InvalidStartKey: When `cursor` was not issued for this list.
        """
        scope, condition, live = self._query(org_id, kind, service, now_unix_nano)
        start = decode_start_key(cursor, scope=scope)
        page = await asyncio.to_thread(
            self._repo.query, condition, filter_expression=live, limit=limit, start_key=start
        )
        return PageResult(
            items=[_entry_from(item) for item in page.items],
            next_cursor=encode_start_key(page.last_evaluated_key, scope=scope),
        )

    async def count(
        self, org_id: str, *, kind: CatalogKind, service: str | None = None, now_unix_nano: int
    ) -> ListTotal:
        """Count an org's live entries of one kind within a bounded read budget.

        Args:
            org_id: The org.
            kind: The kind counted.
            service: For operations, only this service's; None for every service.
            now_unix_nano: The current time, before which expired entries are not counted.

        Returns:
            The count, exact within `COUNT_PAGE_BUDGET` pages and a lower bound past it.
        """
        _, condition, live = self._query(org_id, kind, service, now_unix_nano)
        source = self._repo.count_pages(condition, filter_expression=live)
        return await asyncio.to_thread(count_within_budget, source, max_pages=COUNT_PAGE_BUDGET)
