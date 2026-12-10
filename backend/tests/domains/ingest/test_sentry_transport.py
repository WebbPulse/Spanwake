"""Sentry envelope transport: auth carriers, project ids, encodings, caps, quotas and CORS."""

from __future__ import annotations

import gzip
import hashlib
import time
import zlib
from typing import TYPE_CHECKING, Final

import brotli
import pytest
from fastapi.testclient import TestClient

from app.domains.ingest.body import MAX_COMPRESSED_MEMBERS
from app.domains.ingest.dependencies import IngestLimits, get_key_resolver, get_record_sink
from app.domains.ingest.ports import RateLimit, Tenancy
from app.domains.ingest.sentry_envelope import MAX_ENVELOPE_ITEMS, parse_envelope
from app.settings import get_settings
from app.wiring import DOMAINS, build_app
from tests.domains.ingest.conftest import DSN_KEY, SENTRY_PROJECT, fixture_bytes

if TYPE_CHECKING:
    from collections.abc import Iterator

    from app.domains.ingest.memory import InMemoryKeyResolver, InMemoryRecordSink

ENVELOPE_URL: Final = f"/api/{SENTRY_PROJECT}/envelope/"
"""The envelope route for the known project."""

OTHER_KEY: Final = "fedcba9876543210fedcba9876543210"
"""A well-formed DSN key the resolver does not know."""

EXPOSED: Final = "x-sentry-rate-limits, retry-after, x-sentry-error"
"""The response headers browser SDKs must be able to read."""

SMALL_LIMITS: Final = IngestLimits(max_body_bytes=256, max_decoded_bytes=4096)
"""Caps small enough for the tests to cross."""

BARE_EVENT: Final = b'{"event_id":"aaaabbbbccccddddeeeeffff00001111"}\n{"type":"event"}\n{"message":"hello"}\n'
"""An envelope holding one message event and no DSN."""


def _auth(key: str) -> dict[str, str]:
    """Build an `X-Sentry-Auth` header for a key.

    Args:
        key: The DSN public key.

    Returns:
        The header.
    """
    return {"X-Sentry-Auth": f"Sentry sentry_version=7, sentry_key={key}"}


def _with_dsn(key: str, project: str) -> bytes:
    """Build a one-event envelope whose header carries a DSN.

    Args:
        key: The DSN's public key.
        project: The DSN's project id.

    Returns:
        The envelope.
    """
    header = f'{{"dsn":"https://{key}@ingest.spanwake.test/{project}"}}\n'.encode()
    return header + b'{"type":"event"}\n{"message":"hello"}\n'


@pytest.mark.parametrize(
    ("url", "headers", "body"),
    [
        (ENVELOPE_URL, _auth(DSN_KEY), BARE_EVENT),
        (ENVELOPE_URL, {"X-Sentry-Auth": f"sentry_key={DSN_KEY}, sentry_version=7"}, BARE_EVENT),
        (ENVELOPE_URL, {"X-Sentry-Auth": f"sentry  sentry_key={DSN_KEY}"}, BARE_EVENT),
        (f"{ENVELOPE_URL}?sentry_key={DSN_KEY}&sentry_version=7", {}, BARE_EVENT),
        (ENVELOPE_URL, {}, _with_dsn(DSN_KEY, str(SENTRY_PROJECT))),
        (f"{ENVELOPE_URL}?sentry_key={DSN_KEY}", _auth(DSN_KEY), _with_dsn(DSN_KEY, str(SENTRY_PROJECT))),
        (f"/api/{SENTRY_PROJECT}/envelope", _auth(DSN_KEY), BARE_EVENT),
        (ENVELOPE_URL, {}, _with_dsn(DSN_KEY, f"0{SENTRY_PROJECT}")),
    ],
    ids=[
        "auth-header",
        "auth-header-without-scheme",
        "auth-header-lower-case-scheme",
        "query-string",
        "envelope-dsn",
        "all-three-agree",
        "no-trailing-slash",
        "zero-padded-dsn-project",
    ],
)
def test_any_auth_carrier_is_accepted(
    ingest_client: TestClient, sink: InMemoryRecordSink, url: str, headers: dict[str, str], body: bytes
) -> None:
    """The key may travel in the auth header, the query string or the envelope's DSN; a success sets no rate limit."""
    response = ingest_client.post(url, content=body, headers=headers)

    assert response.status_code == 200
    assert "x-sentry-rate-limits" not in response.headers
    assert len(sink.logs) == 1


@pytest.mark.parametrize(
    ("url", "headers", "body"),
    [
        (ENVELOPE_URL, {}, BARE_EVENT),
        (ENVELOPE_URL, {"X-Sentry-Auth": "Sentry sentry_version=7"}, BARE_EVENT),
        (ENVELOPE_URL, _auth("not-a-dsn-key"), BARE_EVENT),
        (ENVELOPE_URL, _auth(OTHER_KEY), BARE_EVENT),
        ("/api/9999/envelope/", _auth(DSN_KEY), BARE_EVENT),
        (f"{ENVELOPE_URL}?sentry_key={OTHER_KEY}", _auth(DSN_KEY), BARE_EVENT),
        (ENVELOPE_URL, _auth(DSN_KEY), _with_dsn(OTHER_KEY, str(SENTRY_PROJECT))),
        (ENVELOPE_URL, _auth(DSN_KEY), _with_dsn(DSN_KEY, "9999")),
        (ENVELOPE_URL, _auth(DSN_KEY), _with_dsn(DSN_KEY, "checkout")),
        (ENVELOPE_URL, {"X-Sentry-Auth": f"Sentryx sentry_key={DSN_KEY}"}, BARE_EVENT),
    ],
    ids=[
        "no-carrier",
        "header-without-key",
        "malformed-key",
        "unknown-key",
        "key-for-another-project",
        "header-and-query-disagree",
        "header-and-dsn-disagree",
        "dsn-for-another-project",
        "dsn-project-not-numeric",
        "unknown-auth-scheme",
    ],
)
def test_a_missing_inconsistent_or_foreign_key_is_forbidden(
    ingest_client: TestClient, sink: InMemoryRecordSink, url: str, headers: dict[str, str], body: bytes
) -> None:
    """Anything short of one known key for this project is a 403 that stores nothing."""
    response = ingest_client.post(url, content=body, headers=headers)

    assert response.status_code == 403
    assert response.headers["x-sentry-error"] == response.json()["detail"]
    assert sink.logs == []


def test_a_key_without_a_sentry_project_is_forbidden(ingest_client: TestClient, resolver: InMemoryKeyResolver) -> None:
    """A key issued for OTLP only cannot be used as a DSN."""
    resolver.keys[OTHER_KEY] = Tenancy(tenant_id="01OTLP", project_id="01PROJECT", retention_days=30)

    response = ingest_client.post(ENVELOPE_URL, content=BARE_EVENT, headers=_auth(OTHER_KEY))

    assert response.status_code == 403


@pytest.mark.parametrize("project", ["checkout", "4507a", "٤٥"])
def test_a_non_numeric_project_id_is_a_bad_request(ingest_client: TestClient, project: str) -> None:
    """DSN project ids are ASCII decimal numbers."""
    response = ingest_client.post(f"/api/{project}/envelope/", content=BARE_EVENT, headers=_auth(DSN_KEY))

    assert response.status_code == 400
    assert response.json() == {"detail": "The project id must be numeric."}


@pytest.mark.parametrize(
    "body",
    [
        b"not json\n",
        b"[]\n",
        b'{}\n{"type":"attachment","length":99}\nshort\n',
        b"{}\n{not an item header}\n{}\n",
        b'{}\n{"type":"attachment","length":3}\nabc{"type":"event"}\n{"message":"tail"}\n',
        b'{}\n{"type":"event"}\n{"message":"one"}\n\n{"type":"event"}\n{"message":"two"}\n',
        b"",
    ],
    ids=[
        "header-not-json",
        "header-not-object",
        "short-payload",
        "item-header-not-json",
        "no-newline-after-length",
        "blank-line-between-items",
        "empty-body",
    ],
)
def test_a_malformed_envelope_is_a_bad_request(ingest_client: TestClient, body: bytes) -> None:
    """An envelope that does not frame is refused once its key is known."""
    response = ingest_client.post(ENVELOPE_URL, content=body, headers=_auth(DSN_KEY))

    assert response.status_code == 400


def test_a_payload_without_a_trailing_newline_is_read_to_the_end(
    ingest_client: TestClient, sink: InMemoryRecordSink
) -> None:
    """The last payload may end at the end of the body, with or without a declared length."""
    unsized = b'{}\n{"type":"attachment","length":3}\nabc\n{"type":"event"}\n{"message":"tail"}'
    sized = b'{}\n{"type":"event"}\n{"message":"head"}\n{"type":"event","length":19}\n{"message":"sized"}'

    first = ingest_client.post(ENVELOPE_URL, content=unsized, headers=_auth(DSN_KEY))
    second = ingest_client.post(ENVELOPE_URL, content=sized, headers=_auth(DSN_KEY))

    assert (first.status_code, second.status_code) == (200, 200)
    assert [row.body for row in sink.logs] == ["tail", "head", "sized"]


def test_trailing_newlines_after_the_last_item_are_allowed(ingest_client: TestClient, sink: InMemoryRecordSink) -> None:
    """Blank lines only at the very end of the body are not read as item headers."""
    response = ingest_client.post(ENVELOPE_URL, content=BARE_EVENT + b"\n\n", headers=_auth(DSN_KEY))

    assert response.status_code == 200
    assert len(sink.logs) == 1


@pytest.mark.parametrize(
    ("key", "status_code"), [(OTHER_KEY, 403), ("not-a-dsn-key", 403)], ids=["unknown-key", "malformed-key"]
)
def test_an_unknown_header_key_is_refused_before_the_body_is_decoded(
    ingest_client: TestClient, key: str, status_code: int
) -> None:
    """A key from the header or query string is resolved first, so a stranger's body is never inflated."""
    response = ingest_client.post(ENVELOPE_URL, content=b"not gzip", headers={**_auth(key), "Content-Encoding": "gzip"})

    assert response.status_code == status_code


def _raw_deflate(data: bytes) -> bytes:
    """Compress with raw deflate, no zlib wrapper, as some senders do.

    Args:
        data: The data.

    Returns:
        The compressed data.
    """
    compressor = zlib.compressobj(wbits=-zlib.MAX_WBITS)
    return compressor.compress(data) + compressor.flush()


@pytest.mark.parametrize(
    ("encoding", "body"),
    [
        ("gzip", gzip.compress(fixture_bytes("sentry_mixed.envelope"))),
        ("br", brotli.compress(fixture_bytes("sentry_mixed.envelope"))),
        ("deflate", zlib.compress(fixture_bytes("sentry_mixed.envelope"))),
        ("deflate", _raw_deflate(fixture_bytes("sentry_mixed.envelope"))),
    ],
    ids=["gzip", "br", "deflate-zlib", "deflate-raw"],
)
def test_compressed_envelopes_are_decoded(
    ingest_client: TestClient, sink: InMemoryRecordSink, encoding: str, body: bytes
) -> None:
    """gzip, brotli and both deflate framings decode to the same rows."""
    response = ingest_client.post(ENVELOPE_URL, content=body, headers={**_auth(DSN_KEY), "Content-Encoding": encoding})

    assert response.status_code == 200
    assert len(sink.spans) == 3
    assert len(sink.logs) == 1


def test_an_unsupported_encoding_is_415(ingest_client: TestClient) -> None:
    """An encoding the route cannot decode is refused."""
    response = ingest_client.post(
        ENVELOPE_URL, content=BARE_EVENT, headers={**_auth(DSN_KEY), "Content-Encoding": "zstd"}
    )

    assert response.status_code == 415


@pytest.mark.parametrize(
    ("encoding", "body"),
    [("br", b"not brotli"), ("br", brotli.compress(BARE_EVENT * 20)[:-4]), ("deflate", b"not deflate")],
    ids=["bad-br", "truncated-br", "bad-deflate"],
)
def test_a_corrupt_encoding_is_a_bad_request(ingest_client: TestClient, encoding: str, body: bytes) -> None:
    """A body that does not match its Content-Encoding is refused."""
    response = ingest_client.post(ENVELOPE_URL, content=body, headers={**_auth(DSN_KEY), "Content-Encoding": encoding})

    assert response.status_code == 400


@pytest.mark.parametrize("limits", [SMALL_LIMITS])
@pytest.mark.parametrize(
    ("encoding", "body"),
    [("", bytes(300)), ("br", brotli.compress(bytes(5000))), ("deflate", zlib.compress(bytes(5000)))],
    ids=["raw", "br-bomb", "deflate-bomb"],
)
def test_an_envelope_over_the_caps_is_413(ingest_client: TestClient, encoding: str, body: bytes) -> None:
    """Raw bodies over the raw cap and small bodies that inflate past the decoded cap are refused."""
    response = ingest_client.post(ENVELOPE_URL, content=body, headers={**_auth(DSN_KEY), "Content-Encoding": encoding})

    assert response.status_code == 413


@pytest.mark.parametrize(
    ("limit", "expected"),
    [
        (
            RateLimit(retry_after_seconds=60, scope="organization", reason="quota_exceeded"),
            "60::organization:quota_exceeded",
        ),
        (RateLimit(retry_after_seconds=60, scope="key", reason="rate_limited"), "60::key:rate_limited"),
    ],
    ids=["organization-quota", "key-burst"],
)
def test_an_over_quota_key_gets_sentry_rate_limit_headers(
    ingest_client: TestClient, resolver: InMemoryKeyResolver, sink: InMemoryRecordSink, limit: RateLimit, expected: str
) -> None:
    """Quota refusals carry Retry-After and the header SDKs back off on."""
    resolver.keys[OTHER_KEY] = Tenancy(
        tenant_id="01OVER",
        project_id="01PROJECT",
        retention_days=30,
        sentry_project_id=SENTRY_PROJECT,
        rate_limit=limit,
    )

    response = ingest_client.post(
        ENVELOPE_URL, content=b"not gzip", headers={**_auth(OTHER_KEY), "Content-Encoding": "gzip"}
    )

    assert response.status_code == 429
    assert response.headers["retry-after"] == "60"
    assert response.headers["x-sentry-rate-limits"] == expected
    assert sink.logs == []


def test_an_unavailable_sink_is_a_retryable_503(ingest_client: TestClient, sink: InMemoryRecordSink) -> None:
    """When storage refuses, the SDK is told to retry later."""
    sink.unavailable = True

    response = ingest_client.post(ENVELOPE_URL, content=BARE_EVENT, headers=_auth(DSN_KEY))

    assert response.status_code == 503
    assert response.headers["retry-after"] == "5"


@pytest.fixture
def restricted_cors_client(resolver: InMemoryKeyResolver, sink: InMemoryRecordSink) -> Iterator[TestClient]:
    """Serve the ingest domain with application CORS limited to one origin.

    Args:
        resolver: The key resolver to serve with.
        sink: The sink to serve with.

    Yields:
        A test client.
    """
    settings = get_settings().model_copy(update={"cors_allow_origins": ["https://app.spanwake.test"]})
    app = build_app([DOMAINS["ingest"]], settings=settings)
    app.dependency_overrides[get_key_resolver] = lambda: resolver
    app.dependency_overrides[get_record_sink] = lambda: sink
    with TestClient(app) as client:
        yield client


@pytest.mark.parametrize("path", [ENVELOPE_URL, f"/api/{SENTRY_PROJECT}/envelope"])
def test_a_preflight_from_any_origin_is_allowed(restricted_cors_client: TestClient, path: str) -> None:
    """Browser SDKs on customer origins pass preflight even though the app's own CORS is narrow."""
    response = restricted_cors_client.options(
        path,
        headers={
            "Origin": "https://shop.customer.test",
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "content-type",
        },
    )

    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == "*"
    assert response.headers["access-control-allow-methods"] == "POST, OPTIONS"
    assert response.headers["access-control-allow-headers"] == "content-type"
    assert response.headers["access-control-expose-headers"] == EXPOSED


def test_a_preflight_without_requested_headers_allows_the_sentry_ones(restricted_cors_client: TestClient) -> None:
    """A preflight that names no headers is told the ones Sentry SDKs send."""
    response = restricted_cors_client.options(
        ENVELOPE_URL, headers={"Origin": "https://shop.customer.test", "Access-Control-Request-Method": "POST"}
    )

    assert response.headers["access-control-allow-headers"] == "content-type, x-sentry-auth"


@pytest.mark.parametrize(("key", "status_code"), [(DSN_KEY, 200), (OTHER_KEY, 403)])
def test_envelope_responses_are_readable_from_any_origin(
    restricted_cors_client: TestClient, key: str, status_code: int
) -> None:
    """Successes and refusals both expose the rate limit and error headers to the browser."""
    response = restricted_cors_client.post(
        ENVELOPE_URL, content=BARE_EVENT, headers={**_auth(key), "Origin": "https://shop.customer.test"}
    )

    assert response.status_code == status_code
    assert response.headers["access-control-allow-origin"] == "*"
    assert response.headers["access-control-expose-headers"] == EXPOSED


def test_other_paths_keep_the_application_cors_policy(restricted_cors_client: TestClient) -> None:
    """Only the envelope path is opened to every origin."""
    response = restricted_cors_client.options(
        "/v1/logs", headers={"Origin": "https://shop.customer.test", "Access-Control-Request-Method": "POST"}
    )

    assert response.headers.get("access-control-allow-origin") != "*"


def _wide_transaction(index: int) -> bytes:
    """Build a transaction item whose resource is as wide as the caps allow, with 1,000 small child spans.

    Args:
        index: Distinguishes the transaction's ids.

    Returns:
        The item header and payload.
    """
    trace_id = f"{index + 1:032x}"
    wide = "w" * 16_384
    children = ",".join(f'{{"span_id":"{child + 1:016x}","start_timestamp":1796801400}}' for child in range(1_000))
    payload = (
        f'{{"release":"{wide}","environment":"{wide}","server_name":"{wide}","start_timestamp":1796801400,'
        f'"contexts":{{"trace":{{"trace_id":"{trace_id}","span_id":"{index + 1:016x}"}}}},"spans":[{children}]}}'
    )
    return b'{"type":"transaction"}\n' + payload.encode() + b"\n"


def test_a_wide_resource_repeated_across_many_rows_is_refused_whole_with_413(
    ingest_client: TestClient, sink: InMemoryRecordSink
) -> None:
    """Nine transactions sharing a 48 KiB resource over 9,009 rows pass the row byte budget and are refused."""
    body = b"{}\n" + b"".join(_wide_transaction(index) for index in range(9))
    assert len(body) < 3 * 1024 * 1024

    response = ingest_client.post(ENVELOPE_URL, content=body, headers=_auth(DSN_KEY))

    assert response.status_code == 413
    assert sink.spans == []


def test_a_header_nested_too_deeply_to_parse_is_a_bad_request(ingest_client: TestClient) -> None:
    """An envelope header that exhausts the JSON parser's recursion is malformed, not a server error."""
    response = ingest_client.post(ENVELOPE_URL, content=b"[" * 100_000 + b"\n", headers=_auth(DSN_KEY))

    assert response.status_code == 400


@pytest.mark.parametrize(("headers", "status_code"), [(_auth(DSN_KEY), 200), ({}, 403)], ids=["header-key", "no-key"])
def test_a_dsn_that_is_not_a_url_is_ignored(
    ingest_client: TestClient, headers: dict[str, str], status_code: int
) -> None:
    """A `dsn` urlsplit cannot parse carries no key, so only another carrier can authenticate."""
    body = b'{"dsn":"https://abc@[::1/1"}\n{"type":"event"}\n{"message":"hello"}\n'

    response = ingest_client.post(ENVELOPE_URL, content=body, headers=headers)

    assert response.status_code == status_code


def test_an_envelope_with_more_items_than_the_cap_is_413(ingest_client: TestClient, sink: InMemoryRecordSink) -> None:
    """Item headers past `MAX_ENVELOPE_ITEMS` refuse the envelope whole, even for types that are not stored."""
    body = BARE_EVENT + b'{"type":"attachment"}\n\n' * MAX_ENVELOPE_ITEMS

    response = ingest_client.post(ENVELOPE_URL, content=body, headers=_auth(DSN_KEY))

    assert response.status_code == 413
    assert sink.logs == []


def test_envelope_parsing_is_linear_in_the_body() -> None:
    """Ten thousand items in a 10 MB body parse in well under a second, not in time quadratic in the body."""
    body = b"{}\n" + (b'{"type":"attachment"}\n' + b"x" * 1_000 + b"\n") * MAX_ENVELOPE_ITEMS

    started = time.perf_counter()
    envelope = parse_envelope(body)
    elapsed = time.perf_counter() - started

    assert len(envelope.items) == MAX_ENVELOPE_ITEMS
    assert elapsed < 1


def test_a_body_of_many_gzip_members_is_413(ingest_client: TestClient) -> None:
    """More concatenated gzip members than `MAX_COMPRESSED_MEMBERS` are refused before decoding goes on."""
    body = gzip.compress(BARE_EVENT) + gzip.compress(b"") * MAX_COMPRESSED_MEMBERS

    response = ingest_client.post(ENVELOPE_URL, content=body, headers={**_auth(DSN_KEY), "Content-Encoding": "gzip"})

    assert response.status_code == 413


def test_concatenated_gzip_members_and_members_larger_than_a_chunk_decode(
    ingest_client: TestClient, sink: InMemoryRecordSink
) -> None:
    """Members up to the cap decode in order, including one whose compressed size spans many chunks."""
    noise = hashlib.shake_256(b"noise").digest(300_000)
    attachment = b'{"type":"attachment","length":300000}\n' + noise + b"\n"
    members = [
        gzip.compress(BARE_EVENT),
        gzip.compress(attachment),
        *[gzip.compress(b"")] * (MAX_COMPRESSED_MEMBERS - 3),
        gzip.compress(b'{"type":"event"}\n{"message":"last"}\n'),
    ]

    response = ingest_client.post(
        ENVELOPE_URL, content=b"".join(members), headers={**_auth(DSN_KEY), "Content-Encoding": "gzip"}
    )

    assert response.status_code == 200
    assert [row.body for row in sink.logs] == ["hello", "last"]


def test_the_schema_names_the_envelope_route_without_its_trailing_slash() -> None:
    """The gateway refuses slashed route keys, so only the unslashed form is documented."""
    paths = build_app([DOMAINS["ingest"]]).openapi()["paths"]

    assert "/api/{project_id}/envelope" in paths
    assert "/api/{project_id}/envelope/" not in paths
