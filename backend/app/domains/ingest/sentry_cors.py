"""CORS for the Sentry envelope route, which browser SDKs on any origin post to.

The application's own CORS middleware allows only Spanwake's origins, so this middleware
sits outside it and answers the envelope path itself: preflights are answered here, and
every envelope response is marked readable from any origin with the rate limit headers
exposed. No credentials are involved, so `*` is safe.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Final

from starlette.datastructures import Headers, MutableHeaders
from starlette.responses import Response

if TYPE_CHECKING:
    from starlette.types import ASGIApp, Message, Receive, Scope, Send

ENVELOPE_PATH_PATTERN: Final = re.compile(r"/api/[^/]+/envelope/?")
"""The envelope path, with or without its trailing slash."""

RESPONSE_HEADERS: Final = {
    "Access-Control-Allow-Origin": "*",
    "Access-Control-Expose-Headers": "x-sentry-rate-limits, retry-after, x-sentry-error",
}
"""The headers every envelope response carries."""

ALLOWED_METHODS: Final = "POST, OPTIONS"
"""The methods a preflight is told the envelope path accepts."""

DEFAULT_ALLOWED_HEADERS: Final = "content-type, x-sentry-auth"
"""The request headers allowed when a preflight does not name any."""

PREFLIGHT_MAX_AGE_SECONDS: Final = "3600"
"""How long a browser may cache a preflight answer."""


class SentryCorsMiddleware:
    """Answers CORS for the envelope path from any origin, leaving every other path alone."""

    def __init__(self, app: ASGIApp) -> None:
        """Wrap the application.

        Args:
            app: The ASGI application inside this middleware.
        """
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Answer an envelope preflight, or add the CORS headers to an envelope response.

        Args:
            scope: The ASGI connection scope.
            receive: The ASGI receive channel.
            send: The ASGI send channel.
        """
        if scope["type"] != "http" or not ENVELOPE_PATH_PATTERN.fullmatch(scope["path"]):
            await self.app(scope, receive, send)
            return
        if scope["method"] == "OPTIONS":
            requested = Headers(scope=scope).get("access-control-request-headers", "")
            response = Response(
                status_code=200,
                headers={
                    **RESPONSE_HEADERS,
                    "Access-Control-Allow-Methods": ALLOWED_METHODS,
                    "Access-Control-Allow-Headers": requested or DEFAULT_ALLOWED_HEADERS,
                    "Access-Control-Max-Age": PREFLIGHT_MAX_AGE_SECONDS,
                },
            )
            await response(scope, receive, send)
            return

        async def send_with_cors(message: Message) -> None:
            """Add the CORS headers to the response start, replacing any already set.

            Args:
                message: The ASGI message being sent.
            """
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                for name, value in RESPONSE_HEADERS.items():
                    headers[name] = value
            await send(message)

        await self.app(scope, receive, send_with_cors)
