"""Replayed bodies through the public ingest routes: stored once, counted once, never unmetered."""

from __future__ import annotations

import asyncio
import time
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Final

import pytest
from fastapi import FastAPI
from webbpulse.tenancy import parse_org_id

from app.db import repository, usage_repository
from app.domains.billing.meters import INGEST_METER
from app.domains.catalog.store import DynamoCatalogStore
from app.domains.error_groups.store import DynamoErrorGroupStore
from app.domains.ingest import dependencies
from app.domains.ingest.dependencies import get_record_sink
from app.domains.ingest.firehose import log_line
from app.domains.ingest.memory import InMemoryKeyResolver, InMemoryRecordSink
from app.domains.ingest.metered_sink import stored_bytes
from app.domains.ingest.ports import Tenancy
from app.domains.projects.dependencies import get_usage_counter
from app.settings import get_settings
from tests.domains.ingest.conftest import INGEST_KEY, fixture_bytes

if TYPE_CHECKING:
    from collections.abc import Iterator

    from fastapi.testclient import TestClient
    from mypy_boto3_dynamodb.service_resource import Table

ORG_ID: Final = "01JF00000000000000000000AA"
"""An org whose usage can be counted."""

HEADERS: Final = {"Content-Type": "application/json", "Authorization": f"Bearer {INGEST_KEY}"}
"""The headers of an OTLP JSON export."""

NEARLY_FULL_BYTES: Final = 404_860
"""A filler size just under the mocked item size limit, leaving no room for another batch."""


@pytest.fixture
def resolver() -> InMemoryKeyResolver:
    """Resolve the ingest key to a real org.

    Returns:
        The resolver.
    """
    return InMemoryKeyResolver({INGEST_KEY: Tenancy(tenant_id=ORG_ID, project_id="01PROJECT", retention_days=30)})


@pytest.fixture
def production_client(
    ingest_client: TestClient, sink: InMemoryRecordSink, table: Table, monkeypatch: pytest.MonkeyPatch
) -> Iterator[TestClient]:
    """Serve ingest with the sink production builds, storing rows in memory.

    Args:
        ingest_client: The client over the ingest routes.
        sink: Where rows are stored in place of Firehose.
        table: The mocked main table, created beside the usage table.
        monkeypatch: Replaces the storage sink.

    Yields:
        The client.
    """
    del table
    get_record_sink.cache_clear()
    get_usage_counter.cache_clear()
    monkeypatch.setattr(dependencies, "build_record_sink", lambda _settings: sink)
    built = get_record_sink()
    app = ingest_client.app
    assert isinstance(app, FastAPI)
    app.dependency_overrides[get_record_sink] = lambda: built
    yield ingest_client
    get_record_sink.cache_clear()
    get_usage_counter.cache_clear()


def _counted() -> int:
    """Read the org's ingested bytes for the hours around now.

    Returns:
        The bytes.
    """
    now = datetime.now(UTC)
    totals = get_usage_counter().hourly_totals(
        parse_org_id(ORG_ID), INGEST_METER.name, now - timedelta(hours=2), now + timedelta(hours=2)
    )
    return sum(asyncio.run(totals).values())


def _occurrences() -> int:
    """Read how many error occurrences are grouped for the org.

    Returns:
        The total across its groups.
    """
    groups = asyncio.run(DynamoErrorGroupStore(repository(get_settings())).list(ORG_ID, limit=50)).items
    return sum(group.event_count for group in groups)


def _cataloged_services() -> list[str]:
    """Read the services the catalog holds for the org.

    Returns:
        Their names, in value order.
    """
    store = DynamoCatalogStore(repository(get_settings()))
    page = asyncio.run(store.list(ORG_ID, kind="service", limit=50, now_unix_nano=time.time_ns()))
    return [entry.value for entry in page.items]


def test_a_replayed_batch_is_stored_once_and_counted_once(
    production_client: TestClient, sink: InMemoryRecordSink
) -> None:
    """Every replay of a body gets the first response, and adds no rows, bytes or error occurrences."""
    body = fixture_bytes("otlp_logs.json")
    first = production_client.post("/v1/logs", content=body, headers=HEADERS)
    rows, counted, occurrences = list(sink.logs), _counted(), _occurrences()

    replays = [production_client.post("/v1/logs", content=body, headers=HEADERS) for _ in range(3)]

    assert first.status_code == 200
    assert {(replay.status_code, replay.content) for replay in replays} == {(200, first.content)}
    assert rows
    assert sink.logs == rows
    assert _counted() == counted == stored_bytes([log_line(row) for row in rows])
    assert _occurrences() == occurrences


def test_a_batch_refused_by_storage_is_stored_and_counted_once_when_retried(
    production_client: TestClient, sink: InMemoryRecordSink
) -> None:
    """A failed store does not make the retry look like a duplicate."""
    body = fixture_bytes("otlp_logs.json")
    sink.unavailable = True
    refused = production_client.post("/v1/logs", content=body, headers=HEADERS)
    sink.unavailable = False

    retried = production_client.post("/v1/logs", content=body, headers=HEADERS)

    assert (refused.status_code, retried.status_code) == (503, 200)
    assert _counted() == stored_bytes([log_line(row) for row in sink.logs]) > 0


def test_only_a_stored_batch_reaches_the_catalog(production_client: TestClient, sink: InMemoryRecordSink) -> None:
    """A refused batch records no service, and its stored retry records the one it names."""
    body = fixture_bytes("otlp_logs.json")
    sink.unavailable = True
    production_client.post("/v1/logs", content=body, headers=HEADERS)
    refused = _cataloged_services()
    sink.unavailable = False

    production_client.post("/v1/logs", content=body, headers=HEADERS)

    assert (refused, _cataloged_services()) == ([], ["checkout"])


def test_a_full_hourly_counter_refuses_the_batch(production_client: TestClient, sink: InMemoryRecordSink) -> None:
    """When the hour's counter item has no room for the batch id, nothing is stored unmetered."""
    now = datetime.now(UTC).replace(minute=0, second=0, microsecond=0)
    for hour in (now, now + timedelta(hours=1)):
        usage_repository(get_settings()).put(
            {
                "pk": f"{ORG_ID}#USAGE#{hour:%Y-%m}",
                "sk": f"COUNT#{INGEST_METER.name}#{hour:%Y-%m-%dT%H}:00:00Z",
                "value": 1,
                "batch_ids": {"x" * NEARLY_FULL_BYTES},
            }
        )

    response = production_client.post("/v1/logs", content=fixture_bytes("otlp_logs.json"), headers=HEADERS)

    assert response.status_code == 503
    assert "retry-after" in response.headers
    assert sink.logs == []
