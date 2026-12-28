"""The DynamoDB tables this backend owns, and their CreateTable specs.

One definition each, so the test suite, the local table script and Terraform describe the
same shapes: the main table with string `PK` and `SK` keys and the two sparse indexes that order
an org's error groups, and the usage table the shared
`webbpulse.billing.metering.DynamoUsageCounter` writes, with string `pk` and `sk` keys. Both
are on-demand and expire items on `expires_at`.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final, Literal, NotRequired, TypedDict

from webbpulse.dynamodb import IndexSpec, KeyAttribute, Repository, table_name

if TYPE_CHECKING:
    from mypy_boto3_dynamodb.type_defs import GlobalSecondaryIndexTypeDef

    from app.settings import Settings

TABLE: Final = "main"
"""The logical name of the main table."""

USAGE_TABLE: Final = "usage"
"""The logical name of the usage counter table."""

TTL_ATTRIBUTE: Final = "expires_at"
"""The attribute DynamoDB reads as each item's expiry, in epoch seconds."""

GROUP_LAST_SEEN_ATTRIBUTE: Final = "group_last_seen"
"""An error group's latest occurrence in Unix nanoseconds. Only error group items carry it."""

GROUP_EVENT_COUNT_ATTRIBUTE: Final = "group_event_count"
"""An error group's occurrence count. Only error group items carry it."""

GROUP_INDEX_PROJECTION: Final = ("project_id", "state", "origins")
"""The error group attributes both indexes copy, which are those the list filters on."""

GROUP_LAST_SEEN_INDEX: Final = IndexSpec(
    name="PK-group_last_seen-index",
    hash_key=KeyAttribute("PK"),
    range_key=KeyAttribute(GROUP_LAST_SEEN_ATTRIBUTE, "N"),
    projection="INCLUDE",
    non_key_attributes=GROUP_INDEX_PROJECTION,
)
"""One org's error groups by latest occurrence."""

GROUP_EVENT_COUNT_INDEX: Final = IndexSpec(
    name="PK-group_event_count-index",
    hash_key=KeyAttribute("PK"),
    range_key=KeyAttribute(GROUP_EVENT_COUNT_ATTRIBUTE, "N"),
    projection="INCLUDE",
    non_key_attributes=GROUP_INDEX_PROJECTION,
)
"""One org's error groups by occurrence count."""


class KeySchemaElement(TypedDict):
    """One key of the table's primary key."""

    AttributeName: str
    KeyType: Literal["HASH", "RANGE"]


class AttributeDefinition(TypedDict):
    """The type of one key attribute."""

    AttributeName: str
    AttributeType: Literal["S", "N", "B"]


class TableDefinition(TypedDict):
    """A CreateTable request for one of the tables."""

    TableName: str
    BillingMode: Literal["PAY_PER_REQUEST"]
    KeySchema: list[KeySchemaElement]
    AttributeDefinitions: list[AttributeDefinition]
    GlobalSecondaryIndexes: NotRequired[list[GlobalSecondaryIndexTypeDef]]


def _definition(name: str, prefix: str, hash_key: str, range_key: str) -> TableDefinition:
    """Build an on-demand CreateTable request with two string keys.

    Args:
        name: The table's logical name.
        prefix: The environment's table prefix.
        hash_key: The partition key attribute.
        range_key: The sort key attribute.

    Returns:
        The request, with `TableName` set to the physical name.
    """
    return {
        "TableName": table_name(name, prefix),
        "BillingMode": "PAY_PER_REQUEST",
        "KeySchema": [
            {"AttributeName": hash_key, "KeyType": "HASH"},
            {"AttributeName": range_key, "KeyType": "RANGE"},
        ],
        "AttributeDefinitions": [
            {"AttributeName": hash_key, "AttributeType": "S"},
            {"AttributeName": range_key, "AttributeType": "S"},
        ],
    }


def table_definition(prefix: str) -> TableDefinition:
    """Build the CreateTable request for the main table under one prefix.

    Args:
        prefix: The environment's table prefix, such as `spanwake-staging`.

    Returns:
        The request, with `TableName` set to the physical name.
    """
    definition = _definition(TABLE, prefix, "PK", "SK")
    definition["AttributeDefinitions"].extend(
        [
            {"AttributeName": GROUP_LAST_SEEN_ATTRIBUTE, "AttributeType": "N"},
            {"AttributeName": GROUP_EVENT_COUNT_ATTRIBUTE, "AttributeType": "N"},
        ]
    )
    definition["GlobalSecondaryIndexes"] = [GROUP_LAST_SEEN_INDEX.request(), GROUP_EVENT_COUNT_INDEX.request()]
    return definition


def usage_table_definition(prefix: str) -> TableDefinition:
    """Build the CreateTable request for the usage counter table under one prefix.

    Args:
        prefix: The environment's table prefix, such as `spanwake-staging`.

    Returns:
        The request, with `TableName` set to the physical name.
    """
    return _definition(USAGE_TABLE, prefix, "pk", "sk")


def repository(settings: Settings) -> Repository:
    """Return the repository over the main table for the given settings.

    Args:
        settings: The settings naming the table prefix and endpoint.

    Returns:
        A repository pointed at DynamoDB Local when an endpoint is set.
    """
    return Repository(
        TABLE,
        prefix=settings.dynamodb_table_prefix,
        endpoint_url=settings.dynamodb_endpoint_url,
    )


def usage_repository(settings: Settings) -> Repository:
    """Return the repository over the usage counter table for the given settings.

    Args:
        settings: The settings naming the table prefix and endpoint.

    Returns:
        A repository pointed at DynamoDB Local when an endpoint is set.
    """
    return Repository(
        USAGE_TABLE,
        prefix=settings.dynamodb_table_prefix,
        endpoint_url=settings.dynamodb_endpoint_url,
    )
