"""Short-lived claims on ingest batches, so an identical batch is stored once.

A claim is one item on the main table, `INGEST_BATCH#<org_id>#<batch_id>` / `CLAIM`. A request
takes it before storing and marks it stored afterwards. A claim whose request died lapses
after `CLAIM_LEASE`, and a stored one after `STORED_FOR`; both then expire from the table.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Final, Literal

from boto3.dynamodb.conditions import Attr
from webbpulse.dynamodb import ConditionFailed, ttl_at

from app.db import TTL_ATTRIBUTE

if TYPE_CHECKING:
    from collections.abc import Callable

    from webbpulse.dynamodb import Repository
    from webbpulse.tenancy import OrgId

type ClaimResult = Literal["claimed", "in_progress", "stored"]
"""Whether the caller may store the batch, another request is storing it, or it is stored."""

CLAIM_LEASE: Final = timedelta(seconds=30)
"""How long an unfinished claim blocks a retry: longer than the API function's 15 second timeout."""

STORED_FOR: Final = timedelta(hours=2)
"""How long a stored batch is remembered: past the end of any UTC hour its bytes were counted in."""


def _utcnow() -> datetime:
    """Read the wall clock.

    Returns:
        The current UTC time.
    """
    return datetime.now(UTC)


def _key(org_id: OrgId, batch_id: str) -> dict[str, str]:
    """Build a claim's primary key.

    Args:
        org_id: The org that sent the batch.
        batch_id: The batch's id.

    Returns:
        The key.
    """
    return {"PK": f"INGEST_BATCH#{org_id}#{batch_id}", "SK": "CLAIM"}


class BatchClaims:
    """Claims on ingest batches, kept in DynamoDB."""

    def __init__(self, repo: Repository, *, clock: Callable[[], datetime] = _utcnow) -> None:
        """Bind the table.

        Args:
            repo: The repository over the main table.
            clock: The current UTC time; tests pass their own.
        """
        self._repo = repo
        self._clock = clock

    async def claim(self, org_id: OrgId, batch_id: str) -> ClaimResult:
        """Take the right to store a batch, unless another request has it or has used it.

        Args:
            org_id: The org that sent the batch.
            batch_id: The batch's id.

        Returns:
            `claimed` when the caller must store the batch, otherwise what became of it.
        """
        now = self._clock()
        key = _key(org_id, batch_id)
        item = {**key, "stored": False, TTL_ATTRIBUTE: ttl_at(now + CLAIM_LEASE)}
        free = Attr("PK").not_exists() | Attr(TTL_ATTRIBUTE).lte(ttl_at(now))
        try:
            await asyncio.to_thread(self._repo.put, item, condition=free)
        except ConditionFailed:
            held = await asyncio.to_thread(self._repo.get, key, consistent=True)
            return "stored" if held is not None and held.get("stored") is True else "in_progress"
        return "claimed"

    async def mark_stored(self, org_id: OrgId, batch_id: str) -> None:
        """Record that a claimed batch is stored, so repeats of it are skipped.

        Args:
            org_id: The org that sent the batch.
            batch_id: The batch's id.
        """
        item = {**_key(org_id, batch_id), "stored": True, TTL_ATTRIBUTE: ttl_at(self._clock() + STORED_FOR)}
        await asyncio.to_thread(self._repo.put, item)

    async def release(self, org_id: OrgId, batch_id: str) -> None:
        """Give up a claim whose batch was not stored, so a retry may take it at once.

        Args:
            org_id: The org that sent the batch.
            batch_id: The batch's id.
        """
        await asyncio.to_thread(self._repo.delete, _key(org_id, batch_id))
