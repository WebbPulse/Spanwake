"""Spanwake's domain registry and the builder every composition root goes through.

The descriptor, the builder and the entrypoint pair come from `webbpulse.composition`.
What stays here is the registry and the middleware Spanwake adds to every app.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

from webbpulse import composition
from webbpulse.http import TrailingSlashMiddleware

from app.settings import Settings, get_settings
from app.version import VERSION

if TYPE_CHECKING:
    from collections.abc import Sequence

    from fastapi import APIRouter, FastAPI

SERVICE_NAME_TEMPLATE: Final = "spanwake-{domain}"
"""Service name pattern, matching the `SERVICE_NAME` Terraform sets on the function."""


def _status_routers() -> Sequence[APIRouter]:
    """Import and return the status domain's routers.

    Returns:
        The status domain's routers.
    """
    from app.domains.status.router import router  # noqa: PLC0415

    return [router]


def _ingest_routers() -> Sequence[APIRouter]:
    """Import and return the ingest domain's routers.

    Returns:
        The ingest domain's routers.
    """
    from app.domains.ingest.router import router  # noqa: PLC0415
    from app.domains.ingest.sentry_router import router as sentry_router  # noqa: PLC0415

    return [router, sentry_router]


def _query_routers() -> Sequence[APIRouter]:
    """Import and return the query domain's routers.

    Returns:
        The query routes and the retired paths that preceded them.
    """
    from app.domains.query.retired import router as retired_router  # noqa: PLC0415
    from app.domains.query.router import router  # noqa: PLC0415

    return [router, retired_router]


def _billing_routers() -> Sequence[APIRouter]:
    """Import and return the billing domain's routers.

    Returns:
        The billing domain's routers.
    """
    from app.domains.billing.org_usage import org_usage_router  # noqa: PLC0415
    from app.domains.billing.router import router  # noqa: PLC0415

    return [router, org_usage_router]


def _analysis_routers() -> Sequence[APIRouter]:
    """Import and return the analysis domain's routers.

    Returns:
        The analysis domain's routers.
    """
    from app.domains.analysis.router import router  # noqa: PLC0415

    return [router]


def _projects_routers() -> Sequence[APIRouter]:
    """Import and return the projects domain's routers.

    Returns:
        The projects domain's routers.
    """
    from app.domains.projects.router import build_routers  # noqa: PLC0415

    return build_routers()


def _error_groups_routers() -> Sequence[APIRouter]:
    """Import and return the error group domain's routers.

    Returns:
        The error group domain's routers.
    """
    from app.domains.error_groups.router import router  # noqa: PLC0415

    return [router]


def _identity_routers() -> Sequence[APIRouter]:
    """Import and return the identity domain's routers, none while `IDENTITY_ENABLED` is off.

    Returns:
        The identity router, or nothing while the identity routes are switched off.
    """
    settings = get_settings()
    if not settings.identity_enabled:
        return []
    from app.domains.identity.router import build_identity_router  # noqa: PLC0415

    return [build_identity_router(settings)]


def _me_routers() -> Sequence[APIRouter]:
    """Import and return the me domain's routers.

    Returns:
        The `GET /v1/me` router.
    """
    from app.domains.me.router import router  # noqa: PLC0415

    return [router]


def _catalog_routers() -> Sequence[APIRouter]:
    """Import and return the catalog domain's routers.

    Returns:
        The catalog domain's routers.
    """
    from app.domains.catalog.router import router  # noqa: PLC0415

    return [router]


def _saved_search_routers() -> Sequence[APIRouter]:
    """Import and return the saved searches domain's routers.

    Returns:
        The saved searches domain's routers.
    """
    from app.domains.saved_searches.router import router  # noqa: PLC0415

    return [router]


def _alert_rule_routers() -> Sequence[APIRouter]:
    """Import and return the alert rules domain's routers.

    Returns:
        The alert rules domain's routers.
    """
    from app.domains.alert_rules.router import router  # noqa: PLC0415

    return [router]


def _connection_routers() -> Sequence[APIRouter]:
    """Import and return the connections domain's routers.

    Returns:
        The connections domain's routers.
    """
    from app.domains.connections.router import router  # noqa: PLC0415

    return [router]


DOMAINS: Final = composition.DomainRegistry(
    [
        composition.Domain(
            name="status",
            title="Spanwake status",
            load_routers=_status_routers,
            service_name_template=SERVICE_NAME_TEMPLATE,
            repositories=("main",),
        ),
        composition.Domain(
            name="ingest",
            title="Spanwake ingest",
            load_routers=_ingest_routers,
            service_name_template=SERVICE_NAME_TEMPLATE,
        ),
        composition.Domain(
            name="query",
            title="Spanwake query",
            load_routers=_query_routers,
            service_name_template=SERVICE_NAME_TEMPLATE,
        ),
        composition.Domain(
            name="billing",
            title="Spanwake billing",
            load_routers=_billing_routers,
            service_name_template=SERVICE_NAME_TEMPLATE,
        ),
        composition.Domain(
            name="projects",
            title="Spanwake projects",
            load_routers=_projects_routers,
            service_name_template=SERVICE_NAME_TEMPLATE,
        ),
        composition.Domain(
            name="error_groups",
            title="Spanwake error groups",
            load_routers=_error_groups_routers,
            service_name_template=SERVICE_NAME_TEMPLATE,
        ),
        composition.Domain(
            name="identity",
            title="Spanwake identity",
            load_routers=_identity_routers,
            service_name_template=SERVICE_NAME_TEMPLATE,
        ),
        composition.Domain(
            name="me",
            title="Spanwake me",
            load_routers=_me_routers,
            service_name_template=SERVICE_NAME_TEMPLATE,
        ),
        composition.Domain(
            name="catalog",
            title="Spanwake catalog",
            load_routers=_catalog_routers,
            service_name_template=SERVICE_NAME_TEMPLATE,
        ),
        composition.Domain(
            name="saved_searches",
            title="Spanwake saved searches",
            load_routers=_saved_search_routers,
            service_name_template=SERVICE_NAME_TEMPLATE,
        ),
        composition.Domain(
            name="alert_rules",
            title="Spanwake alert rules",
            load_routers=_alert_rule_routers,
            service_name_template=SERVICE_NAME_TEMPLATE,
        ),
        composition.Domain(
            name="connections",
            title="Spanwake connections",
            load_routers=_connection_routers,
            service_name_template=SERVICE_NAME_TEMPLATE,
        ),
        composition.Domain(
            name="analysis",
            title="Spanwake analysis",
            load_routers=_analysis_routers,
            service_name_template=SERVICE_NAME_TEMPLATE,
        ),
    ]
)


def _add_routing_middleware(app: FastAPI, domains: Sequence[composition.Domain]) -> None:
    """Add trailing slash handling, the outermost middleware, once every router is in.

    Args:
        app: The application being built.
        domains: The domains it serves, unused.
    """
    _ = domains
    app.add_middleware(TrailingSlashMiddleware, router=app.router)


def _add_sentry_cors(app: FastAPI, domains: Sequence[composition.Domain]) -> None:
    """Add the Sentry envelope CORS middleware outermost, where apps serve the ingest domain.

    Outermost, so an envelope preflight from any origin is answered before the
    application's own CORS middleware can refuse it.

    Args:
        app: The application being built.
        domains: The domains it serves.
    """
    if any(domain.name == "ingest" for domain in domains):
        from app.domains.ingest.sentry_cors import SentryCorsMiddleware  # noqa: PLC0415

        app.add_middleware(SentryCorsMiddleware)


def build_app(
    domains: Sequence[composition.Domain] | None = None,
    *,
    settings: Settings | None = None,
    title: str = "Spanwake API",
) -> FastAPI:
    """Build one application serving the given domains, every domain by default.

    Args:
        domains: The domains to serve, or None for every registered domain.
        settings: The settings to build with, or None for the process-wide settings.
        title: The OpenAPI title.

    Returns:
        The built FastAPI application.
    """
    resolved = settings if settings is not None else get_settings()
    return composition.build_domain_app(
        list(domains) if domains is not None else list(DOMAINS.values()),
        registry=DOMAINS,
        settings=resolved,
        title=title,
        service_name="spanwake-api",
        after_routers=[_add_routing_middleware, _add_sentry_cors],
        instrument=True,
        version=VERSION,
        redirect_slashes=False,
        error_envelope="detailed",
        include_health=False,
    )
