"""In-memory implementations of the query ports, the defaults until durable ones exist.

The caller resolver knows no tokens and the default engine refuses every query, so an
unconfigured deployment answers 401 or 503 rather than reading data it should not.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from app.domains.query.ports import EngineUnavailableError, UnknownExecutionError

if TYPE_CHECKING:
    from collections.abc import Mapping

    from app.domains.query.compiler import Caller, CompiledQuery, Dialect, QueryShape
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


class InMemoryCallerResolver:
    """Resolves tokens from a fixed table."""

    def __init__(self, callers: Mapping[str, Caller] | None = None) -> None:
        """Hold the token table.

        Args:
            callers: Tokens and the callers they act for, or None for none.
        """
        self._callers = dict(callers or {})

    async def resolve(self, token: str) -> Caller | None:
        """Look a token up.

        Args:
            token: The presented bearer token.

        Returns:
            The caller, or None when the token is unknown.
        """
        return self._callers.get(token)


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

    async def record(self, *, tenant_id: str, query_id: str, shape: QueryShape, bytes_scanned: int) -> None:
        """Record a finished query's scan, replacing any earlier value for it.

        Args:
            tenant_id: The owning tenant.
            query_id: The public query id.
            shape: The query shape.
            bytes_scanned: The bytes scanned.
        """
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
