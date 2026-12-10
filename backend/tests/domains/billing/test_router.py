"""The billing API's public price list."""

from __future__ import annotations

from decimal import Decimal
from typing import TYPE_CHECKING

from fastapi import status

if TYPE_CHECKING:
    from fastapi.testclient import TestClient


def test_plan_lists_the_obs_2_prices(client: TestClient) -> None:
    """The price list carries the $20 base, the allowances, and each usage price per quoted unit."""
    response = client.get("/v1/billing/plan")

    assert response.status_code == status.HTTP_200_OK
    body = response.json()
    assert body["currency"] == "usd"
    assert body["base_amount_cents"] == 2000
    assert body["included_ingest_gigabytes"] == 50
    assert body["included_standard_analyses"] == 100
    assert body["retention_days"] == [30, 90, 365]
    prices = {p["meter"]: (p["unit"], Decimal(p["unit_amount_cents"]), p["included_units"]) for p in body["metered"]}
    assert prices == {
        "ingest": ("gigabyte", Decimal(25), 50),
        "retention_90d": ("gigabyte", Decimal(5), 0),
        "retention_365d": ("gigabyte", Decimal(15), 0),
        "analysis_standard": ("analysis", Decimal(2), 100),
        "analysis_deep": ("analysis", Decimal(25), 0),
    }
