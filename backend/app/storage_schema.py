"""The stored telemetry schema: the Parquet columns the Firehose sink writes and the query engine reads.

Logs and spans share one table shape, partitioned under `ret=/tenant=/signal=/dt=/hour=`. The
partition keys live only in the object path, so no stored column may share a name with one: a
Glue table refuses a data column named like a partition key, and DuckDB's hive reader silently
replaces the file's value with the path's.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final, Literal

ColumnType = Literal["bigint", "string", "map<string,string>"]
"""A stored column's type, in Glue's notation."""


@dataclass(frozen=True, slots=True)
class StoredColumn:
    """One stored column.

    Attributes:
        name: The column name.
        type: The column type.
    """

    name: str
    type: ColumnType


STORED_COLUMNS: Final = (
    StoredColumn("timestamp", "bigint"),
    StoredColumn("tenant_id", "string"),
    StoredColumn("service", "string"),
    StoredColumn("environment", "string"),
    StoredColumn("severity", "string"),
    StoredColumn("body", "string"),
    StoredColumn("trace_id", "string"),
    StoredColumn("span_id", "string"),
    StoredColumn("parent_span_id", "string"),
    StoredColumn("name", "string"),
    StoredColumn("duration_ns", "bigint"),
    StoredColumn("status", "string"),
    StoredColumn("attributes", "map<string,string>"),
    StoredColumn("resource", "map<string,string>"),
)
"""Every stored column, in storage order, shared by the logs and spans tables."""

STORED_COLUMN_NAMES: Final = tuple(column.name for column in STORED_COLUMNS)
"""The stored column names, in storage order."""

PARTITION_KEYS: Final = ("ret", "tenant", "signal", "dt", "hour")
"""The hive partition keys of the object path, outermost first."""

TENANT_COLUMN: Final = "tenant_id"
"""The stored column naming a row's tenant, apart from the `tenant` partition key."""

DUCKDB_TYPES: Final[dict[ColumnType, str]] = {
    "bigint": "BIGINT",
    "string": "VARCHAR",
    "map<string,string>": "MAP(VARCHAR, VARCHAR)",
}
"""The DuckDB type each stored column type reads back as from Firehose's Parquet."""

DUCKDB_TABLE_COLUMNS: Final = ", ".join(f"{column.name} {DUCKDB_TYPES[column.type]}" for column in STORED_COLUMNS)
"""The stored columns as a DuckDB table definition, in storage order."""
