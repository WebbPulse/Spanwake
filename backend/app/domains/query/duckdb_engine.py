"""A DuckDB query engine that reads the `ret=/tenant=/signal=/dt=/hour=` Parquet layout under a root.

The root is a local directory in tests and development, and an `s3://` URI once httpfs is
configured on Lambda. The engine reads only the files under the compiled query's own partition
prefixes, registers them as the relation the statement names, and binds the statement's
parameters. It runs the statement during `start`, so `poll` always finds a terminal state.
Bytes scanned is the compressed size of every row group in the files read, an upper bound on
what the statement touched. Page tokens are signed offsets from `PageTokenCodec`, bound to
the execution they page.
"""

from __future__ import annotations

import asyncio
import uuid
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

import duckdb

from app.domains.query.ports import (
    InvalidPageTokenError,
    QueryStatus,
    ResultPage,
    UnknownExecutionError,
)
from app.storage_schema import DUCKDB_TYPES, STORED_COLUMNS

if TYPE_CHECKING:
    from app.domains.query.compiler import CompiledQuery, Dialect
    from app.domains.query.page_tokens import PageTokenCodec
    from app.domains.query.ports import Cell

_STORED_SHAPE: Final = ", ".join(
    f'CAST(NULL AS {DUCKDB_TYPES[column.type]}) AS "{column.name}"' for column in STORED_COLUMNS
)
"""A null of every stored column, which gives the relation the full schema even when every file predates a column."""

_READ_PARQUET: Final = (
    f"SELECT {_STORED_SHAPE} WHERE false UNION ALL BY NAME "  # noqa: S608  # nosec B608
    "SELECT * FROM read_parquet(?, hive_partitioning = true, union_by_name = true, "
    "hive_types = {'ret': VARCHAR, 'tenant': VARCHAR, 'signal': VARCHAR, 'dt': VARCHAR, 'hour': VARCHAR})"
)
"""Reads a file list with every partition column kept as text, and a stored column a file lacks as null."""

_GLOB: Final = "SELECT file FROM glob(?)"
"""Expands one glob to the files that exist."""

_BYTES_IN_SCOPE: Final = "SELECT coalesce(sum(total_compressed_size), 0) FROM parquet_metadata(?)"
"""Sums the compressed size of every column chunk in a file list."""

FAILED_MESSAGE: Final = "The engine could not run the query."
"""The client-safe reason given for any engine failure."""


@dataclass(frozen=True, slots=True, kw_only=True)
class _Execution:
    """A finished execution and its rows."""

    status: QueryStatus
    rows: tuple[dict[str, Cell], ...] = ()


def _cell(value: object) -> Cell:
    """Narrow one DuckDB value to a result cell.

    Args:
        value: The value DuckDB returned.

    Returns:
        The value as a cell; maps become string maps and anything else unknown becomes text.
    """
    if value is None or isinstance(value, str | int | float | bool):
        return value
    if isinstance(value, dict):
        return {str(key): str(item) for key, item in value.items()}
    return str(value)


class DuckDBQueryEngine:
    """Runs compiled statements with an in-process DuckDB over a Parquet root."""

    def __init__(self, root: str, *, page_tokens: PageTokenCodec, threads: int | None = None) -> None:
        """Hold the root, the page token codec and connection settings.

        Args:
            root: The directory or URI the `ret=` partitions sit under, without a trailing slash.
            page_tokens: The codec that signs and checks page tokens.
            threads: DuckDB's thread count, or None for its default.
        """
        self._root = root.rstrip("/")
        self._page_tokens = page_tokens
        self._threads = threads
        self._executions: dict[str, _Execution] = {}

    @property
    def dialect(self) -> Dialect:
        """DuckDB's dialect."""
        return "duckdb"

    async def start(self, query: CompiledQuery) -> str:
        """Run a statement to completion and keep its rows.

        Args:
            query: The compiled statement.

        Returns:
            The execution id.
        """
        execution_id = uuid.uuid4().hex
        self._executions[execution_id] = await asyncio.to_thread(self._run, query)
        return execution_id

    async def poll(self, execution_id: str) -> QueryStatus:
        """Report an execution's final state.

        Args:
            execution_id: The id `start` returned.

        Returns:
            The status.
        """
        return self._execution(execution_id).status

    async def page(self, execution_id: str, *, token: str | None, size: int) -> ResultPage:
        """Read one page of rows, the token being the signed offset of the page's first row.

        Args:
            execution_id: The id `start` returned.
            token: The previous page's `next_token`, or None for the first page.
            size: The most rows to return.

        Returns:
            The page.

        Raises:
            InvalidCursor: When the token is not one this engine signed for this execution.
            InvalidPageTokenError: When the signed offset lies past the rows.
        """
        rows = self._execution(execution_id).rows
        offset = 0
        if token is not None:
            offset = self._page_tokens.decode(execution_id, token)
            if offset > len(rows):
                raise InvalidPageTokenError(token)
        end = offset + size
        next_token = self._page_tokens.encode(execution_id, end) if end < len(rows) else None
        return ResultPage(rows=rows[offset:end], next_token=next_token)

    def _execution(self, execution_id: str) -> _Execution:
        """Find an execution.

        Args:
            execution_id: The id `start` returned.

        Returns:
            The execution.

        Raises:
            UnknownExecutionError: When the id is unknown.
        """
        execution = self._executions.get(execution_id)
        if execution is None:
            raise UnknownExecutionError(execution_id)
        return execution

    def _run(self, query: CompiledQuery) -> _Execution:
        """Run a statement on a fresh connection.

        Args:
            query: The compiled statement.

        Returns:
            The finished execution, failed with a generic reason on any DuckDB error.
        """
        connection = duckdb.connect()
        try:
            if self._threads is not None:
                connection.execute("SET threads = ?", [self._threads])
            files = self._files(connection, query)
            if not files:
                return _Execution(status=QueryStatus(state="succeeded"))
            connection.register(query.signal, connection.sql(_READ_PARQUET, params=[files]))
            scanned = connection.execute(_BYTES_IN_SCOPE, [files]).fetchone()
            bytes_scanned = int(scanned[0]) if scanned is not None else 0
            cursor = connection.execute(query.sql, list(query.parameters))
            columns = [column[0] for column in cursor.description or ()]
            rows = tuple(
                {column: _cell(value) for column, value in zip(columns, row, strict=True)} for row in cursor.fetchall()
            )
        except duckdb.Error:
            return _Execution(status=QueryStatus(state="failed", error=FAILED_MESSAGE))
        finally:
            connection.close()
        return _Execution(status=QueryStatus(state="succeeded", bytes_scanned=bytes_scanned), rows=rows)

    def _files(self, connection: duckdb.DuckDBPyConnection, query: CompiledQuery) -> list[str]:
        """List the Parquet files under the query's partition prefixes, in every retention tier.

        Args:
            connection: The connection to glob with.
            query: The compiled statement.

        Returns:
            The files that exist, in partition order.
        """
        files: list[str] = []
        for prefix in query.partition_prefixes():
            matches = connection.execute(_GLOB, [f"{self._root}/ret=*/{prefix}/*.parquet"]).fetchall()
            files.extend(str(match[0]) for match in matches)
        return files
