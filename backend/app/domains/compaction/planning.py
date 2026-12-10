"""Choose what to compact: which hours are closed, which partitions exist, and how files group.

Partitions are cut on arrival time and Firehose buffers for up to five minutes, so an hour only
counts as closed once a grace period has passed after it ends. Only Parquet files smaller than
the policy's small-file size are candidates, and only when a partition holds more of them than
the policy allows. Candidates are packed, in key order, into groups whose total size stays
within the target, so one group is bounded work for a single Lambda invocation. A group of
one file is never rewritten, which keeps a re-run over a compacted partition a no-op.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Final, get_args

from app.domains.ingest.rows import Signal

if TYPE_CHECKING:
    from collections.abc import Sequence

    from app.domains.compaction.ports import ObjectStore, StoredObject

MEBIBYTE: Final = 1024 * 1024
"""Bytes in one MiB."""

PARQUET_SUFFIX: Final = ".parquet"
"""The suffix of every data file, and the only files the query engine reads."""

DEFAULT_GRACE: Final = timedelta(minutes=15)
"""How long after an hour ends before it is closed: the Firehose buffer interval plus its retries."""

_RETENTION_SEGMENT: Final = re.compile(r"^ret=(?P<value>[0-9]{1,4})$")
"""A `ret=` partition segment."""

_TENANT_SEGMENT: Final = re.compile(r"^tenant=(?P<value>[A-Za-z0-9][A-Za-z0-9_-]{0,63})$")
"""A `tenant=` partition segment holding a tenant id safe to put in a path."""

_SIGNALS: Final[frozenset[str]] = frozenset(get_args(Signal))
"""The signals a `signal=` segment may name."""


@dataclass(frozen=True, slots=True, kw_only=True)
class CompactionPolicy:
    """When a partition is worth rewriting, and how large each rewritten file may grow.

    Attributes:
        min_small_files: A partition is compacted only when it holds more small files than this.
        small_file_bytes: A file smaller than this is a candidate for compaction.
        target_bytes: The most input bytes merged into one output file.
    """

    min_small_files: int = 4
    small_file_bytes: int = 64 * MEBIBYTE
    target_bytes: int = 128 * MEBIBYTE

    def __post_init__(self) -> None:
        """Refuse a policy that could never compact or could loop.

        Raises:
            ValueError: When a threshold is not positive or the small-file size exceeds the target.
        """
        if self.min_small_files < 1 or self.small_file_bytes < 1 or self.target_bytes < 1:
            msg = "compaction thresholds must be positive"
            raise ValueError(msg)
        if self.small_file_bytes > self.target_bytes:
            msg = "the small-file size must not exceed the target size"
            raise ValueError(msg)


@dataclass(frozen=True, slots=True, kw_only=True)
class Partition:
    """One `ret=/tenant=/signal=/dt=/hour=` partition.

    Attributes:
        retention: The `ret=` value, in days.
        tenant_id: The owning tenant.
        signal: The signal.
        dt: The arrival date, `YYYY-MM-DD`.
        hour: The arrival hour, two digits.
    """

    retention: str
    tenant_id: str
    signal: Signal
    dt: str
    hour: str

    @property
    def prefix(self) -> str:
        """The partition's key prefix, without a trailing slash."""
        return f"ret={self.retention}/tenant={self.tenant_id}/signal={self.signal}/dt={self.dt}/hour={self.hour}"


def _signal(segment: str) -> Signal | None:
    """Read a `signal=` segment.

    Args:
        segment: The segment.

    Returns:
        The signal, or None when the segment is not a known signal.
    """
    name, _, value = segment.partition("=")
    if name != "signal" or value not in _SIGNALS:
        return None
    return "logs" if value == "logs" else "spans"


def closed_hours(now: datetime, *, lookback_hours: int, grace: timedelta = DEFAULT_GRACE) -> tuple[datetime, ...]:
    """List the most recent closed hours, oldest first.

    Args:
        now: The current time, timezone-aware.
        lookback_hours: How many closed hours to list.
        grace: How long after an hour ends before it is closed.

    Returns:
        Each hour's start in UTC.
    """
    settled = (now - grace).astimezone(UTC).replace(minute=0, second=0, microsecond=0)
    latest = settled - timedelta(hours=1)
    return tuple(latest - timedelta(hours=offset) for offset in reversed(range(lookback_hours)))


def discover_partitions(store: ObjectStore, hours: Sequence[datetime]) -> list[Partition]:
    """Find every tenant and signal partition that exists for the given hours.

    Segments that are not a valid retention, tenant or signal are ignored, so stray prefixes
    cannot widen what is read.

    Args:
        store: The store to list.
        hours: The hours to look in, timezone-aware.

    Returns:
        Every partition that holds at least one object, in key order.
    """
    partitions: list[Partition] = []
    for retention_segment in store.list_children(""):
        retention = _RETENTION_SEGMENT.match(retention_segment)
        if retention is None:
            continue
        for tenant_segment in store.list_children(retention_segment):
            tenant = _TENANT_SEGMENT.match(tenant_segment)
            if tenant is None:
                continue
            for signal_segment in store.list_children(f"{retention_segment}/{tenant_segment}"):
                signal = _signal(signal_segment)
                if signal is None:
                    continue
                for hour in hours:
                    moment = hour.astimezone(UTC)
                    partition = Partition(
                        retention=retention["value"],
                        tenant_id=tenant["value"],
                        signal=signal,
                        dt=f"{moment:%Y-%m-%d}",
                        hour=f"{moment:%H}",
                    )
                    if store.list_objects(partition.prefix):
                        partitions.append(partition)
    return partitions


def plan_groups(objects: Sequence[StoredObject], policy: CompactionPolicy) -> tuple[tuple[StoredObject, ...], ...]:
    """Group a partition's small Parquet files into the merges worth doing.

    Args:
        objects: Every object directly under the partition.
        policy: The thresholds to apply.

    Returns:
        Each group of two or more files to merge into one, in key order; empty when the
        partition holds no more small files than the policy allows.
    """
    small = sorted(
        (
            stored
            for stored in objects
            if stored.name.endswith(PARQUET_SUFFIX) and stored.size < policy.small_file_bytes
        ),
        key=lambda stored: stored.key,
    )
    if len(small) <= policy.min_small_files:
        return ()
    groups: list[list[StoredObject]] = [[]]
    total = 0
    for stored in small:
        if groups[-1] and total + stored.size > policy.target_bytes:
            groups.append([])
            total = 0
        groups[-1].append(stored)
        total += stored.size
    return tuple(tuple(group) for group in groups if len(group) > 1)
