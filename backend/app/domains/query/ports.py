"""The boundaries the query domain depends on: where queries run, who owns them, and what they cost.

`QueryEngine` runs compiled statements with an async start, poll and page shape, so slow engines such as
Athena fit the same API as DuckDB. `QueryRegistry` remembers which tenant owns each query so
one tenant can never poll or page another's. `ScanMeter` records the bytes each query scanned
for metering and abuse limits.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal, Protocol

if TYPE_CHECKING:
    from datetime import datetime

    from app.domains.query.compiler import CompiledQuery, Dialect, QueryShape

QueryState = Literal["queued", "running", "succeeded", "failed", "cancelled"]
"""Where a query is in its life."""

TERMINAL_STATES: frozenset[QueryState] = frozenset({"succeeded", "failed", "cancelled"})
"""The states a query never leaves."""

Cell = str | int | float | bool | dict[str, str] | None
"""One value in a result row: a scalar, or a string map for attribute and resource columns."""


class EngineUnavailableError(Exception):
    """The engine cannot run queries in this deployment, or right now."""


class UnknownExecutionError(LookupError):
    """The engine has no execution with that id."""


class InvalidPageTokenError(ValueError):
    """A page token the engine did not issue."""


@dataclass(frozen=True, slots=True, kw_only=True)
class QueryStatus:
    """An execution's state and what it has cost so far.

    Attributes:
        state: Where the execution is.
        bytes_scanned: The bytes the engine read or billed for it.
        error: A client-safe reason when it failed, otherwise None.
    """

    state: QueryState
    bytes_scanned: int = 0
    error: str | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class ResultPage:
    """One page of an execution's rows.

    Attributes:
        rows: The rows, each mapping a column name to its value.
        next_token: The token for the next page, or None on the last page.
    """

    rows: tuple[dict[str, Cell], ...]
    next_token: str | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class QueryRecord:
    """Which tenant owns a query and where its execution lives.

    Attributes:
        query_id: The public id the API hands the client.
        tenant_id: The owning tenant.
        shape: The query shape, which picks the result model.
        execution_id: The engine's own id for the execution.
    """

    query_id: str
    tenant_id: str
    shape: QueryShape
    execution_id: str


@dataclass(frozen=True, slots=True, kw_only=True)
class OutstandingScan:
    """A started query whose scan is not counted yet.

    Attributes:
        query_id: The public query id.
        execution_id: The engine's own id for the execution.
        shape: The query shape.
        started_at: When the query started.
    """

    query_id: str
    execution_id: str
    shape: QueryShape
    started_at: datetime


@dataclass(frozen=True, slots=True, kw_only=True)
class OutstandingPage:
    """One bounded read of a tenant's outstanding scans.

    Attributes:
        scans: The scans ready to be settled; may be empty while more follow.
        after: Where the next read starts, or None when nothing follows.
    """

    scans: tuple[OutstandingScan, ...]
    after: str | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class WaitingTenant:
    """A tenant that may have scans not counted yet.

    Attributes:
        tenant_id: The tenant.
        last_query_id: The last query it was seen to start, which tells a later start apart.
    """

    tenant_id: str
    last_query_id: str


class QueryEngine(Protocol):
    """Runs compiled statements asynchronously."""

    @property
    def dialect(self) -> Dialect:
        """The SQL dialect this engine expects statements in."""
        ...

    async def start(self, query: CompiledQuery) -> str:
        """Start a statement.

        Args:
            query: The compiled statement, in this engine's dialect.

        Returns:
            The engine's execution id.

        Raises:
            EngineUnavailableError: When the engine cannot take queries.
            QueryRejectedError: When a value is longer than the engine accepts.
        """
        ...

    async def poll(self, execution_id: str) -> QueryStatus:
        """Report an execution's state.

        Args:
            execution_id: The id `start` returned.

        Returns:
            The current status.

        Raises:
            UnknownExecutionError: When the id is unknown.
            EngineUnavailableError: When the engine cannot answer right now.
        """
        ...

    async def page(self, execution_id: str, *, token: str | None, size: int) -> ResultPage:
        """Read one page of a succeeded execution's rows.

        Args:
            execution_id: The id `start` returned.
            token: The previous page's `next_token`, or None for the first page.
            size: The most rows to return.

        Returns:
            The page.

        Raises:
            UnknownExecutionError: When the id is unknown.
            EngineUnavailableError: When the engine cannot answer right now.
            InvalidCursor: When the token is not signed, or was signed for another execution.
            InvalidPageTokenError: When a signed token points outside this execution's rows.
        """
        ...


class QueryRegistry(Protocol):
    """Remembers who owns each query."""

    async def register(self, record: QueryRecord) -> None:
        """Store a new query.

        Args:
            record: The query and its owner.
        """
        ...

    async def get(self, query_id: str) -> QueryRecord | None:
        """Look a query up.

        Args:
            query_id: The public query id.

        Returns:
            The record, or None when unknown.
        """
        ...


class ScanMeter(Protocol):
    """Records the bytes each query scanned, per tenant."""

    async def expect(self, record: QueryRecord) -> None:
        """Note a started query, so its scan can be counted even if nobody reads its status.

        Args:
            record: The query and its owner.
        """
        ...

    async def outstanding(self, tenant_id: str, *, after: str | None = None) -> OutstandingPage:
        """List some of one tenant's expected scans that were started a while ago and never counted.

        Args:
            tenant_id: The tenant; no other tenant's queries are ever listed.
            after: The previous page's `after`, or None for the first page.

        Returns:
            One bounded page of the scans.
        """
        ...

    async def forget(self, *, tenant_id: str, query_id: str) -> None:
        """Stop expecting a scan the engine can no longer report.

        Args:
            tenant_id: The owning tenant.
            query_id: The public query id.
        """
        ...

    async def record(
        self,
        *,
        tenant_id: str,
        query_id: str,
        shape: QueryShape,
        bytes_scanned: int,
        started_at: datetime | None = None,
    ) -> None:
        """Record a finished query's scan; recording the same query again counts nothing more.

        Args:
            tenant_id: The owning tenant.
            query_id: The public query id.
            shape: The query shape.
            bytes_scanned: The bytes the engine read or billed.
            started_at: When the query started, to count a late scan in the month it ran; the
                current month when None.
        """
        ...


class ScanBacklog(ScanMeter, Protocol):
    """A scan meter that also knows which tenants have scans left to count."""

    async def waiting(self) -> tuple[WaitingTenant, ...]:
        """List every tenant that may have scans not counted yet.

        Returns:
            The tenants.
        """
        ...

    async def clear(self, tenant: WaitingTenant) -> bool:
        """Stop listing a tenant, unless it has a scan left to count or started another query.

        Args:
            tenant: The tenant, as `waiting` listed it.

        Returns:
            Whether it is no longer listed.
        """
        ...
