"""Saved search models: the stored search, its range, and the request bodies that create and edit one.

A saved search's filter is the query API's own `LogFilter`, and every body is checked by
building the `LogSearchRequest` it would run as, so a search the query API would refuse is
refused when it is saved.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Annotated, Final, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from app.domains.query.filters import LogFilter, LogSearchRequest, TimeRange

SEARCH_PAGE_SIZE: Final = 50
"""The page size a list uses when the client names none."""

MAX_SEARCH_PAGE_SIZE: Final = 200
"""The most saved searches one page may hold."""

MIN_RELATIVE_SECONDS: Final = 60
"""The shortest relative range, one minute."""

MAX_RELATIVE_SECONDS: Final = 90 * 86_400
"""The longest relative range, 90 days; the caller's plan still bounds what a run may cover."""

SEARCH_ID_PATTERN: Final = r"^[0-9a-f]{32}$"
"""A saved search id: 32 lower-case hex characters, creation ordered."""

_REFERENCE: Final = datetime(2000, 1, 1, tzinfo=UTC)
"""The moment a relative range is resolved against when a body is checked."""

SearchName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
"""A saved search's display name."""


class _Model(BaseModel):
    """Base for every body: immutable, and unknown fields are refused."""

    model_config = ConfigDict(frozen=True, extra="forbid")


class RelativeRange(_Model):
    """A range that ends whenever the search runs.

    Attributes:
        kind: Always `relative`.
        duration_seconds: How far back from now the range starts.
    """

    kind: Literal["relative"] = "relative"
    duration_seconds: int = Field(ge=MIN_RELATIVE_SECONDS, le=MAX_RELATIVE_SECONDS)

    def resolve(self, now: datetime) -> TimeRange:
        """Fix the range against a moment.

        Args:
            now: When the search runs.

        Returns:
            The absolute range ending at `now`.
        """
        return TimeRange(start=now - timedelta(seconds=self.duration_seconds), end=now)


class AbsoluteRange(_Model):
    """A fixed range.

    Attributes:
        kind: Always `absolute`.
        time_range: The range.
    """

    kind: Literal["absolute"] = "absolute"
    time_range: TimeRange

    def resolve(self, now: datetime) -> TimeRange:  # noqa: ARG002
        """Return the fixed range, whenever the search runs.

        Args:
            now: When the search runs, unused.

        Returns:
            The range.
        """
        return self.time_range


SavedRange = Annotated[RelativeRange | AbsoluteRange, Field(discriminator="kind")]
"""A saved search's range, relative or absolute."""


def as_log_search(filter_: LogFilter, range_: RelativeRange | AbsoluteRange, now: datetime) -> LogSearchRequest:
    """Build the log search a saved search runs as.

    Args:
        filter_: The saved filter.
        range_: The saved range.
        now: When it runs.

    Returns:
        The log search request, validated by the query API's own model.
    """
    return LogSearchRequest.model_validate({"time_range": range_.resolve(now), "filter": filter_})


class SavedSearchCreate(_Model):
    """The body that saves a search.

    Attributes:
        name: The display name.
        filter: The query and filters, as the log search API takes them.
        range: The range, relative or absolute.
    """

    name: SearchName
    filter: LogFilter = LogFilter()
    range: SavedRange

    @model_validator(mode="after")
    def _runs_as_a_log_search(self) -> Self:
        """Refuse a body the log search API would refuse.

        Returns:
            The validated body.
        """
        as_log_search(self.filter, self.range, _REFERENCE)
        return self


class SavedSearchUpdate(_Model):
    """The body that renames or edits a saved search; omitted fields keep their value.

    Attributes:
        name: The new display name, or None.
        filter: The new query and filters, or None.
        range: The new range, or None.
    """

    name: SearchName | None = None
    filter: LogFilter | None = None
    range: SavedRange | None = None

    @model_validator(mode="after")
    def _changes_something(self) -> Self:
        """Refuse an empty edit, and an edit the log search API would refuse.

        Returns:
            The validated body.

        Raises:
            ValueError: When no field is given.
        """
        if self.name is None and self.filter is None and self.range is None:
            msg = "give at least one of name, filter or range"
            raise ValueError(msg)
        if self.filter is not None and self.range is not None:
            as_log_search(self.filter, self.range, _REFERENCE)
        return self


@dataclass(frozen=True, slots=True, kw_only=True)
class SavedSearch:
    """A stored saved search.

    Attributes:
        search_id: The id, 32 hex characters, creation ordered.
        org_id: The owning org.
        name: The display name.
        filter: The query and filters.
        range: The range.
        created_by: The user who saved it, who may edit it alongside the org's admins.
        created_at_unix_nano: When it was saved.
        updated_at_unix_nano: When it last changed.
    """

    search_id: str
    org_id: str
    name: str
    filter: LogFilter
    range: RelativeRange | AbsoluteRange
    created_by: str
    created_at_unix_nano: int
    updated_at_unix_nano: int
