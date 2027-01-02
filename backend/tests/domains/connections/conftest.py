"""Fixtures for the connections domain: a real tenant keyring over mocked KMS, and fake outside services."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from functools import partial
from typing import TYPE_CHECKING, Final
from urllib.parse import parse_qs

import boto3
import httpx
import pytest
from webbpulse.http.safe_client import vet_url
from webbpulse.tenancy.store import kek_store_table_spec

from app.db import repository
from app.domains.connections.dependencies import build_keyring
from app.domains.connections.outbound import Outbound
from app.domains.connections.providers import build_providers
from app.domains.connections.service import Clock, ConnectionService
from app.domains.connections.settings import ConnectionsSettings
from app.domains.connections.store import DynamoConnectionStore
from app.domains.connections.vault import CredentialVault
from app.settings import get_settings

if TYPE_CHECKING:
    from mypy_boto3_dynamodb.service_resource import DynamoDBServiceResource

KEY_TABLE: Final = "spanwake-test-tenant-keys"
"""The key store's physical name."""

REDIRECT_URL: Final = "https://staging.spanwake.dev/integrations/callback"
"""The console's callback page."""

WEBHOOK_URL: Final = "https://hooks.example.com/services/T000/url-path-token"
"""A webhook whose path carries a token, as many do."""

PUBLIC_ADDRESS: Final = "93.184.216.34"
"""What every public host resolves to."""


@dataclass
class FakeServices:
    """Stands in for Standupless, Linear and a webhook receiver.

    Attributes:
        requests: Every request received, with its parsed form.
        issued: How many grants the token endpoints have issued.
        expires_in: The life of each access token issued.
        token_refusal: The OAuth error the token endpoints answer, or None to issue.
        api_status: What the APIs and the webhook answer.
        revoke_status: What the revocation endpoints answer.
        offline: Whether every request fails to connect.
    """

    requests: list[tuple[httpx.Request, dict[str, str]]] = field(default_factory=list)
    issued: int = 0
    expires_in: int = 3600
    token_refusal: str | None = None
    api_status: int = 200
    revoke_status: int = 200
    offline: bool = False

    def __call__(self, request: httpx.Request) -> httpx.Response:
        """Answer one request.

        Args:
            request: The request.

        Returns:
            The service's answer.

        Raises:
            httpx.ConnectError: While offline.
        """
        form = {name: values[0] for name, values in parse_qs(request.content.decode()).items()}
        self.requests.append((request, form))
        if self.offline:
            message = "refused"
            raise httpx.ConnectError(message)
        path = request.url.path
        if path.endswith("/token"):
            return self._token()
        if path.endswith("/revoke"):
            return httpx.Response(self.revoke_status)
        if self.api_status != httpx.codes.OK:
            return httpx.Response(self.api_status, text="token=leaky-body")
        if path == "/graphql":
            return httpx.Response(200, json={"data": {"organization": {"name": "Acme Linear"}}})
        if path == "/api/mcp":
            text = json.dumps({"name": "Acme Standupless"})
            result = {"content": [{"type": "text", "text": text}], "isError": False}
            return httpx.Response(200, json={"jsonrpc": "2.0", "id": 1, "result": result})
        return httpx.Response(204)

    def refuse_tokens(self, error: str) -> None:
        """Make the token endpoints refuse every request from now on.

        Args:
            error: The OAuth error code to answer.
        """
        self.token_refusal = error

    def _token(self) -> httpx.Response:
        """Issue or refuse a grant.

        Returns:
            The token endpoint's answer.
        """
        if self.token_refusal is not None:
            return httpx.Response(400, json={"error": self.token_refusal})
        self.issued += 1
        return httpx.Response(
            200,
            json={
                "access_token": f"access-secret-{self.issued}",
                "refresh_token": f"refresh-secret-{self.issued}",
                "expires_in": self.expires_in,
                "token_type": "Bearer",
            },
        )

    def to(self, suffix: str) -> list[tuple[httpx.Request, dict[str, str]]]:
        """List the requests to one path.

        Args:
            suffix: What the path ends with.

        Returns:
            The requests and their forms.
        """
        return [entry for entry in self.requests if entry[0].url.path.endswith(suffix)]


def _resolve(host: str, port: int) -> list[str]:
    """Resolve a host without DNS.

    Args:
        host: The host.
        port: The port.

    Returns:
        A private address for `internal.example.com`, a public one for anything else.
    """
    del port
    return ["10.0.0.5"] if host == "internal.example.com" else [PUBLIC_ADDRESS]


def fake_outbound(services: FakeServices) -> Outbound:
    """Send every request to the fake services.

    Args:
        services: The fake services.

    Returns:
        The outbound client.
    """
    return Outbound(
        client=lambda: httpx.AsyncClient(transport=httpx.MockTransport(services)),
        vet=partial(vet_url, resolver=_resolve),
    )


def create_key_settings(dynamodb_resource: DynamoDBServiceResource) -> ConnectionsSettings:
    """Create the pooled KMS key and the key store, and name them in settings.

    Args:
        dynamodb_resource: The mocked DynamoDB service resource.

    Returns:
        Settings with both OAuth clients registered.
    """
    dynamodb_resource.create_table(**kek_store_table_spec(KEY_TABLE).create_table_request("")).wait_until_exists()
    key = boto3.client("kms").create_key()
    return ConnectionsSettings(
        tenant_cmk_arn=key["KeyMetadata"]["Arn"],
        key_store_table=KEY_TABLE,
        oauth_redirect_url=REDIRECT_URL,
        standupless_client_id="client-standupless",
        linear_client_id="client-linear",
    )


def build_service(settings: ConnectionsSettings, services: FakeServices, clock: Clock) -> ConnectionService:
    """Build the service over the mocked tables and the fake services.

    Args:
        settings: The connections settings.
        services: The fake services.
        clock: The clock.

    Returns:
        The service.
    """
    outbound = fake_outbound(services)
    return ConnectionService(
        store=DynamoConnectionStore(repository(get_settings())),
        vault=CredentialVault(build_keyring(settings)),
        providers=build_providers(settings, outbound),
        outbound=outbound,
        clock=clock,
    )


@pytest.fixture
def services() -> FakeServices:
    """Provide the fake outside services.

    Returns:
        The services, all answering.
    """
    return FakeServices()


@pytest.fixture
def key_settings(dynamodb_resource: DynamoDBServiceResource) -> ConnectionsSettings:
    """Provide settings naming a mocked KMS key and key store.

    Args:
        dynamodb_resource: The mocked DynamoDB service resource.

    Returns:
        The settings.
    """
    return create_key_settings(dynamodb_resource)
