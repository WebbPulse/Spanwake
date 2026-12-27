"""The Firehose record sink: the stored schema, record packing, batching, partial-failure retries and selection."""

from __future__ import annotations

import asyncio
import json
from dataclasses import replace
from typing import TYPE_CHECKING, Final

import boto3
import pytest
from botocore.stub import ANY, Stubber

from app.domains.ingest.firehose import (
    DROPPED_ATTRIBUTES_KEY,
    MAX_ATTEMPTS,
    MAX_BATCH_BYTES,
    MAX_BATCH_RECORDS,
    MAX_DELAY_SECONDS,
    MAX_RECORD_BYTES,
    FirehoseDeliveryError,
    FirehoseRecordSink,
    StoredRow,
    build_record_sink,
    encode_line,
    group_batches,
    log_line,
    pack_records,
    span_line,
)
from app.domains.ingest.memory import InMemoryRecordSink
from app.domains.ingest.ports import ClientOutcome, SinkUnavailableError
from app.domains.ingest.rows import LogRow, SpanEvent, SpanLink, SpanRow, partition_key
from app.settings import Settings
from app.storage_schema import PARTITION_KEYS, STORED_COLUMN_NAMES, TENANT_COLUMN
from tests.domains.ingest.conftest import RECEIVED_UNIX_NANO

if TYPE_CHECKING:
    from collections.abc import Iterator

    from mypy_boto3_firehose.client import FirehoseClient

STORED_SCHEMA: Final = (
    "timestamp",
    "tenant_id",
    "service",
    "environment",
    "severity",
    "body",
    "trace_id",
    "span_id",
    "parent_span_id",
    "name",
    "duration_ns",
    "status",
    "attributes",
    "resource",
    "project_id",
    "trace_state",
    "kind",
    "status_message",
    "scope_name",
    "scope_version",
    "events",
    "links",
)
"""The stored schema: OBS-7's columns, the tenant named apart from its partition key (OBS-40), then OBS-38's."""

LOGS_STREAM: Final = "spanwake-test-logs"
"""The logs delivery stream the sink under test writes to."""

SPANS_STREAM: Final = "spanwake-test-spans"
"""The spans delivery stream the sink under test writes to."""

RESOURCE: Final = {"service.name": "checkout", "deployment.environment.name": "production"}
"""The resource every test row carries."""

FIREHOSE_MIN_BILLED_BYTES: Final = 5 * 1024
"""The size Firehose rounds every record up to for billing."""


def make_log(body: str = "card declined", attributes: dict[str, str] | None = None) -> LogRow:
    """Build a log row that arrived at the fixed clock reading.

    Args:
        body: The log message.
        attributes: The record attributes, or None for one small attribute.

    Returns:
        The row.
    """
    return LogRow(
        tenant_id="01TENANT",
        project_id="01PROJECT",
        retention_days=90,
        partition=partition_key(
            retention_days=90, tenant_id="01TENANT", signal="logs", timestamp_unix_nano=RECEIVED_UNIX_NANO
        ),
        timestamp_unix_nano=1_796_801_400_000_000_123,
        observed_timestamp_unix_nano=1_796_801_400_250_000_000,
        service="checkout",
        environment="production",
        severity_number=17,
        severity_text="ERROR",
        body=body,
        trace_id="5b8efff798038103d269b633813fc60c",
        span_id="eee19b7ec3c1b174",
        scope_name="checkout.payments",
        scope_version="2.1.0",
        attributes={"payment.retry": "true"} if attributes is None else attributes,
        resource=RESOURCE,
    )


def make_span() -> SpanRow:
    """Build a span row that arrived at the fixed clock reading.

    Returns:
        The row.
    """
    return SpanRow(
        tenant_id="01TENANT",
        project_id="01PROJECT",
        retention_days=30,
        partition=partition_key(
            retention_days=30, tenant_id="01TENANT", signal="spans", timestamp_unix_nano=RECEIVED_UNIX_NANO
        ),
        timestamp_unix_nano=1_796_801_400_000_000_000,
        end_timestamp_unix_nano=1_796_801_400_042_000_000,
        duration_ns=42_000_000,
        service="checkout",
        environment="production",
        trace_id="5b8efff798038103d269b633813fc60c",
        span_id="eee19b7ec3c1b174",
        parent_span_id="1a2b3c4d5e6f7a8b",
        trace_state="rojo=00f067aa0ba902b7",
        name="POST /charge",
        kind="server",
        status="error",
        status_message="card declined",
        scope_name="checkout.http",
        scope_version="2.1.0",
        attributes={"http.route": "/charge"},
        resource=RESOURCE,
        events=(
            SpanEvent(
                timestamp_unix_nano=1_796_801_400_041_000_000,
                name="exception",
                attributes={"exception.type": "CardDeclined", "exception.message": "déclinée"},
            ),
        ),
        links=(
            SpanLink(
                trace_id="0af7651916cd43dd8448eb211c80319c",
                span_id="b7ad6b7169203331",
                trace_state="congo=t61rcWkgMzE",
                attributes={"link.reason": "retry"},
            ),
        ),
    )


def split_lines(records: list[bytes]) -> list[dict[str, object]]:
    """Undo the stream's newline deaggregation and parse every line.

    Args:
        records: The record data sent.

    Returns:
        Each line, parsed.
    """
    return [json.loads(line) for record in records for line in record.splitlines()]


class Sleeper:
    """Records each backoff instead of waiting it out."""

    def __init__(self) -> None:
        """Start with no backoffs."""
        self.delays: list[float] = []

    async def __call__(self, seconds: float) -> None:
        """Record one backoff.

        Args:
            seconds: The backoff asked for.
        """
        self.delays.append(seconds)


@pytest.fixture
def firehose(aws_credentials: None) -> Iterator[tuple[FirehoseClient, Stubber]]:
    """Provide a real Firehose client whose calls a botocore Stubber answers.

    Args:
        aws_credentials: Fake credentials and region, so nothing reaches AWS.

    Yields:
        The client and its activated stubber; every queued response must be used.
    """
    _ = aws_credentials
    client: FirehoseClient = boto3.client("firehose")
    with Stubber(client) as stubber:
        yield client, stubber
        stubber.assert_no_pending_responses()


@pytest.fixture
def sleeper() -> Sleeper:
    """Provide a sleeper that records backoffs.

    Returns:
        The sleeper.
    """
    return Sleeper()


@pytest.fixture
def sink(firehose: tuple[FirehoseClient, Stubber], sleeper: Sleeper) -> FirehoseRecordSink:
    """Provide a Firehose sink over the stubbed client with the default retry policy and no jitter.

    Args:
        firehose: The stubbed client.
        sleeper: Records the backoffs.

    Returns:
        The sink.
    """
    return FirehoseRecordSink(
        firehose[0], logs_stream=LOGS_STREAM, spans_stream=SPANS_STREAM, sleep=sleeper, jitter=lambda: 1.0
    )


def batch_response(error_codes: list[str | None]) -> dict[str, object]:
    """Build a PutRecordBatch response with one entry per record.

    Args:
        error_codes: Each record's error code, or None where it was accepted.

    Returns:
        The response.
    """
    entries: list[dict[str, str]] = [
        {"RecordId": f"record-{index}"} if code is None else {"ErrorCode": code, "ErrorMessage": "try again"}
        for index, code in enumerate(error_codes)
    ]
    return {
        "FailedPutCount": sum(code is not None for code in error_codes),
        "Encrypted": True,
        "RequestResponses": entries,
    }


def expect_put(stubber: Stubber, stream: str, records: list[bytes], error_codes: list[str | None]) -> None:
    """Queue one PutRecordBatch call that must carry exactly these records.

    Args:
        stubber: The stubber.
        stream: The stream the call must name.
        records: The records it must carry, in order.
        error_codes: Each record's error code in the response, or None where it was accepted.
    """
    stubber.add_response(
        "put_record_batch",
        batch_response(error_codes),
        {"DeliveryStreamName": stream, "Records": [{"Data": record} for record in records]},
    )


def test_stored_columns_are_the_shared_schema() -> None:
    """Both signals store exactly the shared schema's columns, plus the partition keys Firehose consumes."""
    assert STORED_COLUMN_NAMES == STORED_SCHEMA
    assert tuple(StoredRow.__annotations__) == STORED_SCHEMA
    for line in (log_line(make_log()), span_line(make_span())):
        assert set(line) == {*STORED_SCHEMA, "partition"}


def test_no_stored_column_shares_a_name_with_a_partition_key() -> None:
    """A stored column named like a partition key would be refused by Glue and shadowed by DuckDB."""
    assert not set(STORED_SCHEMA) & set(PARTITION_KEYS)
    assert TENANT_COLUMN in STORED_SCHEMA
    assert tuple(log_line(make_log())["partition"]) == PARTITION_KEYS


def test_log_severity_is_the_otel_name_of_its_number() -> None:
    """A source's own severity text is replaced by the OTel name its number falls in, so filters match it."""
    line = log_line(replace(make_log(), severity_number=13, severity_text="warning"))

    assert line["severity"] == "WARN"


def test_log_severity_without_a_number_keeps_the_source_text() -> None:
    """With no severity number, the source's own text is all there is, so it is stored as given."""
    line = log_line(replace(make_log(), severity_number=0, severity_text="notice"))

    assert line["severity"] == "notice"


def test_log_line_maps_the_row_onto_the_columns() -> None:
    """A log keeps its timestamp in nanoseconds and leaves the span-only columns empty."""
    line = json.loads(encode_line(log_line(make_log())) or b"")

    assert {column: line[column] for column in STORED_SCHEMA} == {
        "timestamp": 1_796_801_400_000_000_123,
        "tenant_id": "01TENANT",
        "service": "checkout",
        "environment": "production",
        "severity": "ERROR",
        "body": "card declined",
        "trace_id": "5b8efff798038103d269b633813fc60c",
        "span_id": "eee19b7ec3c1b174",
        "parent_span_id": "",
        "name": "",
        "duration_ns": None,
        "status": "",
        "attributes": {"payment.retry": "true"},
        "resource": RESOURCE,
        "project_id": "01PROJECT",
        "trace_state": "",
        "kind": "",
        "status_message": "",
        "scope_name": "checkout.payments",
        "scope_version": "2.1.0",
        "events": "",
        "links": "",
    }


def test_span_line_maps_the_row_onto_the_columns() -> None:
    """A span fills the span columns and leaves severity and body empty."""
    line = json.loads(encode_line(span_line(make_span())) or b"")

    assert {column: line[column] for column in STORED_SCHEMA} == {
        "timestamp": 1_796_801_400_000_000_000,
        "tenant_id": "01TENANT",
        "service": "checkout",
        "environment": "production",
        "severity": "",
        "body": "",
        "trace_id": "5b8efff798038103d269b633813fc60c",
        "span_id": "eee19b7ec3c1b174",
        "parent_span_id": "1a2b3c4d5e6f7a8b",
        "name": "POST /charge",
        "duration_ns": 42_000_000,
        "status": "error",
        "attributes": {"http.route": "/charge"},
        "resource": RESOURCE,
        "project_id": "01PROJECT",
        "trace_state": "rojo=00f067aa0ba902b7",
        "kind": "server",
        "status_message": "card declined",
        "scope_name": "checkout.http",
        "scope_version": "2.1.0",
        "events": (
            '[{"timestamp_unix_nano":1796801400041000000,"name":"exception",'
            '"attributes":{"exception.type":"CardDeclined","exception.message":"déclinée"}}]'
        ),
        "links": (
            '[{"trace_id":"0af7651916cd43dd8448eb211c80319c","span_id":"b7ad6b7169203331",'
            '"trace_state":"congo=t61rcWkgMzE","attributes":{"link.reason":"retry"}}]'
        ),
    }


def test_span_fields_round_trip_through_the_record_encoding() -> None:
    """Every span field the stored columns carry decodes back from the encoded line to the row's own value."""
    row = make_span()
    line = json.loads(encode_line(span_line(row)) or b"")

    assert line["timestamp"] == row.timestamp_unix_nano
    assert line["duration_ns"] == row.duration_ns
    assert (line["tenant_id"], line["project_id"]) == (row.tenant_id, row.project_id)
    assert (line["service"], line["environment"]) == (row.service, row.environment)
    assert (line["trace_id"], line["span_id"], line["parent_span_id"]) == (
        row.trace_id,
        row.span_id,
        row.parent_span_id,
    )
    assert (line["trace_state"], line["name"], line["kind"]) == (row.trace_state, row.name, row.kind)
    assert (line["status"], line["status_message"]) == (row.status, row.status_message)
    assert (line["scope_name"], line["scope_version"]) == (row.scope_name, row.scope_version)
    assert (line["attributes"], line["resource"]) == (row.attributes, dict(row.resource))
    assert tuple(SpanEvent(**event) for event in json.loads(line["events"])) == row.events
    assert tuple(SpanLink(**link) for link in json.loads(line["links"])) == row.links


def test_log_fields_round_trip_through_the_record_encoding() -> None:
    """Every log field the stored columns carry decodes back from the encoded line to the row's own value."""
    row = make_log()
    line = json.loads(encode_line(log_line(row)) or b"")

    assert line["timestamp"] == row.timestamp_unix_nano
    assert (line["tenant_id"], line["project_id"]) == (row.tenant_id, row.project_id)
    assert (line["service"], line["environment"], line["body"]) == (row.service, row.environment, row.body)
    assert (line["trace_id"], line["span_id"]) == (row.trace_id, row.span_id)
    assert (line["scope_name"], line["scope_version"]) == (row.scope_name, row.scope_version)
    assert (line["attributes"], line["resource"]) == (row.attributes, dict(row.resource))


def test_a_span_without_events_or_links_stores_empty_arrays() -> None:
    """A span with no events or links stores `[]`, so a reader can always parse the column."""
    line = span_line(replace(make_span(), events=(), links=()))

    assert (line["events"], line["links"]) == ("[]", "[]")


def test_partition_keys_rebuild_the_arrival_prefix() -> None:
    """The partition object carries ret, tenant, signal and the arrival dt and hour, not the event time."""
    for row in (make_log(), make_span()):
        line = json.loads(encode_line(log_line(row) if isinstance(row, LogRow) else span_line(row)) or b"")
        keys = line["partition"]

        assert "/".join(f"{name}={keys[name]}" for name in ("ret", "tenant", "signal", "dt", "hour")) == row.partition
        assert (keys["dt"], keys["hour"]) == ("2026-12-09", "10")


def test_records_pack_whole_lines_well_over_the_billing_minimum() -> None:
    """Thousands of small rows pack into a few near-limit records without splitting or reordering a line."""
    lines = [encode_line(log_line(make_log(body=f"message {index}"))) or b"" for index in range(5_000)]

    records = pack_records(lines)

    assert len(records) > 1
    assert all(len(record) <= MAX_RECORD_BYTES for record in records)
    assert all(len(record) > MAX_RECORD_BYTES - max(map(len, lines)) for record in records[:-1])
    assert all(len(record) > FIREHOSE_MIN_BILLED_BYTES for record in records)
    assert all(record.endswith(b"\n") for record in records)
    assert [line["body"] for line in split_lines(records)] == [f"message {index}" for index in range(5_000)]


def test_batches_stay_within_the_record_count_and_size_limits() -> None:
    """A batch never exceeds 500 records or 4 MiB, and keeps the records in order."""
    small = [bytes([index % 256]) * 10 for index in range(1_200)]
    large = [b"x" * MAX_RECORD_BYTES for _ in range(9)]

    small_batches = group_batches(small)
    large_batches = group_batches(large)

    assert [len(batch) for batch in small_batches] == [MAX_BATCH_RECORDS, MAX_BATCH_RECORDS, 200]
    assert [record for batch in small_batches for record in batch] == small
    assert [len(batch) for batch in large_batches] == [4, 4, 1]
    assert all(sum(map(len, batch)) <= MAX_BATCH_BYTES for batch in large_batches)


def test_an_oversized_row_drops_attributes_to_fit_one_record() -> None:
    """A row past the record limit keeps the attributes that fit and counts the rest."""
    attributes = {f"key.{index}": "v" * 16 * 1024 for index in range(128)}

    encoded = encode_line(log_line(make_log(attributes=attributes)))

    assert encoded is not None
    assert len(encoded) <= MAX_RECORD_BYTES
    kept = json.loads(encoded)["attributes"]
    dropped = int(kept.pop(DROPPED_ATTRIBUTES_KEY))
    assert dropped > 0
    assert len(kept) + dropped == len(attributes)
    assert all(attributes[key] == value for key, value in kept.items())


def test_a_row_that_cannot_fit_is_dropped_and_the_rest_are_sent(
    sink: FirehoseRecordSink, firehose: tuple[FirehoseClient, Stubber]
) -> None:
    """A row whose own fields exceed the record limit is dropped rather than failing the request."""
    fits = make_log()
    stubber = firehose[1]
    expect_put(stubber, LOGS_STREAM, [encode_line(log_line(fits)) or b""], [None])

    asyncio.run(sink.write_logs([make_log(body="x" * MAX_RECORD_BYTES), fits]))


def test_rows_go_to_their_signal_stream_in_one_call(
    sink: FirehoseRecordSink, firehose: tuple[FirehoseClient, Stubber], sleeper: Sleeper
) -> None:
    """Logs and spans each land in their own stream, in one record per call when they fit."""
    logs = [make_log(body=f"message {index}") for index in range(3)]
    spans = [make_span()]
    stubber = firehose[1]
    expect_put(stubber, LOGS_STREAM, [b"".join(encode_line(log_line(row)) or b"" for row in logs)], [None])
    expect_put(stubber, SPANS_STREAM, [encode_line(span_line(spans[0])) or b""], [None])

    asyncio.run(sink.write_logs(logs))
    asyncio.run(sink.write_spans(spans))

    assert sleeper.delays == []


def test_no_rows_make_no_call(sink: FirehoseRecordSink) -> None:
    """An empty batch sends nothing; the stubber would refuse an unexpected call."""
    asyncio.run(sink.write_logs([]))
    asyncio.run(sink.write_spans([]))


def test_client_outcomes_are_logged_without_a_firehose_call(
    sink: FirehoseRecordSink, caplog: pytest.LogCaptureFixture
) -> None:
    """Outcomes have no stream yet, so each is logged and the stubber sees no call."""
    outcome = ClientOutcome(
        tenant_id="01TENANT",
        project_id="01PROJECT",
        timestamp_unix_nano=1,
        reason="invalid",
        category="log_item",
        quantity=3,
    )

    with caplog.at_level("INFO", logger="app.domains.ingest.firehose"):
        asyncio.run(sink.record_outcomes([outcome]))

    [record] = [record for record in caplog.records if record.getMessage() == "Sentry client outcome"]
    assert (record.__dict__["category"], record.__dict__["quantity"]) == ("log_item", 3)


def test_only_refused_records_are_retried(
    sink: FirehoseRecordSink, firehose: tuple[FirehoseClient, Stubber], sleeper: Sleeper
) -> None:
    """A partial failure resends just the refused records, after a backoff, and then succeeds."""
    rows = [make_log(body=f"{index}" + "x" * 400 * 1024) for index in range(6)]
    records = pack_records(encode_line(log_line(row)) or b"" for row in rows)
    assert len(records) == 3
    stubber = firehose[1]
    expect_put(stubber, LOGS_STREAM, records, [None, "ServiceUnavailableException", "InternalFailure"])
    expect_put(stubber, LOGS_STREAM, records[1:], [None, "ServiceUnavailableException"])
    expect_put(stubber, LOGS_STREAM, records[2:], [None])

    asyncio.run(sink.write_logs(rows))

    assert sleeper.delays == [0.1, 0.2]


def test_records_still_refused_after_every_retry_raise_a_typed_error(
    sink: FirehoseRecordSink, firehose: tuple[FirehoseClient, Stubber], sleeper: Sleeper
) -> None:
    """After the last attempt the refused records raise FirehoseDeliveryError, which ingest answers with 503."""
    record = encode_line(span_line(make_span())) or b""
    stubber = firehose[1]
    for _ in range(MAX_ATTEMPTS):
        expect_put(stubber, SPANS_STREAM, [record], ["ServiceUnavailableException"])

    with pytest.raises(FirehoseDeliveryError) as raised:
        asyncio.run(sink.write_spans([make_span()]))

    assert isinstance(raised.value, SinkUnavailableError)
    assert (raised.value.stream, raised.value.failed_records) == (SPANS_STREAM, 1)
    assert raised.value.error_codes == ("ServiceUnavailableException",)
    assert len(sleeper.delays) == MAX_ATTEMPTS - 1
    assert all(delay <= MAX_DELAY_SECONDS for delay in sleeper.delays)


def test_a_failed_call_raises_a_typed_error(sink: FirehoseRecordSink, firehose: tuple[FirehoseClient, Stubber]) -> None:
    """A call botocore could not complete, after its own retries, raises FirehoseDeliveryError with the AWS code."""
    firehose[1].add_client_error(
        "put_record_batch",
        service_error_code="ResourceNotFoundException",
        expected_params={"DeliveryStreamName": LOGS_STREAM, "Records": ANY},
    )

    with pytest.raises(FirehoseDeliveryError) as raised:
        asyncio.run(sink.write_logs([make_log()]))

    assert raised.value.error_codes == ("ResourceNotFoundException",)


def test_an_empty_stream_prefix_keeps_rows_in_memory() -> None:
    """Without a stream prefix the sink stays in memory."""
    assert isinstance(build_record_sink(Settings(ingest_firehose_stream_prefix="")), InMemoryRecordSink)


def test_a_stream_prefix_selects_firehose(aws_credentials: None) -> None:
    """A stream prefix selects the Firehose sink, one stream per signal."""
    _ = aws_credentials
    sink = build_record_sink(Settings(ingest_firehose_stream_prefix="spanwake-production-ingest"))

    assert isinstance(sink, FirehoseRecordSink)
    assert sink.streams == {"logs": "spanwake-production-ingest-logs", "spans": "spanwake-production-ingest-spans"}


def test_the_stream_prefix_setting_is_read_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """`INGEST_FIREHOSE_STREAM_PREFIX` is the switch, and it defaults to empty."""
    assert Settings().ingest_firehose_stream_prefix == ""
    monkeypatch.setenv("INGEST_FIREHOSE_STREAM_PREFIX", "spanwake-staging-ingest")
    assert Settings().ingest_firehose_stream_prefix == "spanwake-staging-ingest"
