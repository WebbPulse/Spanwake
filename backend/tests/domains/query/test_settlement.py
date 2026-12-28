"""Settling the scans of queries whose status nobody read: counted once, for the right org, never in the way."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Final

import pytest

from app.db import TTL_ATTRIBUTE, repository
from app.domains.query import settlement
from app.domains.query.compiler import Caller, PartitionWindow
from app.domains.query.filters import TraceRequest
from app.domains.query.memory import InMemoryQueryRegistry, UnconfiguredQueryEngine
from app.domains.query.ports import (
    EngineUnavailableError,
    QueryRecord,
    QueryStatus,
    UnknownExecutionError,
    WaitingTenant,
)
from app.domains.query.router import QueryContext, start_trace_lookup
from app.domains.query.settlement import SETTLE_COUNT, SETTLE_PAGES, SweepSummary, settle_scans, sweep_scans
from app.domains.query.store import OUTSTANDING_BATCH, DynamoScanMeter
from app.settings import get_settings

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from mypy_boto3_dynamodb.service_resource import Table

    from app.domains.query.compiler import CompiledQuery
    from app.domains.query.ports import QueryState

pytestmark = pytest.mark.anyio

NOW: Final = datetime(2026, 12, 31, 23, 50, tzinfo=UTC)
"""When the unread queries start."""

LATER: Final = NOW + timedelta(hours=1)
"""When they are settled: the next UTC month."""


class FakeEngine(UnconfiguredQueryEngine):
    """An engine whose executions report the outcomes a test gives them."""

    def __init__(self, outcomes: dict[str, QueryStatus | Exception], *, delay: float = 0) -> None:
        """Set the outcomes.

        Args:
            outcomes: What polling each execution id answers or raises.
            delay: How long each poll takes, in seconds.
        """
        self.outcomes = outcomes
        self.polled: list[str] = []
        self._delay = delay

    async def start(self, query: CompiledQuery) -> str:
        """Accept the statement as a new running execution.

        Args:
            query: The compiled statement, unused.

        Returns:
            The execution id.
        """
        _ = query
        execution_id = f"started-{len(self.outcomes)}"
        self.outcomes[execution_id] = QueryStatus(state="running")
        return execution_id

    async def poll(self, execution_id: str) -> QueryStatus:
        """Answer the outcome set for an execution.

        Args:
            execution_id: The execution id.

        Returns:
            Its status.
        """
        self.polled.append(execution_id)
        await asyncio.sleep(self._delay)
        outcome = self.outcomes[execution_id]
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


def scan_meter(at: datetime = LATER) -> DynamoScanMeter:
    """Build a meter as one Lambda instance would, over the shared table.

    Args:
        at: The time its clock reads.

    Returns:
        The meter.
    """
    return DynamoScanMeter(repository(get_settings()), clock=lambda: at)


async def expect(query_id: str, *, tenant_id: str = "org-a", at: datetime = NOW) -> None:
    """Note a started query whose execution id is `exec-<query_id>`.

    Args:
        query_id: The query id.
        tenant_id: The owning org.
        at: When it starts.
    """
    await scan_meter(at).expect(
        QueryRecord(query_id=query_id, tenant_id=tenant_id, shape="trace", execution_id=f"exec-{query_id}")
    )


def pending_keys(table: Table) -> set[tuple[str, str]]:
    """Read every org's uncounted queries straight from the table.

    Args:
        table: The main table.

    Returns:
        Their keys.
    """
    return {
        (str(item["PK"]), str(item["SK"])) for item in table.scan()["Items"] if str(item["SK"]).startswith("PENDING#")
    }


@pytest.mark.parametrize("state", ["succeeded", "failed", "cancelled"])
async def test_a_finished_unread_query_is_counted_in_the_month_it_ran(table: Table, state: QueryState) -> None:
    """However it ended, an unread query's scan reaches its org's total for its own month."""
    engine = FakeEngine({"exec-q1": QueryStatus(state=state, bytes_scanned=4_096)})
    await expect("q1")

    await settle_scans("org-a", engine=engine, meter=scan_meter())

    assert await scan_meter().total("org-a", NOW) == 4_096
    assert await scan_meter().total("org-a", LATER) == 0
    assert pending_keys(table) == set()


async def test_settling_never_reads_or_credits_another_org(table: Table) -> None:
    """One org's activity leaves another's unread query alone, and each is credited only its own."""
    engine = FakeEngine(
        {
            "exec-q1": QueryStatus(state="succeeded", bytes_scanned=100),
            "exec-q2": QueryStatus(state="succeeded", bytes_scanned=7),
        }
    )
    await expect("q1", tenant_id="org-a")
    await expect("q2", tenant_id="org-b")

    await settle_scans("org-a", engine=engine, meter=scan_meter())

    assert engine.polled == ["exec-q1"]
    assert await scan_meter().total("org-a", NOW) == 100
    assert await scan_meter().total("org-b", NOW) == 0
    assert pending_keys(table) == {("QUERY_SCAN#org-b", "PENDING#q2")}

    await settle_scans("org-b", engine=engine, meter=scan_meter())

    assert await scan_meter().total("org-a", NOW) == 100
    assert await scan_meter().total("org-b", NOW) == 7


async def test_a_query_whose_status_was_read_is_not_settled_again(table: Table) -> None:
    """Counting on the status read clears the query, so settling has nothing left to poll."""
    engine = FakeEngine({"exec-q1": QueryStatus(state="succeeded", bytes_scanned=64)})
    await expect("q1")
    await scan_meter(NOW).record(tenant_id="org-a", query_id="q1", shape="trace", bytes_scanned=64)

    assert pending_keys(table) == set()
    await settle_scans("org-a", engine=engine, meter=scan_meter())

    assert engine.polled == []
    assert await scan_meter().total("org-a", NOW) == 64


class OvertakenEngine(FakeEngine):
    """An engine that lets another instance count the query while it is being polled."""

    def __init__(self, outcomes: dict[str, QueryStatus | Exception], overtake: Callable[[], Awaitable[None]]) -> None:
        """Set the outcomes and the overtaking work.

        Args:
            outcomes: What polling each execution id answers or raises.
            overtake: Runs before each poll answers.
        """
        super().__init__(outcomes)
        self._overtake = overtake

    async def poll(self, execution_id: str) -> QueryStatus:
        """Let the other instance finish first, then answer.

        Args:
            execution_id: The execution id.

        Returns:
            Its status.
        """
        await self._overtake()
        return await super().poll(execution_id)


@pytest.mark.parametrize("winner", ["status read", "settlement"])
async def test_a_query_counted_while_it_is_being_settled_is_not_counted_twice(table: Table, winner: str) -> None:
    """A status read or another settlement that lands mid-settlement leaves one count in all."""
    finished = QueryStatus(state="succeeded", bytes_scanned=64)

    async def overtake() -> None:
        """Count the query from another instance."""
        if winner == "status read":
            await scan_meter().record(tenant_id="org-a", query_id="q1", shape="trace", bytes_scanned=64)
        else:
            await settle_scans("org-a", engine=FakeEngine({"exec-q1": finished}), meter=scan_meter())

    await expect("q1")

    await settle_scans("org-a", engine=OvertakenEngine({"exec-q1": finished}, overtake), meter=scan_meter())

    assert await scan_meter().total("org-a", NOW) + await scan_meter().total("org-a", LATER) == 64
    assert pending_keys(table) == set()


async def test_a_running_query_waits_for_a_later_settlement(table: Table) -> None:
    """A query still running is left outstanding and counted once it has finished."""
    engine = FakeEngine({"exec-q1": QueryStatus(state="running", bytes_scanned=10)})
    await expect("q1")

    await settle_scans("org-a", engine=engine, meter=scan_meter())
    assert await scan_meter().total("org-a", NOW) == 0
    assert len(pending_keys(table)) == 1

    engine.outcomes["exec-q1"] = QueryStatus(state="succeeded", bytes_scanned=90)
    await settle_scans("org-a", engine=engine, meter=scan_meter())
    assert await scan_meter().total("org-a", NOW) == 90


async def test_a_recent_query_is_left_to_its_client(table: Table) -> None:
    """A query started seconds ago is not polled on top of its own client's polling."""
    _ = table
    engine = FakeEngine({})
    await expect("q1", at=LATER - timedelta(seconds=30))

    await settle_scans("org-a", engine=engine, meter=scan_meter())

    assert engine.polled == []


async def test_one_unavailable_query_does_not_stop_the_others(table: Table) -> None:
    """A poll that fails keeps that query outstanding, and the rest of the batch is counted."""
    engine = FakeEngine(
        {
            "exec-q1": EngineUnavailableError("GetQueryExecution"),
            "exec-q2": QueryStatus(state="succeeded", bytes_scanned=5),
        }
    )
    await expect("q1")
    await expect("q2")

    await settle_scans("org-a", engine=engine, meter=scan_meter())

    assert await scan_meter().total("org-a", NOW) == 5
    assert pending_keys(table) == {("QUERY_SCAN#org-a", "PENDING#q1")}


async def test_a_query_the_engine_forgot_is_dropped(table: Table) -> None:
    """A query the engine no longer knows is not retried for ever, and nothing is counted for it."""
    engine = FakeEngine({"exec-q1": UnknownExecutionError("exec-q1")})
    await expect("q1")

    await settle_scans("org-a", engine=engine, meter=scan_meter())

    assert pending_keys(table) == set()
    assert await scan_meter().total("org-a", NOW) == 0


async def test_a_backlog_is_settled_a_bounded_amount_at_a_time(table: Table) -> None:
    """One settlement stops once it has settled enough, and repeated ones drain the rest."""
    count = OUTSTANDING_BATCH + 2
    names = [f"q{number:02}" for number in range(count)]
    engine = FakeEngine({f"exec-{name}": QueryStatus(state="succeeded", bytes_scanned=1) for name in names})
    for name in names:
        await expect(name)

    await settle_scans("org-a", engine=engine, meter=scan_meter())
    assert len(engine.polled) == SETTLE_COUNT

    await settle_scans("org-a", engine=engine, meter=scan_meter())
    assert await scan_meter().total("org-a", NOW) == count
    assert pending_keys(table) == set()


async def test_running_queries_do_not_hold_back_a_finished_one(table: Table) -> None:
    """A whole batch of queries still running is read past, and the finished one behind it is counted."""
    running = [f"q{number:02}" for number in range(OUTSTANDING_BATCH + 1)]
    engine = FakeEngine({f"exec-{name}": QueryStatus(state="running") for name in running})
    engine.outcomes["exec-z"] = QueryStatus(state="succeeded", bytes_scanned=33)
    for name in [*running, "z"]:
        await expect(name)

    await settle_scans("org-a", engine=engine, meter=scan_meter())

    assert await scan_meter().total("org-a", NOW) == 33
    assert pending_keys(table) == {("QUERY_SCAN#org-a", f"PENDING#{name}") for name in running}


async def test_a_request_polls_a_bounded_number_of_running_queries(table: Table) -> None:
    """However many queries are running, one request reads only a few batches of them."""
    _ = table
    limit = OUTSTANDING_BATCH * SETTLE_PAGES
    names = [f"q{number:02}" for number in range(limit + 5)]
    engine = FakeEngine({f"exec-{name}": QueryStatus(state="running") for name in names})
    for name in names:
        await expect(name)

    await settle_scans("org-a", engine=engine, meter=scan_meter())

    assert len(engine.polled) == limit


async def sweep(engine: FakeEngine, *, has_time: Callable[[], bool] = lambda: True) -> SweepSummary:
    """Run one scheduled sweep at `LATER`.

    Args:
        engine: The engine to poll.
        has_time: Whether another org may be started.

    Returns:
        The sweep's summary.
    """
    return await sweep_scans(engine=engine, meter=scan_meter(), has_time=has_time)


async def test_a_sweep_counts_every_orgs_last_query_for_that_org(table: Table) -> None:
    """With no further query started, each org is credited its own scans once and nothing is left."""
    engine = FakeEngine(
        {
            "exec-q1": QueryStatus(state="succeeded", bytes_scanned=100),
            "exec-q2": QueryStatus(state="succeeded", bytes_scanned=7),
        }
    )
    await expect("q1", tenant_id="org-a")
    await expect("q2", tenant_id="org-b")

    first = await sweep(engine)
    second = await sweep(engine)

    assert first == SweepSummary(orgs=2, settled=2, cleared=2, failed=0, deferred=0)
    assert second == SweepSummary(orgs=0, settled=0, cleared=0, failed=0, deferred=0)
    assert await scan_meter().total("org-a", NOW) == 100
    assert await scan_meter().total("org-b", NOW) == 7
    assert pending_keys(table) == set()
    assert await scan_meter().waiting() == ()


async def test_a_sweep_reads_an_orgs_whole_backlog(table: Table) -> None:
    """A sweep passes more running queries than a request would, and settles all the finished ones."""
    running = [f"q{number:02}" for number in range(OUTSTANDING_BATCH * SETTLE_PAGES + 1)]
    finished = [f"z{number:02}" for number in range(SETTLE_COUNT + 1)]
    engine = FakeEngine({f"exec-{name}": QueryStatus(state="running") for name in running})
    engine.outcomes |= {f"exec-{name}": QueryStatus(state="succeeded", bytes_scanned=1) for name in finished}
    for name in [*running, *finished]:
        await expect(name)

    summary = await sweep(engine)

    assert summary == SweepSummary(orgs=1, settled=len(finished), cleared=0, failed=0, deferred=0)
    assert await scan_meter().total("org-a", NOW) == len(finished)
    assert len(pending_keys(table)) == len(running)


@pytest.mark.parametrize("winner", ["status read", "settlement", "sweep"])
async def test_a_query_counted_during_a_sweep_is_not_counted_twice(table: Table, winner: str) -> None:
    """A status read, a request or another sweep that lands mid-sweep leaves one count in all."""
    finished = QueryStatus(state="succeeded", bytes_scanned=64)

    async def overtake() -> None:
        """Count the query from another instance."""
        if winner == "status read":
            await scan_meter().record(tenant_id="org-a", query_id="q1", shape="trace", bytes_scanned=64)
        elif winner == "settlement":
            await settle_scans("org-a", engine=FakeEngine({"exec-q1": finished}), meter=scan_meter())
        else:
            await sweep(FakeEngine({"exec-q1": finished}))

    await expect("q1")

    await sweep(OvertakenEngine({"exec-q1": finished}, overtake))

    assert await scan_meter().total("org-a", NOW) + await scan_meter().total("org-a", LATER) == 64
    assert pending_keys(table) == set()


async def test_a_sweep_returns_to_an_org_with_a_running_query(table: Table) -> None:
    """An org stays listed while its query runs, and a later sweep counts it."""
    _ = table
    engine = FakeEngine({"exec-q1": QueryStatus(state="running")})
    await expect("q1")

    assert (await sweep(engine)).cleared == 0

    engine.outcomes["exec-q1"] = QueryStatus(state="succeeded", bytes_scanned=9)
    assert (await sweep(engine)).cleared == 1
    assert await scan_meter().total("org-a", NOW) == 9


async def test_an_org_that_started_another_query_stays_listed(table: Table) -> None:
    """Clearing an org listed before its latest query fails, even once nothing is pending."""
    _ = table
    await expect("q1")
    [seen] = await scan_meter().waiting()
    await expect("q2")
    for query_id in ("q1", "q2"):
        await scan_meter().forget(tenant_id="org-a", query_id=query_id)

    assert not await scan_meter().clear(seen)
    assert await scan_meter().waiting() == (WaitingTenant(tenant_id="org-a", last_query_id="q2"),)


async def test_a_sweep_out_of_time_leaves_the_rest(table: Table) -> None:
    """Orgs not reached in time are reported and stay listed for the next sweep."""
    _ = table
    await expect("q1", tenant_id="org-a")
    await expect("q2", tenant_id="org-b")
    engine = FakeEngine({})

    summary = await sweep(engine, has_time=lambda: False)

    assert summary == SweepSummary(orgs=2, settled=0, cleared=0, failed=0, deferred=2)
    assert engine.polled == []
    assert len(await scan_meter().waiting()) == 2


async def test_one_slow_org_does_not_stop_a_sweep(table: Table, monkeypatch: pytest.MonkeyPatch) -> None:
    """An org that outlasts its time limit is reported failed, and the other is still counted."""
    monkeypatch.setattr(settlement, "SWEEP_ORG_SECONDS", 1)

    class OneSlowEngine(FakeEngine):
        """An engine that never answers for one execution."""

        async def poll(self, execution_id: str) -> QueryStatus:
            """Hang for `exec-q1` and answer the rest.

            Args:
                execution_id: The execution id.

            Returns:
                Its status.
            """
            if execution_id == "exec-q1":
                await asyncio.sleep(30)
            return await super().poll(execution_id)

    await expect("q1", tenant_id="org-a")
    await expect("q2", tenant_id="org-b")

    summary = await sweep(OneSlowEngine({"exec-q2": QueryStatus(state="succeeded", bytes_scanned=7)}))

    assert (summary.failed, summary.cleared) == (1, 1)
    assert await scan_meter().total("org-b", NOW) == 7
    assert pending_keys(table) == {("QUERY_SCAN#org-a", "PENDING#q1")}


async def test_a_slow_engine_does_not_hold_the_request(table: Table, monkeypatch: pytest.MonkeyPatch) -> None:
    """Settling gives up quietly at its time limit and leaves the query outstanding."""
    monkeypatch.setattr(settlement, "SETTLE_TIMEOUT_SECONDS", 0.5)
    engine = FakeEngine({"exec-q1": QueryStatus(state="succeeded", bytes_scanned=1)}, delay=30)
    await expect("q1")

    await settle_scans("org-a", engine=engine, meter=scan_meter())

    assert len(pending_keys(table)) == 1


async def test_an_expected_query_expires_when_the_engine_stops_reporting_it(table: Table) -> None:
    """An uncounted query is kept for the 45 days Athena reports on it, then expires."""
    await expect("q1")

    items = table.scan()["Items"]

    assert {str(item["PK"]) for item in items} == {"QUERY_SCAN#org-a", "QUERY_SCAN_ORGS"}
    assert {str(item[TTL_ATTRIBUTE]) for item in items} == {str(int((NOW + timedelta(days=45)).timestamp()))}


async def test_starting_a_query_settles_the_orgs_earlier_unread_one(table: Table) -> None:
    """The start route notes its own query and counts the org's previous one nobody polled."""
    engine = FakeEngine({})
    registry = InMemoryQueryRegistry()

    for at in (NOW, LATER):
        context = QueryContext(engine=engine, registry=registry, meter=scan_meter(at), window=PartitionWindow())
        accepted = await start_trace_lookup(
            TraceRequest(trace_id="a" * 32), Caller(tenant_id="org-a"), context, lambda: NOW
        )
        engine.outcomes["started-0"] = QueryStatus(state="succeeded", bytes_scanned=512)

    assert await scan_meter().total("org-a", NOW) == 512
    assert pending_keys(table) == {("QUERY_SCAN#org-a", f"PENDING#{accepted.query_id}")}
