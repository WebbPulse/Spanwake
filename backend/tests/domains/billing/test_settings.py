"""The billing settings that refuse a live key, and the shared Stripe meter gateway they build."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING, ClassVar
from urllib.parse import parse_qsl

import pytest
import stripe
from pydantic import SecretStr, ValidationError

from app.domains.billing.settings import BillingNotConfiguredError, BillingSettings, build_meter_gateway

if TYPE_CHECKING:
    from collections.abc import Mapping

TEST_KEY = "sk_test_" + "x" * 24
IDENTIFIER = "01JF00000000000000000000AA:obs.ingest_bytes:2026-12-09T10:00:00+00:00"
WINDOW = datetime(2026, 12, 9, 10, tzinfo=UTC)


class RecordingTransport(stripe.HTTPClient):
    """A Stripe transport that records each request and answers a created meter event."""

    name: ClassVar[str] = "recording"

    def __init__(self) -> None:
        """Start with no requests."""
        super().__init__()
        self.requests: list[tuple[str, str, dict[str, str], dict[str, str]]] = []

    def request(
        self,
        method: str,
        url: str,
        headers: Mapping[str, str] | None,
        post_data: object = None,
        *,
        _usage: list[str] | None = None,
    ) -> tuple[str, int, Mapping[str, str]]:
        """Record a request and answer it.

        Args:
            method: The HTTP method.
            url: The full URL.
            headers: The request headers.
            post_data: The form-encoded body.
            _usage: Stripe's telemetry tags, unused.

        Returns:
            A meter event body, a 200 and no headers.
        """
        _ = _usage
        body = post_data if isinstance(post_data, str) else ""
        self.requests.append((method, url, dict(headers or {}), dict(parse_qsl(body))))
        return '{"object": "billing.meter_event", "event_name": "spanwake_ingest_mb"}', 200, {}

    def close(self) -> None:
        """Nothing to close."""


def test_the_gateway_sends_a_meter_event_keyed_on_the_identifier() -> None:
    """The event goes to the meter events endpoint with its customer, value, time and identifier."""
    transport = RecordingTransport()
    gateway = build_meter_gateway(BillingSettings(stripe_api_key=SecretStr(TEST_KEY)), http_client=transport)

    gateway.send_meter_event(
        event_name="spanwake_ingest_mb", customer_id="cus_1", value=42, identifier=IDENTIFIER, timestamp=WINDOW
    )

    [(method, url, _, form)] = transport.requests
    assert (method, url) == ("post", "https://api.stripe.com/v1/billing/meter_events")
    assert form == {
        "event_name": "spanwake_ingest_mb",
        "identifier": IDENTIFIER,
        "timestamp": str(int(WINDOW.timestamp())),
        "payload[stripe_customer_id]": "cus_1",
        "payload[value]": "42",
    }
    assert TEST_KEY not in repr(gateway)


def test_settings_read_the_key_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """`STRIPE_API_KEY` in the environment is the key."""
    monkeypatch.setenv("STRIPE_API_KEY", TEST_KEY)

    key = BillingSettings().stripe_api_key

    assert key is not None
    assert key.get_secret_value() == TEST_KEY


@pytest.mark.parametrize("prefix", ["sk_live_", "rk_live_"])
def test_settings_refuse_a_live_key_without_echoing_it(monkeypatch: pytest.MonkeyPatch, prefix: str) -> None:
    """A live key is refused, and the error never carries it."""
    live = prefix + "y" * 24
    monkeypatch.setenv("STRIPE_API_KEY", live)

    with pytest.raises(ValidationError, match="test mode only") as caught:
        BillingSettings()

    assert live not in str(caught.value)


def test_no_key_means_no_gateway(monkeypatch: pytest.MonkeyPatch) -> None:
    """Without a key, building the gateway says so rather than sending unauthenticated."""
    monkeypatch.delenv("STRIPE_API_KEY", raising=False)

    with pytest.raises(BillingNotConfiguredError):
        build_meter_gateway(BillingSettings())
