"""Redaction of secrets and personal data before telemetry reaches a model."""

from __future__ import annotations

import pytest

from app.domains.analysis.redaction import REDACTED, redact_attributes, redact_text


@pytest.mark.parametrize(
    ("text", "placeholder", "secret"),
    [
        ("user ada@example.com failed", "[EMAIL]", "ada@example.com"),
        ("Authorization: Bearer abcdefgh12345678", "[CREDENTIAL]", "abcdefgh12345678"),
        ("token eyJhbGciOi.eyJzdWIiOi.c2lnbmF0dXJl", "[JWT]", "eyJhbGciOi.eyJzdWIiOi.c2lnbmF0dXJl"),
        ("key AKIAABCDEFGHIJKLMNOP leaked", "[AWS_KEY]", "AKIAABCDEFGHIJKLMNOP"),
        ("sk-ant-abcdefghijklmnop", "[API_KEY]", "abcdefghijklmnop"),
        ("ghp_abcdefghijklmnopqrstuvwxyz0123", "[API_KEY]", "ghp_abcdefghijklmnopqrstuvwxyz0123"),
        ("ssn 123-45-6789", "[SSN]", "123-45-6789"),
        ("card 4111 1111 1111 1111", "[CARD]", "4111 1111 1111 1111"),
        ("from 10.0.12.7", "[IP]", "10.0.12.7"),
        ("-----BEGIN RSA PRIVATE KEY-----\nMIIB\n-----END RSA PRIVATE KEY-----", "[PRIVATE_KEY]", "MIIB"),
    ],
)
def test_redacts_secret_shapes(text: str, placeholder: str, secret: str) -> None:
    """Each secret or personal-data shape is replaced by its placeholder."""
    redacted = redact_text(text)

    assert placeholder in redacted
    assert secret not in redacted


def test_redacts_query_string_secrets_but_keeps_the_key() -> None:
    """A secret query parameter keeps its name and loses its value."""
    assert redact_text("GET /cb?code=1&token=s3cr3t&page=2") == "GET /cb?code=1&token=[REDACTED]&page=2"


def test_leaves_ordinary_text_alone() -> None:
    """Text with nothing sensitive passes through unchanged."""
    text = "POST /checkout took 480ms: TimeoutError calling payments"

    assert redact_text(text) == text


def test_drops_values_under_sensitive_keys_and_sorts() -> None:
    """Sensitive keys lose their value outright, other values are scanned, and keys come out sorted."""
    attributes = {
        "http.request.header.authorization": "Basic Zm9vOmJhcg==",
        "db.password": "hunter2",
        "session.id": "abc",
        "http.status_code": "500",
        "user.email": "ada@example.com",
    }

    assert redact_attributes(attributes) == {
        "db.password": REDACTED,
        "http.request.header.authorization": REDACTED,
        "http.status_code": "500",
        "session.id": REDACTED,
        "user.email": "[EMAIL]",
    }
