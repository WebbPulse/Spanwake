"""The saved search routes, under `/v1/orgs/{org_id}/saved-searches`.

Every route resolves the caller's membership of the path's org through `get_org_context`
and reads only that org's partition. Listing and reading need `data:read`. Saving needs
`data:write`. Renaming, editing and deleting need `data:write` and either having saved the
search or `org:manage`, which admins and owners hold.

Shapes, for the console:

- `GET ""` answers a `PagedResponse` of `SavedSearchView`, oldest first, with a total on the
  first page.
- `POST ""` takes `SavedSearchCreate` and answers 201 with the `SavedSearchView`.
- `GET "/{search_id}"` answers one `SavedSearchView`.
- `PATCH "/{search_id}"` takes `SavedSearchUpdate` and answers the updated `SavedSearchView`.
- `DELETE "/{search_id}"` answers 204.

A view's `filter` and `range` are exactly what `POST /v1/orgs/{org_id}/query/logs` takes as `filter` and,
resolved, `time_range`. Timestamps are ISO 8601 UTC strings ending in `Z`.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated, Final

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Response, status
from pydantic import BaseModel
from webbpulse.dynamodb import InvalidStartKey
from webbpulse.listing import PagedResponse
from webbpulse.pagination import PageResult
from webbpulse.tenancy import OrgContext, OrgPermission

from app.domains.projects.dependencies import get_org_context
from app.domains.query.filters import LogFilter  # noqa: TC001
from app.domains.saved_searches.dependencies import Clock, get_clock, get_saved_search_store
from app.domains.saved_searches.models import (
    MAX_SEARCH_PAGE_SIZE,
    SEARCH_ID_PATTERN,
    SEARCH_PAGE_SIZE,
    AbsoluteRange,
    RelativeRange,
    SavedSearch,
    SavedSearchCreate,
    SavedSearchUpdate,
)
from app.domains.saved_searches.store import DynamoSavedSearchStore, new_search_id
from app.identity_bearer import REQUIRES_IDENTITY

PREFIX: Final = "/v1/orgs/{org_id}/saved-searches"
"""Where the saved search routes are mounted."""

NANOS_PER_SECOND: Final = 1_000_000_000
"""Nanoseconds in one second."""

router = APIRouter(prefix=PREFIX, tags=["saved-searches"], dependencies=[REQUIRES_IDENTITY])

SearchId = Annotated[str, Path(pattern=SEARCH_ID_PATTERN)]
"""A saved search id path parameter."""

Store = Annotated[DynamoSavedSearchStore, Depends(get_saved_search_store)]
"""The saved search store."""

Membership = Annotated[OrgContext, Depends(get_org_context)]
"""The caller's membership of the path's org."""

Now = Annotated[Clock, Depends(get_clock)]
"""The clock saved searches are stamped with."""


def _iso(timestamp_unix_nano: int) -> str:
    """Render a Unix nanosecond timestamp as ISO 8601 UTC.

    Args:
        timestamp_unix_nano: The moment.

    Returns:
        The moment, to the millisecond, ending in `Z`.
    """
    moment = datetime.fromtimestamp(timestamp_unix_nano / NANOS_PER_SECOND, tz=UTC)
    return moment.isoformat(timespec="milliseconds").replace("+00:00", "Z")


class SavedSearchView(BaseModel):
    """A saved search.

    Attributes:
        search_id: The id.
        name: The display name.
        filter: The query and filters, as the log search API takes them.
        range: The range, relative or absolute.
        created_by: The user who saved it.
        created_at: When it was saved.
        updated_at: When it last changed.
        can_edit: Whether the caller may rename, edit or delete it.
    """

    search_id: str
    name: str
    filter: LogFilter
    range: RelativeRange | AbsoluteRange
    created_by: str
    created_at: str
    updated_at: str
    can_edit: bool

    @classmethod
    def of(cls, search: SavedSearch, ctx: OrgContext) -> SavedSearchView:
        """Render a saved search for one caller.

        Args:
            search: The saved search.
            ctx: The caller's membership.

        Returns:
            The view.
        """
        return cls(
            search_id=search.search_id,
            name=search.name,
            filter=search.filter,
            range=search.range,
            created_by=search.created_by,
            created_at=_iso(search.created_at_unix_nano),
            updated_at=_iso(search.updated_at_unix_nano),
            can_edit=_may_edit(ctx, search),
        )


def _require(ctx: OrgContext, permission: OrgPermission) -> None:
    """Refuse a caller whose role lacks a permission.

    Args:
        ctx: The caller's membership.
        permission: The permission needed.

    Raises:
        HTTPException: 403 when the role lacks it.
    """
    if not ctx.can(permission):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Your role cannot do this.")


def _may_edit(ctx: OrgContext, search: SavedSearch) -> bool:
    """Decide whether a caller may change a saved search.

    Args:
        ctx: The caller's membership.
        search: The saved search.

    Returns:
        True for a caller with `data:write` who saved it, or who holds `org:manage`.
    """
    return ctx.can("data:write") and (search.created_by == ctx.user_id or ctx.can("org:manage"))


def _not_found() -> HTTPException:
    """Build the answer for a saved search the org does not have.

    Returns:
        A 404.
    """
    return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="No such saved search.")


async def _editable(ctx: OrgContext, store: DynamoSavedSearchStore, search_id: str) -> SavedSearch:
    """Find a saved search the caller may change.

    Args:
        ctx: The caller's membership.
        store: The saved search store.
        search_id: The saved search.

    Returns:
        The saved search.

    Raises:
        HTTPException: 403 when the role cannot write data, 404 when the org has no such search,
            and 403 when the caller neither saved it nor manages the org.
    """
    _require(ctx, "data:write")
    search = await store.get(str(ctx.org_id), search_id)
    if search is None:
        raise _not_found()
    if not _may_edit(ctx, search):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="Only its author or an admin can change this search."
        )
    return search


@router.get("")
async def list_saved_searches(
    *,
    ctx: Membership,
    store: Store,
    cursor: str | None = None,
    limit: Annotated[int, Query(ge=1, le=MAX_SEARCH_PAGE_SIZE)] = SEARCH_PAGE_SIZE,
    include_total: bool = True,
) -> PagedResponse[SavedSearchView]:
    """Read one page of the org's saved searches, oldest first.

    Args:
        ctx: The caller's membership.
        store: The saved search store.
        cursor: The `next_cursor` of the page before.
        limit: The most searches the page holds.
        include_total: Whether the first page counts the list.

    Returns:
        The page, with the list's total on the first page.

    Raises:
        HTTPException: 403 when the role cannot read data, 400 when `cursor` was not issued for
            this org's list.
    """
    _require(ctx, "data:read")
    org_id = str(ctx.org_id)
    try:
        page = await store.list(org_id, cursor=cursor, limit=limit)
    except InvalidStartKey as error:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="The cursor is not valid.") from error
    total = await store.count(org_id) if cursor is None and include_total else None
    views = PageResult(items=[SavedSearchView.of(search, ctx) for search in page.items], next_cursor=page.next_cursor)
    return PagedResponse[SavedSearchView].from_result(
        views, request_cursor=cursor, total=lambda: total, include_total=include_total
    )


@router.post("", status_code=status.HTTP_201_CREATED)
async def create_saved_search(body: SavedSearchCreate, ctx: Membership, store: Store, clock: Now) -> SavedSearchView:
    """Save a search for the whole org.

    Args:
        body: The search.
        ctx: The caller's membership.
        store: The saved search store.
        clock: The clock it is stamped with.

    Returns:
        The saved search.

    Raises:
        HTTPException: 403 when the role cannot write data.
    """
    _require(ctx, "data:write")
    now = clock()
    search = SavedSearch(
        search_id=new_search_id(now),
        org_id=str(ctx.org_id),
        name=body.name,
        filter=body.filter,
        range=body.range,
        created_by=ctx.user_id,
        created_at_unix_nano=now,
        updated_at_unix_nano=now,
    )
    await store.create(search)
    return SavedSearchView.of(search, ctx)


@router.get("/{search_id}")
async def get_saved_search(search_id: SearchId, ctx: Membership, store: Store) -> SavedSearchView:
    """Read one of the org's saved searches.

    Args:
        search_id: The saved search.
        ctx: The caller's membership.
        store: The saved search store.

    Returns:
        The saved search.

    Raises:
        HTTPException: 403 when the role cannot read data, 404 when the org has no such search.
    """
    _require(ctx, "data:read")
    search = await store.get(str(ctx.org_id), search_id)
    if search is None:
        raise _not_found()
    return SavedSearchView.of(search, ctx)


@router.patch("/{search_id}")
async def update_saved_search(
    search_id: SearchId, body: SavedSearchUpdate, ctx: Membership, store: Store, clock: Now
) -> SavedSearchView:
    """Rename or edit one of the org's saved searches.

    Args:
        search_id: The saved search.
        body: The fields to change.
        ctx: The caller's membership.
        store: The saved search store.
        clock: The clock the change is stamped with.

    Returns:
        The updated saved search.

    Raises:
        HTTPException: 403 when the caller may not change it, 404 when the org has no such search.
    """
    search = await _editable(ctx, store, search_id)
    updated = await store.update(
        search, name=body.name, filter_=body.filter, range_=body.range, updated_at_unix_nano=clock()
    )
    if updated is None:
        raise _not_found()
    return SavedSearchView.of(updated, ctx)


@router.delete("/{search_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_saved_search(search_id: SearchId, ctx: Membership, store: Store) -> Response:
    """Delete one of the org's saved searches.

    Args:
        search_id: The saved search.
        ctx: The caller's membership.
        store: The saved search store.

    Returns:
        An empty 204.

    Raises:
        HTTPException: 403 when the caller may not change it, 404 when the org has no such search.
    """
    await _editable(ctx, store, search_id)
    if not await store.delete(str(ctx.org_id), search_id):
        raise _not_found()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
