"""In-memory ledger and account store, the defaults until DynamoDB-backed ones exist."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Sequence

    from app.domains.billing.ports import BillingAccount, ReportKey


class InMemoryUsageReportLedger:
    """Remembers sent usage figures for the life of the process."""

    def __init__(self) -> None:
        """Start with nothing reported."""
        self._reported: set[ReportKey] = set()

    def is_reported(self, key: ReportKey) -> bool:
        """Check whether a figure was sent.

        Args:
            key: The tenant, hour and meter.

        Returns:
            True when it was recorded.
        """
        return key in self._reported

    def mark_reported(self, key: ReportKey) -> None:
        """Record that a figure was sent.

        Args:
            key: The tenant, hour and meter.
        """
        self._reported.add(key)


class InMemoryBillingAccountStore:
    """Keeps billing accounts for the life of the process."""

    def __init__(self) -> None:
        """Start with no accounts."""
        self._accounts: dict[str, BillingAccount] = {}

    def get(self, tenant_id: str) -> BillingAccount | None:
        """Look a tenant's account up.

        Args:
            tenant_id: The tenant.

        Returns:
            The account, or None.
        """
        return self._accounts.get(tenant_id)

    def put(self, account: BillingAccount) -> None:
        """Store an account, replacing the tenant's previous one.

        Args:
            account: The account.
        """
        self._accounts[account.tenant_id] = account

    def metered(self) -> Sequence[BillingAccount]:
        """List the metered accounts, by tenant id.

        Returns:
            Every account whose subscription status is metered.
        """
        return [account for _, account in sorted(self._accounts.items()) if account.metered]
