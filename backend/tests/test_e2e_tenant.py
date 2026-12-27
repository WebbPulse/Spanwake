"""The deployed suite's throwaway tenant: what it makes, what it always removes, what it hides."""

from __future__ import annotations

import base64
import inspect
import json
import re
import zipfile
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

import httpx
import pytest
import webbpulse.e2e as plugin
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa, utils
from webbpulse.e2e import browser, suite
from webbpulse.e2e.client import E2EClient
from webbpulse.e2e.ephemeral import create_ephemeral_user
from webbpulse.e2e.identity import login
from webbpulse.e2e.trace_scrub import scrub_trace

from e2e import cleanup, conftest
from e2e import tenant as module
from e2e.staging import StagingIdentity
from e2e.tenant import (
    BATCHES_PER_HOUR,
    MAX_BATCHES,
    RunAccount,
    TenantError,
    derive_account,
    fill_one_hour,
    guarded,
    logs_body,
    mask_in_runner_log,
    open_tenant,
    remove_run,
    revoke_key,
)

RUN_ID = "12345678901-1"
INGEST_KEY = "swk_live_plaintext"
GATE = "gate-header-value"
REFRESH_COOKIE = "minted-cookie"
SIGNALS = {"logs": {"ingested_bytes": 40}, "spans": {"ingested_bytes": 0}, "errors": {"ingested_bytes": 2}}


class FakeKms:
    """KMS holding one real RSA key, so signatures are deterministic as they are in KMS."""

    def __init__(self) -> None:
        self._key = rsa.generate_private_key(public_exponent=65537, key_size=2048)

    def sign(self, *, KeyId: str, Message: bytes, MessageType: str, SigningAlgorithm: str) -> dict[str, bytes]:  # noqa: N803
        assert (KeyId, MessageType, SigningAlgorithm) == ("key", "DIGEST", "RSASSA_PKCS1_V1_5_SHA_256")
        return {"Signature": self._key.sign(Message, padding.PKCS1v15(), utils.Prehashed(hashes.SHA256()))}

    def get_public_key(self, *, KeyId: str) -> dict[str, bytes]:  # noqa: N803
        assert KeyId == "key"
        der = serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
        return {"PublicKey": self._key.public_key().public_bytes(*der)}


def token_for(subject: str) -> str:
    """Build an unsigned token the plugin can read claims from."""
    parts = ({"alg": "RS256"}, {"sub": subject, "exp": 4102444800})
    return ".".join(base64.urlsafe_b64encode(json.dumps(part).encode()).decode().rstrip("=") for part in parts) + ".sig"


@dataclass
class FakeApi:
    """The routes the helper calls, holding users and orgs the way staging does."""

    users: dict[str, str] = field(default_factory=dict)
    orgs: dict[str, str] = field(default_factory=dict)
    live_keys: set[str] = field(default_factory=set)
    calls: list[str] = field(default_factory=list)
    broken: dict[str, int] = field(default_factory=dict)
    key_request: dict[str, Any] = field(default_factory=dict)

    def client(self) -> E2EClient:
        """Return a client that reaches this API and nothing else."""
        return E2EClient(
            base_url="https://api.test",
            gate_headers={"x-origin-verify": GATE},
            transport=httpx.MockTransport(self.answer),
            per_minute=0,
        )

    def answer(self, request: httpx.Request) -> httpx.Response:
        """Serve one request."""
        call = f"{request.method} {request.url.path}"
        self.calls.append(call)
        for prefix, remaining in self.broken.items():
            if call.startswith(prefix) and remaining:
                self.broken[prefix] = remaining - 1
                return httpx.Response(500, json={"detail": "broken"})
        body = json.loads(request.content) if request.content else {}
        return self.identity_route(call, body) if "/api/auth/" in call else self.org_route(call, body)

    def identity_route(self, call: str, body: dict[str, Any]) -> httpx.Response:
        """Answer one identity call."""
        match call.split("/"):
            case ["POST ", "api", "auth", "e2e", "users"]:
                if body["email"] in self.users:
                    return httpx.Response(409, json={"code": "EPHEMERAL_USER_EXISTS"})
                self.users[body["email"]] = body["password"]
                return httpx.Response(201, json={"user_id": body["email"], "email": body["email"]})
            case ["DELETE ", "api", "auth", "e2e", "users", user_id]:
                return httpx.Response(200, json={"deleted": self.users.pop(user_id, None) is not None})
            case ["POST ", "api", "auth", "login"]:
                if self.users.get(body["email"]) != body["password"]:
                    return httpx.Response(401, json={"detail": "no"})
                return httpx.Response(
                    200,
                    json={"access_token": token_for(body["email"]), "refresh_token": "refresh"},
                    headers={"set-cookie": f"refresh={REFRESH_COOKIE}; Path=/"},
                )
            case _:
                return httpx.Response(404, json={"detail": call})

    def org_route(self, call: str, body: dict[str, Any]) -> httpx.Response:
        """Answer one product call."""
        status, answer = 404, {"detail": call}
        match call.split("/"):
            case ["POST ", "v1", "orgs"]:
                known = self.orgs.get(body["slug"])
                if known != "deleted":
                    self.orgs[body["slug"]] = "live"
                status = {None: 201, "live": 200}.get(known, 409)
                answer = {"org_id": body["slug"]}
            case ["DELETE ", "v1", "orgs", org_id]:
                self.orgs[org_id] = "deleted"
                self.live_keys.clear()
                status = 204
            case ["POST ", "v1", "orgs", _, "projects"]:
                status, answer = 201, {"project_id": "project"}
            case ["POST ", "v1", "orgs", _, "projects", _, "api-keys"]:
                self.key_request = body
                self.live_keys.add("key")
                status, answer = 201, {"key_id": "key", "secret": INGEST_KEY}
            case ["DELETE ", "v1", "orgs", _, "projects", _, "api-keys", key_id]:
                self.live_keys.discard(key_id)
                status = 204
            case ["GET ", "v1", "orgs", _, "usage"]:
                return httpx.Response(200, json={"current": {"ingested_bytes": 42, "signals": SIGNALS}})
            case ["GET ", "v1", "me"]:
                orgs = [{"org_id": slug, "role": "owner"} for slug in self.orgs]
                return httpx.Response(200, json={"email": next(iter(self.users)), "orgs": orgs})
        return httpx.Response(status, json=answer)

    def is_clean(self) -> bool:
        """Whether no user, live org or live key is left."""
        return not self.users and "live" not in self.orgs.values() and not self.live_keys


@pytest.fixture(scope="module")
def kms() -> FakeKms:
    return FakeKms()


@pytest.fixture
def identity(kms: FakeKms) -> StagingIdentity:
    return StagingIdentity(kms=kms, key_id="key", environment="staging", issuer="https://issuer", audience="api")


@pytest.fixture
def account(identity: StagingIdentity) -> RunAccount:
    return derive_account(identity.signer(), RUN_ID)


@pytest.fixture
def api() -> FakeApi:
    return FakeApi()


def remove(api: FakeApi, account: RunAccount, masked: list[str] | None = None) -> None:
    remove_run(
        api.client(),
        account,
        mint_admin=lambda: "admin-token",
        mask=(masked if masked is not None else []).append,
        sleep=lambda _: None,
    )


def test_the_account_is_the_same_wherever_it_is_derived(identity: StagingIdentity, account: RunAccount) -> None:
    assert derive_account(identity.signer(), RUN_ID) == account
    assert derive_account(identity.signer(), "12345678901-2").password != account.password
    assert account.email == f"e2e-{RUN_ID}@e2e.invalid"
    assert account.org_slug == f"e2e-{RUN_ID}"
    assert len(account.org_slug) <= 40


def test_the_password_needs_the_key(account: RunAccount) -> None:
    other = StagingIdentity(kms=FakeKms(), key_id="key", environment="staging", issuer="i", audience="a")
    assert derive_account(other.signer(), RUN_ID).password != account.password


def test_an_account_needs_a_run_id(identity: StagingIdentity) -> None:
    with pytest.raises(TenantError):
        derive_account(identity.signer(), "")


@pytest.mark.parametrize("environment", ["production", "local", ""])
def test_no_other_environment_gets_throwaway_users(kms: FakeKms, environment: str) -> None:
    with pytest.raises(TenantError, match="only on staging"):
        StagingIdentity(kms=kms, key_id="key", environment=environment, issuer="i", audience="a")


def test_the_admin_token_is_short_lived(identity: StagingIdentity) -> None:
    payload = identity.mint_admin().split(".")[1]
    claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    assert claims["roles"] == ["admin"]
    assert claims["exp"] - claims["iat"] <= 120


@pytest.mark.parametrize(("read_only", "mint_enabled"), [(True, True), (True, False), (False, False)])
def test_a_run_that_may_not_write_mints_nothing(
    request: pytest.FixtureRequest, *, read_only: bool, mint_enabled: bool
) -> None:
    env = SimpleNamespace(read_only=read_only, mint_enabled=mint_enabled)
    assert inspect.unwrap(plugin.admin_mint_token)(env, request) == ""


@pytest.mark.parametrize(
    ("owner", "name"),
    [
        (browser, "browser_artifacts_dir"),
        (plugin, "admin_mint_token"),
        (plugin, "credentials"),
        (plugin, "user_session"),
    ],
)
def test_the_plugins_own_fixtures_are_not_replaced(owner: ModuleType, name: str) -> None:
    """The plugin scrubs its traces and masks its own user's credentials, so Spanwake uses it as it is."""
    assert hasattr(owner, name)
    assert not hasattr(conftest, name)


def test_the_plugin_masks_every_credential_it_makes(
    api: FakeApi, kms: FakeKms, capfd: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without Spanwake's old overrides, the plugin itself hides its token, password and session."""
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    env = SimpleNamespace(
        read_only=False,
        mint_enabled=True,
        kms_key_id="key",
        environment="staging",
        issuer="i",
        audience="a",
        run_id=RUN_ID,
    )
    session = SimpleNamespace(client=lambda _name: kms)
    request = SimpleNamespace(getfixturevalue=lambda _name: session)
    admin = inspect.unwrap(plugin.admin_mint_token)(env, request)
    payload = admin.split(".")[1]
    claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    assert claims["exp"] - claims["iat"] == 3600
    user = create_ephemeral_user(api.client(), run_id=RUN_ID, admin_token=admin)
    assert user is not None
    signed_in = login(api.client(), user.credentials.email, user.credentials.password)
    secrets = {admin, user.credentials.password, signed_in.access_token, signed_in.refresh_token, REFRESH_COOKIE}
    assert "" not in secrets
    assert secrets <= set(re.findall(r"^::add-mask::(.+)$", capfd.readouterr().err, re.MULTILINE))


def test_a_failed_browser_cases_trace_holds_no_session_credential(tmp_path: Path) -> None:
    """A trace of the shared sign-in case may be uploaded, because the plugin scrubs it."""
    login_body = json.dumps({"access_token": "minted-access", "refresh_token": "minted-refresh"})
    typed = {"type": "before", "params": {"selector": "input[name=password]", "value": "minted-password"}}
    exchange = {
        "type": "resource-snapshot",
        "snapshot": {
            "request": {
                "url": "https://api.test/api/auth/login",
                "headers": [
                    {"name": "authorization", "value": "Bearer minted-bearer"},
                    {"name": "cookie", "value": "CloudFront-Signature=minted-gate"},
                ],
                "postData": {"mimeType": "application/json", "text": json.dumps({"password": "minted-password"})},
            },
            "response": {
                "headers": [{"name": "set-cookie", "value": f"refresh={REFRESH_COOKIE}; Path=/; HttpOnly"}],
                "content": {"mimeType": "application/json", "_sha1": "login.json"},
            },
        },
    }
    raw, scrubbed = tmp_path / "raw.zip", tmp_path / "scrubbed.zip"
    with zipfile.ZipFile(raw, "w") as trace:
        trace.writestr("trace.trace", json.dumps(typed) + "\n")
        trace.writestr("trace.network", json.dumps(exchange) + "\n")
        trace.writestr("resources/login.json", login_body)
    scrub_trace(raw, scrubbed)
    with zipfile.ZipFile(scrubbed) as trace:
        kept = b"".join(trace.read(name) for name in trace.namelist())
    assert b"https://api.test/api/auth/login" in kept
    assert b"minted-" not in kept


def test_only_the_totp_case_is_skipped(request: pytest.FixtureRequest) -> None:
    """Every other shared case, signed in or not, is left for the plugin to run."""
    names = ["test_logout_ends_the_session", conftest.TOTP_CASE, "test_sign_in_and_out_through_the_ui"]
    items: list[pytest.Item] = [
        pytest.Function.from_parent(request.node.parent, name=name, callobj=lambda: None) for name in names
    ]
    conftest.pytest_collection_modifyitems(items)
    assert [item.name for item in items if item.get_closest_marker("skip")] == [conftest.TOTP_CASE]
    assert hasattr(suite.TestIdentity, conftest.TOTP_CASE)


def test_totp_is_still_switched_off() -> None:
    """Switching TOTP on fails here, so the skipped shared case comes back with it."""
    identity = Path(__file__).resolve().parents[2] / "infra" / "identity.tf"
    assert re.search(r'IDENTITY_TOTP_ENABLED\s*=\s*"false"', identity.read_text())


def test_opening_and_removing_leaves_nothing(api: FakeApi, account: RunAccount) -> None:
    masked: list[str] = []
    opened = open_tenant(api.client(), account, mint_admin=lambda: "admin-token", mask=masked.append)
    assert not api.is_clean()
    assert opened.ingested_bytes() == 42
    assert opened.split_bytes() == (42, 42)
    assert opened.profile() == module.Profile(email=account.email, orgs={account.org_slug: "owner"})
    expires = datetime.fromisoformat(api.key_request["expires_at"])
    assert expires - datetime.now(UTC) <= timedelta(hours=2)

    revoke_key(opened)
    assert not api.live_keys
    remove(api, account, masked)

    assert api.is_clean()
    assert {account.password, INGEST_KEY, "admin-token", "refresh", token_for(account.email)} <= set(masked)


@pytest.mark.parametrize(
    "failing",
    ["POST /api/auth/login", "POST /v1/orgs", f"POST /v1/orgs/e2e-{RUN_ID}/projects", "POST /v1/orgs/"],
)
def test_a_run_that_stopped_halfway_is_removed(api: FakeApi, account: RunAccount, failing: str) -> None:
    api.broken = {failing: 1}
    with pytest.raises(TenantError):
        open_tenant(api.client(), account, mint_admin=lambda: "admin-token", mask=lambda _: None)
    remove(api, account)
    assert api.is_clean()


def test_a_cancelled_run_is_removed_from_its_run_id_alone(
    api: FakeApi, identity: StagingIdentity, account: RunAccount
) -> None:
    open_tenant(api.client(), account, mint_admin=lambda: "admin-token", mask=lambda _: None)
    assert cleanup.clean_up(api.client(), identity, [RUN_ID]) == []
    assert api.is_clean()


def test_removing_twice_or_removing_nothing_succeeds(api: FakeApi, account: RunAccount) -> None:
    remove(api, account)
    remove(api, account)
    assert api.is_clean()


def test_a_removal_is_retried(api: FakeApi, account: RunAccount) -> None:
    open_tenant(api.client(), account, mint_admin=lambda: "admin-token", mask=lambda _: None)
    api.broken = {"DELETE /v1/orgs/": 2}
    remove(api, account)
    assert api.is_clean()


def test_the_user_outlives_an_org_that_cannot_be_deleted(api: FakeApi, account: RunAccount) -> None:
    open_tenant(api.client(), account, mint_admin=lambda: "admin-token", mask=lambda _: None)
    api.broken = {"DELETE /v1/orgs/": 99}
    with pytest.raises(TenantError, match="answered 500"):
        remove(api, account)
    assert account.email in api.users


def test_no_credential_reaches_a_repr_or_an_error(api: FakeApi, account: RunAccount) -> None:
    opened = open_tenant(api.client(), account, mint_admin=lambda: "admin-token", mask=lambda _: None)
    api.users[account.email] = "changed"
    with pytest.raises(TenantError) as failure:
        remove(api, account)
    shown = f"{account!r} {opened!r} {failure.value!r}"
    for secret in (account.password, INGEST_KEY, "admin-token", GATE, token_for(account.email)):
        assert secret not in shown
    assert failure.value.__suppress_context__


def test_a_transport_error_is_named_but_not_quoted() -> None:
    message = "Illegal header value b'Bearer secret'"
    with pytest.raises(TenantError, match="LocalProtocolError") as failure, guarded("GET /x"):
        raise httpx.LocalProtocolError(message)
    assert "secret" not in str(failure.value)


def test_reports_never_print_arguments(pytestconfig: pytest.Config, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pytestconfig.option, "tbstyle", "long")
    monkeypatch.setattr(pytestconfig.option, "showlocals", True)
    conftest.pytest_configure(pytestconfig)
    assert pytestconfig.option.tbstyle == "short"
    assert pytestconfig.option.showlocals is False


@pytest.mark.parametrize(("actions", "expected"), [("true", "\n::add-mask::hidden\n"), ("", "")])
def test_values_are_masked_only_on_a_runner(
    capfd: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, actions: str, expected: str
) -> None:
    monkeypatch.setenv("GITHUB_ACTIONS", actions)
    mask_in_runner_log("hidden")
    mask_in_runner_log("")
    assert capfd.readouterr().err == expected


def test_a_log_batch_is_identical_when_built_again() -> None:
    at = datetime(2026, 12, 27, 12, 30, tzinfo=UTC)
    assert logs_body(["a", "b"], at=at) == logs_body(["a", "b"], at=at)


@pytest.mark.parametrize(("minute", "batches"), [(0, BATCHES_PER_HOUR), (59, BATCHES_PER_HOUR + 1)])
def test_batches_fill_a_single_hour(minute: int, batches: int) -> None:
    clock = [datetime(2026, 12, 27, 12, minute, tzinfo=UTC)]
    sent: list[datetime] = []

    def sleep(seconds: float) -> None:
        clock[0] += timedelta(seconds=seconds)

    hour = fill_one_hour(lambda _, at: sent.append(at), now=lambda: clock[0], sleep=sleep)
    assert len(sent) == batches
    assert sum(at.replace(minute=0, second=0) == hour for at in sent) == BATCHES_PER_HOUR


def test_filling_an_hour_gives_up() -> None:
    clock = [datetime(2026, 12, 27, tzinfo=UTC)]
    sent: list[int] = []

    def sleep(_: float) -> None:
        clock[0] += timedelta(hours=1)

    with pytest.raises(TenantError):
        fill_one_hour(lambda index, _: sent.append(index), now=lambda: clock[0], sleep=sleep)
    assert len(sent) == MAX_BATCHES


def test_batches_are_spaced_wider_than_the_staging_buffer() -> None:
    assert module.BATCH_GAP_SECONDS > 60


def test_cleanup_covers_every_attempt() -> None:
    assert cleanup.run_ids({"GITHUB_RUN_ID": "7", "GITHUB_RUN_ATTEMPT": "3"}) == ["7-1", "7-2", "7-3"]


def test_cleanup_carries_on_past_a_failure(
    api: FakeApi, identity: StagingIdentity, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(module, "REMOVAL_ATTEMPTS", 1)
    api.broken = {"POST /api/auth/e2e/users": 1}
    failures = cleanup.clean_up(api.client(), identity, ["7-1", "7-2"])
    assert len(failures) == 1
    assert failures[0].startswith("7-1:")
    assert "DELETE /api/auth/e2e/users/e2e-7-2@e2e.invalid" in api.calls


def test_cleanup_fails_loudly_without_its_settings(capsys: pytest.CaptureFixture[str]) -> None:
    assert cleanup.main({"AWS_REGION": "us-west-2"}) == 1
    assert "E2E_API_BASE_URL" in capsys.readouterr().out
