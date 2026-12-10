"""Redaction of secrets and personal data before any telemetry reaches a model.

Attributes whose key names a credential are dropped whole. Every other value is scanned for
credential and personal-data shapes, each replaced by a typed placeholder so the model still
sees that something was there.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    from collections.abc import Mapping

REDACTED: Final = "[REDACTED]"
"""What a value under a sensitive key becomes."""

_SENSITIVE_KEY: Final = re.compile(
    r"pass(word|wd)?|secret|token|api[-_.]?key|auth|cookie|session|credential|private[-_.]?key|signature|ssn",
    re.IGNORECASE,
)
"""Attribute keys whose values are credentials or identifiers outright."""

_VALUE_PATTERNS: Final[tuple[tuple[re.Pattern[str], str], ...]] = (
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----", re.DOTALL), "[PRIVATE_KEY]"),
    (re.compile(r"\beyJ[\w-]+\.[\w-]+\.[\w-]+"), "[JWT]"),
    (re.compile(r"\b(bearer|basic)\s+[\w.~+/=-]{8,}", re.IGNORECASE), "[CREDENTIAL]"),
    (re.compile(r"\b(AKIA|ASIA)[0-9A-Z]{16}\b"), "[AWS_KEY]"),
    (re.compile(r"\b(sk|pk|rk)[-_](live|test|ant)[-_][\w-]{8,}"), "[API_KEY]"),
    (re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}"), "[API_KEY]"),
    (re.compile(r"(?<=[?&])(password|token|key|secret|sig|signature)=[^&\s]+", re.IGNORECASE), r"\1=[REDACTED]"),
    (re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"), "[EMAIL]"),
    (re.compile(r"\b\d{3}-\d{2}-\d{4}\b"), "[SSN]"),
    (re.compile(r"\b(?:\d[ -]?){12,18}\d\b"), "[CARD]"),
    (re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b"), "[IP]"),
)
"""Value shapes that are secrets or personal data, most specific first, with their placeholders."""


def redact_text(text: str) -> str:
    """Replace every secret or personal-data shape in free text with its placeholder.

    Args:
        text: The text, such as a log body or span name.

    Returns:
        The redacted text.
    """
    for pattern, placeholder in _VALUE_PATTERNS:
        text = pattern.sub(placeholder, text)
    return text


def redact_attributes(attributes: Mapping[str, str]) -> dict[str, str]:
    """Redact an attribute map: sensitive keys lose their value, every other value is scanned.

    Args:
        attributes: The attributes.

    Returns:
        A redacted copy, keys sorted so the output is stable.
    """
    return {
        key: REDACTED if _SENSITIVE_KEY.search(key) else redact_text(value) for key, value in sorted(attributes.items())
    }
