"""Recording an ingest batch's catalog sightings, at most one write per value per hour.

Each Lambda keeps the hour it last wrote every value in, so a value that arrives in every batch
costs one DynamoDB write an hour per warm Lambda rather than one per batch. The memory is
bounded: past `MAX_REMEMBERED` values the least recently written is forgotten, which at worst
costs a repeat write. A failed write is not remembered, so the next batch tries again, and a
batch writes at most `MAX_WRITES_PER_BATCH` values, leaving the rest to later batches.
"""

from __future__ import annotations

import asyncio
import time
from collections import OrderedDict
from typing import TYPE_CHECKING, Final, Protocol

from botocore.exceptions import BotoCoreError, ClientError
from webbpulse.dynamodb import DynamoError
from webbpulse.logging import get_logger

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable

    from app.domains.catalog.models import CatalogKind, CatalogSighting

logger: Final = get_logger(__name__)
"""This module's logger."""

NANOS_PER_HOUR: Final = 3_600 * 1_000_000_000
"""Nanoseconds in one hour."""

MAX_REMEMBERED: Final = 50_000
"""The most values one Lambda remembers writing."""

MAX_WRITES_PER_BATCH: Final = 200
"""The most catalog writes one ingest batch makes."""

WRITE_CONCURRENCY: Final = 8
"""The most catalog writes one batch has in flight at once."""

type _Remembered = tuple[str, CatalogKind, str, str]
"""A value's identity in the write memory: org, kind, service and value."""


class CatalogWriter(Protocol):
    """Where catalog sightings are written."""

    async def upsert(self, sighting: CatalogSighting, *, seen_unix_nano: int) -> None:
        """Record that a value was seen.

        Args:
            sighting: The sighting.
            seen_unix_nano: When it was seen.
        """
        ...


class CatalogRecorder:
    """Writes catalog sightings through a writer, skipping values already written this hour."""

    def __init__(self, writer: CatalogWriter, clock: Callable[[], int] = time.time_ns) -> None:
        """Bind the recorder to a writer.

        Args:
            writer: Where sightings are written.
            clock: The current time in Unix nanoseconds, which stamps each sighting.
        """
        self._writer = writer
        self._clock = clock
        self._written: OrderedDict[_Remembered, int] = OrderedDict()

    def _due(self, sightings: Iterable[CatalogSighting], hour: int) -> list[CatalogSighting]:
        """Pick the sightings not yet written this hour, at most `MAX_WRITES_PER_BATCH` of them.

        Args:
            sightings: The batch's sightings.
            hour: The current hour, in hours since the epoch.

        Returns:
            The sightings to write, in a stable order.
        """
        due = [
            sighting
            for sighting in sightings
            if self._written.get((sighting.org_id, sighting.kind, sighting.service, sighting.value)) != hour
        ]
        due.sort(key=lambda sighting: (sighting.org_id, sighting.kind, sighting.service, sighting.value))
        return due[:MAX_WRITES_PER_BATCH]

    def _remember(self, sighting: CatalogSighting, hour: int) -> None:
        """Remember that a value was written this hour, forgetting the oldest past the bound.

        Args:
            sighting: The written sighting.
            hour: The current hour, in hours since the epoch.
        """
        key = (sighting.org_id, sighting.kind, sighting.service, sighting.value)
        self._written[key] = hour
        self._written.move_to_end(key)
        while len(self._written) > MAX_REMEMBERED:
            self._written.popitem(last=False)

    async def record(self, sightings: Iterable[CatalogSighting]) -> None:
        """Write a batch's sightings that are due, logging and skipping any write that fails.

        Args:
            sightings: The batch's sightings.
        """
        now = self._clock()
        hour = now // NANOS_PER_HOUR
        due = self._due(sightings, hour)
        if not due:
            return
        gate = asyncio.Semaphore(WRITE_CONCURRENCY)

        async def write(sighting: CatalogSighting) -> None:
            """Write one sighting under the concurrency gate and remember it once written.

            Args:
                sighting: The sighting.
            """
            async with gate:
                try:
                    await self._writer.upsert(sighting, seen_unix_nano=now)
                except (BotoCoreError, ClientError, DynamoError):
                    logger.warning("Could not record a catalog entry for an ingest batch", exc_info=True)
                    return
            self._remember(sighting, hour)

        await asyncio.gather(*(write(sighting) for sighting in due))
