"""Signed page tokens bound to the execution they page."""

from __future__ import annotations

import pytest
from webbpulse.http import InvalidCursor, decode_cursor, encode_cursor

from app.domains.query.page_tokens import PageTokenCodec

KEY = "page-token-key"
EXECUTION = "a" * 32
OTHER_EXECUTION = "b" * 32


def test_tokens_round_trip_their_offset() -> None:
    """A token decodes to the offset it was issued with, for the same execution."""
    codec = PageTokenCodec(KEY)

    assert codec.decode(EXECUTION, codec.encode(EXECUTION, 250)) == 250


def test_tokens_do_not_carry_the_execution_id() -> None:
    """The execution id is hashed, so the engine's own id never reaches the client."""
    token = PageTokenCodec(KEY).encode(EXECUTION, 1)

    assert EXECUTION not in token
    assert "aaaa" not in token


def test_tokens_for_another_execution_are_refused() -> None:
    """A token issued for one execution does not decode for another."""
    codec = PageTokenCodec(KEY)

    with pytest.raises(InvalidCursor):
        codec.decode(OTHER_EXECUTION, codec.encode(EXECUTION, 1))


def test_tokens_under_another_key_are_refused() -> None:
    """A token signed under a different key is refused."""
    token = PageTokenCodec(KEY + "-other").encode(EXECUTION, 1)

    with pytest.raises(InvalidCursor):
        PageTokenCodec(KEY).decode(EXECUTION, token)


@pytest.mark.parametrize("offset", [-1, "1", 1.5, True, None])
def test_signed_states_without_a_valid_offset_are_refused(offset: object) -> None:
    """A correctly signed and bound token whose offset is not a non-negative integer is refused."""
    codec = PageTokenCodec(KEY)
    digest = decode_cursor(codec.encode(EXECUTION, 0), KEY)["q"]
    token = encode_cursor({"o": offset, "q": digest}, KEY)

    with pytest.raises(InvalidCursor):
        codec.decode(EXECUTION, token)


def test_an_empty_key_is_refused() -> None:
    """The codec will not sign under an empty key."""
    with pytest.raises(ValueError, match="key is required"):
        PageTokenCodec("")
