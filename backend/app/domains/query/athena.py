"""The Athena query engine, for planned scans past the DuckDB threshold; a stub until staging exists.

Statements compile in the `athena` dialect against Glue tables named for each signal, with
partition projection over `ret`, `tenant`, `signal`, `dt` and `hour`. The start, poll and page
methods map onto StartQueryExecution with execution parameters, GetQueryExecution (whose
`DataScannedInBytes` feeds the scan meter) and GetQueryResults, whose `NextToken` reaches the
client only inside a `PageTokenCodec`-signed token bound to the execution, never raw. Until the
staging account, workgroup and tables exist, every call refuses.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

from app.domains.query.ports import EngineUnavailableError

if TYPE_CHECKING:
    from app.domains.query.compiler import CompiledQuery, Dialect
    from app.domains.query.ports import QueryStatus, ResultPage

NOT_PROVISIONED: Final = "Athena is not provisioned in this deployment yet."
"""The reason every call gives until the engine is built."""


class AthenaQueryEngine:
    """Runs statements on Athena engine v3; every method refuses until it is provisioned."""

    def __init__(self, *, workgroup: str, database: str) -> None:
        """Hold the workgroup and Glue database the statements will run in.

        Args:
            workgroup: The Athena workgroup.
            database: The Glue database holding the `logs` and `spans` tables.
        """
        self.workgroup = workgroup
        self.database = database

    @property
    def dialect(self) -> Dialect:
        """Athena's dialect."""
        return "athena"

    async def start(self, query: CompiledQuery) -> str:
        """Refuse until provisioned.

        Args:
            query: The compiled statement.

        Raises:
            EngineUnavailableError: Always, for now.
        """
        _ = query
        raise EngineUnavailableError(NOT_PROVISIONED)

    async def poll(self, execution_id: str) -> QueryStatus:
        """Refuse until provisioned.

        Args:
            execution_id: The execution id.

        Raises:
            EngineUnavailableError: Always, for now.
        """
        _ = execution_id
        raise EngineUnavailableError(NOT_PROVISIONED)

    async def page(self, execution_id: str, *, token: str | None, size: int) -> ResultPage:
        """Refuse until provisioned.

        Args:
            execution_id: The execution id.
            token: The page token.
            size: The page size.

        Raises:
            EngineUnavailableError: Always, for now.
        """
        _ = (execution_id, token, size)
        raise EngineUnavailableError(NOT_PROVISIONED)
