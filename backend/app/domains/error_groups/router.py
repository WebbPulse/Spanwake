"""The error group routes, under `/v1/orgs/{org_id}/error-groups`.

Every route resolves the caller's membership of the path's org through `get_org_context`
and reads only that org's partition. Reading needs `data:read`; changing a group's state
needs `data:write`.

Shapes, for the console:

- `GET ""` answers `{"items": [ErrorGroupView, ...], "next_cursor": str | null, "total": int | null,
  "total_is_lower_bound": bool}`, ordered by `sort` (`last_seen` or `event_count`) and `order`
  (`desc` or `asc`), paged by `cursor` and `limit`. The optional `project_id`, `state`, `service`
  and `environment` filters combine. The total is on the first page only, and
  `include_total=false` skips it.
- `GET "/{group_id}"` answers one `ErrorGroupDetailView`: an `ErrorGroupView` with
  `release_counts` and `environment_counts`, each `{"values": [{"value", "count", "last_seen"}, ...],
  "other": int}`, most occurrences first.
- `PATCH "/{group_id}"` takes `{"state": "unresolved" | "resolved" | "ignored"}` and answers the
  updated `ErrorGroupView`.
- `GET "/{group_id}/hourly"` answers `HourlyCountsView`, one zero-filled bucket per UTC hour for
  the last `hours` hours, oldest first, for the sparkline.

Timestamps are ISO 8601 UTC strings ending in `Z`.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Annotated, Final

from fastapi import APIRouter, Depends, HTTPException, Path, Query, status
from pydantic import BaseModel
from webbpulse.dynamodb import InvalidStartKey
from webbpulse.listing import PagedResponse
from webbpulse.pagination import PageResult
from webbpulse.tenancy import OrgContext

from app.domains.catalog.models import MAX_VALUE_BYTES
from app.domains.error_groups.dependencies import Clock, get_clock, get_error_group_store
from app.domains.error_groups.grouping import NANOS_PER_SECOND, hour_bucket
from app.domains.error_groups.models import (
    GROUP_PAGE_SIZE,
    MAX_GROUP_PAGE_SIZE,
    ErrorGroup,
    ErrorSample,
    ErrorSignal,
    GroupFilters,
    GroupSort,
    GroupState,
    GroupTallies,
    SampleFrame,
    SortOrder,
    Tally,
)
from app.domains.error_groups.ports import ErrorGroupStore
from app.domains.error_groups.store import HOURLY_RETENTION_DAYS
from app.domains.projects.dependencies import get_org_context
from app.identity_bearer import REQUIRES_IDENTITY

if TYPE_CHECKING:
    from collections.abc import Mapping

    from webbpulse.tenancy import OrgPermission

PREFIX: Final = "/v1/orgs/{org_id}/error-groups"
"""Where the error group routes are mounted."""

GROUP_ID_PATTERN: Final = r"^[0-9a-f]{32}$"
"""A group id: 32 lower-case hex characters."""

DEFAULT_HOURS: Final = 24
"""The default sparkline window."""

MAX_HOURS: Final = (HOURLY_RETENTION_DAYS - 1) * 24
"""The longest sparkline window, inside the hourly counts' retention."""

router = APIRouter(prefix=PREFIX, tags=["error-groups"], dependencies=[REQUIRES_IDENTITY])

GroupId = Annotated[str, Path(pattern=GROUP_ID_PATTERN)]
"""A group id path parameter."""

Store = Annotated[ErrorGroupStore, Depends(get_error_group_store)]
"""The error group store."""

Membership = Annotated[OrgContext, Depends(get_org_context)]
"""The caller's membership of the path's org."""


def _iso(timestamp_unix_nano: int) -> str:
    """Render a Unix nanosecond timestamp as ISO 8601 UTC.

    Args:
        timestamp_unix_nano: The moment.

    Returns:
        The moment, to the millisecond, ending in `Z`.
    """
    moment = datetime.fromtimestamp(timestamp_unix_nano / NANOS_PER_SECOND, tz=UTC)
    return moment.isoformat(timespec="milliseconds").replace("+00:00", "Z")


class SampleFrameView(BaseModel):
    """One stack frame.

    Attributes:
        module: The normalised module, or empty.
        function: The function name, `<anonymous>` when the frame has none.
        filename: The file as the stack trace named it, or empty.
        lineno: The line, or null when unknown.
        in_app: Whether the frame is the application's own code.
    """

    module: str
    function: str
    filename: str
    lineno: int | None
    in_app: bool

    @classmethod
    def of(cls, frame: SampleFrame) -> SampleFrameView:
        """Render a frame for the API.

        Args:
            frame: The frame.

        Returns:
            The view.
        """
        return cls(
            module=frame.module,
            function=frame.function,
            filename=frame.filename,
            lineno=frame.lineno,
            in_app=frame.in_app,
        )


class ErrorSampleView(BaseModel):
    """The latest event a group saw.

    Attributes:
        timestamp: When it happened.
        trace_id: Its trace id, or empty.
        span_id: Its span id, or empty.
        service: The emitting service.
        environment: The deployment environment, or empty.
        release: The release, or empty.
        message: Its message, cut to 2 KiB.
        stacktrace: Its stack trace, cut to 2 KiB around the frame that raised, or empty.
        event_id: Its Sentry event id, or empty.
        frames: Its innermost stack frames, at most 30, innermost first.
        tags: Its Sentry tags, at most 50.
    """

    timestamp: str
    trace_id: str
    span_id: str
    service: str
    environment: str
    release: str
    message: str
    stacktrace: str
    event_id: str
    frames: list[SampleFrameView]
    tags: dict[str, str]

    @classmethod
    def of(cls, sample: ErrorSample) -> ErrorSampleView:
        """Render a sample for the API.

        Args:
            sample: The sample.

        Returns:
            The view.
        """
        return cls(
            timestamp=_iso(sample.timestamp_unix_nano),
            trace_id=sample.trace_id,
            span_id=sample.span_id,
            service=sample.service,
            environment=sample.environment,
            release=sample.release,
            message=sample.message,
            stacktrace=sample.stacktrace,
            event_id=sample.event_id,
            frames=[SampleFrameView.of(frame) for frame in sample.frames],
            tags=sample.tags,
        )


class ErrorGroupView(BaseModel):
    """An error group.

    Attributes:
        group_id: The fingerprint, 32 hex characters.
        project_id: The owning project.
        signal: Whether its latest event was a log or a span.
        exception_type: The latest exception type, or empty.
        title: A one-line summary.
        culprit: Where it was raised, or empty.
        state: `unresolved`, `resolved` or `ignored`.
        event_count: Every occurrence counted.
        first_seen: The earliest occurrence.
        last_seen: The latest occurrence.
        state_changed_at: When its state last changed.
        sample: The latest occurrence.
        services: Every service it was seen in, which the `service` filter matches.
        environments: Every environment it was seen in, which the `environment` filter matches.
    """

    group_id: str
    project_id: str
    signal: ErrorSignal
    exception_type: str
    title: str
    culprit: str
    state: GroupState
    event_count: int
    first_seen: str
    last_seen: str
    state_changed_at: str
    sample: ErrorSampleView
    services: list[str]
    environments: list[str]

    @classmethod
    def of(cls, group: ErrorGroup) -> ErrorGroupView:
        """Render a group for the API.

        Args:
            group: The group.

        Returns:
            The view.
        """
        return cls(
            group_id=group.group_id,
            project_id=group.project_id,
            signal=group.signal,
            exception_type=group.exception_type,
            title=group.title,
            culprit=group.culprit,
            state=group.state,
            event_count=group.event_count,
            first_seen=_iso(group.first_seen_unix_nano),
            last_seen=_iso(group.last_seen_unix_nano),
            state_changed_at=_iso(group.state_changed_at_unix_nano),
            sample=ErrorSampleView.of(group.sample),
            services=list(group.services),
            environments=list(group.environments),
        )


class ValueCount(BaseModel):
    """How often a group was seen in one release or environment.

    Attributes:
        value: The release or environment.
        count: The occurrences.
        last_seen: The latest occurrence.
    """

    value: str
    count: int
    last_seen: str


class ValueCountsView(BaseModel):
    """A group's occurrences split by release or by environment.

    Attributes:
        values: Each one kept, most occurrences first, at most about 100.
        other: The group's occurrences not in `values`: those that named none, those past the
            cap, and those from before counting began.
    """

    values: list[ValueCount]
    other: int

    @classmethod
    def of(cls, tallies: Mapping[str, Tally], event_count: int) -> ValueCountsView:
        """Render one dimension of a group's counts for the API.

        Args:
            tallies: The counts, in the order to show them.
            event_count: Every occurrence of the group.

        Returns:
            The view.
        """
        return cls(
            values=[
                ValueCount(value=value, count=tally.count, last_seen=_iso(tally.last_seen_unix_nano))
                for value, tally in tallies.items()
            ],
            other=max(0, event_count - sum(tally.count for tally in tallies.values())),
        )


class ErrorGroupDetailView(ErrorGroupView):
    """An error group with its occurrences per release and per environment.

    Attributes:
        release_counts: Its occurrences per release.
        environment_counts: Its occurrences per environment.
    """

    release_counts: ValueCountsView
    environment_counts: ValueCountsView

    @classmethod
    def detail(cls, group: ErrorGroup, tallies: GroupTallies) -> ErrorGroupDetailView:
        """Render a group and its counts for the API.

        Args:
            group: The group.
            tallies: Its counts.

        Returns:
            The view.
        """
        return cls(
            **dict(ErrorGroupView.of(group)),
            release_counts=ValueCountsView.of(tallies.releases, group.event_count),
            environment_counts=ValueCountsView.of(tallies.environments, group.event_count),
        )


class GroupStateRequest(BaseModel):
    """A request to move a group to a triage state.

    Attributes:
        state: The new state.
    """

    state: GroupState


class HourlyBucket(BaseModel):
    """One hour of a group's sparkline.

    Attributes:
        hour: The hour's start, ISO 8601 UTC.
        count: The occurrences in it.
    """

    hour: str
    count: int


class HourlyCountsView(BaseModel):
    """A group's occurrences per hour.

    Attributes:
        group_id: The group.
        hours: One bucket per hour of the window, oldest first, zero where nothing happened.
    """

    group_id: str
    hours: list[HourlyBucket]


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


def _not_found() -> HTTPException:
    """Build the answer for a group the org does not have.

    Returns:
        A 404.
    """
    return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="No such error group.")


@router.get("", responses={status.HTTP_400_BAD_REQUEST: {"description": "A bad cursor."}})
async def list_error_groups(  # noqa: PLR0913
    *,
    ctx: Membership,
    store: Store,
    project_id: str | None = None,
    state: GroupState | None = None,
    service: Annotated[str | None, Query(min_length=1, max_length=MAX_VALUE_BYTES)] = None,
    environment: Annotated[str | None, Query(min_length=1, max_length=MAX_VALUE_BYTES)] = None,
    sort: GroupSort = "last_seen",
    order: SortOrder = "desc",
    cursor: str | None = None,
    limit: Annotated[int, Query(ge=1, le=MAX_GROUP_PAGE_SIZE)] = GROUP_PAGE_SIZE,
    include_total: bool = True,
) -> PagedResponse[ErrorGroupView]:
    """Read one sorted, filtered page of the org's error groups.

    Args:
        ctx: The caller's membership.
        store: The error group store.
        project_id: Only this project's groups.
        state: Only groups in this state.
        service: Only groups ever seen in this service.
        environment: Only groups ever seen in this environment; with `service`, seen in both at once.
        sort: What the list is ordered by.
        order: Which end of the order comes first.
        cursor: The `next_cursor` of the page before.
        limit: The most groups the page holds.
        include_total: Whether the first page counts the list.

    Returns:
        The page and the cursor for the next, None at the end, with the total on the first page.

    Raises:
        HTTPException: 400 when `cursor` was not issued for this org, order and set of filters.
    """
    _require(ctx, "data:read")
    org_id = str(ctx.org_id)
    filters = GroupFilters(project_id=project_id, state=state, service=service, environment=environment)
    try:
        page = await store.list(org_id, filters=filters, sort=sort, order=order, cursor=cursor, limit=limit)
    except InvalidStartKey as error:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="The cursor is not valid.") from error
    total = await store.count(org_id, filters=filters) if cursor is None and include_total else None
    return PagedResponse[ErrorGroupView].from_result(
        PageResult(items=[ErrorGroupView.of(group) for group in page.items], next_cursor=page.next_cursor),
        request_cursor=cursor,
        total=lambda: total,
        include_total=include_total,
    )


@router.get("/{group_id}", responses={status.HTTP_404_NOT_FOUND: {"description": "No such error group."}})
async def get_error_group(group_id: GroupId, ctx: Membership, store: Store) -> ErrorGroupDetailView:
    """Read one of the org's error groups, with its occurrences per release and environment.

    Args:
        group_id: The group.
        ctx: The caller's membership.
        store: The error group store.

    Returns:
        The group.

    Raises:
        HTTPException: 404 when the org has no such group.
    """
    _require(ctx, "data:read")
    org_id = str(ctx.org_id)
    group = await store.get(org_id, group_id)
    if group is None:
        raise _not_found()
    return ErrorGroupDetailView.detail(group, await store.tallies(org_id, group_id))


@router.patch("/{group_id}", responses={status.HTTP_404_NOT_FOUND: {"description": "No such error group."}})
async def update_error_group(
    group_id: GroupId, body: GroupStateRequest, ctx: Membership, store: Store
) -> ErrorGroupView:
    """Move one of the org's error groups to a triage state.

    Args:
        group_id: The group.
        body: The new state.
        ctx: The caller's membership.
        store: The error group store.

    Returns:
        The updated group.

    Raises:
        HTTPException: 404 when the org has no such group.
    """
    _require(ctx, "data:write")
    group = await store.set_state(str(ctx.org_id), group_id, body.state)
    if group is None:
        raise _not_found()
    return ErrorGroupView.of(group)


@router.get("/{group_id}/hourly", responses={status.HTTP_404_NOT_FOUND: {"description": "No such error group."}})
async def error_group_hourly(
    group_id: GroupId,
    ctx: Membership,
    store: Store,
    clock: Annotated[Clock, Depends(get_clock)],
    hours: Annotated[int, Query(ge=1, le=MAX_HOURS)] = DEFAULT_HOURS,
) -> HourlyCountsView:
    """Read one of the org's error groups' occurrences per hour.

    Args:
        group_id: The group.
        ctx: The caller's membership.
        store: The error group store.
        clock: The clock the window ends at.
        hours: How many hours the window spans, the current one included.

    Returns:
        One bucket per hour, oldest first.

    Raises:
        HTTPException: 404 when the org has no such group.
    """
    _require(ctx, "data:read")
    org_id = str(ctx.org_id)
    if await store.get(org_id, group_id) is None:
        raise _not_found()
    now = datetime.fromtimestamp(clock() // NANOS_PER_SECOND, tz=UTC).replace(minute=0, second=0, microsecond=0)
    window = [now - timedelta(hours=offset) for offset in range(hours - 1, -1, -1)]
    since = hour_bucket(int(window[0].timestamp()) * NANOS_PER_SECOND)
    counts = {count.hour: count.count for count in await store.hourly(org_id, group_id, since_hour=since)}
    return HourlyCountsView(
        group_id=group_id,
        hours=[
            HourlyBucket(
                hour=start.isoformat().replace("+00:00", "Z"),
                count=counts.get(f"{start:%Y-%m-%dT%H}", 0),
            )
            for start in window
        ],
    )
