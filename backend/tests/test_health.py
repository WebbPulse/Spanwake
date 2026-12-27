"""The public status surface, exercised through HTTP."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from app.domains.status.router import serving_commit
from app.version import VERSION

if TYPE_CHECKING:
    from collections.abc import Iterator

    from fastapi.testclient import TestClient
    from mypy_boto3_dynamodb.service_resource import DynamoDBServiceResource, Table


def test_health_reports_healthy_when_the_table_exists(
    client: TestClient, table: Table, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A reachable table answers 200 with a healthy database and no commit when none is stamped."""
    _ = table
    monkeypatch.delenv("DEPLOY_COMMIT_SHA", raising=False)
    monkeypatch.delenv("LAMBDA_TASK_ROOT", raising=False)
    response = client.get("/health")

    assert response.status_code == 200
    assert response.json() == {
        "status": "healthy",
        "service": "spanwake-api",
        "database": "healthy",
        "version": VERSION,
        "commit": None,
    }


@pytest.fixture(autouse=True)
def fresh_commit() -> Iterator[None]:
    """Forget the cached deployed commit before and after a test.

    Yields:
        Nothing; the test runs with an empty commit cache.
    """
    serving_commit.cache_clear()
    yield
    serving_commit.cache_clear()


def test_health_reports_the_stamped_deploy_commit(
    client: TestClient, table: Table, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A deploy that stamps DEPLOY_COMMIT_SHA is reported as the served commit."""
    _ = table
    sha = "0123456789abcdef0123456789abcdef01234567"
    monkeypatch.setenv("DEPLOY_COMMIT_SHA", sha)

    assert client.get("/health").json()["commit"] == sha


def test_health_reports_no_commit_when_the_stamp_is_malformed(
    client: TestClient, table: Table, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A stamp that is not a full lowercase sha is reported as no commit."""
    _ = table
    monkeypatch.setenv("DEPLOY_COMMIT_SHA", "not-a-sha")
    monkeypatch.delenv("LAMBDA_TASK_ROOT", raising=False)

    assert client.get("/health").json()["commit"] is None


def test_health_answers_503_when_the_table_is_missing(
    client: TestClient, dynamodb_resource: DynamoDBServiceResource
) -> None:
    """An unreachable table answers 503 and names the database as unavailable."""
    _ = dynamodb_resource
    response = client.get("/health")

    assert response.status_code == 503
    assert response.json()["database"] == "unavailable"


def test_root_names_the_service_and_version(client: TestClient) -> None:
    """The root route identifies the service."""
    response = client.get("/")

    assert response.status_code == 200
    assert response.json() == {"service": "spanwake", "version": VERSION}


def test_unknown_path_is_not_found(client: TestClient) -> None:
    """A path no router declares answers 404."""
    assert client.get("/does-not-exist").status_code == 404
