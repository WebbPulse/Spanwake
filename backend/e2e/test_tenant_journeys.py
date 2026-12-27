"""Journeys through the deployed API as a throwaway tenant: ingest, metering and compaction input.

They run on staging only. A production or local run is read-only, which skips every case marked
`e2e_writes`.
"""

from __future__ import annotations

import time
from datetime import UTC, datetime
from http import HTTPStatus
from typing import TYPE_CHECKING, Final

import pytest

from e2e.tenant import fill_one_hour, logs_body

if TYPE_CHECKING:
    from collections.abc import Callable

    from e2e.tenant import Tenant

pytestmark = pytest.mark.e2e_writes

METERING_READS: Final = 10
"""How often usage is read before a missing count is a failure, or an unchanged one is believed."""

METERING_READ_SECONDS: Final = 2.0


def usage_above(tenant: Tenant, floor: int) -> int:
    """Read the org's usage until it passes a floor, allowing for an eventually consistent read.

    Args:
        tenant: The run's tenant.
        floor: The usage to pass.

    Returns:
        The last usage read, which is still at the floor when nothing was counted.
    """
    for _ in range(METERING_READS):
        used = tenant.ingested_bytes()
        if used > floor:
            return used
        time.sleep(METERING_READ_SECONDS)
    return floor


def test_a_resent_log_batch_is_accepted_again_and_metered_once(tenant: Tenant) -> None:
    """A client that resends a batch gets the same success, and the org is charged once."""
    body = logs_body([f"replayed record {index}" for index in range(3)], at=datetime.now(UTC))
    before = tenant.ingested_bytes()

    first = tenant.send_logs(body)
    assert first.status_code == HTTPStatus.OK
    counted = usage_above(tenant, before)
    assert counted > before

    second = tenant.send_logs(body)
    assert second.status_code == HTTPStatus.OK
    assert second.content == first.content
    assert usage_above(tenant, counted) == counted


def test_spaced_batches_give_compaction_a_partition_to_rewrite(tenant: Tenant, announce: Callable[[str], None]) -> None:
    """Enough separate files land in one org, signal and hour for the next compaction run."""
    before = tenant.ingested_bytes()

    def send(index: int, at: datetime) -> None:
        """Send one small batch and insist it was accepted.

        Args:
            index: The batch's number.
            at: The batch's time.
        """
        response = tenant.send_logs(logs_body([f"compaction batch {index}"], at=at))
        assert response.status_code == HTTPStatus.OK

    hour = fill_one_hour(send)

    assert usage_above(tenant, before) > before
    announce(f"Compaction input: org {tenant.org_id}, logs, hour {hour:%Y-%m-%dT%H}Z.")
