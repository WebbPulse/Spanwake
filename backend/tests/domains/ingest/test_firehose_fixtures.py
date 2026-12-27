"""Real request bodies through the public ingest routes and the production sinks, down to the Firehose call."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Final, TypedDict

import boto3
import pytest
from botocore.stub import ANY, Stubber
from fastapi import FastAPI

from app.domains.ingest import dependencies
from app.domains.ingest.dependencies import get_record_sink
from app.domains.ingest.firehose import FirehoseRecordSink
from app.domains.ingest.memory import InMemoryKeyResolver
from app.domains.ingest.ports import Tenancy
from app.domains.projects.dependencies import get_usage_counter
from tests.domains.ingest.conftest import DSN_KEY, INGEST_KEY, SENTRY_PROJECT, fixture_bytes

if TYPE_CHECKING:
    from collections.abc import Iterator

    from fastapi.testclient import TestClient
    from mypy_boto3_dynamodb.service_resource import Table
    from mypy_boto3_firehose.client import FirehoseClient

ORG_ID: Final = "01JF00000000000000000000AA"
"""An org whose usage can be counted."""

LOGS_STREAM: Final = "spanwake-test-logs"
"""The logs delivery stream."""

SPANS_STREAM: Final = "spanwake-test-spans"
"""The spans delivery stream."""

OTLP_HEADERS: Final = {"Content-Type": "application/json", "Authorization": f"Bearer {INGEST_KEY}"}
"""The headers of an OTLP JSON export."""

SENTRY_HEADERS: Final = {"X-Sentry-Auth": f"Sentry sentry_version=7, sentry_key={DSN_KEY}"}
"""The headers of a Sentry envelope."""

ENVELOPE_URL: Final = f"/api/{SENTRY_PROJECT}/envelope/"
"""Where Sentry SDKs post envelopes."""

HEADERS: Final = {"/v1/logs": OTLP_HEADERS, "/v1/traces": OTLP_HEADERS, ENVELOPE_URL: SENTRY_HEADERS}
"""The headers each route is posted to with."""


class SentRecord(TypedDict):
    """One record of a PutRecordBatch call.

    Attributes:
        Data: The record's bytes.
    """

    Data: bytes


class SentBatch(TypedDict):
    """The parameters of a PutRecordBatch call.

    Attributes:
        DeliveryStreamName: The stream written to.
        Records: The records written.
    """

    DeliveryStreamName: str
    Records: list[SentRecord]


@pytest.fixture
def resolver() -> InMemoryKeyResolver:
    """Resolve both keys to a real org.

    Returns:
        The resolver.
    """
    return InMemoryKeyResolver(
        {
            INGEST_KEY: Tenancy(tenant_id=ORG_ID, project_id="01PROJECT", retention_days=30),
            DSN_KEY: Tenancy(
                tenant_id=ORG_ID, project_id="01PROJECT", retention_days=30, sentry_project_id=SENTRY_PROJECT
            ),
        }
    )


@pytest.fixture
def sent() -> list[SentBatch]:
    """Collect the PutRecordBatch calls made.

    Returns:
        The calls, empty at first.
    """
    return []


@pytest.fixture
def firehose_client(
    ingest_client: TestClient, table: Table, sent: list[SentBatch], monkeypatch: pytest.MonkeyPatch
) -> Iterator[TestClient]:
    """Serve ingest with the sinks production builds, over a Firehose client that accepts one record per signal.

    Args:
        ingest_client: The client over the ingest routes.
        table: The mocked main table, created beside the usage table.
        sent: Where each call's parameters are kept.
        monkeypatch: Puts the stubbed client under the storage sink.

    Yields:
        The client.
    """
    del table

    def keep(params: SentBatch, **_: object) -> None:
        """Keep one call's parameters.

        Args:
            params: The parameters.
        """
        sent.append(params)

    firehose: FirehoseClient = boto3.client("firehose", region_name="us-west-2")
    firehose.meta.events.register("provide-client-params.firehose.PutRecordBatch", keep)
    storage = FirehoseRecordSink(firehose, logs_stream=LOGS_STREAM, spans_stream=SPANS_STREAM)
    get_record_sink.cache_clear()
    get_usage_counter.cache_clear()
    monkeypatch.setattr(dependencies, "build_record_sink", lambda _settings: storage)
    built = get_record_sink()
    app = ingest_client.app
    assert isinstance(app, FastAPI)
    app.dependency_overrides[get_record_sink] = lambda: built
    with Stubber(firehose) as stubber:
        for _signal in (LOGS_STREAM, SPANS_STREAM):
            stubber.add_response(
                "put_record_batch",
                {"FailedPutCount": 0, "RequestResponses": [{"RecordId": "record-0"}]},
                {"DeliveryStreamName": ANY, "Records": ANY},
            )
        yield ingest_client
    get_record_sink.cache_clear()
    get_usage_counter.cache_clear()


@pytest.mark.parametrize(
    ("url", "fixture", "streams"),
    [
        pytest.param("/v1/logs", "otlp_logs.json", {LOGS_STREAM}, id="otlp-logs"),
        pytest.param("/v1/traces", "otlp_traces.json", {SPANS_STREAM}, id="otlp-traces"),
        pytest.param(ENVELOPE_URL, "sentry_event.envelope", {LOGS_STREAM}, id="sentry-event"),
        pytest.param(
            ENVELOPE_URL,
            "sentry_mixed.envelope",
            {LOGS_STREAM, SPANS_STREAM},
            id="sentry-transaction-and-logs",
        ),
    ],
)
def test_a_real_body_reaches_its_firehose_streams_with_its_resource(
    firehose_client: TestClient,
    sent: list[SentBatch],
    url: str,
    fixture: str,
    streams: set[str],
) -> None:
    """Every signal's rows are encoded as JSON lines, a read-only resource map included."""
    response = firehose_client.post(url, content=fixture_bytes(fixture), headers=HEADERS[url])

    assert response.status_code == 200
    assert len(sent) == len(streams)
    assert {batch["DeliveryStreamName"] for batch in sent} == streams
    for batch in sent:
        lines = [json.loads(line) for record in batch["Records"] for line in record["Data"].splitlines()]
        assert {line["tenant_id"] for line in lines} == {ORG_ID}
        assert any(line["resource"] for line in lines)
