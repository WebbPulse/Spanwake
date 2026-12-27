"""The DynamoDB query registry and Athena page cursors, on the single main table.

A started query is `QUERY#<query_id>` / `QUERY`, holding its owner, so any Lambda instance can
answer for a query another one started. A results page's successor is
`QUERY_CURSOR#<execution_id>` / `<token>`, holding the engine's own token, which never reaches
the client. Both expire with the query's stored results.
"""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Final

from pydantic import TypeAdapter
from webbpulse.dynamodb import ttl_at

from app.db import TTL_ATTRIBUTE
from app.domains.query.compiler import QueryShape
from app.domains.query.ports import QueryRecord

if TYPE_CHECKING:
    from collections.abc import Callable

    from webbpulse.dynamodb import Repository

KEPT_FOR: Final = timedelta(days=1)
"""How long a query can be polled and paged: as long as the workgroup's results are kept."""

_SHAPE: Final[TypeAdapter[QueryShape]] = TypeAdapter(QueryShape)
"""Reads a stored query shape."""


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
