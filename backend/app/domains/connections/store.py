"""The DynamoDB connection store, on the single main table.

Everything lives under the owning org's partition, `ORG#<org_id>`, and every method takes the org,
so no read or write can reach another org's connections. A connection is
`CONNECTION#<connection_id>` and a started OAuth sign-in is `CONNECTION_SIGN_IN#<state_hash>`, which
expires. Credentials arrive here already sealed.
"""

from __future__ import annotations

import asyncio
from decimal import Decimal
from typing import TYPE_CHECKING, Final, cast

from boto3.dynamodb.conditions import Attr, Key
from webbpulse.dynamodb import ConditionFailed, decode_start_key, encode_start_key
from webbpulse.listing import ListTotal, count_within_budget
from webbpulse.pagination import PageResult
from webbpulse.tenancy import SealedSecret

from app.db import TTL_ATTRIBUTE
from app.domains.connections.models import (
    Connection,
    ConnectionKind,
    ConnectionStatus,
    OAuthKind,
    PendingSignIn,
)

if TYPE_CHECKING:
    from collections.abc import Mapping

    from webbpulse.dynamodb import Repository

CONNECTION_PREFIX: Final = "CONNECTION#"
"""The sort key prefix every connection shares."""

SIGN_IN_PREFIX: Final = "CONNECTION_SIGN_IN#"
"""The sort key prefix every started sign-in shares."""

COUNT_PAGE_BUDGET: Final = 5
"""The most count pages a first list page reads for its total before answering a lower bound."""


def org_pk(org_id: str) -> str:
    """Build the partition key every item of an org shares.

    Args:
        org_id: The org.

    Returns:
        The partition key.
    """
    return f"ORG#{org_id}"


def connection_key(org_id: str, connection_id: str) -> dict[str, str]:
    """Build a connection's item key.

    Args:
        org_id: The org.
        connection_id: The connection.

    Returns:
        The key.
    """
    return {"PK": org_pk(org_id), "SK": f"{CONNECTION_PREFIX}{connection_id}"}


def sign_in_key(org_id: str, state_hash: str) -> dict[str, str]:
    """Build a started sign-in's item key.

    Args:
        org_id: The org.
        state_hash: The SHA-256 of the sign-in's state.

    Returns:
        The key.
    """
    return {"PK": org_pk(org_id), "SK": f"{SIGN_IN_PREFIX}{state_hash}"}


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


def _connection_from(item: Mapping[str, object]) -> Connection:
    """Decode a connection item.

    Args:
        item: The item.

    Returns:
        The connection.
    """
    return Connection(
        connection_id=str(item["SK"]).removeprefix(CONNECTION_PREFIX),
        org_id=str(item["PK"]).removeprefix("ORG#"),
        kind=cast("ConnectionKind", str(item["kind"])),
        name=str(item["name"]),
        target=str(item["target"]),
        status=cast("ConnectionStatus", str(item["status"])),
        sealed=SealedSecret.from_json(str(item["sealed"])),
        created_by=str(item["created_by"]),
        created_at_unix_nano=_as_int(item["created_at_unix_nano"]),
        updated_at_unix_nano=_as_int(item["updated_at_unix_nano"]),
    )


class DynamoConnectionStore:
    """Keeps every org's connections and started sign-ins on the main table."""

    def __init__(self, repository: Repository) -> None:
        """Bind the store to the main table.

        Args:
            repository: The repository over the main table.
        """
        self._repo = repository

    async def create(self, connection: Connection) -> None:
        """Store a new connection.

        Args:
            connection: The connection, with a fresh id.

        Raises:
            ConditionFailed: When the id is already taken.
        """
        item: dict[str, object] = {
            **connection_key(connection.org_id, connection.connection_id),
            "kind": connection.kind,
            "name": connection.name,
            "target": connection.target,
            "status": connection.status,
            "sealed": connection.sealed.to_json(),
            "created_by": connection.created_by,
            "created_at_unix_nano": connection.created_at_unix_nano,
            "updated_at_unix_nano": connection.updated_at_unix_nano,
        }
        await asyncio.to_thread(self._repo.put, item, condition=Attr("PK").not_exists())

    async def get(self, org_id: str, connection_id: str) -> Connection | None:
        """Read one of an org's connections.

        Args:
            org_id: The org.
            connection_id: The connection.

        Returns:
            The connection, or None when the org has no such connection.
        """
        item = await asyncio.to_thread(self._repo.get, connection_key(org_id, connection_id), consistent=True)
        return None if item is None else _connection_from(item)

    async def delete(self, org_id: str, connection_id: str) -> bool:
        """Delete one of an org's connections and its sealed credential.

        Args:
            org_id: The org.
            connection_id: The connection.

        Returns:
            True when it existed.
        """
        return await self._delete(connection_key(org_id, connection_id))

    async def list(self, org_id: str, *, cursor: str | None = None, limit: int) -> PageResult[Connection, str]:
        """Read one page of an org's connections, oldest first.

        Args:
            org_id: The org.
            cursor: The `next_cursor` of the page before, or None for the first page.
            limit: The most connections the page holds.

        Returns:
            The page and the cursor for the next, None at the end.

        Raises:
            InvalidStartKey: When `cursor` was not issued for this org's list.
        """
        partition = org_pk(org_id)
        scope = f"{partition}/{CONNECTION_PREFIX}"
        condition = Key("PK").eq(partition) & Key("SK").begins_with(CONNECTION_PREFIX)
        start = decode_start_key(cursor, scope=scope)
        page = await asyncio.to_thread(self._repo.query, condition, limit=limit, start_key=start, ascending=True)
        return PageResult(
            items=[_connection_from(item) for item in page.items],
            next_cursor=encode_start_key(page.last_evaluated_key, scope=scope),
        )

    async def count(self, org_id: str) -> ListTotal:
        """Count an org's connections within a bounded read budget.

        Args:
            org_id: The org.

        Returns:
            The count, exact within `COUNT_PAGE_BUDGET` pages and a lower bound past it.
        """
        source = self._repo.count_pages(Key("PK").eq(org_pk(org_id)) & Key("SK").begins_with(CONNECTION_PREFIX))
        return await asyncio.to_thread(count_within_budget, source, max_pages=COUNT_PAGE_BUDGET)

    async def lease_refresh(
        self, org_id: str, connection_id: str, *, lease: str, now_unix: int, until_unix: int
    ) -> Connection | None:
        """Take the sole right to renew a connection's credential for a while.

        Services rotate refresh tokens and treat a second use as theft, so two renewals must not race.

        Args:
            org_id: The org.
            connection_id: The connection.
            lease: A fresh random name for this lease.
            now_unix: The current time in epoch seconds.
            until_unix: When the lease lapses.

        Returns:
            The connection as it stood when the lease was taken, or None when another holds it or
            the org has no such connection.
        """
        return await self._update(
            connection_key(org_id, connection_id),
            expression="SET refresh_lease = :lease, refresh_lease_until = :until",
            values={":lease": lease, ":until": until_unix, ":now": now_unix},
            condition="attribute_exists(PK) AND "
            "(attribute_not_exists(refresh_lease_until) OR refresh_lease_until < :now)",
        )

    async def finish_refresh(  # noqa: PLR0913
        self,
        org_id: str,
        connection_id: str,
        *,
        lease: str,
        status: ConnectionStatus,
        sealed: SealedSecret | None,
        updated_at_unix_nano: int,
    ) -> Connection | None:
        """Record how a renewal ended and give up its lease.

        Args:
            org_id: The org.
            connection_id: The connection.
            lease: The lease the renewal ran under.
            status: Whether the credential works now.
            sealed: The renewed credential, or None to keep the stored one.
            updated_at_unix_nano: When it ended.

        Returns:
            The updated connection, or None when it was deleted or the lease passed to another.
        """
        values: dict[str, object] = {":lease": lease, ":status": status, ":updated": updated_at_unix_nano}
        expression = "SET #status = :status, updated_at_unix_nano = :updated"
        if sealed is not None:
            values[":sealed"] = sealed.to_json()
            expression += ", sealed = :sealed"
        return await self._update(
            connection_key(org_id, connection_id),
            expression=f"{expression} REMOVE refresh_lease, refresh_lease_until",
            values=values,
            names={"#status": "status"},
            condition="refresh_lease = :lease",
        )

    async def start_sign_in(self, pending: PendingSignIn) -> None:
        """Store a started sign-in until it is finished or expires.

        Args:
            pending: The sign-in.
        """
        item: dict[str, object] = {
            **sign_in_key(pending.org_id, pending.state_hash),
            "user_id": pending.user_id,
            "kind": pending.kind,
            "name": pending.name,
            "sealed_verifier": pending.sealed_verifier.to_json(),
            TTL_ATTRIBUTE: pending.expires_at_unix,
        }
        await asyncio.to_thread(self._repo.put, item, condition=Attr("PK").not_exists())

    async def take_sign_in(self, org_id: str, state_hash: str, *, user_id: str, now_unix: int) -> PendingSignIn | None:
        """Take a started sign-in, which can be taken once and only by the user who started it.

        Args:
            org_id: The org.
            state_hash: The SHA-256 of the state the caller presents.
            user_id: The caller.
            now_unix: The current time in epoch seconds.

        Returns:
            The sign-in, or None when there is none, it expired, another user started it or it was
            already taken.
        """
        key = sign_in_key(org_id, state_hash)
        item = await asyncio.to_thread(self._repo.get, key, consistent=True)
        if item is None or item["user_id"] != user_id or _as_int(item[TTL_ATTRIBUTE]) <= now_unix:
            return None
        if not await self._delete(key):
            return None
        return PendingSignIn(
            org_id=org_id,
            state_hash=state_hash,
            user_id=user_id,
            kind=cast("OAuthKind", str(item["kind"])),
            name=str(item["name"]),
            sealed_verifier=SealedSecret.from_json(str(item["sealed_verifier"])),
            expires_at_unix=_as_int(item[TTL_ATTRIBUTE]),
        )

    async def _delete(self, key: Mapping[str, str]) -> bool:
        """Delete an item that exists.

        Args:
            key: The item's key.

        Returns:
            True when this call deleted it.
        """
        try:
            await asyncio.to_thread(self._repo.delete, key, condition=Attr("PK").exists())
        except ConditionFailed:
            return False
        return True

    async def _update(
        self,
        key: Mapping[str, str],
        *,
        expression: str,
        values: Mapping[str, object],
        condition: str,
        names: Mapping[str, str] | None = None,
    ) -> Connection | None:
        """Update a connection when a condition holds.

        Args:
            key: The connection's key.
            expression: The update expression.
            values: Its values.
            condition: What must hold.
            names: Its attribute name placeholders.

        Returns:
            The updated connection, or None when the condition did not hold.
        """
        try:
            item = await asyncio.to_thread(
                self._repo.update,
                key,
                update_expression=expression,
                expression_values=values,
                expression_names=names,
                condition=condition,
                return_values="ALL_NEW",
            )
        except ConditionFailed:
            return None
        return None if item is None else _connection_from(item)
