"""Fixtures for the catalog domain: row builders, a fake clock and a store over mocked DynamoDB."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING, Final

import pytest

from app.db import repository
from app.domains.catalog.store import DynamoCatalogStore
from app.domains.ingest.rows import LogRow, SpanRow, partition_key
from app.settings import get_settings

if TYPE_CHECKING:
    from mypy_boto3_dynamodb.service_resource import Table

NOW: Final = datetime(2026, 12, 27, 10, 15, tzinfo=UTC)
"""The moment the fixtures' rows arrive."""

NANOS: Final = int(NOW.timestamp()) * 1_000_000_000
"""`NOW` in Unix nanoseconds."""

HOUR: Final = 3_600 * 1_000_000_000
"""One hour in nanoseconds."""

ORG_ID: Final = "01JF00000000000000000000AA"
"""The org the fixtures ingest for."""

OTHER_ORG_ID: Final = "01JF00000000000000000000BB"
"""Another org."""

PROJECT_ID: Final = "01JF0000000000000000000P01"
"""The project the fixtures ingest for."""


class FakeClock:
    """A clock tests move by hand.

    Attributes:
        now: The current time in Unix nanoseconds.
    """

    def __init__(self, now: int = NANOS) -> None:
        """Start the clock.

        Args:
            now: The starting time in Unix nanoseconds.
        """
        self.now = now

    def __call__(self) -> int:
        """Read the clock.

        Returns:
            The current time in Unix nanoseconds.
        """
        return self.now


def span(
    service: str = "checkout", environment: str = "production", name: str = "GET /cart", *, tenant_id: str = ORG_ID
) -> SpanRow:
    """Build a span row.

    Args:
        service: The resource's service.
        environment: The deployment environment.
        name: The operation name.
        tenant_id: The owning tenant.

    Returns:
        The row.
    """
    return SpanRow(
        tenant_id=tenant_id,
        project_id=PROJECT_ID,
        retention_days=30,
        partition=partition_key(retention_days=30, tenant_id=tenant_id, signal="spans", timestamp_unix_nano=NANOS),
        timestamp_unix_nano=NANOS,
        end_timestamp_unix_nano=NANOS + 1_000,
        duration_ns=1_000,
        service=service,
        environment=environment,
        trace_id="0af7651916cd43dd8448eb211c80319c",
        span_id="b7ad6b7169203331",
        parent_span_id="",
        trace_state="",
        name=name,
        kind="server",
        status="ok",
        status_message="",
        scope_name="",
        scope_version="",
        attributes={},
        resource={},
        events=(),
        links=(),
    )


def log(service: str = "checkout", environment: str = "production", *, tenant_id: str = ORG_ID) -> LogRow:
    """Build a log row.

    Args:
        service: The resource's service.
        environment: The deployment environment.
        tenant_id: The owning tenant.

    Returns:
        The row.
    """
    return LogRow(
        tenant_id=tenant_id,
        project_id=PROJECT_ID,
        retention_days=90,
        partition=partition_key(retention_days=90, tenant_id=tenant_id, signal="logs", timestamp_unix_nano=NANOS),
        timestamp_unix_nano=NANOS,
        observed_timestamp_unix_nano=NANOS,
        service=service,
        environment=environment,
        severity_number=9,
        severity_text="INFO",
        body="hello",
        trace_id="",
        span_id="",
        scope_name="",
        scope_version="",
        attributes={},
        resource={},
    )


@pytest.fixture
def catalog_store(table: Table) -> DynamoCatalogStore:
    """Provide the catalog store over the mocked main table.

    Args:
        table: The mocked main table.

    Returns:
        The store.
    """
    del table
    return DynamoCatalogStore(repository(get_settings()))
