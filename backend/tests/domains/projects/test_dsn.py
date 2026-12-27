"""The DSN an SDK is configured with."""

from __future__ import annotations

from app.domains.projects.dsn import dsn_template, otlp_endpoint, render_dsn


def test_render_dsn_matches_the_sentry_shape() -> None:
    """A DSN is `https://<public_key>@<host>/<numeric project id>`."""
    dsn = render_dsn(public_key="0123456789abcdef0123456789abcdef", host="ingest.spanwake.dev", sentry_project_id=42)

    assert dsn == "https://0123456789abcdef0123456789abcdef@ingest.spanwake.dev/42"


def test_dsn_template_and_otlp_endpoint_use_the_configured_host() -> None:
    """The staging host appears in both addresses."""
    assert dsn_template(host="ingest.staging.spanwake.dev", sentry_project_id=3) == (
        "https://{public_key}@ingest.staging.spanwake.dev/3"
    )
    assert otlp_endpoint("ingest.staging.spanwake.dev") == "https://ingest.staging.spanwake.dev"
