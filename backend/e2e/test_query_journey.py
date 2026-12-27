"""The journey from an ingested log record to finding it through the deployed query engine.

It runs on staging only, where the query routes reach Athena. A production or local run is
read-only, which skips every case marked `e2e_writes`.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from http import HTTPStatus
from typing import TYPE_CHECKING

import pytest

from e2e.query import find_log
from e2e.tenant import SERVICE_NAME, logs_body

if TYPE_CHECKING:
    from e2e.tenant import Tenant

pytestmark = pytest.mark.e2e_writes


def test_an_ingested_log_is_found_by_an_org_scoped_search(tenant: Tenant) -> None:
    """The org's owner finds the record its ingest key sent, with every field it was sent with."""
    message = f"query journey {uuid.uuid4().hex}"
    at = datetime.now(UTC).replace(microsecond=0)

    sent = tenant.send_logs(logs_body([message], at=at))
    if sent.status_code != HTTPStatus.OK:
        pytest.fail(f"POST /v1/logs answered {sent.status_code}.")

    found = find_log(tenant, message, at=at)
    seen = (found.body, found.service, found.project_id, found.severity, found.timestamp_unix_nano)
    wanted = (message, SERVICE_NAME, tenant.project_id, "INFO", int(at.timestamp()) * 1_000_000_000)
    if seen != wanted:
        pytest.fail(f"The search returned {seen} instead of {wanted}.")
