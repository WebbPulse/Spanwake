"""The catalog recorder writes each value at most once an hour, and retries a failed write."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

from botocore.exceptions import ClientError

from app.domains.catalog.extraction import sightings
from app.domains.catalog.recorder import MAX_WRITES_PER_BATCH, CatalogRecorder
from tests.domains.catalog.conftest import HOUR, NANOS, FakeClock, span

if TYPE_CHECKING:
    from app.domains.catalog.models import CatalogSighting


class RecordingWriter:
    """A writer that keeps every write and can be made to fail.

    Attributes:
        writes: Each written sighting and the time it was stamped with.
        failing: Whether the next writes raise.
    """

    def __init__(self) -> None:
        """Start with no writes."""
        self.writes: list[tuple[CatalogSighting, int]] = []
        self.failing = False

    async def upsert(self, sighting: CatalogSighting, *, seen_unix_nano: int) -> None:
        """Keep a write, or fail it.

        Args:
            sighting: The sighting.
            seen_unix_nano: When it was seen.

        Raises:
            ClientError: While `failing` is set.
        """
        if self.failing:
            raise ClientError({"Error": {"Code": "ProvisionedThroughputExceededException"}}, "UpdateItem")
        self.writes.append((sighting, seen_unix_nano))


def test_a_value_is_written_once_per_hour() -> None:
    """Many batches in one hour cost one write per value; the next hour writes again."""
    writer = RecordingWriter()
    clock = FakeClock()
    recorder = CatalogRecorder(writer, clock)
    batch = sightings([span()])
    for _ in range(50):
        asyncio.run(recorder.record(batch))
    assert len(writer.writes) == 3
    assert {seen for _, seen in writer.writes} == {NANOS}
    clock.now += HOUR
    asyncio.run(recorder.record(batch))
    assert len(writer.writes) == 6


def test_a_new_value_is_written_within_the_hour() -> None:
    """A value not yet written this hour is written even when its neighbours were."""
    writer = RecordingWriter()
    recorder = CatalogRecorder(writer, FakeClock())
    asyncio.run(recorder.record(sightings([span()])))
    asyncio.run(recorder.record(sightings([span(name="POST /pay")])))
    assert [sighting.value for sighting, _ in writer.writes[3:]] == ["POST /pay"]


def test_a_failed_write_is_retried_by_the_next_batch() -> None:
    """A write that failed is not remembered, and never raises into ingest."""
    writer = RecordingWriter()
    recorder = CatalogRecorder(writer, FakeClock())
    writer.failing = True
    asyncio.run(recorder.record(sightings([span()])))
    assert writer.writes == []
    writer.failing = False
    asyncio.run(recorder.record(sightings([span()])))
    assert len(writer.writes) == 3


def test_one_batch_writes_a_bounded_number_of_values() -> None:
    """A batch of many new operations writes at most the batch limit and leaves the rest for later."""
    writer = RecordingWriter()
    recorder = CatalogRecorder(writer, FakeClock())
    batch = sightings([span(name=f"op-{index:04d}") for index in range(MAX_WRITES_PER_BATCH * 2)])
    asyncio.run(recorder.record(batch))
    assert len(writer.writes) == MAX_WRITES_PER_BATCH
    asyncio.run(recorder.record(batch))
    asyncio.run(recorder.record(batch))
    assert len({sighting for sighting, _ in writer.writes}) == len(batch)
