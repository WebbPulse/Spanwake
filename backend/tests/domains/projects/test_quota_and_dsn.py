"""The daily quota decision and the DSN an SDK is configured with."""

from __future__ import annotations

from datetime import UTC, datetime

from app.domains.billing.catalogue import quotas_for
from app.domains.projects.dsn import dsn_template, otlp_endpoint, render_dsn
from app.domains.projects.models import DailyUsage, OrgLimits, Project
from app.domains.projects.quota import default_limits, over_quota, seconds_until_next_day

NOW = datetime(2026, 12, 9, 23, 0, tzinfo=UTC)
LIMITS = OrgLimits(retention_days=30, daily_quota_bytes=1_000)


def _project(daily_quota_bytes: int | None = None) -> Project:
    """Build a project.

    Args:
        daily_quota_bytes: Its own quota.

    Returns:
        The project.
    """
    return Project(
        org_id="01ORG",
        project_id="01PROJECT",
        sentry_project_id=7,
        name="checkout",
        created_at="2026-12-09T00:00:00Z",
        created_by="user-1",
        daily_quota_bytes=daily_quota_bytes,
    )


def test_render_dsn_matches_the_sentry_shape() -> None:
    """A DSN is `https://<public_key>@<host>/<numeric project id>`."""
    dsn = render_dsn(public_key="0123456789abcdef0123456789abcdef", host="ingest.spanwake.dev", sentry_project_id=42)

    assert dsn == "https://0123456789abcdef0123456789abcdef@ingest.spanwake.dev/42"


def test_dsn_template_and_otlp_endpoint_use_the_configured_host() -> None:
    """The staging host appears in both addresses."""
    assert dsn_template(host="ingest.staging.spanwake.dev", sentry_project_id=3) == (
        "https://{public_key}@ingest.staging.spanwake.dev/3"
    )
    assert otlp_endpoint("ingest.staging.spanwake.dev") == "https://ingest.staging.spanwake.dev"


def test_default_limits_give_a_fifth_of_the_monthly_included_ingest_per_day() -> None:
    """Without its own limits an org is on 30 days and a fifth of the month's ingest per day."""
    limits = default_limits()

    assert limits.retention_days == 30
    assert limits.daily_quota_bytes == quotas_for(30).included_ingest_bytes // 5


def test_quota_resets_at_the_next_utc_midnight() -> None:
    """At 23:00 UTC the quota resets in an hour, and never in less than a second."""
    assert seconds_until_next_day(NOW) == 3_600
    assert seconds_until_next_day(datetime(2026, 12, 9, 23, 59, 59, 999_999, tzinfo=UTC)) == 1


def test_under_both_quotas_allows_ingest() -> None:
    """One byte under the org's quota is still allowed."""
    usage = DailyUsage(org_bytes=999, project_bytes=999)

    assert over_quota(project=_project(1_000), limits=LIMITS, usage=usage, now=NOW) is None


def test_reaching_the_org_quota_names_the_organization() -> None:
    """Once the org has used its quota, every project is refused until midnight."""
    usage = DailyUsage(org_bytes=1_000, project_bytes=0)

    limit = over_quota(project=_project(), limits=LIMITS, usage=usage, now=NOW)

    assert limit is not None
    assert (limit.scope, limit.reason, limit.retry_after_seconds) == ("organization", "quota_exceeded", 3_600)


def test_reaching_a_project_quota_names_the_project() -> None:
    """A project with its own quota is refused once it has used it, while the org has room."""
    usage = DailyUsage(org_bytes=500, project_bytes=500)

    limit = over_quota(project=_project(500), limits=LIMITS, usage=usage, now=NOW)

    assert limit is not None
    assert limit.scope == "project"
