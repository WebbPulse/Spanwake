"""The compaction function's entrypoint, the zip's `app.compaction_lambda.handler`.

EventBridge Scheduler invokes it every hour with a JSON input, and it rewrites the closed
partitions of the telemetry bucket named by `TELEMETRY_BUCKET_NAME`. No tenant deletion
tombstones exist until OBS-10 stores them, so every tenant is compacted.
"""

from __future__ import annotations

from datetime import UTC, datetime
from functools import lru_cache
from typing import TYPE_CHECKING

from webbpulse.logging import configure_logging, get_logger

from app.domains.compaction.handler import run_compaction, time_checker
from app.domains.compaction.local import InMemoryTenantTombstones
from app.domains.compaction.s3 import S3ObjectStore
from app.domains.compaction.service import Compactor
from app.settings import get_settings

if TYPE_CHECKING:
    from collections.abc import Mapping

    from app.domains.compaction.handler import CompactionSummary, LambdaContext

SERVICE_NAME = "spanwake-compaction"
"""The service name the function's logs carry."""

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
    settings = get_settings()
    if not settings.telemetry_bucket_name:
        msg = "TELEMETRY_BUCKET_NAME is not set"
        raise TelemetryBucketUnsetError(msg)
    configure_logging(service=SERVICE_NAME, environment=settings.environment)
    return Compactor(S3ObjectStore(settings.telemetry_bucket_name), InMemoryTenantTombstones())


def handler(event: Mapping[str, object], context: LambdaContext) -> CompactionSummary:
    """Compact the hours the schedule's input names, or the most recent closed ones.

    Args:
        event: The schedule's JSON input.
        context: The invocation's Lambda context.

    Returns:
        The run's summary.

    Raises:
        TelemetryBucketUnsetError: When `TELEMETRY_BUCKET_NAME` is empty.
        pydantic.ValidationError: When the input is malformed.
    """
    summary = run_compaction(event, compactor=build_compactor(), now=datetime.now(UTC), has_time=time_checker(context))
    logger.info("compaction run finished", extra={"summary": summary})
    return summary
