"""Fixtures the `webbpulse.e2e` plugin cannot know about Spanwake.

The OpenAPI document is built from the same factory the deployed function uses, so it
describes exactly the commit under test. On staging the plugin's signed-in cases run as the
throwaway user it creates for each worker, and the `tenant` fixture gives Spanwake's own journeys
a throwaway user and org. A production run is read-only, so nobody signs in and nothing is minted.
"""

from __future__ import annotations

import os
from typing import TYPE_CHECKING, Final
from uuid import uuid4

import pytest
from _pytest.capture import CaptureManager
from webbpulse.e2e import ExpectVisible, Goto, Journey, LoginForm, RouteSpec

from e2e.sign_in import choose_identity, create_user, delete_user
from e2e.staging import StagingIdentity
from e2e.tenant import TenantError, derive_account, mask_in_runner_log, open_tenant, remove_run, revoke_key

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Mapping, Sequence
    from pathlib import Path

    from boto3.session import Session
    from webbpulse.e2e import E2EEnvironment
    from webbpulse.e2e.client import E2EClient
    from webbpulse.e2e.ephemeral import EphemeralUser

    from e2e.tenant import Tenant

pytest_plugins = ["webbpulse.e2e"]

DOCUMENT_ENVIRONMENT: Final = {
    "TESTING": "1",
    "AWS_DEFAULT_REGION": "us-west-2",
    "DYNAMODB_TABLE_PREFIX": "spanwake-e2e-document",
    "ENVIRONMENT": "test",
    "LOG_LEVEL": "WARNING",
}
"""Settings that let the app factory build without AWS."""

TOTP_CASE: Final = "test_totp_enrolment_then_login_with_a_code"
"""The shared case that enrols a second factor."""

TOTP_OFF_REASON: Final = (
    "Spanwake switches TOTP off (IDENTITY_TOTP_ENABLED in infra/identity.tf), so its enrolment route is not served. "
    "The shared case has no way to be told that (PLAT-1010)."
)

PRODUCTION: Final = "production"
"""The environment whose run is read-only and has no throwaway users."""

SIGN_IN_PATH: Final = "/login"
"""The console's sign-in page."""

CREATE_FIRST_ORG_PATH: Final = "/orgs/first"
"""Where the console settles for a signed-in user with no org, after it sends them to its root."""

PROTECTED_PATHS: Final = ("/", CREATE_FIRST_ORG_PATH, "/orgs/new")
"""The console's pages that send a signed-out visitor to sign in.

Log search, traces and projects are all the root path, told apart by the query string.
"""

GUEST_ONLY_PATHS: Final = (SIGN_IN_PATH, "/register", "/forgot-password")
"""The console's pages that send a signed-in user away."""

CONSOLE_ROOT: Final = "[data-testid=page-console]"
"""The element every console page renders inside."""

SIGN_IN_FORM: Final = "form[aria-label='Sign in']"
"""The console's sign-in form."""

FIRST_ORG_FORM: Final = "form[aria-label='Create an org']"
"""What a signed-in user with no org sees, which is every user the plugin creates."""

SCHEMA_ONLY_PATHS: Final = frozenset({"/docs", "/docs/oauth2-redirect", "/redoc", "/openapi.json"})
"""Paths FastAPI adds for its own documentation, which the gateway does not route."""


def e2e_openapi_document() -> dict[str, object]:
    """Build the deployed commit's OpenAPI document, read at collection time.

    Returns:
        The document, without FastAPI's own documentation paths.
    """
    for name, value in DOCUMENT_ENVIRONMENT.items():
        os.environ.setdefault(name, value)

    from app.wiring import build_app  # noqa: PLC0415

    document = build_app().openapi()
    paths = {path: item for path, item in document.get("paths", {}).items() if path not in SCHEMA_ONLY_PATHS}
    return {"openapi": "3.1.0", "info": dict(document.get("info", {})), "paths": paths}


@pytest.fixture(scope="session")
def openapi_document() -> Mapping[str, object]:
    """Return the deployed commit's OpenAPI document.

    Returns:
        The document.
    """
    return e2e_openapi_document()


@pytest.fixture(scope="session")
def cors_request_headers() -> tuple[str, ...]:
    """Return the header names `@webbpulse/api-client` sends on a cross-origin request.

    Returns:
        The lower-case header names.
    """
    return ("authorization", "content-type", "x-request-id", "x-retry-attempt")


@pytest.fixture(scope="session")
def browser_artifacts_dir(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Keep browser traces and screenshots out of the artifact the shared workflow uploads.

    Traces may hold the staging gate's signed cookies, and this repository is public, so its
    artifacts are too (SEC-88). This replaces the plugin's fixture in every environment and ignores
    `E2E_BROWSER_ARTIFACTS_DIR`, so the upload step finds nothing.

    Remove it only once the shared workflow scans artifacts before uploading them (PLAT-1014) and
    Spanwake calls that step.
    The pull request that removes it goes to SEC for review (OBS-177).

    Args:
        tmp_path_factory: Makes directories under the system's temporary directory.

    Returns:
        A temporary directory outside the working directory.
    """
    return tmp_path_factory.mktemp("browser-artifacts")


def pytest_configure(config: pytest.Config) -> None:
    """Force short tracebacks, because longer ones print arguments, which can be credentials.

    Args:
        config: The pytest configuration.
    """
    config.option.tbstyle = "short"
    config.option.showlocals = False


def _write_to_runner(request: pytest.FixtureRequest, write: Callable[[], None]) -> None:
    """Write to the real standard error, which pytest otherwise captures into the report.

    Args:
        request: The requesting fixture.
        write: Does the writing.
    """
    capture = request.config.pluginmanager.getplugin("capturemanager")
    if not isinstance(capture, CaptureManager):
        write()
        return
    with capture.global_and_fixture_disabled():
        write()


@pytest.fixture(scope="session")
def announce(request: pytest.FixtureRequest) -> Callable[[str], None]:
    """Return a way to put one line in the runner log from any xdist worker.

    Args:
        request: The fixture request.

    Returns:
        A function that writes a line.
    """
    return lambda line: _write_to_runner(request, lambda: _write_line(line))


def _write_line(line: str) -> None:
    """Write one whole line to standard error at once, so workers do not interleave.

    Args:
        line: The line.
    """
    os.write(2, f"\n{line}\n".encode())


@pytest.fixture(scope="session")
def mask(request: pytest.FixtureRequest) -> Callable[[str], None]:
    """Return a way to hide a value in the runner log from any xdist worker.

    Args:
        request: The fixture request.

    Returns:
        A function that hides a value.
    """
    return lambda value: _write_to_runner(request, lambda: mask_in_runner_log(value))


def _identity(env: E2EEnvironment, session: Session) -> StagingIdentity:
    """Describe the identity key of the environment under test.

    Args:
        env: The environment under test.
        session: The run's AWS session.

    Returns:
        The identity key.
    """
    return StagingIdentity(
        kms=session.client("kms"),
        key_id=env.kms_key_id,
        environment=env.environment,
        issuer=env.issuer,
        audience=env.audience,
    )


@pytest.fixture(scope="session")
def tenant(
    request: pytest.FixtureRequest,
    e2e_env: E2EEnvironment,
    anon: E2EClient,
    boto3_session: Session,
    mask: Callable[[str], None],
) -> Iterator[Tenant]:
    """Create this run's user, org, project and ingest key, and delete them all at the end.

    A failure to create them fails the journeys; there is no other user to fall back to. A failure
    to delete them is a warning, because the workflow's cleanup job deletes them again and fails if
    it cannot.

    Args:
        request: The fixture request.
        e2e_env: The environment under test.
        anon: A client carrying no identity.
        boto3_session: The run's AWS session.
        mask: Hides each credential in the log.

    Yields:
        The tenant.
    """
    identity = _identity(e2e_env, boto3_session)
    account = derive_account(identity.signer(), e2e_env.run_id)
    housekeeping = anon.unrecorded(None)
    opened: Tenant | None = None
    try:
        opened = open_tenant(housekeeping, account, mint_admin=identity.mint_admin, mask=mask)
        yield opened
    finally:
        try:
            if opened is not None:
                revoke_key(opened)
        except TenantError as error:
            _warn(request, str(error))
        try:
            remove_run(housekeeping, account, mint_admin=identity.mint_admin, mask=mask)
        except TenantError as error:
            _warn(request, str(error))


@pytest.fixture
def sign_in_user(
    request: pytest.FixtureRequest,
    e2e_env: E2EEnvironment,
    anon: E2EClient,
    mask: Callable[[str], None],
) -> Iterator[EphemeralUser]:
    """Create one case's throwaway user and delete it afterwards.

    Production has no throwaway users, so its cases skip. Anywhere else a user that cannot be
    created fails the case; there is no other user to fall back to. A failure to delete it is a
    warning, because the API sweeps every throwaway user a few hours later.

    Args:
        request: The fixture request.
        e2e_env: The environment under test.
        anon: A client carrying no identity.
        mask: Hides each credential in the log.

    Yields:
        The user.
    """
    if e2e_env.environment == PRODUCTION:
        pytest.skip("Production has no throwaway users to sign in as.")
    identity = choose_identity(
        environment=e2e_env.environment,
        read_only=e2e_env.read_only,
        api_base_url=e2e_env.api_base_url,
        staging=lambda: _identity(e2e_env, request.getfixturevalue("boto3_session")),
    )
    client = anon.unrecorded(None)
    user = create_user(client, f"{e2e_env.run_id}-signin-{uuid4().hex[:8]}", identity=identity, mask=mask)
    yield user
    failure = delete_user(client, user, identity=identity, mask=mask)
    if failure:
        request.config.issue_config_time_warning(UserWarning(f"{failure} The API sweeps the user later."), stacklevel=2)


def _warn(request: pytest.FixtureRequest, failure: str) -> None:
    """Report a removal that failed, leaving the finished cases' results alone.

    Args:
        request: The fixture request.
        failure: What failed.
    """
    request.config.issue_config_time_warning(
        UserWarning(f"{failure} The workflow's cleanup job removes the run again."), stacklevel=2
    )


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    """Skip the one shared case that tests a feature Spanwake switches off.

    Args:
        items: The collected cases.
    """
    for item in items:
        if item.name == TOTP_CASE:
            item.add_marker(pytest.mark.skip(reason=TOTP_OFF_REASON))


def pytest_e2e_cleanup(env: E2EEnvironment, phase: str, created: Sequence[object]) -> None:
    """Clean up nothing here: whatever makes a user deletes it.

    The plugin deletes its own users, and the `tenant` fixture and the workflow's cleanup job
    delete the tenant.

    Args:
        env: The environment under test, unused.
        phase: The cleanup phase, unused.
        created: What the run created, unused.
    """
    _ = (env, phase, created)


def pytest_e2e_routes(env: E2EEnvironment) -> list[RouteSpec]:
    """Declare the pages behind the console's session guard and those only a signed-out visitor sees.

    Args:
        env: The environment under test, unused.

    Returns:
        The console's routes.
    """
    _ = env
    return [
        *(RouteSpec(path=path, access="protected", root_locator=CONSOLE_ROOT) for path in PROTECTED_PATHS),
        *(RouteSpec(path=path, access="guest-only", root_locator=CONSOLE_ROOT) for path in GUEST_ONLY_PATHS),
    ]


def pytest_e2e_login_form(env: E2EEnvironment) -> LoginForm:
    """Declare how to sign in and out through the console.

    The plugin's user belongs to no org, so signing in lands on the page that creates the first.
    A guest-only page sends that user the same way. The plugin compares landing paths by prefix, so
    its default of `/` would match every page and prove nothing.

    Args:
        env: The environment under test, unused.

    Returns:
        The sign-in form's path and locators.
    """
    _ = env
    return LoginForm(
        path=SIGN_IN_PATH,
        email=f"{SIGN_IN_FORM} input[name=email]",
        password=f"{SIGN_IN_FORM} input[name=password]",
        submit=f"{SIGN_IN_FORM} button[type=submit]",
        signed_in_marker=FIRST_ORG_FORM,
        sign_out="button:text-is('Sign out')",
        signed_out_marker=SIGN_IN_FORM,
        guest_redirect=CREATE_FIRST_ORG_PATH,
    )


def pytest_e2e_journeys(env: E2EEnvironment) -> list[Journey]:
    """Declare the one flow a signed-out visitor takes: opening the console asks them to sign in.

    The shared suite already exempts the 401 the session probe gets on a cold load.

    Args:
        env: The environment under test, unused.

    Returns:
        The journeys.
    """
    _ = env
    return [
        Journey(
            name="a signed-out visitor is asked to sign in",
            signed_in=False,
            steps=[
                Goto("/"),
                ExpectVisible(CONSOLE_ROOT),
                ExpectVisible(SIGN_IN_FORM),
            ],
        ),
    ]
