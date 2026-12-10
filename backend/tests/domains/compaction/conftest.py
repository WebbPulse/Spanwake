"""Fixtures for the compaction domain: Parquet partitions in the Firehose layout, and a store that fails on demand."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING, Final

import duckdb
import pytest

from app.domains.compaction.local import InMemoryTenantTombstones, LocalObjectStore
from app.domains.compaction.planning import CompactionPolicy, Partition
from app.domains.compaction.ports import ObjectStoreError
from app.domains.compaction.service import Compactor

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from app.domains.compaction.ports import StoredObject

HOUR: Final = datetime(2026, 12, 9, 7, 0, tzinfo=UTC)
"""The closed hour fixture data is written into."""

NOW: Final = datetime(2026, 12, 9, 9, 0, tzinfo=UTC)
"""A moment at which `HOUR` is closed."""

TENANT_A: Final = "tenant-a"
"""The tenant most tests compact."""

TENANT_B: Final = "tenant-b"
"""Another tenant, whose rows must never land in `TENANT_A`'s files."""

STORED_SCHEMA: Final = (
    "timestamp BIGINT, tenant VARCHAR, service VARCHAR, environment VARCHAR, severity VARCHAR, body VARCHAR, "
    "trace_id VARCHAR, span_id VARCHAR, parent_span_id VARCHAR, name VARCHAR, duration_ns BIGINT, "
    "status VARCHAR, attributes MAP(VARCHAR, VARCHAR), resource MAP(VARCHAR, VARCHAR)"
)
"""The OBS-7 stored columns, as Firehose writes them."""

POLICY: Final = CompactionPolicy(min_small_files=2, small_file_bytes=1024 * 1024, target_bytes=4 * 1024 * 1024)
"""A policy sized for fixture files of a few KiB."""

Row = tuple[object, ...]
"""One stored row, in `STORED_SCHEMA` order."""


def partition(tenant: str = TENANT_A, *, hour: datetime = HOUR) -> Partition:
    """Name a logs partition.

    Args:
        tenant: The owning tenant.
        hour: The partition's hour.

    Returns:
        The partition.
    """
    return Partition(retention="30", tenant_id=tenant, signal="logs", dt=f"{hour:%Y-%m-%d}", hour=f"{hour:%H}")


def log_rows(tenant: str, count: int, *, start: int = 0) -> list[Row]:
    """Build distinct log rows.

    Args:
        tenant: The tenant column's value.
        count: How many rows.
        start: The first row's sequence number.

    Returns:
        The rows.
    """
    return [
        (
            1_765_263_600_000_000_000 + index,
            tenant,
            "checkout",
            "production",
            "INFO",
            f"message {index}",
            "",
            "",
            "",
            "",
            None,
            "",
            {"http.route": f"/orders/{index}"},
            {"service.name": "checkout"},
        )
        for index in range(start, start + count)
    ]


def read_rows(files: Sequence[Path]) -> list[Row]:
    """Read every row from Parquet files, sorted.

    Args:
        files: The files.

    Returns:
        The rows, maps as sorted item lists, in a stable order.
    """
    connection = duckdb.connect()
    try:
        rows = connection.read_parquet(
            [str(file) for file in files], union_by_name=True, hive_partitioning=False
        ).fetchall()
    finally:
        connection.close()
    normalised = [tuple(sorted(value.items()) if isinstance(value, dict) else value for value in row) for row in rows]
    return sorted(normalised, key=repr)


class Bucket:
    """Writes Parquet files into partitions under a local store root."""

    def __init__(self, store: LocalObjectStore) -> None:
        """Hold the store.

        Args:
            store: The store whose root files are written under.
        """
        self.store = store

    def write(self, target: Partition, name: str, rows: Sequence[Row]) -> Path:
        """Write one Parquet file into a partition.

        Args:
            target: The partition.
            name: The file name.
            rows: The rows, in `STORED_SCHEMA` order.

        Returns:
            The file's path.
        """
        directory = self.store.root / target.prefix
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / name
        connection = duckdb.connect()
        try:
            connection.execute(f"CREATE TABLE rows ({STORED_SCHEMA})")
            connection.executemany(f"INSERT INTO rows VALUES ({', '.join('?' for _ in range(14))})", rows)  # noqa: S608
            connection.table("rows").write_parquet(str(path))
        finally:
            connection.close()
        return path

    def small_files(self, target: Partition, count: int, *, rows_each: int = 3) -> list[Row]:
        """Write several small files into a partition, each with distinct rows.

        Args:
            target: The partition.
            count: How many files.
            rows_each: Rows per file.

        Returns:
            Every row written.
        """
        written: list[Row] = []
        for index in range(count):
            rows = log_rows(target.tenant_id, rows_each, start=index * rows_each)
            self.write(target, f"part-{index:03d}.parquet", rows)
            written.extend(rows)
        return written

    def parquet_files(self, target: Partition) -> list[Path]:
        """List the Parquet files the query engine would read in a partition.

        Args:
            target: The partition.

        Returns:
            The files, sorted.
        """
        return sorted((self.store.root / target.prefix).glob("*.parquet"))

    def names(self, target: Partition) -> list[str]:
        """List every file name in a partition.

        Args:
            target: The partition.

        Returns:
            The names, sorted.
        """
        return sorted(stored.name for stored in self.store.list_objects(target.prefix))


class FaultyStore(LocalObjectStore):
    """A local store that fails or misbehaves on chosen operations."""

    def __init__(self, root: Path) -> None:
        """Start with every operation healthy.

        Args:
            root: The directory keys are relative to.
        """
        super().__init__(root)
        self.fail_upload_suffix: str | None = None
        self.truncate_upload_suffix: str | None = None
        self.fail_delete_suffix: str | None = None

    def upload(self, source: Path, key: str) -> None:
        """Upload, unless the key is chosen to fail or to be stored truncated.

        Args:
            source: The local file to read.
            key: The object's key.

        Raises:
            ObjectStoreError: When the key ends with `fail_upload_suffix`.
        """
        if self.fail_upload_suffix is not None and key.endswith(self.fail_upload_suffix):
            raise ObjectStoreError(key)
        super().upload(source, key)
        if self.truncate_upload_suffix is not None and key.endswith(self.truncate_upload_suffix):
            path = self.root / key
            path.write_bytes(path.read_bytes()[:-8])

    def delete(self, keys: Sequence[str]) -> None:
        """Delete, unless any key is chosen to fail.

        Args:
            keys: The keys to delete.

        Raises:
            ObjectStoreError: When a key ends with `fail_delete_suffix`.
        """
        if self.fail_delete_suffix is not None and any(key.endswith(self.fail_delete_suffix) for key in keys):
            raise ObjectStoreError(keys[0])
        super().delete(keys)


def sizes(objects: Sequence[StoredObject]) -> dict[str, int]:
    """Map each object's name to its size.

    Args:
        objects: The objects.

    Returns:
        Each name and size.
    """
    return {stored.name: stored.size for stored in objects}


@pytest.fixture
def store(tmp_path: Path) -> FaultyStore:
    """Provide an empty store that can be told to fail.

    Args:
        tmp_path: The pytest temporary directory.

    Returns:
        The store.
    """
    return FaultyStore(tmp_path / "bucket")


@pytest.fixture
def bucket(store: FaultyStore) -> Bucket:
    """Provide a writer over the store.

    Args:
        store: The store.

    Returns:
        The writer.
    """
    return Bucket(store)


@pytest.fixture
def tombstones() -> InMemoryTenantTombstones:
    """Provide an empty tombstone set.

    Returns:
        The tombstones.
    """
    return InMemoryTenantTombstones()


@pytest.fixture
def compactor(store: FaultyStore, tombstones: InMemoryTenantTombstones, tmp_path: Path) -> Compactor:
    """Provide a compactor over the store with the fixture policy.

    Args:
        store: The store.
        tombstones: The tombstones.
        tmp_path: The pytest temporary directory.

    Returns:
        The compactor.
    """
    workdir = tmp_path / "work"
    workdir.mkdir()
    return Compactor(store, tombstones, policy=POLICY, workdir=workdir)
