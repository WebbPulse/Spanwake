"""In-memory implementations of the ingest boundaries, for tests and until OBS-7 and OBS-9 land."""

from __future__ import annotations

from typing import TYPE_CHECKING

from app.domains.ingest.ports import SinkUnavailableError

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from app.domains.ingest.ports import ClientOutcome, Tenancy
    from app.domains.ingest.rows import LogRow, SpanRow


class InMemoryKeyResolver:
    """Resolves keys from a fixed mapping; a key not in it is unknown."""

    def __init__(self, keys: Mapping[str, Tenancy] | None = None) -> None:
        """Hold the keys this resolver knows.

        Args:
            keys: Each known key and its tenancy, or None for no keys at all.
        """
        self.keys: dict[str, Tenancy] = dict(keys or {})

    async def resolve(self, key: str) -> Tenancy | None:
        """Look up a key in the mapping.

        Args:
            key: The key exactly as the sender presented it.

        Returns:
            The key's tenancy, or None when it is not in the mapping.
        """
        return self.keys.get(key)


class InMemoryRecordSink:
    """Keeps every accepted row in a list, or refuses them all while marked unavailable."""

    def __init__(self) -> None:
        """Start with no rows and available."""
        self.logs: list[LogRow] = []
        self.spans: list[SpanRow] = []
        self.outcomes: list[ClientOutcome] = []
        self.unavailable = False

    async def write_logs(self, rows: Sequence[LogRow]) -> None:
        """Append log rows.

        Args:
            rows: The rows to keep.

        Raises:
            SinkUnavailableError: While the sink is marked unavailable.
        """
        self._check_available()
        self.logs.extend(rows)

    async def write_spans(self, rows: Sequence[SpanRow]) -> None:
        """Append span rows.

        Args:
            rows: The rows to keep.

        Raises:
            SinkUnavailableError: While the sink is marked unavailable.
        """
        self._check_available()
        self.spans.extend(rows)

    async def record_outcomes(self, outcomes: Sequence[ClientOutcome]) -> None:
        """Append client outcomes.

        Args:
            outcomes: The counts to keep.

        Raises:
            SinkUnavailableError: While the sink is marked unavailable.
        """
        self._check_available()
        self.outcomes.extend(outcomes)

    def _check_available(self) -> None:
        """Refuse when the sink is marked unavailable.

        Raises:
            SinkUnavailableError: While the sink is marked unavailable.
        """
        if self.unavailable:
            message = "The in-memory sink is marked unavailable."
            raise SinkUnavailableError(message)
