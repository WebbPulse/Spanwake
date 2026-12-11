"""Signed page tokens: a result position bound to the execution it pages, under webbpulse's cursor codec.

A token carries `{"o": offset, "q": digest}`, where the digest is a hash of the engine's
execution id. `webbpulse.http.encode_cursor` signs it, so a client can neither move the
offset nor replay a token against a different query: both come back as `InvalidCursor`,
with the codec's single message, so a forged token and a foreign one look the same. The
execution id is hashed rather than carried because the codec signs without encrypting and
the engine's own id never reaches the client.
"""

from __future__ import annotations

import hashlib
from typing import Final

from webbpulse.http import InvalidCursor, decode_cursor, encode_cursor

INVALID_MESSAGE: Final = "The cursor is not valid."
"""The message every refused token carries, the same one the shared codec uses."""

_DIGEST_HEX_CHARS: Final = 32
"""How much of the execution id's SHA-256 a token keeps: 128 bits, enough to never collide."""


def _digest(execution_id: str) -> str:
    """Hash an execution id into the value a token binds to.

    Args:
        execution_id: The engine's execution id.

    Returns:
        The truncated hex SHA-256 of the id.
    """
    return hashlib.sha256(execution_id.encode()).hexdigest()[:_DIGEST_HEX_CHARS]


class PageTokenCodec:
    """Signs and checks page tokens under one application key."""

    def __init__(self, key: str | bytes) -> None:
        """Hold the signing key.

        Args:
            key: The HMAC key every token is signed under.

        Raises:
            ValueError: When the key is empty.
        """
        if not key:
            msg = "A page token signing key is required."
            raise ValueError(msg)
        self._key = key

    def encode(self, execution_id: str, offset: int) -> str:
        """Sign the position of a page's first row.

        Args:
            execution_id: The execution the token pages.
            offset: The index of the page's first row.

        Returns:
            The opaque, urlsafe token.
        """
        return encode_cursor({"o": offset, "q": _digest(execution_id)}, self._key)

    def decode(self, execution_id: str, token: str) -> int:
        """Check a token against the execution it is presented for and read its offset.

        Args:
            execution_id: The execution being paged.
            token: The token a client presented.

        Returns:
            The offset of the page's first row.

        Raises:
            InvalidCursor: When the token is malformed, not signed under this key, issued for
                another execution, or carries no non-negative integer offset.
        """
        state = decode_cursor(token, self._key)
        offset = state.get("o")
        if (
            state.get("q") != _digest(execution_id)
            or not isinstance(offset, int)
            or isinstance(offset, bool)
            or offset < 0
        ):
            raise InvalidCursor(INVALID_MESSAGE)
        return offset
