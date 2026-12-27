"""Reading the catalog's distinct values out of ingested rows.

A service and an environment come from every log and span row; an operation is a span's name,
scoped to its service. Empty values and values longer than `MAX_VALUE_BYTES` are skipped. The
tenant is always the row's, which ingest took from the credential, never from the payload.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from app.domains.catalog.models import MAX_VALUE_BYTES, CatalogKind, CatalogSighting
from app.domains.ingest.rows import SpanRow

if TYPE_CHECKING:
    from collections.abc import Iterable

    from app.domains.ingest.rows import LogRow


def _fits(value: str) -> bool:
    """Say whether a value belongs in the catalog.

    Args:
        value: The value.

    Returns:
        True when it is non-empty and at most `MAX_VALUE_BYTES` long in UTF-8.
    """
    return bool(value) and len(value.encode()) <= MAX_VALUE_BYTES


def _sighting(row: LogRow | SpanRow, kind: CatalogKind, value: str, service: str = "") -> CatalogSighting:
    """Build a sighting of one value on one row.

    Args:
        row: The row.
        kind: What the value names.
        value: The value.
        service: The owning service, for an operation.

    Returns:
        The sighting, under the row's tenant and retention.
    """
    return CatalogSighting(
        org_id=row.tenant_id, kind=kind, value=value, service=service, retention_days=row.retention_days
    )


def sightings(rows: Iterable[LogRow | SpanRow]) -> set[CatalogSighting]:
    """Collect the distinct catalog values a batch of rows carries.

    Args:
        rows: Log or span rows, in any mix.

    Returns:
        One sighting per distinct org, kind, service and value.
    """
    found: set[CatalogSighting] = set()
    for row in rows:
        if _fits(row.service):
            found.add(_sighting(row, "service", row.service))
        if _fits(row.environment):
            found.add(_sighting(row, "environment", row.environment))
        if isinstance(row, SpanRow) and _fits(row.name) and _fits(row.service):
            found.add(_sighting(row, "operation", row.name, row.service))
    return found
