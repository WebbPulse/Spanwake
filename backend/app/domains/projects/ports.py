"""The boundaries the projects domain depends on: where projects, org limits and usage live."""

from __future__ import annotations

from typing import TYPE_CHECKING, Protocol

from app.domains.projects.models import PROJECT_PAGE_SIZE

if TYPE_CHECKING:
    from datetime import date

    from webbpulse.pagination import PageResult

    from app.domains.projects.models import DailyUsage, OrgLimits, Project


class ProjectStore(Protocol):
    """Keeps each org's projects and hands out their numeric Sentry ids."""

    async def create(self, project: Project) -> None:
        """Store a new project.

        Args:
            project: The project, its ids already allocated.
        """
        ...

    async def get(self, org_id: str, project_id: str) -> Project | None:
        """Read one project of an org.

        Args:
            org_id: The org.
            project_id: The project.

        Returns:
            The project, or None when the org has no such project.
        """
        ...

    async def list(
        self, org_id: str, *, cursor: str | None = None, limit: int = PROJECT_PAGE_SIZE
    ) -> PageResult[Project, str]:
        """Read one page of an org's projects, oldest first.

        Args:
            org_id: The org.
            cursor: The `next_cursor` of the page before, or None for the first page.
            limit: The most projects the page holds.

        Returns:
            The page's projects and the cursor for the next page, None at the end.

        Raises:
            InvalidStartKey: When `cursor` was not issued for this org's project list.
        """
        ...

    async def next_sentry_project_id(self) -> int:
        """Allocate the next numeric Sentry project id, never handed out before.

        Returns:
            The id, a positive integer.
        """
        ...

    async def org_limits(self, org_id: str) -> OrgLimits | None:
        """Read the limits an org has been given in place of its plan's.

        Args:
            org_id: The org.

        Returns:
            The limits, or None when the org ingests under its plan's defaults.
        """
        ...


class UsageLedger(Protocol):
    """Counts the bytes each org and project ingests per UTC day."""

    async def add(self, org_id: str, project_id: str, day: date, size: int) -> None:
        """Add ingested bytes to the org's and the project's counters for a day.

        Args:
            org_id: The org.
            project_id: The project.
            day: The UTC day.
            size: The bytes accepted.
        """
        ...

    async def usage(self, org_id: str, project_id: str, day: date) -> DailyUsage:
        """Read the org's and the project's counters for a day.

        Args:
            org_id: The org.
            project_id: The project.
            day: The UTC day.

        Returns:
            The bytes counted so far, zero when nothing has been.
        """
        ...
