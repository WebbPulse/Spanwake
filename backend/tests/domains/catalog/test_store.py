"""The DynamoDB catalog store: upserts, ordering, escaping, expiry and per-org partitions."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

import pytest
from webbpulse.dynamodb import InvalidStartKey

from app.domains.catalog.models import CatalogSighting
from app.domains.catalog.store import escape
from tests.domains.catalog.conftest import HOUR, NANOS, ORG_ID, OTHER_ORG_ID

if TYPE_CHECKING:
    from app.domains.catalog.models import CatalogKind
    from app.domains.catalog.store import DynamoCatalogStore

DAY = 24 * HOUR


def _sighting(kind: CatalogKind, value: str, service: str = "", org_id: str = ORG_ID) -> CatalogSighting:
    """Build a sighting with 30 days' retention.

    Args:
        kind: The kind.
        value: The value.
        service: The owning service, for an operation.
        org_id: The org.

    Returns:
        The sighting.
    """
    return CatalogSighting(org_id=org_id, kind=kind, value=value, service=service, retention_days=30)


def _values(store: DynamoCatalogStore, kind: CatalogKind, service: str | None = None, now: int = NANOS) -> list[str]:
    """List every value of one kind in `ORG_ID`.

    Args:
        store: The store.
        kind: The kind.
        service: The service filter.
        now: The current time.

    Returns:
        The values, in list order.
    """
    page = asyncio.run(store.list(ORG_ID, kind=kind, service=service, limit=100, now_unix_nano=now))
    return [entry.value for entry in page.items]


def test_entries_list_in_value_order_per_kind(catalog_store: DynamoCatalogStore) -> None:
    """Services and environments are separate lists, each sorted by value."""
    for sighting in (_sighting("service", "web"), _sighting("service", "api"), _sighting("environment", "prod")):
        asyncio.run(catalog_store.upsert(sighting, seen_unix_nano=NANOS))
    assert _values(catalog_store, "service") == ["api", "web"]
    assert _values(catalog_store, "environment") == ["prod"]


def test_operations_filter_by_exactly_one_service(catalog_store: DynamoCatalogStore) -> None:
    """A service whose name extends another's, or carries the separator, never leaks into its list."""
    for sighting in (
        _sighting("operation", "GET /a", "api"),
        _sighting("operation", "GET /b", "api#v2"),
        _sighting("operation", "GET /c", "api2"),
        _sighting("operation", "x%23y", "api"),
    ):
        asyncio.run(catalog_store.upsert(sighting, seen_unix_nano=NANOS))
    assert _values(catalog_store, "operation", "api") == ["GET /a", "x%23y"]
    assert _values(catalog_store, "operation", "api#v2") == ["GET /b"]
    assert len(_values(catalog_store, "operation")) == 4


def test_escape_keeps_the_separator_out() -> None:
    """An escaped component carries no `#` and round-trips distinct inputs to distinct keys."""
    assert "#" not in escape("a#b%c")
    assert escape("a#") != escape("a%23")


def test_a_later_sighting_moves_last_seen_and_an_earlier_one_does_not(catalog_store: DynamoCatalogStore) -> None:
    """Last seen only moves forward."""
    asyncio.run(catalog_store.upsert(_sighting("service", "api"), seen_unix_nano=NANOS + HOUR))
    asyncio.run(catalog_store.upsert(_sighting("service", "api"), seen_unix_nano=NANOS))
    [entry] = asyncio.run(catalog_store.list(ORG_ID, kind="service", limit=10, now_unix_nano=NANOS)).items
    assert entry.last_seen_unix_nano == NANOS + HOUR


def test_expired_entries_are_hidden_and_not_counted(catalog_store: DynamoCatalogStore) -> None:
    """An entry past its retention is hidden before DynamoDB removes it."""
    asyncio.run(catalog_store.upsert(_sighting("service", "old"), seen_unix_nano=NANOS))
    asyncio.run(catalog_store.upsert(_sighting("service", "new"), seen_unix_nano=NANOS + 20 * DAY))
    later = NANOS + 31 * DAY
    assert _values(catalog_store, "service", now=later) == ["new"]
    total = asyncio.run(catalog_store.count(ORG_ID, kind="service", now_unix_nano=later))
    assert (total.count, total.is_lower_bound) == (1, False)


def test_orgs_never_see_each_others_entries(catalog_store: DynamoCatalogStore) -> None:
    """Another org's values are in another partition."""
    asyncio.run(catalog_store.upsert(_sighting("service", "theirs", org_id=OTHER_ORG_ID), seen_unix_nano=NANOS))
    assert _values(catalog_store, "service") == []


def test_a_cursor_from_another_list_is_refused(catalog_store: DynamoCatalogStore) -> None:
    """A cursor minted for one org's services is refused for another org and for another kind."""
    for value in ("a", "b"):
        asyncio.run(catalog_store.upsert(_sighting("service", value), seen_unix_nano=NANOS))
    page = asyncio.run(catalog_store.list(ORG_ID, kind="service", limit=1, now_unix_nano=NANOS))
    assert page.next_cursor is not None
    with pytest.raises(InvalidStartKey):
        asyncio.run(
            catalog_store.list(OTHER_ORG_ID, kind="service", cursor=page.next_cursor, limit=1, now_unix_nano=NANOS)
        )
    with pytest.raises(InvalidStartKey):
        asyncio.run(
            catalog_store.list(ORG_ID, kind="environment", cursor=page.next_cursor, limit=1, now_unix_nano=NANOS)
        )
