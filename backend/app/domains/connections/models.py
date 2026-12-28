"""Connection models: a stored connection, its opened credential, and the request bodies.

A credential exists in the clear only in `OAuthCredential` and `WebhookCredential`. Neither shows
its secrets in a repr or a validation error, and no response model is built from either.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Annotated, Final, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

if TYPE_CHECKING:
    from webbpulse.tenancy import SealedSecret

CONNECTION_ID_PATTERN: Final = r"^[0-9a-f]{32}$"
"""The shape of a connection id, which an alert rule's sink accepts."""

CONNECTION_PAGE_SIZE: Final = 50
"""The connections a page holds unless asked otherwise."""

MAX_CONNECTION_PAGE_SIZE: Final = 100
"""The most connections one page holds."""

MAX_URL_LENGTH: Final = 2048
"""The longest webhook URL accepted."""

OAuthKind = Literal["standupless", "linear"]
"""The services connected by OAuth."""

ConnectionKind = Literal["standupless", "linear", "webhook"]
"""Every service a connection can reach."""

ConnectionStatus = Literal["connected", "needs_reconnect"]
"""Whether the credential works, or the service has refused to renew it."""

TestError = Literal[
    "blocked_address",
    "credential_rejected",
    "refresh_in_progress",
    "unexpected_response",
    "unreachable",
]
"""Why a connection test failed."""

ConnectionName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
"""A connection's display name."""


class _Body(BaseModel):
    """Base for every request body: immutable, and unknown fields are refused."""

    model_config = ConfigDict(frozen=True, extra="forbid")


class WebhookCreate(_Body):
    """A webhook to connect.

    Attributes:
        name: The display name.
        url: The https URL alerts are posted to.
    """

    name: ConnectionName
    url: Annotated[str, StringConstraints(min_length=1, max_length=MAX_URL_LENGTH)]


class OAuthStart(_Body):
    """A request to connect a service by OAuth.

    Attributes:
        kind: The service.
        name: The connection's display name.
    """

    kind: OAuthKind
    name: ConnectionName


class OAuthComplete(_Body):
    """What the service sent back to the console.

    Attributes:
        state: The state the sign-in started with.
        code: The one-time authorization code.
    """

    state: Annotated[str, StringConstraints(min_length=1, max_length=512)] = Field(repr=False)
    code: Annotated[str, StringConstraints(min_length=1, max_length=4096)] = Field(repr=False)


class _Credential(BaseModel):
    """Base for opened credentials: immutable, with values kept out of validation errors."""

    model_config = ConfigDict(frozen=True, hide_input_in_errors=True)


class OAuthCredential(_Credential):
    """An opened OAuth grant.

    Attributes:
        type: Marks the credential as an OAuth grant.
        access_token: The bearer token.
        refresh_token: The one-time token that renews it, or None when the service gave none.
        expires_at_unix: When the access token expires, or 0 when the service did not say.
    """

    type: Literal["oauth"] = "oauth"
    access_token: str = Field(repr=False, min_length=1)
    refresh_token: str | None = Field(default=None, repr=False)
    expires_at_unix: int = 0


class WebhookCredential(_Credential):
    """An opened webhook destination; the URL is a secret too, since many carry a token in the path.

    Attributes:
        type: Marks the credential as a webhook.
        url: The full URL.
        signing_secret: The secret deliveries are signed with.
    """

    type: Literal["webhook"] = "webhook"
    url: str = Field(repr=False)
    signing_secret: str = Field(repr=False)


Credential = Annotated[OAuthCredential | WebhookCredential, Field(discriminator="type")]
"""Either kind of opened credential."""


@dataclass(frozen=True, slots=True)
class Connection:
    """A stored connection, its credential still sealed.

    Attributes:
        connection_id: The id.
        org_id: The owning org.
        kind: The service.
        name: The display name.
        target: The workspace connected to, or a webhook's host; empty when the service did not say.
        status: Whether the credential works.
        sealed: The sealed credential.
        created_by: The user who connected it.
        created_at_unix_nano: When it was connected.
        updated_at_unix_nano: When it, or its credential, last changed.
    """

    connection_id: str
    org_id: str
    kind: ConnectionKind
    name: str
    target: str
    status: ConnectionStatus
    sealed: SealedSecret
    created_by: str
    created_at_unix_nano: int
    updated_at_unix_nano: int


@dataclass(frozen=True, slots=True)
class PendingSignIn:
    """An OAuth sign-in that has started and not finished.

    Attributes:
        org_id: The org connecting.
        state_hash: The SHA-256 of the state, which names the item.
        user_id: The user who started it, the only one who may finish it.
        kind: The service.
        name: The connection's display name.
        sealed_verifier: The sealed PKCE verifier.
        expires_at_unix: When it can no longer be finished.
    """

    org_id: str
    state_hash: str
    user_id: str
    kind: OAuthKind
    name: str
    sealed_verifier: SealedSecret
    expires_at_unix: int


@dataclass(frozen=True, slots=True)
class OpenedConnection:
    """A connection and its usable credential, for a delivery. Never put one in a response or a log.

    Attributes:
        connection: The connection.
        credential: The opened credential.
    """

    connection: Connection
    credential: OAuthCredential | WebhookCredential


@dataclass(frozen=True, slots=True)
class TestOutcome:
    """What a connection test found.

    Attributes:
        error: Why it failed, or None when the service accepted it.
        http_status: The status the service answered with, when that is what failed.
    """

    error: TestError | None = None
    http_status: int | None = None
