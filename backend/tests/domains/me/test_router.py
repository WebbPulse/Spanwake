"""`GET /v1/me`: the verified caller's profile and every org they belong to, with their role."""

from __future__ import annotations

import asyncio
import time
from http import HTTPStatus
from typing import TYPE_CHECKING, Final

import pytest
from fastapi.testclient import TestClient
from webbpulse.identity import User, create_identity_tables
from webbpulse.testing import make_request_context_headers

from app.domains.me.router import get_users
from app.domains.projects.dependencies import ORG_DIRECTORY_TABLE_SPEC, ORG_MEMBERS_TABLE_SPEC, get_org_directory
from app.settings import get_settings
from app.wiring import DOMAINS, build_app

if TYPE_CHECKING:
    from collections.abc import Iterator

    from mypy_boto3_dynamodb.service_resource import DynamoDBServiceResource
    from webbpulse.tenancy import OrgStatus

ME: Final = "/v1/me"
"""The route under test."""

INGEST_KEY: Final = "sw_ingest_0123456789abcdef0123456789abcdef"
"""An ingest key presented as a bearer, which the console route must refuse."""


def signed_in(user_id: str) -> dict[str, str]:
    """Build the request context header the JWT authorizer leaves for a verified user.

    Args:
        user_id: The verified `sub`.

    Returns:
        The headers.
    """
    claims = {"sub": user_id, "exp": str(int(time.time()) + 3600)}
    return make_request_context_headers(extra={"authorizer": {"jwt": {"claims": claims}}})


@pytest.fixture
def client(aws_credentials: None, dynamodb_resource: DynamoDBServiceResource) -> Iterator[TestClient]:
    """Serve the me domain over moto identity and org directory tables.

    Args:
        aws_credentials: The package fixture that sets fake credentials and mocks AWS.
        dynamodb_resource: The mocked DynamoDB service resource.

    Yields:
        A test client.
    """
    _ = aws_credentials
    prefix = get_settings().dynamodb_table_prefix
    create_identity_tables(dynamodb_resource.meta.client, prefix)
    for spec in (ORG_DIRECTORY_TABLE_SPEC, ORG_MEMBERS_TABLE_SPEC):
        dynamodb_resource.create_table(**spec.create_table_request(prefix)).wait_until_exists()
    get_org_directory.cache_clear()
    get_users.cache_clear()
    with TestClient(build_app([DOMAINS["me"]])) as served:
        yield served
    get_org_directory.cache_clear()
    get_users.cache_clear()


def create_user(email: str, display_name: str = "") -> User:
    """Store a verified user in the identity users table.

    Args:
        email: The user's address.
        display_name: The user's chosen name.

    Returns:
        The stored user.
    """
    return get_users().create(User(email=email, display_name=display_name, email_verified=True))


async def _seed_two_orgs(user_id: str) -> None:
    """Make the user owner of one org and a member of another, and add a deleted org.

    Args:
        user_id: The user.
    """
    directory = get_org_directory()
    acme = await directory.create_org(slug="acme", name="Acme", owner_user_id=user_id)
    globex = await directory.create_org(slug="globex", name="Globex", owner_user_id="user-someone-else")
    gone = await directory.create_org(slug="gone", name="Gone", owner_user_id="user-someone-else")
    for org in (acme, globex, gone):
        await directory.set_status(org.org_id, "active")
    await directory.set_role(globex.org_id, user_id, "member")
    await directory.set_role(gone.org_id, user_id, "admin")
    await directory.set_status(gone.org_id, "deleted")


def test_a_user_in_two_orgs_sees_both_with_their_roles(client: TestClient) -> None:
    """The profile comes from the users table and the orgs from the membership mirror."""
    user = create_user("ada@example.com", "Ada")
    asyncio.run(_seed_two_orgs(user.id))

    response = client.get(ME, headers=signed_in(user.id))

    assert response.status_code == HTTPStatus.OK, response.text
    body = response.json()
    assert (body["id"], body["email"], body["display_name"]) == (user.id, "ada@example.com", "Ada")
    assert [(org["slug"], org["role"]) for org in body["orgs"]] == [("acme", "owner"), ("globex", "member")]


@pytest.mark.parametrize("status", ["deleting", "deleted"])
def test_an_org_being_deleted_is_left_out(client: TestClient, status: OrgStatus) -> None:
    """Its owner stops seeing an org as soon as its deletion starts, and keeps their others."""
    user = create_user("ada@example.com")
    directory = get_org_directory()
    asyncio.run(directory.create_org(slug="kept", name="Kept", owner_user_id=user.id))
    doomed = asyncio.run(directory.create_org(slug="doomed", name="Doomed", owner_user_id=user.id))
    asyncio.run(directory.set_status(doomed.org_id, status))

    response = client.get(ME, headers=signed_in(user.id))

    assert response.status_code == HTTPStatus.OK, response.text
    assert [org["slug"] for org in response.json()["orgs"]] == ["kept"]


def test_a_user_in_no_org_sees_an_empty_list(client: TestClient) -> None:
    """A fresh sign-up has a profile and no orgs yet."""
    user = create_user("new@example.com")

    response = client.get(ME, headers=signed_in(user.id))

    assert response.status_code == HTTPStatus.OK, response.text
    assert response.json() == {"id": user.id, "email": "new@example.com", "display_name": "", "orgs": []}


def test_an_ingest_key_is_refused(client: TestClient) -> None:
    """An ingest key is not a session: with no verified claims the route answers 401."""
    headers = {**make_request_context_headers(), "Authorization": f"Bearer {INGEST_KEY}"}

    assert client.get(ME, headers=headers).status_code == HTTPStatus.UNAUTHORIZED


def test_a_verified_subject_with_no_user_is_refused(client: TestClient) -> None:
    """A token whose user was deleted names nobody, so it gets 401 rather than an empty profile."""
    assert client.get(ME, headers=signed_in("user-deleted")).status_code == HTTPStatus.UNAUTHORIZED


def test_a_disabled_user_is_refused(client: TestClient) -> None:
    """A disabled account keeps no session, even with a token still inside its lifetime."""
    user = create_user("off@example.com")
    get_users().update(user.id, disabled=True)

    assert client.get(ME, headers=signed_in(user.id)).status_code == HTTPStatus.UNAUTHORIZED
