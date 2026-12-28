"""The DynamoDB alert rule store, on the single main table.

Everything lives under the owning org's partition, `ORG#<org_id>`, and every method takes the org,
so no read or write can reach another org's rules. A rule is `ALERT_RULE#<rule_id>` and a firing is
`ALERT_FIRING#<rule_id>#<firing_id>`. Ids start with their time in milliseconds, so rules read
oldest first and firings newest first. Conditions, scopes and sinks are stored as the JSON of their
models and validated again when read.
"""

from __future__ import annotations

import asyncio
import secrets
from decimal import Decimal
from typing import TYPE_CHECKING, Final

from boto3.dynamodb.conditions import Attr, Key
from pydantic import TypeAdapter
from webbpulse.dynamodb import ConditionFailed, decode_start_key, encode_start_key
from webbpulse.listing import ListTotal, count_within_budget
from webbpulse.pagination import PageResult

from app.db import TTL_ATTRIBUTE
from app.domains.alert_rules.models import (
    AlertFiring,
    AlertRule,
    AlertRuleUpdate,
    Condition,
    RuleCondition,
    RuleScope,
    RuleSinks,
    Sink,
)

if TYPE_CHECKING:
    from collections.abc import Mapping

    from webbpulse.dynamodb import Repository

RULE_PREFIX: Final = "ALERT_RULE#"
"""The sort key prefix every alert rule shares."""

FIRING_PREFIX: Final = "ALERT_FIRING#"
"""The sort key prefix every firing shares."""

COUNT_PAGE_BUDGET: Final = 5
"""The most count pages a first list page reads for its total before answering a lower bound."""

FIRING_RETENTION_SECONDS: Final = 90 * 86_400
"""How long a firing is kept, 90 days."""

NANOS_PER_MILLISECOND: Final = 1_000_000
"""Nanoseconds in one millisecond."""

NANOS_PER_SECOND: Final = 1_000_000_000
"""Nanoseconds in one second."""

_CONDITION: Final[TypeAdapter[Condition]] = TypeAdapter(RuleCondition)
"""Reads and writes a stored condition."""

_SINKS: Final[TypeAdapter[tuple[Sink, ...]]] = TypeAdapter(RuleSinks)
"""Reads and writes a rule's stored sinks."""


def org_pk(org_id: str) -> str:
    """Build the partition key every item of an org shares.

    Args:
        org_id: The org.

    Returns:
        The partition key.
    """
    return f"ORG#{org_id}"


def rule_key(org_id: str, rule_id: str) -> dict[str, str]:
    """Build an alert rule's item key.

    Args:
        org_id: The org.
        rule_id: The rule.

    Returns:
        The key.
    """
    return {"PK": org_pk(org_id), "SK": f"{RULE_PREFIX}{rule_id}"}


def firing_prefix(rule_id: str) -> str:
    """Build the sort key prefix one rule's firings share.

    Args:
        rule_id: The rule.

    Returns:
        The prefix.
    """
    return f"{FIRING_PREFIX}{rule_id}#"


def new_time_ordered_id(at_unix_nano: int) -> str:
    """Mint an id for a rule or firing that sorts by time.

    Args:
        at_unix_nano: When the rule was created or fired.

    Returns:
        12 hex characters of milliseconds then 20 random hex characters.
    """
    return f"{at_unix_nano // NANOS_PER_MILLISECOND:012x}{secrets.token_hex(10)}"


def _as_int(value: object) -> int:
    """Read a DynamoDB number, which the resource layer returns as a Decimal.

    Args:
        value: The attribute value.

    Returns:
        The integer, 0 when the attribute is not a number.
    """
    if isinstance(value, bool) or not isinstance(value, (int, Decimal)):
        return 0
    return int(value)


def _rule_from(item: Mapping[str, object]) -> AlertRule:
    """Decode an alert rule item.

    Args:
        item: The item.

    Returns:
        The rule.
    """
    return AlertRule(
        rule_id=str(item["SK"]).removeprefix(RULE_PREFIX),
        org_id=str(item["PK"]).removeprefix("ORG#"),
        name=str(item["name"]),
        condition=_CONDITION.validate_json(str(item["condition"])),
        scope=RuleScope.model_validate_json(str(item["scope"])),
        sinks=_SINKS.validate_json(str(item["sinks"])),
        muted_until_unix_nano=_as_int(item.get("muted_until_unix_nano")),
        created_by=str(item["created_by"]),
        created_at_unix_nano=_as_int(item["created_at_unix_nano"]),
        updated_at_unix_nano=_as_int(item["updated_at_unix_nano"]),
    )


def _firing_from(item: Mapping[str, object]) -> AlertFiring:
    """Decode a firing item.

    Args:
        item: The item.

    Returns:
        The firing.
    """
    rule_id, _, firing_id = str(item["SK"]).removeprefix(FIRING_PREFIX).partition("#")
    return AlertFiring(
        firing_id=firing_id,
        org_id=str(item["PK"]).removeprefix("ORG#"),
        rule_id=rule_id,
        summary=str(item["summary"]),
        fired_at_unix_nano=_as_int(item["fired_at_unix_nano"]),
        resolved_at_unix_nano=_as_int(item.get("resolved_at_unix_nano")),
    )


class DynamoAlertRuleStore:
    """Keeps every org's alert rules and their recent firings on the main table."""

    def __init__(self, repository: Repository) -> None:
        """Bind the store to the main table.

        Args:
            repository: The repository over the main table.
        """
        self._repo = repository

    async def create(self, rule: AlertRule) -> None:
        """Store a new rule.

        Args:
            rule: The rule, with a fresh id.

        Raises:
            ConditionFailed: When the id is already taken.
        """
        item: dict[str, object] = {
            **rule_key(rule.org_id, rule.rule_id),
            "name": rule.name,
            "condition": _CONDITION.dump_json(rule.condition).decode(),
            "scope": rule.scope.model_dump_json(),
            "sinks": _SINKS.dump_json(rule.sinks).decode(),
            "muted_until_unix_nano": rule.muted_until_unix_nano,
            "created_by": rule.created_by,
            "created_at_unix_nano": rule.created_at_unix_nano,
            "updated_at_unix_nano": rule.updated_at_unix_nano,
        }
        await asyncio.to_thread(self._repo.put, item, condition=Attr("PK").not_exists())

    async def get(self, org_id: str, rule_id: str) -> AlertRule | None:
        """Read one of an org's rules.

        Args:
            org_id: The org.
            rule_id: The rule.

        Returns:
            The rule, or None when the org has no such rule.
        """
        item = await asyncio.to_thread(self._repo.get, rule_key(org_id, rule_id), consistent=True)
        return None if item is None else _rule_from(item)

    async def update(
        self, org_id: str, rule_id: str, changes: AlertRuleUpdate, *, updated_at_unix_nano: int
    ) -> AlertRule | None:
        """Replace the fields an edit gives, leaving the others and the mute alone.

        Args:
            org_id: The org.
            rule_id: The rule.
            changes: The edit.
            updated_at_unix_nano: When it changed.

        Returns:
            The updated rule, or None when the org has no such rule.
        """
        attributes: dict[str, object] = {"updated_at_unix_nano": updated_at_unix_nano}
        if changes.name is not None:
            attributes["name"] = changes.name
        if changes.condition is not None:
            attributes["condition"] = _CONDITION.dump_json(changes.condition).decode()
        if changes.scope is not None:
            attributes["scope"] = changes.scope.model_dump_json()
        if changes.sinks is not None:
            attributes["sinks"] = _SINKS.dump_json(changes.sinks).decode()
        return await self._set(org_id, rule_id, attributes)

    async def mute(
        self, org_id: str, rule_id: str, *, muted_until_unix_nano: int, updated_at_unix_nano: int
    ) -> AlertRule | None:
        """Set when a rule's mute ends.

        Args:
            org_id: The org.
            rule_id: The rule.
            muted_until_unix_nano: When the mute ends, or 0 to unmute.
            updated_at_unix_nano: When it changed.

        Returns:
            The updated rule, or None when the org has no such rule.
        """
        return await self._set(
            org_id,
            rule_id,
            {"muted_until_unix_nano": muted_until_unix_nano, "updated_at_unix_nano": updated_at_unix_nano},
        )

    async def _set(self, org_id: str, rule_id: str, attributes: Mapping[str, object]) -> AlertRule | None:
        """Overwrite attributes of a rule that exists, never creating one.

        Args:
            org_id: The org.
            rule_id: The rule.
            attributes: The new values by attribute name.

        Returns:
            The updated rule, or None when the org has no such rule.
        """
        try:
            item = await asyncio.to_thread(
                self._repo.update,
                rule_key(org_id, rule_id),
                update_expression="SET " + ", ".join(f"#{name} = :{name}" for name in attributes),
                expression_values={f":{name}": value for name, value in attributes.items()},
                expression_names={f"#{name}": name for name in attributes},
                condition="attribute_exists(PK)",
                return_values="ALL_NEW",
            )
        except ConditionFailed:
            return None
        return None if item is None else _rule_from(item)

    async def delete(self, org_id: str, rule_id: str) -> bool:
        """Delete one of an org's rules; its firings are left to expire, unreachable without the rule.

        Args:
            org_id: The org.
            rule_id: The rule.

        Returns:
            True when it existed.
        """
        try:
            await asyncio.to_thread(self._repo.delete, rule_key(org_id, rule_id), condition=Attr("PK").exists())
        except ConditionFailed:
            return False
        return True

    async def list(self, org_id: str, *, cursor: str | None = None, limit: int) -> PageResult[AlertRule, str]:
        """Read one page of an org's rules, oldest first.

        Args:
            org_id: The org.
            cursor: The `next_cursor` of the page before, or None for the first page.
            limit: The most rules the page holds.

        Returns:
            The page and the cursor for the next, None at the end.

        Raises:
            InvalidStartKey: When `cursor` was not issued for this org's list.
        """
        page = await self._page(org_id, RULE_PREFIX, cursor=cursor, limit=limit, ascending=True)
        return PageResult(items=[_rule_from(item) for item in page.items], next_cursor=page.next_cursor)

    async def count(self, org_id: str) -> ListTotal:
        """Count an org's rules within a bounded read budget.

        Args:
            org_id: The org.

        Returns:
            The count, exact within `COUNT_PAGE_BUDGET` pages and a lower bound past it.
        """
        return await self._count(org_id, RULE_PREFIX)

    async def record_firing(self, firing: AlertFiring) -> None:
        """Write a firing, or overwrite it to mark it resolved; recording one twice is harmless.

        Args:
            firing: The firing.
        """
        item: dict[str, object] = {
            "PK": org_pk(firing.org_id),
            "SK": f"{firing_prefix(firing.rule_id)}{firing.firing_id}",
            "summary": firing.summary,
            "fired_at_unix_nano": firing.fired_at_unix_nano,
            "resolved_at_unix_nano": firing.resolved_at_unix_nano,
            TTL_ATTRIBUTE: firing.fired_at_unix_nano // NANOS_PER_SECOND + FIRING_RETENTION_SECONDS,
        }
        await asyncio.to_thread(self._repo.put, item)

    async def list_firings(
        self, org_id: str, rule_id: str, *, cursor: str | None = None, limit: int
    ) -> PageResult[AlertFiring, str]:
        """Read one page of a rule's firings, newest first.

        Args:
            org_id: The org.
            rule_id: The rule.
            cursor: The `next_cursor` of the page before, or None for the first page.
            limit: The most firings the page holds.

        Returns:
            The page and the cursor for the next, None at the end.

        Raises:
            InvalidStartKey: When `cursor` was not issued for this rule's firings.
        """
        page = await self._page(org_id, firing_prefix(rule_id), cursor=cursor, limit=limit, ascending=False)
        return PageResult(items=[_firing_from(item) for item in page.items], next_cursor=page.next_cursor)

    async def count_firings(self, org_id: str, rule_id: str) -> ListTotal:
        """Count a rule's firings within a bounded read budget.

        Args:
            org_id: The org.
            rule_id: The rule.

        Returns:
            The count, exact within `COUNT_PAGE_BUDGET` pages and a lower bound past it.
        """
        return await self._count(org_id, firing_prefix(rule_id))

    async def _page(
        self, org_id: str, prefix: str, *, cursor: str | None, limit: int, ascending: bool
    ) -> PageResult[dict[str, object], str]:
        """Read one page of an org's items under a sort key prefix.

        Args:
            org_id: The org.
            prefix: The sort key prefix.
            cursor: The cursor of the page before, or None.
            limit: The most items the page holds.
            ascending: Whether to read in sort key order.

        Returns:
            The raw items and the next cursor, which only reads this org and prefix.

        Raises:
            InvalidStartKey: When `cursor` was issued for another org or prefix.
        """
        partition = org_pk(org_id)
        scope = f"{partition}/{prefix}"
        condition = Key("PK").eq(partition) & Key("SK").begins_with(prefix)
        start = decode_start_key(cursor, scope=scope)
        page = await asyncio.to_thread(self._repo.query, condition, limit=limit, start_key=start, ascending=ascending)
        return PageResult(items=list(page.items), next_cursor=encode_start_key(page.last_evaluated_key, scope=scope))

    async def _count(self, org_id: str, prefix: str) -> ListTotal:
        """Count an org's items under a sort key prefix within a bounded read budget.

        Args:
            org_id: The org.
            prefix: The sort key prefix.

        Returns:
            The count.
        """
        source = self._repo.count_pages(Key("PK").eq(org_pk(org_id)) & Key("SK").begins_with(prefix))
        return await asyncio.to_thread(count_within_budget, source, max_pages=COUNT_PAGE_BUDGET)
