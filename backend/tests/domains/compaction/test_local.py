"""The local object store behaves like the S3 store the compactor will run against."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from app.domains.compaction.local import LocalObjectStore
from app.domains.compaction.ports import ObjectStoreError, StoredObject

if TYPE_CHECKING:
    from pathlib import Path


@pytest.fixture
def local(tmp_path: Path) -> LocalObjectStore:
    """Provide an empty local store.

    Args:
        tmp_path: The pytest temporary directory.

    Returns:
        The store.
    """
    return LocalObjectStore(tmp_path / "root")


def test_upload_list_download_and_delete_round_trip(local: LocalObjectStore, tmp_path: Path) -> None:
    """An uploaded object lists with its size, downloads unchanged, and deletes idempotently."""
    source = tmp_path / "source"
    source.write_bytes(b"12345")

    local.upload(source, "a/b/one.parquet")

    assert local.list_children("") == ["a"]
    assert local.list_children("a") == ["b"]
    assert local.list_objects("a/b") == [StoredObject(key="a/b/one.parquet", size=5)]
    assert local.list_objects("a") == []
    assert local.size("a/b/one.parquet") == 5
    copy = tmp_path / "copy"
    local.download("a/b/one.parquet", copy)
    assert copy.read_bytes() == b"12345"
    local.delete(["a/b/one.parquet", "a/b/one.parquet"])
    assert local.size("a/b/one.parquet") is None


def test_missing_prefixes_list_empty(local: LocalObjectStore) -> None:
    """Listing a prefix that does not exist finds nothing."""
    assert local.list_children("nowhere") == []
    assert local.list_objects("nowhere") == []


def test_downloading_a_missing_object_raises(local: LocalObjectStore, tmp_path: Path) -> None:
    """A missing object is a store error."""
    with pytest.raises(ObjectStoreError):
        local.download("missing.parquet", tmp_path / "out")


def test_keys_cannot_escape_the_root(local: LocalObjectStore) -> None:
    """A key resolving outside the root is refused."""
    with pytest.raises(ObjectStoreError):
        local.size("../outside")
