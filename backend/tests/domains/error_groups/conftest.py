"""Fixtures for the error group domain: row builders, stack trace fixtures and a store over mocked DynamoDB."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING, Final

import pytest

from app.db import repository
from app.domains.error_groups.store import DynamoErrorGroupStore
from app.domains.ingest.rows import LogRow, SpanEvent, SpanRow, SpanStatus, partition_key
from app.settings import get_settings

if TYPE_CHECKING:
    from collections.abc import Mapping

    from mypy_boto3_dynamodb.service_resource import Table

NOW: Final = datetime(2026, 12, 9, 10, 30, tzinfo=UTC)
"""The moment the fixtures' events happen."""

NANOS: Final = int(NOW.timestamp()) * 1_000_000_000
"""`NOW` in Unix nanoseconds."""

ORG_ID: Final = "01JF00000000000000000000AA"
"""The org the fixtures ingest for."""

OTHER_ORG_ID: Final = "01JF00000000000000000000BB"
"""Another org."""

PROJECT_ID: Final = "01JF0000000000000000000P01"
"""The project the fixtures ingest for."""

STATE_CHANGE_NANOS: Final = NANOS + 3_600 * 1_000_000_000
"""The store clock, an hour after `NOW`."""

PYTHON_TRACEBACK_V1: Final = """Traceback (most recent call last):
  File "/srv/releases/20261201-a1b2c3d/app/handlers/orders.py", line 42, in create_order
    total = pricing.total(cart)
  File "/srv/releases/20261201-a1b2c3d/app/pricing.py", line 17, in total
    return sum(item["price"] for item in cart)
  File "/usr/local/lib/python3.13/site-packages/decimal_tools/sum.py", line 8, in safe_sum
    raise KeyError(key)
KeyError: 'price'"""
"""A CPython traceback from one deployment."""

PYTHON_TRACEBACK_V2: Final = """Traceback (most recent call last):
  File "/var/task/app/handlers/orders.py", line 57, in create_order
    total = pricing.total(cart)
  File "/var/task/app/pricing.py", line 23, in total
    return sum(item["price"] for item in cart)
  File "/var/task/site-packages/decimal_tools/sum.py", line 9, in safe_sum
    raise KeyError(key)
KeyError: 'price'"""
"""The same bug in a later deployment: other paths, other line numbers."""

PYTHON_CHAINED: Final = """Traceback (most recent call last):
  File "/var/task/app/db.py", line 10, in connect
    raise OSError("refused")
OSError: refused

During handling of the above exception, another exception occurred:

Traceback (most recent call last):
  File "/var/task/app/handlers/health.py", line 5, in check
    connect()
RuntimeError: database unavailable"""
"""A chained CPython traceback; only the last traceback's frames count."""

NODE_STACK_V1: Final = """TypeError: Cannot read properties of undefined (reading 'id')
    at getUser (/app/dist/services/users.js:120:15)
    at async Router.handle (/app/dist/routes/api.js:44:9)
    at Layer.handle [as handle_request] (/app/node_modules/express/lib/router/layer.js:95:5)
    at process.processTicksAndRejections (node:internal/process/task_queues:95:5)"""
"""A Node stack trace from one build."""

NODE_STACK_V2: Final = """TypeError: Cannot read properties of undefined (reading 'id')
    at getUser (/home/deploy/releases/1734567890/dist/services/users.js:131:22)
    at async Router.handle (/home/deploy/releases/1734567890/dist/routes/api.js:47:3)
    at Layer.handle [as handle_request] (/home/deploy/releases/1734567890/node_modules/express/lib/router/layer.js:95:5)
    at process.processTicksAndRejections (node:internal/process/task_queues:95:5)"""
"""The same Node bug from another build."""

CHROME_STACK_V1: Final = """TypeError: cart.items is undefined
    at renderCart (https://app.example.com/assets/index-4f3a2b1c.js:1:2345)
    at https://app.example.com/assets/index-4f3a2b1c.js:1:9876
    at HTMLButtonElement.onClick (https://app.example.com/assets/vendor-9a8b7c6d.js:2:111)"""
"""A Chromium browser stack trace from one bundle."""

CHROME_STACK_V2: Final = """TypeError: cart.items is undefined
    at renderCart (https://app.example.com/assets/index-BXk3a9Zq.js:1:2401)
    at https://app.example.com/assets/index-BXk3a9Zq.js:1:9990
    at HTMLButtonElement.onClick (https://app.example.com/assets/vendor-7Yq2pL0w.js:2:150)"""
"""The same browser bug from the next bundle, with new hashes and offsets."""

FIREFOX_STACK: Final = """renderCart@https://app.example.com/assets/index-4f3a2b1c.js:1:2345
@https://app.example.com/assets/index-4f3a2b1c.js:1:9876
onClick/<@https://app.example.com/assets/vendor-9a8b7c6d.js:2:111"""
"""The browser bug as Firefox reports it."""


def log_row(  # noqa: PLR0913
    *,
    attributes: Mapping[str, str] | None = None,
    body: str = "",
    severity_number: int = 17,
    tenant_id: str = ORG_ID,
    project_id: str = PROJECT_ID,
    timestamp_unix_nano: int = NANOS,
) -> LogRow:
    """Build a log row.

    Args:
        attributes: The record attributes.
        body: The log body.
        severity_number: The OTel severity number.
        tenant_id: The owning tenant.
        project_id: The owning project.
        timestamp_unix_nano: When it happened.

    Returns:
        The row.
    """
    return LogRow(
        tenant_id=tenant_id,
        project_id=project_id,
        retention_days=30,
        partition=partition_key(
            retention_days=30, tenant_id=tenant_id, signal="logs", timestamp_unix_nano=timestamp_unix_nano
        ),
        timestamp_unix_nano=timestamp_unix_nano,
        observed_timestamp_unix_nano=timestamp_unix_nano,
        service="checkout",
        environment="production",
        severity_number=severity_number,
        severity_text="ERROR",
        body=body,
        trace_id="0af7651916cd43dd8448eb211c80319c",
        span_id="b7ad6b7169203331",
        scope_name="",
        scope_version="",
        attributes=dict(attributes or {}),
        resource={"service.version": "checkout@2.1.0"},
    )


def exception_log(
    exception_type: str, message: str, stacktrace: str, *, tenant_id: str = ORG_ID, project_id: str = PROJECT_ID
) -> LogRow:
    """Build an OTel exception log row.

    Args:
        exception_type: The exception type.
        message: The exception message.
        stacktrace: The stack trace text.
        tenant_id: The owning tenant.
        project_id: The owning project.

    Returns:
        The row.
    """
    attributes = {
        "exception.type": exception_type,
        "exception.message": message,
        "exception.stacktrace": stacktrace,
    }
    return log_row(
        attributes=attributes, body=f"{exception_type}: {message}", tenant_id=tenant_id, project_id=project_id
    )


def span_row(
    *,
    status: SpanStatus = "error",
    name: str = "GET /orders",
    status_message: str = "",
    exception: Mapping[str, str] | None = None,
) -> SpanRow:
    """Build a span row.

    Args:
        status: The span status.
        name: The operation name.
        status_message: The status description.
        exception: The attributes of an `exception` event, or None for no event.

    Returns:
        The row.
    """
    events = (
        ()
        if exception is None
        else (SpanEvent(timestamp_unix_nano=NANOS, name="exception", attributes=dict(exception)),)
    )
    return SpanRow(
        tenant_id=ORG_ID,
        project_id=PROJECT_ID,
        retention_days=30,
        partition=partition_key(retention_days=30, tenant_id=ORG_ID, signal="spans", timestamp_unix_nano=NANOS),
        timestamp_unix_nano=NANOS,
        end_timestamp_unix_nano=NANOS + 1_000,
        duration_ns=1_000,
        service="orders",
        environment="production",
        trace_id="0af7651916cd43dd8448eb211c80319c",
        span_id="b7ad6b7169203331",
        parent_span_id="",
        trace_state="",
        name=name,
        kind="server",
        status=status,
        status_message=status_message,
        scope_name="",
        scope_version="",
        attributes={},
        resource={},
        events=events,
        links=(),
    )


@pytest.fixture
def group_store(table: Table) -> DynamoErrorGroupStore:
    """Provide the error group store over the mocked main table.

    Args:
        table: The mocked main table.

    Returns:
        The store, its clock fixed at `STATE_CHANGE_NANOS`.
    """
    del table
    return DynamoErrorGroupStore(repository(get_settings()), clock=lambda: STATE_CHANGE_NANOS)
