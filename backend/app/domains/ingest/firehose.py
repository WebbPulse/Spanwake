"""The Amazon Data Firehose record sink: ingested rows as newline-delimited JSON, one stream per signal.

Each row becomes one JSON line holding the stored columns of `app.storage_schema`, which the stream converts to
Parquet, and a `partition` object its dynamic partitioning reads to build the
`ret=/tenant=/signal=/dt=/hour=` prefix. Firehose bills every record as at least 5 KB, so lines
are packed into records close to the 1,000 KiB record limit, and records into PutRecordBatch
calls of at most 500 records and 4 MiB. The stream splits each record back into lines with a
newline-delimited deaggregation processor before it extracts the partition keys.

Records Firehose reports as failed are retried alone, with bounded and jittered backoff; whatever
still fails raises `FirehoseDeliveryError`, which ingest answers with 503 and Retry-After. A
failed call is retried by botocore's standard retry mode, not here.
"""

from __future__ import annotations

import asyncio
import json
import random
from typing import TYPE_CHECKING, Final, TypedDict

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError
from webbpulse.logging import get_logger

from app.domains.ingest.memory import InMemoryRecordSink
from app.domains.ingest.ports import SinkUnavailableError
from app.domains.ingest.rows import LogRow, SpanEvent, SpanLink, SpanRow, severity_text_for

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence

    from mypy_boto3_firehose.client import FirehoseClient
    from mypy_boto3_firehose.type_defs import RecordTypeDef

    from app.domains.ingest.ports import ClientOutcome, RecordSink
    from app.domains.ingest.rows import Signal
    from app.settings import Settings

MAX_RECORD_BYTES: Final = 1_000 * 1024
"""The Firehose limit on one record's data, before base64 encoding."""

MAX_BATCH_RECORDS: Final = 500
"""The most records one PutRecordBatch call may carry."""

MAX_BATCH_BYTES: Final = 4 * 1024 * 1024
"""The most record data one PutRecordBatch call may carry."""

MAX_ATTEMPTS: Final = 4
"""How many times a batch is sent before its still-failed records raise."""

BASE_DELAY_SECONDS: Final = 0.1
"""The backoff before the first retry, doubled for each later one."""

MAX_DELAY_SECONDS: Final = 1.0
"""The longest backoff before any one retry."""

DROPPED_ATTRIBUTES_KEY: Final = "spanwake.dropped_attributes"
"""The attribute recording how many attributes were dropped to fit a row into one record."""

_DROPPED_MARKER_BYTES: Final = 64
"""Room kept for the dropped-attributes entry when a row is trimmed."""

logger: Final = get_logger(__name__)
"""This module's logger."""


class PartitionFields(TypedDict):
    """The dynamic-partitioning keys of one line, read by the stream's JQ query.

    Attributes:
        ret: The retention tier in days.
        tenant: The owning tenant.
        signal: `logs` or `spans`.
        dt: The arrival date in UTC, `YYYY-MM-DD`.
        hour: The arrival hour in UTC, two digits.
    """

    ret: str
    tenant: str
    signal: str
    dt: str
    hour: str


class StoredRow(TypedDict):
    """One row as stored, in `STORED_COLUMNS` order; a column a signal has no value for is empty or null.

    Attributes:
        timestamp: When the event happened or the span started, in Unix nanoseconds.
        tenant_id: The owning tenant, named apart from the `tenant` partition key.
        service: The resource's `service.name`.
        environment: The resource's deployment environment, or empty.
        severity: The OTel severity name, such as `WARN`, from the severity number; the source's own name when
            the number is unspecified; empty for spans.
        body: The log message, empty for spans.
        trace_id: The trace id, or empty.
        span_id: The span id, or empty.
        parent_span_id: The parent span id, empty for logs and root spans.
        name: The span's operation name, empty for logs.
        duration_ns: The span's duration, null for logs.
        status: The span status code, empty for logs.
        attributes: The record or span attributes, flattened to strings.
        resource: The resource attributes, flattened to strings.
        project_id: The owning project within the tenant.
        trace_state: The span's W3C trace state, empty for logs.
        kind: The span kind, such as `server`, empty for logs.
        status_message: The span status description, empty for logs and spans without one.
        scope_name: The instrumentation scope that emitted the row.
        scope_version: That scope's version.
        events: The span's events as a JSON array of `StoredEvent`, empty for logs.
        links: The span's links as a JSON array of `StoredLink`, empty for logs.
    """

    timestamp: int
    tenant_id: str
    service: str
    environment: str
    severity: str
    body: str
    trace_id: str
    span_id: str
    parent_span_id: str
    name: str
    duration_ns: int | None
    status: str
    attributes: Mapping[str, str]
    resource: dict[str, str]
    project_id: str
    trace_state: str
    kind: str
    status_message: str
    scope_name: str
    scope_version: str
    events: str
    links: str


class StoredEvent(TypedDict):
    """One span event inside the `events` column's JSON array.

    Attributes:
        timestamp_unix_nano: When the event happened.
        name: The event name, such as `exception`.
        attributes: The event attributes, flattened to strings.
    """

    timestamp_unix_nano: int
    name: str
    attributes: Mapping[str, str]


class StoredLink(TypedDict):
    """One span link inside the `links` column's JSON array.

    Attributes:
        trace_id: The linked trace id.
        span_id: The linked span id.
        trace_state: The linked span's W3C trace state.
        attributes: The link attributes, flattened to strings.
    """

    trace_id: str
    span_id: str
    trace_state: str
    attributes: Mapping[str, str]


class FirehoseLine(StoredRow):
    """One JSON line sent to Firehose: the stored columns plus the partition keys.

    Attributes:
        partition: The dynamic-partitioning keys, which are not stored as columns.
    """

    partition: PartitionFields


class FirehoseDeliveryError(SinkUnavailableError):
    """Firehose still refused records after every retry."""

    def __init__(self, *, stream: str, failed_records: int, error_codes: Iterable[str]) -> None:
        """Describe the refusal.

        Args:
            stream: The delivery stream that refused the records.
            failed_records: How many records were still refused.
            error_codes: The error codes Firehose or botocore gave.
        """
        self.stream = stream
        self.failed_records = failed_records
        self.error_codes = tuple(sorted(set(error_codes)))
        message = f"Firehose stream {stream} refused {failed_records} records: {', '.join(self.error_codes)}"
        super().__init__(message)


def partition_fields(partition: str) -> PartitionFields:
    """Split a row's `ret=/tenant=/signal=/dt=/hour=` prefix into its partition keys.

    Args:
        partition: The row's partition prefix, from `partition_key`.

    Returns:
        Each partition key and its value.

    Raises:
        KeyError: When the prefix lacks one of the keys.
    """
    segments = {name: value for name, _, value in (segment.partition("=") for segment in partition.split("/"))}
    return PartitionFields(
        ret=segments["ret"],
        tenant=segments["tenant"],
        signal=segments["signal"],
        dt=segments["dt"],
        hour=segments["hour"],
    )


def _json_column(value: Sequence[StoredEvent] | Sequence[StoredLink]) -> str:
    """Encode a nested value as the compact JSON text one string column holds.

    Args:
        value: The value.

    Returns:
        The JSON text.
    """
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def encode_events(events: Iterable[SpanEvent]) -> str:
    """Encode span events as the `events` column's JSON array.

    Args:
        events: The events, in recorded order.

    Returns:
        The JSON array, `[]` when there are none.
    """
    return _json_column(
        [
            StoredEvent(timestamp_unix_nano=event.timestamp_unix_nano, name=event.name, attributes=event.attributes)
            for event in events
        ]
    )


def encode_links(links: Iterable[SpanLink]) -> str:
    """Encode span links as the `links` column's JSON array.

    Args:
        links: The links, in recorded order.

    Returns:
        The JSON array, `[]` when there are none.
    """
    return _json_column(
        [
            StoredLink(
                trace_id=link.trace_id, span_id=link.span_id, trace_state=link.trace_state, attributes=link.attributes
            )
            for link in links
        ]
    )


def log_line(row: LogRow) -> FirehoseLine:
    """Map a log row onto the stored columns and its partition keys.

    Args:
        row: The log row.

    Returns:
        The line to send.
    """
    return FirehoseLine(
        timestamp=row.timestamp_unix_nano,
        tenant_id=row.tenant_id,
        service=row.service,
        environment=row.environment,
        severity=severity_text_for(row.severity_number) or row.severity_text,
        body=row.body,
        trace_id=row.trace_id,
        span_id=row.span_id,
        parent_span_id="",
        name="",
        duration_ns=None,
        status="",
        attributes=row.attributes,
        resource=dict(row.resource),
        project_id=row.project_id,
        trace_state="",
        kind="",
        status_message="",
        scope_name=row.scope_name,
        scope_version=row.scope_version,
        events="",
        links="",
        partition=partition_fields(row.partition),
    )


def span_line(row: SpanRow) -> FirehoseLine:
    """Map a span row onto the stored columns and its partition keys.

    Args:
        row: The span row.

    Returns:
        The line to send.
    """
    return FirehoseLine(
        timestamp=row.timestamp_unix_nano,
        tenant_id=row.tenant_id,
        service=row.service,
        environment=row.environment,
        severity="",
        body="",
        trace_id=row.trace_id,
        span_id=row.span_id,
        parent_span_id=row.parent_span_id,
        name=row.name,
        duration_ns=row.duration_ns,
        status=row.status,
        attributes=row.attributes,
        resource=dict(row.resource),
        project_id=row.project_id,
        trace_state=row.trace_state,
        kind=row.kind,
        status_message=row.status_message,
        scope_name=row.scope_name,
        scope_version=row.scope_version,
        events=encode_events(row.events),
        links=encode_links(row.links),
        partition=partition_fields(row.partition),
    )


def _dumps(line: Mapping[str, object]) -> bytes:
    """Encode one line as compact UTF-8 JSON ending in a newline.

    Args:
        line: The line.

    Returns:
        The encoded line; a lone surrogate becomes `?` so the stream can parse it.
    """
    return (json.dumps(line, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8", "replace")


def _trim(entries: Mapping[str, str], budget: int) -> tuple[dict[str, str], int]:
    """Keep the entries of a map, in order, that fit a byte budget.

    Args:
        entries: The map.
        budget: The most encoded bytes the kept entries may take.

    Returns:
        The kept entries and how many were dropped.
    """
    kept: dict[str, str] = {}
    used = 0
    for key, value in entries.items():
        size = len(_dumps({key: value}))
        if used + size <= budget:
            kept[key] = value
            used += size
    return kept, len(entries) - len(kept)


def encode_line(line: FirehoseLine, max_bytes: int = MAX_RECORD_BYTES) -> bytes | None:
    """Encode a line, dropping attributes when it would not fit in one record.

    Resource and record attributes each get half of what the rest of the line leaves; the
    number dropped is kept under `DROPPED_ATTRIBUTES_KEY`.

    Args:
        line: The line.
        max_bytes: The most bytes the encoded line may take.

    Returns:
        The encoded line, or None when it cannot fit even without attributes.
    """
    encoded = _dumps(line)
    if len(encoded) <= max_bytes:
        return encoded
    bare = line.copy()
    bare["attributes"] = {}
    bare["resource"] = {}
    budget = (max_bytes - len(_dumps(bare)) - _DROPPED_MARKER_BYTES) // 2
    if budget < 0:
        return None
    resource, dropped_resource = _trim(line["resource"], budget)
    attributes, dropped_attributes = _trim(line["attributes"], budget)
    attributes[DROPPED_ATTRIBUTES_KEY] = str(dropped_resource + dropped_attributes)
    bare["attributes"] = attributes
    bare["resource"] = resource
    encoded = _dumps(bare)
    return encoded if len(encoded) <= max_bytes else None


def pack_records(lines: Iterable[bytes], max_record_bytes: int = MAX_RECORD_BYTES) -> list[bytes]:
    """Pack encoded lines, in order, into as few records as fit the record limit.

    Args:
        lines: The encoded lines, each at most `max_record_bytes`.
        max_record_bytes: The most bytes one record may take.

    Returns:
        The records, each a run of whole lines.
    """
    records: list[bytes] = []
    current: list[bytes] = []
    size = 0
    for line in lines:
        if current and size + len(line) > max_record_bytes:
            records.append(b"".join(current))
            current, size = [], 0
        current.append(line)
        size += len(line)
    if current:
        records.append(b"".join(current))
    return records


def group_batches(
    records: Iterable[bytes], *, max_records: int = MAX_BATCH_RECORDS, max_bytes: int = MAX_BATCH_BYTES
) -> list[list[bytes]]:
    """Group records, in order, into PutRecordBatch calls within the count and size limits.

    Args:
        records: The records, each at most `max_bytes`.
        max_records: The most records in one call.
        max_bytes: The most record bytes in one call.

    Returns:
        The calls' records.
    """
    batches: list[list[bytes]] = []
    current: list[bytes] = []
    size = 0
    for record in records:
        if current and (len(current) == max_records or size + len(record) > max_bytes):
            batches.append(current)
            current, size = [], 0
        current.append(record)
        size += len(record)
    if current:
        batches.append(current)
    return batches


def _error_code(error: BotoCoreError | ClientError) -> str:
    """Name a botocore failure for `FirehoseDeliveryError`.

    Args:
        error: The failure.

    Returns:
        The AWS error code, or the exception's class name when there is none.
    """
    if isinstance(error, ClientError):
        return error.response.get("Error", {}).get("Code", type(error).__name__)
    return type(error).__name__


class FirehoseRecordSink:
    """Writes rows to one Firehose stream per signal, retrying the records Firehose refuses."""

    def __init__(  # noqa: PLR0913
        self,
        client: FirehoseClient,
        *,
        logs_stream: str,
        spans_stream: str,
        max_attempts: int = MAX_ATTEMPTS,
        base_delay_seconds: float = BASE_DELAY_SECONDS,
        max_delay_seconds: float = MAX_DELAY_SECONDS,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        jitter: Callable[[], float] = random.random,
    ) -> None:
        """Hold the client, the stream names and the retry policy.

        Args:
            client: The Firehose client.
            logs_stream: The delivery stream for log rows.
            spans_stream: The delivery stream for span rows.
            max_attempts: How many times a batch is sent before its still-failed records raise.
            base_delay_seconds: The backoff before the first retry, doubled for each later one.
            max_delay_seconds: The longest backoff before any one retry.
            sleep: Waits out a backoff.
            jitter: Returns a number in [0, 1) that spreads each backoff over its upper half.
        """
        self.client = client
        self.streams: dict[Signal, str] = {LogRow.signal: logs_stream, SpanRow.signal: spans_stream}
        self.max_attempts = max_attempts
        self.base_delay_seconds = base_delay_seconds
        self.max_delay_seconds = max_delay_seconds
        self._sleep = sleep
        self._jitter = jitter

    async def write_logs(self, rows: Sequence[LogRow]) -> None:
        """Send log rows to the logs stream.

        Args:
            rows: The rows.

        Raises:
            FirehoseDeliveryError: When records are still refused after every retry.
        """
        await self._write(LogRow.signal, [log_line(row) for row in rows])

    async def write_spans(self, rows: Sequence[SpanRow]) -> None:
        """Send span rows to the spans stream.

        Args:
            rows: The rows.

        Raises:
            FirehoseDeliveryError: When records are still refused after every retry.
        """
        await self._write(SpanRow.signal, [span_line(row) for row in rows])

    async def record_outcomes(self, outcomes: Sequence[ClientOutcome]) -> None:
        """Log client outcome counts, which have no delivery stream yet, without calling Firehose.

        Args:
            outcomes: The counts, one per reason and category.
        """
        for outcome in outcomes:
            logger.info(
                "Sentry client outcome",
                extra={
                    "tenant_id": outcome.tenant_id,
                    "project_id": outcome.project_id,
                    "reason": outcome.reason,
                    "category": outcome.category,
                    "quantity": outcome.quantity,
                },
            )

    async def _write(self, signal: Signal, lines: Sequence[FirehoseLine]) -> None:
        """Encode, pack and send lines to one signal's stream.

        Args:
            signal: The signal, which picks the stream.
            lines: The lines.

        Raises:
            FirehoseDeliveryError: When records are still refused after every retry.
        """
        stream = self.streams[signal]
        encoded = [line for line in map(encode_line, lines) if line is not None]
        if len(encoded) < len(lines):
            logger.warning(
                "Dropped rows too large for one Firehose record",
                extra={"stream": stream, "dropped_rows": len(lines) - len(encoded)},
            )
        for batch in group_batches(pack_records(encoded)):
            await self._put(stream, batch)

    async def _put(self, stream: str, records: Sequence[bytes]) -> None:
        """Send one batch, retrying only the records Firehose refused.

        Args:
            stream: The delivery stream.
            records: The batch's records.

        Raises:
            FirehoseDeliveryError: When the call fails, or records are still refused after every retry.
        """
        pending = list(records)
        error_codes: list[str] = []
        for attempt in range(self.max_attempts):
            if attempt:
                await self._sleep(self._delay(attempt))
            entries: list[RecordTypeDef] = [{"Data": record} for record in pending]
            try:
                response = await asyncio.to_thread(
                    self.client.put_record_batch, DeliveryStreamName=stream, Records=entries
                )
            except (BotoCoreError, ClientError) as error:
                raise FirehoseDeliveryError(
                    stream=stream, failed_records=len(pending), error_codes=[_error_code(error)]
                ) from error
            if response["FailedPutCount"] == 0:
                return
            refused = [
                (record, result)
                for record, result in zip(pending, response["RequestResponses"], strict=True)
                if "ErrorCode" in result
            ]
            pending = [record for record, _ in refused]
            error_codes = [result.get("ErrorCode", "") for _, result in refused]
        raise FirehoseDeliveryError(stream=stream, failed_records=len(pending), error_codes=error_codes)

    def _delay(self, attempt: int) -> float:
        """Pick the backoff before a retry: exponential, capped, over the upper half of the window.

        Args:
            attempt: The attempt about to be made, 1 for the first retry.

        Returns:
            The seconds to wait.
        """
        window = min(self.max_delay_seconds, self.base_delay_seconds * 2 ** (attempt - 1))
        return window / 2 + window / 2 * self._jitter()


def firehose_client() -> FirehoseClient:
    """Create a Firehose client in the ambient region, with botocore's standard retries for failed calls.

    Returns:
        The client.
    """
    client: FirehoseClient = boto3.client(
        "firehose",
        config=Config(retries={"mode": "standard", "max_attempts": 3}, connect_timeout=2, read_timeout=10),
    )
    return client


def build_record_sink(settings: Settings) -> RecordSink:
    """Choose the record sink the settings ask for.

    Args:
        settings: The settings; `ingest_firehose_stream_prefix` names the streams.

    Returns:
        A Firehose sink writing to `<prefix>-logs` and `<prefix>-spans`, or an in-memory sink
        when the prefix is empty.
    """
    prefix = settings.ingest_firehose_stream_prefix
    if not prefix:
        return InMemoryRecordSink()
    return FirehoseRecordSink(
        firehose_client(),
        logs_stream=f"{prefix}-{LogRow.signal}",
        spans_stream=f"{prefix}-{SpanRow.signal}",
    )
