"""Fixtures for the query domain: Parquet partitions on disk, a DuckDB engine over them, and a client.

Rows are written the way they are stored: each fixture row becomes an ingest `LogRow` or
`SpanRow`, the Firehose sink maps it onto its stored line, and the line's stored columns are
written as Parquet under the line's own partition keys, so the query tests fail on any drift
between what the sink stores and what the compiler reads.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Annotated, Final

import duckdb
import pytest
from fastapi import Header, HTTPException, status
from fastapi.testclient import TestClient
from webbpulse.tenancy import Org, OrgContext, OrgId

from app.domains.ingest.firehose import FirehoseLine, log_line, span_line
from app.domains.ingest.rows import LogRow, SpanEvent, SpanKind, SpanLink, SpanRow, SpanStatus, partition_key
from app.domains.projects.dependencies import get_org_context
from app.domains.query.compiler import Caller, to_unix_nano
from app.domains.query.dependencies import (
    get_clock,
    get_query_engine,
    get_query_registry,
    get_scan_meter,
)
from app.domains.query.duckdb_engine import DuckDBQueryEngine
from app.domains.query.memory import InMemoryQueryRegistry, InMemoryScanMeter
from app.domains.query.page_tokens import PageTokenCodec
from app.storage_schema import DUCKDB_TABLE_COLUMNS, STORED_COLUMNS
from app.wiring import DOMAINS, build_app

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Mapping
    from pathlib import Path

BASE: Final = datetime(2026, 12, 9, 7, 0, tzinfo=UTC)
"""The moment fixture data is written around."""

TENANT_A: Final = "01JF00000000000000000000AA"
"""The tenant most tests query as."""

TENANT_B: Final = "01JF00000000000000000000BB"
"""Another tenant, whose data must never be returned to `TENANT_A`."""

BEARER_A: Final = "token-a"
"""`TENANT_A`'s bearer token."""

BEARER_B: Final = "token-b"
"""`TENANT_B`'s bearer token."""

PAGE_TOKEN_KEY: Final = "test-page-token-key"  # noqa: S105
"""The key the test engine signs page tokens under."""

TRACE_ID: Final = "0af7651916cd43dd8448eb211c80319c"
"""The trace both tenants have spans under."""

PROJECT: Final = "project"
"""The project fixture rows belong to unless a test names another."""

LEGACY_COLUMNS: Final = (
    '"timestamp" BIGINT, tenant_id VARCHAR, service VARCHAR, environment VARCHAR, severity VARCHAR, body VARCHAR, '
    "trace_id VARCHAR, span_id VARCHAR, parent_span_id VARCHAR, name VARCHAR, duration_ns BIGINT, status VARCHAR, "
    "attributes MAP(VARCHAR, VARCHAR), resource MAP(VARCHAR, VARCHAR)"
)
"""The 14 columns files were stored with before OBS-38 appended project, scope, kind, events and links."""

LEGACY_COLUMN_COUNT: Final = 14
"""How many leading stored columns `LEGACY_COLUMNS` holds."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Log:
    """One log row to write.

    Attributes:
        at: The event time.
        body: The message.
        service: The service.
        environment: The environment.
        severity_number: The OTel severity number, 0 when unspecified.
        severity_text: The severity as the source named it.
        trace_id: The trace id.
        span_id: The span id.
        attributes: The record attributes.
        resource: The resource attributes.
        project_id: The owning project.
    """

    at: datetime
    body: str
    service: str = "checkout"
    environment: str = "production"
    severity_number: int = 9
    severity_text: str = ""
    trace_id: str = ""
    span_id: str = ""
    attributes: dict[str, str] = field(default_factory=dict)
    resource: dict[str, str] = field(default_factory=dict)
    project_id: str = PROJECT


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
        project_id: The owning project.
        environment: The deployment environment.
        kind: The span kind.
        status_message: The status description.
        trace_state: The W3C trace state.
        events: The events recorded on the span.
        links: The span's links.
    """

    at: datetime
    span_id: str
    name: str
    trace_id: str = TRACE_ID
    parent_span_id: str = ""
    duration_ns: int = 1_000_000
    service: str = "checkout"
    status: SpanStatus = "ok"
    project_id: str = PROJECT
    environment: str = "production"
    kind: SpanKind = "server"
    status_message: str = ""
    trace_state: str = ""
    events: tuple[SpanEvent, ...] = ()
    links: tuple[SpanLink, ...] = ()


class Store:
    """Writes Parquet partitions in the ingest layout under one root."""

    def __init__(self, root: Path) -> None:
        """Hold the root.

        Args:
            root: The directory partitions are written under.
        """
        self.root = root
        self._files = 0

    def _write(self, lines: list[FirehoseLine], *, legacy: bool = False) -> None:
        """Write the stored columns of lines as one Parquet file under the first line's partition.

        Args:
            lines: The sink's lines, all in one partition.
            legacy: Write only the 14 columns stored before OBS-38, as files written then hold.
        """
        keys = lines[0]["partition"]
        directory = (
            self.root / f"ret={keys['ret']}/tenant={keys['tenant']}/signal={keys['signal']}"
            f"/dt={keys['dt']}/hour={keys['hour']}"
        )
        directory.mkdir(parents=True, exist_ok=True)
        self._files += 1
        stored: list[Mapping[str, object]] = list(lines)
        columns = STORED_COLUMNS[:LEGACY_COLUMN_COUNT] if legacy else STORED_COLUMNS
        rows = [[line[column.name] for column in columns] for line in stored]
        placeholders = ", ".join("?" for _ in columns)
        connection = duckdb.connect()
        try:
            connection.execute(f"CREATE TABLE rows ({LEGACY_COLUMNS if legacy else DUCKDB_TABLE_COLUMNS})")
            connection.executemany(f"INSERT INTO rows VALUES ({placeholders})", rows)  # noqa: S608
            connection.table("rows").write_parquet(str(directory / f"part-{self._files}.parquet"))
        finally:
            connection.close()

    def logs(self, tenant: str, logs: list[Log], *, arrival: datetime | None = None, legacy: bool = False) -> None:
        """Write log rows as the sink stores them, partitioned by arrival time.

        Args:
            tenant: The owning tenant.
            logs: The rows.
            arrival: The arrival time, or None for the first row's event time.
            legacy: Write only the columns stored before OBS-38.
        """
        partition = partition_key(
            retention_days=30,
            tenant_id=tenant,
            signal="logs",
            timestamp_unix_nano=to_unix_nano(arrival or logs[0].at),
        )
        self._write(
            [
                log_line(
                    LogRow(
                        tenant_id=tenant,
                        project_id=log.project_id,
                        retention_days=30,
                        partition=partition,
                        timestamp_unix_nano=to_unix_nano(log.at),
                        observed_timestamp_unix_nano=to_unix_nano(log.at),
                        service=log.service,
                        environment=log.environment,
                        severity_number=log.severity_number,
                        severity_text=log.severity_text,
                        body=log.body,
                        trace_id=log.trace_id,
                        span_id=log.span_id,
                        scope_name="",
                        scope_version="",
                        attributes=log.attributes,
                        resource=log.resource,
                    )
                )
                for log in logs
            ],
            legacy=legacy,
        )

    def spans(self, tenant: str, spans: list[Span], *, arrival: datetime | None = None, legacy: bool = False) -> None:
        """Write span rows as the sink stores them, partitioned by arrival time.

        Args:
            tenant: The owning tenant.
            spans: The rows.
            arrival: The arrival time, or None for the first row's start time.
            legacy: Write only the columns stored before OBS-38.
        """
        partition = partition_key(
            retention_days=30,
            tenant_id=tenant,
            signal="spans",
            timestamp_unix_nano=to_unix_nano(arrival or spans[0].at),
        )
        self._write(
            [
                span_line(
                    SpanRow(
                        tenant_id=tenant,
                        project_id=span.project_id,
                        retention_days=30,
                        partition=partition,
                        timestamp_unix_nano=to_unix_nano(span.at),
                        end_timestamp_unix_nano=to_unix_nano(span.at) + span.duration_ns,
                        duration_ns=span.duration_ns,
                        service=span.service,
                        environment=span.environment,
                        trace_id=span.trace_id,
                        span_id=span.span_id,
                        parent_span_id=span.parent_span_id,
                        trace_state=span.trace_state,
                        name=span.name,
                        kind=span.kind,
                        status=span.status,
                        status_message=span.status_message,
                        scope_name="checkout.http",
                        scope_version="1.4.0",
                        attributes={},
                        resource={"service.name": span.service},
                        events=span.events,
                        links=span.links,
                    )
                )
                for span in spans
            ],
            legacy=legacy,
        )


def member_of(orgs: Mapping[str, str]) -> Callable[[str, str], OrgContext]:
    """Stand in for the org directory, with one member per org, told apart by bearer token.

    Args:
        orgs: Each bearer token's org.

    Returns:
        The replacement for `get_org_context`.
    """

    def resolve(org_id: str, authorization: Annotated[str, Header()] = "") -> OrgContext:
        """Resolve the caller's membership of the path's org.

        Args:
            org_id: The org the path names.
            authorization: The request's Authorization header.

        Returns:
            The caller's viewer membership.

        Raises:
            HTTPException: 401 for an unknown token, 404 for an org the caller is not in.
        """
        own = orgs.get(authorization.removeprefix("Bearer "))
        if own is None:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED)
        if own != org_id:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)
        org = Org(org_id=OrgId(own), slug="acme", name="Acme", status="active", created_at=BASE)
        return OrgContext(org=org, user_id="user-1", role="viewer")

    return resolve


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
    return DuckDBQueryEngine(str(store.root), page_tokens=PageTokenCodec(PAGE_TOKEN_KEY), threads=2)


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
    app.dependency_overrides[get_org_context] = member_of({BEARER_A: TENANT_A, BEARER_B: TENANT_B})
    app.dependency_overrides[get_query_engine] = lambda: engine
    app.dependency_overrides[get_scan_meter] = lambda: meter
    registry = InMemoryQueryRegistry()
    app.dependency_overrides[get_query_registry] = lambda: registry
    app.dependency_overrides[get_clock] = lambda: lambda: BASE + timedelta(hours=1)
    with TestClient(app) as client:
        yield client
