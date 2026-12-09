"""FastAPI dependencies for the ingest routes, the seams later tickets swap implementations at.

The defaults are process-wide in-memory fakes. The resolver knows no keys, so an
unconfigured deployment refuses every request rather than accepting data it cannot keep.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from functools import lru_cache
from typing import TYPE_CHECKING, Final

from app.domains.ingest.memory import InMemoryKeyResolver, InMemoryRecordSink

if TYPE_CHECKING:
    from app.domains.ingest.ports import KeyResolver, RecordSink

Clock = Callable[[], int]
"""Returns the current time in Unix nanoseconds."""

FUNCTION_URL_MAX_BODY_BYTES: Final = 6_000_000
"""The Lambda function URL request payload limit."""

MAX_DECODED_BODY_BYTES: Final = 20 * 1024 * 1024
"""The decoded size past which a body is refused, as a decompression bomb guard."""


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
        An in-memory resolver with no keys, until OBS-9 provides the DynamoDB one.
    """
    return InMemoryKeyResolver()


@lru_cache(maxsize=1)
def get_record_sink() -> RecordSink:
    """Return the process-wide record sink.

    Returns:
        An in-memory sink, until OBS-7 provides the Firehose one.
    """
    return InMemoryRecordSink()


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
