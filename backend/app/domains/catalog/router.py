"""The catalog route, `GET /v1/orgs/{org_id}/catalog`, which fills the console's pickers.

The route resolves the caller's membership of the path's org through `get_org_context`, needs
`data:read`, and reads only that org's partition.

Shape, for the console: `?kind=service|environment|operation`, and for operations an optional
`service` to list one service's only, answers
`{"items": [CatalogEntryView, ...], "next_cursor": str | null, "total": int | null,
"total_is_lower_bound": bool}` in value order, paged by `cursor` and `limit`. The total is on the
first page only. `last_seen` is ISO 8601 UTC ending in `Z`, accurate to the hour.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated, Final

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel
from webbpulse.dynamodb import InvalidStartKey
from webbpulse.listing import PagedResponse
from webbpulse.pagination import PageResult
from webbpulse.tenancy import OrgContext

from app.domains.catalog.dependencies import Clock, get_catalog_store, get_clock
from app.domains.catalog.models import (
    CATALOG_PAGE_SIZE,
    MAX_CATALOG_PAGE_SIZE,
    MAX_VALUE_BYTES,
    CatalogEntry,
    CatalogKind,
)
from app.domains.catalog.store import NANOS_PER_SECOND, DynamoCatalogStore
from app.domains.projects.dependencies import get_org_context
from app.identity_bearer import REQUIRES_IDENTITY

PREFIX: Final = "/v1/orgs/{org_id}/catalog"
"""Where the catalog route is mounted."""

router = APIRouter(prefix=PREFIX, tags=["catalog"], dependencies=[REQUIRES_IDENTITY])

Store = Annotated[DynamoCatalogStore, Depends(get_catalog_store)]
"""The catalog store."""

Membership = Annotated[OrgContext, Depends(get_org_context)]
"""The caller's membership of the path's org."""


class CatalogEntryView(BaseModel):
    """One distinct value the org's telemetry carried.

    Attributes:
        kind: What the value names.
        value: The value.
        service: The service an operation belongs to, None for services and environments.
        last_seen: When ingest last recorded it, accurate to the hour.
    """

    kind: CatalogKind
    value: str
    service: str | None
    last_seen: str

    @classmethod
    def of(cls, entry: CatalogEntry) -> CatalogEntryView:
        """Render an entry for the API.

        Args:
            entry: The entry.

        Returns:
            The view.
        """
        moment = datetime.fromtimestamp(entry.last_seen_unix_nano / NANOS_PER_SECOND, tz=UTC)
        return cls(
            kind=entry.kind,
            value=entry.value,
            service=entry.service if entry.kind == "operation" else None,
            last_seen=moment.isoformat(timespec="seconds").replace("+00:00", "Z"),
        )


@router.get("", responses={status.HTTP_400_BAD_REQUEST: {"description": "A bad cursor or filter."}})
async def list_catalog(  # noqa: PLR0913
    *,
    ctx: Membership,
    store: Store,
    clock: Annotated[Clock, Depends(get_clock)],
    kind: CatalogKind,
    service: Annotated[str | None, Query(min_length=1, max_length=MAX_VALUE_BYTES)] = None,
    cursor: str | None = None,
    limit: Annotated[int, Query(ge=1, le=MAX_CATALOG_PAGE_SIZE)] = CATALOG_PAGE_SIZE,
    include_total: bool = True,
) -> PagedResponse[CatalogEntryView]:
    """Read one page of the distinct values of one kind the org's telemetry carried recently.

    Args:
        ctx: The caller's membership.
        store: The catalog store.
        clock: The current time, before which expired entries are hidden.
        kind: What to list.
        service: For operations, only this service's.
        cursor: The `next_cursor` of the page before.
        limit: The most entries the page reads.
        include_total: Whether the first page counts the list.

    Returns:
        The page, with the list's total on the first page.

    Raises:
        HTTPException: 403 when the role cannot read data, 400 when `service` is given for a
            kind other than `operation` or `cursor` was not issued for this list.
    """
    if not ctx.can("data:read"):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Your role cannot do this.")
    if service is not None and kind != "operation":
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Only operations filter by service.")
    org_id = str(ctx.org_id)
    now = clock()
    try:
        page = await store.list(org_id, kind=kind, service=service, cursor=cursor, limit=limit, now_unix_nano=now)
    except InvalidStartKey as error:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="The cursor is not valid.") from error
    total = (
        await store.count(org_id, kind=kind, service=service, now_unix_nano=now)
        if cursor is None and include_total
        else None
    )
    views = PageResult(items=[CatalogEntryView.of(entry) for entry in page.items], next_cursor=page.next_cursor)
    return PagedResponse[CatalogEntryView].from_result(
        views,
        request_cursor=cursor,
        total=lambda: total,
        include_total=include_total,
    )
