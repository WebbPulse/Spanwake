"""The journeys' throwaway account: always deleted, its credentials masked, its failures explained."""

from __future__ import annotations

import json
from dataclasses import dataclass, field

import httpx
import pytest
from webbpulse.e2e.client import E2EClient

from e2e.accounts import mailed_token, sign_up_is_testable, unverified_user
from e2e.tenant import TenantError

RUN_ID = "12345678901-1-verify"
ADMIN = "admin-token"
LINK = "link-token"


@dataclass
class FakeIdentity:
    """The admin-only identity routes, with the status each one answers."""

    create: int = 201
    issue: int = 201
    delete: int = 200
    calls: list[str] = field(default_factory=list)
    created: dict[str, object] = field(default_factory=dict)

    def client(self) -> E2EClient:
        """Return a client that reaches these routes and nothing else."""
        return E2EClient(base_url="https://api.test", transport=httpx.MockTransport(self.answer), per_minute=0)

    def answer(self, request: httpx.Request) -> httpx.Response:
        """Serve one request, which must carry the admin token."""
        assert request.headers["authorization"] == f"Bearer {ADMIN}"
        self.calls.append(request.method)
        if request.method == "DELETE":
            return httpx.Response(self.delete, json={"deleted": self.delete == 200})
        if request.url.path.endswith("/users"):
            self.created = json.loads(request.content)
            return httpx.Response(self.create, json={"user_id": "user-1", "email": self.created["email"]})
        return httpx.Response(self.issue, json={"token": LINK})


@dataclass
class Notes:
    """What was masked and reported."""

    masked: list[str] = field(default_factory=list)
    reported: list[str] = field(default_factory=list)


@pytest.fixture
def notes() -> Notes:
    """Return an empty record."""
    return Notes()


def test_the_user_is_unverified_masked_and_deleted(notes: Notes) -> None:
    """The user starts unverified and is gone after the case, with every credential masked."""
    api = FakeIdentity()
    client = api.client()
    with unverified_user(
        client, RUN_ID, mint_admin=lambda: ADMIN, mask=notes.masked.append, report=notes.reported.append
    ) as user:
        assert api.created.get("verified") is False
        assert mailed_token(client, user, mint_admin=lambda: ADMIN, mask=notes.masked.append) == LINK
    assert api.calls == ["POST", "POST", "DELETE"]
    assert {ADMIN, LINK, user.credentials.password} <= set(notes.masked)
    assert notes.reported == []


def test_the_user_is_deleted_when_the_case_fails(notes: Notes) -> None:
    """A failing case still removes its user and keeps its own error."""
    api = FakeIdentity()
    with (
        pytest.raises(LookupError),
        unverified_user(
            api.client(), RUN_ID, mint_admin=lambda: ADMIN, mask=notes.masked.append, report=notes.reported.append
        ),
    ):
        raise LookupError
    assert api.calls[-1] == "DELETE"


def test_a_failed_deletion_is_reported_without_secrets(notes: Notes) -> None:
    """A user that could not be deleted is reported, not raised, and no credential is quoted."""
    api = FakeIdentity(delete=500)
    with unverified_user(
        api.client(), RUN_ID, mint_admin=lambda: ADMIN, mask=notes.masked.append, report=notes.reported.append
    ) as user:
        pass
    assert len(notes.reported) == 1
    assert not any(secret in notes.reported[0] for secret in (ADMIN, user.credentials.password))


def test_a_missing_route_is_explained(notes: Notes) -> None:
    """A deployment without the ephemeral route fails by saying so."""
    with (
        pytest.raises(TenantError, match="does not offer"),
        unverified_user(
            FakeIdentity(create=404).client(),
            RUN_ID,
            mint_admin=lambda: ADMIN,
            mask=notes.masked.append,
            report=notes.reported.append,
        ),
    ):
        pytest.fail("The case ran without a user.")


@pytest.mark.parametrize(("installed", "testable"), [("0.249.9", False), ("0.250.0", True), ("0.252.0", True)])
def test_sign_up_waits_for_the_release_that_skips_mail(installed: str, testable: bool) -> None:  # noqa: FBT001
    """Signing up is only tried once the service no longer mails the undeliverable addresses."""
    assert sign_up_is_testable(installed) is testable
