"""The S3 object store: listing by delimiter, sizes, whole-object reads and writes, and batched deletes."""

from __future__ import annotations

import io
from typing import TYPE_CHECKING

import boto3
import pytest
from botocore.response import StreamingBody
from botocore.stub import ANY, Stubber

from app.domains.compaction.ports import ObjectStoreError, StoredObject
from app.domains.compaction.s3 import S3ObjectStore

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from mypy_boto3_s3.client import S3Client

BUCKET = "spanwake-test-telemetry"
PARTITION = "ret=30/tenant=acme/signal=logs/dt=2026-12-09/hour=07"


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
def store(client: S3Client) -> S3ObjectStore:
    """Bind a store to the stubbed client.

    Args:
        client: The stubbed client.

    Returns:
        The store.
    """
    return S3ObjectStore(BUCKET, client)


def test_children_are_common_prefixes_without_the_parent_or_slash(store: S3ObjectStore, stubber: Stubber) -> None:
    """Each common prefix under the parent comes back as its bare segment, sorted, across pages."""
    stubber.add_response(
        "list_objects_v2",
        {"CommonPrefixes": [{"Prefix": "ret=30/tenant=zeta/"}], "IsTruncated": True, "NextContinuationToken": "t"},
        {"Bucket": BUCKET, "Prefix": "ret=30/", "Delimiter": "/"},
    )
    stubber.add_response(
        "list_objects_v2",
        {"CommonPrefixes": [{"Prefix": "ret=30/tenant=acme/"}], "IsTruncated": False},
        {"Bucket": BUCKET, "Prefix": "ret=30/", "Delimiter": "/", "ContinuationToken": "t"},
    )

    assert store.list_children("ret=30") == ["tenant=acme", "tenant=zeta"]


def test_root_children_list_the_whole_bucket(store: S3ObjectStore, stubber: Stubber) -> None:
    """An empty prefix lists the bucket root."""
    stubber.add_response(
        "list_objects_v2",
        {"CommonPrefixes": [{"Prefix": "ret=90/"}, {"Prefix": "athena-results/"}]},
        {"Bucket": BUCKET, "Prefix": "", "Delimiter": "/"},
    )

    assert store.list_children("") == ["athena-results", "ret=90"]


def test_objects_are_those_directly_under_the_prefix(store: S3ObjectStore, stubber: Stubber) -> None:
    """Objects carry their full key and size, sorted by key."""
    stubber.add_response(
        "list_objects_v2",
        {"Contents": [{"Key": f"{PARTITION}/b.parquet", "Size": 20}, {"Key": f"{PARTITION}/a.parquet", "Size": 10}]},
        {"Bucket": BUCKET, "Prefix": f"{PARTITION}/", "Delimiter": "/"},
    )

    assert store.list_objects(PARTITION) == [
        StoredObject(key=f"{PARTITION}/a.parquet", size=10),
        StoredObject(key=f"{PARTITION}/b.parquet", size=20),
    ]


def test_a_failed_listing_raises_the_store_error(store: S3ObjectStore, stubber: Stubber) -> None:
    """An S3 error surfaces as an ObjectStoreError."""
    stubber.add_client_error("list_objects_v2", service_error_code="AccessDenied", http_status_code=403)

    with pytest.raises(ObjectStoreError):
        store.list_objects(PARTITION)


def test_size_reads_the_content_length(store: S3ObjectStore, stubber: Stubber) -> None:
    """A present object's size is its content length."""
    stubber.add_response("head_object", {"ContentLength": 42}, {"Bucket": BUCKET, "Key": f"{PARTITION}/a.parquet"})

    assert store.size(f"{PARTITION}/a.parquet") == 42


def test_size_of_a_missing_object_is_none(store: S3ObjectStore, stubber: Stubber) -> None:
    """A 404 answers None rather than raising."""
    stubber.add_client_error("head_object", service_error_code="404", http_status_code=404)

    assert store.size(f"{PARTITION}/gone.parquet") is None


def test_size_raises_on_other_errors(store: S3ObjectStore, stubber: Stubber) -> None:
    """A refusal other than not-found is an ObjectStoreError."""
    stubber.add_client_error("head_object", service_error_code="AccessDenied", http_status_code=403)

    with pytest.raises(ObjectStoreError):
        store.size(f"{PARTITION}/a.parquet")


def test_download_writes_the_object_body(store: S3ObjectStore, stubber: Stubber, tmp_path: Path) -> None:
    """The object's bytes land in the destination file."""
    payload = b"PAR1-data"
    stubber.add_response(
        "get_object",
        {"Body": StreamingBody(io.BytesIO(payload), len(payload))},
        {"Bucket": BUCKET, "Key": f"{PARTITION}/a.parquet"},
    )
    destination = tmp_path / "a.parquet"

    store.download(f"{PARTITION}/a.parquet", destination)

    assert destination.read_bytes() == payload


def test_download_of_a_missing_object_raises(store: S3ObjectStore, stubber: Stubber, tmp_path: Path) -> None:
    """A missing object is an ObjectStoreError."""
    stubber.add_client_error("get_object", service_error_code="NoSuchKey", http_status_code=404)

    with pytest.raises(ObjectStoreError):
        store.download(f"{PARTITION}/gone.parquet", tmp_path / "gone.parquet")


def test_upload_puts_the_file_as_one_object(store: S3ObjectStore, stubber: Stubber, tmp_path: Path) -> None:
    """The file is written with a single PutObject to the key."""
    source = tmp_path / "merged.parquet"
    source.write_bytes(b"PAR1")
    stubber.add_response("put_object", {}, {"Bucket": BUCKET, "Key": f"{PARTITION}/merged.parquet", "Body": ANY})

    store.upload(source, f"{PARTITION}/merged.parquet")


def test_a_failed_upload_raises(store: S3ObjectStore, stubber: Stubber, tmp_path: Path) -> None:
    """A refused PutObject is an ObjectStoreError."""
    source = tmp_path / "merged.parquet"
    source.write_bytes(b"PAR1")
    stubber.add_client_error("put_object", service_error_code="AccessDenied", http_status_code=403)

    with pytest.raises(ObjectStoreError):
        store.upload(source, f"{PARTITION}/merged.parquet")


def test_delete_batches_keys_by_the_service_limit(store: S3ObjectStore, stubber: Stubber) -> None:
    """More than 1,000 keys take more than one DeleteObjects call."""
    keys = [f"{PARTITION}/{index}.parquet" for index in range(1001)]
    stubber.add_response(
        "delete_objects",
        {},
        {"Bucket": BUCKET, "Delete": {"Objects": [{"Key": key} for key in keys[:1000]], "Quiet": True}},
    )
    stubber.add_response(
        "delete_objects", {}, {"Bucket": BUCKET, "Delete": {"Objects": [{"Key": keys[1000]}], "Quiet": True}}
    )

    store.delete(keys)


def test_delete_raises_when_any_key_fails(store: S3ObjectStore, stubber: Stubber) -> None:
    """A per-key error in the DeleteObjects answer is an ObjectStoreError."""
    stubber.add_response(
        "delete_objects",
        {"Errors": [{"Key": f"{PARTITION}/a.parquet", "Code": "AccessDenied"}]},
        {"Bucket": BUCKET, "Delete": {"Objects": [{"Key": f"{PARTITION}/a.parquet"}], "Quiet": True}},
    )

    with pytest.raises(ObjectStoreError):
        store.delete([f"{PARTITION}/a.parquet"])


def test_deleting_nothing_makes_no_call(store: S3ObjectStore, stubber: Stubber) -> None:
    """An empty key list calls nothing."""
    store.delete([])
    stubber.assert_no_pending_responses()
