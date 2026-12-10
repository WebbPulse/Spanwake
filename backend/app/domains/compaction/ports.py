"""The two boundaries compaction depends on: the object store holding partitions, and deletion tombstones.

Keys are `/`-separated paths relative to the store's root, such as
`ret=30/tenant=acme/signal=logs/dt=2026-12-09/hour=07/part-1.parquet`. An S3 implementation over
the OBS-7 bucket arrives with the compaction Lambda's infrastructure; until then the local
filesystem store in `app.domains.compaction.local` stands in. OBS-10 implements `TenantTombstones`.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path


@dataclass(frozen=True, slots=True, kw_only=True)
class StoredObject:
    """One object in the store.

    Attributes:
        key: The object's key relative to the store root.
        size: The object's size in bytes.
    """

    key: str
    size: int

    @property
    def name(self) -> str:
        """The last segment of the key."""
        return self.key.rsplit("/", 1)[-1]


class ObjectStoreError(Exception):
    """The store could not complete an operation."""


class ObjectStore(Protocol):
    """Lists, moves and deletes whole objects; a write is visible whole or not at all."""

    def list_children(self, prefix: str) -> Sequence[str]:
        """List the immediate child segments under a prefix, like S3 common prefixes with a `/` delimiter.

        Args:
            prefix: The parent prefix without a trailing slash, or empty for the root.

        Returns:
            Each child segment's name, such as `tenant=acme`, sorted.

        Raises:
            ObjectStoreError: When the listing fails.
        """
        ...

    def list_objects(self, prefix: str) -> Sequence[StoredObject]:
        """List the objects directly under a prefix, not those under deeper prefixes.

        Args:
            prefix: The parent prefix without a trailing slash.

        Returns:
            The objects, sorted by key.

        Raises:
            ObjectStoreError: When the listing fails.
        """
        ...

    def size(self, key: str) -> int | None:
        """Read an object's size.

        Args:
            key: The object's key.

        Returns:
            The size in bytes, or None when there is no such object.

        Raises:
            ObjectStoreError: When the lookup fails.
        """
        ...

    def download(self, key: str, destination: Path) -> None:
        """Copy an object to a local file.

        Args:
            key: The object's key.
            destination: The local file to write.

        Raises:
            ObjectStoreError: When the object cannot be read.
        """
        ...

    def upload(self, source: Path, key: str) -> None:
        """Write a local file as an object, replacing any object at the key.

        Args:
            source: The local file to read.
            key: The object's key.

        Raises:
            ObjectStoreError: When the object cannot be written.
        """
        ...

    def delete(self, keys: Sequence[str]) -> None:
        """Delete objects; a key with no object is not an error.

        Args:
            keys: The keys to delete.

        Raises:
            ObjectStoreError: When any object cannot be deleted.
        """
        ...


class TenantTombstones(Protocol):
    """Knows which tenants carry an OBS-10 deletion tombstone, whose data must not be rewritten."""

    def is_tombstoned(self, tenant_id: str) -> bool:
        """Check a tenant for a deletion tombstone.

        Args:
            tenant_id: The tenant.

        Returns:
            True when the tenant is being deleted.
        """
        ...
