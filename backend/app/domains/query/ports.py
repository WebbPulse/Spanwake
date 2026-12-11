"""The boundaries the query domain depends on: who is calling, where queries run, and what they cost.

`CallerResolver` turns a bearer token into the tenant every query is pinned to. `QueryEngine`
runs compiled statements with an async start, poll and page shape, so slow engines such as
Athena fit the same API as DuckDB. `QueryRegistry` remembers which tenant owns each query so
one tenant can never poll or page another's. `ScanMeter` records the bytes each query scanned
for metering and abuse limits.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal, Protocol

if TYPE_CHECKING:
    from app.domains.query.compiler import Caller, CompiledQuery, Dialect, QueryShape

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


class CallerResolver(Protocol):
    """Resolves a bearer token to the tenant it acts for."""

    async def resolve(self, token: str) -> Caller | None:
        """Look a token up.

        Args:
            token: The presented bearer token.

        Returns:
            The caller, or None when the token is unknown.
        """
        ...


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

    async def record(self, *, tenant_id: str, query_id: str, shape: QueryShape, bytes_scanned: int) -> None:
        """Record a finished query's scan; recording the same query again replaces its value.

        Args:
            tenant_id: The owning tenant.
            query_id: The public query id.
            shape: The query shape.
            bytes_scanned: The bytes the engine read or billed.
        """
        ...
