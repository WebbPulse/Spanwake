"""The console's sign-in: sign-up, verification, sign-in and an org-scoped call with the issued token."""

from __future__ import annotations

import asyncio
import re
from http import HTTPStatus
from typing import TYPE_CHECKING, Final

import jwt
import pytest
from fastapi.testclient import TestClient
from webbpulse import composition
from webbpulse.identity import RecordingEmailSender
from webbpulse.testing import make_request_context_headers

from app.domains.identity.router import build_identity_router
from app.domains.projects.dependencies import (
    ORG_DIRECTORY_TABLE_SPEC,
    ORG_MEMBERS_TABLE_SPEC,
    get_api_key_store,
    get_org_directory,
    get_project_store,
)
from app.domains.projects.settings import get_projects_settings
from app.settings import get_settings
from app.wiring import DOMAINS, build_app
from tests.domains.identity.conftest import AUDIENCE, ISSUER

if TYPE_CHECKING:
    from collections.abc import Iterator

    from mypy_boto3_dynamodb.service_resource import DynamoDBServiceResource, Table
    from webbpulse.tenancy import OrgId

EMAIL: Final = "owner@example.com"
"""The address that signs up."""

PASSWORD: Final = "correct horse battery staple 42"  # noqa: S105
"""The new account's password."""

DISCOVERY: Final = "/api/auth/.well-known/openid-configuration"
"""The issuer's discovery document, which the gateway's JWT authorizer reads."""

JWKS: Final = "/api/auth/.well-known/jwks.json"
"""The issuer's public signing keys."""

VERIFY_TOKEN: Final = re.compile(r"token=([A-Za-z0-9_\-.~%]+)")
"""The verification token inside the emailed link."""

INGEST_HOST: Final = "ingest.staging.spanwake.dev"
"""The ingest host the projects settings require."""


@pytest.fixture
def mailbox() -> RecordingEmailSender:
    """Keep the issuer's mail in memory instead of sending it through SES.

    Returns:
        The recording sender.
    """
    return RecordingEmailSender()


@pytest.fixture
def identity_client(
    monkeypatch: pytest.MonkeyPatch,
    identity_environment: None,
    dynamodb_resource: DynamoDBServiceResource,
    table: Table,
    mailbox: RecordingEmailSender,
) -> Iterator[TestClient]:
    """Serve the identity and projects domains over moto tables, with mail recorded.

    Args:
        monkeypatch: The pytest monkeypatch fixture.
        identity_environment: Switches the identity routes on and creates their tables.
        dynamodb_resource: The mocked DynamoDB service resource.
        table: The main table.
        mailbox: Receives the verification mail.

    Yields:
        A test client on the issuer's own origin.
    """
    _ = (identity_environment, table)
    monkeypatch.setenv("PROJECTS_INGEST_HOST", INGEST_HOST)
    prefix = get_settings().dynamodb_table_prefix
    for request in (
        ORG_DIRECTORY_TABLE_SPEC.create_table_request(prefix),
        ORG_MEMBERS_TABLE_SPEC.create_table_request(prefix),
    ):
        dynamodb_resource.create_table(**request).wait_until_exists()
    for cached in (get_org_directory, get_project_store, get_api_key_store, get_projects_settings):
        cached.cache_clear()
    identity = composition.Domain(
        name="identity",
        load_routers=lambda: [build_identity_router(get_settings(), email_sender=mailbox)],
    )
    with TestClient(build_app([DOMAINS["projects"], identity]), base_url="https://testserver") as client:
        yield client
    get_org_directory.cache_clear()


def verified_claims(client: TestClient, access_token: str) -> dict[str, str]:
    """Verify an access token against the issuer's published keys, as the gateway's authorizer does.

    Args:
        client: The client serving the issuer.
        access_token: The token sign-in returned.

    Returns:
        The verified claims, stringified as the native JWT authorizer forwards them.
    """
    keys = jwt.PyJWKSet.from_dict(client.get(JWKS).json())
    header = jwt.get_unverified_header(access_token)
    key = next(item for item in keys.keys if item.key_id == header["kid"])
    claims = jwt.decode(access_token, key=key, algorithms=["RS256"], audience=AUDIENCE, issuer=ISSUER)
    return {name: str(value) for name, value in claims.items()}


def authorized(claims: dict[str, str]) -> dict[str, str]:
    """Build the request context header the JWT authorizer leaves for verified claims.

    Args:
        claims: The verified claims.

    Returns:
        The headers.
    """
    return make_request_context_headers(extra={"authorizer": {"jwt": {"claims": claims}}})


async def _create_org(owner_user_id: str) -> OrgId:
    """Create an active org owned by one user.

    Args:
        owner_user_id: The owner's verified subject.

    Returns:
        The new org's id.
    """
    directory = get_org_directory()
    org = await directory.create_org(slug="acme", name="Acme", owner_user_id=owner_user_id)
    await directory.set_status(org.org_id, "active")
    return org.org_id


def test_the_identity_routes_are_off_by_default(client: TestClient) -> None:
    """Without the switch the API serves no sign-in, so it deploys before its tables exist."""
    assert client.get(DISCOVERY).status_code == HTTPStatus.NOT_FOUND


def test_the_issuer_publishes_its_discovery_document(identity_client: TestClient) -> None:
    """The gateway's JWT authorizer reads the issuer from discovery, byte for byte."""
    response = identity_client.get(DISCOVERY)

    assert response.status_code == HTTPStatus.OK
    assert response.json()["issuer"] == ISSUER


def test_a_new_address_signs_up_verifies_signs_in_and_calls_an_org_route(
    identity_client: TestClient, mailbox: RecordingEmailSender
) -> None:
    """The whole first-run path: register, spend the emailed link, sign in, then list an org's projects."""
    registered = identity_client.post("/api/auth/register", json={"email": EMAIL, "password": PASSWORD})
    assert registered.status_code == HTTPStatus.FORBIDDEN, registered.text
    assert registered.json()["error_code"] == "EMAIL_VERIFICATION_REQUIRED"

    refused = identity_client.post("/api/auth/login", json={"email": EMAIL, "password": PASSWORD})
    assert refused.status_code != HTTPStatus.OK

    message = mailbox.last_for(EMAIL)
    assert message is not None
    link = VERIFY_TOKEN.search(message.text)
    assert link is not None
    confirmed = identity_client.post("/api/auth/verify-email/confirm", json={"token": link.group(1)})
    assert confirmed.status_code == HTTPStatus.OK, confirmed.text
    user_id = confirmed.json()["user_id"]

    login = identity_client.post("/api/auth/login", json={"email": EMAIL, "password": PASSWORD})
    assert login.status_code == HTTPStatus.OK, login.text
    claims = verified_claims(identity_client, login.json()["access_token"])
    assert claims["sub"] == user_id

    org_id = asyncio.run(_create_org(user_id))
    projects = identity_client.get(f"/v1/orgs/{org_id}/projects", headers=authorized(claims))
    assert projects.status_code == HTTPStatus.OK, projects.text


def test_an_unverified_account_is_told_so_only_with_the_right_password(identity_client: TestClient) -> None:
    """The right password answers 401 `EMAIL_NOT_VERIFIED`, and a wrong one never names the address's state."""
    identity_client.post("/api/auth/register", json={"email": EMAIL, "password": PASSWORD})

    unverified = identity_client.post("/api/auth/login", json={"email": EMAIL, "password": PASSWORD})
    wrong = identity_client.post("/api/auth/login", json={"email": EMAIL, "password": f"{PASSWORD}!"})

    assert unverified.status_code == HTTPStatus.UNAUTHORIZED, unverified.text
    assert unverified.json()["error_code"] == "EMAIL_NOT_VERIFIED"
    assert unverified.json()["message"] == "This account may not sign in."
    assert wrong.status_code == HTTPStatus.UNAUTHORIZED, wrong.text
    assert wrong.json().get("error_code") != "EMAIL_NOT_VERIFIED"


def test_an_org_route_without_a_verified_token_is_refused(identity_client: TestClient) -> None:
    """With no authorizer claims the org-scoped routes answer 401, never an anonymous read."""
    org_id = asyncio.run(_create_org("user-somebody"))

    response = identity_client.get(f"/v1/orgs/{org_id}/projects", headers=make_request_context_headers())

    assert response.status_code == HTTPStatus.UNAUTHORIZED


def test_a_refresh_without_a_cookie_is_refused(identity_client: TestClient) -> None:
    """A first-time visitor has no session to refresh."""
    assert identity_client.post("/api/auth/refresh").status_code == HTTPStatus.UNAUTHORIZED


def test_the_deployed_build_mounts_the_issuer_when_switched_on(identity_environment: None) -> None:
    """With `IDENTITY_ENABLED` the registry's own identity domain serves the issuer."""
    _ = identity_environment
    paths = set(build_app().openapi()["paths"])

    assert {"/api/auth/login", "/api/auth/register", "/api/auth/refresh", "/api/auth/logout"} <= paths
