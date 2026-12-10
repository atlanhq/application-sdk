"""Persist with two refs pinned to one ``storage_path`` (FND-6196).

Kept apart from ``test_file_ref_sync.py``, which is at the module size limit.
"""

from __future__ import annotations

import os
import tempfile
from pathlib import Path

import pytest
from pydantic import Field

from application_sdk.contracts.base import Output
from application_sdk.contracts.types import FileReference, StorageTier
from application_sdk.storage.errors import StorageConfigError
from application_sdk.storage.factory import create_memory_store
from application_sdk.storage.file_ref_sync import (
    materialize_file_refs,
    persist_file_refs,
)


def _make_local_file(directory: Path, content: bytes = b"hello") -> str:
    """Write *content* to a new file under *directory* and return the path."""
    fd, path = tempfile.mkstemp(dir=directory)
    try:
        os.write(fd, content)
    finally:
        os.close(fd)
    return path


class _TwoPinnedOutput(Output, allow_unbounded_fields=True):
    a: FileReference = Field(default_factory=FileReference)
    b: FileReference = Field(default_factory=FileReference)


class _PinnedListOutput(Output, allow_unbounded_fields=True):
    refs: list[FileReference] = Field(default_factory=list)


_PIN = "artifacts/run/out.json"


@pytest.fixture
def persist_uploads(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Keys of every single-file upload persist starts, in order."""
    from application_sdk.storage import reference

    keys: list[str] = []
    real = reference._persist_file

    async def counting(store, local, storage_path, **kwargs):  # type: ignore[no-untyped-def]
        keys.append(storage_path)
        return await real(store, local, storage_path, **kwargs)

    monkeypatch.setattr(reference, "_persist_file", counting)
    return keys


class TestPersistPinCollision:
    @pytest.mark.parametrize("b_body", [b"bbbbb", b"b-is-longer"])
    async def test_different_files_on_one_pin_refused_before_any_upload(
        self, tmp_path: Path, persist_uploads: list[str], b_body: bytes
    ) -> None:
        """Equal and different sizes: both used to reach the store (the probe)."""
        store = create_memory_store()
        output = _TwoPinnedOutput(
            a=FileReference(
                local_path=_make_local_file(tmp_path, b"aaaaa"), storage_path=_PIN
            ),
            b=FileReference(
                local_path=_make_local_file(tmp_path, b_body), storage_path=_PIN
            ),
        )

        with pytest.raises(StorageConfigError) as exc_info:
            await persist_file_refs(store, output)

        message = str(exc_info.value)
        assert "_TwoPinnedOutput.a" in message
        assert "_TwoPinnedOutput.b" in message
        assert _PIN in message
        assert persist_uploads == []

    async def test_pins_spelled_differently_still_collide(
        self, tmp_path: Path, persist_uploads: list[str]
    ) -> None:
        """``/x`` and ``x`` are one key: the collision is on the canonical pin."""
        output = _TwoPinnedOutput(
            a=FileReference(
                local_path=_make_local_file(tmp_path, b"a"), storage_path=f"/{_PIN}"
            ),
            b=FileReference(
                local_path=_make_local_file(tmp_path, b"b"), storage_path=_PIN
            ),
        )
        with pytest.raises(StorageConfigError):
            await persist_file_refs(create_memory_store(), output)
        assert persist_uploads == []

    async def test_same_file_on_one_pin_shares_one_upload(
        self, tmp_path: Path, persist_uploads: list[str]
    ) -> None:
        store = create_memory_store()
        path = _make_local_file(tmp_path, b"shared")
        # A second spelling of the same path: one file, so one upload.
        alias = os.path.join(os.path.dirname(path), ".", os.path.basename(path))
        output = _TwoPinnedOutput(
            a=FileReference(local_path=path, storage_path=_PIN),
            b=FileReference(local_path=alias, storage_path=_PIN),
        )

        persisted = await persist_file_refs(store, output)

        assert persist_uploads == [_PIN]
        assert persisted.a.is_durable and persisted.b.is_durable
        assert persisted.a.storage_path == persisted.b.storage_path == _PIN
        # Each ref keeps its own spelling of the local path.
        assert persisted.a.local_path == path
        assert persisted.b.local_path == alias

        fresh = _TwoPinnedOutput(
            a=persisted.a.model_copy(update={"local_path": None}),
            b=persisted.b.model_copy(update={"local_path": None}),
        )
        materialized = await materialize_file_refs(store, fresh)
        assert materialized.a.local_path is not None
        assert Path(materialized.a.local_path).read_bytes() == b"shared"

    async def test_same_file_on_one_pin_with_different_tiers_refused(
        self, tmp_path: Path, persist_uploads: list[str]
    ) -> None:
        """One object cannot be both cleaned at run end and kept across runs."""
        path = _make_local_file(tmp_path)
        output = _TwoPinnedOutput(
            a=FileReference(
                local_path=path, storage_path=_PIN, tier=StorageTier.TRANSIENT
            ),
            b=FileReference(
                local_path=path, storage_path=_PIN, tier=StorageTier.PERSISTENT
            ),
        )
        with pytest.raises(StorageConfigError, match="different tiers"):
            await persist_file_refs(create_memory_store(), output)
        assert persist_uploads == []

    async def test_unpinned_refs_to_one_file_still_upload_separately(
        self, tmp_path: Path, persist_uploads: list[str]
    ) -> None:
        """No pin: each ref gets its own generated key, as before."""
        path = _make_local_file(tmp_path)
        output = _TwoPinnedOutput(
            a=FileReference(local_path=path), b=FileReference(local_path=path)
        )
        persisted = await persist_file_refs(create_memory_store(), output)
        assert len(persist_uploads) == 2
        assert persisted.a.storage_path != persisted.b.storage_path

    async def test_collision_inside_a_list_names_the_list_field(
        self, tmp_path: Path, persist_uploads: list[str]
    ) -> None:
        refs = [
            FileReference(
                local_path=_make_local_file(tmp_path, b"1"), storage_path=_PIN
            ),
            FileReference(
                local_path=_make_local_file(tmp_path, b"2"), storage_path=_PIN
            ),
        ]
        with pytest.raises(StorageConfigError, match=r"_PinnedListOutput\.refs"):
            await persist_file_refs(create_memory_store(), _PinnedListOutput(refs=refs))
        assert persist_uploads == []


def _make_local_dir(directory: Path, name: str, content: bytes) -> str:
    """A directory under *directory* holding one file; returns its path."""
    root = directory / name
    root.mkdir()
    (root / "part-0.json").write_bytes(content)
    return str(root)


class TestPersistPinFileVersusDirectory:
    """A file key and a directory prefix with one stem are different objects."""

    async def test_file_key_and_directory_prefix_with_one_stem_both_persist(
        self, tmp_path: Path
    ) -> None:
        stem = "artifacts/run/out"
        store = create_memory_store()
        output = _TwoPinnedOutput(
            # A file pinned with a trailing "/" lands at the key ``stem``.
            a=FileReference(
                local_path=_make_local_file(tmp_path, b"file"),
                storage_path=f"{stem}/",
            ),
            # A directory pinned without one lands under the prefix ``stem/``.
            b=FileReference(
                local_path=_make_local_dir(tmp_path, "d", b"dir"), storage_path=stem
            ),
        )

        persisted = await persist_file_refs(store, output)

        assert persisted.a.storage_path == stem
        assert persisted.b.storage_path == f"{stem}/"

    async def test_two_directories_on_one_prefix_refused(
        self, tmp_path: Path, persist_uploads: list[str]
    ) -> None:
        """``out`` and ``out/`` are one prefix for a directory."""
        output = _TwoPinnedOutput(
            a=FileReference(
                local_path=_make_local_dir(tmp_path, "d1", b"1"),
                storage_path="artifacts/run/out",
            ),
            b=FileReference(
                local_path=_make_local_dir(tmp_path, "d2", b"2"),
                storage_path="artifacts/run/out/",
            ),
        )
        with pytest.raises(StorageConfigError, match="artifacts/run/out/"):
            await persist_file_refs(create_memory_store(), output)
        assert persist_uploads == []
