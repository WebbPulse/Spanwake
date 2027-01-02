"""The API as the local e2e stack serves it, with the gateway's token check done in process.

Deployed, API Gateway verifies the access token before the function sees the request. A local stack
has no gateway, so this module wraps the application in the shared `LocalAuthorizerMiddleware`.

It lives beside the suite rather than in `app`, so no release zip carries it, and importing it
anywhere but on a local stack fails instead of serving.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

from webbpulse.identity import LocalAuthorizerMiddleware

from app.domains.identity.router import build_identity_settings
from app.settings import Settings, get_settings
from app.wiring import build_app

if TYPE_CHECKING:
    from webbpulse.identity import IdentitySettings

LOCAL: Final = "local"
"""The one environment this module serves."""


class NotLocalError(RuntimeError):
    """The local stack's application was asked for outside a local stack."""


def build_local_app(settings: Settings, identity_settings: IdentitySettings) -> LocalAuthorizerMiddleware:
    """Build the API behind the in-process token check.

    Args:
        settings: The application settings.
        identity_settings: The issuer settings, which name an environment of their own.

    Returns:
        The ASGI application.

    Raises:
        NotLocalError: When the application's environment is not local.
        ValueError: When the issuer's environment is not local.
    """
    if settings.environment != LOCAL:
        msg = f"The local e2e application refuses environment {settings.environment!r}."
        raise NotLocalError(msg)
    return LocalAuthorizerMiddleware(build_app(settings=settings), identity_settings)


app = build_local_app(get_settings(), build_identity_settings())
