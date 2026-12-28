"""Fixtures for the identity domain: the issuer's environment and its moto tables."""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

import pytest
from webbpulse.identity import create_identity_tables
from webbpulse.ratelimit import RATE_LIMIT_TABLE
from webbpulse.testing import create_table

from app.settings import get_settings, reset_settings_cache

if TYPE_CHECKING:
    from collections.abc import Iterator

    from mypy_boto3_dynamodb.service_resource import DynamoDBServiceResource

ISSUER: Final = "https://testserver/api/auth"
"""The issuer the test environment names, matching the test client's base URL."""

AUDIENCE: Final = "spanwake-test-api"
"""The audience access tokens are minted for."""

SIGNING_KEY: Final = "arn:aws:kms:us-west-2:111122223333:key/aaaaaaaa-1111-1111-1111-aaaaaaaaaaaa"
"""A placeholder KMS key ARN; the local signer never calls KMS."""

EMAIL_FROM: Final = "no-reply@staging.spanwake.dev"
"""The from address the verification mail carries."""

IDENTITY_ENVIRONMENT: Final = {
    "IDENTITY_ENABLED": "true",
    "IDENTITY_ENVIRONMENT": "test",
    "IDENTITY_ISSUER": ISSUER,
    "IDENTITY_AUDIENCE": AUDIENCE,
    "IDENTITY_SIGNING_KEY_ARNS": f'["{SIGNING_KEY}"]',
    "IDENTITY_SIGNER": "local",
    "IDENTITY_PASSWORD_BREACH_CHECK": "false",
    "IDENTITY_OAUTH_PROVIDERS": "[]",
    "IDENTITY_EMAIL_FROM": EMAIL_FROM,
    "IDENTITY_FRONTEND_BASE_URL": "https://staging.spanwake.dev",
    "IDENTITY_PRODUCT_NAME": "Spanwake",
}
"""The `IDENTITY_*` variables Terraform sets on the function, with the local signer."""


@pytest.fixture
def identity_environment(
    monkeypatch: pytest.MonkeyPatch,
    dynamodb_resource: DynamoDBServiceResource,
) -> Iterator[None]:
    """Switch the identity routes on and create their tables and the rate-limits table under the test prefix.

    Args:
        monkeypatch: The pytest monkeypatch fixture.
        dynamodb_resource: The mocked DynamoDB service resource.

    Yields:
        Nothing; the settings cache is reset on either side.
    """
    for name, value in IDENTITY_ENVIRONMENT.items():
        monkeypatch.setenv(name, value)
    reset_settings_cache()
    prefix = get_settings().dynamodb_table_prefix
    create_identity_tables(dynamodb_resource.meta.client, prefix)
    create_table(dynamodb_resource, f"{prefix}-{RATE_LIMIT_TABLE}")
    yield
    reset_settings_cache()
