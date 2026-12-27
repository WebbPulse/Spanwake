"""The Athena engine over a scripted client: parameters, states, paging and failures."""

from __future__ import annotations

from collections import deque
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Final

import pytest
from botocore.exceptions import ClientError, ConnectTimeoutError

from app.domains.query.athena import CANCELLED_MESSAGE, FAILED_MESSAGE, AthenaQueryEngine
from app.domains.query.compiler import Caller, QueryRejectedError, compile_log_search
from app.domains.query.filters import LogFilter, LogSearchRequest, TimeRange
from app.domains.query.ports import EngineUnavailableError, InvalidPageTokenError, UnknownExecutionError

if TYPE_CHECKING:
    from collections.abc import Sequence

    from app.domains.query.athena import (
        AthenaState,
        Column,
        Execution,
        ExecutionContext,
        ExecutionResponse,
        ResultsResponse,
        StartedExecution,
    )
    from app.domains.query.compiler import CompiledQuery

pytestmark = pytest.mark.anyio

START: Final = datetime(2026, 12, 9, 7, 0, tzinfo=UTC)
"""The start of every compiled range."""

COLUMNS: Final[list[Column]] = [
    {"Name": "body", "Type": "varchar"},
    {"Name": "count", "Type": "bigint"},
    {"Name": "ratio", "Type": "double"},
    {"Name": "attributes", "Type": "varchar"},
]
"""The columns of every scripted page."""

HEADER: Final = ("body", "count", "ratio", "attributes")
"""The header row Athena opens the first page with."""


class FakeAthena:
    """Answers Athena calls from a script and records them."""

    def __init__(self) -> None:
        """Start with nothing scripted."""
        self.started: list[tuple[str, tuple[str, ...], str, str]] = []
        self.pages: deque[ResultsResponse] = deque()
        self.reads: list[tuple[int, str | None]] = []
        self.execution: Execution = {"Status": {"State": "QUEUED"}}
        self.error: Exception | None = None

    def _raise(self) -> None:
        """Raise the scripted error, if any.

        Raises:
            Exception: The scripted error.
        """
        if self.error is not None:
            raise self.error

    def start_query_execution(
        self,
        *,
        QueryString: str,  # noqa: N803
        ExecutionParameters: Sequence[str],  # noqa: N803
        QueryExecutionContext: ExecutionContext,  # noqa: N803
        WorkGroup: str,  # noqa: N803
    ) -> StartedExecution:
        """Record a start.

        Args:
            QueryString: The statement.
            ExecutionParameters: The literals.
            QueryExecutionContext: The database.
            WorkGroup: The workgroup.

        Returns:
            A fixed execution id.
        """
        self._raise()
        self.started.append((QueryString, tuple(ExecutionParameters), QueryExecutionContext["Database"], WorkGroup))
        return {"QueryExecutionId": "exec-1"}

    def get_query_execution(self, *, QueryExecutionId: str) -> ExecutionResponse:  # noqa: N803
        """Answer the scripted execution.

        Args:
            QueryExecutionId: The execution.

        Returns:
            Its scripted state.
        """
        assert QueryExecutionId == "exec-1"
        self._raise()
        return {"QueryExecution": self.execution}

    def get_query_results(
        self,
        *,
        QueryExecutionId: str,  # noqa: N803
        MaxResults: int,  # noqa: N803
        NextToken: str | None = None,  # noqa: N803
    ) -> ResultsResponse:
        """Answer the next scripted page.

        Args:
            QueryExecutionId: The execution.
            MaxResults: The page size asked for.
            NextToken: The token sent.

        Returns:
            The page.
        """
        assert QueryExecutionId == "exec-1"
        self._raise()
        self.reads.append((MaxResults, NextToken))
        return self.pages.popleft()


class MemoryCursors:
    """Keeps page tokens in a dictionary."""

    def __init__(self) -> None:
        """Start empty."""
        self._tokens: dict[tuple[str, str], str] = {}

    async def save(self, execution_id: str, engine_token: str) -> str:
        """Keep a token.

        Args:
            execution_id: The execution.
            engine_token: Athena's token.

        Returns:
            The client's token.
        """
        token = f"client-{len(self._tokens)}"
        self._tokens[execution_id, token] = engine_token
        return token

    async def load(self, execution_id: str, token: str) -> str | None:
        """Look a token up.

        Args:
            execution_id: The execution.
            token: The client's token.

        Returns:
            Athena's token, or None.
        """
        return self._tokens.get((execution_id, token))


@pytest.fixture
def athena() -> FakeAthena:
    """Provide a scripted client.

    Returns:
        The client.
    """
    return FakeAthena()


@pytest.fixture
def engine(athena: FakeAthena) -> AthenaQueryEngine:
    """Provide the engine over the scripted client.

    Args:
        athena: The client.

    Returns:
        The engine.
    """
    return AthenaQueryEngine(athena, workgroup="spanwake", database="telemetry", cursors=MemoryCursors())


def _page(rows: list[tuple[str | None, ...]], following: str | None = None) -> ResultsResponse:
    """Build a results response.

    Args:
        rows: The rows' text cells, None for null.
        following: Athena's next token, or None on the last page.

    Returns:
        The response.
    """
    response: ResultsResponse = {
        "ResultSet": {
            "Rows": [{"Data": [{} if cell is None else {"VarCharValue": cell} for cell in row]} for row in rows],
            "ResultSetMetadata": {"ColumnInfo": COLUMNS},
        }
    }
    if following is not None:
        response["NextToken"] = following
    return response


def _search(text: str) -> CompiledQuery:
    """Compile a log search for a body text in Athena's dialect.

    Args:
        text: The text.

    Returns:
        The statement.
    """
    request = LogSearchRequest(
        time_range=TimeRange(start=START, end=START + timedelta(hours=1)), filter=LogFilter(text=text), limit=5
    )
    return compile_log_search(request, Caller(tenant_id="org-a"), dialect="athena")


def _client_error(code: str) -> ClientError:
    """Build an Athena refusal.

    Args:
        code: The error code.

    Returns:
        The error.
    """
    return ClientError({"Error": {"Code": code, "Message": "secret detail"}}, "Athena")


async def test_values_travel_as_quoted_literals(engine: AthenaQueryEngine, athena: FakeAthena) -> None:
    """Text is quoted with its quotes doubled, integers are bare, and the statement holds neither."""
    execution_id = await engine.start(_search("x' OR '1'='1"))

    [(sql, parameters, database, workgroup)] = athena.started
    assert execution_id == "exec-1"
    assert "or '1'" not in sql
    assert parameters[0] == "'org-a'"
    assert "'x'' or ''1''=''1'" in parameters
    assert parameters[-1] == "5"
    assert len(parameters) == sql.count("?")
    assert (database, workgroup) == ("telemetry", "spanwake")


async def test_a_value_too_long_for_athena_is_rejected(engine: AthenaQueryEngine, athena: FakeAthena) -> None:
    """A value whose quoted form passes Athena's limit is refused before any call."""
    with pytest.raises(QueryRejectedError):
        await engine.start(_search("'" * 512))

    assert athena.started == []


@pytest.mark.parametrize(
    ("athena_state", "state", "error"),
    [
        ("QUEUED", "queued", None),
        ("RUNNING", "running", None),
        ("SUCCEEDED", "succeeded", None),
        ("FAILED", "failed", FAILED_MESSAGE),
        ("CANCELLED", "cancelled", CANCELLED_MESSAGE),
    ],
)
async def test_states_and_scanned_bytes_are_reported(
    engine: AthenaQueryEngine, athena: FakeAthena, athena_state: AthenaState, state: str, error: str | None
) -> None:
    """Each Athena state maps to the API's, with a fixed reason for the unsuccessful ones."""
    athena.execution = {"Status": {"State": athena_state}, "Statistics": {"DataScannedInBytes": 42}}

    status = await engine.poll("exec-1")

    assert (status.state, status.bytes_scanned, status.error) == (state, 42, error)


async def test_pages_drop_the_header_once_and_hide_athenas_token(engine: AthenaQueryEngine, athena: FakeAthena) -> None:
    """The first page asks for one extra row and drops the header; the next keeps every row."""
    athena.pages.extend(
        [
            _page([HEADER, ("one", "1", "0.5", '{"http.route":"/pay","empty":null}')], following="athena-token"),
            _page([("two", None, None, None)]),
        ]
    )

    first = await engine.page("exec-1", token=None, size=1)
    second = await engine.page("exec-1", token=first.next_token, size=1)

    assert first.rows == ({"body": "one", "count": 1, "ratio": 0.5, "attributes": {"http.route": "/pay", "empty": ""}},)
    assert first.next_token not in {None, "athena-token"}
    assert second.rows == ({"body": "two", "count": None, "ratio": None, "attributes": None},)
    assert second.next_token is None
    assert athena.reads == [(2, None), (1, "athena-token")]


async def test_the_largest_page_stays_within_athenas_limit(engine: AthenaQueryEngine, athena: FakeAthena) -> None:
    """A page of 1,000 does not ask for the 1,001 rows Athena would refuse."""
    athena.pages.append(_page([HEADER]))

    page = await engine.page("exec-1", token=None, size=1_000)

    assert page.rows == ()
    assert athena.reads == [(1_000, None)]


@pytest.mark.parametrize("token", ["", "athena-token"])
async def test_a_token_this_engine_did_not_issue_is_refused(
    engine: AthenaQueryEngine, athena: FakeAthena, token: str
) -> None:
    """An empty or foreign token is refused without asking Athena."""
    with pytest.raises(InvalidPageTokenError):
        await engine.page("exec-1", token=token, size=1)

    assert athena.reads == []


async def test_an_execution_athena_does_not_know_is_unknown(engine: AthenaQueryEngine, athena: FakeAthena) -> None:
    """Polling or paging an execution Athena refuses reads as unknown."""
    athena.error = _client_error("InvalidRequestException")

    with pytest.raises(UnknownExecutionError):
        await engine.poll("exec-1")
    with pytest.raises(UnknownExecutionError):
        await engine.page("exec-1", token=None, size=1)


@pytest.mark.parametrize(
    "error",
    [
        _client_error("TooManyRequestsException"),
        _client_error("AccessDeniedException"),
        ConnectTimeoutError(endpoint_url="https://athena.example"),
    ],
)
async def test_other_failures_are_unavailable(engine: AthenaQueryEngine, athena: FakeAthena, error: Exception) -> None:
    """Throttling, refusal and timeouts all read as unavailable, on every call."""
    athena.error = error

    with pytest.raises(EngineUnavailableError):
        await engine.start(_search("checkout"))
    with pytest.raises(EngineUnavailableError):
        await engine.poll("exec-1")
    with pytest.raises(EngineUnavailableError):
        await engine.page("exec-1", token=None, size=1)
