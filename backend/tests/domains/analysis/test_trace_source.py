"""The trace context source over the query domain's engine."""

from __future__ import annotations

from datetime import timedelta
from typing import TYPE_CHECKING

import pytest

from app.db import repository
from app.domains.analysis.ports import ContextUnavailableError
from app.domains.analysis.trace_source import QueryTraceSource
from app.domains.query.compiler import PartitionWindow
from app.domains.query.memory import InMemoryScanMeter, UnconfiguredQueryEngine
from app.domains.query.settlement import settle_scans, sweep_scans
from app.domains.query.store import DynamoScanMeter
from app.settings import get_settings
from tests.domains.analysis.conftest import NOW, TENANT, TRACE_ID, FakeQueryEngine, span

if TYPE_CHECKING:
    from mypy_boto3_dynamodb.service_resource import Table

    from app.domains.query.compiler import Caller
    from app.domains.query.ports import QueryEngine, ScanMeter

pytestmark = pytest.mark.anyio


def _source(engine: QueryEngine, meter: ScanMeter | None = None, attempts: int = 3) -> QueryTraceSource:
    """Build a trace source that never sleeps between polls.

    Args:
        engine: The query engine.
        meter: The scan meter.
        attempts: The poll attempts.

    Returns:
        The source.
    """
    return QueryTraceSource(
        engine=engine,
        meter=meter or InMemoryScanMeter(),
        window=PartitionWindow(),
        clock=lambda: NOW,
        poll_attempts=attempts,
        poll_interval_seconds=0,
    )


async def test_builds_a_tenant_pinned_context_and_meters_the_scan(engine: FakeQueryEngine, caller: Caller) -> None:
    """The lookup is pinned to the caller's tenant and its scan is metered like any query."""
    meter = InMemoryScanMeter()

    context = await _source(engine, meter).build(caller=caller, subject_id=TRACE_ID, token_budget=10_000)

    assert context is not None
    assert context.kind == "trace"
    assert context.subject_id == TRACE_ID
    assert not context.truncated
    assert context.text.startswith(f"trace:{TRACE_ID}")
    assert engine.started[0].tenant_id == TENANT
    assert engine.started[0].shape == "trace"
    assert meter.total(TENANT) == 4_096
    assert meter.pending == {}


async def test_reads_every_page(caller: Caller) -> None:
    """Every result page is read."""
    rows = [span(f"{index:016x}", offset_ms=index) for index in range(1, 6)]
    engine = FakeQueryEngine(rows=rows, page_size=2)

    context = await _source(engine).build(caller=caller, subject_id=TRACE_ID, token_budget=10_000)

    assert context is not None
    assert "spans_total=5 spans_shown=5" in context.text


async def test_waits_for_a_running_lookup(caller: Caller) -> None:
    """A queued or running lookup is polled until it succeeds."""
    engine = FakeQueryEngine(rows=[span("a" * 16)], states=["queued", "running", "succeeded"])

    context = await _source(engine, attempts=3).build(caller=caller, subject_id=TRACE_ID, token_budget=10_000)

    assert context is not None


async def test_no_spans_is_none(caller: Caller) -> None:
    """A trace with no spans for the tenant is reported as missing."""
    assert await _source(FakeQueryEngine()).build(caller=caller, subject_id=TRACE_ID, token_budget=100) is None


async def test_a_lookup_that_never_finishes_is_unavailable(caller: Caller) -> None:
    """A lookup still running after every poll attempt is unavailable."""
    engine = FakeQueryEngine(rows=[span("a" * 16)], states=["running"])

    with pytest.raises(ContextUnavailableError, match="did not finish"):
        await _source(engine, attempts=2).build(caller=caller, subject_id=TRACE_ID, token_budget=100)


async def test_a_timed_out_lookup_is_counted_once_for_its_org(table: Table, caller: Caller) -> None:
    """A lookup given up on is counted when it finishes, once however often it is settled, and for its org only."""
    earlier = DynamoScanMeter(repository(get_settings()), clock=lambda: NOW)
    later = DynamoScanMeter(repository(get_settings()), clock=lambda: NOW + timedelta(hours=1))
    engine = FakeQueryEngine(rows=[span("a" * 16)], states=["running", "running", "succeeded"])

    with pytest.raises(ContextUnavailableError, match="did not finish"):
        await _source(engine, earlier, attempts=2).build(caller=caller, subject_id=TRACE_ID, token_budget=100)
    assert await later.total(TENANT, NOW) == 0

    await settle_scans("another-org", engine=engine, meter=later)
    assert await later.total(TENANT, NOW) == 0

    for _ in range(2):
        await sweep_scans(engine=engine, meter=later, has_time=lambda: True)

    assert await later.total(TENANT, NOW) == 4_096
    totals = [item for item in table.scan()["Items"] if str(item["SK"]).startswith("TOTAL#")]
    assert [(item["PK"], item["queries"]) for item in totals] == [(f"QUERY_SCAN#{TENANT}", 1)]


async def test_a_lookup_read_in_time_is_not_settled_again(
    table: Table, engine: FakeQueryEngine, caller: Caller
) -> None:
    """A lookup counted while it was waited for leaves nothing to settle."""
    _ = table
    earlier = DynamoScanMeter(repository(get_settings()), clock=lambda: NOW)
    later = DynamoScanMeter(repository(get_settings()), clock=lambda: NOW + timedelta(hours=1))

    await _source(engine, earlier).build(caller=caller, subject_id=TRACE_ID, token_budget=10_000)
    summary = await sweep_scans(engine=engine, meter=later, has_time=lambda: True)

    assert (summary.settled, summary.cleared) == (0, 1)
    assert await later.total(TENANT, NOW) == 4_096


async def test_a_failed_lookup_is_unavailable(caller: Caller) -> None:
    """A failed lookup is unavailable."""
    engine = FakeQueryEngine(rows=[span("a" * 16)], states=["failed"])

    with pytest.raises(ContextUnavailableError, match="failed"):
        await _source(engine).build(caller=caller, subject_id=TRACE_ID, token_budget=100)


async def test_an_unconfigured_engine_is_unavailable(caller: Caller) -> None:
    """A deployment with no telemetry store is unavailable."""
    with pytest.raises(ContextUnavailableError, match="unavailable"):
        await _source(UnconfiguredQueryEngine()).build(caller=caller, subject_id=TRACE_ID, token_budget=100)
