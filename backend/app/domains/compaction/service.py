"""Compact closed partitions, one tenant hour at a time, without ever losing or duplicating a row.

Each group of small files is merged locally and written back in five steps: a manifest naming
the group's sources and row count, then the merged file, then a check that the stored file is
the size that was written, then deletion of the sources, and last the manifest itself. The
output and manifest keys are derived from the sorted source keys, so a retry of the same
group writes the same objects. A manifest still present when a partition is next visited
marks an interrupted run: when its output is stored and holds the recorded rows, the leftover
sources are deleted; otherwise the output is discarded and the sources, never yet deleted,
remain the truth.

Two compactions of one partition must not overlap, so the Lambda runs with a reserved
concurrency of one.
"""

from __future__ import annotations

import hashlib
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Final, Literal

from pydantic import BaseModel, ConfigDict, ValidationError
from webbpulse.logging import get_logger

from app.domains.compaction.merge import MergeError, merge_parquet, row_count
from app.domains.compaction.planning import (
    PARQUET_SUFFIX,
    CompactionPolicy,
    Partition,
    discover_partitions,
    plan_groups,
)
from app.domains.compaction.ports import ObjectStoreError

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
    from datetime import datetime

    from app.domains.compaction.ports import ObjectStore, StoredObject, TenantTombstones

OUTPUT_PREFIX: Final = "compacted-"
"""The name prefix of every merged file."""

MANIFEST_PREFIX: Final = "_compaction-"
"""The name prefix of every manifest; the leading underscore hides it from Athena and Glue."""

MANIFEST_SUFFIX: Final = ".json"
"""The suffix of every manifest, which the query engine's `*.parquet` glob never matches."""

_DIGEST_LENGTH: Final = 32
"""Hex characters of the source-set digest kept in output and manifest names."""

logger: Final = get_logger(__name__)
"""This module's logger."""

PartitionOutcome = Literal["compacted", "unchanged", "tombstoned", "failed", "deferred"]
"""What happened to one partition in a run."""


class ManifestError(Exception):
    """A stored manifest could not be read; the partition is left as it is."""


class VerificationError(Exception):
    """The stored output did not match what was written; the sources are untouched."""


class Manifest(BaseModel):
    """The record of one merge in flight.

    Attributes:
        output: The merged file's key.
        sources: The keys of the files merged into it.
        rows: The number of rows it holds.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    output: str
    sources: tuple[str, ...]
    rows: int


@dataclass(frozen=True, slots=True, kw_only=True)
class PartitionResult:
    """The outcome of compacting one partition.

    Attributes:
        prefix: The partition's key prefix.
        outcome: What happened.
        files_removed: Small files deleted, including leftovers of an interrupted run.
        files_written: Merged files written.
        rows: Rows in the merged files written.
    """

    prefix: str
    outcome: PartitionOutcome
    files_removed: int = 0
    files_written: int = 0
    rows: int = 0


def _is_manifest(stored: StoredObject) -> bool:
    """Tell whether an object is a merge manifest.

    Args:
        stored: The object.

    Returns:
        True for a manifest.
    """
    return stored.name.startswith(MANIFEST_PREFIX) and stored.name.endswith(MANIFEST_SUFFIX)


def _always() -> bool:
    """Report that there is always time left.

    Returns:
        True.
    """
    return True


class Compactor:
    """Rewrites each closed partition's small Parquet files as a few large ones."""

    def __init__(
        self,
        store: ObjectStore,
        tombstones: TenantTombstones,
        *,
        policy: CompactionPolicy | None = None,
        workdir: Path | None = None,
    ) -> None:
        """Hold the boundaries and settings.

        Args:
            store: The store holding the partitions.
            tombstones: Which tenants must not be touched.
            policy: The compaction thresholds, or None for the defaults.
            workdir: Where to stage local copies, or None for the system temporary directory.
        """
        self._store = store
        self._tombstones = tombstones
        self._policy = policy or CompactionPolicy()
        self._workdir = workdir

    def run(self, hours: Sequence[datetime], *, has_time: Callable[[], bool] = _always) -> tuple[PartitionResult, ...]:
        """Compact every partition of the given hours, stopping early when time runs out.

        Args:
            hours: The closed hours to compact.
            has_time: Called before each partition; once it returns False the remaining
                partitions are deferred to the next run.

        Returns:
            One result per partition found, in key order.
        """
        results: list[PartitionResult] = []
        for partition in discover_partitions(self._store, hours):
            if not has_time():
                results.append(PartitionResult(prefix=partition.prefix, outcome="deferred"))
                continue
            results.append(self.compact_partition(partition))
        return tuple(results)

    def compact_partition(self, partition: Partition) -> PartitionResult:
        """Finish any interrupted merge in a partition, then merge its small files.

        Args:
            partition: The partition.

        Returns:
            The outcome; a failure leaves every source file in place.
        """
        if self._tombstones.is_tombstoned(partition.tenant_id):
            return PartitionResult(prefix=partition.prefix, outcome="tombstoned")
        removed = 0
        written = 0
        rows = 0
        try:
            with tempfile.TemporaryDirectory(dir=self._workdir) as scratch:
                workdir = Path(scratch)
                objects = self._store.list_objects(partition.prefix)
                if any(_is_manifest(stored) for stored in objects):
                    removed += self._recover(objects, workdir)
                    objects = self._store.list_objects(partition.prefix)
                for group in plan_groups(objects, self._policy):
                    rows += self._merge(partition, group, workdir)
                    removed += len(group)
                    written += 1
        except (MergeError, ManifestError, ObjectStoreError, VerificationError, OSError):
            logger.warning(
                "Compaction failed; sources left in place",
                exc_info=True,
                extra={"partition": partition.prefix, "files_removed": removed, "files_written": written},
            )
            return PartitionResult(
                prefix=partition.prefix, outcome="failed", files_removed=removed, files_written=written, rows=rows
            )
        outcome: PartitionOutcome = "compacted" if written or removed else "unchanged"
        if outcome == "compacted":
            logger.info(
                "Compacted partition",
                extra={"partition": partition.prefix, "files_removed": removed, "files_written": written, "rows": rows},
            )
        return PartitionResult(
            prefix=partition.prefix, outcome=outcome, files_removed=removed, files_written=written, rows=rows
        )

    def _merge(self, partition: Partition, group: Sequence[StoredObject], workdir: Path) -> int:
        """Merge one group into one file, store it, verify it, then delete the group.

        Args:
            partition: The group's partition.
            group: The files to merge.
            workdir: The run's scratch directory.

        Returns:
            The number of rows merged.

        Raises:
            VerificationError: When the stored output is not the file that was written.
        """
        keys = tuple(stored.key for stored in group)
        digest = hashlib.sha256("\n".join(keys).encode()).hexdigest()[:_DIGEST_LENGTH]
        output_key = f"{partition.prefix}/{OUTPUT_PREFIX}{digest}{PARQUET_SUFFIX}"
        manifest_key = f"{partition.prefix}/{MANIFEST_PREFIX}{digest}{MANIFEST_SUFFIX}"
        local_sources: list[Path] = []
        for index, key in enumerate(keys):
            local = workdir / f"source-{index}{PARQUET_SUFFIX}"
            self._store.download(key, local)
            local_sources.append(local)
        local_output = workdir / f"{OUTPUT_PREFIX}{digest}{PARQUET_SUFFIX}"
        rows = merge_parquet(local_sources, local_output, tenant_id=partition.tenant_id)
        local_manifest = workdir / f"{MANIFEST_PREFIX}{digest}{MANIFEST_SUFFIX}"
        local_manifest.write_text(Manifest(output=output_key, sources=keys, rows=rows).model_dump_json())
        self._store.upload(local_manifest, manifest_key)
        self._store.upload(local_output, output_key)
        if self._store.size(output_key) != local_output.stat().st_size:
            self._store.delete([output_key, manifest_key])
            message = f"stored {output_key} does not match the merged file"
            raise VerificationError(message)
        self._store.delete(keys)
        self._store.delete([manifest_key])
        for local in local_sources:
            local.unlink()
        local_output.unlink()
        return rows

    def _recover(self, objects: Sequence[StoredObject], workdir: Path) -> int:
        """Finish or undo every merge a previous run left a manifest for.

        Args:
            objects: Every object directly under the partition.
            workdir: The run's scratch directory.

        Returns:
            The number of leftover source files deleted.

        Raises:
            ManifestError: When a manifest cannot be parsed.
        """
        present = {stored.key for stored in objects}
        removed = 0
        for stored in objects:
            if not _is_manifest(stored):
                continue
            local_manifest = workdir / stored.name
            self._store.download(stored.key, local_manifest)
            try:
                manifest = Manifest.model_validate_json(local_manifest.read_text())
            except ValidationError as error:
                raise ManifestError(stored.key) from error
            if manifest.output in present and self._holds(manifest, workdir):
                leftovers = [source for source in manifest.sources if source in present]
                self._store.delete(leftovers)
                removed += len(leftovers)
            else:
                self._store.delete([manifest.output])
            self._store.delete([stored.key])
        return removed

    def _holds(self, manifest: Manifest, workdir: Path) -> bool:
        """Check that a manifest's stored output is readable and holds the recorded rows.

        Args:
            manifest: The manifest.
            workdir: The run's scratch directory.

        Returns:
            True when the output is complete.
        """
        local_output = workdir / "recovered-output.parquet"
        self._store.download(manifest.output, local_output)
        try:
            return row_count([local_output]) == manifest.rows
        except MergeError:
            return False
        finally:
            local_output.unlink()
