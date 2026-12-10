"""Fixtures for the query domain: Parquet partitions on disk, a DuckDB engine over them, and a client."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Final, Literal

import duckdb
import pytest
from fastapi.testclient import TestClient

from app.domains.query.compiler import Caller, to_unix_nano
from app.domains.query.dependencies import (
    get_caller_resolver,
    get_clock,
    get_query_engine,
    get_query_registry,
    get_scan_meter,
)
from app.domains.query.duckdb_engine import DuckDBQueryEngine
from app.domains.query.memory import InMemoryCallerResolver, InMemoryQueryRegistry, InMemoryScanMeter
from app.wiring import DOMAINS, build_app

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

BASE: Final = datetime(2026, 12, 9, 7, 0, tzinfo=UTC)
"""The moment fixture data is written around."""

TENANT_A: Final = "tenant-a"
"""The tenant most tests query as."""

TENANT_B: Final = "tenant-b"
"""Another tenant, whose data must never be returned to `TENANT_A`."""

BEARER_A: Final = "token-a"
"""`TENANT_A`'s bearer token."""

BEARER_B: Final = "token-b"
"""`TENANT_B`'s bearer token."""

TRACE_ID: Final = "0af7651916cd43dd8448eb211c80319c"
"""The trace both tenants have spans under."""

_LOG_SCHEMA: Final = (
    "timestamp_unix_nano BIGINT, service VARCHAR, environment VARCHAR, severity_number INTEGER, "
    "severity_text VARCHAR, body VARCHAR, trace_id VARCHAR, span_id VARCHAR, "
    "attributes MAP(VARCHAR, VARCHAR), resource MAP(VARCHAR, VARCHAR)"
)
"""The log columns, as ingest writes them."""

_SPAN_SCHEMA: Final = (
    "timestamp_unix_nano BIGINT, duration_ns BIGINT, service VARCHAR, environment VARCHAR, trace_id VARCHAR, "
    "span_id VARCHAR, parent_span_id VARCHAR, name VARCHAR, status VARCHAR, "
    "attributes MAP(VARCHAR, VARCHAR), resource MAP(VARCHAR, VARCHAR)"
)
"""The span columns, as ingest writes them."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Log:
    """One log row to write.

    Attributes:
        at: The event time.
        body: The message.
        service: The service.
        environment: The environment.
        severity_number: The OTel severity number.
        severity_text: The severity name.
        trace_id: The trace id.
        span_id: The span id.
        attributes: The record attributes.
        resource: The resource attributes.
    """

    at: datetime
    body: str
    service: str = "checkout"
    environment: str = "production"
    severity_number: int = 9
    severity_text: str = "INFO"
    trace_id: str = ""
    span_id: str = ""
    attributes: dict[str, str] = field(default_factory=dict)
    resource: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True, slots=True, kw_only=True)
class Span:
    """One span row to write.

    Attributes:
        at: The start time.
        span_id: The span id.
        name: The operation name.
        trace_id: The trace id.
        parent_span_id: The parent span id.
        duration_ns: The duration.
        service: The service.
        status: The status code.
    """

    at: datetime
    span_id: str
    name: str
    trace_id: str = TRACE_ID
    parent_span_id: str = ""
    duration_ns: int = 1_000_000
    service: str = "checkout"
    status: str = "ok"


class Store:
    """Writes Parquet partitions in the ingest layout under one root."""

    def __init__(self, root: Path) -> None:
        """Hold the root.

        Args:
            root: The directory partitions are written under.
        """
        self.root = root
        self._files = 0

    def _write(
        self, *, tenant: str, signal: Literal["logs", "spans"], arrival: datetime, schema: str, rows: list[list[object]]
    ) -> None:
        """Write one Parquet file into the partition for its arrival hour.

        Args:
            tenant: The owning tenant.
            signal: The signal.
            arrival: The arrival time, which picks the partition.
            schema: The table schema.
            rows: The row values in schema order.
        """
        directory = self.root / f"ret=30/tenant={tenant}/signal={signal}/dt={arrival:%Y-%m-%d}/hour={arrival:%H}"
        directory.mkdir(parents=True, exist_ok=True)
        self._files += 1
        connection = duckdb.connect()
        try:
            connection.execute(f"CREATE TABLE rows ({schema})")
            width = len(rows[0])
            placeholders = ", ".join("?" for _ in range(width))
            connection.executemany(f"INSERT INTO rows VALUES ({placeholders})", rows)  # noqa: S608
            connection.table("rows").write_parquet(str(directory / f"part-{self._files}.parquet"))
        finally:
            connection.close()

    def logs(self, tenant: str, logs: list[Log], *, arrival: datetime | None = None) -> None:
        """Write log rows, partitioned by arrival time.

        Args:
            tenant: The owning tenant.
            logs: The rows.
            arrival: The arrival time, or None for the first row's event time.
        """
        rows: list[list[object]] = [
            [
                to_unix_nano(log.at),
                log.service,
                log.environment,
                log.severity_number,
                log.severity_text,
                log.body,
                log.trace_id,
                log.span_id,
                log.attributes,
                log.resource,
            ]
            for log in logs
        ]
        self._write(tenant=tenant, signal="logs", arrival=arrival or logs[0].at, schema=_LOG_SCHEMA, rows=rows)

    def spans(self, tenant: str, spans: list[Span], *, arrival: datetime | None = None) -> None:
        """Write span rows, partitioned by arrival time.

        Args:
            tenant: The owning tenant.
            spans: The rows.
            arrival: The arrival time, or None for the first row's start time.
        """
        rows: list[list[object]] = [
            [
                to_unix_nano(span.at),
                span.duration_ns,
                span.service,
                "production",
                span.trace_id,
                span.span_id,
                span.parent_span_id,
                span.name,
                span.status,
                {},
                {"service.name": span.service},
            ]
            for span in spans
        ]
        self._write(tenant=tenant, signal="spans", arrival=arrival or spans[0].at, schema=_SPAN_SCHEMA, rows=rows)


@pytest.fixture
def anyio_backend() -> str:
    """Run anyio-marked tests on asyncio only.

    Returns:
        The backend name.
    """
    return "asyncio"


@pytest.fixture
def store(tmp_path: Path) -> Store:
    """Provide an empty Parquet root.

    Args:
        tmp_path: The pytest temporary directory.

    Returns:
        The store.
    """
    return Store(tmp_path / "telemetry")


@pytest.fixture
def engine(store: Store) -> DuckDBQueryEngine:
    """Provide a DuckDB engine over the store.

    Args:
        store: The Parquet root.

    Returns:
        The engine.
    """
    return DuckDBQueryEngine(str(store.root), threads=2)


@pytest.fixture
def caller_a() -> Caller:
    """Provide `TENANT_A` as a caller.

    Returns:
        The caller.
    """
    return Caller(tenant_id=TENANT_A)


@pytest.fixture
def meter() -> InMemoryScanMeter:
    """Provide an empty scan meter.

    Returns:
        The meter.
    """
    return InMemoryScanMeter()


@pytest.fixture
def query_client(aws_credentials: None, engine: DuckDBQueryEngine, meter: InMemoryScanMeter) -> Iterator[TestClient]:
    """Serve the query domain over the DuckDB engine, with two tenants' tokens and a fixed clock.

    Args:
        aws_credentials: The package fixture that sets fake credentials and mocks AWS.
        engine: The engine.
        meter: The scan meter.

    Yields:
        A test client.
    """
    _ = aws_credentials
    app = build_app([DOMAINS["query"]])
    resolver = InMemoryCallerResolver(
        {
            BEARER_A: Caller(tenant_id=TENANT_A),
            BEARER_B: Caller(tenant_id=TENANT_B, max_range=timedelta(hours=1)),
        }
    )
    app.dependency_overrides[get_caller_resolver] = lambda: resolver
    app.dependency_overrides[get_query_engine] = lambda: engine
    app.dependency_overrides[get_scan_meter] = lambda: meter
    registry = InMemoryQueryRegistry()
    app.dependency_overrides[get_query_registry] = lambda: registry
    app.dependency_overrides[get_clock] = lambda: lambda: BASE + timedelta(hours=1)
    with TestClient(app) as client:
        yield client
