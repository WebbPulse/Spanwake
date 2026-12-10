"""Reading a request body under a size cap and undoing its content encoding under another.

The compressed cap matches the function URL's 6 MB request limit; the decoded cap guards
against a small body that inflates without bound. Compressed input is fed to zlib in bounded
chunks and at most `MAX_COMPRESSED_MEMBERS` concatenated members are read, so decoding stays
linear in the body however it is split into members.
"""

from __future__ import annotations

import zlib
from typing import TYPE_CHECKING, Final

import brotli

if TYPE_CHECKING:
    from starlette.requests import Request

GZIP_WBITS: Final = 16 + zlib.MAX_WBITS
"""zlib window bits that expect a gzip header and trailer."""

IDENTITY_ENCODINGS: Final = frozenset({"", "identity"})
"""Content-Encoding values that mean the body is not encoded."""

GZIP_ENCODINGS: Final = frozenset({"gzip", "x-gzip"})
"""Content-Encoding values for gzip."""

DEFLATE_ENCODING: Final = "deflate"
"""The Content-Encoding for zlib-wrapped deflate, which some senders send raw."""

BROTLI_ENCODING: Final = "br"
"""The Content-Encoding for brotli."""

MAX_COMPRESSED_MEMBERS: Final = 64
"""The most concatenated gzip or zlib members one body may hold before it is refused."""

INFLATE_CHUNK_BYTES: Final = 64 * 1024
"""The most compressed bytes handed to zlib at once, which bounds what each member copies."""


class BodyTooLargeError(Exception):
    """The body, raw or decoded, is over its cap."""


class UnsupportedEncodingError(Exception):
    """The body uses a Content-Encoding this endpoint does not decode."""


class MalformedBodyError(Exception):
    """The body claims an encoding it does not hold, or is truncated."""


async def read_capped_body(request: Request, limit: int) -> bytes:
    """Read the whole request body, refusing as soon as it passes the cap.

    Args:
        request: The incoming request.
        limit: The most bytes to accept.

    Returns:
        The raw body.

    Raises:
        BodyTooLargeError: When the declared or actual length is over `limit`.
    """
    declared = request.headers.get("content-length", "")
    if declared.isdigit() and int(declared) > limit:
        raise BodyTooLargeError
    body = bytearray()
    async for chunk in request.stream():
        body.extend(chunk)
        if len(body) > limit:
            raise BodyTooLargeError
    return bytes(body)


def decode_content(body: bytes, content_encoding: str, limit: int) -> bytes:
    """Undo a Content-Encoding, applying a comma-separated list in reverse order.

    Args:
        body: The raw body.
        content_encoding: The Content-Encoding header, or empty.
        limit: The most decoded bytes to accept.

    Returns:
        The decoded body.

    Raises:
        UnsupportedEncodingError: When an encoding in the list is not supported.
        BodyTooLargeError: When the decoded body would pass `limit`.
        MalformedBodyError: When a gzip layer is corrupt or truncated.
    """
    encodings = [token.strip().lower() for token in content_encoding.split(",")]
    decoded = body
    for encoding in reversed(encodings):
        if encoding in IDENTITY_ENCODINGS:
            continue
        if encoding in GZIP_ENCODINGS:
            decoded = inflate(decoded, GZIP_WBITS, limit)
        elif encoding == DEFLATE_ENCODING:
            decoded = _inflate_deflate(decoded, limit)
        elif encoding == BROTLI_ENCODING:
            decoded = unbrotli(decoded, limit)
        else:
            raise UnsupportedEncodingError(encoding)
    if len(decoded) > limit:
        raise BodyTooLargeError
    return decoded


def inflate(data: bytes, wbits: int, limit: int) -> bytes:
    """Decompress zlib-family data, every concatenated member, without passing `limit` bytes.

    Args:
        data: The compressed data.
        wbits: The zlib window bits selecting gzip, zlib or raw deflate framing.
        limit: The most decompressed bytes to produce.

    Returns:
        The decompressed data.

    Raises:
        BodyTooLargeError: When the output would pass `limit`, or the data holds more than
            `MAX_COMPRESSED_MEMBERS` members.
        MalformedBodyError: When the data is corrupt or truncated.
    """
    view = memoryview(data)
    output = bytearray()
    offset = 0
    members = 0
    while offset < len(view):
        members += 1
        if members > MAX_COMPRESSED_MEMBERS:
            raise BodyTooLargeError
        offset = _inflate_member(view, offset, wbits, output, limit)
    return bytes(output)


def _inflate_member(view: memoryview, offset: int, wbits: int, output: bytearray, limit: int) -> int:
    """Decompress one member into `output`, feeding zlib at most `INFLATE_CHUNK_BYTES` at a time.

    Args:
        view: The whole compressed body.
        offset: Where the member starts.
        wbits: The zlib window bits selecting gzip, zlib or raw deflate framing.
        output: Where decompressed bytes are appended.
        limit: The most decompressed bytes `output` may hold.

    Returns:
        Where the next member starts.

    Raises:
        BodyTooLargeError: When the output would pass `limit`.
        MalformedBodyError: When the member is corrupt or truncated.
    """
    decompressor = zlib.decompressobj(wbits)
    position = offset
    while not decompressor.eof:
        if position >= len(view):
            raise MalformedBodyError
        chunk = view[position : position + INFLATE_CHUNK_BYTES]
        position += len(chunk)
        try:
            output.extend(decompressor.decompress(chunk, limit - len(output) + 1))
        except zlib.error as error:
            raise MalformedBodyError from error
        if len(output) > limit:
            raise BodyTooLargeError
    return position - len(decompressor.unused_data)


def _inflate_deflate(data: bytes, limit: int) -> bytes:
    """Decompress HTTP deflate, which is zlib-wrapped by the standard and raw from some senders.

    Args:
        data: The compressed data.
        limit: The most decompressed bytes to produce.

    Returns:
        The decompressed data.

    Raises:
        BodyTooLargeError: When the output would pass `limit`.
        MalformedBodyError: When the data is neither zlib-wrapped nor raw deflate.
    """
    try:
        return inflate(data, zlib.MAX_WBITS, limit)
    except MalformedBodyError:
        return inflate(data, -zlib.MAX_WBITS, limit)


def unbrotli(data: bytes, limit: int) -> bytes:
    """Decompress brotli data without producing more than `limit` bytes.

    Args:
        data: The compressed data.
        limit: The most decompressed bytes to produce.

    Returns:
        The decompressed data.

    Raises:
        BodyTooLargeError: When the output would pass `limit`.
        MalformedBodyError: When the data is corrupt or truncated.
    """
    decompressor = brotli.Decompressor()
    try:
        output = decompressor.process(data, output_buffer_limit=limit + 1)
    except brotli.error as error:
        raise MalformedBodyError from error
    if len(output) > limit:
        raise BodyTooLargeError
    if not decompressor.is_finished():
        raise MalformedBodyError
    return output
