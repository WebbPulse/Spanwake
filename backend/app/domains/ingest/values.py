"""Flattening OTLP attribute values into the string map columns."""

from __future__ import annotations

import base64
import json
from itertools import islice
from typing import TYPE_CHECKING, Final

from app.domains.error_groups.fingerprint import trim_stacktrace
from app.domains.ingest.dependencies import MAX_ATTRIBUTE_VALUE_BYTES, MAX_ATTRIBUTES_PER_ITEM

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

    from opentelemetry.proto.common.v1.common_pb2 import AnyValue, KeyValue

STACKTRACE_ATTRIBUTE: Final = "exception.stacktrace"
"""The OTel attribute that holds a stack trace, cut so that the frame that raised survives."""

type JsonValue = str | int | float | bool | list[JsonValue] | dict[str, JsonValue] | None
"""A value JSON can represent."""


def any_value_to_json(value: AnyValue) -> JsonValue:
    """Convert an OTLP AnyValue to the equivalent plain value.

    Args:
        value: The OTLP value.

    Returns:
        The plain value; bytes become base64 text and an empty value becomes None.
    """
    converted: JsonValue
    match value.WhichOneof("value"):
        case "string_value":
            converted = value.string_value
        case "bool_value":
            converted = value.bool_value
        case "int_value":
            converted = value.int_value
        case "double_value":
            converted = value.double_value
        case "bytes_value":
            converted = base64.b64encode(value.bytes_value).decode("ascii")
        case "array_value":
            converted = [any_value_to_json(item) for item in value.array_value.values]
        case "kvlist_value":
            converted = {item.key: any_value_to_json(item.value) for item in value.kvlist_value.values}
        case _:
            converted = None
    return converted


def json_to_text(value: JsonValue) -> str:
    """Render a plain value as map-column text: strings as they are, anything else as JSON.

    Args:
        value: The plain value.

    Returns:
        The text form; None becomes empty.
    """
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    return json.dumps(value, separators=(",", ":"), sort_keys=True)


def truncate_text(text: str, limit: int = MAX_ATTRIBUTE_VALUE_BYTES) -> str:
    """Cut text to at most `limit` bytes of UTF-8 without splitting a character.

    Args:
        text: The text to cut.
        limit: The most UTF-8 bytes to keep.

    Returns:
        The text, unchanged when it already fits.
    """
    if len(text) * 4 <= limit:
        return text
    encoded = text.encode("utf-8", "surrogatepass")
    if len(encoded) <= limit:
        return text
    return encoded[:limit].decode("utf-8", "ignore")


def any_value_to_text(value: AnyValue) -> str:
    """Render an OTLP AnyValue as map-column text.

    Args:
        value: The OTLP value.

    Returns:
        The text form.
    """
    return json_to_text(any_value_to_json(value))


def _attribute_text(key: str, text: str) -> str:
    """Cut one attribute's text to the value cap.

    Args:
        key: The attribute's key.
        text: Its text.

    Returns:
        The text, unchanged when it already fits.
    """
    if key == STACKTRACE_ATTRIBUTE:
        return trim_stacktrace(text, MAX_ATTRIBUTE_VALUE_BYTES)
    return truncate_text(text)


def flatten_attributes(attributes: Iterable[KeyValue]) -> dict[str, str]:
    """Flatten OTLP key-value attributes into a capped string map; a repeated key keeps its last value.

    Only the first `MAX_ATTRIBUTES_PER_ITEM` attributes are read, and each value is cut to
    `MAX_ATTRIBUTE_VALUE_BYTES`, a stack trace so that the frame that raised survives.

    Args:
        attributes: The OTLP attributes.

    Returns:
        Each key and its text value.
    """
    return {
        attribute.key: _attribute_text(attribute.key, any_value_to_text(attribute.value))
        for attribute in islice(attributes, MAX_ATTRIBUTES_PER_ITEM)
    }


def text_bytes(text: str) -> int:
    """Measure text as stored, in UTF-8 bytes.

    Args:
        text: The text.

    Returns:
        Its UTF-8 length.
    """
    return len(text.encode("utf-8", "surrogatepass"))


def attribute_bytes(attributes: Mapping[str, str]) -> int:
    """Measure a flattened attribute map as stored: every key and value in UTF-8 bytes.

    Args:
        attributes: The flattened attributes.

    Returns:
        The total UTF-8 length of the keys and values.
    """
    return sum(text_bytes(key) + text_bytes(value) for key, value in attributes.items())
