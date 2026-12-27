"""The boundary the error group domain depends on: where groups and their hourly counts live."""

from __future__ import annotations

from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from collections.abc import Sequence

    from webbpulse.pagination import PageResult

    from app.domains.error_groups.models import ErrorGroup, GroupState, GroupUpdate, HourlyCount


class ErrorGroupStore(Protocol):
    """Keeps every org's error groups, each scoped to its org."""

    async def record(self, updates: Sequence[GroupUpdate]) -> None:
        """Apply one ingest batch's group updates, reopening any resolved group that recurred.

        Args:
            updates: One update per group.
        """
        ...

    async def get(self, org_id: str, group_id: str) -> ErrorGroup | None:
        """Read one of an org's groups.

        Args:
            org_id: The org.
            group_id: The group.

        Returns:
            The group, or None when the org has no such group.
        """
        ...

    async def list(
        self,
        org_id: str,
        *,
        project_id: str | None = None,
        state: GroupState | None = None,
        cursor: str | None = None,
        limit: int,
    ) -> PageResult[ErrorGroup, str]:
        """Read one page of an org's groups.

        Args:
            org_id: The org.
            project_id: Only this project's groups, or None for every project.
            state: Only groups in this state, or None for every state.
            cursor: The `next_cursor` of the page before, or None for the first page.
            limit: The most groups the page reads before filtering.

        Returns:
            The page and the cursor for the next, None at the end.
        """
        ...

    async def set_state(self, org_id: str, group_id: str, state: GroupState) -> ErrorGroup | None:
        """Move one of an org's groups to a triage state.

        Args:
            org_id: The org.
            group_id: The group.
            state: The new state.

        Returns:
            The group as updated, or None when the org has no such group.
        """
        ...

    async def hourly(self, org_id: str, group_id: str, *, since_hour: str) -> list[HourlyCount]:
        """Read a group's hourly counts from an hour onwards.

        Args:
            org_id: The org.
            group_id: The group.
            since_hour: The first hour, `YYYY-MM-DDTHH`.

        Returns:
            The hours that had occurrences, oldest first.
        """
        ...
