"""What a project is, the limits its org ingests under, and the day's usage counted against them."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    from app.domains.ingest.rows import RetentionDays

INGEST_SCOPE: Final = "ingest:write"
"""The one scope an ingest key carries: it may send telemetry to its project."""

INGEST_SCOPES: Final[frozenset[str]] = frozenset({INGEST_SCOPE})
"""Every scope an ingest key may carry."""

PROJECT_PAGE_SIZE: Final = 100
"""The most projects one list page holds."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Project:
    """One project in an org: the unit an ingest key and a DSN are issued for.

    Attributes:
        org_id: The owning org, which is the ingest tenant.
        project_id: The project's ULID.
        sentry_project_id: The numeric id its Sentry DSNs carry, unique across every org,
            because Sentry SDKs refuse a DSN whose project id is not a number.
        name: The name the org recognises it by.
        created_at: When it was created, ISO 8601.
        created_by: Who created it.
        daily_quota_bytes: The most bytes the project may ingest in one UTC day, or None to be
            bound only by its org's quota.
    """

    org_id: str
    project_id: str
    sentry_project_id: int
    name: str
    created_at: str
    created_by: str
    daily_quota_bytes: int | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class OrgLimits:
    """What an org may ingest, from its plan unless it has been given its own limits.

    Attributes:
        retention_days: The org's retention tier.
        daily_quota_bytes: The most bytes the whole org may ingest in one UTC day.
    """

    retention_days: RetentionDays
    daily_quota_bytes: int


@dataclass(frozen=True, slots=True, kw_only=True)
class DailyUsage:
    """Bytes ingested so far in one UTC day.

    Attributes:
        org_bytes: Across every project in the org.
        project_bytes: By the one project asked about.
    """

    org_bytes: int
    project_bytes: int
