"""Finishing the deletion of orgs that are already closed.

`DELETE /v1/orgs/{org_id}` closes an org and then finishes its deletion. When that stops part way, the
sweep finishes it later from the marker closing left behind. Nothing here starts a deletion: an org in
any status but `deleting` keeps its keys, its projects and its status. Stored telemetry is untouched.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Final, TypedDict

from webbpulse.dynamodb import now_iso
from webbpulse.logging import get_logger
from webbpulse.tenancy import parse_org_id

if TYPE_CHECKING:
    from webbpulse.identity.api_keys import ApiKeyStore
    from webbpulse.tenancy import OrgId

    from app.domains.projects.org_closure import OrgClosure
    from app.domains.projects.ports import ProjectStore

SWEEP_AGE: Final = timedelta(minutes=5)
"""How long after a deletion started the sweep takes it over from the request that started it."""

SWEEPER_ACTOR: Final = "system:org-deletion-sweeper"
"""The actor the audit log names for a deletion the sweep finished."""

logger: Final = get_logger(__name__)
"""This module's logger."""


class SweepSummary(TypedDict):
    """What one sweep did.

    Attributes:
        finished: Deletions no longer pending: completed by this sweep, or found already complete.
        waiting: Deletions too recent to take over.
        failed: Deletions left as they were after an error, for the next sweep.
    """

    finished: int
    waiting: int
    failed: int


class OrgDeletion:
    """Finishes deletions that a request already started."""

    def __init__(self, *, closure: OrgClosure, keys: ApiKeyStore, projects: ProjectStore) -> None:
        """Bind to the stores a deletion writes.

        Args:
            closure: The org's status and deletion marker.
            keys: The store holding every project's ingest keys.
            projects: The project store.
        """
        self._closure = closure
        self._keys = keys
        self._projects = projects

    async def finish(self, org_id: OrgId, *, actor: str) -> None:
        """Revoke a closed org's ingest keys, mark its projects deleted, then mark it deleted.

        Safe to repeat and to run twice at once. An org that is already deleted is left as it is.

        Args:
            org_id: The org.
            actor: Who the audit log names as finishing the deletion.

        Raises:
            OrgNotDeletingError: When the org is neither deleting nor deleted.
        """
        if not await self._closure.is_unfinished(org_id):
            return
        revoked = await asyncio.to_thread(self._keys.revoke_all_for_tenant, org_id)
        marked = await self._projects.mark_all_deleted(org_id, deleted_at=now_iso())
        if not await self._closure.complete(org_id):
            logger.info("Org was already deleted by a concurrent request", extra={"org_id": org_id})
            return
        logger.info(
            "Org deleted",
            extra={
                "audit": True,
                "org_id": org_id,
                "actor": actor,
                "keys_revoked": revoked,
                "projects_deleted": marked,
            },
        )

    async def sweep(self, now: datetime) -> SweepSummary:
        """Finish every deletion that has been pending for at least `SWEEP_AGE`.

        An error on one org is logged and leaves its marker for the next sweep; the others still run.

        Args:
            now: The current time, timezone-aware.

        Returns:
            How many deletions finished, are still too recent, and failed.
        """
        summary = SweepSummary(finished=0, waiting=0, failed=0)
        for marker in await self._closure.unfinished():
            try:
                if now - datetime.fromisoformat(marker.started_at) < SWEEP_AGE:
                    summary["waiting"] += 1
                    continue
                await self.finish(parse_org_id(marker.org_id), actor=SWEEPER_ACTOR)
            except Exception:
                logger.exception(
                    "Org deletion could not be finished",
                    extra={"org_id": marker.org_id, "started_at": marker.started_at},
                )
                summary["failed"] += 1
            else:
                summary["finished"] += 1
        return summary
