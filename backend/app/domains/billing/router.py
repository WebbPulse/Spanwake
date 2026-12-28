"""The billing API: the public price list the console's plan picker and pricing page read."""

from decimal import Decimal
from typing import Final, Literal

from fastapi import APIRouter
from pydantic import BaseModel

from app.domains.billing.catalogue import (
    BASE_PRICE,
    CURRENCY,
    INCLUDED_INGEST_GIGABYTES,
    INCLUDED_STANDARD_ANALYSES,
    MEGABYTES_PER_GIGABYTE,
    METERED_PRICES,
    RETENTION_TIERS,
    MeteredPrice,
    MeterKey,
    RetentionDays,
)
from app.identity_bearer import REQUIRES_IDENTITY

router = APIRouter(prefix="/v1/billing", tags=["billing"], dependencies=[REQUIRES_IDENTITY])

PLAN_PATH: Final = "/plan"
"""The price list route, under the router's prefix."""

QuotedUnit = Literal["gigabyte", "analysis"]
"""What a price is quoted per in the console."""


class MeteredPriceView(BaseModel):
    """One usage price as the console shows it.

    Attributes:
        meter: Spanwake's name for the meter.
        lookup_key: The Stripe price lookup key.
        unit: What the price is quoted per: a gigabyte for ingest and retention, one analysis otherwise.
        unit_amount_cents: The price per quoted unit past the included units, in cents.
        included_units: The quoted units a month the base plan includes.
    """

    meter: MeterKey
    lookup_key: str
    unit: QuotedUnit
    unit_amount_cents: Decimal
    included_units: int


class PlanView(BaseModel):
    """The plan and its prices.

    Attributes:
        currency: The currency every price is in.
        base_lookup_key: The base price's Stripe lookup key.
        base_amount_cents: The monthly base price in cents.
        included_ingest_gigabytes: The ingest the base price covers each month.
        included_standard_analyses: The standard AI analyses the base price covers each month.
        retention_days: The retention tiers on offer, the first included.
        metered: The usage prices.
    """

    currency: str
    base_lookup_key: str
    base_amount_cents: int
    included_ingest_gigabytes: int
    included_standard_analyses: int
    retention_days: list[RetentionDays]
    metered: list[MeteredPriceView]


def _view(price: MeteredPrice) -> MeteredPriceView:
    """Quote a metered price per gigabyte when it is billed per megabyte.

    Args:
        price: The price.

    Returns:
        Its view.
    """
    if price.unit == "megabyte":
        return MeteredPriceView(
            meter=price.meter,
            lookup_key=price.lookup_key,
            unit="gigabyte",
            unit_amount_cents=price.unit_amount_cents * MEGABYTES_PER_GIGABYTE,
            included_units=price.included_units // MEGABYTES_PER_GIGABYTE,
        )
    return MeteredPriceView(
        meter=price.meter,
        lookup_key=price.lookup_key,
        unit=price.unit,
        unit_amount_cents=price.unit_amount_cents,
        included_units=price.included_units,
    )


@router.get(PLAN_PATH)
async def get_plan() -> PlanView:
    """Return the plan and its prices.

    Returns:
        The base price, the allowances, the retention tiers and every usage price.
    """
    return PlanView(
        currency=CURRENCY,
        base_lookup_key=BASE_PRICE.lookup_key,
        base_amount_cents=BASE_PRICE.unit_amount_cents,
        included_ingest_gigabytes=INCLUDED_INGEST_GIGABYTES,
        included_standard_analyses=INCLUDED_STANDARD_ANALYSES,
        retention_days=list(RETENTION_TIERS),
        metered=[_view(price) for price in METERED_PRICES],
    )
