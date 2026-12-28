"""Replayed bodies through the public ingest routes: stored once, counted once, never unmetered."""

from __future__ import annotations

import asyncio
import time
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Final

import pytest
from fastapi import FastAPI
from webbpulse.tenancy import parse_org_id

from app.db import repository, usage_repository
from app.domains.billing.meters import INGEST_METER
from app.domains.billing.signal_usage import DynamoSignalUsage, SignalCount, UsageSignal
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
from tests.domains.ingest.conftest import DSN_KEY, INGEST_KEY, SENTRY_PROJECT, fixture_bytes

if TYPE_CHECKING:
    from collections.abc import Iterator

    from fastapi.testclient import TestClient
    from mypy_boto3_dynamodb.service_resource import Table

ORG_ID: Final = "01JF00000000000000000000AA"
"""An org whose usage can be counted."""

OTHER_ORG_ID: Final = "01JF00000000000000000000BB"
"""Another org, with its own ingest key."""

OTHER_KEY: Final = "swk_test_fedcba9876543210"
"""The other org's ingest key."""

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
    tenancy = Tenancy(tenant_id=ORG_ID, project_id="01PROJECT", retention_days=30)
    other = replace(tenancy, tenant_id=OTHER_ORG_ID, project_id="02PROJECT")
    return InMemoryKeyResolver(
        {INGEST_KEY: tenancy, DSN_KEY: replace(tenancy, sentry_project_id=SENTRY_PROJECT), OTHER_KEY: other}
    )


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


def _signals(org_id: str = ORG_ID) -> dict[UsageSignal, SignalCount]:
    """Total an org's counts by signal for the days around now.

    Args:
        org_id: The org.

    Returns:
        The count of each signal that has one.
    """
    today = datetime.now(UTC).date()
    usage = DynamoSignalUsage(repository(get_settings()))
    days = asyncio.run(usage.daily(parse_org_id(org_id), first=today - timedelta(days=1), last=today))
    totals: dict[UsageSignal, SignalCount] = {}
    for counts in days.values():
        for signal, count in counts.items():
            totals[signal] = totals.get(signal, SignalCount()) + count
    return totals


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


def test_each_signals_bytes_add_up_to_the_billed_total(production_client: TestClient, sink: InMemoryRecordSink) -> None:
    """A batch of logs, one of spans and a Sentry envelope split into every signal and sum to the bill."""
    logs = production_client.post("/v1/logs", content=fixture_bytes("otlp_logs.json"), headers=HEADERS)
    spans = production_client.post("/v1/traces", content=fixture_bytes("otlp_traces.json"), headers=HEADERS)
    envelope = production_client.post(
        f"/api/{SENTRY_PROJECT}/envelope/?sentry_key={DSN_KEY}", content=fixture_bytes("sentry_event.envelope")
    )

    counts = _signals()
    assert (logs.status_code, spans.status_code, envelope.status_code) == (200, 200, 200)
    assert set(counts) == {"logs", "spans", "errors"}
    assert sum(count.ingested_bytes for count in counts.values()) == _counted() > 0
    assert counts["spans"].events == len(sink.spans)
    assert counts["logs"].events + counts["errors"].events == len(sink.logs)


def test_a_batch_counts_only_for_the_org_its_key_belongs_to(production_client: TestClient) -> None:
    """A body and headers naming another org change nothing: the key alone decides who is counted."""
    body = fixture_bytes("otlp_logs.json").replace(b"checkout", ORG_ID.encode())
    headers = {**HEADERS, "Authorization": f"Bearer {OTHER_KEY}", "X-Org-Id": ORG_ID}

    response = production_client.post("/v1/logs", content=body, headers=headers)

    assert response.status_code == 200
    assert _signals() == {}
    assert _signals(OTHER_ORG_ID)["errors"].events > 0


@pytest.mark.parametrize(
    ("content", "key", "status"), [(b"{", INGEST_KEY, 400), (None, "swk_test_unknown", 401)], ids=["malformed", "key"]
)
def test_a_rejected_payload_is_not_counted_by_signal(
    production_client: TestClient, content: bytes | None, key: str, status: int
) -> None:
    """A body that does not parse, or one sent with an unknown key, adds nothing."""
    body = fixture_bytes("otlp_logs.json") if content is None else content

    response = production_client.post("/v1/logs", content=body, headers={**HEADERS, "Authorization": f"Bearer {key}"})

    assert response.status_code == status
    assert _signals() == {}
