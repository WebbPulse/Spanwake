"""Journeys through the deployed API as a throwaway tenant: profile, ingest and compaction input.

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

    import httpx

    from e2e.tenant import Tenant

pytestmark = pytest.mark.e2e_writes

READS: Final = 10
"""How often an eventually consistent value is read before it is believed to be missing or unchanged."""

READ_SECONDS: Final = 2.0


def expect(otherwise: str, *, holds: bool) -> None:
    """Fail the running case unless a condition holds.

    Args:
        otherwise: What to report when it does not hold.
        holds: The condition.
    """
    if not holds:
        pytest.fail(otherwise)


def expect_accepted(response: httpx.Response) -> None:
    """Fail the running case unless a batch was accepted.

    Args:
        response: The ingest route's answer.
    """
    expect(f"POST /v1/logs answered {response.status_code}.", holds=response.status_code == HTTPStatus.OK)


def usage_above(tenant: Tenant, floor: int) -> int:
    """Read the org's usage until it passes a floor, allowing for an eventually consistent read.

    Args:
        tenant: The run's tenant.
        floor: The usage to pass.

    Returns:
        The last usage read, which is still at the floor when nothing was counted.
    """
    for _ in range(READS):
        used = tenant.ingested_bytes()
        if used > floor:
            return used
        time.sleep(READ_SECONDS)
    return floor


def test_a_signed_in_user_reads_their_own_profile_and_org(tenant: Tenant) -> None:
    """The profile route names the user who signed in and the one org they own."""
    profile = tenant.profile()
    for _ in range(READS):
        if profile.orgs:
            break
        time.sleep(READ_SECONDS)
        profile = tenant.profile()
    expect("GET /v1/me named a different user.", holds=profile.email == tenant.email)
    expect(f"GET /v1/me listed {profile.orgs}.", holds=profile.orgs == {tenant.org_id: "owner"})


def test_a_resent_log_batch_is_accepted_again_and_metered_once(tenant: Tenant) -> None:
    """A client that resends a batch gets the same success, and the org is charged once."""
    body = logs_body([f"replayed record {index}" for index in range(3)], at=datetime.now(UTC))
    before = tenant.ingested_bytes()

    first = tenant.send_logs(body)
    expect_accepted(first)
    counted = usage_above(tenant, before)
    expect(f"Usage stayed at {before} bytes after a new batch.", holds=counted > before)

    second = tenant.send_logs(body)
    expect_accepted(second)
    expect("The resent batch was answered differently.", holds=second.content == first.content)
    after = usage_above(tenant, counted)
    expect(f"The resent batch raised usage from {counted} to {after} bytes.", holds=after == counted)


def test_the_bytes_split_by_signal_add_up_to_the_metered_total(tenant: Tenant) -> None:
    """Every byte a new org is charged for is explained by a signal."""
    before = tenant.ingested_bytes()
    expect_accepted(tenant.send_logs(logs_body(["a record to split by signal"], at=datetime.now(UTC))))
    usage_above(tenant, before)
    total, split = tenant.split_bytes()
    for _ in range(READS):
        if split == total:
            break
        time.sleep(READ_SECONDS)
        total, split = tenant.split_bytes()
    expect(f"{total} bytes were metered and {split} split by signal.", holds=split == total > before)


def test_spaced_batches_give_compaction_a_partition_to_rewrite(tenant: Tenant, announce: Callable[[str], None]) -> None:
    """Enough separate files land in one org, signal and hour for the next compaction run."""
    before = tenant.ingested_bytes()

    def send(index: int, at: datetime) -> None:
        """Send one small batch and insist it was accepted.

        Args:
            index: The batch's number.
            at: The batch's time.
        """
        expect_accepted(tenant.send_logs(logs_body([f"compaction batch {index}"], at=at)))

    hour = fill_one_hour(send)

    expect(f"Usage stayed at {before} bytes after every batch.", holds=usage_above(tenant, before) > before)
    announce(f"Compaction input: org {tenant.org_id}, logs, hour {hour:%Y-%m-%dT%H}Z.")
