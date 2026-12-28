"""Renaming an org in the shared org directory, whose own interface has no rename."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

from boto3.dynamodb.conditions import Attr
from webbpulse.dynamodb import ConditionFailed

if TYPE_CHECKING:
    from webbpulse.dynamodb import Repository
    from webbpulse.tenancy import OrgId


class OrgNames:
    """Writes the display name on an org's directory item."""

    def __init__(self, directory: Repository) -> None:
        """Bind to the directory table.

        Args:
            directory: The repository over the `org-directory` table.
        """
        self._directory = directory

    async def rename(self, org_id: OrgId, name: str) -> bool:
        """Set an org's display name, unless the org is being deleted.

        Args:
            org_id: The org.
            name: The new name.

        Returns:
            True when the name was written, False when there is no live org to rename.
        """
        live = Attr("pk").exists() & ~Attr("status").is_in(["deleting", "deleted"])
        try:
            await asyncio.to_thread(
                self._directory.set_attributes, {"pk": f"ORG#{org_id}", "sk": "ORG"}, {"name": name}, condition=live
            )
        except ConditionFailed:
            return False
        return True
