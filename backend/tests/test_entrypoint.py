"""The Lambda entrypoint serves every domain on one application."""

from __future__ import annotations

from app.lambda_api import API, build


def test_entrypoint_builds_every_route() -> None:
    """The deployed build carries the root, health, ingest, query, billing, projects and key routes."""
    paths = set(build().openapi()["paths"])

    assert paths == {
        "/",
        "/health",
        "/v1/logs",
        "/v1/orgs",
        "/v1/traces",
        "/api/{project_id}/envelope",
        "/v1/orgs/{org_id}/query/logs",
        "/v1/orgs/{org_id}/query/traces",
        "/v1/orgs/{org_id}/query/histograms",
        "/v1/orgs/{org_id}/query/errors",
        "/v1/orgs/{org_id}/query/latency",
        "/v1/orgs/{org_id}/query/trace-search",
        "/v1/orgs/{org_id}/query/{query_id}",
        "/v1/orgs/{org_id}/query/{query_id}/results",
        "/v1/billing/plan",
        "/v1/orgs/{org_id}",
        "/v1/orgs/{org_id}/catalog",
        "/v1/orgs/{org_id}/saved-searches",
        "/v1/orgs/{org_id}/saved-searches/{search_id}",
        "/v1/orgs/{org_id}/alert-rules",
        "/v1/orgs/{org_id}/alert-rules/{rule_id}",
        "/v1/orgs/{org_id}/alert-rules/{rule_id}/mute",
        "/v1/orgs/{org_id}/alert-rules/{rule_id}/firings",
        "/v1/orgs/{org_id}/integrations",
        "/v1/orgs/{org_id}/integrations/webhooks",
        "/v1/orgs/{org_id}/integrations/oauth/start",
        "/v1/orgs/{org_id}/integrations/oauth/complete",
        "/v1/orgs/{org_id}/integrations/{connection_id}",
        "/v1/orgs/{org_id}/integrations/{connection_id}/test",
        "/v1/orgs/{org_id}/error-groups",
        "/v1/orgs/{org_id}/usage",
        "/v1/orgs/{org_id}/error-groups/{group_id}",
        "/v1/orgs/{org_id}/error-groups/{group_id}/hourly",
        "/v1/orgs/{org_id}/projects",
        "/v1/orgs/{org_id}/projects/{project_id}",
        "/v1/orgs/{org_id}/projects/{project_id}/api-keys",
        "/v1/orgs/{org_id}/projects/{project_id}/api-keys/{key_id}",
        "/v1/orgs/{org_id}/projects/{project_id}/api-keys/{key_id}/rotate",
        "/v1/orgs/{org_id}/analysis/traces/{trace_id}/explain",
        "/v1/me",
    }


def test_entrypoint_service_name() -> None:
    """Logs and traces carry the service name Terraform sets."""
    assert API.service_name == "spanwake-api"
