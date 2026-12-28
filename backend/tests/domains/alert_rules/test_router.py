"""The alert rule routes, through the public HTTP interface."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Final

import pytest
from fastapi import HTTPException, status
from fastapi.testclient import TestClient
from webbpulse.tenancy import OrgContext, OrgId

from app.db import repository
from app.domains.alert_rules.dependencies import get_alert_rule_store, get_clock
from app.domains.alert_rules.models import AlertFiring
from app.domains.alert_rules.store import NANOS_PER_SECOND, DynamoAlertRuleStore, new_time_ordered_id
from app.domains.projects.dependencies import get_org_context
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

START: Final = datetime(2026, 12, 27, 12, tzinfo=UTC)
"""When every test starts."""

ERROR_RATE: Final = {"kind": "error_rate", "threshold_percent": 7.5, "window_seconds": 300}
"""An error rate condition."""

CONDITIONS: Final[tuple[dict[str, object], ...]] = (
    {"kind": "error_group", "trigger": "regressed"},
    ERROR_RATE,
    {"kind": "latency", "percentile": "p99", "threshold_ms": 1500, "window_seconds": 600},
    {
        "kind": "log_match",
        "text": "timeout",
        "severities": ["ERROR"],
        "attributes": [{"scope": "resource", "key": "region", "op": "equals", "value": "eu"}],
        "threshold_count": 20,
        "window_seconds": 60,
    },
    {"kind": "absence", "window_seconds": 900},
)
"""One fully given condition of every kind."""

SINKS: Final = [
    {"kind": "standupless", "connection_id": "conn-1"},
    {"kind": "linear", "connection_id": "conn-2"},
    {"kind": "webhook", "connection_id": "conn-3"},
    {"kind": "email", "user_id": "user-2"},
]
"""One sink of every kind."""


@dataclass
class World:
    """Who the test client is signed in as and what time it is; tests change it between requests.

    Attributes:
        role: The caller's role in every org they belong to.
        orgs: The orgs the caller belongs to.
        now: The clock.
    """

    role: OrgRole = "admin"
    orgs: set[str] = field(default_factory=lambda: {ORG_ID})
    now: datetime = START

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
        return OrgContext(org=org_context(self.role, OrgId(org_id)).org, user_id="user-1", role=self.role)

    def unix_nano(self) -> int:
        """Read the clock.

        Returns:
            The current time in Unix nanoseconds.
        """
        return int(self.now.timestamp()) * NANOS_PER_SECOND


@pytest.fixture
def world() -> World:
    """Provide the signed-in caller and clock.

    Returns:
        An admin of `ORG_ID`.
    """
    return World()


@pytest.fixture
def store(table: Table) -> DynamoAlertRuleStore:
    """Provide the store over the mocked main table.

    Args:
        table: The mocked main table.

    Returns:
        The store.
    """
    del table
    return DynamoAlertRuleStore(repository(get_settings()))


@pytest.fixture
def client(store: DynamoAlertRuleStore, world: World) -> Iterator[TestClient]:
    """Serve the alert rules domain.

    Args:
        store: The store.
        world: The signed-in caller and clock.

    Yields:
        A test client.
    """
    app = build_app([DOMAINS["alert_rules"]])
    app.dependency_overrides[get_org_context] = world.context
    app.dependency_overrides[get_alert_rule_store] = lambda: store
    app.dependency_overrides[get_clock] = lambda: world.unix_nano
    with TestClient(app) as test_client:
        yield test_client


def _path(rule_id: str = "", suffix: str = "", *, org_id: str = ORG_ID) -> str:
    """Build an alert rule route path.

    Args:
        rule_id: The rule, or empty for the collection.
        suffix: What follows the rule id, such as `/mute`.
        org_id: The org.

    Returns:
        The path.
    """
    base = f"/v1/orgs/{org_id}/alert-rules"
    return f"{base}/{rule_id}{suffix}" if rule_id else base


def _create(client: TestClient, name: str = "checkout errors", **extra: object) -> dict[str, object]:
    """Create a rule and return its view.

    Args:
        client: The client.
        name: The name.
        **extra: More body fields.

    Returns:
        The created view.
    """
    response = client.post(_path(), json={"name": name, "condition": ERROR_RATE, **extra})
    assert response.status_code == status.HTTP_201_CREATED, response.text
    created: dict[str, object] = response.json()
    return created


def _firing(rule_id: str, at: datetime, *, org_id: str = ORG_ID, resolved_at: datetime | None = None) -> AlertFiring:
    """Build a firing.

    Args:
        rule_id: The rule that fired.
        at: When it fired.
        org_id: The org.
        resolved_at: When it resolved, or None.

    Returns:
        The firing.
    """
    fired = int(at.timestamp()) * NANOS_PER_SECOND
    return AlertFiring(
        firing_id=new_time_ordered_id(fired),
        org_id=org_id,
        rule_id=rule_id,
        summary=f"fired at {at:%H:%M}",
        fired_at_unix_nano=fired,
        resolved_at_unix_nano=0 if resolved_at is None else int(resolved_at.timestamp()) * NANOS_PER_SECOND,
    )


@pytest.mark.parametrize("condition", CONDITIONS, ids=lambda condition: str(condition["kind"]))
def test_every_kind_round_trips(client: TestClient, condition: dict[str, object]) -> None:
    """A rule of any kind reads back exactly as it was created, unmuted."""
    scope = {"projects": ["p1"], "services": ["checkout"], "environments": ["production"]}
    created = _create(client, condition=condition, scope=scope, sinks=SINKS)

    read = client.get(_path(str(created["rule_id"])))

    assert read.status_code == status.HTTP_200_OK
    assert read.json() == created
    assert created["condition"] == condition
    assert created["scope"] == scope
    assert created["sinks"] == SINKS
    assert created["muted_until"] is None
    assert created["created_by"] == "user-1"
    assert created["created_at"] == created["updated_at"] == "2026-12-27T12:00:00.000Z"


@pytest.mark.parametrize(
    ("condition", "bad_field"),
    [
        ({"kind": "error_rate", "threshold_percent": 0, "window_seconds": 300}, "threshold_percent"),
        ({"kind": "error_rate", "threshold_percent": 100.1, "window_seconds": 300}, "threshold_percent"),
        ({"kind": "error_rate", "threshold_percent": 5, "window_seconds": 30}, "window_seconds"),
        ({"kind": "error_rate", "threshold_percent": 5, "window_seconds": 90}, "window_seconds"),
        ({"kind": "error_rate", "threshold_percent": 5, "window_seconds": 86_460}, "window_seconds"),
        ({"kind": "error_rate", "threshold_percent": 5}, "window_seconds"),
        ({"kind": "latency", "threshold_ms": 0, "window_seconds": 300}, "threshold_ms"),
        ({"kind": "latency", "threshold_ms": 3_600_001, "window_seconds": 300}, "threshold_ms"),
        ({"kind": "log_match", "threshold_count": 0, "window_seconds": 300}, "threshold_count"),
        ({"kind": "log_match", "threshold_count": 1.5, "window_seconds": 300}, "threshold_count"),
        ({"kind": "absence", "window_seconds": 240}, "window_seconds"),
        ({"kind": "absence", "window_seconds": 604_860}, "window_seconds"),
        ({"kind": "absence", "window_seconds": 900, "threshold_count": 1}, "threshold_count"),
        ({"kind": "error_group", "window_seconds": 300}, "window_seconds"),
    ],
)
def test_a_bad_threshold_or_window_is_refused_against_its_field(
    client: TestClient, condition: dict[str, object], bad_field: str
) -> None:
    """Creating or editing with a value the kind does not allow names the field at fault."""
    rule_id = str(_create(client)["rule_id"])

    for response in (
        client.post(_path(), json={"name": "bad", "condition": condition}),
        client.patch(_path(rule_id), json={"condition": condition}),
    ):
        assert response.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT
        assert f"{condition['kind']}" in response.text
        assert bad_field in response.text
    assert client.get(_path()).json()["total"] == 1
    assert client.get(_path(rule_id)).json()["condition"] == ERROR_RATE


@pytest.mark.parametrize(
    "body",
    [
        {"name": "  ", "condition": ERROR_RATE},
        {"name": "no condition"},
        {"name": "unknown kind", "condition": {"kind": "vibes"}},
        {"name": "url sink", "condition": ERROR_RATE, "sinks": [{"kind": "webhook", "url": "https://example.com"}]},
        {
            "name": "many sinks",
            "condition": ERROR_RATE,
            "sinks": [{"kind": "webhook", "connection_id": f"conn-{index}"} for index in range(11)],
        },
        {"name": "repeated sink", "condition": ERROR_RATE, "sinks": [SINKS[0], SINKS[0]]},
    ],
)
def test_other_bad_bodies_are_refused(client: TestClient, body: dict[str, object]) -> None:
    """A blank name, a missing or unknown condition, a raw URL, and too many or repeated sinks are all refused."""
    assert client.post(_path(), json=body).status_code == status.HTTP_422_UNPROCESSABLE_CONTENT


def test_a_nan_threshold_is_a_client_error(client: TestClient) -> None:
    """The non-standard JSON literal NaN is refused rather than stored or crashing the route."""
    body = '{"name": "x", "condition": {"kind": "error_rate", "threshold_percent": NaN, "window_seconds": 300}}'

    response = client.post(_path(), content=body, headers={"Content-Type": "application/json"})

    assert response.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT


def test_list_pages_oldest_first_with_a_real_total(client: TestClient, world: World) -> None:
    """The list pages through every rule in creation order and counts them on the first page."""
    names = [f"rule {index}" for index in range(5)]
    for name in names:
        _create(client, name=name)
        world.now += timedelta(seconds=1)

    first = client.get(_path(), params={"limit": 2}).json()
    seen = [item["name"] for item in first["items"]]
    cursor = first["next_cursor"]
    while cursor is not None:
        page = client.get(_path(), params={"limit": 2, "cursor": cursor}).json()
        seen.extend(item["name"] for item in page["items"])
        cursor = page["next_cursor"]

    assert first["total"] == len(names)
    assert seen == names


def test_an_edit_replaces_only_the_fields_given(client: TestClient, world: World) -> None:
    """An edit may change a rule's kind, and leaves its other fields and its mute alone."""
    created = _create(client, sinks=SINKS)
    rule_id = str(created["rule_id"])
    until = "2026-12-28T12:00:00.000Z"
    client.put(_path(rule_id, "/mute"), json={"muted_until": until})
    world.now += timedelta(minutes=1)

    edited = client.patch(_path(rule_id), json={"condition": {"kind": "absence", "window_seconds": 300}})
    cleared = client.patch(_path(rule_id), json={"name": "renamed", "sinks": []})
    empty = client.patch(_path(rule_id), json={})

    assert edited.status_code == status.HTTP_200_OK
    assert edited.json() == created | {
        "condition": {"kind": "absence", "window_seconds": 300},
        "muted_until": until,
        "updated_at": "2026-12-27T12:01:00.000Z",
    }
    assert cleared.json()["name"] == "renamed"
    assert cleared.json()["sinks"] == []
    assert empty.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT


def test_a_mute_ends_by_itself_or_on_request(client: TestClient, world: World) -> None:
    """A muted rule reads as muted until its time passes or it is unmuted."""
    rule_id = str(_create(client)["rule_id"])
    mute = _path(rule_id, "/mute")

    muted = client.put(mute, json={"muted_until": "2026-12-27T14:00:00+01:00"})
    unmuted = client.put(mute, json={"muted_until": None})
    client.put(mute, json={"muted_until": "2026-12-27T13:00:00Z"})
    world.now = START + timedelta(hours=1)

    assert muted.status_code == status.HTTP_200_OK
    assert muted.json()["muted_until"] == "2026-12-27T13:00:00.000Z"
    assert unmuted.json()["muted_until"] is None
    assert client.get(_path(rule_id)).json()["muted_until"] is None


@pytest.mark.parametrize(
    "body",
    [
        {"muted_until": "2026-12-27T12:00:00Z"},
        {"muted_until": "2027-12-28T12:00:00Z"},
        {"muted_until": "9999-12-31T23:59:59-12:00"},
        {"muted_until": "2026-12-28T12:00:00"},
        {},
    ],
    ids=["past", "too far", "past the last year", "no timezone", "missing"],
)
def test_a_bad_mute_is_refused_against_its_field(client: TestClient, body: dict[str, object]) -> None:
    """A mute must end within a year, at a moment with a timezone."""
    rule_id = str(_create(client)["rule_id"])

    response = client.put(_path(rule_id, "/mute"), json=body)

    assert response.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT
    assert "muted_until" in response.text
    assert client.get(_path(rule_id)).json()["muted_until"] is None


def test_a_deleted_rule_is_gone_with_its_firings(client: TestClient, store: DynamoAlertRuleStore) -> None:
    """Deleting a rule hides it, its firings and every route over it."""
    rule_id = str(_create(client)["rule_id"])
    asyncio.run(store.record_firing(_firing(rule_id, START)))

    assert client.delete(_path(rule_id)).status_code == status.HTTP_204_NO_CONTENT

    assert client.get(_path()).json()["items"] == []
    for response in (
        client.get(_path(rule_id)),
        client.get(_path(rule_id, "/firings")),
        client.patch(_path(rule_id), json={"name": "back"}),
        client.put(_path(rule_id, "/mute"), json={"muted_until": None}),
        client.delete(_path(rule_id)),
    ):
        assert response.status_code == status.HTTP_404_NOT_FOUND


def test_firings_page_newest_first(client: TestClient, store: DynamoAlertRuleStore, table: Table) -> None:
    """A rule's history holds only its own firings, resolved in place, and each one expires."""
    rule_id = str(_create(client)["rule_id"])
    other_rule_id = str(_create(client)["rule_id"])
    older = _firing(rule_id, START, resolved_at=START + timedelta(minutes=5))
    newer = _firing(rule_id, START + timedelta(hours=1))
    for firing in (older, newer, newer, _firing(other_rule_id, START)):
        asyncio.run(store.record_firing(firing))

    first = client.get(_path(rule_id, "/firings"), params={"limit": 1}).json()
    second = client.get(_path(rule_id, "/firings"), params={"limit": 1, "cursor": first["next_cursor"]}).json()
    crossed = client.get(_path(other_rule_id, "/firings"), params={"cursor": first["next_cursor"]})

    assert first["total"] == 2
    assert first["items"] == [
        {
            "firing_id": newer.firing_id,
            "summary": "fired at 13:00",
            "fired_at": "2026-12-27T13:00:00.000Z",
            "resolved_at": None,
        }
    ]
    assert second["items"][0]["resolved_at"] == "2026-12-27T12:05:00.000Z"
    assert crossed.status_code == status.HTTP_400_BAD_REQUEST
    stored = [item for item in table.scan()["Items"] if str(item["SK"]).startswith("ALERT_FIRING#")]
    assert all("expires_at" in item for item in stored)


@pytest.mark.parametrize("role", ["member", "viewer"])
def test_members_read_but_only_admins_change(client: TestClient, world: World, role: OrgRole) -> None:
    """A role without org:manage reads rules and firings, and every write is a 403 that changes nothing."""
    created = _create(client)
    rule_id = str(created["rule_id"])
    world.role = role

    assert client.get(_path()).json()["items"] == [created]
    assert client.get(_path(rule_id, "/firings")).status_code == status.HTTP_200_OK
    for response in (
        client.post(_path(), json={"name": "x", "condition": ERROR_RATE}),
        client.patch(_path(rule_id), json={"name": "x"}),
        client.put(_path(rule_id, "/mute"), json={"muted_until": "2026-12-28T12:00:00Z"}),
        client.delete(_path(rule_id)),
    ):
        assert response.status_code == status.HTTP_403_FORBIDDEN
    assert client.get(_path()).json()["items"] == [created]


def test_billing_cannot_read_rules(client: TestClient, world: World) -> None:
    """The billing role holds no data permission, so every read refuses it."""
    rule_id = str(_create(client)["rule_id"])
    world.role = "billing"

    for path in (_path(), _path(rule_id), _path(rule_id, "/firings")):
        assert client.get(path).status_code == status.HTTP_403_FORBIDDEN


def test_one_org_cannot_reach_another_orgs_rules(client: TestClient, world: World, store: DynamoAlertRuleStore) -> None:
    """An owner of two orgs, naming one org in the path, cannot read, change or delete the other's rule."""
    created = _create(client)
    rule_id = str(created["rule_id"])
    _create(client, name="second")
    asyncio.run(store.record_firing(_firing(rule_id, START)))
    cursor = client.get(_path(), params={"limit": 1}).json()["next_cursor"]
    world.orgs = {ORG_ID, OTHER_ORG_ID}
    world.role = "owner"

    listed = client.get(_path(org_id=OTHER_ORG_ID)).json()
    borrowed_cursor = client.get(_path(org_id=OTHER_ORG_ID), params={"cursor": cursor})
    refused = (
        client.get(_path(rule_id, org_id=OTHER_ORG_ID)),
        client.get(_path(rule_id, "/firings", org_id=OTHER_ORG_ID)),
        client.patch(_path(rule_id, org_id=OTHER_ORG_ID), json={"name": "stolen"}),
        client.put(_path(rule_id, "/mute", org_id=OTHER_ORG_ID), json={"muted_until": "2026-12-28T12:00:00Z"}),
        client.delete(_path(rule_id, org_id=OTHER_ORG_ID)),
    )

    assert listed["items"] == []
    assert listed["total"] == 0
    assert borrowed_cursor.status_code == status.HTTP_400_BAD_REQUEST
    assert [response.status_code for response in refused] == [status.HTTP_404_NOT_FOUND] * len(refused)
    assert client.get(_path(rule_id)).json() == created
    assert client.get(_path(org_id=OTHER_ORG_ID)).json()["items"] == []


def test_a_non_member_is_refused(client: TestClient) -> None:
    """An org the caller does not belong to is a 404 from the membership check."""
    assert client.get(_path(org_id=OTHER_ORG_ID)).status_code == status.HTTP_404_NOT_FOUND


def test_malformed_ids_and_cursors(client: TestClient) -> None:
    """A malformed id is a 422 and a cursor the list did not issue a 400."""
    assert client.get(_path("nope")).status_code == status.HTTP_422_UNPROCESSABLE_CONTENT
    assert client.get(_path(), params={"cursor": "nope"}).status_code == status.HTTP_400_BAD_REQUEST
