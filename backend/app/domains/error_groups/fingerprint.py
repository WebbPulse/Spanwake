"""Deterministic error fingerprints from exception types, stack frames and message templates.

A fingerprint is the exception type plus the top in-app frames, innermost first, each reduced
to its module and function so a redeploy that moves line numbers, paths or bundle hashes keeps
the same group. With no frames it falls back to the type and a message template, where numbers,
UUIDs, ULIDs and hex ids are replaced by placeholders. A Sentry `fingerprint` replaces all of
this, with `{{ default }}` standing for the default components.

Stack trace text is read in three formats: CPython tracebacks, V8 (Node and Chromium) and
Gecko or JavaScriptCore (Firefox and Safari).
"""

from __future__ import annotations

import hashlib
import json
import re
from typing import TYPE_CHECKING, Final

from app.domains.error_groups.models import Frame

if TYPE_CHECKING:
    from collections.abc import Sequence

MAX_FINGERPRINT_FRAMES: Final = 5
"""How many of the innermost frames a fingerprint is built from."""

MAX_TEMPLATE_LENGTH: Final = 300
"""The longest message template a fingerprint keeps."""

GROUP_ID_LENGTH: Final = 32
"""The hex length of a group id."""

ANONYMOUS: Final = "<anonymous>"
"""The function name of a frame that has none."""

_SEPARATOR: Final = "\x1f"
"""Joins fingerprint components before hashing; no component can contain it."""

_PYTHON_TRACEBACK_START: Final = "Traceback (most recent call last):"
"""The line each CPython traceback, and each chained one, starts with."""

_PYTHON_FRAME: Final = re.compile(r'^\s*File "(?P<file>[^"]+)", line \d+, in (?P<function>.+?)\s*$')
"""One CPython traceback frame line."""

_V8_FRAME: Final = re.compile(r"^\s*at (?:(?P<function>.+?) \((?P<location>[^()]+)\)|(?P<bare>\S+))\s*$")
"""One V8 frame line, with or without a function name."""

_GECKO_FRAME: Final = re.compile(r"^\s*(?P<function>[^@\s][^@]*|)@(?P<location>\S+:\d+(?::\d+)?)\s*$")
"""One Gecko or JavaScriptCore frame line."""

_LINE_COLUMN: Final = re.compile(r"(?::\d+){1,2}$")
"""A trailing `:line` or `:line:column`."""

_URL_ORIGIN: Final = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*://[^/]*")
"""A URL's scheme and host."""

_VENDORED_ROOTS: Final = ("site-packages/", "dist-packages/", "node_modules/")
"""Path segments after which a third-party module's own path starts."""

_LIBRARY_MARKERS: Final = (
    "site-packages",
    "dist-packages",
    "node_modules",
    "<frozen",
    "node:",
    "internal/",
    "/lib/python",
    "webpack/bootstrap",
    "chrome-extension://",
    "moz-extension://",
    "safari-extension://",
    "<anonymous>",
    "native",
)
"""Substrings that mark a frame's location as not the application's own code."""

_SOURCE_EXTENSION: Final = re.compile(r"\.(?:py|pyc|js|mjs|cjs|ts|tsx|jsx|mts|cts)$")
"""The source file extensions dropped from a module name."""

_BUNDLE_HASH: Final = re.compile(r"[-.](?=[A-Za-z0-9_]*\d)[A-Za-z0-9_]{6,}$")
"""A build hash appended to a bundle's name, such as `main.3f2a1b9c` or `index-BXk3a9Zq`."""

_VOLATILE_SEGMENT: Final = re.compile(
    r"v?\d[\w.-]*|(?=[0-9a-fA-F]*\d)[0-9a-fA-F]{7,}|[0-9a-fA-F]{8}-(?:[0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}"
)
"""A path segment that changes between deployments: a version, a release number or a hash."""

_FUNCTION_PREFIX: Final = re.compile(r"^(?:async |new )+")
"""Keywords V8 puts before a function name."""

_FUNCTION_ALIAS: Final = re.compile(r" \[as [^\]]+\]$")
"""The `[as name]` suffix V8 adds to a method called under another name."""

_GECKO_NESTING: Final = re.compile(r"(?:/<)+$|<$")
"""The `/<` suffixes Gecko adds to closures."""

_UUID: Final = re.compile(r"\b[0-9a-fA-F]{8}-(?:[0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}\b")
"""A UUID."""

_ULID: Final = re.compile(r"\b(?=[0-9A-Z]*\d)[0-9A-HJKMNP-TV-Z]{26}\b")
"""A ULID, upper-case Crockford base32 with at least one digit."""

_HEX: Final = re.compile(r"\b0x[0-9a-fA-F]+\b|\b(?=[0-9a-fA-F]*[a-fA-F])(?=[0-9a-fA-F]*\d)[0-9a-fA-F]{8,}\b")
"""A hex id: `0x`-prefixed, or eight or more hex digits mixing letters and digits."""

_NUMBER: Final = re.compile(r"\d+(?:\.\d+)?")
"""A number."""

_WHITESPACE: Final = re.compile(r"\s+")
"""A run of whitespace."""

_DEFAULT_MARKER: Final = re.compile(r"^\{\{\s*default\s*\}\}$")
"""The Sentry fingerprint entry that stands for the default fingerprint."""


def message_template(message: str) -> str:
    """Reduce a message to a template that every occurrence of the same error shares.

    Args:
        message: The message as sent.

    Returns:
        Its first line, with UUIDs, ULIDs, hex ids and numbers replaced by placeholders and
        whitespace collapsed, cut to `MAX_TEMPLATE_LENGTH` characters.
    """
    first_line = message.strip().split("\n", 1)[0]
    text = _UUID.sub("<uuid>", first_line)
    text = _ULID.sub("<id>", text)
    text = _HEX.sub("<hex>", text)
    text = _NUMBER.sub("<n>", text)
    return _WHITESPACE.sub(" ", text).strip()[:MAX_TEMPLATE_LENGTH]


def normalise_module(location: str) -> str:
    """Reduce a file path or URL to the part that stays the same across deployments.

    Args:
        location: The path or URL, possibly ending in `:line:column`.

    Returns:
        The last two stable path segments joined by `.`, without extension or bundle hash;
        for a vendored package, its path inside the package directory.
    """
    path = _URL_ORIGIN.sub("", location.strip())
    path = re.split(r"[?#]", path, maxsplit=1)[0]
    path = _LINE_COLUMN.sub("", path).replace("\\", "/")
    for root in _VENDORED_ROOTS:
        if root in path:
            path = path.rsplit(root, 1)[1]
    segments = [segment for segment in path.split("/") if segment and not _VOLATILE_SEGMENT.fullmatch(segment)]
    if not segments:
        return ""
    tail = segments[-2:]
    tail[-1] = _BUNDLE_HASH.sub("", _SOURCE_EXTENSION.sub("", tail[-1]))
    return ".".join(segment for segment in tail if segment)


def normalise_function(function: str) -> str:
    """Strip the parts of a function name that vary by runtime rather than by code.

    Args:
        function: The function name as the stack trace gave it.

    Returns:
        The bare name, or `<anonymous>` when there is none.
    """
    name = _FUNCTION_ALIAS.sub("", _FUNCTION_PREFIX.sub("", function.strip()))
    name = _GECKO_NESTING.sub("", name)
    if name in {"", "Object.<anonymous>", "<anonymous>"}:
        return ANONYMOUS
    return name


def is_library_location(location: str) -> bool:
    """Tell whether a frame's location is third-party or runtime code.

    Args:
        location: The frame's path or URL.

    Returns:
        True when it is not the application's own code.
    """
    return not location or any(marker in location for marker in _LIBRARY_MARKERS)


def _text_frame(location: str, function: str) -> Frame:
    """Build a frame from a parsed stack trace line.

    Args:
        location: The frame's path or URL.
        function: The frame's function name.

    Returns:
        The normalised frame.
    """
    return Frame(
        module=normalise_module(location),
        function=normalise_function(function),
        in_app=not is_library_location(location),
    )


def _python_frames(lines: Sequence[str]) -> list[Frame]:
    """Read the frames of the last CPython traceback in a text, innermost first.

    Args:
        lines: The stack trace's lines.

    Returns:
        The frames, or empty when the text is not a CPython traceback.
    """
    starts = [index for index, line in enumerate(lines) if line.strip() == _PYTHON_TRACEBACK_START]
    tail = lines[starts[-1] :] if starts else lines
    frames = [
        _text_frame(match["file"], match["function"]) for match in map(_PYTHON_FRAME.match, tail) if match is not None
    ]
    frames.reverse()
    return frames


def _javascript_frames(lines: Sequence[str]) -> list[Frame]:
    """Read V8, Gecko and JavaScriptCore frames, which are innermost first already.

    Args:
        lines: The stack trace's lines.

    Returns:
        The frames.
    """
    frames: list[Frame] = []
    for line in lines:
        v8 = _V8_FRAME.match(line)
        if v8 is not None:
            location = v8["location"] if v8["location"] is not None else v8["bare"]
            frames.append(_text_frame(location, v8["function"] or ""))
            continue
        gecko = _GECKO_FRAME.match(line)
        if gecko is not None:
            frames.append(_text_frame(gecko["location"], gecko["function"]))
    return frames


def parse_stacktrace(text: str) -> list[Frame]:
    """Read the frames of a stack trace text in any of the supported formats.

    Args:
        text: The stack trace, such as an OTel `exception.stacktrace` attribute.

    Returns:
        The frames, innermost first; empty when none could be read.
    """
    lines = text.splitlines()
    python = _python_frames(lines)
    return python or _javascript_frames(lines)


def sentry_frames(text: str) -> list[Frame]:
    """Read the compact `sentry.frames` attribute ingest writes for a Sentry exception.

    Args:
        text: A JSON list of `[module, function, in_app]` entries, innermost first.

    Returns:
        The frames; empty when the text is not that shape.
    """
    try:
        entries: object = json.loads(text)
    except ValueError:
        return []
    if not isinstance(entries, list):
        return []
    frames: list[Frame] = []
    for entry in entries:
        if not isinstance(entry, list) or len(entry) != 3:  # noqa: PLR2004
            continue
        module, function, in_app = entry
        frames.append(
            Frame(
                module=_sentry_module(module),
                function=normalise_function(function if isinstance(function, str) else ""),
                in_app=in_app if isinstance(in_app, bool) else None,
            )
        )
    return frames


def _sentry_module(value: object) -> str:
    """Read a Sentry frame's module, normalising it when the SDK sent a file name instead.

    Args:
        value: The frame's module or file name.

    Returns:
        The module.
    """
    if not isinstance(value, str):
        return ""
    if "/" in value or "\\" in value or _SOURCE_EXTENSION.search(value):
        return normalise_module(value)
    return value


def sentry_fingerprint(text: str) -> list[str]:
    """Read the `sentry.fingerprint` attribute, the event's own fingerprint.

    Args:
        text: A JSON list of strings.

    Returns:
        The entries; empty when the text is not a non-empty list.
    """
    try:
        entries: object = json.loads(text)
    except ValueError:
        return []
    if not isinstance(entries, list):
        return []
    return [str(entry) for entry in entries if isinstance(entry, (str, int, float))]


def significant_frames(frames: Sequence[Frame]) -> list[Frame]:
    """Choose the frames a fingerprint is built from.

    Args:
        frames: Every frame, innermost first.

    Returns:
        Up to `MAX_FINGERPRINT_FRAMES` frames: the in-app ones, else those not known to be
        library code, else any.
    """
    in_app = [frame for frame in frames if frame.in_app is True]
    unknown = [frame for frame in frames if frame.in_app is not False]
    return (in_app or unknown or list(frames))[:MAX_FINGERPRINT_FRAMES]


def default_components(exception_type: str, message: str, frames: Sequence[Frame]) -> list[str]:
    """Build the default fingerprint components.

    Args:
        exception_type: The exception type, or empty.
        message: The message, or empty.
        frames: Every frame, innermost first.

    Returns:
        The type and the significant frames, or the type and the message template when
        there are no frames.
    """
    components = [f"type:{exception_type}"] if exception_type else []
    chosen = significant_frames(frames)
    if chosen:
        components.extend(f"frame:{frame.module}:{frame.function}" for frame in chosen)
    else:
        components.append(f"message:{message_template(message)}")
    return components


def fingerprint_components(
    exception_type: str, message: str, frames: Sequence[Frame], custom: Sequence[str] = ()
) -> list[str]:
    """Build the components a group id hashes, honouring a Sentry fingerprint.

    Args:
        exception_type: The exception type, or empty.
        message: The message, or empty.
        frames: Every frame, innermost first.
        custom: The event's own Sentry fingerprint, or empty.

    Returns:
        The components.
    """
    if not custom:
        return default_components(exception_type, message, frames)
    components: list[str] = []
    for entry in custom:
        if _DEFAULT_MARKER.match(entry.strip()):
            components.extend(default_components(exception_type, message, frames))
        else:
            components.append(f"custom:{entry}")
    return components


def group_id(project_id: str, components: Sequence[str]) -> str:
    """Hash a project and its fingerprint components into a group id.

    Args:
        project_id: The project, so two projects never share a group.
        components: The fingerprint components.

    Returns:
        32 lower-case hex characters.
    """
    joined = _SEPARATOR.join([project_id, *(component.replace(_SEPARATOR, " ") for component in components)])
    return hashlib.sha256(joined.encode()).hexdigest()[:GROUP_ID_LENGTH]
