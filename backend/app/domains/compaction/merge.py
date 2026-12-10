"""Merge local Parquet files into one zstd Parquet file with DuckDB, and verify the result.

The merge copies every column of every row as stored, matching columns by name, and adds no
partition columns: the partition stays in the key, exactly as Firehose wrote it. Files that
carry a `tenant` column are checked against the partition's tenant before anything is written,
so a misfiled row can never be folded into another tenant's file.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

import duckdb

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

TENANT_COLUMN: Final = "tenant"
"""The stored column naming a row's tenant, from the OBS-7 schema."""

_ROW_COUNT: Final = "SELECT coalesce(sum(num_rows), 0) FROM parquet_file_metadata(?)"
"""Sums the row counts recorded in a file list's footers."""

_FOREIGN_TENANT_ROWS: Final = "SELECT count(*) FROM merged WHERE tenant IS DISTINCT FROM ?"
"""Counts the merged rows whose tenant is not the partition's."""


class MergeError(Exception):
    """The merge could not be completed or did not verify; the source files are untouched."""


class TenantMismatchError(MergeError):
    """A source file holds rows of a tenant other than its partition's."""


def row_count(files: Sequence[Path]) -> int:
    """Count the rows in Parquet files from their footers.

    Args:
        files: The local files.

    Returns:
        The total row count.

    Raises:
        MergeError: When a file is not readable Parquet.
    """
    connection = duckdb.connect()
    try:
        result = connection.execute(_ROW_COUNT, [[str(file) for file in files]]).fetchall()
    except duckdb.Error as error:
        message = "could not read the Parquet footers"
        raise MergeError(message) from error
    finally:
        connection.close()
    return sum(int(row[0]) for row in result)


def merge_parquet(sources: Sequence[Path], destination: Path, *, tenant_id: str) -> int:
    """Write every row of the sources into one zstd Parquet file and verify its row count.

    Args:
        sources: The local files to merge.
        destination: The local file to write.
        tenant_id: The partition's tenant, which every row must belong to.

    Returns:
        The number of rows written.

    Raises:
        TenantMismatchError: When a row belongs to another tenant.
        MergeError: When a source is unreadable, the schemas cannot be unified, or the written
            file does not hold exactly the sources' rows.
    """
    expected = row_count(sources)
    connection = duckdb.connect()
    try:
        merged = connection.read_parquet(
            [str(source) for source in sources], union_by_name=True, hive_partitioning=False
        )
        if TENANT_COLUMN in merged.columns:
            connection.register("merged", merged)
            foreign = sum(int(row[0]) for row in connection.execute(_FOREIGN_TENANT_ROWS, [tenant_id]).fetchall())
            if foreign > 0:
                message = f"{foreign} rows do not belong to tenant {tenant_id}"
                raise TenantMismatchError(message)
        merged.write_parquet(str(destination), compression="zstd")
    except duckdb.Error as error:
        message = "could not merge the Parquet files"
        raise MergeError(message) from error
    finally:
        connection.close()
    written = row_count([destination])
    if written != expected:
        message = f"wrote {written} rows where the sources hold {expected}"
        raise MergeError(message)
    return written
