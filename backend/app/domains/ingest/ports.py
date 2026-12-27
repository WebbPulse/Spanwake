"""The two boundaries ingest depends on: resolving a key to a tenant, and accepting rows.

OBS-9 implements `KeyResolver` over DynamoDB and OBS-7 implements `RecordSink` over
Firehose. Until then the in-memory fakes in `app.domains.ingest.memory` stand in.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal, Protocol

if TYPE_CHECKING:
    from collections.abc import Sequence

    from app.domains.ingest.rows import LogRow, RetentionDays, SpanRow

RateLimitScope = Literal["organization", "project", "key"]
"""What a rate limit applies to: the whole tenant, one project, or one key."""

RateLimitReason = Literal["quota_exceeded", "rate_limited"]
"""Why a request is being turned away."""


@dataclass(frozen=True, slots=True, kw_only=True)
class RateLimit:
    """A refusal to accept more data until a delay has passed.

    Attributes:
        retry_after_seconds: How long the sender should wait before sending again.
        scope: Whether the tenant's quota, a project's quota or a single key's burst limit was hit.
        reason: Why the request is refused.
    """

    retry_after_seconds: int
    scope: RateLimitScope
    reason: RateLimitReason


@dataclass(frozen=True, slots=True, kw_only=True)
class Tenancy:
    """Who an ingest key belongs to, and whether it may send right now.

    Attributes:
        tenant_id: The owning tenant.
        project_id: The project the key was issued for.
        retention_days: The tenant's retention tier, which leads the partition key.
        rate_limit: Set when the tenant or key is over its limit, None otherwise.
        sentry_project_id: The numeric project id the key's Sentry DSN carries, or None
            when the key is not a DSN key.
    """

    tenant_id: str
    project_id: str
    retention_days: RetentionDays
    rate_limit: RateLimit | None = None
    sentry_project_id: int | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class ClientOutcome:
    """A count of items a Sentry SDK dropped before sending, from one client report.

    Attributes:
        tenant_id: The reporting tenant.
        project_id: The reporting project.
        timestamp_unix_nano: When the client reported it, or when it arrived.
        reason: Why the client dropped them, such as `queue_overflow` or `sample_rate`.
        category: What was dropped, such as `error` or `transaction`.
        quantity: How many were dropped.
    """

    tenant_id: str
    project_id: str
    timestamp_unix_nano: int
    reason: str
    category: str
    quantity: int


class SinkUnavailableError(Exception):
    """The sink could not accept rows after its own retries; the sender should retry later."""


class KeyResolver(Protocol):
    """Maps an ingest key to the tenancy it was issued for."""

    async def resolve(self, key: str) -> Tenancy | None:
        """Look up an ingest key.

        Args:
            key: The key exactly as the sender presented it.

        Returns:
            The key's tenancy, or None when the key is unknown or revoked.
        """
        ...


class RecordSink(Protocol):
    """Accepts normalised rows for durable storage."""

    async def write_logs(self, rows: Sequence[LogRow]) -> None:
        """Accept a batch of log rows.

        Args:
            rows: The rows, each carrying its own partition key.

        Raises:
            SinkUnavailableError: When the rows could not be accepted.
        """
        ...

    async def write_spans(self, rows: Sequence[SpanRow]) -> None:
        """Accept a batch of span rows.

        Args:
            rows: The rows, each carrying its own partition key.

        Raises:
            SinkUnavailableError: When the rows could not be accepted.
        """
        ...

    async def record_outcomes(self, outcomes: Sequence[ClientOutcome]) -> None:
        """Count items clients report having dropped.

        Args:
            outcomes: The counts, one per reason and category.

        Raises:
            SinkUnavailableError: When the counts could not be accepted.
        """
        ...
