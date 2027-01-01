"""The compaction function's entrypoint, the `spanwake-compaction` zip's `app.compaction_lambda.handler`.

EventBridge Scheduler invokes it every hour with a JSON input, and it rewrites the closed
partitions of the telemetry bucket named by `TELEMETRY_BUCKET_NAME`. No tenant deletion
tombstones exist until OBS-10 stores them, so every tenant is compacted. A run first claims the
bucket's run lease and skips when another run holds it, so a duplicate delivery or a manual
invoke never compacts a partition alongside the scheduled run.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from functools import lru_cache
from typing import TYPE_CHECKING

from webbpulse.logging import configure_logging, get_logger

from app.domains.compaction.handler import CompactionSummary, run_compaction, time_checker
from app.domains.compaction.lease import S3RunLease
from app.domains.compaction.local import InMemoryTenantTombstones
from app.domains.compaction.s3 import S3ObjectStore
from app.domains.compaction.service import Compactor
from app.settings import get_settings

if TYPE_CHECKING:
    from collections.abc import Mapping

    from app.domains.compaction.handler import LambdaContext

SERVICE_NAME = "spanwake-compaction"
"""The service name the function's logs carry."""

LEASE_KEY = "_leases/compaction"
"""The run lease's key; the leading underscore keeps it out of every Glue table."""

LEASE_TTL = timedelta(minutes=20)
"""How long a lease left by a run that died blocks the next; longer than the 15-minute timeout."""

logger = get_logger(__name__)


class TelemetryBucketUnsetError(RuntimeError):
    """The function runs with no telemetry bucket configured."""


@lru_cache(maxsize=1)
def build_compactor() -> Compactor:
    """Build the process-wide compactor over the configured bucket.

    Returns:
        The compactor.

    Raises:
        TelemetryBucketUnsetError: When `TELEMETRY_BUCKET_NAME` is empty.
    """
    bucket = _telemetry_bucket()
    configure_logging(service=SERVICE_NAME, environment=get_settings().environment)
    return Compactor(S3ObjectStore(bucket), InMemoryTenantTombstones())


def _telemetry_bucket() -> str:
    """Read the configured telemetry bucket.

    Returns:
        The bucket name.

    Raises:
        TelemetryBucketUnsetError: When `TELEMETRY_BUCKET_NAME` is empty.
    """
    bucket = get_settings().telemetry_bucket_name
    if not bucket:
        msg = "TELEMETRY_BUCKET_NAME is not set"
        raise TelemetryBucketUnsetError(msg)
    return bucket


@lru_cache(maxsize=1)
def build_lease() -> S3RunLease:
    """Build the process-wide run lease in the configured bucket.

    Returns:
        The lease.

    Raises:
        TelemetryBucketUnsetError: When `TELEMETRY_BUCKET_NAME` is empty.
    """
    return S3RunLease(_telemetry_bucket(), LEASE_KEY, LEASE_TTL)


def _skipped() -> CompactionSummary:
    """Summarise a run that found the lease held and did nothing.

    Returns:
        A summary with no hours and every count zero.
    """
    return CompactionSummary(
        hours=[],
        partitions=0,
        compacted=0,
        unchanged=0,
        tombstoned=0,
        failed=0,
        deferred=0,
        files_removed=0,
        files_written=0,
    )


def handler(event: Mapping[str, object], context: LambdaContext) -> CompactionSummary:
    """Compact the hours the schedule's input names, or the most recent closed ones.

    The run holds the bucket's lease throughout, and returns an empty summary at once when another
    run holds it.

    Args:
        event: The schedule's JSON input.
        context: The invocation's Lambda context.

    Returns:
        The run's summary.

    Raises:
        TelemetryBucketUnsetError: When `TELEMETRY_BUCKET_NAME` is empty.
        pydantic.ValidationError: When the input is malformed.
        ObjectStoreError: When the lease cannot be read or written.
    """
    compactor = build_compactor()
    lease = build_lease()
    if not lease.acquire(datetime.now(UTC)):
        logger.info("compaction run skipped: another run holds the lease")
        return _skipped()
    try:
        summary = run_compaction(event, compactor=compactor, now=datetime.now(UTC), has_time=time_checker(context))
    finally:
        lease.release()
    logger.info("compaction run finished", extra={"summary": summary})
    return summary
