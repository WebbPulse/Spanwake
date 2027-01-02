"""Outbound HTTP for connections: the shared SSRF-safe client, and the one way its failures are told.

A failure carries a fixed code and at most a status. It never carries a URL, a body or the
underlying error's text, any of which could hold a credential.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final, Literal

import httpx
from webbpulse.http.safe_client import UnsafeDestination, async_safe_client, vet_url

if TYPE_CHECKING:
    from collections.abc import Mapping

DEADLINE_SECONDS: Final = 5.0
"""The longest one request may take; a route makes at most two or three inside the function's 15."""

MAX_RESPONSE_BYTES: Final = 65_536
"""The most bytes read of any answer."""

ClientFactory = Callable[[], httpx.AsyncClient]
"""Builds a client for one request."""

UrlVetter = Callable[[str], object]
"""Refuses a URL that is not public https by raising `UnsafeDestination`."""

OutboundCode = Literal["blocked_address", "unreachable", "credential_rejected", "unexpected_response"]
"""What went wrong with a request."""


class OutboundError(Exception):
    """A request to a connected service failed.

    Attributes:
        code: What went wrong.
        http_status: The status the service answered with, when it answered.
    """

    def __init__(self, code: OutboundCode, http_status: int | None = None) -> None:
        """Describe the failure.

        Args:
            code: What went wrong.
            http_status: The status the service answered with, when it answered.
        """
        super().__init__(code)
        self.code: OutboundCode = code
        self.http_status = http_status


def safe_http_client() -> httpx.AsyncClient:
    """Build a client that only reaches public https addresses and follows no redirect.

    Returns:
        The client.
    """
    return async_safe_client(max_bytes=MAX_RESPONSE_BYTES, deadline_seconds=DEADLINE_SECONDS)


@dataclass(frozen=True, slots=True)
class Outbound:
    """Sends requests to connected services.

    Attributes:
        client: Builds the HTTP client.
        vet: Checks a webhook URL when it is saved.
    """

    client: ClientFactory = safe_http_client
    vet: UrlVetter = vet_url

    async def post(
        self,
        url: str,
        *,
        headers: Mapping[str, str] | None = None,
        form: Mapping[str, str] | None = None,
        json: Mapping[str, object] | None = None,
        content: bytes | None = None,
    ) -> httpx.Response:
        """Post to a service and return its answer, whatever the status.

        Args:
            url: Where to post.
            headers: Extra headers.
            form: A form body.
            json: A JSON body.
            content: A raw body.

        Returns:
            The answer.

        Raises:
            OutboundError: When the address is not public or no complete answer came.
        """
        failure: OutboundError
        try:
            async with self.client() as client:
                return await client.post(url, headers=headers, data=form, json=json, content=content)
        except UnsafeDestination as error:
            failure = OutboundError("unreachable" if error.category == "dns_failure" else "blocked_address")
        except httpx.HTTPError:
            failure = OutboundError("unreachable")
        raise failure
