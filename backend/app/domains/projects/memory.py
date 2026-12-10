"""In-memory implementations of the projects ports, for tests and local runs without DynamoDB."""

from __future__ import annotations

from collections import defaultdict
from typing import TYPE_CHECKING

from app.domains.projects.models import DailyUsage

if TYPE_CHECKING:
    from datetime import date

    from app.domains.projects.models import OrgLimits, Project


class InMemoryProjectStore:
    """Keeps projects and org limits in dictionaries."""

    def __init__(self) -> None:
        """Start with no projects, no org limits and the Sentry id sequence at zero."""
        self.projects: dict[tuple[str, str], Project] = {}
        self.limits: dict[str, OrgLimits] = {}
        self._sequence = 0

    async def create(self, project: Project) -> None:
        """Store a new project.

        Args:
            project: The project.
        """
        self.projects[project.org_id, project.project_id] = project

    async def get(self, org_id: str, project_id: str) -> Project | None:
        """Read one project of an org.

        Args:
            org_id: The org.
            project_id: The project.

        Returns:
            The project, or None.
        """
        return self.projects.get((org_id, project_id))

    async def list(self, org_id: str) -> list[Project]:
        """List an org's projects, oldest first.

        Args:
            org_id: The org.

        Returns:
            The projects.
        """
        return sorted(
            (project for (owner, _), project in self.projects.items() if owner == org_id),
            key=lambda project: project.project_id,
        )

    async def next_sentry_project_id(self) -> int:
        """Allocate the next numeric Sentry project id.

        Returns:
            The id.
        """
        self._sequence += 1
        return self._sequence

    async def org_limits(self, org_id: str) -> OrgLimits | None:
        """Read the limits an org has been given.

        Args:
            org_id: The org.

        Returns:
            The limits, or None.
        """
        return self.limits.get(org_id)


class InMemoryUsageLedger:
    """Counts bytes per org and per project per day in dictionaries."""

    def __init__(self) -> None:
        """Start with every counter at zero."""
        self.org_bytes: defaultdict[tuple[str, date], int] = defaultdict(int)
        self.project_bytes: defaultdict[tuple[str, str, date], int] = defaultdict(int)

    async def add(self, org_id: str, project_id: str, day: date, size: int) -> None:
        """Add bytes to the org's and the project's counters.

        Args:
            org_id: The org.
            project_id: The project.
            day: The UTC day.
            size: The bytes accepted.
        """
        self.org_bytes[org_id, day] += size
        self.project_bytes[org_id, project_id, day] += size

    async def usage(self, org_id: str, project_id: str, day: date) -> DailyUsage:
        """Read the org's and the project's counters.

        Args:
            org_id: The org.
            project_id: The project.
            day: The UTC day.

        Returns:
            The bytes counted so far.
        """
        return DailyUsage(
            org_bytes=self.org_bytes.get((org_id, day), 0),
            project_bytes=self.project_bytes.get((org_id, project_id, day), 0),
        )
