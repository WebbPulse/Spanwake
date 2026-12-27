"""The Athena query engine: compiled statements over the Glue `logs` and `spans` tables.

Statements compile in the `athena` dialect against tables with partition projection over `ret`,
`tenant`, `signal`, `dt` and `hour`. Every value a client can influence travels as an execution
parameter, which Athena parses as a SQL literal, so text is quoted here and its quotes doubled.
The workgroup enforces the results location, its encryption and the scan limit.

Athena's own page token is kept server side: the client gets a random token bound to the
execution. The first results page opens with a header row, which is dropped.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Final, Literal, NotRequired, Protocol, TypedDict

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError
from pydantic import TypeAdapter
from webbpulse.logging import get_logger

from app.domains.query.compiler import MAP_COLUMNS, QueryRejectedError
from app.domains.query.ports import (
    EngineUnavailableError,
    InvalidPageTokenError,
    QueryStatus,
    ResultPage,
    UnknownExecutionError,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from app.domains.query.compiler import CompiledQuery, Dialect, Parameter
    from app.domains.query.ports import Cell, QueryState

MAX_PARAMETER_LENGTH: Final = 1_024
"""The Athena limit on one execution parameter, quotes included."""

MAX_RESULTS: Final = 1_000
"""The most rows one GetQueryResults call returns, the header row included."""

FAILED_MESSAGE: Final = "The engine could not run the query."
"""The client-safe reason given for a failed execution."""

CANCELLED_MESSAGE: Final = "The query was stopped before it finished. Try a narrower time range or more filters."
"""The client-safe reason given for a cancelled execution, which is usually the scan limit."""

INVALID_REQUEST: Final = "InvalidRequestException"
"""The error code Athena gives for an execution id or page token it does not know."""

_INTEGER_TYPES: Final = frozenset({"tinyint", "smallint", "integer", "int", "bigint"})
"""The Athena result types read as integers."""

_FLOAT_TYPES: Final = frozenset({"float", "real", "double", "decimal"})
"""The Athena result types read as floats."""

_STRING_MAP: Final[TypeAdapter[dict[str, str | None]]] = TypeAdapter(dict[str, str | None])
"""Reads a string map rendered as JSON."""

logger: Final = get_logger(__name__)
"""This module's logger."""

AthenaState = Literal["QUEUED", "RUNNING", "SUCCEEDED", "FAILED", "CANCELLED"]
"""An execution's state, as Athena names it."""

_STATES: Final[dict[AthenaState, QueryState]] = {
    "QUEUED": "queued",
    "RUNNING": "running",
    "SUCCEEDED": "succeeded",
    "FAILED": "failed",
    "CANCELLED": "cancelled",
}
"""Each Athena state and the query state it maps to."""

_ERRORS: Final[dict[QueryState, str]] = {"failed": FAILED_MESSAGE, "cancelled": CANCELLED_MESSAGE}
"""The client-safe reason for each unsuccessful end."""


class ExecutionContext(TypedDict):
    """Where a statement's unqualified table names resolve."""

    Database: str


class StartedExecution(TypedDict):
    """The parts of a StartQueryExecution response this engine reads."""

    QueryExecutionId: str


class ExecutionStatus(TypedDict):
    """An execution's status."""

    State: AthenaState


class ExecutionStatistics(TypedDict):
    """An execution's cost."""

    DataScannedInBytes: NotRequired[int]


class Execution(TypedDict):
    """One execution."""

    Status: ExecutionStatus
    Statistics: NotRequired[ExecutionStatistics]


class ExecutionResponse(TypedDict):
    """The parts of a GetQueryExecution response this engine reads."""

    QueryExecution: Execution


class Datum(TypedDict):
    """One result cell, with no value when it is null."""

    VarCharValue: NotRequired[str]


class Row(TypedDict):
    """One result row."""

    Data: list[Datum]


class Column(TypedDict):
    """One result column."""

    Name: str
    Type: str


class ResultMetadata(TypedDict):
    """The result columns, in row order."""

    ColumnInfo: list[Column]


class ResultSet(TypedDict):
    """One page of rows and their columns."""

    Rows: list[Row]
    ResultSetMetadata: ResultMetadata


class ResultsResponse(TypedDict):
    """The parts of a GetQueryResults response this engine reads."""

    ResultSet: ResultSet
    NextToken: NotRequired[str]


class AthenaClient(Protocol):
    """The Athena calls this engine makes."""

    def start_query_execution(
        self,
        *,
        QueryString: str,  # noqa: N803
        ExecutionParameters: Sequence[str],  # noqa: N803
        QueryExecutionContext: ExecutionContext,  # noqa: N803
        WorkGroup: str,  # noqa: N803
    ) -> StartedExecution:
        """Start a statement.

        Args:
            QueryString: The statement.
            ExecutionParameters: One SQL literal per placeholder.
            QueryExecutionContext: The Glue database.
            WorkGroup: The workgroup.

        Returns:
            The execution's id.
        """
        ...

    def get_query_execution(self, *, QueryExecutionId: str) -> ExecutionResponse:  # noqa: N803
        """Read an execution's state.

        Args:
            QueryExecutionId: The execution.

        Returns:
            Its state and statistics.
        """
        ...

    def get_query_results(
        self,
        *,
        QueryExecutionId: str,  # noqa: N803
        MaxResults: int,  # noqa: N803
        NextToken: str = ...,  # noqa: N803
    ) -> ResultsResponse:
        """Read one page of rows.

        Args:
            QueryExecutionId: The execution.
            MaxResults: The most rows to return, the header row included.
            NextToken: The previous page's token, absent for the first page.

        Returns:
            The page.
        """
        ...


class PageCursors(Protocol):
    """Swaps Athena's page tokens for ones the client may hold."""

    async def save(self, execution_id: str, engine_token: str) -> str:
        """Keep Athena's token.

        Args:
            execution_id: The execution it pages.
            engine_token: Athena's token.

        Returns:
            The token the client gets.
        """
        ...

    async def load(self, execution_id: str, token: str) -> str | None:
        """Look a client's token up.

        Args:
            execution_id: The execution being paged.
            token: The client's token.

        Returns:
            Athena's token, or None when the token was not issued for this execution.
        """
        ...


def athena_client() -> AthenaClient:
    """Build the Athena client, with timeouts that fit inside the API function's own.

    Returns:
        The client.
    """
    config = Config(retries={"mode": "standard", "max_attempts": 3}, connect_timeout=2, read_timeout=10)
    return boto3.client("athena", config=config)


def _literal(value: Parameter) -> str:
    """Render one parameter as the SQL literal Athena parses it as.

    Args:
        value: The value.

    Returns:
        A bare integer, or quoted text with its quotes doubled.

    Raises:
        QueryRejectedError: When the literal is longer than Athena accepts.
    """
    if isinstance(value, int):
        return str(value)
    escaped = value.replace("'", "''")
    literal = f"'{escaped}'"
    if len(literal) > MAX_PARAMETER_LENGTH:
        msg = "a filter value is longer than the query engine accepts"
        raise QueryRejectedError(msg)
    return literal


def _cell(column: Column, datum: Datum) -> Cell:
    """Convert one result cell from text.

    Args:
        column: The cell's column.
        datum: The cell.

    Returns:
        The value in the column's type; map columns arrive as JSON and become string maps.
    """
    text = datum.get("VarCharValue")
    if text is None:
        return None
    if column["Name"] in MAP_COLUMNS:
        return {key: value or "" for key, value in _STRING_MAP.validate_json(text).items()}
    if column["Type"] in _INTEGER_TYPES:
        return int(text)
    if column["Type"] in _FLOAT_TYPES:
        return float(text)
    if column["Type"] == "boolean":
        return text == "true"
    return text


async def _call[T](operation: str, call: Callable[[], T], *, execution_id: str | None = None) -> T:
    """Run one Athena call off the event loop, mapping its failures to the engine's errors.

    Args:
        operation: The call's name, for the log.
        call: The call.
        execution_id: The execution it names, or None when it starts one.

    Returns:
        The response.

    Raises:
        UnknownExecutionError: When Athena does not know the execution, or no longer has its results.
        EngineUnavailableError: On any other failure.
    """
    try:
        return await asyncio.to_thread(call)
    except ClientError as error:
        code = str(error.response.get("Error", {}).get("Code", ""))
        if execution_id is not None and code == INVALID_REQUEST:
            raise UnknownExecutionError(execution_id) from error
        logger.warning("Athena call failed", extra={"operation": operation, "error_code": code})
        raise EngineUnavailableError(operation) from error
    except BotoCoreError as error:
        logger.warning("Athena call failed", extra={"operation": operation, "error_code": type(error).__name__})
        raise EngineUnavailableError(operation) from error


class AthenaQueryEngine:
    """Runs compiled statements on Athena engine v3."""

    def __init__(self, client: AthenaClient, *, workgroup: str, database: str, cursors: PageCursors) -> None:
        """Hold the client and where statements run.

        Args:
            client: The Athena client.
            workgroup: The Athena workgroup.
            database: The Glue database holding the `logs` and `spans` tables.
            cursors: Keeps Athena's page tokens.
        """
        self._client = client
        self._workgroup = workgroup
        self._database = database
        self._cursors = cursors

    @property
    def dialect(self) -> Dialect:
        """Athena's dialect."""
        return "athena"

    async def start(self, query: CompiledQuery) -> str:
        """Start a statement.

        Args:
            query: The compiled statement.

        Returns:
            Athena's execution id.

        Raises:
            QueryRejectedError: When a parameter is longer than Athena accepts.
        """
        parameters = [_literal(value) for value in query.parameters]
        started = await _call(
            "StartQueryExecution",
            lambda: self._client.start_query_execution(
                QueryString=query.sql,
                ExecutionParameters=parameters,
                QueryExecutionContext={"Database": self._database},
                WorkGroup=self._workgroup,
            ),
        )
        return started["QueryExecutionId"]

    async def poll(self, execution_id: str) -> QueryStatus:
        """Report an execution's state and the bytes it scanned.

        Args:
            execution_id: The id `start` returned.

        Returns:
            The status, with a fixed reason when it failed; Athena's own reason can quote the statement.
        """
        response = await _call(
            "GetQueryExecution",
            lambda: self._client.get_query_execution(QueryExecutionId=execution_id),
            execution_id=execution_id,
        )
        execution = response["QueryExecution"]
        state = _STATES[execution["Status"]["State"]]
        return QueryStatus(
            state=state,
            bytes_scanned=execution.get("Statistics", {}).get("DataScannedInBytes", 0),
            error=_ERRORS.get(state),
        )

    async def page(self, execution_id: str, *, token: str | None, size: int) -> ResultPage:
        """Read one page of a succeeded execution's rows.

        Args:
            execution_id: The id `start` returned.
            token: The previous page's `next_token`, or None for the first page.
            size: The most rows to return.

        Returns:
            The page; the first holds one row fewer than asked when `size` is Athena's own maximum.

        Raises:
            InvalidPageTokenError: When the token was not issued for this execution.
        """
        if token is None:
            response = await _call(
                "GetQueryResults",
                lambda: self._client.get_query_results(
                    QueryExecutionId=execution_id, MaxResults=min(size + 1, MAX_RESULTS)
                ),
                execution_id=execution_id,
            )
            rows = response["ResultSet"]["Rows"][1:]
        else:
            engine_token = await self._cursors.load(execution_id, token) if token else None
            if engine_token is None:
                raise InvalidPageTokenError(token)
            response = await _call(
                "GetQueryResults",
                lambda: self._client.get_query_results(
                    QueryExecutionId=execution_id, MaxResults=min(size, MAX_RESULTS), NextToken=engine_token
                ),
                execution_id=execution_id,
            )
            rows = response["ResultSet"]["Rows"]
        columns = response["ResultSet"]["ResultSetMetadata"]["ColumnInfo"]
        following = response.get("NextToken")
        return ResultPage(
            rows=tuple(
                {column["Name"]: _cell(column, datum) for column, datum in zip(columns, row["Data"], strict=True)}
                for row in rows
            ),
            next_token=await self._cursors.save(execution_id, following) if following else None,
        )
