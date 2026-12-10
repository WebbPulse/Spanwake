"""Fixtures for the ingest routes: a known key, an in-memory sink, a fixed clock and a client."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Final

import pytest
from fastapi.testclient import TestClient

from app.domains.ingest.dependencies import get_clock, get_key_resolver, get_limits, get_record_sink
from app.domains.ingest.memory import InMemoryKeyResolver, InMemoryRecordSink
from app.domains.ingest.ports import Tenancy
from app.wiring import DOMAINS, build_app

if TYPE_CHECKING:
    from collections.abc import Iterator

    from app.domains.ingest.dependencies import Clock, IngestLimits

FIXTURES: Final = Path(__file__).parent / "fixtures"
"""The directory of hand-written request bodies."""

INGEST_KEY: Final = "swk_test_0123456789abcdef"
"""The ingest key the resolver knows."""

RECEIVED_UNIX_NANO: Final = 1_796_810_400_000_000_000
"""The fixed clock reading, 2026-12-09T10:00:00Z."""

TENANCY: Final = Tenancy(tenant_id="01TENANT", project_id="01PROJECT", retention_days=90)
"""The tenancy `INGEST_KEY` resolves to."""

DSN_KEY: Final = "0123456789abcdef0123456789abcdef"
"""The DSN public key the resolver knows."""

SENTRY_PROJECT: Final = 4507
"""The numeric project id `DSN_KEY`'s DSN carries."""

SENTRY_TENANCY: Final = Tenancy(
    tenant_id="01TENANT", project_id="01PROJECT", retention_days=90, sentry_project_id=SENTRY_PROJECT
)
"""The tenancy `DSN_KEY` resolves to."""


def fixture_bytes(name: str) -> bytes:
    """Read a fixture body.

    Args:
        name: The file name under the fixtures directory.

    Returns:
        The file's bytes.
    """
    return (FIXTURES / name).read_bytes()


@pytest.fixture
def resolver() -> InMemoryKeyResolver:
    """Provide a resolver that knows `INGEST_KEY` and `DSN_KEY`.

    Returns:
        The resolver, which tests may add keys to.
    """
    return InMemoryKeyResolver({INGEST_KEY: TENANCY, DSN_KEY: SENTRY_TENANCY})


@pytest.fixture
def sink() -> InMemoryRecordSink:
    """Provide an empty in-memory sink.

    Returns:
        The sink, which tests read rows from.
    """
    return InMemoryRecordSink()


@pytest.fixture
def limits() -> IngestLimits | None:
    """Provide the size caps, or None for the defaults; tests override this to shrink them.

    Returns:
        None, so the defaults apply.
    """
    return None


@pytest.fixture
def ingest_client(
    resolver: InMemoryKeyResolver, sink: InMemoryRecordSink, limits: IngestLimits | None
) -> Iterator[TestClient]:
    """Serve the ingest domain with the fakes, a fixed clock and the chosen caps.

    Args:
        resolver: The key resolver to serve with.
        sink: The sink to serve with.
        limits: The caps to serve with, or None for the defaults.

    Yields:
        A test client over the ingest routes.
    """
    app = build_app([DOMAINS["ingest"]])

    def fixed_clock() -> Clock:
        """Return a clock stopped at `RECEIVED_UNIX_NANO`.

        Returns:
            The clock.
        """
        return lambda: RECEIVED_UNIX_NANO

    app.dependency_overrides[get_key_resolver] = lambda: resolver
    app.dependency_overrides[get_record_sink] = lambda: sink
    app.dependency_overrides[get_clock] = fixed_clock
    if limits is not None:
        app.dependency_overrides[get_limits] = lambda: limits
    with TestClient(app) as client:
        yield client
