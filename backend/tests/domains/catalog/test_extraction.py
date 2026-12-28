"""Reading catalog sightings out of ingested rows."""

from __future__ import annotations

from app.domains.catalog.extraction import sightings
from app.domains.catalog.models import MAX_VALUE_BYTES, CatalogSighting
from tests.domains.catalog.conftest import ORG_ID, OTHER_ORG_ID, log, span


def test_spans_name_services_environments_and_operations() -> None:
    """A span contributes its service, its environment and its name scoped to the service."""
    assert sightings([span()]) == {
        CatalogSighting(org_id=ORG_ID, kind="service", value="checkout", service="", retention_days=30),
        CatalogSighting(org_id=ORG_ID, kind="environment", value="production", service="", retention_days=30),
        CatalogSighting(org_id=ORG_ID, kind="operation", value="GET /cart", service="checkout", retention_days=30),
    }


def test_logs_name_no_operations() -> None:
    """A log contributes its service and environment, and its org's retention."""
    assert sightings([log()]) == {
        CatalogSighting(org_id=ORG_ID, kind="service", value="checkout", service="", retention_days=90),
        CatalogSighting(org_id=ORG_ID, kind="environment", value="production", service="", retention_days=90),
    }


def test_repeats_collapse_to_one_sighting() -> None:
    """A thousand spans of one operation are one sighting of each value."""
    assert len(sightings([span()] * 1_000)) == 3


def test_empty_and_oversized_values_are_skipped() -> None:
    """No environment, and a value past the byte limit, are not picker choices."""
    long_name = "x" * (MAX_VALUE_BYTES + 1)
    found = sightings([span(environment="", name=long_name)])
    assert {(sighting.kind, sighting.value) for sighting in found} == {("service", "checkout")}


def test_each_row_keeps_its_own_tenant() -> None:
    """Rows of two tenants yield sightings under each tenant, never mixed."""
    found = sightings([span(tenant_id=ORG_ID), span(service="billing", tenant_id=OTHER_ORG_ID)])
    assert {(sighting.org_id, sighting.value) for sighting in found if sighting.kind == "service"} == {
        (ORG_ID, "checkout"),
        (OTHER_ORG_ID, "billing"),
    }
