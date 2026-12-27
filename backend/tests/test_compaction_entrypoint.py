"""The compaction function's entrypoint binds the compactor to the configured bucket."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from app import compaction_lambda
from app.compaction_lambda import TelemetryBucketUnsetError, build_compactor, handler
from app.domains.compaction.local import LocalObjectStore
from app.domains.compaction.service import Compactor
from app.settings import reset_settings_cache

if TYPE_CHECKING:
    from collections.abc import Iterator, Sequence
    from datetime import datetime
    from pathlib import Path


class FakeContext:
    """A Lambda context with plenty of time left."""

    def get_remaining_time_in_millis(self) -> int:
        """Report the time left.

        Returns:
            Fifteen minutes in milliseconds.
        """
        return 900_000


class RecordingCompactor(Compactor):
    """A compactor that records the hours it is asked to run and finds nothing."""

    def __init__(self) -> None:
        """Start with no runs recorded."""
        self.runs: list[tuple[datetime, ...]] = []

    def run(self, hours: Sequence[datetime], **_: object) -> tuple[()]:
        """Record the hours.

        Args:
            hours: The hours to compact.
            **_: The time check, ignored.

        Returns:
            No results.
        """
        self.runs.append(tuple(hours))
        return ()


@pytest.fixture(autouse=True)
def fresh_settings() -> Iterator[None]:
    """Rebuild the settings and the compactor around each test.

    Yields:
        Nothing.
    """
    reset_settings_cache()
    build_compactor.cache_clear()
    yield
    reset_settings_cache()
    build_compactor.cache_clear()


def test_the_compactor_needs_a_bucket(monkeypatch: pytest.MonkeyPatch) -> None:
    """With no bucket configured the function refuses to run."""
    monkeypatch.delenv("TELEMETRY_BUCKET_NAME", raising=False)

    with pytest.raises(TelemetryBucketUnsetError):
        build_compactor()


def test_the_compactor_reads_the_configured_bucket(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """The store is bound to TELEMETRY_BUCKET_NAME."""
    buckets: list[str] = []

    def record_bucket(bucket: str) -> LocalObjectStore:
        """Record the bucket the store is bound to.

        Args:
            bucket: The bucket name.

        Returns:
            A local store standing in for S3.
        """
        buckets.append(bucket)
        return LocalObjectStore(tmp_path)

    monkeypatch.setenv("TELEMETRY_BUCKET_NAME", "spanwake-test-telemetry")
    monkeypatch.setattr(compaction_lambda, "S3ObjectStore", record_bucket)

    assert isinstance(build_compactor(), Compactor)
    assert buckets == ["spanwake-test-telemetry"]


def test_the_handler_runs_the_scheduled_lookback(monkeypatch: pytest.MonkeyPatch) -> None:
    """A scheduled input compacts its lookback hours and returns the summary."""
    recording = RecordingCompactor()
    monkeypatch.setattr(compaction_lambda, "build_compactor", lambda: recording)

    summary = handler({"lookback_hours": 2}, FakeContext())

    assert len(recording.runs) == 1
    assert len(recording.runs[0]) == 2
    assert summary["partitions"] == 0
    assert len(summary["hours"]) == 2
