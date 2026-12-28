"""In-memory implementations of the query ports, and the engine of a deployment with no telemetry store.

The unconfigured engine refuses every query, so such a deployment answers 503.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from app.domains.query.ports import EngineUnavailableError, OutstandingPage, OutstandingScan, UnknownExecutionError

if TYPE_CHECKING:
    from app.domains.query.compiler import CompiledQuery, Dialect, QueryShape
    from app.domains.query.ports import QueryRecord, QueryStatus, ResultPage


@dataclass(frozen=True, slots=True, kw_only=True)
class MeteredScan:
    """One query's recorded scan.

    Attributes:
        tenant_id: The owning tenant.
        shape: The query shape.
        bytes_scanned: The bytes scanned.
    """

    tenant_id: str
    shape: QueryShape
    bytes_scanned: int


class InMemoryQueryRegistry:
    """Holds query ownership in a dict."""

    def __init__(self) -> None:
        """Start empty."""
        self._records: dict[str, QueryRecord] = {}

    async def register(self, record: QueryRecord) -> None:
        """Store a new query.

        Args:
            record: The query and its owner.
        """
        self._records[record.query_id] = record

    async def get(self, query_id: str) -> QueryRecord | None:
        """Look a query up.

        Args:
            query_id: The public query id.

        Returns:
            The record, or None when unknown.
        """
        return self._records.get(query_id)


class InMemoryScanMeter:
    """Holds each query's scanned bytes in a dict, with per-tenant totals."""

    def __init__(self) -> None:
        """Start empty."""
        self.scans: dict[str, MeteredScan] = {}
        self.pending: dict[tuple[str, str], OutstandingScan] = {}

    async def expect(self, record: QueryRecord) -> None:
        """Note a started query until its scan is recorded.

        Args:
            record: The query and its owner.
        """
        self.pending[record.tenant_id, record.query_id] = OutstandingScan(
            query_id=record.query_id,
            execution_id=record.execution_id,
            shape=record.shape,
            started_at=datetime.now(UTC),
        )

    async def outstanding(self, tenant_id: str, *, after: str | None = None) -> OutstandingPage:
        """List every scan of one tenant not recorded yet, however recently it started.

        Args:
            tenant_id: The tenant.
            after: Unused; one page holds every scan.

        Returns:
            The only page.
        """
        _ = after
        return OutstandingPage(scans=tuple(scan for (owner, _), scan in self.pending.items() if owner == tenant_id))

    async def forget(self, *, tenant_id: str, query_id: str) -> None:
        """Stop expecting a scan.

        Args:
            tenant_id: The owning tenant.
            query_id: The public query id.
        """
        self.pending.pop((tenant_id, query_id), None)

    async def record(
        self,
        *,
        tenant_id: str,
        query_id: str,
        shape: QueryShape,
        bytes_scanned: int,
        started_at: datetime | None = None,
    ) -> None:
        """Record a finished query's scan, replacing any earlier value for it.

        Args:
            tenant_id: The owning tenant.
            query_id: The public query id.
            shape: The query shape.
            bytes_scanned: The bytes scanned.
            started_at: Unused; the totals here are not split by month.
        """
        _ = started_at
        self.pending.pop((tenant_id, query_id), None)
        self.scans[query_id] = MeteredScan(tenant_id=tenant_id, shape=shape, bytes_scanned=bytes_scanned)

    def total(self, tenant_id: str) -> int:
        """Sum one tenant's scanned bytes.

        Args:
            tenant_id: The tenant.

        Returns:
            The bytes scanned across all its recorded queries.
        """
        return sum(scan.bytes_scanned for scan in self.scans.values() if scan.tenant_id == tenant_id)


class UnconfiguredQueryEngine:
    """An engine for deployments with no telemetry store yet: it refuses every query."""

    @property
    def dialect(self) -> Dialect:
        """The dialect statements are compiled in before being refused."""
        return "duckdb"

    async def start(self, query: CompiledQuery) -> str:
        """Refuse the statement.

        Args:
            query: The compiled statement.

        Raises:
            EngineUnavailableError: Always.
        """
        _ = query
        msg = "No query engine is configured for this deployment."
        raise EngineUnavailableError(msg)

    async def poll(self, execution_id: str) -> QueryStatus:
        """Refuse the lookup, since no execution was ever started.

        Args:
            execution_id: The execution id.

        Raises:
            UnknownExecutionError: Always.
        """
        raise UnknownExecutionError(execution_id)

    async def page(self, execution_id: str, *, token: str | None, size: int) -> ResultPage:
        """Refuse the read, since no execution was ever started.

        Args:
            execution_id: The execution id.
            token: The page token, unused.
            size: The page size, unused.

        Raises:
            UnknownExecutionError: Always.
        """
        _ = (token, size)
        raise UnknownExecutionError(execution_id)
