"""What a group's sample carries: frames, tags and a stack trace that keeps the frame that raised."""

from __future__ import annotations

import asyncio
import json
from dataclasses import replace
from typing import TYPE_CHECKING, Final

import pytest
from opentelemetry.proto.common.v1.common_pb2 import AnyValue, KeyValue

from app.domains.error_groups.fingerprint import parse_stacktrace, trim_stacktrace
from app.domains.error_groups.grouping import (
    MAX_FILENAME_BYTES,
    MAX_FRAME_NAME_BYTES,
    MAX_SAMPLE_FRAMES,
    MAX_SAMPLE_TAGS,
    MAX_SAMPLE_TEXT,
    MAX_TAG_VALUE_BYTES,
    aggregate,
    log_occurrences,
    span_occurrences,
)
from app.domains.error_groups.models import SampleFrame
from app.domains.error_groups.store import group_key
from app.domains.ingest.dependencies import MAX_ATTRIBUTE_VALUE_BYTES
from app.domains.ingest.values import flatten_attributes
from tests.domains.error_groups.conftest import (
    CHROME_STACK_V1,
    FIREFOX_STACK,
    NODE_STACK_V1,
    ORG_ID,
    PYTHON_TRACEBACK_V1,
    exception_log,
    log_row,
    span_row,
)

if TYPE_CHECKING:
    from mypy_boto3_dynamodb.service_resource import Table

    from app.domains.error_groups.models import ErrorSample
    from app.domains.error_groups.store import DynamoErrorGroupStore
    from app.domains.ingest.rows import LogRow

FRAMES: Final = '[["app.pay","charge",true],["django.core.handlers.base","get_response",null],["app.views","buy",null]]'
"""A `sentry.frames` attribute whose SDK flagged only the first frame."""

LOCATIONS: Final = json.dumps(
    [
        ["app/pay.py", 40, ""],
        ["django/core/handlers/base.py", 197, "/usr/lib/site-packages/django/core/handlers/base.py"],
        ["app/views.py", 12, "/srv/app/views.py"],
    ]
)
"""The `sentry.frame_locations` attribute for `FRAMES`."""


def _sample(row: LogRow) -> ErrorSample:
    """Read the sample one log row becomes.

    Args:
        row: The row.

    Returns:
        The sample.
    """
    [occurrence] = log_occurrences([row])
    return occurrence.sample


def _long_traceback(frames: int) -> str:
    """Build a CPython traceback of many frames whose last one raised.

    Args:
        frames: How many frames come before it.

    Returns:
        The traceback.
    """
    outer = "".join(f'  File "/srv/app/step_{n}.py", line {n}, in step_{n}\n    step()\n' for n in range(frames))
    return (
        f"Traceback (most recent call last):\n{outer}"
        '  File "/srv/app/culprit.py", line 7, in raising\n    raise KeyError(key)\nKeyError: 1'
    )


def test_sentry_frames_carry_locations_and_in_app_flags() -> None:
    """The SDK's flag wins; a frame without one is judged by its path."""
    row = log_row(attributes={"exception.type": "E", "sentry.frames": FRAMES, "sentry.frame_locations": LOCATIONS})
    assert _sample(row).frames == (
        SampleFrame(module="app.pay", function="charge", filename="app/pay.py", lineno=40, in_app=True),
        SampleFrame(
            module="django.core.handlers.base",
            function="get_response",
            filename="django/core/handlers/base.py",
            lineno=197,
            in_app=False,
        ),
        SampleFrame(module="app.views", function="buy", filename="app/views.py", lineno=12, in_app=True),
    )


@pytest.mark.parametrize("locations", ["", "{}", "[1,[2]]", '[[1,"x",null],["a.py",1e400,""]]', "[" * 5_000, LOCATIONS])
def test_frame_locations_never_change_the_group(locations: str) -> None:
    """Missing, malformed or complete locations leave the fingerprint and the frame count alone."""
    plain = {"exception.type": "E", "sentry.frames": FRAMES}
    [expected] = log_occurrences([log_row(attributes=plain)])
    [actual] = log_occurrences([log_row(attributes={**plain, "sentry.frame_locations": locations})])
    assert actual.group_id == expected.group_id
    assert len(actual.sample.frames) == 3


@pytest.mark.parametrize(
    ("stacktrace", "filename", "lineno"),
    [
        (PYTHON_TRACEBACK_V1, "/usr/local/lib/python3.13/site-packages/decimal_tools/sum.py", 8),
        (NODE_STACK_V1, "/app/dist/services/users.js", 120),
        (CHROME_STACK_V1, "https://app.example.com/assets/index-4f3a2b1c.js", 1),
        (FIREFOX_STACK, "https://app.example.com/assets/index-4f3a2b1c.js", 1),
    ],
)
def test_text_frames_carry_the_file_and_line(stacktrace: str, filename: str, lineno: int) -> None:
    """Every stack trace format gives its innermost frame's file and line."""
    frame = _sample(exception_log("E", "", stacktrace)).frames[0]
    assert (frame.filename, frame.lineno) == (filename, lineno)
    assert frame.in_app is ("site-packages" not in filename)


def test_an_absurd_line_number_is_dropped() -> None:
    """A line number too long to store reads as unknown and the frame survives."""
    stacktrace = f'Traceback (most recent call last):\n  File "/srv/a.py", line {"9" * 5_000}, in f\nE'
    [frame] = _sample(exception_log("E", "", stacktrace)).frames
    assert (frame.function, frame.lineno) == ("f", None)


def test_frames_are_capped_to_the_innermost() -> None:
    """A deep stack keeps its innermost frames, with bounded names and the end of each path."""
    long_name = "é" * 500
    entries = [[long_name, long_name, True] for _ in range(MAX_SAMPLE_FRAMES + 5)]
    places = [[f"{long_name}/{n}.py", n, ""] for n in range(MAX_SAMPLE_FRAMES + 5)]
    attributes = {
        "exception.type": "E",
        "sentry.frames": json.dumps(entries),
        "sentry.frame_locations": json.dumps(places),
    }
    frames = _sample(log_row(attributes=attributes)).frames
    assert [frame.lineno for frame in frames] == list(range(MAX_SAMPLE_FRAMES))
    assert len(frames[0].module.encode()) <= MAX_FRAME_NAME_BYTES
    assert len(frames[0].function.encode()) <= MAX_FRAME_NAME_BYTES
    assert len(frames[0].filename.encode()) <= MAX_FILENAME_BYTES
    assert frames[0].filename.endswith("é/0.py")


def test_tags_are_read_without_their_prefix_and_capped() -> None:
    """Only `tag.` attributes with a usable key count, up to the caps on keys and values."""
    attributes = {f"tag.k{n:03}": "v" * 1_000 for n in range(MAX_SAMPLE_TAGS + 5)}
    ignored = {"tag.": "x", "region": "x", f"tag.{'a' * 500}": "x", "exception.type": "E"}
    tags = _sample(log_row(attributes={**attributes, **ignored})).tags
    assert list(tags) == [f"k{n:03}" for n in range(MAX_SAMPLE_TAGS)]
    assert set(tags.values()) == {"v" * MAX_TAG_VALUE_BYTES}


def test_span_samples_carry_frames_and_tags() -> None:
    """A failed span's sample reads its exception event's frames and its own tags."""
    row = span_row(exception={"exception.type": "KeyError", "exception.stacktrace": PYTHON_TRACEBACK_V1})
    [occurrence] = span_occurrences([replace(row, attributes={"tag.region": "us-west-2"})])
    assert occurrence.sample.frames[1].function == "total"
    assert occurrence.sample.tags == {"region": "us-west-2"}


def test_a_long_traceback_keeps_the_frame_that_raised() -> None:
    """A CPython sample keeps its end, from a whole line."""
    stacktrace = _sample(exception_log("KeyError", "1", _long_traceback(500))).stacktrace
    assert len(stacktrace) <= MAX_SAMPLE_TEXT
    assert "in raising" in stacktrace
    assert stacktrace.endswith("KeyError: 1")
    assert stacktrace.startswith("  ")


def test_a_long_message_does_not_push_the_raising_frame_out() -> None:
    """A message longer than the cap is cut instead of the last frame."""
    trimmed = trim_stacktrace(_long_traceback(5) + "x" * 5_000, MAX_SAMPLE_TEXT)
    assert trimmed.startswith('  File "/srv/app/culprit.py", line 7, in raising')
    assert len(trimmed) == MAX_SAMPLE_TEXT


def test_other_stack_traces_keep_their_start() -> None:
    """A JavaScript stack, innermost first, keeps its start."""
    stacktrace = NODE_STACK_V1 + "\n    at outer (/app/outer.js:1:1)" * 200
    assert _sample(exception_log("TypeError", "", stacktrace)).stacktrace == stacktrace[:MAX_SAMPLE_TEXT]


def test_ingest_keeps_the_raising_frame_of_a_huge_traceback() -> None:
    """The attribute value cap cuts a CPython traceback's outer frames, not its innermost."""
    stacktrace = KeyValue(key="exception.stacktrace", value=AnyValue(string_value=_long_traceback(2_000)))
    other = KeyValue(key="note", value=AnyValue(string_value=_long_traceback(2_000)))
    flattened = flatten_attributes([stacktrace, other])
    assert len(flattened["exception.stacktrace"]) <= MAX_ATTRIBUTE_VALUE_BYTES
    assert parse_stacktrace(flattened["exception.stacktrace"])[0].function == "raising"
    assert flattened["note"].startswith("Traceback")


def test_samples_round_trip_through_the_store(group_store: DynamoErrorGroupStore) -> None:
    """Frames, unknown lines and tags read back as written."""
    attributes = {"exception.type": "E", "sentry.frames": FRAMES, "sentry.frame_locations": "[]", "tag.a": "b"}
    [update] = aggregate(log_occurrences([log_row(attributes=attributes)]))
    asyncio.run(group_store.record([update]))
    group = asyncio.run(group_store.get(ORG_ID, update.group_id))
    assert group is not None
    assert group.sample == update.sample
    assert group.sample.frames[0].lineno is None


def test_a_sample_stored_before_frames_and_tags_still_reads(group_store: DynamoErrorGroupStore, table: Table) -> None:
    """A stored sample without the new fields answers them empty."""
    [update] = aggregate(log_occurrences([exception_log("KeyError", "1", PYTHON_TRACEBACK_V1)]))
    asyncio.run(group_store.record([update]))
    table.update_item(
        Key=group_key(ORG_ID, update.group_id),
        UpdateExpression="REMOVE #sample.frames, #sample.tags",
        ExpressionAttributeNames={"#sample": "sample"},
    )
    group = asyncio.run(group_store.get(ORG_ID, update.group_id))
    assert group is not None
    assert (group.sample.frames, group.sample.tags) == ((), {})
