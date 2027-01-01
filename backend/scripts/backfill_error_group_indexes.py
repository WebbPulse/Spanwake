"""Give error groups written before the list indexes the attributes those indexes need.

A group enters the sorted list when ingest next counts it. This copies the attributes onto the
groups that have not recurred since, from what each already stores. It is safe to rerun and to
run beside ingest: a group that already has them is left alone.

Run it once per environment, after both the API release and the indexes are live:

    uv run python scripts/backfill_error_group_indexes.py --prefix spanwake-staging
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import TYPE_CHECKING

from boto3.dynamodb.conditions import Attr

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from webbpulse.dynamodb import ConditionFailed, Repository

from app.db import GROUP_EVENT_COUNT_ATTRIBUTE, GROUP_LAST_SEEN_ATTRIBUTE, TABLE
from app.domains.error_groups.store import GROUP_PREFIX, stored_origins

if TYPE_CHECKING:
    from collections.abc import Mapping


def backfill_group(repository: Repository, item: Mapping[str, object]) -> bool:
    """Copy one group's index attributes from the values it already stores.

    Args:
        repository: The repository over the main table.
        item: The group item.

    Returns:
        True when the group was written, False when ingest or an earlier run got there first.
    """
    names = {
        "#bylast": GROUP_LAST_SEEN_ATTRIBUTE,
        "#bycount": GROUP_EVENT_COUNT_ATTRIBUTE,
        "#last": "last_seen_unix_nano",
        "#count": "event_count",
    }
    expression = "SET #bylast = #last, #bycount = #count"
    origins = set(stored_origins(item))
    if origins:
        names["#origins"] = "origins"
        expression += ", #origins = if_not_exists(#origins, :origins)"
    try:
        repository.update(
            {"PK": item["PK"], "SK": item["SK"]},
            update_expression=expression,
            expression_values={":origins": origins} if origins else None,
            expression_names=names,
            condition="attribute_exists(PK) AND attribute_not_exists(#bylast)",
        )
    except ConditionFailed:
        return False
    return True


def backfill(repository: Repository) -> int:
    """Backfill every group on the main table that lacks the index attributes.

    Args:
        repository: The repository over the main table.

    Returns:
        How many groups were written.
    """
    pending = Attr("SK").begins_with(GROUP_PREFIX) & Attr(GROUP_LAST_SEEN_ATTRIBUTE).not_exists()
    source = repository.scan_pages(page_size=None, filter_expression=pending)
    return sum(backfill_group(repository, item) for item in repository.iter_all(source, reason="cleanup-sweep"))


def parse_args() -> argparse.Namespace:
    """Parse the prefix, endpoint and region of the table to backfill.

    Returns:
        The parsed arguments.
    """
    parser = argparse.ArgumentParser(description="Backfill the error group list indexes")
    parser.add_argument("--prefix", required=True)
    parser.add_argument("--endpoint-url", default=None)
    parser.add_argument("--region", default="us-west-2")
    return parser.parse_args()


if __name__ == "__main__":
    arguments = parse_args()
    table = Repository(
        TABLE,
        prefix=arguments.prefix,
        endpoint_url=arguments.endpoint_url,
        region_name=arguments.region,
    )
    sys.stdout.write(f"backfilled {backfill(table)} error groups\n")
