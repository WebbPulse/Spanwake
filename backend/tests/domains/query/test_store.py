"""The DynamoDB query registry and page cursors, and the settings that pick the engine."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Final

import pytest
from webbpulse.dynamodb import ttl_at

from app.db import TTL_ATTRIBUTE, repository
from app.domains.query.athena import AthenaQueryEngine
from app.domains.query.dependencies import get_query_engine
from app.domains.query.memory import UnconfiguredQueryEngine
from app.domains.query.ports import QueryRecord
from app.domains.query.store import DynamoPageCursors, DynamoQueryRegistry
from app.settings import get_settings, reset_settings_cache

if TYPE_CHECKING:
    from collections.abc import Iterator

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
