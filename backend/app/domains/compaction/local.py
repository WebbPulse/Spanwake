"""Local implementations of the compaction boundaries, for tests and development."""

from __future__ import annotations

import shutil
import uuid
from typing import TYPE_CHECKING

from app.domains.compaction.ports import ObjectStoreError, StoredObject

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence
    from pathlib import Path


class LocalObjectStore:
    """Keeps objects as files under a root directory, in the same layout the query engine reads."""

    def __init__(self, root: Path) -> None:
        """Hold the root.

        Args:
            root: The directory keys are relative to.
        """
        self.root = root.resolve()

    def list_children(self, prefix: str) -> list[str]:
        """List the directories directly under a prefix.

        Args:
            prefix: The parent prefix, or empty for the root.

        Returns:
            Each directory's name, sorted; none when the prefix does not exist.
        """
        directory = self._path(prefix)
        if not directory.is_dir():
            return []
        return sorted(child.name for child in directory.iterdir() if child.is_dir())

    def list_objects(self, prefix: str) -> list[StoredObject]:
        """List the files directly under a prefix.

        Args:
            prefix: The parent prefix.

        Returns:
            The objects, sorted by key; none when the prefix does not exist.
        """
        directory = self._path(prefix)
        if not directory.is_dir():
            return []
        return sorted(
            (
                StoredObject(key=f"{prefix}/{child.name}", size=child.stat().st_size)
                for child in directory.iterdir()
                if child.is_file() and not child.name.startswith(".upload-")
            ),
            key=lambda stored: stored.key,
        )

    def size(self, key: str) -> int | None:
        """Read a file's size.

        Args:
            key: The object's key.

        Returns:
            The size in bytes, or None when there is no such file.
        """
        path = self._path(key)
        return path.stat().st_size if path.is_file() else None

    def download(self, key: str, destination: Path) -> None:
        """Copy a file out of the store.

        Args:
            key: The object's key.
            destination: The local file to write.

        Raises:
            ObjectStoreError: When there is no such file.
        """
        try:
            shutil.copyfile(self._path(key), destination)
        except OSError as error:
            raise ObjectStoreError(key) from error

    def upload(self, source: Path, key: str) -> None:
        """Copy a file into the store, through a hidden temporary file so it appears whole.

        Args:
            source: The local file to read.
            key: The object's key.
        """
        path = self._path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        staging = path.with_name(f".upload-{uuid.uuid4().hex}")
        shutil.copyfile(source, staging)
        staging.replace(path)

    def delete(self, keys: Sequence[str]) -> None:
        """Delete files, ignoring any that are already gone.

        Args:
            keys: The keys to delete.
        """
        for key in keys:
            self._path(key).unlink(missing_ok=True)

    def _path(self, key: str) -> Path:
        """Resolve a key under the root.

        Args:
            key: The key, or empty for the root itself.

        Returns:
            The file or directory path.

        Raises:
            ObjectStoreError: When the key would resolve outside the root.
        """
        path = (self.root / key).resolve() if key else self.root
        if not path.is_relative_to(self.root):
            raise ObjectStoreError(key)
        return path


class InMemoryTenantTombstones:
    """Treats a fixed set of tenants as tombstoned."""

    def __init__(self, tenants: Iterable[str] = ()) -> None:
        """Hold the tombstoned tenants.

        Args:
            tenants: The tenants being deleted.
        """
        self.tenants: set[str] = set(tenants)

    def is_tombstoned(self, tenant_id: str) -> bool:
        """Check the set.

        Args:
            tenant_id: The tenant.

        Returns:
            True when the tenant is in the set.
        """
        return tenant_id in self.tenants
