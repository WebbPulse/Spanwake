"""Closing an org for deletion, which the shared org directory cannot tie to the caller's ownership."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Final

from boto3.dynamodb.conditions import Attr
from webbpulse.dynamodb import TransactionCanceled, retry_transaction
from webbpulse.tenancy.core import OrgNotFound

if TYPE_CHECKING:
    from webbpulse.dynamodb import Repository
    from webbpulse.tenancy import OrgId

CONDITION_FAILED: Final = "ConditionalCheckFailed"
"""The reason code DynamoDB gives the action whose condition did not hold."""


class NotOwnerError(Exception):
    """The caller no longer owns the org they are deleting."""


class OrgClosure:
    """Moves an org to `deleting` only while the caller owns it."""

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
        always agree. Closing an org that is already deleting succeeds.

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
                {"pk": f"ORG#{org_id}", "sk": "ORG"},
                set_values={"status": "deleting"},
                remove_names=["suspension_cause"],
                condition=Attr("pk").exists() & Attr("status").ne("deleted"),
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
