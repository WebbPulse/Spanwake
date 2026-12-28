"""The org deletion sweeper's entrypoint, the zip's `app.org_deletion_lambda.handler`.

A schedule invokes it to finish org deletions that stopped part way. It ignores the event, so no input
can name an org to delete: it only takes orgs whose own deletion already closed them.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Final

from webbpulse.logging import configure_logging, get_logger

from app.domains.projects.dependencies import get_org_deletion
from app.settings import get_settings

if TYPE_CHECKING:
    from collections.abc import Mapping

    from app.domains.projects.org_deletion import SweepSummary

SERVICE_NAME: Final = "spanwake-org-deletion"
"""The service name the function's logs carry."""

logger: Final = get_logger(__name__)
"""This module's logger."""


class SweepIncompleteError(RuntimeError):
    """At least one org's deletion could not be finished."""


def handler(_event: Mapping[str, object], _context: object) -> SweepSummary:
    """Finish the org deletions that stopped part way.

    Args:
        _event: The schedule's input, ignored.
        _context: The invocation's Lambda context, unused.

    Returns:
        The sweep's summary.

    Raises:
        SweepIncompleteError: When any deletion failed, after every other one was tried, so that the
            invocation counts as an error.
    """
    configure_logging(service=SERVICE_NAME, environment=get_settings().environment)
    summary = asyncio.run(get_org_deletion().sweep(datetime.now(UTC)))
    logger.info("org deletion sweep finished", extra={"summary": summary})
    if summary["failed"]:
        message = f"{summary['failed']} org deletions could not be finished"
        raise SweepIncompleteError(message)
    return summary
