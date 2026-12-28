"""The error group routes: listing, reading, triage, the hourly sparkline, roles and tenant isolation."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from typing import TYPE_CHECKING

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from webbpulse.tenancy import OrgId

from app.domains.error_groups.dependencies import get_clock, get_error_group_store
from app.domains.error_groups.grouping import aggregate, log_occurrences
from app.domains.projects.dependencies import get_org_context
from app.wiring import DOMAINS, build_app
from tests.domains.error_groups.conftest import (
    NANOS,
    ORG_ID,
    OTHER_ORG_ID,
    PYTHON_TRACEBACK_V1,
    STATE_CHANGE_NANOS,
    exception_log,
)
from tests.domains.projects.conftest import org_context

if TYPE_CHECKING:
    from collections.abc import Iterator

    from webbpulse.tenancy import OrgContext, OrgRole

    from app.domains.error_groups.store import DynamoErrorGroupStore

BASE = f"/v1/orgs/{ORG_ID}/error-groups"


@pytest.fixture
def role() -> OrgRole:
    """Provide the signed-in caller's role; tests override it.

    Returns:
        The role.
    """
    return "member"


@pytest.fixture
def group_id(group_store: DynamoErrorGroupStore) -> str:
    """Seed one group in `ORG_ID`, and the same bug in `OTHER_ORG_ID`.

    Args:
        group_store: The store.

    Returns:
        The seeded group's id.
    """
    rows = [
        exception_log("KeyError", "'price'", PYTHON_TRACEBACK_V1),
        exception_log("KeyError", "'price'", PYTHON_TRACEBACK_V1),
        exception_log("KeyError", "'price'", PYTHON_TRACEBACK_V1, tenant_id=OTHER_ORG_ID),
    ]
    asyncio.run(group_store.record(aggregate(log_occurrences(rows))))
    page = asyncio.run(group_store.list(ORG_ID, limit=50))
    return page.items[0].group_id


@pytest.fixture
def client(group_store: DynamoErrorGroupStore, role: OrgRole) -> Iterator[TestClient]:
    """Serve the error group domain, signed in as `role` in `ORG_ID` only.

    Args:
        group_store: The store, over the mocked main table.
        role: The caller's role.

    Yields:
        A test client.
    """
    app = build_app([DOMAINS["error_groups"]])

    def signed_in(org_id: str) -> OrgContext:
        """Resolve the caller, a member of `ORG_ID` only.

        Args:
            org_id: The org the path names.

        Returns:
            The membership.

        Raises:
            HTTPException: 404 for any other org.
        """
        if org_id != ORG_ID:
            raise HTTPException(status_code=404)
        return org_context(role, OrgId(ORG_ID))

    app.dependency_overrides[get_org_context] = signed_in
    app.dependency_overrides[get_error_group_store] = lambda: group_store
    app.dependency_overrides[get_clock] = lambda: lambda: STATE_CHANGE_NANOS
    with TestClient(app) as test_client:
        yield test_client


def test_the_routes_are_registered(client: TestClient) -> None:
    """The domain mounts its four routes."""
    app = client.app
    assert isinstance(app, FastAPI)
    paths = app.openapi()["paths"]
    assert set(paths[BASE.replace(ORG_ID, "{org_id}")]) == {"get"}
    assert set(paths["/v1/orgs/{org_id}/error-groups/{group_id}"]) == {"get", "patch"}
    assert set(paths["/v1/orgs/{org_id}/error-groups/{group_id}/hourly"]) == {"get"}


def test_listing_shows_the_orgs_groups(client: TestClient, group_id: str) -> None:
    """The list carries each group's view, counted for this org only."""
    response = client.get(BASE)
    assert response.status_code == 200
    body = response.json()
    assert body["next_cursor"] is None
    [group] = body["items"]
    assert group["group_id"] == group_id
    assert group["event_count"] == 2
    assert group["state"] == "unresolved"
    assert group["title"] == "KeyError: 'price'"
    assert group["first_seen"] == "2026-12-09T10:30:00.000Z"
    assert group["sample"]["trace_id"] == "0af7651916cd43dd8448eb211c80319c"


def test_listing_filters_by_state(client: TestClient, group_id: str) -> None:
    """A state filter that matches nothing answers an empty page."""
    assert client.get(BASE, params={"state": "resolved"}).json()["items"] == []
    assert client.get(BASE, params={"state": "unresolved"}).json()["items"][0]["group_id"] == group_id


def test_listing_sorts_filters_and_totals(
    client: TestClient, group_id: str, group_store: DynamoErrorGroupStore
) -> None:
    """The query parameters reach the store, and only the first page carries the total."""
    rows = [exception_log("ValueError", "", "")] * 3
    asyncio.run(group_store.record(aggregate(log_occurrences(rows))))
    params = {"sort": "event_count", "service": "checkout", "environment": "production", "limit": 1}
    first = client.get(BASE, params=params).json()
    assert first["items"][0]["exception_type"] == "ValueError"
    assert first["items"][0]["services"] == ["checkout"]
    assert first["items"][0]["environments"] == ["production"]
    assert (first["total"], first["total_is_lower_bound"]) == (2, False)
    second = client.get(BASE, params={**params, "cursor": first["next_cursor"]}).json()
    assert [group["group_id"] for group in second["items"]] == [group_id]
    assert (second["next_cursor"], second["total"]) == (None, None)
    assert client.get(BASE, params={**params, "order": "asc"}).json()["items"][0]["group_id"] == group_id
    assert client.get(BASE, params={"include_total": False}).json()["total"] is None
    assert client.get(BASE, params={"service": "absent"}).json()["total"] == 0


def test_a_cursor_from_another_list_is_refused(client: TestClient, group_store: DynamoErrorGroupStore) -> None:
    """A cursor sent with another sort, filter or org answers 400."""
    rows = [exception_log(name, "", "") for name in ("KeyError", "ValueError")]
    rows += [exception_log(name, "", "", tenant_id=OTHER_ORG_ID) for name in ("KeyError", "ValueError")]
    asyncio.run(group_store.record(aggregate(log_occurrences(rows))))
    cursor = client.get(BASE, params={"limit": 1}).json()["next_cursor"]
    assert client.get(BASE, params={"limit": 1, "cursor": cursor}).json()["items"]
    assert client.get(BASE, params={"cursor": cursor, "sort": "event_count"}).status_code == 400
    assert client.get(BASE, params={"cursor": cursor, "service": "checkout"}).status_code == 400
    foreign = asyncio.run(group_store.list(OTHER_ORG_ID, limit=1)).next_cursor
    assert foreign is not None
    assert client.get(BASE, params={"cursor": foreign}).status_code == 400


@pytest.mark.parametrize("params", [{"sort": "title"}, {"order": "up"}, {"service": ""}, {"environment": "x" * 129}])
def test_an_invalid_list_parameter_is_refused(client: TestClient, params: dict[str, str]) -> None:
    """An unknown order or an unusable filter answers 422."""
    assert client.get(BASE, params=params).status_code == 422


def test_a_bad_cursor_is_refused(client: TestClient) -> None:
    """A cursor the list did not issue answers 400."""
    assert client.get(BASE, params={"cursor": "not-a-cursor"}).status_code == 400


def test_reading_one_group_shows_frames_tags_and_counts(
    client: TestClient, group_id: str, group_store: DynamoErrorGroupStore
) -> None:
    """The detail adds this org's release and environment counts, and what they leave out."""
    row = exception_log("KeyError", "'price'", PYTHON_TRACEBACK_V1)
    unnamed = replace(row, environment="", resource={}, attributes={**row.attributes, "tag.region": "us-west-2"})
    asyncio.run(group_store.record(aggregate(log_occurrences([unnamed]))))
    body = client.get(f"{BASE}/{group_id}").json()
    assert body["event_count"] == 3
    seen = "2026-12-09T10:30:00.000Z"
    assert body["release_counts"] == {
        "values": [{"value": "checkout@2.1.0", "count": 2, "last_seen": seen}],
        "other": 1,
    }
    assert body["environment_counts"] == {
        "values": [{"value": "production", "count": 2, "last_seen": seen}],
        "other": 1,
    }
    assert body["sample"]["tags"] == {"region": "us-west-2"}
    assert body["sample"]["frames"][1] == {
        "module": "app.pricing",
        "function": "total",
        "filename": "/srv/releases/20261201-a1b2c3d/app/pricing.py",
        "lineno": 17,
        "in_app": True,
    }


def test_reading_one_group(client: TestClient, group_id: str) -> None:
    """A group reads by id; an unknown or malformed id does not."""
    assert client.get(f"{BASE}/{group_id}").json()["group_id"] == group_id
    assert client.get(f"{BASE}/{'0' * 32}").status_code == 404
    assert client.get(f"{BASE}/not-hex").status_code == 422


def test_resolving_a_group(client: TestClient, group_id: str) -> None:
    """A member resolves a group, and the change is stamped."""
    response = client.patch(f"{BASE}/{group_id}", json={"state": "resolved"})
    assert response.status_code == 200
    assert response.json()["state"] == "resolved"
    assert response.json()["state_changed_at"] == "2026-12-09T11:30:00.000Z"
    assert client.get(f"{BASE}/{group_id}").json()["state"] == "resolved"


def test_an_unknown_state_is_refused(client: TestClient, group_id: str) -> None:
    """Only the three triage states are accepted."""
    assert client.patch(f"{BASE}/{group_id}", json={"state": "archived"}).status_code == 422


@pytest.mark.parametrize("role", ["viewer"])
def test_a_viewer_reads_but_cannot_triage(client: TestClient, group_id: str) -> None:
    """A viewer has `data:read` but not `data:write`."""
    assert client.get(f"{BASE}/{group_id}").status_code == 200
    assert client.patch(f"{BASE}/{group_id}", json={"state": "ignored"}).status_code == 403


def test_hourly_counts_are_zero_filled(client: TestClient, group_id: str) -> None:
    """The sparkline has one bucket per hour up to the current one, zero where nothing happened."""
    response = client.get(f"{BASE}/{group_id}/hourly", params={"hours": 3})
    assert response.status_code == 200
    assert response.json() == {
        "group_id": group_id,
        "hours": [
            {"hour": "2026-12-09T09:00:00Z", "count": 0},
            {"hour": "2026-12-09T10:00:00Z", "count": 2},
            {"hour": "2026-12-09T11:00:00Z", "count": 0},
        ],
    }
    assert NANOS < STATE_CHANGE_NANOS


def test_hourly_window_is_bounded(client: TestClient, group_id: str) -> None:
    """The window is at least one hour and inside the counts' retention."""
    assert client.get(f"{BASE}/{group_id}/hourly", params={"hours": 0}).status_code == 422
    assert client.get(f"{BASE}/{group_id}/hourly", params={"hours": 10_000}).status_code == 422
    assert client.get(f"{BASE}/{'0' * 32}/hourly").status_code == 404


def test_another_orgs_groups_are_out_of_reach(client: TestClient, group_id: str) -> None:
    """Every route under another org's path answers 404, even for a group id that exists there."""
    other = f"/v1/orgs/{OTHER_ORG_ID}/error-groups"
    assert client.get(other).status_code == 404
    assert client.get(f"{other}/{group_id}").status_code == 404
    assert client.patch(f"{other}/{group_id}", json={"state": "ignored"}).status_code == 404
    assert client.get(f"{other}/{group_id}/hourly").status_code == 404
