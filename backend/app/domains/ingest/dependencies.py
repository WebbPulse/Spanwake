"""FastAPI dependencies for the ingest routes, the seams later tickets swap implementations at.

The resolver reads the project ingest keys the projects domain mints, so an unknown key is
refused. The sink writes to Firehose when the settings name its streams, and keeps rows in
memory otherwise; either way each batch is stored once and counted on the shared usage counters.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from functools import lru_cache
from typing import Annotated, Final

from fastapi import Depends

from app.db import repository
from app.domains.billing.signal_usage import DynamoSignalUsage
from app.domains.catalog.recorder import CatalogRecorder
from app.domains.catalog.store import DynamoCatalogStore
from app.domains.error_groups.store import DynamoErrorGroupStore
from app.domains.ingest.batch_claims import BatchClaims
from app.domains.ingest.catalog_sink import CatalogSink
from app.domains.ingest.error_grouping_sink import ErrorGroupingSink
from app.domains.ingest.firehose import build_record_sink
from app.domains.ingest.metered_sink import MeteredRecordSink
from app.domains.ingest.ports import KeyResolver, RecordSink  # noqa: TC001
from app.domains.projects.dependencies import build_key_resolver, get_usage_counter
from app.settings import get_settings

Clock = Callable[[], int]
"""Returns the current time in Unix nanoseconds."""

FUNCTION_URL_MAX_BODY_BYTES: Final = 6_000_000
"""The Lambda function URL request payload limit."""

MAX_DECODED_BODY_BYTES: Final = 20 * 1024 * 1024
"""The decoded size past which a body is refused, as a decompression bomb guard."""

MAX_ITEMS_PER_REQUEST: Final = 10_000
"""The most log records or spans one request may carry before it is refused whole."""

MAX_ATTRIBUTES_PER_ITEM: Final = 128
"""The most attributes kept on one record, span, event, link or resource; the rest are dropped."""

MAX_ATTRIBUTE_VALUE_BYTES: Final = 16 * 1024
"""The UTF-8 length past which an attribute value is truncated."""

MAX_LOG_BODY_BYTES: Final = 16 * 1024
"""The UTF-8 length past which a log body, structured bodies after JSON encoding, is truncated."""

MAX_EVENTS_PER_SPAN: Final = 128
"""The most events kept on one span; the rest are dropped."""

MAX_LINKS_PER_SPAN: Final = 128
"""The most links kept on one span; the rest are dropped."""

MAX_ROW_BYTES_PER_REQUEST: Final = 64 * 1024 * 1024
"""The most attribute and log body bytes the rows of one request may carry before it is refused whole.

A resource's attributes count once for every row under it, since storage writes them on each
row; this bounds what a small resource repeated across many rows can amplify into.
"""


@dataclass(frozen=True, slots=True, kw_only=True)
class IngestLimits:
    """Size caps applied to every ingest request.

    Attributes:
        max_body_bytes: The most raw bytes accepted.
        max_decoded_bytes: The most bytes accepted after undoing the content encoding.
    """

    max_body_bytes: int = FUNCTION_URL_MAX_BODY_BYTES
    max_decoded_bytes: int = MAX_DECODED_BODY_BYTES


@lru_cache(maxsize=1)
def get_key_resolver() -> KeyResolver:
    """Return the process-wide key resolver.

    Returns:
        The resolver over the projects domain's ingest keys.
    """
    return build_key_resolver()


@lru_cache(maxsize=1)
def get_record_sink() -> RecordSink:
    """Return the process-wide record sink.

    Returns:
        The Firehose sink when `INGEST_FIREHOSE_STREAM_PREFIX` is set, otherwise an in-memory
        sink, with each stored batch's errors grouped and its services, environments and operations
        recorded in the catalog. Metering wraps them all, so a repeated batch is neither stored,
        counted, grouped nor recorded again.
    """
    settings = get_settings()
    repo = repository(settings)
    grouping = ErrorGroupingSink(build_record_sink(settings), DynamoErrorGroupStore(repo))
    cataloged = CatalogSink(grouping, CatalogRecorder(DynamoCatalogStore(repo)))
    return MeteredRecordSink(cataloged, get_usage_counter(), BatchClaims(repo), DynamoSignalUsage(repo))


def get_limits() -> IngestLimits:
    """Return the size caps for ingest requests.

    Returns:
        The default caps.
    """
    return IngestLimits()


def get_clock() -> Clock:
    """Return the clock that stamps rows arriving without a timestamp.

    Returns:
        The wall clock in Unix nanoseconds.
    """
    return time.time_ns


@dataclass(frozen=True, slots=True, kw_only=True)
class IngestServices:
    """Everything an ingest route needs, resolved from the individual dependencies.

    Attributes:
        resolver: The key resolver.
        sink: Where rows and outcomes go.
        limits: The size caps.
        clock: The clock for items without a timestamp.
    """

    resolver: KeyResolver
    sink: RecordSink
    limits: IngestLimits
    clock: Clock


def get_services(
    resolver: Annotated[KeyResolver, Depends(get_key_resolver)],
    sink: Annotated[RecordSink, Depends(get_record_sink)],
    limits: Annotated[IngestLimits, Depends(get_limits)],
    clock: Annotated[Clock, Depends(get_clock)],
) -> IngestServices:
    """Bundle the ingest dependencies, each of which tests can still override alone.

    Args:
        resolver: The key resolver.
        sink: Where rows and outcomes go.
        limits: The size caps.
        clock: The clock for items without a timestamp.

    Returns:
        The bundle.
    """
    return IngestServices(resolver=resolver, sink=sink, limits=limits, clock=clock)
