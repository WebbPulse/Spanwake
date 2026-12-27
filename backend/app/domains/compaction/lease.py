"""A run lease that keeps two compaction runs from working the bucket at once.

The lease is one empty object in the telemetry bucket, claimed with S3 conditional writes: a
PutObject with `If-None-Match: *` succeeds for exactly one caller while no lease exists, and an
expired lease is taken over with `If-Match` on its ETag, which again only one caller wins. The
holder deletes the lease when its run ends; a run that dies without deleting it leaves a lease
that expires after `ttl`, which must exceed the function's timeout.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

from botocore.exceptions import BotoCoreError, ClientError

from app.domains.compaction.ports import ObjectStoreError
from app.domains.compaction.s3 import build_s3_client

if TYPE_CHECKING:
    from datetime import datetime, timedelta

    from mypy_boto3_s3.client import S3Client

_LOST_RACE_CODES: Final = frozenset({"PreconditionFailed", "ConditionalRequestConflict", "412", "409"})
"""The error codes S3 answers a conditional write that another caller won."""

_MISSING_CODES: Final = frozenset({"404", "NoSuchKey", "NotFound"})
"""The error codes S3 answers a lookup of an absent object with."""


def _code(error: ClientError) -> str:
    """Read the error code of a failed S3 call.

    Args:
        error: The client error.

    Returns:
        The code, or empty when S3 sent none.
    """
    return str(error.response.get("Error", {}).get("Code", ""))


class S3RunLease:
    """Claims and releases the single compaction run lease."""

    def __init__(self, bucket: str, key: str, ttl: timedelta, client: S3Client | None = None) -> None:
        """Bind the lease to its object.

        Args:
            bucket: The telemetry bucket.
            key: The lease object's key.
            ttl: How long an unreleased lease blocks other runs.
            client: The S3 client, or None to build one with standard retries.
        """
        self.bucket = bucket
        self.key = key
        self.ttl = ttl
        self._client = client or build_s3_client()

    def acquire(self, now: datetime) -> bool:
        """Claim the lease, taking over one that has expired.

        Args:
            now: The current time, timezone-aware.

        Returns:
            True when this caller holds the lease, False when another run does.

        Raises:
            ObjectStoreError: When S3 fails for any other reason.
        """
        try:
            self._client.put_object(Bucket=self.bucket, Key=self.key, Body=b"", IfNoneMatch="*")
        except ClientError as error:
            if _code(error) not in _LOST_RACE_CODES:
                raise ObjectStoreError(str(error)) from error
        except BotoCoreError as error:
            raise ObjectStoreError(str(error)) from error
        else:
            return True
        return self._take_over_expired(now)

    def _take_over_expired(self, now: datetime) -> bool:
        """Replace the existing lease when it is older than the TTL.

        Args:
            now: The current time, timezone-aware.

        Returns:
            True when this caller replaced an expired lease.

        Raises:
            ObjectStoreError: When S3 fails other than by a lost race.
        """
        try:
            head = self._client.head_object(Bucket=self.bucket, Key=self.key)
            if now - head["LastModified"] < self.ttl:
                return False
            self._client.put_object(Bucket=self.bucket, Key=self.key, Body=b"", IfMatch=head["ETag"])
        except ClientError as error:
            if _code(error) in _LOST_RACE_CODES | _MISSING_CODES:
                return False
            raise ObjectStoreError(str(error)) from error
        except BotoCoreError as error:
            raise ObjectStoreError(str(error)) from error
        return True

    def release(self) -> None:
        """Delete the lease so the next run need not wait for it to expire.

        Raises:
            ObjectStoreError: When the delete fails.
        """
        try:
            self._client.delete_object(Bucket=self.bucket, Key=self.key)
        except (BotoCoreError, ClientError) as error:
            raise ObjectStoreError(str(error)) from error
