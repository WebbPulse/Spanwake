"""The DynamoDB query registry, page cursors and scan meter, and the settings that pick the engine."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Final

import pytest
from webbpulse.dynamodb import Repository, TransactionCanceled, ttl_at

from app.db import TABLE, TTL_ATTRIBUTE, repository
from app.domains.query.athena import AthenaQueryEngine
from app.domains.query.dependencies import get_query_engine, get_scan_meter
from app.domains.query.memory import UnconfiguredQueryEngine
from app.domains.query.ports import QueryRecord
from app.domains.query.store import DynamoPageCursors, DynamoQueryRegistry, DynamoScanMeter
from app.settings import get_settings, reset_settings_cache

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping, Sequence

    from mypy_boto3_dynamodb.service_resource import Table

pytestmark = pytest.mark.anyio

NOW: Final = datetime(2026, 12, 9, 7, 30, tzinfo=UTC)
"""The fixed clock."""

RECORD: Final = QueryRecord(query_id="a" * 32, tenant_id="org-a", shape="trace", execution_id="exec-1")
"""A started query."""


async def test_a_registered_query_is_found_by_another_instance(table: Table) -> None:
    """A second registry over the same table reads the record back, and it expires after a day."""
    await DynamoQueryRegistry(repository(get_settings()), clock=lambda: NOW).register(RECORD)

    found = await DynamoQueryRegistry(repository(get_settings())).get(RECORD.query_id)
    [stored] = table.scan()["Items"]

    assert found == RECORD
    assert stored[TTL_ATTRIBUTE] == ttl_at(NOW + timedelta(days=1))


async def test_an_unknown_query_is_none(table: Table) -> None:
    """A query nobody registered is not found."""
    _ = table

    assert await DynamoQueryRegistry(repository(get_settings())).get("b" * 32) is None


async def test_a_page_cursor_opens_only_its_own_execution(table: Table) -> None:
    """The client's token hides the engine's and resolves only for the execution it was issued for."""
    _ = table
    cursors = DynamoPageCursors(repository(get_settings()), clock=lambda: NOW)

    token = await cursors.save("exec-1", "engine-token")

    assert "engine-token" not in token
    assert await cursors.load("exec-1", token) == "engine-token"
    assert await cursors.load("exec-2", token) is None
    assert await cursors.load("exec-1", "made-up") is None


def scan_meter(at: datetime = NOW) -> DynamoScanMeter:
    """Build a meter as one Lambda instance would, over the shared table.

    Args:
        at: The time its clock reads.

    Returns:
        The meter.
    """
    return DynamoScanMeter(repository(get_settings()), clock=lambda: at)


async def test_a_query_is_counted_once_across_instances_and_months(table: Table) -> None:
    """Reading a finished query's status again, on another instance or next month, adds nothing."""
    next_month = NOW + timedelta(days=30)

    for at in (NOW, NOW, NOW + timedelta(hours=2), next_month):
        await scan_meter(at).record(tenant_id="org-a", query_id="q-1", shape="trace", bytes_scanned=4_096)

    assert await scan_meter().total("org-a", NOW) == 4_096
    assert await scan_meter().total("org-a", next_month) == 0
    [total] = [item for item in table.scan()["Items"] if str(item["SK"]).startswith("TOTAL#")]
    assert total["queries"] == 1
    assert TTL_ATTRIBUTE not in total


class StaleReads(Repository):
    """A repository whose reads never see the marker, as when two instances race."""

    def get(self, key: Mapping[str, object], *, consistent: bool = False) -> None:
        """Find nothing.

        Args:
            key: The key, unused.
            consistent: Unused.
        """
        _ = (key, consistent)


async def test_racing_status_reads_count_a_query_once(table: Table) -> None:
    """The write's own condition refuses a second count when the marker was not seen."""
    _ = table
    racing = StaleReads(TABLE, prefix=get_settings().dynamodb_table_prefix)

    for _attempt in range(2):
        await DynamoScanMeter(racing, clock=lambda: NOW).record(
            tenant_id="org-a", query_id="q-1", shape="trace", bytes_scanned=4_096
        )

    assert await scan_meter().total("org-a", NOW) == 4_096


async def test_different_queries_add_up(table: Table) -> None:
    """Every query of an org adds to its month's total, a free one included."""
    _ = table

    await asyncio.gather(
        *(
            scan_meter().record(tenant_id="org-a", query_id=f"q-{size}", shape="trace", bytes_scanned=size)
            for size in (0, 10, 200)
        )
    )

    assert await scan_meter().total("org-a", NOW) == 210


async def test_scan_totals_are_kept_per_org(table: Table) -> None:
    """Each org's scans live in its own partition and never move another org's total."""
    await scan_meter().record(tenant_id="org-a", query_id="q-1", shape="trace", bytes_scanned=100)
    await scan_meter().record(tenant_id="org-b", query_id="q-1", shape="trace", bytes_scanned=7)

    assert await scan_meter().total("org-a", NOW) == 100
    assert await scan_meter().total("org-b", NOW) == 7
    assert await scan_meter().total("org-c", NOW) == 0
    assert {str(item["PK"]) for item in table.scan()["Items"]} == {"QUERY_SCAN#org-a", "QUERY_SCAN#org-b"}


class CanceledWrites(Repository):
    """A repository whose first transactions are cancelled for a given reason."""

    def __init__(self, code: str, *, times: int) -> None:
        """Set up the cancellations.

        Args:
            code: The cancellation reason's code.
            times: How many transactions to cancel before letting them through.
        """
        super().__init__(TABLE, prefix=get_settings().dynamodb_table_prefix)
        self._code = code
        self._left = times

    def transact_write(
        self, actions: Sequence[Mapping[str, object]], *, client_request_token: str | None = None
    ) -> None:
        """Cancel the transaction, or run it once the cancellations are spent.

        Args:
            actions: The transaction's actions.
            client_request_token: The idempotency token.

        Raises:
            TransactionCanceled: While cancellations are left.
        """
        if self._left > 0:
            self._left -= 1
            raise TransactionCanceled([{"Code": "None"}, {"Code": self._code}])
        super().transact_write(actions, client_request_token=client_request_token)


async def test_a_scan_survives_contention_on_the_total(table: Table) -> None:
    """A write that collides with another query's is sent again and counted once."""
    _ = table
    contended = CanceledWrites("TransactionConflict", times=1)

    await DynamoScanMeter(contended, clock=lambda: NOW).record(
        tenant_id="org-a", query_id="q-1", shape="trace", bytes_scanned=64
    )

    assert await scan_meter().total("org-a", NOW) == 64


async def test_a_refused_write_is_not_mistaken_for_a_counted_query(table: Table) -> None:
    """A real fault is raised, and the next status read still counts the query."""
    _ = table
    broken = DynamoScanMeter(CanceledWrites("ValidationError", times=1), clock=lambda: NOW)

    with pytest.raises(TransactionCanceled):
        await broken.record(tenant_id="org-a", query_id="q-1", shape="trace", bytes_scanned=64)
    await broken.record(tenant_id="org-a", query_id="q-1", shape="trace", bytes_scanned=64)

    assert await scan_meter().total("org-a", NOW) == 64


async def test_the_service_meters_scans_in_the_main_table(table: Table) -> None:
    """The routes' meter writes to the table every instance shares."""
    get_scan_meter.cache_clear()

    await get_scan_meter().record(tenant_id="org-a", query_id="q-1", shape="trace", bytes_scanned=5)
    get_scan_meter.cache_clear()

    [total] = [item for item in table.scan()["Items"] if str(item["SK"]).startswith("TOTAL#")]
    assert total["PK"] == "QUERY_SCAN#org-a"
    assert total["bytes_scanned"] == 5


@pytest.fixture
def fresh_engine(aws_credentials: None) -> Iterator[None]:
    """Build the engine anew in this test and drop it after.

    Args:
        aws_credentials: The package fixture that sets fake credentials and mocks AWS.

    Yields:
        Nothing.
    """
    _ = aws_credentials
    get_query_engine.cache_clear()
    yield
    get_query_engine.cache_clear()


@pytest.mark.parametrize(
    ("workgroup", "database", "engine"),
    [
        ("spanwake", "telemetry", AthenaQueryEngine),
        ("", "telemetry", UnconfiguredQueryEngine),
        ("spanwake", "", UnconfiguredQueryEngine),
    ],
)
@pytest.mark.usefixtures("fresh_engine")
async def test_athena_runs_only_where_both_settings_are_set(
    monkeypatch: pytest.MonkeyPatch, workgroup: str, database: str, engine: type
) -> None:
    """A deployment missing the workgroup or the database refuses queries rather than guessing."""
    monkeypatch.setenv("TELEMETRY_ATHENA_WORKGROUP", workgroup)
    monkeypatch.setenv("TELEMETRY_GLUE_DATABASE", database)
    reset_settings_cache()

    assert isinstance(get_query_engine(), engine)
