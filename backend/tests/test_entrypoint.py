"""The Lambda entrypoint serves every domain on one application."""

from __future__ import annotations

from app.lambda_api import API, build


def test_entrypoint_builds_every_route() -> None:
    """The deployed build carries the root, health and OTLP ingest routes."""
    paths = set(build().openapi()["paths"])

    assert paths == {"/", "/health", "/v1/logs", "/v1/traces"}


def test_entrypoint_service_name() -> None:
    """Logs and traces carry the service name Terraform sets."""
    assert API.service_name == "spanwake-api"
