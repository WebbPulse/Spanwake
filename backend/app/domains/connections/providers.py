"""The OAuth clients for Standupless and Linear, which behave alike at every step.

Both sign-ins use the authorization code grant with PKCE as a public client, so Spanwake holds no
client secret for either. Each service differs only in its endpoints, scopes and extra parameters,
and in the request that names the connected workspace, which is also how a connection is tested.
"""

from __future__ import annotations

import base64
import hashlib
import json
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Final
from urllib.parse import urlencode

from fastapi import status
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.domains.connections.models import OAuthCredential, OAuthKind
from app.domains.connections.outbound import OutboundError

if TYPE_CHECKING:
    from collections.abc import Mapping

    import httpx

    from app.domains.connections.outbound import Outbound
    from app.domains.connections.settings import ConnectionsSettings

MAX_ACCOUNT_LENGTH: Final = 200
"""The longest workspace name kept."""

LINEAR_AUTHORIZE_URL: Final = "https://linear.app/oauth/authorize"
"""Where Linear asks for consent."""

LINEAR_API_URL: Final = "https://api.linear.app"
"""Linear's API origin."""


class _Answer(BaseModel):
    """Base for a service's answers, with values kept out of validation errors."""

    model_config = ConfigDict(frozen=True, hide_input_in_errors=True)


class _TokenAnswer(_Answer):
    """A token endpoint's success.

    Attributes:
        access_token: The bearer token.
        refresh_token: The token that renews it, when one was given.
        expires_in: The access token's life in seconds, when it was given.
    """

    access_token: str = Field(repr=False, min_length=1)
    refresh_token: str | None = Field(default=None, repr=False)
    expires_in: int | None = None


class _TokenRefusal(_Answer):
    """A token endpoint's refusal.

    Attributes:
        error: The OAuth error code; `invalid_grant` means the code or refresh token is no longer good.
    """

    error: str


class _Named(_Answer):
    """Something with a name.

    Attributes:
        name: The name.
    """

    name: str


class _LinearData(_Answer):
    """The data of Linear's identity query.

    Attributes:
        organization: The connected workspace.
    """

    organization: _Named


class _LinearAnswer(_Answer):
    """Linear's answer to the identity query.

    Attributes:
        data: The result, which must be present.
    """

    data: _LinearData


class _ToolText(_Answer):
    """One text block of a Standupless tool's answer.

    Attributes:
        text: The tool's JSON.
    """

    text: str


class _ToolResult(_Answer):
    """A Standupless tool's answer.

    Attributes:
        content: The text blocks.
        is_error: Whether the tool refused.
    """

    content: tuple[_ToolText, ...] = Field(min_length=1)
    is_error: bool = Field(default=False, alias="isError")


class _ToolAnswer(_Answer):
    """The JSON-RPC envelope around a Standupless tool's answer.

    Attributes:
        result: The answer, which must be present.
    """

    result: _ToolResult


def pkce_challenge(verifier: str) -> str:
    """Derive the S256 challenge of a PKCE verifier.

    Args:
        verifier: The verifier.

    Returns:
        The challenge.
    """
    return base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()


@dataclass(frozen=True, slots=True)
class OAuthProvider(ABC):
    """One service's OAuth client.

    Attributes:
        kind: The service.
        client_id: Spanwake's public client id there.
        redirect_url: The console page the service sends the caller back to.
        authorize_url: Where the caller consents.
        token_url: Where codes and refresh tokens are exchanged.
        revoke_url: Where a grant is given up.
        scope: The scopes asked for.
        authorize_params: What else the service's consent page needs.
        token_params: What else the service's token endpoint needs.
        outbound: Sends the requests.
    """

    kind: OAuthKind
    client_id: str
    redirect_url: str
    authorize_url: str
    token_url: str
    revoke_url: str
    scope: str
    outbound: Outbound
    authorize_params: Mapping[str, str] = field(default_factory=dict[str, str])
    token_params: Mapping[str, str] = field(default_factory=dict[str, str])

    @property
    def configured(self) -> bool:
        """Whether this deployment is registered with the service."""
        return bool(self.client_id and self.redirect_url)

    def consent_url(self, *, state: str, verifier: str) -> str:
        """Build the page the caller consents on.

        Args:
            state: The sign-in's state.
            verifier: The PKCE verifier, of which only the challenge is sent.

        Returns:
            The URL.
        """
        query = {
            "response_type": "code",
            "client_id": self.client_id,
            "redirect_uri": self.redirect_url,
            "scope": self.scope,
            "state": state,
            "code_challenge": pkce_challenge(verifier),
            "code_challenge_method": "S256",
            **self.authorize_params,
        }
        return f"{self.authorize_url}?{urlencode(query)}"

    async def exchange(self, *, code: str, verifier: str, now_unix: int) -> OAuthCredential:
        """Exchange an authorization code for a grant.

        Args:
            code: The code.
            verifier: The PKCE verifier.
            now_unix: The current time in epoch seconds.

        Returns:
            The grant.

        Raises:
            OutboundError: `credential_rejected` when the service refuses the code.
        """
        form = {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": self.redirect_url,
            "code_verifier": verifier,
        }
        return await self._token(form, now_unix=now_unix, fallback_refresh_token=None)

    async def refresh(self, refresh_token: str, *, now_unix: int) -> OAuthCredential:
        """Renew a grant, spending its refresh token.

        Args:
            refresh_token: The refresh token.
            now_unix: The current time in epoch seconds.

        Returns:
            The renewed grant.

        Raises:
            OutboundError: `credential_rejected` when the grant is over.
        """
        form = {"grant_type": "refresh_token", "refresh_token": refresh_token}
        return await self._token(form, now_unix=now_unix, fallback_refresh_token=refresh_token)

    async def revoke(self, credential: OAuthCredential) -> None:
        """Give up a grant.

        Args:
            credential: The grant.

        Raises:
            OutboundError: When the service did not confirm it.
        """
        token = credential.refresh_token or credential.access_token
        hint = "refresh_token" if credential.refresh_token else "access_token"
        form = {"token": token, "token_type_hint": hint, "client_id": self.client_id}
        _check(await self.outbound.post(self.revoke_url, form=form))

    async def _token(
        self, form: Mapping[str, str], *, now_unix: int, fallback_refresh_token: str | None
    ) -> OAuthCredential:
        """Call the token endpoint.

        Args:
            form: The grant's own fields.
            now_unix: The current time in epoch seconds.
            fallback_refresh_token: The refresh token to keep when the answer has none.

        Returns:
            The grant.

        Raises:
            OutboundError: When the service refuses or answers something else.
        """
        response = await self.outbound.post(
            self.token_url, form={**form, "client_id": self.client_id, **self.token_params}
        )
        if not response.is_success:
            over = _parse(_TokenRefusal, response).error == "invalid_grant"
            raise OutboundError("credential_rejected" if over else "unexpected_response", response.status_code)
        answer = _parse(_TokenAnswer, response)
        return OAuthCredential(
            access_token=answer.access_token,
            refresh_token=answer.refresh_token or fallback_refresh_token,
            expires_at_unix=now_unix + answer.expires_in if answer.expires_in else 0,
        )

    @abstractmethod
    async def account_name(self, access_token: str) -> str:
        """Ask the service which workspace a token acts in, which also proves the token works.

        Args:
            access_token: The token.

        Returns:
            The workspace's name.

        Raises:
            OutboundError: `credential_rejected` when the service refuses the token.
        """


class LinearProvider(OAuthProvider):
    """Linear's OAuth client, acting as the Spanwake application rather than the person."""

    __slots__ = ()

    async def account_name(self, access_token: str) -> str:
        """Ask Linear which workspace a token acts in.

        Args:
            access_token: The token.

        Returns:
            The workspace's name.

        Raises:
            OutboundError: `credential_rejected` when Linear refuses the token.
        """
        response = await self.outbound.post(
            f"{LINEAR_API_URL}/graphql",
            headers={"Authorization": f"Bearer {access_token}"},
            json={"query": "query { organization { name } }"},
        )
        _check(response)
        return _parse(_LinearAnswer, response).data.organization.name[:MAX_ACCOUNT_LENGTH]


@dataclass(frozen=True, slots=True)
class StanduplessProvider(OAuthProvider):
    """Standupless's OAuth client. Its tokens are honoured only at its MCP endpoint.

    Attributes:
        mcp_url: The MCP endpoint, which is also the resource every token is bound to.
    """

    mcp_url: str = ""

    async def account_name(self, access_token: str) -> str:
        """Ask Standupless which workspace a token acts in.

        Args:
            access_token: The token.

        Returns:
            The workspace's name.

        Raises:
            OutboundError: `credential_rejected` when Standupless refuses the token.
        """
        response = await self.outbound.post(
            self.mcp_url,
            headers={"Authorization": f"Bearer {access_token}", "Accept": "application/json"},
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": "get_workspace", "arguments": {}},
            },
        )
        _check(response)
        result = _parse(_ToolAnswer, response).result
        if result.is_error:
            code = "unexpected_response"
            raise OutboundError(code, response.status_code)
        try:
            name = _Named.model_validate_json(result.content[0].text).name
        except ValidationError:
            name = ""
        return name[:MAX_ACCOUNT_LENGTH]


def build_providers(settings: ConnectionsSettings, outbound: Outbound) -> dict[OAuthKind, OAuthProvider]:
    """Build both services' OAuth clients.

    Args:
        settings: The connections settings.
        outbound: Sends the requests.

    Returns:
        The clients by kind, configured or not.
    """
    standupless = settings.standupless_api_url.rstrip("/")
    issuer = f"{standupless}/api/auth"
    resource = {"resource": f"{standupless}/api/mcp"}
    return {
        "standupless": StanduplessProvider(
            kind="standupless",
            client_id=settings.standupless_client_id,
            redirect_url=settings.oauth_redirect_url,
            authorize_url=f"{issuer}/authorize",
            token_url=f"{issuer}/token",
            revoke_url=f"{issuer}/revoke",
            scope="issues:read issues:write comments:write teams:read settings:read",
            authorize_params=resource,
            token_params=resource,
            outbound=outbound,
            mcp_url=f"{standupless}/api/mcp",
        ),
        "linear": LinearProvider(
            kind="linear",
            client_id=settings.linear_client_id,
            redirect_url=settings.oauth_redirect_url,
            authorize_url=LINEAR_AUTHORIZE_URL,
            token_url=f"{LINEAR_API_URL}/oauth/token",
            revoke_url=f"{LINEAR_API_URL}/oauth/revoke",
            scope="read,write",
            authorize_params={"actor": "app"},
            outbound=outbound,
        ),
    }


def _check(response: httpx.Response) -> None:
    """Refuse an answer that is not a success.

    Args:
        response: The answer.

    Raises:
        OutboundError: `credential_rejected` for a 401 or 403, `unexpected_response` otherwise.
    """
    if response.is_success:
        return
    refused = response.status_code in {status.HTTP_401_UNAUTHORIZED, status.HTTP_403_FORBIDDEN}
    raise OutboundError("credential_rejected" if refused else "unexpected_response", response.status_code)


def _parse[AnswerT: _Answer](model: type[AnswerT], response: httpx.Response) -> AnswerT:
    """Read an answer's body, dropping it from the error when it is not what was expected.

    Args:
        model: The expected shape.
        response: The answer.

    Returns:
        The parsed body.

    Raises:
        OutboundError: `unexpected_response` when the body has another shape.
    """
    try:
        return model.model_validate(json.loads(response.content))
    except ValueError:
        failure = OutboundError("unexpected_response", response.status_code)
    raise failure
