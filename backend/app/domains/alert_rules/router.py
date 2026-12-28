"""The alert rule routes, under `/v1/orgs/{org_id}/alert-rules`.

Every route resolves the caller's membership of the path's org through `get_org_context` and
touches only that org's partition. Reading needs `data:read`. Creating, editing, muting and
deleting need `org:manage`, which admins and owners hold.

Shapes, for the console:

- `GET ""` answers a `PagedResponse` of `AlertRuleView`, oldest first, with a total on the first page.
- `POST ""` takes `AlertRuleCreate` and answers 201 with the `AlertRuleView`.
- `GET "/{rule_id}"` answers one `AlertRuleView`.
- `PATCH "/{rule_id}"` takes `AlertRuleUpdate` and answers the updated `AlertRuleView`.
- `PUT "/{rule_id}/mute"` takes `AlertRuleMute` and answers the updated `AlertRuleView`; a null
  `muted_until` unmutes.
- `DELETE "/{rule_id}"` answers 204.
- `GET "/{rule_id}/firings"` answers a `PagedResponse` of `AlertFiringView`, newest first.

A refused body is a 422 naming the field, such as `body.condition.error_rate.threshold_percent`.
Timestamps are ISO 8601 UTC strings ending in `Z`.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated, Final

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Response, status
from fastapi.exceptions import RequestValidationError
from pydantic import BaseModel
from webbpulse.dynamodb import InvalidStartKey
from webbpulse.listing import PagedResponse
from webbpulse.pagination import PageResult
from webbpulse.tenancy import OrgContext, OrgPermission

from app.domains.alert_rules.dependencies import Clock, get_alert_rule_store, get_clock
from app.domains.alert_rules.models import (
    MAX_MUTE_DAYS,
    MAX_RULE_PAGE_SIZE,
    RULE_ID_PATTERN,
    RULE_PAGE_SIZE,
    AlertFiring,
    AlertRule,
    AlertRuleCreate,
    AlertRuleMute,
    AlertRuleUpdate,
    RuleCondition,
    RuleScope,
    RuleSinks,
)
from app.domains.alert_rules.store import NANOS_PER_SECOND, DynamoAlertRuleStore, new_time_ordered_id
from app.domains.projects.dependencies import get_org_context
from app.identity_bearer import REQUIRES_IDENTITY

PREFIX: Final = "/v1/orgs/{org_id}/alert-rules"
"""Where the alert rule routes are mounted."""

MAX_MUTE_NANOS: Final = MAX_MUTE_DAYS * 86_400 * NANOS_PER_SECOND
"""The longest mute, in nanoseconds."""

router = APIRouter(prefix=PREFIX, tags=["alert-rules"], dependencies=[REQUIRES_IDENTITY])

RuleId = Annotated[str, Path(pattern=RULE_ID_PATTERN)]
"""An alert rule id path parameter."""

Store = Annotated[DynamoAlertRuleStore, Depends(get_alert_rule_store)]
"""The alert rule store."""

Membership = Annotated[OrgContext, Depends(get_org_context)]
"""The caller's membership of the path's org."""

Now = Annotated[Clock, Depends(get_clock)]
"""The clock rules are stamped with and mutes are judged against."""

Limit = Annotated[int, Query(ge=1, le=MAX_RULE_PAGE_SIZE)]
"""A page size query parameter."""


def _iso(timestamp_unix_nano: int) -> str:
    """Render a Unix nanosecond timestamp as ISO 8601 UTC.

    Args:
        timestamp_unix_nano: The moment.

    Returns:
        The moment, to the millisecond, ending in `Z`.
    """
    moment = datetime.fromtimestamp(timestamp_unix_nano / NANOS_PER_SECOND, tz=UTC)
    return moment.isoformat(timespec="milliseconds").replace("+00:00", "Z")


class AlertRuleView(BaseModel):
    """An alert rule.

    Attributes:
        rule_id: The id.
        name: The display name.
        condition: What makes it fire.
        scope: The telemetry it watches.
        sinks: Where its alerts go.
        muted_until: When its mute ends, or None when it is not muted now.
        created_by: The user who created it.
        created_at: When it was created.
        updated_at: When it last changed.
    """

    rule_id: str
    name: str
    condition: RuleCondition
    scope: RuleScope
    sinks: RuleSinks
    muted_until: str | None
    created_by: str
    created_at: str
    updated_at: str

    @classmethod
    def of(cls, rule: AlertRule, now_unix_nano: int) -> AlertRuleView:
        """Render a rule as it stands now.

        Args:
            rule: The rule.
            now_unix_nano: The current time, past which a mute has ended.

        Returns:
            The view.
        """
        muted = rule.muted_until_unix_nano > now_unix_nano
        return cls(
            rule_id=rule.rule_id,
            name=rule.name,
            condition=rule.condition,
            scope=rule.scope,
            sinks=rule.sinks,
            muted_until=_iso(rule.muted_until_unix_nano) if muted else None,
            created_by=rule.created_by,
            created_at=_iso(rule.created_at_unix_nano),
            updated_at=_iso(rule.updated_at_unix_nano),
        )


class AlertFiringView(BaseModel):
    """One time a rule fired.

    Attributes:
        firing_id: The id.
        summary: One line saying what crossed.
        fired_at: When it fired.
        resolved_at: When it resolved, or None while it is still firing.
    """

    firing_id: str
    summary: str
    fired_at: str
    resolved_at: str | None

    @classmethod
    def of(cls, firing: AlertFiring) -> AlertFiringView:
        """Render a firing.

        Args:
            firing: The firing.

        Returns:
            The view.
        """
        return cls(
            firing_id=firing.firing_id,
            summary=firing.summary,
            fired_at=_iso(firing.fired_at_unix_nano),
            resolved_at=_iso(firing.resolved_at_unix_nano) if firing.resolved_at_unix_nano else None,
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


def _not_found() -> HTTPException:
    """Build the answer for a rule the org does not have.

    Returns:
        A 404.
    """
    return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="No such alert rule.")


def _bad_cursor() -> HTTPException:
    """Build the answer for a cursor issued for another list.

    Returns:
        A 400.
    """
    return HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="The cursor is not valid.")


def _mute_end(body: AlertRuleMute, now_unix_nano: int) -> int:
    """Read when a mute ends.

    Args:
        body: The mute.
        now_unix_nano: The current time.

    Returns:
        The end in Unix nanoseconds, or 0 to unmute.

    Raises:
        RequestValidationError: When the end has passed or is more than `MAX_MUTE_DAYS` away.
    """
    if body.muted_until is None:
        return 0
    end = int(body.muted_until.timestamp()) * NANOS_PER_SECOND
    if not now_unix_nano < end <= now_unix_nano + MAX_MUTE_NANOS:
        raise RequestValidationError(
            [
                {
                    "type": "value_error",
                    "loc": ("body", "muted_until"),
                    "msg": f"muted_until must be in the future and at most {MAX_MUTE_DAYS} days away",
                    "input": body.muted_until.isoformat(),
                }
            ]
        )
    return end


@router.get("")
async def list_alert_rules(  # noqa: PLR0913
    *,
    ctx: Membership,
    store: Store,
    clock: Now,
    cursor: str | None = None,
    limit: Limit = RULE_PAGE_SIZE,
    include_total: bool = True,
) -> PagedResponse[AlertRuleView]:
    """Read one page of the org's alert rules, oldest first.

    Args:
        ctx: The caller's membership.
        store: The alert rule store.
        clock: The clock mutes are judged against.
        cursor: The `next_cursor` of the page before.
        limit: The most rules the page holds.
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
        raise _bad_cursor() from error
    total = await store.count(org_id) if cursor is None and include_total else None
    now = clock()
    views = PageResult(items=[AlertRuleView.of(rule, now) for rule in page.items], next_cursor=page.next_cursor)
    return PagedResponse[AlertRuleView].from_result(
        views, request_cursor=cursor, total=lambda: total, include_total=include_total
    )


@router.post("", status_code=status.HTTP_201_CREATED)
async def create_alert_rule(body: AlertRuleCreate, ctx: Membership, store: Store, clock: Now) -> AlertRuleView:
    """Create an alert rule for the org, unmuted.

    Args:
        body: The rule.
        ctx: The caller's membership.
        store: The alert rule store.
        clock: The clock it is stamped with.

    Returns:
        The created rule.

    Raises:
        HTTPException: 403 when the caller does not manage the org.
    """
    _require(ctx, "org:manage")
    now = clock()
    rule = AlertRule(
        rule_id=new_time_ordered_id(now),
        org_id=str(ctx.org_id),
        name=body.name,
        condition=body.condition,
        scope=body.scope,
        sinks=body.sinks,
        muted_until_unix_nano=0,
        created_by=ctx.user_id,
        created_at_unix_nano=now,
        updated_at_unix_nano=now,
    )
    await store.create(rule)
    return AlertRuleView.of(rule, now)


@router.get("/{rule_id}")
async def get_alert_rule(rule_id: RuleId, ctx: Membership, store: Store, clock: Now) -> AlertRuleView:
    """Read one of the org's alert rules.

    Args:
        rule_id: The rule.
        ctx: The caller's membership.
        store: The alert rule store.
        clock: The clock mutes are judged against.

    Returns:
        The rule.

    Raises:
        HTTPException: 403 when the role cannot read data, 404 when the org has no such rule.
    """
    _require(ctx, "data:read")
    rule = await store.get(str(ctx.org_id), rule_id)
    if rule is None:
        raise _not_found()
    return AlertRuleView.of(rule, clock())


@router.patch("/{rule_id}")
async def update_alert_rule(
    rule_id: RuleId, body: AlertRuleUpdate, ctx: Membership, store: Store, clock: Now
) -> AlertRuleView:
    """Edit one of the org's alert rules, leaving its mute as it is.

    Args:
        rule_id: The rule.
        body: The fields to replace.
        ctx: The caller's membership.
        store: The alert rule store.
        clock: The clock the change is stamped with.

    Returns:
        The updated rule.

    Raises:
        HTTPException: 403 when the caller does not manage the org, 404 when the org has no such rule.
    """
    _require(ctx, "org:manage")
    now = clock()
    rule = await store.update(str(ctx.org_id), rule_id, body, updated_at_unix_nano=now)
    if rule is None:
        raise _not_found()
    return AlertRuleView.of(rule, now)


@router.put("/{rule_id}/mute")
async def mute_alert_rule(
    rule_id: RuleId, body: AlertRuleMute, ctx: Membership, store: Store, clock: Now
) -> AlertRuleView:
    """Mute one of the org's alert rules until a moment, or unmute it.

    Args:
        rule_id: The rule.
        body: When the mute ends, or null to unmute.
        ctx: The caller's membership.
        store: The alert rule store.
        clock: The clock the mute is judged against.

    Returns:
        The updated rule.

    Raises:
        HTTPException: 403 when the caller does not manage the org, 404 when the org has no such rule.
    """
    _require(ctx, "org:manage")
    now = clock()
    rule = await store.mute(
        str(ctx.org_id), rule_id, muted_until_unix_nano=_mute_end(body, now), updated_at_unix_nano=now
    )
    if rule is None:
        raise _not_found()
    return AlertRuleView.of(rule, now)


@router.delete("/{rule_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_alert_rule(rule_id: RuleId, ctx: Membership, store: Store) -> Response:
    """Delete one of the org's alert rules.

    Args:
        rule_id: The rule.
        ctx: The caller's membership.
        store: The alert rule store.

    Returns:
        An empty 204.

    Raises:
        HTTPException: 403 when the caller does not manage the org, 404 when the org has no such rule.
    """
    _require(ctx, "org:manage")
    if not await store.delete(str(ctx.org_id), rule_id):
        raise _not_found()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/{rule_id}/firings")
async def list_alert_rule_firings(  # noqa: PLR0913
    *,
    rule_id: RuleId,
    ctx: Membership,
    store: Store,
    cursor: str | None = None,
    limit: Limit = RULE_PAGE_SIZE,
    include_total: bool = True,
) -> PagedResponse[AlertFiringView]:
    """Read one page of a rule's firings from the last 90 days, newest first.

    Args:
        rule_id: The rule.
        ctx: The caller's membership.
        store: The alert rule store.
        cursor: The `next_cursor` of the page before.
        limit: The most firings the page holds.
        include_total: Whether the first page counts the list.

    Returns:
        The page, with the list's total on the first page.

    Raises:
        HTTPException: 403 when the role cannot read data, 404 when the org has no such rule, 400
            when `cursor` was not issued for this rule's firings.
    """
    _require(ctx, "data:read")
    org_id = str(ctx.org_id)
    if await store.get(org_id, rule_id) is None:
        raise _not_found()
    try:
        page = await store.list_firings(org_id, rule_id, cursor=cursor, limit=limit)
    except InvalidStartKey as error:
        raise _bad_cursor() from error
    total = await store.count_firings(org_id, rule_id) if cursor is None and include_total else None
    views = PageResult(items=[AlertFiringView.of(firing) for firing in page.items], next_cursor=page.next_cursor)
    return PagedResponse[AlertFiringView].from_result(
        views, request_cursor=cursor, total=lambda: total, include_total=include_total
    )
