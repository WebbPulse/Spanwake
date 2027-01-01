"""Alert rule models: the conditions, scope and sinks of a rule, the request bodies, and a firing.

A rule's `condition` is a union told apart by `kind`, so each kind carries only the threshold and
window it is judged by and a bad one is refused against its own field. Windows are whole minutes,
the finest step an evaluator counts or schedules in.

A sink holds no address, URL or credential, only the id of something the org owns: an integration
connection or a member. Whatever delivers an alert must look that id up inside the rule's own org.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Annotated, Final, Literal, Self

from pydantic import AfterValidator, AwareDatetime, BaseModel, ConfigDict, Field, StringConstraints, model_validator

from app.domains.query.filters import (
    MAX_ATTRIBUTE_FILTERS,
    MAX_FILTER_VALUES,
    AttributeFilter,
    FilterValue,
    SearchText,
    Severity,
)

RULE_PAGE_SIZE: Final = 50
"""The page size a list uses when the client names none."""

MAX_RULE_PAGE_SIZE: Final = 200
"""The most rules or firings one page may hold."""

RULE_ID_PATTERN: Final = r"^[0-9a-f]{32}$"
"""An alert rule id: 32 lower-case hex characters, creation ordered."""

MAX_SINKS: Final = 10
"""The most sinks one rule may notify."""

MAX_MUTE_DAYS: Final = 365
"""The furthest ahead, in days, a rule may be muted."""

SECONDS_PER_MINUTE: Final = 60
"""Seconds in one minute, the step every window is a multiple of."""

MAX_WINDOW_SECONDS: Final = 86_400
"""The longest window a rate, latency or count is measured over, one day."""

MIN_ABSENCE_SECONDS: Final = 300
"""The shortest silence an absence rule may wait for, five minutes."""

MAX_ABSENCE_SECONDS: Final = 7 * 86_400
"""The longest silence an absence rule may wait for, seven days."""

MAX_LATENCY_MS: Final = 3_600_000
"""The highest latency threshold, one hour."""

MAX_LOG_MATCHES: Final = 1_000_000
"""The highest log match count threshold."""

RuleName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
"""An alert rule's display name."""

ReferenceId = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]{1,64}$")]
"""The id of a connection or member a sink names."""

Window = Annotated[int, Field(ge=SECONDS_PER_MINUTE, le=MAX_WINDOW_SECONDS, multiple_of=SECONDS_PER_MINUTE)]
"""A measuring window in seconds, a whole number of minutes up to a day."""


class _Model(BaseModel):
    """Base for every body: immutable, and unknown fields are refused."""

    model_config = ConfigDict(frozen=True, extra="forbid")


class ErrorGroupCondition(_Model):
    """Fires the moment an error group appears or comes back, so it has no threshold or window.

    Attributes:
        kind: Always `error_group`.
        trigger: `new` for a group never seen before, `regressed` for a resolved one that recurs, `any` for both.
    """

    kind: Literal["error_group"]
    trigger: Literal["new", "regressed", "any"] = "any"


class ErrorRateCondition(_Model):
    """Fires when the share of spans that are errors reaches a percentage.

    Attributes:
        kind: Always `error_rate`.
        threshold_percent: The percentage, above 0 and at most 100.
        window_seconds: The window it is measured over.
    """

    kind: Literal["error_rate"]
    threshold_percent: float = Field(gt=0, le=100, allow_inf_nan=False)
    window_seconds: Window


class LatencyCondition(_Model):
    """Fires when a span duration percentile reaches a duration.

    Attributes:
        kind: Always `latency`.
        percentile: The percentile measured.
        threshold_ms: The duration in milliseconds.
        window_seconds: The window it is measured over.
    """

    kind: Literal["latency"]
    percentile: Literal["p50", "p95", "p99"] = "p95"
    threshold_ms: int = Field(ge=1, le=MAX_LATENCY_MS)
    window_seconds: Window


class LogMatchCondition(_Model):
    """Fires when enough matching log records arrive; with no text, severity or attribute, every record matches.

    Attributes:
        kind: Always `log_match`.
        text: Free text the body must contain, case-insensitively, or None.
        severities: Severity bands to keep, or empty for every severity.
        attributes: Attribute comparisons, every one of which must hold.
        threshold_count: How many matches fire the rule.
        window_seconds: The window they are counted over.
    """

    kind: Literal["log_match"]
    text: SearchText | None = None
    severities: tuple[Severity, ...] = Field(default=(), max_length=MAX_FILTER_VALUES)
    attributes: tuple[AttributeFilter, ...] = Field(default=(), max_length=MAX_ATTRIBUTE_FILTERS)
    threshold_count: int = Field(ge=1, le=MAX_LOG_MATCHES)
    window_seconds: Window


class AbsenceCondition(_Model):
    """Fires when no log record arrives for a whole window, so it has no threshold.

    Attributes:
        kind: Always `absence`.
        window_seconds: How long the silence lasts, five minutes to seven days.
    """

    kind: Literal["absence"]
    window_seconds: int = Field(ge=MIN_ABSENCE_SECONDS, le=MAX_ABSENCE_SECONDS, multiple_of=SECONDS_PER_MINUTE)


Condition = ErrorGroupCondition | ErrorRateCondition | LatencyCondition | LogMatchCondition | AbsenceCondition
"""What makes a rule fire, one model per kind."""

RuleCondition = Annotated[Condition, Field(discriminator="kind")]
"""A condition read by its `kind`."""


class RuleScope(_Model):
    """The telemetry a rule watches; each list matches any of its values.

    Attributes:
        projects: Project ids to watch, or empty for every project of the org.
        services: Service names to watch, or empty for every service.
        environments: Deployment environments to watch, or empty for every environment.
    """

    projects: tuple[FilterValue, ...] = Field(default=(), max_length=MAX_FILTER_VALUES)
    services: tuple[FilterValue, ...] = Field(default=(), max_length=MAX_FILTER_VALUES)
    environments: tuple[FilterValue, ...] = Field(default=(), max_length=MAX_FILTER_VALUES)


class ConnectionSink(_Model):
    """A sink reached through one of the org's integration connections.

    Attributes:
        kind: The integration: an issue in Standupless or Linear, or a signed webhook.
        connection_id: The org's connection.
    """

    kind: Literal["standupless", "linear", "webhook"]
    connection_id: ReferenceId


class EmailSink(_Model):
    """An email to a member of the org.

    Attributes:
        kind: Always `email`.
        user_id: The member, whose address is read when the email is sent.
    """

    kind: Literal["email"]
    user_id: ReferenceId


Sink = ConnectionSink | EmailSink
"""Where a rule's alerts go."""


def _distinct(sinks: tuple[Sink, ...]) -> tuple[Sink, ...]:
    """Refuse a sink named twice, which would notify the same place twice.

    Args:
        sinks: The sinks.

    Returns:
        The same sinks.

    Raises:
        ValueError: When two are equal.
    """
    if len(set(sinks)) != len(sinks):
        msg = "each sink may be named once"
        raise ValueError(msg)
    return sinks


RuleSinks = Annotated[
    tuple[Annotated[Sink, Field(discriminator="kind")], ...],
    Field(max_length=MAX_SINKS),
    AfterValidator(_distinct),
]
"""A rule's sinks, each named once; none means firings are only recorded."""


class AlertRuleCreate(_Model):
    """The body that creates a rule.

    Attributes:
        name: The display name.
        condition: What makes it fire.
        scope: The telemetry it watches, everything in the org by default.
        sinks: Where its alerts go.
    """

    name: RuleName
    condition: RuleCondition
    scope: RuleScope = RuleScope()
    sinks: RuleSinks = ()


class AlertRuleUpdate(_Model):
    """The body that edits a rule; each field given replaces the whole field, the rest keep their value.

    Attributes:
        name: The new display name, or None.
        condition: The new condition, of any kind, or None.
        scope: The new scope, or None.
        sinks: The new sinks, or None.
    """

    name: RuleName | None = None
    condition: RuleCondition | None = None
    scope: RuleScope | None = None
    sinks: RuleSinks | None = None

    @model_validator(mode="after")
    def _changes_something(self) -> Self:
        """Refuse an empty edit.

        Returns:
            The validated body.

        Raises:
            ValueError: When no field is given.
        """
        if self.name is None and self.condition is None and self.scope is None and self.sinks is None:
            msg = "give at least one of name, condition, scope or sinks"
            raise ValueError(msg)
        return self


class AlertRuleMute(_Model):
    """The body that mutes or unmutes a rule.

    Attributes:
        muted_until: When notifications resume, or None to unmute now.
    """

    muted_until: AwareDatetime | None


@dataclass(frozen=True, slots=True, kw_only=True)
class AlertRule:
    """A stored alert rule.

    Attributes:
        rule_id: The id, 32 hex characters, creation ordered.
        org_id: The owning org.
        name: The display name.
        condition: What makes it fire.
        scope: The telemetry it watches.
        sinks: Where its alerts go.
        muted_until_unix_nano: When its mute ends, or 0 when it was never muted or was unmuted.
        created_by: The user who created it.
        created_at_unix_nano: When it was created.
        updated_at_unix_nano: When it last changed, muting included.
    """

    rule_id: str
    org_id: str
    name: str
    condition: Condition
    scope: RuleScope
    sinks: tuple[Sink, ...]
    muted_until_unix_nano: int
    created_by: str
    created_at_unix_nano: int
    updated_at_unix_nano: int


@dataclass(frozen=True, slots=True, kw_only=True)
class AlertFiring:
    """One time a rule fired.

    Attributes:
        firing_id: The id, 32 hex characters, ordered by when it fired.
        org_id: The owning org.
        rule_id: The rule that fired.
        summary: One line saying what crossed, such as `Error rate 7.2% over 5 minutes`.
        fired_at_unix_nano: When it fired.
        resolved_at_unix_nano: When it resolved, or 0 while it is still firing.
    """

    firing_id: str
    org_id: str
    rule_id: str
    summary: str
    fired_at_unix_nano: int
    resolved_at_unix_nano: int
