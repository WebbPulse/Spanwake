"""The DynamoDB query registry, Athena page cursors and scan meter, on the single main table.

A started query is `QUERY#<query_id>` / `QUERY`, holding its owner, so any Lambda instance can
answer for a query another one started. A results page's successor is
`QUERY_CURSOR#<execution_id>` / `<token>`, holding the engine's own token, which never reaches
the client. Both expire with the query's stored results.

Everything the meter keeps for an org is in its own partition, `QUERY_SCAN#<org_id>`: one
`PENDING#<query_id>` item per started query whose scan is not counted yet, one `QUERY#<query_id>`
marker per counted query, and one `TOTAL#<YYYY-MM>` item per UTC month holding `bytes_scanned` and
`queries`. Totals never expire.

`QUERY_SCAN_ORGS` / `<org_id>` lists each org that may have uncounted queries, so a sweep finds
them without scanning the table. It names the org's last started query and holds nothing else.
"""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Final

from boto3.dynamodb.conditions import Attr, Key
from pydantic import TypeAdapter
from webbpulse.dynamodb import ConditionFailed, TransactionCanceled, retry_transaction, ttl_at

from app.db import TTL_ATTRIBUTE
from app.domains.query.compiler import QueryShape
from app.domains.query.ports import OutstandingPage, OutstandingScan, QueryRecord, WaitingTenant

if TYPE_CHECKING:
    from collections.abc import Callable

    from boto3.dynamodb.conditions import ConditionBase
    from webbpulse.dynamodb import Repository

KEPT_FOR: Final = timedelta(days=1)
"""How long a query can be polled and paged: as long as the workgroup's results are kept."""

SCAN_MARKER_KEPT_FOR: Final = timedelta(days=60)
"""How long a counted query is remembered: past the 45 days Athena can still report on it."""

PENDING_KEPT_FOR: Final = timedelta(days=45)
"""How long an uncounted query is expected: as long as Athena can report on it."""

OUTSTANDING_AFTER: Final = timedelta(minutes=1)
"""How long a query is left to its own client before its scan is listed as outstanding."""

OUTSTANDING_BATCH: Final = 10
"""The most uncounted queries read at once."""

_SHAPE: Final[TypeAdapter[QueryShape]] = TypeAdapter(QueryShape)
"""Reads a stored query shape."""

_PENDING_PREFIX: Final = "PENDING#"
"""The sort key prefix of an org's uncounted queries."""

_WAITING_PARTITION: Final = "QUERY_SCAN_ORGS"
"""The partition listing the orgs that may have uncounted queries."""


def _utcnow() -> datetime:
    """Read the wall clock.

    Returns:
        The current UTC time.
    """
    return datetime.now(UTC)


class DynamoQueryRegistry:
    """Remembers who owns each query, in DynamoDB."""

    def __init__(self, repo: Repository, *, clock: Callable[[], datetime] = _utcnow) -> None:
        """Bind the table.

        Args:
            repo: The repository over the main table.
            clock: The current UTC time; tests pass their own.
        """
        self._repo = repo
        self._clock = clock

    async def register(self, record: QueryRecord) -> None:
        """Store a new query.

        Args:
            record: The query and its owner.
        """
        item = {
            "PK": f"QUERY#{record.query_id}",
            "SK": "QUERY",
            "tenant_id": record.tenant_id,
            "shape": record.shape,
            "execution_id": record.execution_id,
            TTL_ATTRIBUTE: ttl_at(self._clock() + KEPT_FOR),
        }
        await asyncio.to_thread(self._repo.put, item)

    async def get(self, query_id: str) -> QueryRecord | None:
        """Look a query up.

        Args:
            query_id: The public query id.

        Returns:
            The record, or None when unknown.
        """
        key = {"PK": f"QUERY#{query_id}", "SK": "QUERY"}
        item = await asyncio.to_thread(self._repo.get, key, consistent=True)
        if item is None:
            return None
        return QueryRecord(
            query_id=query_id,
            tenant_id=str(item["tenant_id"]),
            shape=_SHAPE.validate_python(item["shape"]),
            execution_id=str(item["execution_id"]),
        )


class DynamoPageCursors:
    """Swaps an engine's page tokens for random ones bound to their execution, in DynamoDB."""

    def __init__(self, repo: Repository, *, clock: Callable[[], datetime] = _utcnow) -> None:
        """Bind the table.

        Args:
            repo: The repository over the main table.
            clock: The current UTC time; tests pass their own.
        """
        self._repo = repo
        self._clock = clock

    async def save(self, execution_id: str, engine_token: str) -> str:
        """Keep an engine's token.

        Args:
            execution_id: The execution it pages.
            engine_token: The engine's own token.

        Returns:
            The random token the client gets instead.
        """
        token = uuid.uuid4().hex
        item = {
            "PK": f"QUERY_CURSOR#{execution_id}",
            "SK": token,
            "engine_token": engine_token,
            TTL_ATTRIBUTE: ttl_at(self._clock() + KEPT_FOR),
        }
        await asyncio.to_thread(self._repo.put, item)
        return token

    async def load(self, execution_id: str, token: str) -> str | None:
        """Look a client's token up.

        Args:
            execution_id: The execution being paged.
            token: The token the client sent; never empty.

        Returns:
            The engine's token, or None when the token was not issued for this execution.
        """
        key = {"PK": f"QUERY_CURSOR#{execution_id}", "SK": token}
        item = await asyncio.to_thread(self._repo.get, key, consistent=True)
        return None if item is None else str(item["engine_token"])


class DynamoScanMeter:
    """Adds each query's scanned bytes to its org's monthly total once, in DynamoDB."""

    def __init__(self, repo: Repository, *, clock: Callable[[], datetime] = _utcnow) -> None:
        """Bind the table.

        Args:
            repo: The repository over the main table.
            clock: The current UTC time; tests pass their own.
        """
        self._repo = repo
        self._clock = clock

    async def expect(self, record: QueryRecord) -> None:
        """Note a started query in its org's partition until its scan is counted, and list the org.

        The query is written before the org is listed, so `clear` either sees the query or finds
        the org listed anew.

        Args:
            record: The query and its owner.
        """
        now = self._clock()
        item = {
            **_scan_pending_key(record.tenant_id, record.query_id),
            "execution_id": record.execution_id,
            "shape": record.shape,
            "started_at": now.isoformat(),
            TTL_ATTRIBUTE: ttl_at(now + PENDING_KEPT_FOR),
        }
        waiting = {
            **_waiting_key(record.tenant_id),
            "last_query_id": record.query_id,
            TTL_ATTRIBUTE: item[TTL_ATTRIBUTE],
        }
        await asyncio.to_thread(self._repo.put, item)
        await asyncio.to_thread(self._repo.put, waiting)

    async def waiting(self) -> tuple[WaitingTenant, ...]:
        """List every org that may have uncounted queries.

        Returns:
            The orgs, in key order.
        """
        tenants: list[WaitingTenant] = []
        start_key = None
        while True:
            page = await asyncio.to_thread(
                self._repo.query, Key("PK").eq(_WAITING_PARTITION), limit=None, start_key=start_key
            )
            tenants.extend(
                WaitingTenant(tenant_id=str(item["SK"]), last_query_id=str(item["last_query_id"]))
                for item in page.items
            )
            start_key = page.last_evaluated_key
            if start_key is None:
                return tuple(tenants)

    async def clear(self, tenant: WaitingTenant) -> bool:
        """Stop listing an org once none of its queries is uncounted.

        Args:
            tenant: The org, as `waiting` listed it.

        Returns:
            False when a query is still uncounted, or the org started another one since it was listed.
        """
        condition = _pending_condition(tenant.tenant_id)
        page = await asyncio.to_thread(self._repo.query, condition, limit=1, consistent=True)
        if page.items:
            return False
        unchanged = Attr("last_query_id").eq(tenant.last_query_id)
        try:
            await asyncio.to_thread(self._repo.delete, _waiting_key(tenant.tenant_id), condition=unchanged)
        except ConditionFailed:
            return False
        return True

    async def outstanding(self, tenant_id: str, *, after: str | None = None) -> OutstandingPage:
        """List a batch of an org's uncounted queries, reading only that org's partition.

        Args:
            tenant_id: The org.
            after: The query id the previous batch ended on, or None for the first batch.

        Returns:
            The queries of the batch that started at least `OUTSTANDING_AFTER` ago.
        """
        start_key = None if after is None else _scan_pending_key(tenant_id, after)
        page = await asyncio.to_thread(
            self._repo.query, _pending_condition(tenant_id), limit=OUTSTANDING_BATCH, start_key=start_key
        )
        latest = self._clock() - OUTSTANDING_AFTER
        scans = (
            OutstandingScan(
                query_id=str(item["SK"]).removeprefix(_PENDING_PREFIX),
                execution_id=str(item["execution_id"]),
                shape=_SHAPE.validate_python(item["shape"]),
                started_at=datetime.fromisoformat(str(item["started_at"])),
            )
            for item in page.items
        )
        last = page.last_evaluated_key
        return OutstandingPage(
            scans=tuple(scan for scan in scans if scan.started_at <= latest),
            after=None if last is None else str(last["SK"]).removeprefix(_PENDING_PREFIX),
        )

    async def forget(self, *, tenant_id: str, query_id: str) -> None:
        """Drop an uncounted query the engine can no longer report on.

        Args:
            tenant_id: The owning org.
            query_id: The public query id.
        """
        await asyncio.to_thread(self._repo.delete, _scan_pending_key(tenant_id, query_id))

    async def record(
        self,
        *,
        tenant_id: str,
        query_id: str,
        shape: QueryShape,
        bytes_scanned: int,
        started_at: datetime | None = None,
    ) -> None:
        """Count a finished query's scan, unless it is already counted.

        The marker and the total are written, and the pending item removed, in one transaction, so
        a query is never marked without being counted or counted twice, whichever instances read
        its status or settle it. The marker
        is read first only to spare repeated reads a transaction; its condition is what decides.

        Args:
            tenant_id: The owning tenant.
            query_id: The public query id, one per engine execution.
            shape: The query shape.
            bytes_scanned: The bytes scanned.
            started_at: When the query started, to count a late scan in the month it ran; the
                current month when None.

        Raises:
            TransactionCanceled: When contention outlasts the retries; nothing is counted, and
                the next read of the query's status tries again.
        """
        marker = {"PK": _scan_partition(tenant_id), "SK": f"QUERY#{query_id}"}
        if await asyncio.to_thread(self._repo.get, marker) is not None:
            return
        now = self._clock()
        item = {
            **marker,
            "shape": shape,
            "bytes_scanned": bytes_scanned,
            TTL_ATTRIBUTE: ttl_at(now + SCAN_MARKER_KEPT_FOR),
        }
        actions = [
            self._repo.put_action(item, condition=Attr("PK").not_exists()),
            self._repo.update_action(
                _scan_total_key(tenant_id, started_at or now),
                update_expression="ADD bytes_scanned :bytes, queries :one",
                expression_values={":bytes": bytes_scanned, ":one": 1},
            ),
            self._repo.delete_action(_scan_pending_key(tenant_id, query_id)),
        ]
        try:
            await asyncio.to_thread(retry_transaction, lambda: self._repo.transact_write(actions))
        except TransactionCanceled as error:
            if not error.conditional_check_failed:
                raise

    async def total(self, tenant_id: str, month: datetime) -> int:
        """Read one tenant's scanned bytes for a month.

        Args:
            tenant_id: The tenant.
            month: Any UTC moment in the month.

        Returns:
            The bytes scanned by the queries counted in that month.
        """
        item = await asyncio.to_thread(self._repo.get, _scan_total_key(tenant_id, month), consistent=True)
        return 0 if item is None else int(item["bytes_scanned"])


def _scan_partition(tenant_id: str) -> str:
    """Build the partition key an org's scans are kept under.

    Args:
        tenant_id: The org.

    Returns:
        The partition key.
    """
    return f"QUERY_SCAN#{tenant_id}"


def _scan_pending_key(tenant_id: str, query_id: str) -> dict[str, str]:
    """Build the key an org's uncounted query is kept under.

    Args:
        tenant_id: The org.
        query_id: The public query id.

    Returns:
        The primary key.
    """
    return {"PK": _scan_partition(tenant_id), "SK": f"{_PENDING_PREFIX}{query_id}"}


def _pending_condition(tenant_id: str) -> ConditionBase:
    """Build the key condition matching an org's uncounted queries and nothing else.

    Args:
        tenant_id: The org.

    Returns:
        The condition.
    """
    return Key("PK").eq(_scan_partition(tenant_id)) & Key("SK").begins_with(_PENDING_PREFIX)


def _waiting_key(tenant_id: str) -> dict[str, str]:
    """Build the key an org is listed under while it may have uncounted queries.

    Args:
        tenant_id: The org.

    Returns:
        The primary key.
    """
    return {"PK": _WAITING_PARTITION, "SK": tenant_id}


def _scan_total_key(tenant_id: str, month: datetime) -> dict[str, str]:
    """Build the key of an org's total for a month.

    Args:
        tenant_id: The org.
        month: Any UTC moment in the month.

    Returns:
        The primary key.
    """
    return {"PK": _scan_partition(tenant_id), "SK": f"TOTAL#{month:%Y-%m}"}
