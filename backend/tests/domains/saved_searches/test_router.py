"""The saved search routes, through the public HTTP interface."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Final

import pytest
from fastapi import HTTPException, status
from fastapi.testclient import TestClient
from webbpulse.tenancy import OrgContext, OrgId

from app.db import repository
from app.domains.projects.dependencies import get_org_context
from app.domains.saved_searches.dependencies import get_clock, get_saved_search_store
from app.domains.saved_searches.store import DynamoSavedSearchStore
from app.settings import get_settings
from app.wiring import DOMAINS, build_app
from tests.domains.projects.conftest import org_context

if TYPE_CHECKING:
    from collections.abc import Iterator

    from mypy_boto3_dynamodb.service_resource import Table
    from webbpulse.tenancy import OrgRole

ORG_ID: Final = "01JF00000000000000000000AA"
"""The org the caller belongs to."""

OTHER_ORG_ID: Final = "01JF00000000000000000000BB"
"""An org the caller is not a member of."""

NOW: Final = 1_766_000_000_000_000_000
"""The fixed clock, in Unix nanoseconds."""

RELATIVE: Final = {"kind": "relative", "duration_seconds": 3600}
"""A one hour relative range."""

ABSOLUTE: Final = {
    "kind": "absolute",
    "time_range": {"start": "2026-12-01T00:00:00Z", "end": "2026-12-01T06:00:00Z"},
}
"""A six hour absolute range."""


@dataclass
class Caller:
    """Who the test client is signed in as; tests change it between requests.

    Attributes:
        role: The caller's role in `ORG_ID`.
        user_id: The caller's user id.
        orgs: The orgs the caller belongs to.
    """

    role: OrgRole = "member"
    user_id: str = "user-1"
    orgs: set[str] = field(default_factory=lambda: {ORG_ID})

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
        base = org_context(self.role, OrgId(org_id))
        return OrgContext(org=base.org, user_id=self.user_id, role=self.role)


@pytest.fixture
def caller() -> Caller:
    """Provide the signed-in caller.

    Returns:
        A member, `user-1`, of `ORG_ID`.
    """
    return Caller()


@pytest.fixture
def client(table: Table, caller: Caller) -> Iterator[TestClient]:
    """Serve the saved searches domain over the mocked main table.

    Args:
        table: The mocked main table.
        caller: The signed-in caller.

    Yields:
        A test client.
    """
    del table
    store = DynamoSavedSearchStore(repository(get_settings()))
    app = build_app([DOMAINS["saved_searches"]])
    app.dependency_overrides[get_org_context] = caller.context
    app.dependency_overrides[get_saved_search_store] = lambda: store
    app.dependency_overrides[get_clock] = lambda: lambda: NOW
    with TestClient(app) as test_client:
        yield test_client


def _path(org_id: str = ORG_ID, search_id: str | None = None) -> str:
    """Build a saved search route path.

    Args:
        org_id: The org.
        search_id: The saved search, or None for the collection.

    Returns:
        The path.
    """
    base = f"/v1/orgs/{org_id}/saved-searches"
    return base if search_id is None else f"{base}/{search_id}"


def _create(client: TestClient, name: str = "checkout errors", **extra: object) -> dict[str, object]:
    """Save a search and return its view.

    Args:
        client: The client.
        name: The name.
        **extra: More body fields.

    Returns:
        The created view.
    """
    body: dict[str, object] = {"name": name, "range": RELATIVE, **extra}
    response = client.post(_path(), json=body)
    assert response.status_code == status.HTTP_201_CREATED, response.text
    created: dict[str, object] = response.json()
    return created


def test_create_then_read_round_trips_the_search(client: TestClient) -> None:
    """A saved search reads back with its filter, range, author and timestamps."""
    log_filter = {"services": ["checkout"], "severities": ["ERROR"], "text": "timeout"}
    created = _create(client, filter=log_filter, range=ABSOLUTE)

    read = client.get(_path(search_id=str(created["search_id"])))

    assert read.status_code == status.HTTP_200_OK
    view = read.json()
    assert view == created
    assert view["name"] == "checkout errors"
    assert view["filter"]["services"] == ["checkout"]
    assert view["filter"]["severities"] == ["ERROR"]
    assert view["filter"]["text"] == "timeout"
    assert view["range"] == ABSOLUTE | {"time_range": {"start": "2026-12-01T00:00:00Z", "end": "2026-12-01T06:00:00Z"}}
    assert view["created_by"] == "user-1"
    assert view["created_at"] == view["updated_at"]
    assert str(view["created_at"]).endswith("Z")
    assert view["can_edit"] is True


def test_list_answers_every_search_oldest_first_with_a_real_total(client: TestClient) -> None:
    """The list pages through every saved search and counts them on the first page."""
    names = [f"search {index}" for index in range(5)]
    for name in names:
        _create(client, name=name)

    first = client.get(_path(), params={"limit": 2}).json()
    seen = [item["name"] for item in first["items"]]
    cursor = first["next_cursor"]
    while cursor is not None:
        page = client.get(_path(), params={"limit": 2, "cursor": cursor}).json()
        assert page.get("total") is None
        seen.extend(item["name"] for item in page["items"])
        cursor = page["next_cursor"]

    assert first["total"] == len(names)
    assert sorted(seen) == names
    assert len(seen) == len(names)


def test_a_bad_cursor_is_a_400(client: TestClient) -> None:
    """A cursor the list did not issue is refused."""
    response = client.get(_path(), params={"cursor": "not-a-cursor"})

    assert response.status_code == status.HTTP_400_BAD_REQUEST


@pytest.mark.parametrize(
    "body",
    [
        {"name": "bad severity", "range": RELATIVE, "filter": {"severities": ["LOUD"]}},
        {
            "name": "bad key",
            "range": RELATIVE,
            "filter": {"attributes": [{"scope": "attributes", "key": "has space", "op": "equals", "value": "x"}]},
        },
        {"name": "unknown field", "range": RELATIVE, "filter": {"colour": "red"}},
        {"name": "empty text", "range": RELATIVE, "filter": {"text": ""}},
        {"name": "short range", "range": {"kind": "relative", "duration_seconds": 1}},
        {
            "name": "inverted",
            "range": {
                "kind": "absolute",
                "time_range": {"start": "2026-12-02T00:00:00Z", "end": "2026-12-01T00:00:00Z"},
            },
        },
        {"name": "  ", "range": RELATIVE},
        {"name": "no range"},
    ],
)
def test_a_search_the_query_api_would_reject_is_rejected_at_save_time(
    client: TestClient, body: dict[str, object]
) -> None:
    """Saving validates the filter and range with the log search API's own models."""
    response = client.post(_path(), json=body)

    assert response.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT
    assert client.get(_path()).json()["items"] == []


def test_a_bad_edit_is_rejected(client: TestClient) -> None:
    """An edit carrying a filter the query API would reject, or nothing at all, is refused."""
    search_id = str(_create(client)["search_id"])

    bad_filter = client.patch(_path(search_id=search_id), json={"filter": {"severities": ["LOUD"]}})
    empty = client.patch(_path(search_id=search_id), json={})

    assert bad_filter.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT
    assert empty.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT


def test_the_author_renames_edits_and_deletes(client: TestClient) -> None:
    """A member changes their own search's name, filter and range, then deletes it."""
    search_id = str(_create(client)["search_id"])

    renamed = client.patch(_path(search_id=search_id), json={"name": "renamed"})
    edited = client.patch(_path(search_id=search_id), json={"filter": {"environments": ["staging"]}, "range": ABSOLUTE})
    deleted = client.delete(_path(search_id=search_id))

    assert renamed.status_code == status.HTTP_200_OK
    assert renamed.json()["name"] == "renamed"
    assert edited.status_code == status.HTTP_200_OK
    assert edited.json()["name"] == "renamed"
    assert edited.json()["filter"]["environments"] == ["staging"]
    assert edited.json()["range"]["kind"] == "absolute"
    assert deleted.status_code == status.HTTP_204_NO_CONTENT
    assert client.get(_path(search_id=search_id)).status_code == status.HTTP_404_NOT_FOUND
    assert client.delete(_path(search_id=search_id)).status_code == status.HTTP_404_NOT_FOUND


def test_another_member_reads_but_cannot_change_a_search(client: TestClient, caller: Caller) -> None:
    """Saved searches are shared with the org, but only their author or an admin changes one."""
    search_id = str(_create(client)["search_id"])
    caller.user_id = "user-2"

    read = client.get(_path(search_id=search_id))
    renamed = client.patch(_path(search_id=search_id), json={"name": "mine now"})
    deleted = client.delete(_path(search_id=search_id))

    assert read.status_code == status.HTTP_200_OK
    assert read.json()["can_edit"] is False
    assert renamed.status_code == status.HTTP_403_FORBIDDEN
    assert deleted.status_code == status.HTTP_403_FORBIDDEN
    assert client.get(_path(search_id=search_id)).json()["name"] == "checkout errors"


@pytest.mark.parametrize("role", ["admin", "owner"])
def test_admins_change_any_search(client: TestClient, caller: Caller, role: OrgRole) -> None:
    """An admin or owner renames and deletes a search someone else saved."""
    search_id = str(_create(client)["search_id"])
    caller.user_id = "user-2"
    caller.role = role

    listed = client.get(_path()).json()["items"]
    renamed = client.patch(_path(search_id=search_id), json={"name": "tidied"})
    deleted = client.delete(_path(search_id=search_id))

    assert listed[0]["can_edit"] is True
    assert renamed.status_code == status.HTTP_200_OK
    assert renamed.json()["name"] == "tidied"
    assert deleted.status_code == status.HTTP_204_NO_CONTENT


def test_a_viewer_reads_but_cannot_save_or_change(client: TestClient, caller: Caller) -> None:
    """A viewer holds data:read but not data:write, even on a search they authored."""
    search_id = str(_create(client)["search_id"])
    caller.role = "viewer"

    assert client.get(_path()).status_code == status.HTTP_200_OK
    assert client.get(_path(search_id=search_id)).json()["can_edit"] is False
    assert client.post(_path(), json={"name": "x", "range": RELATIVE}).status_code == status.HTTP_403_FORBIDDEN
    assert client.patch(_path(search_id=search_id), json={"name": "x"}).status_code == status.HTTP_403_FORBIDDEN
    assert client.delete(_path(search_id=search_id)).status_code == status.HTTP_403_FORBIDDEN


def test_billing_cannot_read_saved_searches(client: TestClient, caller: Caller) -> None:
    """The billing role holds no data permission, so every route refuses it."""
    search_id = str(_create(client)["search_id"])
    caller.role = "billing"

    assert client.get(_path()).status_code == status.HTTP_403_FORBIDDEN
    assert client.get(_path(search_id=search_id)).status_code == status.HTTP_403_FORBIDDEN
    assert client.post(_path(), json={"name": "x", "range": RELATIVE}).status_code == status.HTTP_403_FORBIDDEN


def test_unknown_and_malformed_ids(client: TestClient) -> None:
    """An id the org does not have is a 404 and a malformed one a 422."""
    missing = "0" * 32

    assert client.get(_path(search_id=missing)).status_code == status.HTTP_404_NOT_FOUND
    assert client.patch(_path(search_id=missing), json={"name": "x"}).status_code == status.HTTP_404_NOT_FOUND
    assert client.get(_path(search_id="nope")).status_code == status.HTTP_422_UNPROCESSABLE_CONTENT


def test_another_orgs_searches_are_invisible(client: TestClient, caller: Caller) -> None:
    """An admin of two orgs sees only the path org's searches, and cannot reach one across orgs."""
    search_id = str(_create(client)["search_id"])
    caller.orgs = {ORG_ID, OTHER_ORG_ID}
    caller.role = "owner"

    listed = client.get(_path(OTHER_ORG_ID)).json()
    read = client.get(_path(OTHER_ORG_ID, search_id))
    renamed = client.patch(_path(OTHER_ORG_ID, search_id), json={"name": "stolen"})
    deleted = client.delete(_path(OTHER_ORG_ID, search_id))

    assert listed["items"] == []
    assert listed["total"] == 0
    assert read.status_code == status.HTTP_404_NOT_FOUND
    assert renamed.status_code == status.HTTP_404_NOT_FOUND
    assert deleted.status_code == status.HTTP_404_NOT_FOUND
    assert client.get(_path(search_id=search_id)).json()["name"] == "checkout errors"


def test_a_non_member_is_refused(client: TestClient) -> None:
    """An org the caller does not belong to is a 404 from the membership check."""
    assert client.get(_path(OTHER_ORG_ID)).status_code == status.HTTP_404_NOT_FOUND
