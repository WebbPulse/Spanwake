"""Create the tables the API needs in DynamoDB Local.

The main and usage tables get their TTL attribute; the shared `api-keys`, `org-directory` and
`org-members` tables are created from their specs, and the sign-in tables by the identity package.
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path
from typing import TYPE_CHECKING

import boto3
from botocore.exceptions import ClientError

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from webbpulse.identity import create_identity_tables
from webbpulse.identity.api_keys import API_KEY_TABLE

from app.db import TTL_ATTRIBUTE, TableDefinition, table_definition, usage_table_definition
from app.domains.projects.dependencies import ORG_DIRECTORY_TABLE_SPEC, ORG_MEMBERS_TABLE_SPEC

if TYPE_CHECKING:
    from webbpulse.dynamodb import TableSpec


def parse_args() -> argparse.Namespace:
    """Parse the prefix, endpoint and region for the local DynamoDB.

    Returns:
        The parsed arguments.
    """
    parser = argparse.ArgumentParser(description="Create the DynamoDB tables locally")
    parser.add_argument("--prefix", default=os.environ.get("DYNAMODB_TABLE_PREFIX", "spanwake-local"))
    parser.add_argument("--endpoint-url", default=os.environ.get("DYNAMODB_ENDPOINT_URL", "http://localhost:8001"))
    parser.add_argument("--region", default=os.environ.get("AWS_DEFAULT_REGION", "us-west-2"))
    return parser.parse_args()


def create_table(definition: TableDefinition, endpoint_url: str, region: str) -> str:
    """Create a table when it is missing and enable its TTL attribute.

    An existing table is left alone, so the script is safe to rerun.

    Args:
        definition: The table's CreateTable request.
        endpoint_url: The DynamoDB Local endpoint.
        region: The region the client signs for.

    Returns:
        The physical table name.

    Raises:
        ClientError: When DynamoDB refuses the table for any reason but it existing already.
    """
    os.environ.setdefault("AWS_ACCESS_KEY_ID", "local")
    os.environ.setdefault("AWS_SECRET_ACCESS_KEY", "local")
    client = boto3.client("dynamodb", endpoint_url=endpoint_url, region_name=region)
    name = definition["TableName"]
    try:
        client.create_table(**definition)
        client.get_waiter("table_exists").wait(TableName=name)
    except ClientError as error:
        if error.response.get("Error", {}).get("Code") != "ResourceInUseException":
            raise
    ttl = client.describe_time_to_live(TableName=name).get("TimeToLiveDescription", {})
    if ttl.get("TimeToLiveStatus") not in {"ENABLED", "ENABLING"}:
        client.update_time_to_live(
            TableName=name,
            TimeToLiveSpecification={"Enabled": True, "AttributeName": TTL_ATTRIBUTE},
        )
    sys.stdout.write(f"ready {name}\n")
    return name


def create_spec_table(spec: TableSpec, prefix: str, endpoint_url: str, region: str) -> str:
    """Create a shared table from its spec, with its indexes, when it is missing.

    Args:
        spec: The table's spec.
        prefix: The table prefix.
        endpoint_url: The DynamoDB Local endpoint.
        region: The region the client signs for.

    Returns:
        The physical table name.

    Raises:
        ClientError: When DynamoDB refuses the table for any reason but it existing already.
    """
    client = boto3.client("dynamodb", endpoint_url=endpoint_url, region_name=region)
    request = spec.create_table_request(prefix)
    name = request["TableName"]
    try:
        client.create_table(**request)
        client.get_waiter("table_exists").wait(TableName=name)
    except ClientError as error:
        if error.response.get("Error", {}).get("Code") != "ResourceInUseException":
            raise
    sys.stdout.write(f"ready {name}\n")
    return name


def create_sign_in_tables(prefix: str, endpoint_url: str, region: str) -> list[str]:
    """Create the tables behind `/api/auth` that are missing.

    Args:
        prefix: The table prefix.
        endpoint_url: The DynamoDB Local endpoint.
        region: The region the client signs for.

    Returns:
        The physical names of the tables created.
    """
    client = boto3.client("dynamodb", endpoint_url=endpoint_url, region_name=region)
    names = create_identity_tables(client, prefix)
    sys.stdout.writelines(f"ready {name}\n" for name in names)
    return names


if __name__ == "__main__":
    arguments = parse_args()
    create_table(table_definition(arguments.prefix), arguments.endpoint_url, arguments.region)
    create_table(usage_table_definition(arguments.prefix), arguments.endpoint_url, arguments.region)
    for spec in (API_KEY_TABLE, ORG_DIRECTORY_TABLE_SPEC, ORG_MEMBERS_TABLE_SPEC):
        create_spec_table(spec, arguments.prefix, arguments.endpoint_url, arguments.region)
    create_sign_in_tables(arguments.prefix, arguments.endpoint_url, arguments.region)
