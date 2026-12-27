"""The compaction object store over the telemetry bucket.

Keys are the bucket's object keys, so the store root is the bucket root, where Firehose writes
`ret=/tenant=/signal=/dt=/hour=` partitions. Objects are read and written whole with GetObject
and PutObject: S3 makes a PutObject visible whole or not at all, which the compactor's write
order relies on.
"""

from __future__ import annotations

import shutil
from typing import TYPE_CHECKING, Final

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

from app.domains.compaction.ports import ObjectStoreError, StoredObject

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from mypy_boto3_s3.client import S3Client

DELETE_BATCH: Final = 1000
"""The most keys one DeleteObjects call accepts."""

_MISSING_CODES: Final = frozenset({"404", "NoSuchKey", "NotFound"})
"""The error codes S3 answers a lookup of an absent object with."""


def _directory(prefix: str) -> str:
    """Turn a store prefix into the S3 listing prefix of its contents.

    Args:
        prefix: The parent prefix without a trailing slash, or empty for the root.

    Returns:
        The prefix with a trailing slash, or empty for the root.
    """
    return f"{prefix}/" if prefix else ""


class S3ObjectStore:
    """Lists, reads, writes and deletes partition objects in one bucket."""

    def __init__(self, bucket: str, client: S3Client | None = None) -> None:
        """Bind the store to a bucket.

        Args:
            bucket: The telemetry bucket.
            client: The S3 client, or None to build one with standard retries.
        """
        self.bucket = bucket
        self._client = client or build_s3_client()

    def list_children(self, prefix: str) -> list[str]:
        """List the common prefixes directly under a prefix.

        Args:
            prefix: The parent prefix without a trailing slash, or empty for the root.

        Returns:
            Each child segment's name, sorted.

        Raises:
            ObjectStoreError: When the listing fails.
        """
        parent = _directory(prefix)
        children: list[str] = []
        try:
            for page in self._client.get_paginator("list_objects_v2").paginate(
                Bucket=self.bucket, Prefix=parent, Delimiter="/"
            ):
                children.extend(
                    common["Prefix"][len(parent) :].rstrip("/")
                    for common in page.get("CommonPrefixes", [])
                    if "Prefix" in common
                )
        except (BotoCoreError, ClientError) as error:
            raise ObjectStoreError(prefix) from error
        return sorted(children)

    def list_objects(self, prefix: str) -> list[StoredObject]:
        """List the objects directly under a prefix.

        Args:
            prefix: The parent prefix without a trailing slash.

        Returns:
            The objects, sorted by key.

        Raises:
            ObjectStoreError: When the listing fails.
        """
        objects: list[StoredObject] = []
        try:
            for page in self._client.get_paginator("list_objects_v2").paginate(
                Bucket=self.bucket, Prefix=_directory(prefix), Delimiter="/"
            ):
                objects.extend(
                    StoredObject(key=item["Key"], size=item.get("Size", 0))
                    for item in page.get("Contents", [])
                    if "Key" in item
                )
        except (BotoCoreError, ClientError) as error:
            raise ObjectStoreError(prefix) from error
        return sorted(objects, key=lambda stored: stored.key)

    def size(self, key: str) -> int | None:
        """Read an object's size with HeadObject.

        Args:
            key: The object's key.

        Returns:
            The size in bytes, or None when there is no such object.

        Raises:
            ObjectStoreError: When the lookup fails for any other reason.
        """
        try:
            head = self._client.head_object(Bucket=self.bucket, Key=key)
        except ClientError as error:
            if error.response.get("Error", {}).get("Code") in _MISSING_CODES:
                return None
            raise ObjectStoreError(key) from error
        except BotoCoreError as error:
            raise ObjectStoreError(key) from error
        return head["ContentLength"]

    def download(self, key: str, destination: Path) -> None:
        """Stream an object to a local file.

        Args:
            key: The object's key.
            destination: The local file to write.

        Raises:
            ObjectStoreError: When the object cannot be read.
        """
        try:
            body = self._client.get_object(Bucket=self.bucket, Key=key)["Body"]
            with destination.open("wb") as file:
                shutil.copyfileobj(body, file)
        except (BotoCoreError, ClientError, OSError) as error:
            raise ObjectStoreError(key) from error

    def upload(self, source: Path, key: str) -> None:
        """Write a local file as one object, replacing any object at the key.

        Args:
            source: The local file to read.
            key: The object's key.

        Raises:
            ObjectStoreError: When the object cannot be written.
        """
        try:
            with source.open("rb") as file:
                self._client.put_object(Bucket=self.bucket, Key=key, Body=file)
        except (BotoCoreError, ClientError, OSError) as error:
            raise ObjectStoreError(key) from error

    def delete(self, keys: Sequence[str]) -> None:
        """Delete objects in batches; a key with no object is not an error.

        Args:
            keys: The keys to delete.

        Raises:
            ObjectStoreError: When any object cannot be deleted.
        """
        for start in range(0, len(keys), DELETE_BATCH):
            batch = keys[start : start + DELETE_BATCH]
            try:
                answer = self._client.delete_objects(
                    Bucket=self.bucket,
                    Delete={"Objects": [{"Key": key} for key in batch], "Quiet": True},
                )
            except (BotoCoreError, ClientError) as error:
                raise ObjectStoreError(batch[0]) from error
            failed = [error.get("Key", "") for error in answer.get("Errors", [])]
            if failed:
                raise ObjectStoreError(", ".join(failed))


def build_s3_client() -> S3Client:
    """Build the S3 client the store uses.

    Returns:
        A client with standard retries and bounded timeouts.
    """
    client: S3Client = boto3.client(
        "s3",
        config=Config(retries={"mode": "standard", "max_attempts": 5}, connect_timeout=5, read_timeout=60),
    )
    return client
