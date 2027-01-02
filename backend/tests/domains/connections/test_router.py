"""The integration connection routes, through the public HTTP interface."""

from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Final
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from fastapi import HTTPException, status
from fastapi.testclient import TestClient
from webbpulse.events.webhooks import signature_headers
from webbpulse.http.safe_client import async_safe_client
from webbpulse.tenancy import EnvelopeOpenFailed, OrgContext, OrgId

from app.db import repository
from app.domains.alert_rules.store import NANOS_PER_SECOND, new_time_ordered_id
from app.domains.connections.dependencies import build_keyring, get_connection_service, get_connection_store
from app.domains.connections.models import Connection, OAuthCredential
from app.domains.connections.outbound import Outbound, OutboundError
from app.domains.connections.providers import pkce_challenge
from app.domains.connections.service import ConnectionService, RefreshInProgressError
from app.domains.connections.settings import ConnectionsSettings, get_connections_settings
from app.domains.connections.store import DynamoConnectionStore, connection_key
from app.domains.connections.vault import CredentialVault
from app.domains.projects.dependencies import get_org_context
from app.settings import get_settings
from app.wiring import DOMAINS, build_app
from tests.domains.connections.conftest import PUBLIC_ADDRESS, REDIRECT_URL, WEBHOOK_URL, FakeServices, build_service
from tests.domains.projects.conftest import org_context

if TYPE_CHECKING:
    from collections.abc import Iterator

    from mypy_boto3_dynamodb.service_resource import Table
    from webbpulse.tenancy import OrgRole

ORG_ID: Final = "01JF00000000000000000000AA"
"""The org the caller belongs to."""

OTHER_ORG_ID: Final = "01JF00000000000000000000BB"
"""Another org."""

BASE_PATH: Final = f"/v1/orgs/{ORG_ID}/integrations"
"""The caller's integrations."""

OTHER_PATH: Final = f"/v1/orgs/{OTHER_ORG_ID}/integrations"
"""The other org's integrations."""

SECRET_MARKERS: Final = ("access-secret", "refresh-secret", "whsec_", "url-path-token", "sealed")
"""Text that only a credential, or its stored form, contains."""

KINDS: Final = ("standupless", "linear", "webhook")
"""Every kind of connection."""


@dataclass
class World:
    """Who is signed in and what time it is; tests change it between requests.

    Attributes:
        role: The caller's role in every org they belong to.
        user_id: The caller.
        orgs: The orgs the caller belongs to.
        now: The clock.
    """

    role: OrgRole = "admin"
    user_id: str = "user-1"
    orgs: set[str] = field(default_factory=lambda: {ORG_ID})
    now: datetime = datetime(2026, 12, 27, 12, tzinfo=UTC)

    def context(self, org_id: str) -> OrgContext:
        """Resolve the caller's membership of the path's org.

        Args:
            org_id: The org the path names.

        Returns:
            The membership.

        Raises:
            HTTPException: 404 for an org the caller is not in.
        """
        if org_id not in self.orgs:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)
        return OrgContext(org=org_context(self.role, OrgId(org_id)).org, user_id=self.user_id, role=self.role)

    def unix_nano(self) -> int:
        """Read the clock.

        Returns:
            The current time in Unix nanoseconds.
        """
        return int(self.now.timestamp()) * NANOS_PER_SECOND


@pytest.fixture
def world() -> World:
    """Provide the signed-in caller and clock."""
    return World()


@pytest.fixture
def store(table: Table) -> DynamoConnectionStore:
    """Provide the store over the mocked main table."""
    del table
    return DynamoConnectionStore(repository(get_settings()))


@pytest.fixture
def service(
    store: DynamoConnectionStore, key_settings: ConnectionsSettings, services: FakeServices, world: World
) -> ConnectionService:
    """Provide the service over mocked AWS and the fake services."""
    del store
    return build_service(key_settings, services, world.unix_nano)


@pytest.fixture
def client(store: DynamoConnectionStore, service: ConnectionService, world: World) -> Iterator[TestClient]:
    """Serve the connections domain as the signed-in caller."""
    app = build_app([DOMAINS["connections"]])
    app.dependency_overrides[get_org_context] = world.context
    app.dependency_overrides[get_connection_store] = lambda: store
    app.dependency_overrides[get_connection_service] = lambda: service
    with TestClient(app) as test_client:
        yield test_client


def _start(client: TestClient, kind: str, base: str = BASE_PATH) -> dict[str, str]:
    """Start a sign-in and read the consent page's parameters."""
    response = client.post(f"{base}/oauth/start", json={"kind": kind, "name": f"{kind} link"})
    assert response.status_code == status.HTTP_200_OK, response.text
    query = parse_qs(urlsplit(response.json()["authorize_url"]).query)
    return {name: values[0] for name, values in query.items()}


def _connect(client: TestClient, kind: str, base: str = BASE_PATH) -> str:
    """Connect one kind of service and return the connection's id."""
    if kind == "webhook":
        response = client.post(f"{base}/webhooks", json={"name": "webhook link", "url": WEBHOOK_URL})
        assert response.status_code == status.HTTP_201_CREATED, response.text
        return str(response.json()["connection"]["connection_id"])
    state = _start(client, kind, base)["state"]
    response = client.post(f"{base}/oauth/complete", json={"state": state, "code": "one-time-code"})
    assert response.status_code == status.HTTP_201_CREATED, response.text
    return str(response.json()["connection_id"])


def _assert_no_secret(text: str) -> None:
    """Check that a text holds no part of any credential."""
    assert [marker for marker in SECRET_MARKERS if marker in text] == []


@pytest.mark.parametrize(
    ("kind", "target"),
    [("standupless", "Acme Standupless"), ("linear", "Acme Linear"), ("webhook", "hooks.example.com")],
)
def test_get_and_list_never_carry_the_credential(client: TestClient, kind: str, target: str) -> None:
    """Every kind reads back with its target and without any part of its credential."""
    connection_id = _connect(client, kind)

    one = client.get(f"{BASE_PATH}/{connection_id}")
    listed = client.get(BASE_PATH)

    assert one.json() == {
        "connection_id": connection_id,
        "kind": kind,
        "name": f"{kind} link",
        "target": target,
        "status": "connected",
        "created_by": "user-1",
        "created_at": "2026-12-27T12:00:00.000Z",
        "updated_at": "2026-12-27T12:00:00.000Z",
    }
    assert listed.json()["items"] == [one.json()]
    _assert_no_secret(one.text)
    _assert_no_secret(listed.text)


@pytest.mark.parametrize("kind", KINDS)
def test_the_stored_item_holds_no_plaintext(client: TestClient, table: Table, kind: str) -> None:
    """The table holds a sealed envelope, never a token, signing secret or full URL."""
    connection_id = _connect(client, kind)

    item = table.get_item(Key=connection_key(ORG_ID, connection_id)).get("Item", {})

    stored = json.dumps(item, default=str)
    assert item.get("sealed")
    assert [marker for marker in SECRET_MARKERS[:-1] if marker in stored] == []


def test_the_signing_secret_is_shown_once_and_not_cached(client: TestClient) -> None:
    """Creating a webhook answers a fresh secret each time, marked not to be stored."""
    body = {"name": "hook", "url": WEBHOOK_URL}

    first = client.post(f"{BASE_PATH}/webhooks", json=body)
    second = client.post(f"{BASE_PATH}/webhooks", json=body)

    assert first.json()["signing_secret"].startswith("whsec_")
    assert first.json()["signing_secret"] != second.json()["signing_secret"]
    assert first.headers["cache-control"] == "no-store"
    assert "url-path-token" not in first.text


@pytest.mark.parametrize(
    "url",
    [
        "http://hooks.example.com/x",
        "https://127.0.0.1/x",
        "https://169.254.169.254/latest/meta-data",
        "https://internal.example.com/x",
        "https://user:pass@hooks.example.com/x",
        "not a url",
    ],
)
def test_a_webhook_url_must_be_public_https(client: TestClient, url: str) -> None:
    """A URL that is not https or reaches a private address is refused without being echoed."""
    response = client.post(f"{BASE_PATH}/webhooks", json={"name": "hook", "url": url})

    assert response.status_code == status.HTTP_400_BAD_REQUEST
    assert url not in response.text
    assert client.get(BASE_PATH).json()["items"] == []


def test_an_address_that_turns_private_is_refused_when_sending() -> None:
    """A host that passed when saved but now resolves privately is not reached."""
    outbound = Outbound(client=lambda: async_safe_client(resolver=lambda _host, _port: ["10.0.0.5"]))

    with pytest.raises(OutboundError) as caught:
        asyncio.run(outbound.post("https://hooks.example.com/x"))

    assert caught.value.code == "blocked_address"


def test_a_redirect_is_not_followed() -> None:
    """The production client hands back a redirect rather than following it to another address."""
    seen: list[str] = []

    def answer(request: httpx.Request) -> httpx.Response:
        """Redirect every request to the metadata address."""
        seen.append(str(request.url))
        return httpx.Response(302, headers={"Location": "https://169.254.169.254/"})

    outbound = Outbound(
        client=lambda: async_safe_client(
            resolver=lambda _host, _port: [PUBLIC_ADDRESS],
            transport_for_host=lambda _host: httpx.MockTransport(answer),
        )
    )

    response = asyncio.run(outbound.post("https://hooks.example.com/x"))

    assert response.status_code == status.HTTP_302_FOUND
    assert len(seen) == 1


def test_the_standupless_sign_in_uses_pkce_and_no_secret(client: TestClient, services: FakeServices) -> None:
    """The consent page gets a challenge, and the exchange proves it with the matching verifier."""
    consent = _start(client, "standupless")
    client.post(f"{BASE_PATH}/oauth/complete", json={"state": consent["state"], "code": "one-time-code"})

    [(request, form)] = services.to("/token")
    assert str(request.url) == "https://api.standupless.dev/api/auth/token"
    assert consent["code_challenge_method"] == "S256"
    assert consent["code_challenge"] == pkce_challenge(form["code_verifier"])
    assert consent["redirect_uri"] == form["redirect_uri"] == REDIRECT_URL
    assert consent["resource"] == form["resource"] == "https://api.standupless.dev/api/mcp"
    assert consent["state"].partition(".")[0] == ORG_ID
    assert form["client_id"] == "client-standupless"
    assert "client_secret" not in form


def test_the_linear_sign_in_acts_as_the_application(client: TestClient, services: FakeServices) -> None:
    """Linear is asked for application access with comma separated scopes."""
    consent = _start(client, "linear")
    client.post(f"{BASE_PATH}/oauth/complete", json={"state": consent["state"], "code": "one-time-code"})

    [(request, form)] = services.to("/token")
    assert str(request.url) == "https://api.linear.app/oauth/token"
    assert consent["actor"] == "app"
    assert consent["scope"] == "read,write"
    assert consent["code_challenge"] == pkce_challenge(form["code_verifier"])
    assert "client_secret" not in form


def test_a_sign_in_finishes_once(client: TestClient, services: FakeServices) -> None:
    """A replayed callback is refused without calling the service again."""
    body = {"state": _start(client, "linear")["state"], "code": "one-time-code"}

    first = client.post(f"{BASE_PATH}/oauth/complete", json=body)
    replay = client.post(f"{BASE_PATH}/oauth/complete", json=body)

    assert (first.status_code, replay.status_code) == (status.HTTP_201_CREATED, status.HTTP_400_BAD_REQUEST)
    assert len(services.to("/token")) == 1


def test_a_sign_in_expires(client: TestClient, world: World, services: FakeServices) -> None:
    """A sign-in cannot be finished after ten minutes, whether or not DynamoDB has expired it."""
    state = _start(client, "linear")["state"]
    world.now += timedelta(minutes=10)

    response = client.post(f"{BASE_PATH}/oauth/complete", json={"state": state, "code": "one-time-code"})

    assert response.status_code == status.HTTP_400_BAD_REQUEST
    assert services.requests == []


def test_only_the_user_who_started_a_sign_in_finishes_it(client: TestClient, world: World) -> None:
    """Another admin cannot finish it, and trying does not spend it."""
    body = {"state": _start(client, "linear")["state"], "code": "one-time-code"}

    world.user_id = "user-2"
    other = client.post(f"{BASE_PATH}/oauth/complete", json=body)
    world.user_id = "user-1"
    own = client.post(f"{BASE_PATH}/oauth/complete", json=body)

    assert (other.status_code, own.status_code) == (status.HTTP_400_BAD_REQUEST, status.HTTP_201_CREATED)


def test_a_sign_in_cannot_be_finished_in_another_org(client: TestClient, world: World, services: FakeServices) -> None:
    """The same user in two orgs cannot carry a state from one to the other."""
    world.orgs = {ORG_ID, OTHER_ORG_ID}
    state = _start(client, "linear")["state"]

    response = client.post(f"{OTHER_PATH}/oauth/complete", json={"state": state, "code": "one-time-code"})

    assert response.status_code == status.HTTP_400_BAD_REQUEST
    assert services.requests == []


@pytest.mark.parametrize(
    ("refusal", "expected"),
    [("invalid_grant", status.HTTP_400_BAD_REQUEST), ("invalid_client", status.HTTP_502_BAD_GATEWAY)],
)
def test_a_refused_code_connects_nothing(
    client: TestClient, services: FakeServices, refusal: str, expected: int
) -> None:
    """The caller's bad code is a 400, and Spanwake's own misconfiguration is a 502."""
    services.refuse_tokens(refusal)
    state = _start(client, "linear")["state"]

    response = client.post(f"{BASE_PATH}/oauth/complete", json={"state": state, "code": "one-time-code"})

    assert response.status_code == expected
    assert client.get(BASE_PATH).json()["items"] == []


def test_a_grant_that_cannot_be_used_is_given_back(client: TestClient, services: FakeServices) -> None:
    """When the workspace cannot be read, the new grant is revoked and nothing is stored."""
    services.api_status = 500
    state = _start(client, "standupless")["state"]

    response = client.post(f"{BASE_PATH}/oauth/complete", json={"state": state, "code": "one-time-code"})

    assert response.status_code == status.HTTP_502_BAD_GATEWAY
    assert [form["token"] for _, form in services.to("/revoke")] == ["refresh-secret-1"]
    assert client.get(BASE_PATH).json()["items"] == []


@pytest.mark.parametrize("kind", KINDS)
def test_a_working_connection_tests_ok(client: TestClient, kind: str) -> None:
    """Every kind can be tested."""
    connection_id = _connect(client, kind)

    response = client.post(f"{BASE_PATH}/{connection_id}/test")

    assert response.json() == {"ok": True, "error": None, "http_status": None}


def test_a_webhook_test_is_signed_with_the_shown_secret(
    client: TestClient, services: FakeServices, world: World
) -> None:
    """The receiver can verify the test event with the secret it was given."""
    created = client.post(f"{BASE_PATH}/webhooks", json={"name": "hook", "url": WEBHOOK_URL}).json()

    client.post(f"{BASE_PATH}/{created['connection']['connection_id']}/test")

    [(request, _)] = services.requests
    now = int(world.now.timestamp())
    expected = signature_headers(created["signing_secret"], request.content, timestamp=now)
    assert str(request.url) == WEBHOOK_URL
    assert json.loads(request.content)["type"] == "connection.test"
    assert {name: request.headers[name] for name in expected} == dict(expected)


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize(
    ("api_status", "offline", "oauth_error"),
    [(401, False, "credential_rejected"), (500, False, "unexpected_response"), (200, True, "unreachable")],
)
def test_a_failed_test_tells_only_the_category(  # noqa: PLR0913
    client: TestClient, services: FakeServices, kind: str, *, api_status: int, offline: bool, oauth_error: str
) -> None:
    """The answer names the failure and the status, never the service's own words."""
    connection_id = _connect(client, kind)
    services.api_status, services.offline = api_status, offline

    response = client.post(f"{BASE_PATH}/{connection_id}/test")

    expected = "unexpected_response" if kind == "webhook" and not offline else oauth_error
    assert response.status_code == status.HTTP_200_OK
    assert response.json() == {"ok": False, "error": expected, "http_status": None if offline else api_status}
    assert "leaky-body" not in response.text


@pytest.mark.parametrize("kind", ["standupless", "linear"])
def test_an_expiring_grant_is_renewed_and_kept(
    client: TestClient, services: FakeServices, service: ConnectionService, world: World, kind: str
) -> None:
    """Opening near expiry spends the refresh token once and stores the rotated one."""
    connection_id = _connect(client, kind)
    world.now += timedelta(minutes=59, seconds=30)

    first = asyncio.run(service.open(ORG_ID, connection_id))
    second = asyncio.run(service.open(ORG_ID, connection_id))

    refreshes = [form for _, form in services.to("/token") if form["grant_type"] == "refresh_token"]
    assert [form["refresh_token"] for form in refreshes] == ["refresh-secret-1"]
    assert first.credential == second.credential
    assert isinstance(first.credential, OAuthCredential)
    assert (first.credential.access_token, first.credential.refresh_token) == ("access-secret-2", "refresh-secret-2")


def test_two_renewals_cannot_race(
    client: TestClient, services: FakeServices, service: ConnectionService, store: DynamoConnectionStore, world: World
) -> None:
    """While one request holds the lease another is told to wait, and a lapsed lease is taken over."""
    connection_id = _connect(client, "standupless")
    world.now += timedelta(hours=2)
    now = int(world.now.timestamp())
    asyncio.run(store.lease_refresh(ORG_ID, connection_id, lease="other", now_unix=now, until_unix=now + 30))

    with pytest.raises(RefreshInProgressError):
        asyncio.run(service.open(ORG_ID, connection_id))
    tested = client.post(f"{BASE_PATH}/{connection_id}/test").json()
    world.now += timedelta(seconds=31)
    asyncio.run(service.open(ORG_ID, connection_id))

    assert tested["error"] == "refresh_in_progress"
    assert len(services.to("/token")) == 2


def test_a_refused_renewal_asks_for_reconnection(client: TestClient, services: FakeServices, world: World) -> None:
    """Once the service ends the grant, the connection says so and stops calling it."""
    connection_id = _connect(client, "linear")
    world.now += timedelta(hours=2)
    services.refuse_tokens("invalid_grant")

    first = client.post(f"{BASE_PATH}/{connection_id}/test").json()
    calls = len(services.requests)
    second = client.post(f"{BASE_PATH}/{connection_id}/test").json()

    assert first["error"] == second["error"] == "credential_rejected"
    assert len(services.requests) == calls
    assert client.get(f"{BASE_PATH}/{connection_id}").json()["status"] == "needs_reconnect"


def test_an_outage_does_not_ask_for_reconnection(client: TestClient, services: FakeServices, world: World) -> None:
    """A renewal that failed for the service's own reasons is tried again on the next use."""
    connection_id = _connect(client, "linear")
    world.now += timedelta(hours=2)
    services.offline = True
    failed = client.post(f"{BASE_PATH}/{connection_id}/test").json()
    services.offline = False

    recovered = client.post(f"{BASE_PATH}/{connection_id}/test").json()

    assert failed["error"] == "unreachable"
    assert recovered["ok"] is True


def test_disconnecting_during_a_renewal_revokes_the_new_grant(
    client: TestClient, services: FakeServices, store: DynamoConnectionStore, world: World
) -> None:
    """A grant renewed after its connection was deleted is not left alive."""
    connection_id = _connect(client, "linear")
    world.now += timedelta(hours=2)
    renew = services._token

    def delete_then_renew() -> httpx.Response:
        """Delete the connection while the token endpoint answers."""
        store._repo.delete(connection_key(ORG_ID, connection_id))
        return renew()

    services._token = delete_then_renew
    response = client.post(f"{BASE_PATH}/{connection_id}/test")

    assert response.status_code == status.HTTP_404_NOT_FOUND
    assert [form["token"] for _, form in services.to("/revoke")] == ["refresh-secret-2"]


@pytest.mark.parametrize("kind", KINDS)
def test_disconnecting_removes_the_credential_and_the_grant(
    client: TestClient, services: FakeServices, table: Table, kind: str
) -> None:
    """The item is gone and an OAuth grant is ended at the service."""
    connection_id = _connect(client, kind)

    deleted = client.delete(f"{BASE_PATH}/{connection_id}")

    assert deleted.status_code == status.HTTP_204_NO_CONTENT
    assert "Item" not in table.get_item(Key=connection_key(ORG_ID, connection_id))
    assert client.get(f"{BASE_PATH}/{connection_id}").status_code == status.HTTP_404_NOT_FOUND
    assert client.delete(f"{BASE_PATH}/{connection_id}").status_code == status.HTTP_404_NOT_FOUND
    revoked = [form["token"] for _, form in services.to("/revoke")]
    assert revoked == ([] if kind == "webhook" else ["refresh-secret-1"])


def test_disconnecting_works_while_the_service_is_down(client: TestClient, services: FakeServices) -> None:
    """The stored credential goes even when the grant cannot be ended."""
    connection_id = _connect(client, "linear")
    services.offline = True

    assert client.delete(f"{BASE_PATH}/{connection_id}").status_code == status.HTTP_204_NO_CONTENT
    assert client.get(BASE_PATH).json()["items"] == []


def test_nothing_secret_is_logged(
    client: TestClient, services: FakeServices, world: World, caplog: pytest.LogCaptureFixture
) -> None:
    """A full life of every kind, failures included, logs no part of a credential."""
    caplog.set_level(logging.DEBUG, logger="app")
    for kind in KINDS:
        connection_id = _connect(client, kind)
        world.now += timedelta(hours=2)
        client.post(f"{BASE_PATH}/{connection_id}/test")
        services.api_status = services.revoke_status = 500
        client.post(f"{BASE_PATH}/{connection_id}/test")
        client.delete(f"{BASE_PATH}/{connection_id}")
        services.api_status = services.revoke_status = 200

    assert "connection_revoke_failed kind=linear" in caplog.text
    _assert_no_secret(caplog.text)
    assert "one-time-code" not in caplog.text


@pytest.mark.parametrize("kind", KINDS)
def test_an_opened_credential_hides_itself(client: TestClient, service: ConnectionService, kind: str) -> None:
    """Printing an opened connection, by accident or in a traceback, shows no secret."""
    connection_id = _connect(client, kind)

    opened = asyncio.run(service.open(ORG_ID, connection_id))

    assert [marker for marker in SECRET_MARKERS[:-1] if marker in repr(opened)] == []


def test_a_sealed_credential_does_not_open_elsewhere(
    client: TestClient, store: DynamoConnectionStore, key_settings: ConnectionsSettings
) -> None:
    """A sealed value copied onto another connection or into another org is refused."""
    first, second = _connect(client, "webhook"), _connect(client, "webhook")
    connection = asyncio.run(store.get(ORG_ID, first))
    assert connection is not None
    vault = CredentialVault(build_keyring(key_settings))

    for org_id, connection_id in ((ORG_ID, second), (OTHER_ORG_ID, first)):
        with pytest.raises(EnvelopeOpenFailed):
            asyncio.run(vault.open(org_id, connection_id, connection.sealed))


@pytest.mark.parametrize(
    ("method", "suffix"), [("GET", ""), ("POST", "/test"), ("DELETE", "")], ids=["get", "test", "delete"]
)
@pytest.mark.parametrize("member_of_both", [True, False])
def test_another_orgs_connection_does_not_exist(  # noqa: PLR0913
    client: TestClient, world: World, services: FakeServices, method: str, suffix: str, *, member_of_both: bool
) -> None:
    """No per-id route finds a connection through the wrong org, and the connection is untouched."""
    connection_id = _connect(client, "linear")
    calls = len(services.requests)
    world.orgs = {ORG_ID, OTHER_ORG_ID} if member_of_both else {OTHER_ORG_ID}
    paths = [f"{OTHER_PATH}/{connection_id}{suffix}"]
    if not member_of_both:
        paths.append(f"{BASE_PATH}/{connection_id}{suffix}")

    codes = {client.request(method, path).status_code for path in paths}

    world.orgs = {ORG_ID}
    assert codes == {status.HTTP_404_NOT_FOUND}
    assert len(services.requests) == calls
    assert client.get(f"{BASE_PATH}/{connection_id}").status_code == status.HTTP_200_OK


def test_the_list_holds_only_the_orgs_own_connections(client: TestClient, world: World) -> None:
    """One org's list neither shows nor counts another's, nor any started sign-in."""
    world.orgs = {ORG_ID, OTHER_ORG_ID}
    own = _connect(client, "webhook")
    _connect(client, "webhook", OTHER_PATH)
    _start(client, "linear")

    page = client.get(BASE_PATH).json()

    assert [item["connection_id"] for item in page["items"]] == [own]
    assert page["total"] == 1


def test_the_list_pages_oldest_first(client: TestClient, world: World) -> None:
    """The cursor walks the list, and another org's cursor is refused."""
    world.orgs = {ORG_ID, OTHER_ORG_ID}
    ids = []
    for _ in range(3):
        ids.append(_connect(client, "webhook"))
        world.now += timedelta(seconds=1)

    first = client.get(BASE_PATH, params={"limit": 2}).json()
    second = client.get(BASE_PATH, params={"limit": 2, "cursor": first["next_cursor"]}).json()
    foreign = client.get(OTHER_PATH, params={"cursor": first["next_cursor"]})

    assert [item["connection_id"] for item in first["items"] + second["items"]] == ids
    assert second["next_cursor"] is None
    assert foreign.status_code == status.HTTP_400_BAD_REQUEST


def test_a_member_reads_but_does_not_manage(client: TestClient, world: World) -> None:
    """Connecting, testing and disconnecting need an admin."""
    connection_id = _connect(client, "webhook")
    state = _start(client, "linear")["state"]
    world.role = "member"

    writes = [
        client.post(f"{BASE_PATH}/webhooks", json={"name": "hook", "url": WEBHOOK_URL}),
        client.post(f"{BASE_PATH}/oauth/start", json={"kind": "linear", "name": "x"}),
        client.post(f"{BASE_PATH}/oauth/complete", json={"state": state, "code": "one-time-code"}),
        client.post(f"{BASE_PATH}/{connection_id}/test"),
        client.delete(f"{BASE_PATH}/{connection_id}"),
    ]

    assert {response.status_code for response in writes} == {status.HTTP_403_FORBIDDEN}
    assert client.get(BASE_PATH).status_code == status.HTTP_200_OK
    assert client.get(f"{BASE_PATH}/{connection_id}").status_code == status.HTTP_200_OK


def _store_linear(store: DynamoConnectionStore, settings: ConnectionsSettings, world: World) -> str:
    """Store a Linear connection sealed under the given settings' key."""
    connection_id = new_time_ordered_id(world.unix_nano())
    credential = OAuthCredential(access_token="access-secret-1")  # noqa: S106
    sealed = asyncio.run(CredentialVault(build_keyring(settings)).seal(ORG_ID, connection_id, credential))
    connection = Connection(
        connection_id=connection_id,
        org_id=ORG_ID,
        kind="linear",
        name="orphan",
        target="",
        status="connected",
        sealed=sealed,
        created_by="user-1",
        created_at_unix_nano=world.unix_nano(),
        updated_at_unix_nano=world.unix_nano(),
    )
    asyncio.run(store.create(connection))
    return connection_id


def test_an_unconfigured_deployment_answers_503(
    store: DynamoConnectionStore, key_settings: ConnectionsSettings, services: FakeServices, world: World
) -> None:
    """Without a key or client ids nothing is stored in the clear; the routes say they are not ready."""
    unconfigured = build_service(ConnectionsSettings(), services, world.unix_nano)
    app = build_app([DOMAINS["connections"]])
    app.dependency_overrides[get_org_context] = world.context
    app.dependency_overrides[get_connection_store] = lambda: store
    app.dependency_overrides[get_connection_service] = lambda: unconfigured

    with TestClient(app) as test_client:
        webhook = test_client.post(f"{BASE_PATH}/webhooks", json={"name": "hook", "url": WEBHOOK_URL})
        started = test_client.post(f"{BASE_PATH}/oauth/start", json={"kind": "linear", "name": "x"})
        listed = test_client.get(BASE_PATH)
        connection_id = _store_linear(store, key_settings, world)
        tested = test_client.post(f"{BASE_PATH}/{connection_id}/test")
        deleted = test_client.delete(f"{BASE_PATH}/{connection_id}")

    assert tested.status_code == status.HTTP_503_SERVICE_UNAVAILABLE
    assert deleted.status_code == status.HTTP_204_NO_CONTENT
    assert webhook.status_code == started.status_code == status.HTTP_503_SERVICE_UNAVAILABLE
    assert listed.json()["items"] == []


def test_the_deployed_service_reads_its_settings(
    table: Table, key_settings: ConnectionsSettings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The environment Terraform sets is enough to seal a credential and offer both sign-ins."""
    del table
    monkeypatch.setenv("CONNECTIONS_TENANT_CMK_ARN", key_settings.tenant_cmk_arn)
    monkeypatch.setenv("CONNECTIONS_KEY_STORE_TABLE", key_settings.key_store_table)
    monkeypatch.setenv("CONNECTIONS_OAUTH_REDIRECT_URL", REDIRECT_URL)
    monkeypatch.setenv("CONNECTIONS_STANDUPLESS_API_URL", "https://api.staging.standupless.dev")
    monkeypatch.setenv("CONNECTIONS_STANDUPLESS_CLIENT_ID", "client-standupless")
    caches = (get_connections_settings, get_connection_store, get_connection_service)
    for cached in caches:
        cached.cache_clear()

    started = asyncio.run(get_connection_service().start_sign_in(ORG_ID, "user-1", kind="standupless", name="x"))

    for cached in caches:
        cached.cache_clear()
    assert started.authorize_url.startswith("https://api.staging.standupless.dev/api/auth/authorize?")


def test_an_unknown_connection_is_not_found(client: TestClient, world: World) -> None:
    """An id nobody has is a 404 on every per-id route."""
    unknown = new_time_ordered_id(world.unix_nano())

    assert client.get(f"{BASE_PATH}/{unknown}").status_code == status.HTTP_404_NOT_FOUND
    assert client.post(f"{BASE_PATH}/{unknown}/test").status_code == status.HTTP_404_NOT_FOUND
    assert client.delete(f"{BASE_PATH}/{unknown}").status_code == status.HTTP_404_NOT_FOUND
