"""The status writes of an org's deletion, which the shared org directory cannot make conditional enough.

Closing an org also writes a marker, `DELETING` / `ORG#<org_id>`, holding when the deletion started. It
is written in the transaction that sets the org to `deleting` and removed in the one that sets it to
`deleted`, so the markers list exactly the deletions still to finish, without a table scan.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

from boto3.dynamodb.conditions import Attr, Key
from webbpulse.dynamodb import TransactionCanceled, now_iso, retry_transaction
from webbpulse.pagination import iter_all
from webbpulse.tenancy.core import OrgNotFound

if TYPE_CHECKING:
    from webbpulse.dynamodb import Repository
    from webbpulse.tenancy import OrgId

CONDITION_FAILED: Final = "ConditionalCheckFailed"
"""The reason code DynamoDB gives the action whose condition did not hold."""

MARKER_PARTITION: Final = "DELETING"
"""The partition of the directory table holding one marker per unfinished deletion."""

ORG_PREFIX: Final = "ORG#"
"""What precedes the org id in an org's partition key and in a marker's sort key."""


@dataclass(frozen=True, slots=True)
class DeletionMarker:
    """The record that an org's deletion started and has not finished.

    Attributes:
        org_id: The org's id as stored, not yet validated.
        started_at: When the org was first closed, ISO 8601.
    """

    org_id: str
    started_at: str


def _org_key(org_id: str) -> dict[str, str]:
    """Build the key of an org's directory item.

    Args:
        org_id: The org.

    Returns:
        The key.
    """
    return {"pk": f"{ORG_PREFIX}{org_id}", "sk": "ORG"}


def _marker_key(org_id: str) -> dict[str, str]:
    """Build the key of an org's deletion marker.

    Args:
        org_id: The org.

    Returns:
        The key.
    """
    return {"pk": MARKER_PARTITION, "sk": f"{ORG_PREFIX}{org_id}"}


class NotOwnerError(Exception):
    """The caller no longer owns the org they are deleting."""


class OrgNotDeletingError(Exception):
    """The org is in a status that no deletion in progress would leave it in."""


class OrgClosure:
    """Moves an org to `deleting` only while the caller owns it, and from there to `deleted`."""

    def __init__(self, directory: Repository) -> None:
        """Bind to the directory table.

        Args:
            directory: The repository over the `org-directory` table.
        """
        self._directory = directory

    async def close(self, org_id: OrgId, owner_id: str) -> None:
        """Mark an org as deleting, in one transaction with the check that the caller owns it.

        Ownership is checked on the caller's membership mirror in the directory table. The shared
        directory writes the mirror in the same transaction as the membership itself, so the two
        always agree. The same transaction marks the deletion as unfinished. Closing an org that is
        already deleting succeeds and keeps the time its deletion first started.

        Args:
            org_id: The org.
            owner_id: The user deleting it.

        Raises:
            NotOwnerError: When the user is not an owner of the org at the time of the write.
            OrgNotFound: When the org is absent or already deleted.
            TransactionCanceled: When contention outlasts the retries.
        """
        actions = [
            self._directory.condition_check(
                {"pk": f"USER#{owner_id}", "sk": f"ORG#{org_id}"}, condition=Attr("role").eq("owner")
            ),
            self._directory.update_attributes_action(
                _org_key(org_id),
                set_values={"status": "deleting"},
                remove_names=["suspension_cause"],
                condition=Attr("pk").exists() & Attr("status").ne("deleted"),
            ),
            self._directory.update_action(
                _marker_key(org_id),
                update_expression="SET started_at = if_not_exists(started_at, :now)",
                expression_values={":now": now_iso()},
            ),
        ]
        try:
            await asyncio.to_thread(retry_transaction, lambda: self._directory.transact_write(actions))
        except TransactionCanceled as error:
            if not error.conditional_check_failed:
                raise
            if error.reasons[0].get("Code") == CONDITION_FAILED:
                message = f"The caller does not own org {org_id}."
                raise NotOwnerError(message) from error
            message = f"No live org {org_id}."
            raise OrgNotFound(message) from error

    async def is_unfinished(self, org_id: OrgId) -> bool:
        """Tell whether an org's deletion still has to be finished, and drop a finished one's leftover marker.

        Args:
            org_id: The org.

        Returns:
            True while the org is `deleting`, False once it is `deleted`.

        Raises:
            OrgNotDeletingError: When the org is absent or in any other status. Nothing is changed.
        """
        item = await asyncio.to_thread(self._directory.get, _org_key(org_id), consistent=True)
        status = None if item is None else item.get("status")
        if status == "deleting":
            return True
        if status != "deleted":
            message = f"Org {org_id} is not being deleted; its status is {status}."
            raise OrgNotDeletingError(message)
        await asyncio.to_thread(self._directory.delete, _marker_key(org_id))
        return False

    async def complete(self, org_id: OrgId) -> bool:
        """Move an org from `deleting` to `deleted` and remove its marker, in one transaction.

        Args:
            org_id: The org.

        Returns:
            True when this call completed the deletion, False when another one already had.

        Raises:
            OrgNotDeletingError: When the org is absent or in any other status. Nothing is changed.
            TransactionCanceled: When contention outlasts the retries.
        """
        actions = [
            self._directory.update_attributes_action(
                _org_key(org_id), set_values={"status": "deleted"}, condition=Attr("status").eq("deleting")
            ),
            self._directory.delete_action(_marker_key(org_id)),
        ]
        try:
            await asyncio.to_thread(retry_transaction, lambda: self._directory.transact_write(actions))
        except TransactionCanceled as error:
            if not error.conditional_check_failed:
                raise
            if await self.is_unfinished(org_id):
                raise
            return False
        return True

    async def unfinished(self) -> list[DeletionMarker]:
        """List every deletion that started and has not finished.

        Returns:
            The markers, by org id.
        """
        return await asyncio.to_thread(self._unfinished)

    def _unfinished(self) -> list[DeletionMarker]:
        """Read the marker partition to its end.

        Returns:
            The markers, by org id.
        """
        pages = self._directory.query_pages(Key("pk").eq(MARKER_PARTITION), consistent=True)
        return [
            DeletionMarker(org_id=str(item["sk"]).removeprefix(ORG_PREFIX), started_at=str(item.get("started_at", "")))
            for item in iter_all(pages, reason="completeness-check")
        ]
