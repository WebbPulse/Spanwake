"""The grouping sink: groups only what the wrapped sink accepted, and never fails ingest over a group write."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

import pytest
from botocore.exceptions import ClientError

from app.domains.ingest.error_grouping_sink import ErrorGroupingSink
from app.domains.ingest.memory import InMemoryRecordSink
from app.domains.ingest.ports import SinkUnavailableError
from tests.domains.error_groups.conftest import (
    ORG_ID,
    PYTHON_TRACEBACK_V1,
    exception_log,
    log_row,
    span_row,
)

if TYPE_CHECKING:
    from collections.abc import Sequence

    from app.domains.error_groups.models import GroupUpdate
    from app.domains.error_groups.store import DynamoErrorGroupStore


class FailingStore:
    """A group store whose writes fail as DynamoDB would."""

    async def record(self, updates: Sequence[GroupUpdate]) -> None:
        """Fail.

        Args:
            updates: The updates.

        Raises:
            ClientError: Always.
        """
        del updates
        raise ClientError({"Error": {"Code": "ProvisionedThroughputExceededException"}}, "UpdateItem")


def test_accepted_errors_are_grouped_and_rows_written(group_store: DynamoErrorGroupStore) -> None:
    """Errors among accepted logs and failed spans are counted; other rows only pass through."""
    inner = InMemoryRecordSink()
    sink = ErrorGroupingSink(inner, group_store)
    error = exception_log("KeyError", "'price'", PYTHON_TRACEBACK_V1)
    asyncio.run(sink.write_logs([error, log_row(body="fine", severity_number=9)]))
    asyncio.run(sink.write_spans([span_row(status_message="upstream 503"), span_row(status="ok")]))
    assert len(inner.logs) == 2
    assert len(inner.spans) == 2
    groups = asyncio.run(group_store.list(ORG_ID, limit=50)).items
    assert sorted(group.signal for group in groups) == ["logs", "spans"]


def test_a_refused_batch_is_not_grouped(group_store: DynamoErrorGroupStore) -> None:
    """When the sink refuses a batch the sender will retry, nothing is counted."""
    inner = InMemoryRecordSink()
    inner.unavailable = True
    sink = ErrorGroupingSink(inner, group_store)
    with pytest.raises(SinkUnavailableError):
        asyncio.run(sink.write_logs([exception_log("KeyError", "'price'", PYTHON_TRACEBACK_V1)]))
    assert asyncio.run(group_store.list(ORG_ID, limit=50)).items == []


def test_a_failed_group_write_does_not_fail_ingest() -> None:
    """A group store failure is logged and the batch still succeeds."""
    inner = InMemoryRecordSink()
    sink = ErrorGroupingSink(inner, FailingStore())  # pyright: ignore[reportArgumentType]
    asyncio.run(sink.write_logs([exception_log("KeyError", "'price'", PYTHON_TRACEBACK_V1)]))
    assert len(inner.logs) == 1
