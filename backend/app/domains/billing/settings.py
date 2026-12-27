"""The billing settings, and the shared Stripe meter event gateway they build.

`BillingSettings` reads `STRIPE_API_KEY` from the environment and refuses a live key: Spanwake
bills in Stripe test mode only until a live account is activated. `build_meter_gateway` turns
the settings into the shared `webbpulse.billing.metering.StripeMeterEventGateway`.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

from pydantic import SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from webbpulse.billing.metering import StripeMeterEventGateway
from webbpulse.integrations.stripe import StripeSettings, stripe_client

if TYPE_CHECKING:
    import stripe

LIVE_KEY_PREFIXES: Final = ("sk_live_", "rk_live_")
"""Prefixes of Stripe live-mode secret and restricted keys."""


class BillingNotConfiguredError(RuntimeError):
    """No Stripe key is configured, so usage cannot be sent."""


class BillingSettings(BaseSettings):
    """The billing domain's settings, read from the environment.

    Attributes:
        stripe_api_key: A Stripe test-mode secret or restricted key, or None when billing is off.
    """

    model_config = SettingsConfigDict(extra="ignore", hide_input_in_errors=True)

    stripe_api_key: SecretStr | None = None

    @field_validator("stripe_api_key")
    @classmethod
    def _refuse_live_keys(cls, value: SecretStr | None) -> SecretStr | None:
        """Refuse a live-mode key, naming neither the key nor any part of it.

        Args:
            value: The configured key.

        Returns:
            The key, unchanged, when it is not a live key.

        Raises:
            ValueError: When it is a live key.
        """
        if value is not None and value.get_secret_value().strip().startswith(LIVE_KEY_PREFIXES):
            msg = "STRIPE_API_KEY is a live-mode key; Spanwake bills in test mode only"
            raise ValueError(msg)
        return value


def build_meter_gateway(
    settings: BillingSettings, *, http_client: stripe.HTTPClient | None = None
) -> StripeMeterEventGateway:
    """Build the shared Stripe meter event gateway from the settings.

    Args:
        settings: The billing settings.
        http_client: A transport to send through instead of Stripe's default, for tests.

    Returns:
        The gateway.

    Raises:
        BillingNotConfiguredError: When no Stripe key is configured.
    """
    if settings.stripe_api_key is None:
        msg = "STRIPE_API_KEY is not set"
        raise BillingNotConfiguredError(msg)
    stripe_settings = StripeSettings.model_validate({"STRIPE_API_KEY": settings.stripe_api_key.get_secret_value()})
    return StripeMeterEventGateway(stripe_client(stripe_settings, http_client=http_client))
