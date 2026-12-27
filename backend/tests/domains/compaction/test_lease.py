"""The S3 run lease: one holder at a time, takeover once expired, release on demand."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import boto3
import pytest
from botocore.stub import Stubber

from app.domains.compaction.lease import S3RunLease
from app.domains.compaction.ports import ObjectStoreError

if TYPE_CHECKING:
    from collections.abc import Iterator

    from mypy_boto3_s3.client import S3Client

BUCKET = "spanwake-test-telemetry"
KEY = "_leases/compaction"
TTL = timedelta(minutes=20)
NOW = datetime(2026, 12, 27, 9, 20, tzinfo=UTC)
CLAIM = {"Bucket": BUCKET, "Key": KEY, "Body": b"", "IfNoneMatch": "*"}
HEAD = {"Bucket": BUCKET, "Key": KEY}


@pytest.fixture
def client() -> S3Client:
    """Build an S3 client that never reaches AWS.

    Returns:
        The client.
    """
    built: S3Client = boto3.client("s3", region_name="us-west-2")
    return built


@pytest.fixture
def stubber(client: S3Client) -> Iterator[Stubber]:
    """Stub the client's calls, and check every stubbed call was made.

    Args:
        client: The client to stub.

    Yields:
        The active stubber.
    """
    with Stubber(client) as active:
        yield active
        active.assert_no_pending_responses()


@pytest.fixture
def lease(client: S3Client) -> S3RunLease:
    """Bind a lease to the stubbed client.

    Args:
        client: The stubbed client.

    Returns:
        The lease.
    """
    return S3RunLease(BUCKET, KEY, TTL, client)


def _held(stubber: Stubber) -> None:
    """Answer the first claim as lost because a lease exists.

    Args:
        stubber: The active stubber.
    """
    stubber.add_client_error("put_object", "PreconditionFailed", http_status_code=412, expected_params=CLAIM)


def test_a_free_lease_is_claimed(lease: S3RunLease, stubber: Stubber) -> None:
    """With no lease present the conditional put wins."""
    stubber.add_response("put_object", {"ETag": '"new"'}, CLAIM)

    assert lease.acquire(NOW) is True


def test_a_live_lease_blocks_the_run(lease: S3RunLease, stubber: Stubber) -> None:
    """A lease younger than the TTL is left alone and the run is refused."""
    _held(stubber)
    stubber.add_response("head_object", {"LastModified": NOW - timedelta(minutes=5), "ETag": '"old"'}, HEAD)

    assert lease.acquire(NOW) is False


def test_an_expired_lease_is_taken_over(lease: S3RunLease, stubber: Stubber) -> None:
    """A lease older than the TTL is replaced on its ETag."""
    _held(stubber)
    stubber.add_response("head_object", {"LastModified": NOW - timedelta(minutes=30), "ETag": '"old"'}, HEAD)
    stubber.add_response(
        "put_object", {"ETag": '"new"'}, {"Bucket": BUCKET, "Key": KEY, "Body": b"", "IfMatch": '"old"'}
    )

    assert lease.acquire(NOW) is True


def test_a_lost_takeover_race_blocks_the_run(lease: S3RunLease, stubber: Stubber) -> None:
    """When another run replaces the expired lease first, this one is refused."""
    _held(stubber)
    stubber.add_response("head_object", {"LastModified": NOW - timedelta(minutes=30), "ETag": '"old"'}, HEAD)
    stubber.add_client_error("put_object", "PreconditionFailed", http_status_code=412)

    assert lease.acquire(NOW) is False


def test_a_lease_released_between_calls_blocks_this_run(lease: S3RunLease, stubber: Stubber) -> None:
    """A lease deleted after the lost claim leaves this run to the next schedule."""
    _held(stubber)
    stubber.add_client_error("head_object", "404", http_status_code=404, expected_params=HEAD)

    assert lease.acquire(NOW) is False


def test_other_claim_errors_raise(lease: S3RunLease, stubber: Stubber) -> None:
    """A failure that is not a lost race is not mistaken for a held lease."""
    stubber.add_client_error("put_object", "AccessDenied", http_status_code=403, expected_params=CLAIM)

    with pytest.raises(ObjectStoreError):
        lease.acquire(NOW)


def test_release_deletes_the_lease(lease: S3RunLease, stubber: Stubber) -> None:
    """Releasing deletes the lease object."""
    stubber.add_response("delete_object", {}, HEAD)

    lease.release()


def test_a_failed_release_raises(lease: S3RunLease, stubber: Stubber) -> None:
    """A delete that fails surfaces as a store error."""
    stubber.add_client_error("delete_object", "AccessDenied", http_status_code=403, expected_params=HEAD)

    with pytest.raises(ObjectStoreError):
        lease.release()
