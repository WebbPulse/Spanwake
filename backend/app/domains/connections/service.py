"""Connecting, opening, testing and disconnecting an org's integrations.

Every method takes the org the caller was authorized for and passes it to the store and the vault,
so another org's connection is indistinguishable from one that does not exist. Alert delivery calls
`ConnectionService.open`, which renews an expiring OAuth grant first.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import secrets
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Final
from urllib.parse import urlsplit

from botocore.exceptions import BotoCoreError, ClientError
from webbpulse.events.webhooks import signature_headers
from webbpulse.http.safe_client import UnsafeDestination
from webbpulse.tenancy import EnvelopeOpenFailed, OrgShredded

from app.domains.alert_rules.store import NANOS_PER_SECOND, new_time_ordered_id
from app.domains.connections.models import (
    Connection,
    OAuthCredential,
    OpenedConnection,
    PendingSignIn,
    TestOutcome,
    WebhookCredential,
)
from app.domains.connections.outbound import OutboundError
from app.domains.connections.vault import ConnectionsNotConfiguredError

if TYPE_CHECKING:
    from collections.abc import Mapping

    from app.domains.connections.models import ConnectionKind, OAuthKind
    from app.domains.connections.outbound import Outbound
    from app.domains.connections.providers import OAuthProvider
    from app.domains.connections.store import DynamoConnectionStore
    from app.domains.connections.vault import CredentialVault

logger = logging.getLogger(__name__)

Clock = Callable[[], int]
"""Returns the current time in Unix nanoseconds."""

SIGN_IN_SECONDS: Final = 600
"""How long a started sign-in may take to finish."""

REFRESH_MARGIN_SECONDS: Final = 60
"""How long before its expiry an access token is renewed."""

REFRESH_LEASE_SECONDS: Final = 30
"""How long one renewal may hold a connection, past the longest the function runs."""

SIGNING_SECRET_PREFIX: Final = "whsec_"  # noqa: S105
"""What every webhook signing secret starts with."""


class ConnectionNotFoundError(Exception):
    """The org has no such connection."""


class InvalidSignInError(Exception):
    """The sign-in expired, was already finished, or was started by someone else."""


class RefreshInProgressError(Exception):
    """Another request is renewing this connection's grant; try again shortly."""


class BlockedWebhookUrlError(Exception):
    """The webhook URL is not a public https address."""


@dataclass(frozen=True, slots=True)
class StartedSignIn:
    """A sign-in the caller continues at the service.

    Attributes:
        authorize_url: Where to send the caller.
        expires_at_unix_nano: When it can no longer be finished.
    """

    authorize_url: str
    expires_at_unix_nano: int


@dataclass(frozen=True, slots=True)
class CreatedWebhook:
    """A new webhook and its signing secret, which is never readable again.

    Attributes:
        connection: The connection.
        signing_secret: The secret.
    """

    connection: Connection
    signing_secret: str


class ConnectionService:
    """Manages every org's connections."""

    def __init__(
        self,
        *,
        store: DynamoConnectionStore,
        vault: CredentialVault,
        providers: Mapping[OAuthKind, OAuthProvider],
        outbound: Outbound,
        clock: Clock = time.time_ns,
    ) -> None:
        """Bind the service.

        Args:
            store: The connection store.
            vault: Seals and opens credentials.
            providers: The OAuth clients by kind.
            outbound: Sends webhooks.
            clock: The clock everything is stamped with.
        """
        self._store = store
        self._vault = vault
        self._providers = providers
        self._outbound = outbound
        self._clock = clock

    async def start_sign_in(self, org_id: str, user_id: str, *, kind: OAuthKind, name: str) -> StartedSignIn:
        """Start connecting a service by OAuth.

        Args:
            org_id: The org.
            user_id: The caller, who alone may finish it.
            kind: The service.
            name: The connection's display name.

        Returns:
            Where to send the caller.

        Raises:
            ConnectionsNotConfiguredError: When this deployment cannot connect the service.
        """
        provider = self._configured(kind)
        state = f"{org_id}.{secrets.token_urlsafe(32)}"
        verifier = secrets.token_urlsafe(64)
        state_hash = _hash(state)
        expires_at_unix = self._now_unix() + SIGN_IN_SECONDS
        await self._store.start_sign_in(
            PendingSignIn(
                org_id=org_id,
                state_hash=state_hash,
                user_id=user_id,
                kind=kind,
                name=name,
                sealed_verifier=await self._vault.seal_verifier(org_id, state_hash, verifier),
                expires_at_unix=expires_at_unix,
            )
        )
        return StartedSignIn(
            authorize_url=provider.consent_url(state=state, verifier=verifier),
            expires_at_unix_nano=expires_at_unix * NANOS_PER_SECOND,
        )

    async def complete_sign_in(self, org_id: str, user_id: str, *, state: str, code: str) -> Connection:
        """Finish connecting a service, giving the grant back if it cannot be stored.

        Args:
            org_id: The org.
            user_id: The caller.
            state: The state the service sent back.
            code: The code the service sent back.

        Returns:
            The connection.

        Raises:
            InvalidSignInError: When the caller has no such sign-in under way in this org.
            ConnectionsNotConfiguredError: When this deployment cannot connect the service.
            OutboundError: When the service refuses the code or cannot be reached.
        """
        state_hash = _hash(state)
        pending = await self._store.take_sign_in(org_id, state_hash, user_id=user_id, now_unix=self._now_unix())
        if pending is None:
            raise InvalidSignInError
        provider = self._configured(pending.kind)
        verifier = await self._vault.open_verifier(org_id, state_hash, pending.sealed_verifier)
        credential = await provider.exchange(code=code, verifier=verifier, now_unix=self._now_unix())
        try:
            target = await provider.account_name(credential.access_token)
            return await self._create(
                org_id, user_id, kind=pending.kind, name=pending.name, target=target, credential=credential
            )
        except Exception:
            await self._revoke(provider, credential)
            raise

    async def create_webhook(self, org_id: str, user_id: str, *, name: str, url: str) -> CreatedWebhook:
        """Connect a webhook and mint its signing secret.

        Args:
            org_id: The org.
            user_id: The caller.
            name: The display name.
            url: Where alerts are posted.

        Returns:
            The connection and its secret.

        Raises:
            BlockedWebhookUrlError: When the URL is not a public https address.
            ConnectionsNotConfiguredError: When this deployment has no key.
        """
        await self._vet(url)
        credential = WebhookCredential(url=url, signing_secret=SIGNING_SECRET_PREFIX + secrets.token_urlsafe(32))
        connection = await self._create(
            org_id, user_id, kind="webhook", name=name, target=urlsplit(url).hostname or "", credential=credential
        )
        return CreatedWebhook(connection=connection, signing_secret=credential.signing_secret)

    async def open(self, org_id: str, connection_id: str) -> OpenedConnection:
        """Open one of an org's connections for use, renewing an OAuth grant that is about to expire.

        Args:
            org_id: The org the caller acts for.
            connection_id: The connection.

        Returns:
            The connection and a credential good for at least the next request.

        Raises:
            ConnectionNotFoundError: When the org has no such connection.
            RefreshInProgressError: When another request is renewing it.
            OutboundError: `credential_rejected` when it must be reconnected, or the renewal's failure.
            ConnectionsNotConfiguredError: When this deployment has no key.
        """
        connection = await self._store.get(org_id, connection_id)
        if connection is None:
            raise ConnectionNotFoundError
        if connection.status == "needs_reconnect":
            code = "credential_rejected"
            raise OutboundError(code)
        credential = await self._vault.open(org_id, connection_id, connection.sealed)
        if isinstance(credential, OAuthCredential) and self._expiring(credential):
            return await self._refresh(org_id, connection_id)
        return OpenedConnection(connection=connection, credential=credential)

    async def test(self, org_id: str, connection_id: str) -> TestOutcome:
        """Check that a connection works: ask the service who it is, or post a signed test event.

        Args:
            org_id: The org.
            connection_id: The connection.

        Returns:
            What happened.

        Raises:
            ConnectionNotFoundError: When the org has no such connection.
            ConnectionsNotConfiguredError: When this deployment has no key.
        """
        try:
            opened = await self.open(org_id, connection_id)
            if isinstance(opened.credential, WebhookCredential):
                await self._send_test_event(connection_id, opened.credential)
            elif opened.connection.kind != "webhook":
                await self._providers[opened.connection.kind].account_name(opened.credential.access_token)
        except RefreshInProgressError:
            return TestOutcome(error="refresh_in_progress")
        except OutboundError as error:
            return TestOutcome(error=error.code, http_status=error.http_status)
        return TestOutcome()

    async def disconnect(self, org_id: str, connection_id: str) -> None:
        """Delete a connection, then ask the service to end an OAuth grant.

        The stored credential always goes, even when the service cannot be reached.

        Args:
            org_id: The org.
            connection_id: The connection.

        Raises:
            ConnectionNotFoundError: When the org has no such connection.
        """
        connection = await self._store.get(org_id, connection_id)
        if connection is None or not await self._store.delete(org_id, connection_id):
            raise ConnectionNotFoundError
        if connection.kind == "webhook":
            return
        try:
            credential = await self._vault.open(org_id, connection_id, connection.sealed)
        except (EnvelopeOpenFailed, OrgShredded, ConnectionsNotConfiguredError, BotoCoreError, ClientError):
            logger.warning("connection_revoke_skipped kind=%s", connection.kind)
            return
        if isinstance(credential, OAuthCredential):
            await self._revoke(self._providers[connection.kind], credential)

    async def _refresh(self, org_id: str, connection_id: str) -> OpenedConnection:
        """Renew an OAuth grant under a lease, so its one-time refresh token is spent once.

        Args:
            org_id: The org.
            connection_id: The connection.

        Returns:
            The connection and its renewed grant.

        Raises:
            ConnectionNotFoundError: When it was deleted meanwhile.
            RefreshInProgressError: When another request holds the lease.
            OutboundError: `credential_rejected` when the grant is over, or the service's failure.
        """
        lease = secrets.token_hex(16)
        now = self._now_unix()
        leased = await self._store.lease_refresh(
            org_id, connection_id, lease=lease, now_unix=now, until_unix=now + REFRESH_LEASE_SECONDS
        )
        if leased is None or leased.kind == "webhook":
            raise RefreshInProgressError
        credential = await self._vault.open(org_id, connection_id, leased.sealed)
        if not isinstance(credential, OAuthCredential) or not self._expiring(credential):
            await self._finish(leased, lease)
            return OpenedConnection(connection=leased, credential=credential)
        provider = self._providers[leased.kind]
        try:
            renewed = await self._renew(provider, credential)
        except OutboundError as error:
            over = error.code == "credential_rejected"
            await self._finish(replace(leased, status="needs_reconnect" if over else leased.status), lease)
            raise
        sealed = await self._vault.seal(org_id, connection_id, renewed)
        saved = await self._store.finish_refresh(
            org_id, connection_id, lease=lease, status="connected", sealed=sealed, updated_at_unix_nano=self._clock()
        )
        if saved is None:
            await self._revoke(provider, renewed)
            raise ConnectionNotFoundError
        return OpenedConnection(connection=saved, credential=renewed)

    async def _renew(self, provider: OAuthProvider, credential: OAuthCredential) -> OAuthCredential:
        """Spend a grant's refresh token.

        Args:
            provider: The service.
            credential: The grant.

        Returns:
            The renewed grant.

        Raises:
            OutboundError: `credential_rejected` when it has no refresh token or the service refuses it.
        """
        if credential.refresh_token is None:
            code = "credential_rejected"
            raise OutboundError(code)
        return await provider.refresh(credential.refresh_token, now_unix=self._now_unix())

    async def _finish(self, leased: Connection, lease: str) -> None:
        """Give up a refresh lease without changing the credential.

        Args:
            leased: The connection, with the status to store.
            lease: The lease.
        """
        await self._store.finish_refresh(
            leased.org_id,
            leased.connection_id,
            lease=lease,
            status=leased.status,
            sealed=None,
            updated_at_unix_nano=self._clock(),
        )

    async def _create(  # noqa: PLR0913
        self,
        org_id: str,
        user_id: str,
        *,
        kind: ConnectionKind,
        name: str,
        target: str,
        credential: OAuthCredential | WebhookCredential,
    ) -> Connection:
        """Seal a credential and store its connection.

        Args:
            org_id: The org.
            user_id: The caller.
            kind: The service.
            name: The display name.
            target: What it is connected to.
            credential: The credential.

        Returns:
            The connection.

        Raises:
            ConnectionsNotConfiguredError: When this deployment has no key.
        """
        now = self._clock()
        connection_id = new_time_ordered_id(now)
        connection = Connection(
            connection_id=connection_id,
            org_id=org_id,
            kind=kind,
            name=name,
            target=target,
            status="connected",
            sealed=await self._vault.seal(org_id, connection_id, credential),
            created_by=user_id,
            created_at_unix_nano=now,
            updated_at_unix_nano=now,
        )
        await self._store.create(connection)
        return connection

    async def _send_test_event(self, connection_id: str, credential: WebhookCredential) -> None:
        """Post a signed `connection.test` event.

        Args:
            connection_id: The connection.
            credential: The webhook.

        Raises:
            OutboundError: When the receiver does not answer with a success.
        """
        now = self._now_unix()
        body = json.dumps({"type": "connection.test", "connection_id": connection_id, "sent_at_unix": now}).encode()
        headers = {
            "Content-Type": "application/json",
            **signature_headers(credential.signing_secret, body, timestamp=now),
        }
        response = await self._outbound.post(credential.url, headers=headers, content=body)
        if not response.is_success:
            code = "unexpected_response"
            raise OutboundError(code, response.status_code)

    async def _revoke(self, provider: OAuthProvider, credential: OAuthCredential) -> None:
        """Ask a service to end a grant, logging rather than raising when it does not.

        Args:
            provider: The service.
            credential: The grant.
        """
        try:
            await provider.revoke(credential)
        except OutboundError as error:
            logger.warning("connection_revoke_failed kind=%s code=%s", provider.kind, error.code)

    async def _vet(self, url: str) -> None:
        """Refuse a webhook URL that is not a public https address.

        Args:
            url: The URL.

        Raises:
            BlockedWebhookUrlError: When it is not.
        """
        try:
            await asyncio.to_thread(self._outbound.vet, url)
        except UnsafeDestination:
            blocked = BlockedWebhookUrlError()
        else:
            return
        raise blocked

    def _configured(self, kind: OAuthKind) -> OAuthProvider:
        """Return a service's OAuth client.

        Args:
            kind: The service.

        Returns:
            The client.

        Raises:
            ConnectionsNotConfiguredError: When this deployment is not registered with it.
        """
        provider = self._providers[kind]
        if not provider.configured:
            raise ConnectionsNotConfiguredError
        return provider

    def _expiring(self, credential: OAuthCredential) -> bool:
        """Whether a grant's access token has expired or is about to.

        Args:
            credential: The grant.

        Returns:
            True when it should be renewed before use.
        """
        return 0 < credential.expires_at_unix <= self._now_unix() + REFRESH_MARGIN_SECONDS

    def _now_unix(self) -> int:
        """Read the clock in epoch seconds.

        Returns:
            The current time.
        """
        return self._clock() // NANOS_PER_SECOND


def _hash(state: str) -> str:
    """Hash a sign-in's state, so the stored item does not reveal it.

    Args:
        state: The state.

    Returns:
        The SHA-256 in hex.
    """
    return hashlib.sha256(state.encode()).hexdigest()
