"""The scan settlement function's entrypoint sweeps with the configured engine and refuses to run without one."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import pytest

from app import scan_settlement_lambda
from app.db import repository
from app.domains.query.athena import AthenaQueryEngine
from app.domains.query.dependencies import get_query_engine
from app.domains.query.memory import UnconfiguredQueryEngine
from app.domains.query.ports import QueryRecord, QueryStatus
from app.domains.query.store import DynamoScanMeter
from app.scan_settlement_lambda import SAFETY_MARGIN_SECONDS, QueryEngineUnsetError, build_engine, handler
from app.settings import get_settings, reset_settings_cache

if TYPE_CHECKING:
    from collections.abc import Iterator

    from mypy_boto3_dynamodb.service_resource import Table


class FakeContext:
    """A Lambda context with a set time left."""

    def __init__(self, seconds: float) -> None:
        """Set the time left.

        Args:
            seconds: The seconds left.
        """
        self._seconds = seconds

    def get_remaining_time_in_millis(self) -> int:
        """Report the time left.

        Returns:
            The time in milliseconds.
        """
        return int(self._seconds * 1000)


class FinishedEngine(UnconfiguredQueryEngine):
    """An engine whose every execution finished after scanning 64 bytes."""

    async def poll(self, execution_id: str) -> QueryStatus:
        """Report a finished execution.

        Args:
            execution_id: Unused.

        Returns:
            The status.
        """
        _ = execution_id
        return QueryStatus(state="succeeded", bytes_scanned=64)


@pytest.fixture(autouse=True)
def fresh_engine() -> Iterator[None]:
    """Rebuild the settings and the engine around each test.

    Yields:
        Nothing.
    """
    for clear in (reset_settings_cache, build_engine.cache_clear, get_query_engine.cache_clear):
        clear()
    yield
    for clear in (reset_settings_cache, build_engine.cache_clear, get_query_engine.cache_clear):
        clear()


@pytest.mark.parametrize("missing", ["TELEMETRY_ATHENA_WORKGROUP", "TELEMETRY_GLUE_DATABASE"])
def test_the_function_refuses_to_run_without_an_engine(monkeypatch: pytest.MonkeyPatch, missing: str) -> None:
    """An unconfigured engine would drop every scan, so the function fails instead."""
    monkeypatch.setenv("TELEMETRY_ATHENA_WORKGROUP", "wg")
    monkeypatch.setenv("TELEMETRY_GLUE_DATABASE", "db")
    monkeypatch.delenv(missing)

    with pytest.raises(QueryEngineUnsetError):
        handler({}, FakeContext(300))


def test_the_configured_engine_is_athena(monkeypatch: pytest.MonkeyPatch) -> None:
    """The function polls the workgroup the API runs its queries in."""
    monkeypatch.setenv("TELEMETRY_ATHENA_WORKGROUP", "wg")
    monkeypatch.setenv("TELEMETRY_GLUE_DATABASE", "db")

    assert isinstance(build_engine(), AthenaQueryEngine)


def expect_an_unread_query() -> None:
    """Note a query org-a started an hour ago whose status nobody read."""
    started = datetime.now(UTC) - timedelta(hours=1)
    meter = DynamoScanMeter(repository(get_settings()), clock=lambda: started)
    record = QueryRecord(query_id="q1", tenant_id="org-a", shape="trace", execution_id="exec-1")
    asyncio.run(meter.expect(record))


def test_the_schedule_settles_an_idle_orgs_query(table: Table, monkeypatch: pytest.MonkeyPatch) -> None:
    """An invocation counts the unread query of an org that has started nothing since."""
    monkeypatch.setattr(scan_settlement_lambda, "build_engine", FinishedEngine)
    expect_an_unread_query()

    assert handler({}, FakeContext(300)) == {"orgs": 1, "settled": 1, "cleared": 1, "failed": 0, "deferred": 0}
    [total] = [item for item in table.scan()["Items"] if str(item["SK"]).startswith("TOTAL#")]
    assert (total["PK"], total["bytes_scanned"]) == ("QUERY_SCAN#org-a", 64)


def test_an_invocation_starts_no_org_it_cannot_finish(table: Table, monkeypatch: pytest.MonkeyPatch) -> None:
    """With only the safety margin left, orgs are deferred to the next run."""
    _ = table
    monkeypatch.setattr(scan_settlement_lambda, "build_engine", FinishedEngine)
    expect_an_unread_query()

    assert handler({}, FakeContext(SAFETY_MARGIN_SECONDS))["deferred"] == 1
