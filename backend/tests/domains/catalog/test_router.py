"""The catalog route: ingest fills it, it pages with totals, checks roles and isolates orgs."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from webbpulse.tenancy import OrgId

from app.domains.catalog.dependencies import get_catalog_store, get_clock
from app.domains.catalog.recorder import CatalogRecorder
from app.domains.ingest.catalog_sink import CatalogSink
from app.domains.ingest.memory import InMemoryRecordSink
from app.domains.projects.dependencies import get_org_context
from app.wiring import DOMAINS, build_app
from tests.domains.catalog.conftest import NANOS, ORG_ID, OTHER_ORG_ID, FakeClock, log, span
from tests.domains.projects.conftest import org_context

if TYPE_CHECKING:
    from collections.abc import Iterator

    from webbpulse.tenancy import OrgContext, OrgRole

    from app.domains.catalog.store import DynamoCatalogStore

BASE = f"/v1/orgs/{ORG_ID}/catalog"


@pytest.fixture
def role() -> OrgRole:
    """Provide the signed-in caller's role; tests override it.

    Returns:
        The role.
    """
    return "member"


@pytest.fixture
def ingested(catalog_store: DynamoCatalogStore) -> None:
    """Ingest spans from two services in two environments for `ORG_ID`, and one for `OTHER_ORG_ID`.

    Args:
        catalog_store: The store, over the mocked main table.
    """
    sink = CatalogSink(InMemoryRecordSink(), CatalogRecorder(catalog_store, FakeClock()))
    asyncio.run(
        sink.write_spans(
            [
                span("checkout", "production", "GET /cart"),
                span("checkout", "staging", "POST /pay"),
                span("billing", "production", "charge"),
                span("secret-service", "secret-env", "secret-op", tenant_id=OTHER_ORG_ID),
            ]
        )
    )
    asyncio.run(sink.write_logs([log("checkout", "production")]))


@pytest.fixture
def client(catalog_store: DynamoCatalogStore, role: OrgRole) -> Iterator[TestClient]:
    """Serve the catalog domain, signed in as `role` in `ORG_ID` only.

    Args:
        catalog_store: The store, over the mocked main table.
        role: The caller's role.

    Yields:
        A test client.
    """
    app = build_app([DOMAINS["catalog"]])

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
    app.dependency_overrides[get_catalog_store] = lambda: catalog_store
    app.dependency_overrides[get_clock] = lambda: lambda: NANOS
    with TestClient(app) as test_client:
        yield test_client


def _values(client: TestClient, **params: str) -> list[str]:
    """List the values the route answers.

    Args:
        client: The client.
        **params: The query parameters.

    Returns:
        The values, in order.
    """
    response = client.get(BASE, params=params)
    assert response.status_code == 200, response.text
    return [item["value"] for item in response.json()["items"]]


@pytest.mark.usefixtures("ingested")
def test_ingest_fills_services_and_environments(client: TestClient) -> None:
    """After two services in two environments, both of each are listed, with a real total."""
    response = client.get(BASE, params={"kind": "service"})
    assert response.status_code == 200
    body = response.json()
    assert body == {
        "items": [
            {"kind": "service", "value": "billing", "service": None, "last_seen": "2026-12-27T10:15:00Z"},
            {"kind": "service", "value": "checkout", "service": None, "last_seen": "2026-12-27T10:15:00Z"},
        ],
        "next_cursor": None,
        "total": 2,
        "total_is_lower_bound": False,
    }
    assert _values(client, kind="environment") == ["production", "staging"]


@pytest.mark.usefixtures("ingested")
def test_operations_list_by_service(client: TestClient) -> None:
    """Operations carry their service and filter to one."""
    response = client.get(BASE, params={"kind": "operation"})
    assert [(item["service"], item["value"]) for item in response.json()["items"]] == [
        ("billing", "charge"),
        ("checkout", "GET /cart"),
        ("checkout", "POST /pay"),
    ]
    assert _values(client, kind="operation", service="checkout") == ["GET /cart", "POST /pay"]


@pytest.mark.usefixtures("ingested")
def test_pages_carry_the_total_on_the_first_page_only(client: TestClient) -> None:
    """The first page counts the list; the next page does not repeat it."""
    first = client.get(BASE, params={"kind": "operation", "limit": "2"}).json()
    assert (first["total"], len(first["items"])) == (3, 2)
    assert first["next_cursor"] is not None
    second = client.get(BASE, params={"kind": "operation", "limit": "2", "cursor": first["next_cursor"]}).json()
    assert [item["value"] for item in second["items"]] == ["POST /pay"]
    assert second["total"] is None


@pytest.mark.usefixtures("ingested")
def test_a_bad_cursor_or_filter_is_refused(client: TestClient) -> None:
    """A cursor from another list, or a service filter on a kind without one, is a 400."""
    first = client.get(BASE, params={"kind": "service", "limit": "1"}).json()
    assert client.get(BASE, params={"kind": "environment", "cursor": first["next_cursor"]}).status_code == 400
    assert client.get(BASE, params={"kind": "service", "service": "checkout"}).status_code == 400
    assert client.get(BASE, params={"kind": "teams"}).status_code == 422


@pytest.mark.usefixtures("ingested")
def test_another_orgs_values_never_appear(client: TestClient) -> None:
    """Values ingested under another org are in no list, and its path is refused."""
    for kind in ("service", "environment", "operation"):
        response = client.get(BASE, params={"kind": kind})
        assert "secret" not in response.text
    assert client.get(f"/v1/orgs/{OTHER_ORG_ID}/catalog", params={"kind": "service"}).status_code == 404


@pytest.mark.parametrize("role", ["viewer", "member", "admin", "owner"])
@pytest.mark.usefixtures("ingested")
def test_every_role_that_reads_data_can_list(client: TestClient) -> None:
    """Every built-in role carries `data:read`."""
    assert client.get(BASE, params={"kind": "service"}).status_code == 200


@pytest.mark.parametrize("role", ["billing"])
@pytest.mark.usefixtures("ingested")
def test_a_role_without_data_read_is_refused(client: TestClient) -> None:
    """A billing member cannot read telemetry values."""
    assert client.get(BASE, params={"kind": "service"}).status_code == 403
