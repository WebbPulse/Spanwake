"""The DynamoDB saved search store, on the single main table.

Saved searches live under their org, `ORG#<org_id>`, as `SAVED_SEARCH#<search_id>`. Ids start
with the creation time in milliseconds, so a list reads them oldest first. The filter and range
are stored as the JSON of their request models and validated again when read.
"""

from __future__ import annotations

import asyncio
import secrets
from decimal import Decimal
from typing import TYPE_CHECKING, Final

from boto3.dynamodb.conditions import Attr, Key
from pydantic import TypeAdapter
from webbpulse.dynamodb import ConditionFailed, decode_start_key, encode_start_key
from webbpulse.listing import ListTotal, count_within_budget
from webbpulse.pagination import PageResult

from app.domains.query.filters import LogFilter
from app.domains.saved_searches.models import AbsoluteRange, RelativeRange, SavedRange, SavedSearch

if TYPE_CHECKING:
    from collections.abc import Mapping

    from webbpulse.dynamodb import Repository

SEARCH_PREFIX: Final = "SAVED_SEARCH#"
"""The sort key prefix every saved search shares."""

COUNT_PAGE_BUDGET: Final = 5
"""The most count pages a first list page reads for its total before answering a lower bound."""

NANOS_PER_MILLISECOND: Final = 1_000_000
"""Nanoseconds in one millisecond."""

_RANGE: Final[TypeAdapter[RelativeRange | AbsoluteRange]] = TypeAdapter(SavedRange)
"""Reads a stored range."""

_NAMES: Final[dict[str, str]] = {
    "#name": "name",
    "#filter": "filter",
    "#range": "range",
    "#updated": "updated_at_unix_nano",
}
"""Aliases for the attributes an edit names, since several are reserved words."""


def org_pk(org_id: str) -> str:
    """Build the partition key every item of an org shares.

    Args:
        org_id: The org.

    Returns:
        The partition key.
    """
    return f"ORG#{org_id}"


def search_key(org_id: str, search_id: str) -> dict[str, str]:
    """Build a saved search's item key.

    Args:
        org_id: The org.
        search_id: The saved search.

    Returns:
        The key.
    """
    return {"PK": org_pk(org_id), "SK": f"{SEARCH_PREFIX}{search_id}"}


def new_search_id(created_at_unix_nano: int) -> str:
    """Mint a creation-ordered saved search id.

    Args:
        created_at_unix_nano: When the search is saved.

    Returns:
        12 hex characters of milliseconds then 20 random hex characters.
    """
    return f"{created_at_unix_nano // NANOS_PER_MILLISECOND:012x}{secrets.token_hex(10)}"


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


def _search_from(item: Mapping[str, object]) -> SavedSearch:
    """Decode a saved search item.

    Args:
        item: The item.

    Returns:
        The saved search.
    """
    sort_key = str(item["SK"])
    return SavedSearch(
        search_id=sort_key.removeprefix(SEARCH_PREFIX),
        org_id=str(item["PK"]).removeprefix("ORG#"),
        name=str(item.get("name", "")),
        filter=LogFilter.model_validate_json(str(item.get("filter", "{}"))),
        range=_RANGE.validate_json(str(item["range"])),
        created_by=str(item.get("created_by", "")),
        created_at_unix_nano=_as_int(item.get("created_at_unix_nano")),
        updated_at_unix_nano=_as_int(item.get("updated_at_unix_nano")),
    )


class DynamoSavedSearchStore:
    """Keeps every org's saved searches on the main table."""

    def __init__(self, repository: Repository) -> None:
        """Bind the store to the main table.

        Args:
            repository: The repository over the main table.
        """
        self._repo = repository

    async def create(self, search: SavedSearch) -> None:
        """Store a new saved search.

        Args:
            search: The saved search, with a fresh id.

        Raises:
            ConditionFailed: When the id is already taken.
        """
        item: dict[str, object] = {
            **search_key(search.org_id, search.search_id),
            "name": search.name,
            "filter": search.filter.model_dump_json(),
            "range": search.range.model_dump_json(),
            "created_by": search.created_by,
            "created_at_unix_nano": search.created_at_unix_nano,
            "updated_at_unix_nano": search.updated_at_unix_nano,
        }
        await asyncio.to_thread(self._repo.put, item, condition=Attr("PK").not_exists())

    async def get(self, org_id: str, search_id: str) -> SavedSearch | None:
        """Read one of an org's saved searches.

        Args:
            org_id: The org.
            search_id: The saved search.

        Returns:
            The saved search, or None when the org has no such search.
        """
        item = await asyncio.to_thread(self._repo.get, search_key(org_id, search_id), consistent=True)
        return None if item is None else _search_from(item)

    async def update(
        self,
        search: SavedSearch,
        *,
        name: str | None,
        filter_: LogFilter | None,
        range_: RelativeRange | AbsoluteRange | None,
        updated_at_unix_nano: int,
    ) -> SavedSearch | None:
        """Change a saved search's name, filter or range, keeping the fields given as None.

        Args:
            search: The saved search as read.
            name: The new name, or None.
            filter_: The new filter, or None.
            range_: The new range, or None.
            updated_at_unix_nano: When it changed.

        Returns:
            The updated saved search, or None when it was deleted in the meantime.
        """
        changes: dict[str, object] = {"#updated": updated_at_unix_nano}
        if name is not None:
            changes["#name"] = name
        if filter_ is not None:
            changes["#filter"] = filter_.model_dump_json()
        if range_ is not None:
            changes["#range"] = range_.model_dump_json()
        expression = ", ".join(f"{alias} = :{alias[1:]}" for alias in changes)
        values = {f":{alias[1:]}": value for alias, value in changes.items()}
        names = {alias: _NAMES[alias] for alias in changes}
        try:
            item = await asyncio.to_thread(
                self._repo.update,
                search_key(search.org_id, search.search_id),
                update_expression=f"SET {expression}",
                expression_values=values,
                expression_names=names,
                condition="attribute_exists(PK)",
                return_values="ALL_NEW",
            )
        except ConditionFailed:
            return None
        return None if item is None else _search_from(item)

    async def delete(self, org_id: str, search_id: str) -> bool:
        """Delete one of an org's saved searches.

        Args:
            org_id: The org.
            search_id: The saved search.

        Returns:
            True when it existed.
        """
        try:
            await asyncio.to_thread(self._repo.delete, search_key(org_id, search_id), condition=Attr("PK").exists())
        except ConditionFailed:
            return False
        return True

    async def list(self, org_id: str, *, cursor: str | None = None, limit: int) -> PageResult[SavedSearch, str]:
        """Read one page of an org's saved searches, oldest first.

        Args:
            org_id: The org.
            cursor: The `next_cursor` of the page before, or None for the first page.
            limit: The most searches the page holds.

        Returns:
            The page and the cursor for the next, None at the end.

        Raises:
            InvalidStartKey: When `cursor` was not issued for this org's list.
        """
        partition = org_pk(org_id)
        scope = f"{partition}/{SEARCH_PREFIX}"
        condition = Key("PK").eq(partition) & Key("SK").begins_with(SEARCH_PREFIX)
        start = decode_start_key(cursor, scope=scope)
        page = await asyncio.to_thread(self._repo.query, condition, limit=limit, start_key=start)
        return PageResult(
            items=[_search_from(item) for item in page.items],
            next_cursor=encode_start_key(page.last_evaluated_key, scope=scope),
        )

    async def count(self, org_id: str) -> ListTotal:
        """Count an org's saved searches within a bounded read budget.

        Args:
            org_id: The org.

        Returns:
            The count, exact within `COUNT_PAGE_BUDGET` pages and a lower bound past it.
        """
        condition = Key("PK").eq(org_pk(org_id)) & Key("SK").begins_with(SEARCH_PREFIX)
        source = self._repo.count_pages(condition)
        return await asyncio.to_thread(count_within_budget, source, max_pages=COUNT_PAGE_BUDGET)
