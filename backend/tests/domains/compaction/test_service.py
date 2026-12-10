"""Compaction behaviour: rows survive exactly, tenants stay apart, re-runs do nothing, failures lose nothing."""

from __future__ import annotations

from typing import TYPE_CHECKING

import duckdb

from app.domains.compaction.local import InMemoryTenantTombstones
from app.domains.compaction.planning import CompactionPolicy
from app.domains.compaction.service import MANIFEST_PREFIX, OUTPUT_PREFIX, Compactor, Manifest
from tests.domains.compaction.conftest import (
    HOUR,
    POLICY,
    TENANT_A,
    TENANT_B,
    log_rows,
    partition,
    read_rows,
    sizes,
)

if TYPE_CHECKING:
    from tests.domains.compaction.conftest import Bucket, FaultyStore


def test_merging_small_files_gives_one_file_with_identical_rows(bucket: Bucket, compactor: Compactor) -> None:
    """Many small files become one compacted file holding exactly the same rows."""
    target = partition()
    written = bucket.small_files(target, 12)
    before = read_rows(bucket.parquet_files(target))

    result = compactor.compact_partition(target)

    files = bucket.parquet_files(target)
    assert result.outcome == "compacted"
    assert result.files_removed == 12
    assert result.files_written == 1
    assert result.rows == len(written)
    assert len(files) == 1
    assert files[0].name.startswith(OUTPUT_PREFIX)
    assert read_rows(files) == before
    assert bucket.names(target) == [files[0].name]


def test_output_is_zstd_parquet_in_the_same_partition(bucket: Bucket, compactor: Compactor) -> None:
    """The compacted file sits where the query engine globs, compressed with zstd."""
    target = partition()
    bucket.small_files(target, 5)

    compactor.compact_partition(target)

    [output] = bucket.parquet_files(target)
    assert output.parent == bucket.store.root / target.prefix
    connection = duckdb.connect()
    try:
        codecs = connection.execute("SELECT DISTINCT compression FROM parquet_metadata(?)", [str(output)]).fetchall()
    finally:
        connection.close()
    assert codecs == [("ZSTD",)]


def test_tenants_are_never_mixed(bucket: Bucket, compactor: Compactor) -> None:
    """Each tenant's hour is compacted on its own, and every output holds only that tenant's rows."""
    first, second = partition(TENANT_A), partition(TENANT_B)
    rows_a = bucket.small_files(first, 6)
    rows_b = bucket.small_files(second, 7)

    results = compactor.run([HOUR])

    assert sorted(result.prefix for result in results) == [first.prefix, second.prefix]
    assert {result.outcome for result in results} == {"compacted"}
    assert {row[1] for row in read_rows(bucket.parquet_files(first))} == {TENANT_A}
    assert {row[1] for row in read_rows(bucket.parquet_files(second))} == {TENANT_B}
    assert len(read_rows(bucket.parquet_files(first))) == len(rows_a)
    assert len(read_rows(bucket.parquet_files(second))) == len(rows_b)


def test_a_misfiled_row_fails_the_partition_and_keeps_its_sources(bucket: Bucket, compactor: Compactor) -> None:
    """A file holding another tenant's rows is never folded in; nothing is written or deleted."""
    target = partition(TENANT_A)
    bucket.small_files(target, 4)
    bucket.write(target, "part-misfiled.parquet", log_rows(TENANT_B, 2))
    before = bucket.names(target)

    result = compactor.compact_partition(target)

    assert result.outcome == "failed"
    assert bucket.names(target) == before


def test_a_rerun_is_a_no_op(bucket: Bucket, compactor: Compactor, store: FaultyStore) -> None:
    """Compacting an already compacted partition changes nothing."""
    target = partition()
    bucket.small_files(target, 9)
    compactor.compact_partition(target)
    after_first = sizes(store.list_objects(target.prefix))
    rows_after_first = read_rows(bucket.parquet_files(target))

    result = compactor.compact_partition(target)

    assert result.outcome == "unchanged"
    assert sizes(store.list_objects(target.prefix)) == after_first
    assert read_rows(bucket.parquet_files(target)) == rows_after_first


def test_a_partition_at_the_threshold_is_left_alone(bucket: Bucket, compactor: Compactor) -> None:
    """A partition holding no more small files than the policy allows is not rewritten."""
    target = partition()
    bucket.small_files(target, POLICY.min_small_files)
    before = bucket.names(target)

    result = compactor.compact_partition(target)

    assert result.outcome == "unchanged"
    assert bucket.names(target) == before


def test_late_files_compact_together_with_the_earlier_output(bucket: Bucket, compactor: Compactor) -> None:
    """Files that arrive after a compaction are merged with its output, without duplicating rows."""
    target = partition()
    first = bucket.small_files(target, 5)
    compactor.compact_partition(target)
    late = log_rows(TENANT_A, 4, start=1000)
    for index in range(2):
        bucket.write(target, f"late-{index}.parquet", late[index * 2 : index * 2 + 2])

    result = compactor.compact_partition(target)

    assert result.outcome == "compacted"
    assert len(bucket.parquet_files(target)) == 1
    assert len(read_rows(bucket.parquet_files(target))) == len(first) + len(late)


def test_a_failed_upload_leaves_the_sources_intact(bucket: Bucket, compactor: Compactor, store: FaultyStore) -> None:
    """When the merged file cannot be stored, every source survives and the next run succeeds."""
    target = partition()
    bucket.small_files(target, 6)
    before_rows = read_rows(bucket.parquet_files(target))
    before_files = [file.name for file in bucket.parquet_files(target)]
    store.fail_upload_suffix = ".parquet"

    failed = compactor.compact_partition(target)

    assert failed.outcome == "failed"
    assert [file.name for file in bucket.parquet_files(target)] == before_files
    assert read_rows(bucket.parquet_files(target)) == before_rows

    store.fail_upload_suffix = None
    retried = compactor.compact_partition(target)

    assert retried.outcome == "compacted"
    assert len(bucket.parquet_files(target)) == 1
    assert read_rows(bucket.parquet_files(target)) == before_rows
    assert not any(name.startswith(MANIFEST_PREFIX) for name in bucket.names(target))


def test_a_stored_output_that_does_not_verify_is_discarded(
    bucket: Bucket, compactor: Compactor, store: FaultyStore
) -> None:
    """A merged file stored short is removed again, and no source is deleted."""
    target = partition()
    bucket.small_files(target, 6)
    before = bucket.names(target)
    store.truncate_upload_suffix = ".parquet"

    result = compactor.compact_partition(target)

    assert result.outcome == "failed"
    assert bucket.names(target) == before


def test_a_crash_between_upload_and_delete_is_finished_by_the_next_run(
    bucket: Bucket, compactor: Compactor, store: FaultyStore
) -> None:
    """Sources left beside a verified output are deleted on the next run, so no row is duplicated."""
    target = partition()
    bucket.small_files(target, 6)
    before_rows = read_rows(bucket.parquet_files(target))
    store.fail_delete_suffix = "part-000.parquet"

    failed = compactor.compact_partition(target)

    assert failed.outcome == "failed"
    assert any(name.startswith(MANIFEST_PREFIX) for name in bucket.names(target))
    assert len(bucket.parquet_files(target)) == 7

    store.fail_delete_suffix = None
    recovered = compactor.compact_partition(target)

    assert recovered.outcome == "compacted"
    assert recovered.files_removed == 6
    assert recovered.files_written == 0
    assert len(bucket.parquet_files(target)) == 1
    assert read_rows(bucket.parquet_files(target)) == before_rows
    assert not any(name.startswith(MANIFEST_PREFIX) for name in bucket.names(target))


def test_a_manifest_without_its_output_is_dropped_and_sources_kept(
    bucket: Bucket, compactor: Compactor, store: FaultyStore
) -> None:
    """A run that died before storing its output leaves a manifest the next run clears, then compacts."""
    target = partition()
    rows = bucket.small_files(target, 3)
    sources = tuple(stored.key for stored in store.list_objects(target.prefix))
    manifest = Manifest(output=f"{target.prefix}/{OUTPUT_PREFIX}gone.parquet", sources=sources, rows=len(rows))
    (store.root / target.prefix / f"{MANIFEST_PREFIX}gone.json").write_text(manifest.model_dump_json())

    result = compactor.compact_partition(target)

    assert result.outcome == "compacted"
    assert len(read_rows(bucket.parquet_files(target))) == len(rows)
    assert not any(name.startswith(MANIFEST_PREFIX) for name in bucket.names(target))


def test_a_manifest_whose_output_is_short_discards_the_output(
    bucket: Bucket, compactor: Compactor, store: FaultyStore
) -> None:
    """An output holding fewer rows than its manifest records is removed; its sources stay."""
    target = partition()
    bucket.small_files(target, 2)
    sources = tuple(stored.key for stored in store.list_objects(target.prefix))
    output = f"{target.prefix}/{OUTPUT_PREFIX}short.parquet"
    bucket.write(target, f"{OUTPUT_PREFIX}short.parquet", log_rows(TENANT_A, 1))
    manifest = Manifest(output=output, sources=sources, rows=6)
    (store.root / target.prefix / f"{MANIFEST_PREFIX}short.json").write_text(manifest.model_dump_json())

    result = compactor.compact_partition(target)

    assert result.outcome == "unchanged"
    assert bucket.names(target) == ["part-000.parquet", "part-001.parquet"]


def test_an_unreadable_manifest_fails_the_partition_without_deleting(
    bucket: Bucket, compactor: Compactor, store: FaultyStore
) -> None:
    """A corrupt manifest stops the partition rather than guessing what to delete."""
    target = partition()
    bucket.small_files(target, 5)
    (store.root / target.prefix / f"{MANIFEST_PREFIX}bad.json").write_text("{not json")
    before = bucket.names(target)

    result = compactor.compact_partition(target)

    assert result.outcome == "failed"
    assert bucket.names(target) == before


def test_tombstoned_tenants_are_skipped(
    bucket: Bucket, compactor: Compactor, tombstones: InMemoryTenantTombstones
) -> None:
    """A tenant being deleted is never rewritten."""
    target = partition(TENANT_B)
    bucket.small_files(target, 6)
    before = bucket.names(target)
    tombstones.tenants.add(TENANT_B)

    [result] = compactor.run([HOUR])

    assert result.outcome == "tombstoned"
    assert bucket.names(target) == before


def test_partitions_beyond_the_time_budget_are_deferred(bucket: Bucket, compactor: Compactor) -> None:
    """Once time runs out, the remaining partitions are left for the next run untouched."""
    first, second = partition(TENANT_A), partition(TENANT_B)
    bucket.small_files(first, 5)
    bucket.small_files(second, 5)
    before = bucket.names(second)
    budget = iter([True, False])

    results = compactor.run([HOUR], has_time=lambda: next(budget))

    assert [result.outcome for result in results] == ["compacted", "deferred"]
    assert bucket.names(second) == before


def test_a_large_hour_is_split_into_bounded_outputs(bucket: Bucket, store: FaultyStore) -> None:
    """Groups are capped at the target size, so a big hour yields a few outputs, each under the target."""
    target = partition()
    rows = bucket.small_files(target, 8)
    file_size = max(stored.size for stored in store.list_objects(target.prefix))
    policy = CompactionPolicy(min_small_files=2, small_file_bytes=file_size + 1, target_bytes=file_size * 3)
    compactor = Compactor(store, InMemoryTenantTombstones(), policy=policy)

    result = compactor.compact_partition(target)

    assert result.outcome == "compacted"
    assert result.files_written == 3
    assert len(read_rows(bucket.parquet_files(target))) == len(rows)


def test_an_unreadable_source_fails_the_partition_and_keeps_its_sources(bucket: Bucket, compactor: Compactor) -> None:
    """A corrupt file stops the merge before anything is written or deleted."""
    target = partition()
    bucket.small_files(target, 4)
    (bucket.store.root / target.prefix / "part-corrupt.parquet").write_bytes(b"not parquet at all")
    before = bucket.names(target)

    result = compactor.compact_partition(target)

    assert result.outcome == "failed"
    assert bucket.names(target) == before


def test_a_manifest_whose_output_is_unreadable_discards_the_output(
    bucket: Bucket, compactor: Compactor, store: FaultyStore
) -> None:
    """An output that is not readable Parquet is removed on recovery; its sources stay."""
    target = partition()
    bucket.small_files(target, 2)
    sources = tuple(stored.key for stored in store.list_objects(target.prefix))
    output = f"{target.prefix}/{OUTPUT_PREFIX}broken.parquet"
    (store.root / output).write_bytes(b"truncated")
    manifest = Manifest(output=output, sources=sources, rows=6)
    (store.root / target.prefix / f"{MANIFEST_PREFIX}broken.json").write_text(manifest.model_dump_json())

    result = compactor.compact_partition(target)

    assert result.outcome == "unchanged"
    assert bucket.names(target) == ["part-000.parquet", "part-001.parquet"]
