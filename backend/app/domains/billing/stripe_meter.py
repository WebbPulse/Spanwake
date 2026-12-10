"""The Stripe meter event sink, and the settings that build it from the environment.

`BillingSettings` reads `STRIPE_API_KEY` from the environment and refuses a live key: Spanwake
bills in Stripe test mode only until a live account is activated. `build_meter_event_sink`
turns the settings into a `StripeMeterEventSink` over the shared `webbpulse` Stripe client.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

from pydantic import SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from webbpulse.integrations.stripe import StripeSettings, stripe_client

if TYPE_CHECKING:
    import stripe

    from app.domains.billing.ports import MeterEvent

LIVE_KEY_PREFIXES: Final = ("sk_live_", "rk_live_")
"""Prefixes of Stripe live-mode secret and restricted keys."""

CUSTOMER_PAYLOAD_KEY: Final = "stripe_customer_id"
"""The meter event payload key Stripe maps to the customer, its default."""

VALUE_PAYLOAD_KEY: Final = "value"
"""The meter event payload key Stripe reads the value from, its default."""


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


class StripeMeterEventSink:
    """Sends meter events through a `stripe.StripeClient`."""

    def __init__(self, client: stripe.StripeClient) -> None:
        """Hold the client.

        Args:
            client: The Stripe client.
        """
        self._client = client

    def __repr__(self) -> str:
        """Name the class only, since the client carries the key.

        Returns:
            The class name.
        """
        return "StripeMeterEventSink()"

    def send(self, event: MeterEvent) -> None:
        """Create a Stripe meter event, idempotently on the event's identifier.

        Args:
            event: The event.

        Raises:
            stripe.StripeError: When Stripe refuses the event.
        """
        self._client.v1.billing.meter_events.create(
            params={
                "event_name": event.event_name,
                "identifier": event.identifier,
                "timestamp": int(event.timestamp.timestamp()),
                "payload": {CUSTOMER_PAYLOAD_KEY: event.customer_id, VALUE_PAYLOAD_KEY: str(event.value)},
            },
            options={"idempotency_key": f"spanwake-meter-v1-{event.identifier}"},
        )


def build_meter_event_sink(
    settings: BillingSettings, *, http_client: stripe.HTTPClient | None = None
) -> StripeMeterEventSink:
    """Build the Stripe meter event sink from the settings.

    Args:
        settings: The billing settings.
        http_client: A transport to send through instead of Stripe's default, for tests.

    Returns:
        The sink.

    Raises:
        BillingNotConfiguredError: When no Stripe key is configured.
    """
    if settings.stripe_api_key is None:
        msg = "STRIPE_API_KEY is not set"
        raise BillingNotConfiguredError(msg)
    stripe_settings = StripeSettings.model_validate({"STRIPE_API_KEY": settings.stripe_api_key.get_secret_value()})
    return StripeMeterEventSink(stripe_client(stripe_settings, http_client=http_client))
