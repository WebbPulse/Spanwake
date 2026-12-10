"""Spanwake's one plan and its Stripe prices, with the numbers OBS-2 fixed.

The plan is $20 a month and includes 50 GB of ingest, 30-day retention and 100 standard AI
analyses. Ingest past the allowance costs $0.25 a GB. Longer retention adds $0.05 a GB for
90 days or $0.15 a GB for 365 days, on every GB ingested while the tier is on. A standard
analysis past the allowance costs $0.02, and a deep analysis $0.25.

Every price is found in Stripe by its lookup key. The base price is licensed; every other
price is metered and reads one Stripe meter by its event name. Ingest is reported in whole
megabytes (10^6 bytes), because Stripe meter values are whole numbers; the allowances live
on the prices as a free first tier, so the reporter sends raw usage and Stripe applies them.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import TYPE_CHECKING, Final, Literal

if TYPE_CHECKING:
    from collections.abc import Iterable

RetentionDays = Literal[30, 90, 365]
"""The retention tiers a tenant can be on."""

RETENTION_TIERS: Final[tuple[RetentionDays, ...]] = (30, 90, 365)
"""Every retention tier, the first one included in the base price."""

MeterKey = Literal["ingest", "retention_90d", "retention_365d", "analysis_standard", "analysis_deep"]
"""Spanwake's own name for each metered price."""

MeterUnit = Literal["megabyte", "analysis"]
"""What one unit of a meter's value counts."""

BYTES_PER_MEGABYTE: Final = 1_000_000
"""Bytes in one billed megabyte."""

MEGABYTES_PER_GIGABYTE: Final = 1_000
"""Billed megabytes in one billed gigabyte."""

TENANT_METADATA_KEY: Final = "tenant_id"
"""The Stripe customer and subscription metadata key naming the Spanwake tenant."""

CURRENCY: Final = "usd"
"""The currency every price is in."""


@dataclass(frozen=True, slots=True, kw_only=True)
class BasePrice:
    """The licensed monthly price every subscription carries.

    Attributes:
        lookup_key: The Stripe price lookup key.
        unit_amount_cents: The monthly price in cents.
    """

    lookup_key: str
    unit_amount_cents: int


@dataclass(frozen=True, slots=True, kw_only=True)
class MeteredPrice:
    """A usage price that reads one Stripe meter.

    Attributes:
        meter: Spanwake's name for the meter.
        event_name: The Stripe meter's event name, which meter events are sent under.
        lookup_key: The Stripe price lookup key.
        unit: What one unit of the meter's value counts.
        unit_amount_cents: The price of one unit past the included units, in cents, possibly fractional.
        included_units: The units a month the base plan includes, billed at zero as the first tier.
    """

    meter: MeterKey
    event_name: str
    lookup_key: str
    unit: MeterUnit
    unit_amount_cents: Decimal
    included_units: int


@dataclass(frozen=True, slots=True, kw_only=True)
class Quotas:
    """What a tenant's plan gives it each month.

    Attributes:
        retention_days: How long its telemetry is kept.
        included_ingest_bytes: The ingest the base price covers.
        included_standard_analyses: The standard AI analyses the base price covers.
    """

    retention_days: RetentionDays
    included_ingest_bytes: int
    included_standard_analyses: int


BASE_PRICE: Final = BasePrice(lookup_key="spanwake_base_monthly", unit_amount_cents=2000)
"""The $20 monthly base price."""

INCLUDED_INGEST_GIGABYTES: Final = 50
"""The ingest the base price covers each month, in GB."""

INCLUDED_STANDARD_ANALYSES: Final = 100
"""The standard AI analyses the base price covers each month."""

INGEST: Final = MeteredPrice(
    meter="ingest",
    event_name="spanwake_ingest_mb",
    lookup_key="spanwake_ingest_monthly",
    unit="megabyte",
    unit_amount_cents=Decimal("0.025"),
    included_units=INCLUDED_INGEST_GIGABYTES * MEGABYTES_PER_GIGABYTE,
)
"""Ingest past the allowance, $0.25 a GB."""

RETENTION_90D: Final = MeteredPrice(
    meter="retention_90d",
    event_name="spanwake_retention_90d_mb",
    lookup_key="spanwake_retention_90d_monthly",
    unit="megabyte",
    unit_amount_cents=Decimal("0.005"),
    included_units=0,
)
"""The 90-day retention add-on, $0.05 a GB ingested."""

RETENTION_365D: Final = MeteredPrice(
    meter="retention_365d",
    event_name="spanwake_retention_365d_mb",
    lookup_key="spanwake_retention_365d_monthly",
    unit="megabyte",
    unit_amount_cents=Decimal("0.015"),
    included_units=0,
)
"""The 365-day retention add-on, $0.15 a GB ingested."""

ANALYSIS_STANDARD: Final = MeteredPrice(
    meter="analysis_standard",
    event_name="spanwake_analysis_standard",
    lookup_key="spanwake_analysis_standard_monthly",
    unit="analysis",
    unit_amount_cents=Decimal(2),
    included_units=INCLUDED_STANDARD_ANALYSES,
)
"""Standard AI analyses past the allowance, $0.02 each."""

ANALYSIS_DEEP: Final = MeteredPrice(
    meter="analysis_deep",
    event_name="spanwake_analysis_deep",
    lookup_key="spanwake_analysis_deep_monthly",
    unit="analysis",
    unit_amount_cents=Decimal(25),
    included_units=0,
)
"""Deep AI analyses, $0.25 each."""

METERED_PRICES: Final[tuple[MeteredPrice, ...]] = (
    INGEST,
    RETENTION_90D,
    RETENTION_365D,
    ANALYSIS_STANDARD,
    ANALYSIS_DEEP,
)
"""Every metered price, in the order a subscription lists them."""

_RETENTION_ADD_ONS: Final[dict[RetentionDays, MeteredPrice]] = {90: RETENTION_90D, 365: RETENTION_365D}


def quotas_for(retention_days: RetentionDays) -> Quotas:
    """Return what the plan gives a tenant on a retention tier.

    Args:
        retention_days: The tenant's retention tier.

    Returns:
        The tier's quotas.
    """
    return Quotas(
        retention_days=retention_days,
        included_ingest_bytes=INCLUDED_INGEST_GIGABYTES * MEGABYTES_PER_GIGABYTE * BYTES_PER_MEGABYTE,
        included_standard_analyses=INCLUDED_STANDARD_ANALYSES,
    )


def ingest_prices(retention_days: RetentionDays) -> tuple[MeteredPrice, ...]:
    """Return the metered prices each ingested megabyte is reported to on a retention tier.

    Args:
        retention_days: The tenant's retention tier.

    Returns:
        The ingest price, then the tier's retention add-on when it has one.
    """
    add_on = _RETENTION_ADD_ONS.get(retention_days)
    return (INGEST,) if add_on is None else (INGEST, add_on)


def subscription_lookup_keys(retention_days: RetentionDays) -> tuple[str, ...]:
    """Return the price lookup keys a subscription on a retention tier carries.

    Args:
        retention_days: The retention tier to subscribe to.

    Returns:
        The base price, ingest, both analysis prices, and the tier's retention add-on when it has one.
    """
    add_on = _RETENTION_ADD_ONS.get(retention_days)
    keys = [BASE_PRICE.lookup_key, INGEST.lookup_key, ANALYSIS_STANDARD.lookup_key, ANALYSIS_DEEP.lookup_key]
    if add_on is not None:
        keys.append(add_on.lookup_key)
    return tuple(keys)


def retention_from_lookup_keys(lookup_keys: Iterable[str]) -> RetentionDays:
    """Read the retention tier a subscription's prices put it on.

    Args:
        lookup_keys: The lookup keys of the subscription's prices.

    Returns:
        365 or 90 when that add-on is present, the longer one winning, otherwise 30.
    """
    present = set(lookup_keys)
    if RETENTION_365D.lookup_key in present:
        return 365
    if RETENTION_90D.lookup_key in present:
        return 90
    return 30
