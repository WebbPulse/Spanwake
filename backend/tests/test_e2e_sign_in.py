"""The sign-in journey's setup: who may create its user, and where the local application may run."""

from __future__ import annotations

import base64
import importlib
import json
import re
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final

import httpx
import pytest
from webbpulse.e2e.client import E2EClient
from webbpulse.identity.local_signer import LocalSigner

from app.domains.identity.router import build_identity_settings
from app.settings import get_settings, reset_settings_cache
from e2e.sign_in import LocalIdentity, choose_identity, create_user, delete_user
from e2e.staging import StagingIdentity
from e2e.tenant import TenantError

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from types import ModuleType

    from webbpulse.e2e.ephemeral import EphemeralUser

REPOSITORY: Final = Path(__file__).resolve().parents[2]
"""The repository's root."""

LOCAL_API: Final = "http://127.0.0.1:8000"
"""Where the local stack's API answers."""

LOCAL_SETTINGS: Final = {
    "ENVIRONMENT": "local",
    "IDENTITY_ENABLED": "true",
    "IDENTITY_ENVIRONMENT": "local",
    "IDENTITY_ISSUER": f"{LOCAL_API}/api/auth",
    "IDENTITY_AUDIENCE": "spanwake-local-api",
    "IDENTITY_SIGNER": "local",
    "IDENTITY_SIGNING_KEY_ARNS": '["local"]',
    "IDENTITY_OAUTH_PROVIDERS": "[]",
}
"""The settings the CI job starts the local application with."""


class Minter:
    """Stands in for an issuer that can mint."""

    def mint_admin(self) -> str:
        """Return a placeholder token."""
        return "admin-token"


@pytest.fixture
def start_local_app(monkeypatch: pytest.MonkeyPatch) -> Iterator[Callable[..., ModuleType]]:
    """Import the local application afresh, as uvicorn does, under changed settings."""

    def start(**changes: str) -> ModuleType:
        for name, value in {**LOCAL_SETTINGS, **changes}.items():
            monkeypatch.setenv(name, value)
        reset_settings_cache()
        sys.modules.pop("e2e.local_app", None)
        return importlib.import_module("e2e.local_app")

    yield start
    sys.modules.pop("e2e.local_app", None)
    reset_settings_cache()


def client_answering(answer: Callable[[httpx.Request], httpx.Response]) -> E2EClient:
    """Build a client whose every request gets one function's answer."""
    return E2EClient(base_url="https://api.test", transport=httpx.MockTransport(answer), per_minute=0)


def refuse_staging() -> StagingIdentity:
    """Fail the test when staging's issuer is asked for."""
    pytest.fail("staging's issuer was asked for")


def test_the_local_app_starts_on_a_local_stack(start_local_app: Callable[..., ModuleType]) -> None:
    """With both settings local the module serves an application."""
    assert callable(start_local_app().app)


@pytest.mark.parametrize("environment", ["staging", "production", "test"])
@pytest.mark.parametrize("setting", ["ENVIRONMENT", "IDENTITY_ENVIRONMENT"])
def test_the_local_app_refuses_to_start_when_either_setting_is_not_local(
    start_local_app: Callable[..., ModuleType], setting: str, environment: str
) -> None:
    """One setting out of place is enough to stop it, whichever it is."""
    with pytest.raises((RuntimeError, ValueError), match=f"refuses environment '{environment}'"):
        start_local_app(**{setting: environment})


def test_no_release_zip_carries_the_suite() -> None:
    """The release workflow packages the application folder and its launcher, and nothing of `e2e`."""
    workflow = (REPOSITORY / ".github/workflows/deploy-backend.yml").read_text()
    block = re.findall(r"^( +)source-paths: *(?:\|\n((?:\1  .+\n)+)|(.+)\n)", workflow, re.MULTILINE)
    assert [(lines or single).split() for _, lines, single in block] == [
        ["backend/app", "backend/run.sh"],
        ["backend/app"],
    ]
    assert not any(
        re.search(r"^\s*(?:from|import) e2e\b", source.read_text(), re.MULTILINE)
        for source in (REPOSITORY / "backend/app").rglob("*.py")
    )
    assert "e2e" not in (REPOSITORY / "backend/run.sh").read_text()


@pytest.mark.parametrize("flag", ["OAUTH_PROVIDERS", "PASSKEYS_ENABLED", "TOTP_ENABLED"])
def test_password_is_the_only_sign_in_method_deployed(flag: str) -> None:
    """Switching another method on fails here, so its tokens get a test of their own first."""
    identity = (REPOSITORY / "infra/identity.tf").read_text()
    values = re.findall(rf"IDENTITY_{flag}\s*=\s*(.+)", identity)
    assert values
    assert set(values) <= {'"false"', '"[]"', "jsonencode([])"}


@pytest.mark.parametrize(
    ("environment", "host"),
    [("staging", LOCAL_API), ("production", LOCAL_API), ("", LOCAL_API), ("local", "https://api.staging.spanwake.dev")],
)
def test_the_local_signer_is_refused_off_this_machine(environment: str, host: str) -> None:
    """Neither another environment nor another host gets a locally signed token."""
    with pytest.raises(TenantError):
        LocalIdentity(environment=environment, api_base_url=host)


def test_the_local_admin_token_is_one_the_local_issuer_signs(monkeypatch: pytest.MonkeyPatch) -> None:
    """It names the issuer and audience of the CI job's settings, and an admin."""
    for name, value in LOCAL_SETTINGS.items():
        monkeypatch.setenv(name, value)
    reset_settings_cache()
    settings = build_identity_settings()
    reset_settings_cache()
    payload = LocalIdentity(environment="local", api_base_url=LOCAL_API).mint_admin().split(".")[1]
    claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    assert (claims["iss"], claims["aud"], claims["roles"]) == (settings.issuer, settings.audience, ["admin"])
    assert claims["exp"] - claims["iat"] <= 120


@pytest.mark.parametrize("read_only", [True, False])
def test_a_local_run_signs_in_even_when_it_may_only_read(*, read_only: bool) -> None:
    """The CI job keeps the shared writes off and still runs this journey."""
    chosen = choose_identity(environment="local", read_only=read_only, api_base_url=LOCAL_API, staging=refuse_staging)
    assert isinstance(chosen, LocalIdentity)


@pytest.mark.parametrize("environment", ["staging", "production", "preview"])
def test_a_read_only_run_elsewhere_creates_no_user(environment: str) -> None:
    """The local exception reaches no deployed environment."""
    with pytest.raises(TenantError, match="read-only"):
        choose_identity(
            environment=environment, read_only=True, api_base_url="https://api.test", staging=refuse_staging
        )


@pytest.mark.parametrize("missing", ["key_id", "issuer", "audience"])
def test_staging_without_its_settings_fails(missing: str) -> None:
    """An unset value is an error, not a reason to skip."""
    settings: dict[str, Any] = {"key_id": "key", "issuer": "i", "audience": "a", missing: ""}
    with pytest.raises(TenantError, match="must all be set"):
        choose_identity(
            environment="staging",
            read_only=False,
            api_base_url="https://api.test",
            staging=lambda: StagingIdentity(kms=LocalSigner(environment="local"), environment="staging", **settings),
        )


@pytest.mark.parametrize("status", [404, 405, 500])
def test_a_user_that_cannot_be_created_fails(status: int) -> None:
    """A missing route is as much a failure as a broken one."""
    client = client_answering(lambda _: httpx.Response(status, json={"detail": "no"}))
    with pytest.raises(TenantError):
        create_user(client, "run-1", identity=Minter(), mask=lambda _: None)


def _created(request: httpx.Request) -> httpx.Response:
    """Answer a creation with the user and everything else with an error."""
    if request.method == "POST":
        return httpx.Response(201, json={"user_id": "user-1", "email": json.loads(request.content)["email"]})
    return httpx.Response(500, json={"detail": "broken"})


def test_credentials_are_masked_and_a_failed_delete_is_reported() -> None:
    """The log never holds the token or password, and the caller hears what was left behind."""
    masked: list[str] = []
    client = client_answering(_created)
    user: EphemeralUser = create_user(client, "run-1", identity=Minter(), mask=masked.append)
    assert user.user_id == "user-1"
    assert masked == ["admin-token", user.credentials.password]
    failure = delete_user(client, user, identity=Minter(), mask=masked.append)
    assert failure
    assert user.credentials.password not in failure


def test_settings_are_untouched_by_this_module() -> None:
    """The suite's own settings are back once the local application is gone."""
    reset_settings_cache()
    assert get_settings().environment != "local"
