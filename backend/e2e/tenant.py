"""The throwaway user, org, project and ingest key one deployed e2e run works with.

Every name and the password follow from the run id, so the workflow's cleanup job can sign in as
the run's user and delete everything without receiving a credential from the suite. The password
comes from a signature by the staging identity key, which only the deploy role can ask for, so
the run id alone reveals nothing.

No credential reaches a report. Dataclasses keep them out of their `repr`, a failure while one is
in hand is raised again as a `TenantError` without the original traceback, and each is masked in
the runner log before it is first used.
"""

from __future__ import annotations

import hashlib
import os
import time
from collections import Counter
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from http import HTTPStatus
from typing import TYPE_CHECKING, Final, Protocol

import httpx
from botocore.exceptions import BotoCoreError, ClientError
from webbpulse.e2e.ephemeral import (
    CREATE_PATH,
    Credentials,
    EphemeralUser,
    describe_delete_failure,
    describe_error_body,
    ephemeral_email,
)
from webbpulse.e2e.identity import login

from app.domains.compaction.planning import CompactionPolicy
from app.domains.ingest.otlp import PROTOBUF_MEDIA_TYPE

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Mapping, Sequence

    from google.protobuf.message import Message
    from webbpulse.e2e.client import E2EClient
    from webbpulse.e2e.identity import IdentitySession

DERIVATION_CONTEXT: Final = "spanwake:e2e-user-password:v1:"
"""What the password signature covers besides the run id. Its colons can never appear in the
signing input of a JWT, so the signature can never be replayed as a token."""

ADMIN_TOKEN_SECONDS: Final = 120
"""How long a minted admin token lives: enough for the one or two calls it is minted for."""

KEY_LIFETIME: Final = timedelta(hours=2)
"""When the ingest key stops working by itself, should every deletion fail."""

REMOVAL_ATTEMPTS: Final = 3
REMOVAL_RETRY_SECONDS: Final = 5.0

BATCH_GAP_SECONDS: Final = 75.0
"""The pause between batches, longer than staging's 60 second Firehose buffer, so each batch is
delivered as a file of its own."""

BATCHES_PER_HOUR: Final = CompactionPolicy().min_small_files + 2
"""One more batch than the fewest files compaction rewrites, in case two share a file."""

MAX_BATCHES: Final = 2 * BATCHES_PER_HOUR - 1
"""Enough batches to fill one UTC hour even when the run crosses into the next."""

INGEST_TIMEOUT_SECONDS: Final = 30.0
"""How long one binary batch may take to be answered."""

SERVICE_NAME: Final = "spanwake-e2e"
"""The service every e2e log record names."""


class TenantError(RuntimeError):
    """A step of the run's setup or removal failed. The message never holds a credential."""


class Signer(Protocol):
    """The part of `webbpulse.identity.tokens.KmsSigner` the password needs."""

    def sign(self, signing_input: bytes) -> bytes:
        """Sign bytes deterministically.

        Args:
            signing_input: The bytes to sign.

        Returns:
            The signature.
        """
        ...


type Mask = Callable[[str], None]
"""Hides one value in the runner log."""

type MintAdmin = Callable[[], str]
"""Mints a fresh, short-lived admin token."""


@dataclass(frozen=True, kw_only=True)
class RunAccount:
    """The names and password one run attempt uses.

    Attributes:
        run_id: The workflow run id and attempt, as `<run>-<attempt>`.
        password: The user's password.
    """

    run_id: str
    password: str = field(repr=False)

    @property
    def email(self) -> str:
        """The user's address, on a domain that can never receive mail."""
        return ephemeral_email(self.run_id)

    @property
    def org_slug(self) -> str:
        """The org's slug, which is also its name."""
        return f"e2e-{self.run_id}"


@dataclass(frozen=True, kw_only=True)
class Profile:
    """What `GET /v1/me` says about the signed-in user.

    Attributes:
        email: Their address.
        orgs: Their role in each of their orgs, by org id.
    """

    email: str
    orgs: dict[str, str]


@dataclass(frozen=True, kw_only=True)
class Tenant:
    """What a journey needs of the run's org.

    Attributes:
        email: The owner's address.
        org_id: The org.
        project_id: Its one project.
        key_id: The ingest key's id.
        api: A client signed in as the org's owner.
        ingest: A client carrying the ingest key.
    """

    email: str
    org_id: str
    project_id: str
    key_id: str
    api: E2EClient = field(repr=False)
    ingest: E2EClient = field(repr=False)

    def send_logs(self, body: dict[str, object]) -> httpx.Response:
        """Post one OTLP log batch with the ingest key.

        Args:
            body: The batch.

        Returns:
            The answer.
        """
        with guarded("POST /v1/logs"):
            return self.ingest.post("/v1/logs", json=body)

    def send_traces(self, body: dict[str, object]) -> httpx.Response:
        """Post one OTLP trace batch with the ingest key.

        Args:
            body: The batch.

        Returns:
            The answer.
        """
        with guarded("POST /v1/traces"):
            return self.ingest.post("/v1/traces", json=body)

    def send_protobuf(self, path: str, message: Message) -> httpx.Response:
        """Post one OTLP batch in the binary encoding with the ingest key.

        `E2EClient` sends only JSON and form bodies, so this opens a client of its own.

        Args:
            path: The signal's ingest path.
            message: The export request.

        Returns:
            The answer.
        """
        headers = {
            **self.ingest.gate_headers,
            "authorization": f"Bearer {self.ingest.token}",
            "content-type": PROTOBUF_MEDIA_TYPE,
        }
        with (
            guarded(f"POST {path}"),
            httpx.Client(
                base_url=self.ingest.base_url, transport=self.ingest.transport, timeout=INGEST_TIMEOUT_SECONDS
            ) as client,
        ):
            return client.post(path, content=message.SerializeToString(), headers=headers)

    def call(self, method: str, path: str, *, accepted: HTTPStatus, body: dict[str, object] | None = None) -> bytes:
        """Make one request as the org's owner and insist on its status.

        Args:
            method: The HTTP method.
            path: The path.
            accepted: The one status that is not a failure.
            body: The JSON body, or None to send none.

        Returns:
            The answer's body.

        Raises:
            TenantError: When the route answers anything else.
        """
        step = f"{method} {path}"
        with guarded(step):
            response = self.api.request(method, path, json=body)
            _require(response, step, accepted)
            return response.content

    def profile(self) -> Profile:
        """Read the signed-in user's own profile and orgs.

        Returns:
            The profile.

        Raises:
            TenantError: When the profile route does not answer 200.
        """
        with guarded("GET /v1/me"):
            response = self.api.get("/v1/me")
            _require(response, "GET /v1/me", HTTPStatus.OK)
            body = response.json()
            orgs = {str(org["org_id"]): str(org["role"]) for org in body["orgs"]}
            return Profile(email=str(body["email"]), orgs=orgs)

    def ingested_bytes(self) -> int:
        """Read what the org has ingested this month.

        Returns:
            The metered bytes.

        Raises:
            TenantError: When the usage route does not answer 200.
        """
        return self.split_bytes()[0]

    def split_bytes(self) -> tuple[int, int]:
        """Read what the org has ingested this month, and how much of it is split by signal.

        Returns:
            The metered bytes and the sum of every signal's bytes, zero when there is no split.

        Raises:
            TenantError: When the usage route does not answer 200.
        """
        path = f"/v1/orgs/{self.org_id}/usage"
        with guarded(f"GET {path}"):
            response = self.api.get(path)
            _require(response, f"GET {path}", HTTPStatus.OK)
            month = response.json()["current"]
            signals = (month.get("signals") or {}).values()
            return int(month["ingested_bytes"]), sum(int(signal["ingested_bytes"]) for signal in signals)


@contextmanager
def guarded(step: str) -> Iterator[None]:
    """Raise any failure of a step again without its traceback, whose frames hold credentials.

    Args:
        step: What was being done.

    Yields:
        Nothing.

    Raises:
        TenantError: When the step failed.
    """
    try:
        yield
    except TenantError as error:
        message = str(error)
    except (RuntimeError, BotoCoreError, ClientError) as error:
        message = f"{step} failed: {error}"
    except (httpx.HTTPError, ValueError, KeyError, TypeError) as error:
        message = f"{step} failed with {type(error).__name__}."
    else:
        return
    raise TenantError(message) from None


def mask_in_runner_log(value: str) -> None:
    """Have GitHub Actions replace a value with asterisks from here on; elsewhere do nothing.

    Args:
        value: The value to hide.
    """
    if value and os.environ.get("GITHUB_ACTIONS") == "true":
        os.write(2, f"\n::add-mask::{value}\n".encode())


def derive_account(signer: Signer, run_id: str) -> RunAccount:
    """Work out one run attempt's account, the same way in the suite and in the cleanup job.

    Args:
        signer: The staging identity key.
        run_id: The workflow run id and attempt.

    Returns:
        The account.

    Raises:
        TenantError: When the run id is empty or the key cannot sign.
    """
    if not run_id:
        msg = "A run account needs a run id."
        raise TenantError(msg)
    with guarded("Deriving the run's password"):
        signature = signer.sign(f"{DERIVATION_CONTEXT}{run_id}".encode())
        return RunAccount(run_id=run_id, password=f"Aa1-{hashlib.sha256(signature).hexdigest()}")


def open_tenant(client: E2EClient, account: RunAccount, *, mint_admin: MintAdmin, mask: Mask) -> Tenant:
    """Create the run's user, sign it in, and create its org, project and ingest key.

    Args:
        client: A client carrying no identity.
        account: The run's account.
        mint_admin: Mints the token that creates the user.
        mask: Hides each credential in the log.

    Returns:
        The tenant.

    Raises:
        TenantError: When any step fails. There is no other user to fall back to.
    """
    with guarded("Creating the run's tenant"):
        response = _create_user(client, account, mint_admin(), mask)
        _require(response, f"POST {CREATE_PATH}", HTTPStatus.CREATED)
        session = _sign_in(client, account, mask)
        org_id = _create_org(session.client, account, HTTPStatus.CREATED)
        projects = f"/v1/orgs/{org_id}/projects"
        project = session.client.post(projects, json={"name": account.org_slug})
        _require(project, f"POST {projects}", HTTPStatus.CREATED)
        project_id = str(project.json()["project_id"])
        keys = f"{projects}/{project_id}/api-keys"
        expires_at = (datetime.now(UTC) + KEY_LIFETIME).isoformat()
        key = session.client.post(
            keys, json={"name": account.org_slug, "scopes": ["ingest:write"], "expires_at": expires_at}
        )
        _require(key, f"POST {keys}", HTTPStatus.CREATED)
        secret = str(key.json()["secret"])
        mask(secret)
        return Tenant(
            email=account.email,
            org_id=org_id,
            project_id=project_id,
            key_id=str(key.json()["key_id"]),
            api=session.client,
            ingest=client.with_token(secret),
        )


def revoke_key(tenant: Tenant) -> None:
    """Revoke the run's ingest key.

    Args:
        tenant: The run's tenant.

    Raises:
        TenantError: When the key was not revoked.
    """
    path = f"/v1/orgs/{tenant.org_id}/projects/{tenant.project_id}/api-keys/{tenant.key_id}"
    with guarded(f"DELETE {path}"):
        _require(tenant.api.delete(path), f"DELETE {path}", HTTPStatus.NO_CONTENT)


def remove_run(
    client: E2EClient,
    account: RunAccount,
    *,
    mint_admin: MintAdmin,
    mask: Mask,
    sleep: Callable[[float], None] = time.sleep,
) -> None:
    """Delete everything a run attempt may have left, however far it got, and prove it is gone.

    Creating the user again is the probe: it succeeds only when no such user is left. A user that
    is still there is signed in to delete its org, which revokes every key in it, and is deleted
    last, because nobody else could delete the org afterwards.

    Args:
        client: A client carrying no identity.
        account: The run attempt's account.
        mint_admin: Mints the token that creates and deletes the user.
        mask: Hides each credential in the log.
        sleep: Waits between attempts.

    Raises:
        TenantError: When something could still be left after the last attempt.
    """
    for attempt in range(1, REMOVAL_ATTEMPTS + 1):
        try:
            _remove_once(client, account, mint_admin=mint_admin, mask=mask)
        except TenantError:
            if attempt == REMOVAL_ATTEMPTS:
                raise
            sleep(REMOVAL_RETRY_SECONDS)
        else:
            return


def logs_body(messages: Sequence[str], *, at: datetime) -> dict[str, object]:
    """Build an OTLP log batch whose records carry explicit times, so a resend is identical.

    Args:
        messages: One record's text each.
        at: When the records happened.

    Returns:
        The request body.
    """
    nanoseconds = int(at.timestamp()) * 1_000_000_000
    records = [
        {"timeUnixNano": str(nanoseconds + index), "severityText": "INFO", "body": {"stringValue": message}}
        for index, message in enumerate(messages)
    ]
    resource = {"attributes": [{"key": "service.name", "value": {"stringValue": SERVICE_NAME}}]}
    return {"resourceLogs": [{"resource": resource, "scopeLogs": [{"logRecords": records}]}]}


def spans_body(trace_id: str, spans: Mapping[str, str], *, at: datetime) -> dict[str, object]:
    """Build an OTLP trace batch of one-second server spans.

    Args:
        trace_id: The trace they belong to, in hex.
        spans: Each span's name, by its id in hex.
        at: When they started.

    Returns:
        The request body.
    """
    start = int(at.timestamp()) * 1_000_000_000
    records = [
        {
            "traceId": trace_id,
            "spanId": span_id,
            "name": name,
            "kind": 2,
            "startTimeUnixNano": str(start),
            "endTimeUnixNano": str(start + 1_000_000_000),
        }
        for span_id, name in spans.items()
    ]
    resource = {"attributes": [{"key": "service.name", "value": {"stringValue": SERVICE_NAME}}]}
    return {"resourceSpans": [{"resource": resource, "scopeSpans": [{"spans": records}]}]}


def fill_one_hour(
    send: Callable[[int, datetime], None],
    *,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
    sleep: Callable[[float], None] = time.sleep,
) -> datetime:
    """Send spaced batches until one UTC hour holds more files than compaction leaves alone.

    Args:
        send: Sends the batch with this index, stamped with this time.
        now: Reads the time.
        sleep: Waits between batches.

    Returns:
        The start of the filled hour.

    Raises:
        TenantError: When no hour filled within `MAX_BATCHES`.
    """
    sent: Counter[datetime] = Counter()
    for index in range(MAX_BATCHES):
        if index:
            sleep(BATCH_GAP_SECONDS)
        at = now()
        send(index, at)
        hour = at.replace(minute=0, second=0, microsecond=0)
        sent[hour] += 1
        if sent[hour] == BATCHES_PER_HOUR:
            return hour
    msg = f"No UTC hour took {BATCHES_PER_HOUR} of {MAX_BATCHES} batches."
    raise TenantError(msg)


def _remove_once(client: E2EClient, account: RunAccount, *, mint_admin: MintAdmin, mask: Mask) -> None:
    """Make one pass at deleting a run attempt's org and user.

    Args:
        client: A client carrying no identity.
        account: The run attempt's account.
        mint_admin: Mints the token that creates and deletes the user.
        mask: Hides each credential in the log.

    Raises:
        TenantError: When a step fails.
    """
    with guarded("Removing the run's tenant"):
        response = _create_user(client, account, mint_admin(), mask)
        if response.status_code == HTTPStatus.CREATED:
            user_id = str(response.json()["user_id"])
        else:
            _require(response, f"POST {CREATE_PATH}", HTTPStatus.CONFLICT)
            session = _sign_in(client, account, mask)
            user_id = session.user_id
            _delete_org(session.client, account)
        credentials = Credentials(email=account.email, password=account.password, user_id=user_id, ephemeral=True)
        admin = mint_admin()
        mask(admin)
        failure = describe_delete_failure(
            client, EphemeralUser(credentials=credentials, user_id=user_id), admin_token=admin
        )
        if failure:
            raise TenantError(failure)


def _create_user(client: E2EClient, account: RunAccount, admin_token: str, mask: Mask) -> httpx.Response:
    """Ask the ephemeral user route for the run's user.

    Args:
        client: A client carrying no identity.
        account: The run's account.
        admin_token: Authorizes the route.
        mask: Hides each credential in the log.

    Returns:
        The answer: 201 when it was created, 409 when it already exists.
    """
    mask(admin_token)
    mask(account.password)
    body = {"email": account.email, "password": account.password, "attributes": {}}
    return client.with_token(admin_token).post(CREATE_PATH, json=body)


def _sign_in(client: E2EClient, account: RunAccount, mask: Mask) -> IdentitySession:
    """Sign in as the run's user through the real login route.

    Args:
        client: A client carrying no identity.
        account: The run's account.
        mask: Hides each credential in the log.

    Returns:
        The session.
    """
    session = login(client, account.email, account.password)
    for value in (session.access_token, session.refresh_token, *session.refresh_cookies.values()):
        mask(value)
    return session


def _create_org(api: E2EClient, account: RunAccount, *accepted: HTTPStatus) -> str:
    """Create the run's org, or find it: the same create by its owner answers the existing org.

    Args:
        api: A client signed in as the run's user.
        account: The run's account.
        accepted: The statuses that name the org.

    Returns:
        The org's id, or an empty string when the slug belongs to a deleted org.

    Raises:
        TenantError: When the route answers anything else.
    """
    response = api.post("/v1/orgs", json={"name": account.org_slug, "slug": account.org_slug})
    if response.status_code == HTTPStatus.CONFLICT and HTTPStatus.CONFLICT in accepted:
        return ""
    _require(response, "POST /v1/orgs", *accepted)
    return str(response.json()["org_id"])


def _delete_org(api: E2EClient, account: RunAccount) -> None:
    """Delete the run's org if it has one, which revokes its keys and deletes its projects.

    Args:
        api: A client signed in as the run's user.
        account: The run's account.

    Raises:
        TenantError: When the org could not be deleted.
    """
    org_id = _create_org(api, account, HTTPStatus.CREATED, HTTPStatus.OK, HTTPStatus.CONFLICT)
    if org_id:
        path = f"/v1/orgs/{org_id}"
        _require(api.delete(path), f"DELETE {path}", HTTPStatus.NO_CONTENT)


def _require(response: httpx.Response, step: str, *accepted: HTTPStatus) -> None:
    """Refuse an answer with an unexpected status, describing it without its credentials.

    Args:
        response: The answer.
        step: The request it answers.
        accepted: The expected statuses.

    Raises:
        TenantError: When the status is not one of them.
    """
    if response.status_code not in accepted:
        detail = "" if response.is_success else f" It said: {describe_error_body(response)}"
        msg = f"{step} answered {response.status_code}.{detail}"
        raise TenantError(msg)
