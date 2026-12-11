"""The addresses an SDK is configured with: the Sentry DSN and the OTLP endpoint."""

from __future__ import annotations

from typing import Final

PUBLIC_KEY_PLACEHOLDER: Final = "{public_key}"
"""Where a DSN template takes the key, which is shown only once, when it is minted."""


def render_dsn(*, public_key: str, host: str, sentry_project_id: int) -> str:
    """Build a Sentry DSN, `https://<public_key>@<host>/<sentry_project_id>`.

    Args:
        public_key: The ingest key, or `PUBLIC_KEY_PLACEHOLDER` for a template.
        host: The ingest host.
        sentry_project_id: The project's numeric Sentry id.

    Returns:
        The DSN.
    """
    return f"https://{public_key}@{host}/{sentry_project_id}"


def dsn_template(*, host: str, sentry_project_id: int) -> str:
    """Build the DSN a project's keys share, with the key left as a placeholder.

    Args:
        host: The ingest host.
        sentry_project_id: The project's numeric Sentry id.

    Returns:
        The DSN with `{public_key}` where the key goes.
    """
    return render_dsn(public_key=PUBLIC_KEY_PLACEHOLDER, host=host, sentry_project_id=sentry_project_id)


def otlp_endpoint(host: str) -> str:
    """Build the OTLP/HTTP base endpoint an OpenTelemetry exporter is pointed at.

    Args:
        host: The ingest host.

    Returns:
        The base URL; exporters append `/v1/traces` and `/v1/logs`.
    """
    return f"https://{host}"
