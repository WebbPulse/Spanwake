"""The Lambda entrypoint serves every domain on one application."""

from __future__ import annotations

from app.lambda_api import API, build


def test_entrypoint_builds_every_route() -> None:
    """The deployed build carries the root, health, OTLP and Sentry ingest, query and billing routes."""
    paths = set(build().openapi()["paths"])

    assert paths == {
        "/",
        "/health",
        "/v1/logs",
        "/v1/traces",
        "/api/{project_id}/envelope",
        "/v1/query/logs",
        "/v1/query/traces",
        "/v1/query/histograms",
        "/v1/query/errors",
        "/v1/query/latency",
        "/v1/query/{query_id}",
        "/v1/query/{query_id}/results",
        "/v1/billing/plan",
        "/v1/analysis/traces/{trace_id}/explain",
    }


def test_entrypoint_service_name() -> None:
    """Logs and traces carry the service name Terraform sets."""
    assert API.service_name == "spanwake-api"
