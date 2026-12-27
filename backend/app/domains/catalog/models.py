"""The catalog domain's values: what kind of value a sighting names, the sighting and the stored entry."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final, Literal

CatalogKind = Literal["service", "environment", "operation"]
"""What a catalog value names: a `service.name`, a deployment environment, or a span name within a service."""

CATALOG_PAGE_SIZE: Final = 100
"""The most entries one catalog page holds by default."""

MAX_CATALOG_PAGE_SIZE: Final = 500
"""The most entries one catalog page may hold."""

MAX_VALUE_BYTES: Final = 128
"""The longest value, in UTF-8 bytes, the catalog keeps; a longer one is not a picker choice and is skipped."""


@dataclass(frozen=True, slots=True, kw_only=True)
class CatalogSighting:
    """One distinct value an ingest batch carried for one org.

    Attributes:
        org_id: The org, the ingest tenant the credential resolved to.
        kind: What the value names.
        value: The value itself.
        service: The service an operation belongs to; empty for services and environments.
        retention_days: The org's retention tier, how long the entry is kept after it was last seen.
    """

    org_id: str
    kind: CatalogKind
    value: str
    service: str
    retention_days: int


@dataclass(frozen=True, slots=True, kw_only=True)
class CatalogEntry:
    """One distinct value an org's telemetry carried, as stored.

    Attributes:
        kind: What the value names.
        value: The value.
        service: The service an operation belongs to; empty for services and environments.
        last_seen_unix_nano: When ingest last recorded it, accurate to the hour.
    """

    kind: CatalogKind
    value: str
    service: str
    last_seen_unix_nano: int
