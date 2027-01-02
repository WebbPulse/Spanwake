"""The boundary the error group domain depends on: where groups and their hourly counts live."""

from __future__ import annotations

from typing import TYPE_CHECKING, Protocol

from app.domains.error_groups.models import NO_FILTERS

if TYPE_CHECKING:
    from collections.abc import Sequence

    from webbpulse.listing import ListTotal
    from webbpulse.pagination import PageResult

    from app.domains.error_groups.models import (
        ErrorGroup,
        GroupFilters,
        GroupSort,
        GroupState,
        GroupTallies,
        GroupUpdate,
        HourlyCount,
        SortOrder,
    )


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

    async def tallies(self, org_id: str, group_id: str) -> GroupTallies:
        """Read how often one of an org's groups was seen in each release and environment.

        Args:
            org_id: The org.
            group_id: The group.

        Returns:
            The counts, empty when the org has no such group or none were kept.
        """
        ...

    async def list(  # noqa: PLR0913
        self,
        org_id: str,
        *,
        filters: GroupFilters = NO_FILTERS,
        sort: GroupSort = "last_seen",
        order: SortOrder = "desc",
        cursor: str | None = None,
        limit: int,
    ) -> PageResult[ErrorGroup, str]:
        """Read one page of an org's groups, sorted and filtered.

        Args:
            org_id: The org.
            filters: Which groups the list holds.
            sort: What the list is ordered by.
            order: Which end of the order comes first.
            cursor: The `next_cursor` of the page before, or None for the first page.
            limit: The most groups the page holds.

        Returns:
            The page and the cursor for the next, None at the end.
        """
        ...

    async def count(self, org_id: str, *, filters: GroupFilters = NO_FILTERS) -> ListTotal:
        """Count the groups a list with these filters holds.

        Args:
            org_id: The org.
            filters: Which groups the list holds.

        Returns:
            The count, flagged when it is only a lower bound.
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
