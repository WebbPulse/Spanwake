"""Parsing the Sentry envelope wire format and the three places a DSN key can travel.

An envelope is a JSON header line followed by items, each a JSON header line and a payload.
A payload is `length` bytes when the item header says so, and runs to the next newline
otherwise. Items are separated by exactly one newline; only the end of the body may be blank. Parsing
is linear in the body and reads at most `MAX_ENVELOPE_ITEMS` items.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final
from urllib.parse import urlsplit

from app.domains.ingest.dependencies import MAX_ITEMS_PER_REQUEST

if TYPE_CHECKING:
    from collections.abc import Mapping

DSN_KEY_PATTERN: Final = re.compile(r"[0-9a-f]{32}")
"""A DSN public key: 32 lower-case hex characters."""

AUTH_SCHEME_PATTERN: Final = re.compile(r"sentry\s+", re.IGNORECASE)
"""The optional `Sentry ` scheme an `X-Sentry-Auth` header starts with."""

KEY_PARAMETER: Final = "sentry_key"
"""The parameter naming the DSN public key, in the auth header and the query string."""

MAX_ENVELOPE_ITEMS: Final = MAX_ITEMS_PER_REQUEST
"""The most items one envelope may carry before it is refused whole."""


class MalformedEnvelopeError(Exception):
    """The body is not a well-formed envelope."""


class TooManyItemsError(Exception):
    """The envelope carries more than `MAX_ENVELOPE_ITEMS` items."""


class AuthMismatchError(Exception):
    """Two auth carriers name different keys or projects."""


@dataclass(frozen=True, slots=True, kw_only=True)
class EnvelopeItem:
    """One item of an envelope.

    Attributes:
        type: The item type, such as `event`, `transaction`, `span` or `log`.
        content_type: The payload media type the item header declares, or empty.
        payload: The raw payload bytes.
    """

    type: str
    content_type: str
    payload: bytes


@dataclass(frozen=True, slots=True, kw_only=True)
class Envelope:
    """A parsed envelope.

    Attributes:
        headers: The envelope header object.
        items: The items in order.
    """

    headers: dict[str, object]
    items: tuple[EnvelopeItem, ...]

    @property
    def event_id(self) -> str:
        """The envelope's event id, or empty when it names none."""
        value = self.headers.get("event_id")
        return value if isinstance(value, str) else ""


@dataclass(frozen=True, slots=True, kw_only=True)
class DsnReference:
    """The key and project an envelope header's `dsn` names.

    Attributes:
        key: The DSN public key.
        project: The DSN's numeric project id, or None when its path does not end in one.
    """

    key: str
    project: int | None


def parse_envelope(body: bytes) -> Envelope:
    """Split an envelope into its header and items.

    Args:
        body: The decoded request body.

    Returns:
        The envelope.

    Raises:
        MalformedEnvelopeError: When a header is not a JSON object, a payload is short or is
            not followed by a newline, or a blank line sits between items.
        TooManyItemsError: When the envelope carries more than `MAX_ENVELOPE_ITEMS` items.
    """
    header_line, position = _line(body, 0)
    headers = _json_object(header_line)
    items: list[EnvelopeItem] = []
    content_end = len(body.rstrip())
    while position < content_end:
        if len(items) == MAX_ENVELOPE_ITEMS:
            message = f"The envelope carries more than {MAX_ENVELOPE_ITEMS} items."
            raise TooManyItemsError(message)
        item_line, position = _line(body, position)
        item_headers = _json_object(item_line)
        length = item_headers.get("length")
        if isinstance(length, int) and not isinstance(length, bool):
            payload, position = _sized_payload(body, position, length)
        else:
            payload, position = _line(body, position)
        item_type = item_headers.get("type")
        content_type = item_headers.get("content_type")
        items.append(
            EnvelopeItem(
                type=item_type if isinstance(item_type, str) else "",
                content_type=content_type if isinstance(content_type, str) else "",
                payload=payload,
            )
        )
    return Envelope(headers=headers, items=tuple(items))


def _sized_payload(body: bytes, start: int, length: int) -> tuple[bytes, int]:
    """Read a payload of a declared length, which must end the body or be followed by a newline.

    Args:
        body: The whole body.
        start: Where the payload starts.
        length: The declared length.

    Returns:
        The payload, and where the next item header starts.

    Raises:
        MalformedEnvelopeError: When the body is shorter than the length or the payload runs
            straight into the next item.
    """
    end = start + length
    if length < 0 or end > len(body):
        message = "An item is shorter than its declared length."
        raise MalformedEnvelopeError(message)
    if end < len(body) and body[end : end + 1] != b"\n":
        message = "An item's payload is longer than its declared length."
        raise MalformedEnvelopeError(message)
    return body[start:end], end + 1


def _line(body: bytes, start: int) -> tuple[bytes, int]:
    """Read up to the next newline.

    Args:
        body: The whole body.
        start: Where the line starts.

    Returns:
        The line without its newline, and where the next line starts.
    """
    end = body.find(b"\n", start)
    if end == -1:
        return body[start:], len(body)
    return body[start:end], end + 1


def _json_object(line: bytes) -> dict[str, object]:
    """Parse a header line, which must be a JSON object.

    Args:
        line: The header line.

    Returns:
        The object.

    Raises:
        MalformedEnvelopeError: When the line is not a JSON object or nests too deeply to parse.
    """
    try:
        value: object = json.loads(line)
    except (UnicodeDecodeError, ValueError, RecursionError) as error:
        message = "An envelope header is not JSON."
        raise MalformedEnvelopeError(message) from error
    if not isinstance(value, dict):
        message = "An envelope header is not a JSON object."
        raise MalformedEnvelopeError(message)
    return {str(key): item for key, item in value.items()}


def auth_header_key(header: str) -> str | None:
    """Read `sentry_key` from an `X-Sentry-Auth` header.

    Args:
        header: The header value, such as `Sentry sentry_key=..., sentry_version=7`; the
            `Sentry` scheme is optional and matched case-insensitively.

    Returns:
        The key, or None when the header carries none.
    """
    text = header.strip()
    scheme = AUTH_SCHEME_PATTERN.match(text)
    if scheme is not None:
        text = text[scheme.end() :]
    for pair in text.split(","):
        name, separator, value = pair.strip().partition("=")
        if separator and name.strip() == KEY_PARAMETER:
            return value.strip() or None
    return None


def dsn_reference(headers: Mapping[str, object]) -> DsnReference | None:
    """Read the key and project from an envelope header's `dsn`.

    Args:
        headers: The envelope header.

    Returns:
        The reference, or None when there is no usable `dsn`, including one that is not a URL.
    """
    dsn = headers.get("dsn")
    if not isinstance(dsn, str):
        return None
    try:
        parts = urlsplit(dsn)
    except ValueError:
        return None
    if not parts.username:
        return None
    project = parts.path.rstrip("/").rpartition("/")[2]
    number = int(project) if project.isascii() and project.isdigit() else None
    return DsnReference(key=parts.username, project=number)


def agreed_key(*carriers: str | None) -> str | None:
    """Combine the keys the auth carriers present, which must all agree.

    Args:
        *carriers: The key each carrier holds, None where a carrier is absent.

    Returns:
        The one key presented, or None when no carrier holds one.

    Raises:
        AuthMismatchError: When two carriers hold different keys.
    """
    presented = {key for key in carriers if key is not None}
    if len(presented) > 1:
        message = "The auth carriers name different keys."
        raise AuthMismatchError(message)
    return next(iter(presented), None)


def is_dsn_key(key: str) -> bool:
    """Say whether a key has the shape of a DSN public key.

    Args:
        key: The presented key.

    Returns:
        True for 32 lower-case hex characters.
    """
    return DSN_KEY_PATTERN.fullmatch(key) is not None
