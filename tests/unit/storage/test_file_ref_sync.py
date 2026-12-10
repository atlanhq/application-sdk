"""Unit tests for transparent FileReference persist / materialise."""

from __future__ import annotations

import asyncio
import dataclasses
import os
import sys
import tempfile
import threading
from collections import deque
from dataclasses import dataclass
from pathlib import Path, PurePath, PurePosixPath, PureWindowsPath
from typing import Annotated, NamedTuple

import pytest
from pydantic import BaseModel, ConfigDict, Field

from application_sdk.contracts.base import Input, Output
from application_sdk.contracts.types import (
    FileReference,
    Lazy,
    MaxItems,
    StorageTier,
)
from application_sdk.storage.errors import (
    StorageConfigError,
    StorageError,
    UnsafeUploadPathError,
)
from application_sdk.storage.factory import create_memory_store
from application_sdk.storage.file_ref_sync import (
    _map_file_refs,
    _walk_file_refs,
    has_refs_to_materialize,
    has_refs_to_persist,
    iter_named_file_refs,
    materialize_file_refs,
    persist_file_refs,
)
from tests.unit._doubles import SiblingProbe

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_local_file(directory: Path, content: bytes = b"hello") -> str:
    """Write *content* to a new file under *directory* and return the path.

    *directory* is the test's ``tmp_path``: persisting a file writes a
    ``.sha256`` sidecar beside it, which a test that deletes only its own file
    would otherwise leave in the system temp dir (FND-5664).
    """
    fd, path = tempfile.mkstemp(dir=directory)
    try:
        os.write(fd, content)
    finally:
        os.close(fd)
    return path


class _TaskOutput(Output, allow_unbounded_fields=True):
    name: str = ""
    ref: FileReference = Field(default_factory=FileReference)


class _TaskInput(Input, allow_unbounded_fields=True):
    ref: FileReference = Field(default_factory=FileReference)


# ---------------------------------------------------------------------------
# has_refs_to_persist
# ---------------------------------------------------------------------------


class TestHasRefsToPersist:
    def test_returns_false_for_no_refs(self) -> None:
        output = _TaskOutput(name="test")
        assert has_refs_to_persist(output) is False

    def test_returns_true_for_ephemeral_ref(self, tmp_path: Path) -> None:
        path = _make_local_file(tmp_path)
        try:
            output = _TaskOutput(ref=FileReference(local_path=path, is_durable=False))
            assert has_refs_to_persist(output) is True
        finally:
            os.unlink(path)

    def test_returns_false_for_already_durable(self) -> None:
        output = _TaskOutput(
            ref=FileReference(
                local_path="/tmp/x", is_durable=True, storage_path="file_refs/abc"
            )
        )
        assert has_refs_to_persist(output) is False

    def test_returns_false_for_ref_with_no_local_path(self) -> None:
        output = _TaskOutput(ref=FileReference(is_durable=False, local_path=None))
        assert has_refs_to_persist(output) is False


# ---------------------------------------------------------------------------
# has_refs_to_materialize
# ---------------------------------------------------------------------------


class TestHasRefsToMaterialize:
    def test_returns_false_for_no_refs(self) -> None:
        inp = _TaskInput()
        assert has_refs_to_materialize(inp) is False

    def test_returns_true_for_durable_ref_without_local_path(self) -> None:
        inp = _TaskInput(
            ref=FileReference(
                is_durable=True, storage_path="file_refs/abc", local_path=None
            )
        )
        assert has_refs_to_materialize(inp) is True

    def test_returns_true_for_durable_ref_with_missing_local_file(self) -> None:
        # local_path is set but the file doesn't exist on disk → needs materialize
        inp = _TaskInput(
            ref=FileReference(
                is_durable=True,
                storage_path="file_refs/abc",
                local_path="/tmp/nonexistent_file_that_does_not_exist",
            )
        )
        assert has_refs_to_materialize(inp) is True

    def test_returns_false_for_durable_ref_with_valid_sidecar(
        self, tmp_path: Path
    ) -> None:
        import hashlib

        from application_sdk.storage._local_marker import file_fingerprint
        from application_sdk.storage.reference import _write_local_sidecar

        content = b"verified content"
        fd, path = tempfile.mkstemp(dir=tmp_path)
        try:
            os.write(fd, content)
            os.close(fd)
            digest = hashlib.sha256(content).hexdigest()
            _write_local_sidecar(path, digest, file_fingerprint(path))
            inp = _TaskInput(
                ref=FileReference(
                    is_durable=True, storage_path="file_refs/abc", local_path=path
                )
            )
            assert has_refs_to_materialize(inp) is False
        finally:
            os.unlink(path)
            try:
                os.unlink(path + ".sha256")
            except FileNotFoundError:
                pass


# ---------------------------------------------------------------------------
# persist_file_refs round-trip
# ---------------------------------------------------------------------------


class TestPersistAndMaterialize:
    async def test_persist_uploads_file(self, tmp_path: Path) -> None:
        store = create_memory_store()
        content = b"payload data"
        path = _make_local_file(tmp_path, content)
        try:
            output = _TaskOutput(ref=FileReference(local_path=path, is_durable=False))
            persisted = await persist_file_refs(store, output)
            assert isinstance(persisted, _TaskOutput)
            assert persisted.ref.is_durable is True
            assert persisted.ref.storage_path is not None
            assert persisted.ref.local_path == path  # local_path preserved
        finally:
            os.unlink(path)

    async def test_materialize_downloads_file(self, tmp_path: Path) -> None:
        store = create_memory_store()
        content = b"round-trip content"
        path = _make_local_file(tmp_path, content)
        try:
            output = _TaskOutput(ref=FileReference(local_path=path, is_durable=False))
            persisted = await persist_file_refs(store, output)
            storage_path = persisted.ref.storage_path
            assert storage_path is not None
        finally:
            os.unlink(path)

        # Simulate a remote worker that has no local file
        remote_input = _TaskInput(
            ref=FileReference(
                is_durable=True, storage_path=storage_path, local_path=None
            )
        )
        materialised = await materialize_file_refs(store, remote_input)
        assert isinstance(materialised, _TaskInput)
        assert materialised.ref.local_path is not None
        assert os.path.exists(materialised.ref.local_path)
        assert open(materialised.ref.local_path, "rb").read() == content
        os.unlink(materialised.ref.local_path)

    async def test_persist_noop_for_durable_ref(self) -> None:
        store = create_memory_store()
        ref = FileReference(is_durable=True, storage_path="file_refs/existing")
        output = _TaskOutput(ref=ref)
        result = await persist_file_refs(store, output)
        assert result.ref.storage_path == "file_refs/existing"

    async def test_materialize_noop_for_non_durable(self) -> None:
        store = create_memory_store()
        inp = _TaskInput(ref=FileReference(is_durable=False, local_path="/tmp/local"))
        result = await materialize_file_refs(store, inp)
        assert result.ref.local_path == "/tmp/local"

    async def test_materialize_fast_path_skips_download(self, tmp_path: Path) -> None:
        """Local file intact + sidecar match → no re-download."""
        store = create_memory_store()
        content = b"fast path data"
        path = _make_local_file(tmp_path, content)
        try:
            output = _TaskOutput(ref=FileReference(local_path=path, is_durable=False))
            persisted = await persist_file_refs(store, output)

            # Materialize onto the same worker (local file still present).
            inp = _TaskInput(ref=persisted.ref)
            materialised = await materialize_file_refs(store, inp)
            assert materialised.ref.local_path == path
            assert open(path, "rb").read() == content
        finally:
            os.unlink(path)


class TestPathLessMaterialiseLocation:
    """FND-4282: the interceptor never passes ``local_dir``.

    A ref carrying only a ``storage_path`` must land under the run's scratch
    directory — the one ``cleanup_files`` removes — not the system temp dir.
    """

    async def test_file_and_directory_refs_land_in_the_run_scratch_dir(
        self, tmp_path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from types import SimpleNamespace

        from temporalio import activity

        from application_sdk.execution._temporal.activity_utils import run_temp_dir
        from application_sdk.storage.ops import _put
        from application_sdk.testing.fixtures import _redirect_temporary_path

        _redirect_temporary_path(monkeypatch, str(tmp_path / "sdk-tmp"))
        monkeypatch.setattr(
            activity,
            "info",
            lambda: SimpleNamespace(workflow_id="wf-1", workflow_run_id="run-1"),
        )
        store = create_memory_store()
        await _put("hand/off.bin", b"file", store, normalize=False)
        await _put("hand/dir/a.txt", b"a", store, normalize=False)

        file_in = await materialize_file_refs(
            store,
            _TaskInput(ref=FileReference(is_durable=True, storage_path="hand/off.bin")),
        )
        dir_in = await materialize_file_refs(
            store,
            _TaskInput(ref=FileReference(is_durable=True, storage_path="hand/dir/")),
        )

        run_dir = Path(run_temp_dir()).resolve()
        assert run_dir.is_relative_to((tmp_path / "sdk-tmp").resolve())
        for ref in (file_in.ref, dir_in.ref):
            assert ref.local_path is not None
            assert Path(ref.local_path).resolve().parent == run_dir
        assert Path(file_in.ref.local_path).read_bytes() == b"file"
        assert (Path(dir_in.ref.local_path) / "a.txt").read_bytes() == b"a"


class TestDirectoryPersistMaterialize:
    async def test_persist_directory_sets_file_count(self, tmp_path) -> None:
        store = create_memory_store()
        (tmp_path / "a.txt").write_bytes(b"a")
        (tmp_path / "b.txt").write_bytes(b"b")
        sub = tmp_path / "sub"
        sub.mkdir()
        (sub / "c.txt").write_bytes(b"c")

        ref = FileReference(local_path=str(tmp_path), is_durable=False)
        output = _TaskOutput(ref=ref)
        persisted = await persist_file_refs(store, output)

        assert persisted.ref.is_durable is True
        assert persisted.ref.file_count == 3
        assert persisted.ref.storage_path is not None
        assert persisted.ref.storage_path.endswith("/")

    async def test_persist_directory_roundtrip(self, tmp_path) -> None:
        """Persist a directory then materialize on a 'different worker'."""
        store = create_memory_store()
        src = tmp_path / "src"
        src.mkdir()
        (src / "x.txt").write_bytes(b"x content")
        (src / "y.txt").write_bytes(b"y content")

        ref = FileReference(local_path=str(src), is_durable=False)
        output = _TaskOutput(ref=ref)
        persisted = await persist_file_refs(store, output)
        storage_path = persisted.ref.storage_path

        # Simulate a different worker — no local_path.
        remote_input = _TaskInput(
            ref=FileReference(
                is_durable=True, storage_path=storage_path, local_path=None
            )
        )
        materialised = await materialize_file_refs(store, remote_input)

        assert materialised.ref.local_path is not None
        local_dir = materialised.ref.local_path
        assert os.path.isdir(local_dir)
        assert (tmp_path / local_dir.lstrip("/") / "x.txt").exists() or open(
            os.path.join(local_dir, "x.txt"), "rb"
        ).read() == b"x content"
        assert materialised.ref.file_count == 2

    async def test_needs_materialize_true_for_dir_ref(self, tmp_path) -> None:
        from application_sdk.storage.file_ref_sync import _needs_materialize

        ref = FileReference(
            is_durable=True,
            storage_path="file_refs/abc/",
            local_path=str(tmp_path),
        )
        # Directory always needs materialize (no fast path), even with a
        # marker beside it.
        (tmp_path.parent / (tmp_path.name + ".sha256")).write_text("a" * 64)
        assert await _needs_materialize(ref) is True


# ---------------------------------------------------------------------------
# Deduplication: same storage_path downloaded exactly once
# ---------------------------------------------------------------------------


class _MultiRefInput(Input, allow_unbounded_fields=True):
    ref_a: FileReference = Field(default_factory=FileReference)
    ref_b: FileReference = Field(default_factory=FileReference)
    ref_c: FileReference = Field(default_factory=FileReference)


class TestMaterializeDedup:
    async def test_same_storage_path_downloaded_once(self, tmp_path: Path) -> None:
        """Three refs sharing a storage_path → one download, all get local_path."""
        store = create_memory_store()
        content = b"shared payload"
        path = _make_local_file(tmp_path, content)
        try:
            output = _TaskOutput(ref=FileReference(local_path=path, is_durable=False))
            persisted = await persist_file_refs(store, output)
            storage_path = persisted.ref.storage_path
            assert storage_path is not None
        finally:
            os.unlink(path)

        # Three refs all point at the same remote storage_path, none have local files.
        inp = _MultiRefInput(
            ref_a=FileReference(is_durable=True, storage_path=storage_path),
            ref_b=FileReference(is_durable=True, storage_path=storage_path),
            ref_c=FileReference(is_durable=True, storage_path=storage_path),
        )

        download_count = 0
        original_materialize = None

        from application_sdk.storage import reference as _ref_mod

        original_materialize = _ref_mod.materialize_file_reference

        async def _counting_materialize(store, ref, **kwargs):
            nonlocal download_count
            download_count += 1
            return await original_materialize(store, ref, **kwargs)

        _ref_mod.materialize_file_reference = _counting_materialize
        try:
            result = await materialize_file_refs(store, inp)
        finally:
            _ref_mod.materialize_file_reference = original_materialize

        # Only one actual download despite three refs.
        assert download_count == 1

        # All three fields have a local_path set and the content is correct.
        for field_name in ("ref_a", "ref_b", "ref_c"):
            local = getattr(result, field_name).local_path
            assert local is not None, f"{field_name}.local_path is None"
            assert os.path.exists(local), f"{field_name}.local_path does not exist"
            assert open(local, "rb").read() == content

    async def test_different_storage_paths_both_downloaded(
        self, tmp_path: Path
    ) -> None:
        """Two refs with different storage_paths → two independent downloads."""
        store = create_memory_store()
        content_a = b"payload A"
        content_b = b"payload B"
        path_a = _make_local_file(tmp_path, content_a)
        path_b = _make_local_file(tmp_path, content_b)
        try:
            p_a = await persist_file_refs(
                store,
                _TaskOutput(ref=FileReference(local_path=path_a, is_durable=False)),
            )
            p_b = await persist_file_refs(
                store,
                _TaskOutput(ref=FileReference(local_path=path_b, is_durable=False)),
            )
        finally:
            os.unlink(path_a)
            os.unlink(path_b)

        inp = _MultiRefInput(
            ref_a=FileReference(is_durable=True, storage_path=p_a.ref.storage_path),
            ref_b=FileReference(is_durable=True, storage_path=p_b.ref.storage_path),
            ref_c=FileReference(is_durable=True, storage_path=p_a.ref.storage_path),
        )

        result = await materialize_file_refs(store, inp)

        assert open(result.ref_a.local_path, "rb").read() == content_a
        assert open(result.ref_b.local_path, "rb").read() == content_b
        # ref_c shares storage_path with ref_a — same content.
        assert open(result.ref_c.local_path, "rb").read() == content_a


# ---------------------------------------------------------------------------
# Concurrency: refs are processed concurrently, not sequentially
# ---------------------------------------------------------------------------


class TestMaterializeConcurrency:
    async def test_concurrent_downloads_complete(self, tmp_path: Path) -> None:
        """Multiple distinct refs complete when run concurrently."""

        store = create_memory_store()
        paths = [_make_local_file(tmp_path, f"content {i}".encode()) for i in range(4)]
        storage_paths = []
        try:
            for p in paths:
                persisted = await persist_file_refs(
                    store,
                    _TaskOutput(ref=FileReference(local_path=p, is_durable=False)),
                )
                storage_paths.append(persisted.ref.storage_path)
        finally:
            for p in paths:
                os.unlink(p)

        # Build an input with 4 distinct durable refs.
        class _FourRefInput(Input, allow_unbounded_fields=True):
            r0: FileReference = Field(default_factory=FileReference)
            r1: FileReference = Field(default_factory=FileReference)
            r2: FileReference = Field(default_factory=FileReference)
            r3: FileReference = Field(default_factory=FileReference)

        inp = _FourRefInput(
            r0=FileReference(is_durable=True, storage_path=storage_paths[0]),
            r1=FileReference(is_durable=True, storage_path=storage_paths[1]),
            r2=FileReference(is_durable=True, storage_path=storage_paths[2]),
            r3=FileReference(is_durable=True, storage_path=storage_paths[3]),
        )

        result = await materialize_file_refs(store, inp)

        for i, field in enumerate(("r0", "r1", "r2", "r3")):
            local = getattr(result, field).local_path
            assert local is not None
            assert open(local, "rb").read() == f"content {i}".encode()


# ---------------------------------------------------------------------------
# Lazy materialization: Lazy-marked fields are left as durable refs
# ---------------------------------------------------------------------------


class _LazyInput(Input, allow_unbounded_fields=True):
    eager: FileReference = Field(default_factory=FileReference)
    lazy: Annotated[FileReference, Lazy()] = Field(default_factory=FileReference)


class TestLazyMaterialization:
    async def test_lazy_field_not_downloaded(self, tmp_path: Path) -> None:
        """Eager field is materialized; Lazy-marked field is left as durable ref."""
        store = create_memory_store()
        content = b"lazy test payload"
        path = _make_local_file(tmp_path, content)
        try:
            from application_sdk.storage.file_ref_sync import persist_file_refs

            persisted = await persist_file_refs(
                store,
                _TaskOutput(ref=FileReference(local_path=path, is_durable=False)),
            )
            storage_path = persisted.ref.storage_path
            assert storage_path is not None
        finally:
            os.unlink(path)

        inp = _LazyInput(
            eager=FileReference(
                is_durable=True, storage_path=storage_path, local_path=None
            ),
            lazy=FileReference(
                is_durable=True, storage_path=storage_path, local_path=None
            ),
        )

        result = await materialize_file_refs(store, inp)

        # Eager field: downloaded and local_path set.
        assert result.eager.local_path is not None
        assert os.path.exists(result.eager.local_path)
        assert open(result.eager.local_path, "rb").read() == content

        # Lazy field: still durable, local_path unchanged (still None).
        assert result.lazy.is_durable is True
        assert result.lazy.local_path is None
        assert result.lazy.storage_path == storage_path

    async def test_lazy_field_stays_durable_when_sibling_downloads_same_path(
        self, tmp_path: Path
    ) -> None:
        """Even when eager sibling downloads the same storage_path, lazy field stays durable."""
        store = create_memory_store()
        content = b"shared lazy sibling payload"
        path = _make_local_file(tmp_path, content)
        try:
            from application_sdk.storage.file_ref_sync import persist_file_refs

            persisted = await persist_file_refs(
                store,
                _TaskOutput(ref=FileReference(local_path=path, is_durable=False)),
            )
            storage_path = persisted.ref.storage_path
            assert storage_path is not None
        finally:
            os.unlink(path)

        inp = _LazyInput(
            eager=FileReference(
                is_durable=True, storage_path=storage_path, local_path=None
            ),
            lazy=FileReference(
                is_durable=True, storage_path=storage_path, local_path=None
            ),
        )

        result = await materialize_file_refs(store, inp)

        # Eager sibling was downloaded.
        assert result.eager.local_path is not None

        # Lazy field is untouched — still durable, no local_path.
        assert result.lazy.is_durable is True
        assert result.lazy.local_path is None


class _LazyInner(BaseModel):
    ref: FileReference = Field(default_factory=FileReference)


class _LazyContainersInput(Input, allow_unbounded_fields=True):
    eager: FileReference = Field(default_factory=FileReference)
    many: Annotated[list[FileReference], Lazy(), MaxItems(5)] = Field(
        default_factory=list
    )
    by_table: Annotated[dict[str, FileReference], Lazy(), MaxItems(5)] = Field(
        default_factory=dict
    )
    nested: Annotated[_LazyInner | None, Lazy()] = None


class TestLazyOnContainers:
    """FND-6195: ``Lazy`` skips the whole field, whatever its shape.

    Before, only a field whose value was itself a ``FileReference`` was
    skipped, so a ``Lazy`` list or dict of refs was downloaded in full.
    """

    @staticmethod
    async def _durable_paths(tmp_path: Path, n: int) -> tuple[object, list[str]]:
        store = create_memory_store()
        paths: list[str] = []
        for i in range(n):
            local = _make_local_file(tmp_path, f"lazy container {i}".encode())
            try:
                persisted = await persist_file_refs(
                    store,
                    _TaskOutput(ref=FileReference(local_path=local, is_durable=False)),
                )
            finally:
                os.unlink(local)
            assert persisted.ref.storage_path is not None
            paths.append(persisted.ref.storage_path)
        return store, paths

    @staticmethod
    def _durable(storage_path: str) -> FileReference:
        return FileReference(is_durable=True, storage_path=storage_path)

    async def test_lazy_list_dict_and_model_fields_are_not_downloaded(
        self, tmp_path: Path
    ) -> None:
        store, paths = await self._durable_paths(tmp_path, 4)
        inp = _LazyContainersInput(
            eager=self._durable(paths[0]),
            many=[self._durable(paths[1]), self._durable(paths[2])],
            by_table={"t1": self._durable(paths[2]), "t2": self._durable(paths[3])},
            nested=_LazyInner(ref=self._durable(paths[3])),
        )

        result = await materialize_file_refs(store, inp)

        # The eager sibling is still downloaded.
        assert result.eager.local_path is not None
        assert open(result.eager.local_path, "rb").read() == b"lazy container 0"
        # Every ref under a Lazy field is left as the durable ref it was.
        lazy_refs = [
            *result.many,
            *result.by_table.values(),
            *([result.nested.ref] if result.nested else []),
        ]
        assert len(lazy_refs) == 5
        for ref in lazy_refs:
            assert ref.is_durable is True
            assert ref.local_path is None
        assert result.many == inp.many
        assert result.by_table == inp.by_table
        assert result.nested is inp.nested

    async def test_only_lazy_containers_skips_every_download(
        self, tmp_path: Path
    ) -> None:
        store, paths = await self._durable_paths(tmp_path, 2)
        inp = _LazyContainersInput(
            many=[self._durable(paths[0])],
            by_table={"t": self._durable(paths[1])},
        )

        result = await materialize_file_refs(store, inp)

        # Nothing to materialise: the input comes back as itself.
        assert result is inp

    async def test_lazy_container_ref_shared_with_eager_field_stays_durable(
        self, tmp_path: Path
    ) -> None:
        """An eager download of the same key does not leak into a Lazy list."""
        store, paths = await self._durable_paths(tmp_path, 1)
        inp = _LazyContainersInput(
            eager=self._durable(paths[0]),
            many=[self._durable(paths[0])],
        )

        result = await materialize_file_refs(store, inp)

        assert result.eager.local_path is not None
        assert result.many[0].local_path is None
        assert result.many[0].is_durable is True

    async def test_each_skipped_ref_is_logged_once(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The scatter pass reuses the filter but does not log the skips again."""
        from application_sdk.storage import file_ref_sync

        events: list[tuple[str, object]] = []
        real_debug = file_ref_sync.logger.debug

        def _record(msg: str, *args: object, **kwargs: object) -> None:
            events.append((msg, kwargs.get("storage_path")))
            real_debug(msg, *args, **kwargs)

        monkeypatch.setattr(file_ref_sync.logger, "debug", _record)
        store, paths = await self._durable_paths(tmp_path, 3)
        inp = _LazyContainersInput(
            # An eager ref that needs a download, so the scatter pass runs.
            eager=self._durable(paths[0]),
            many=[self._durable(paths[1]), self._durable(paths[2])],
        )

        result = await materialize_file_refs(store, inp)

        assert result.eager.local_path is not None
        skipped = [p for msg, p in events if msg == "file_ref.materialize.lazy_skipped"]
        assert sorted(skipped) == sorted(paths[1:])


class TestPersistRefusesSensitivePaths:
    """FND-3796: the interceptor's persist applies ``App.upload()``'s guard.

    Both now run on one upload engine, which checks the root it is handed. A
    task returning a ref to a credentials directory had it uploaded before.
    """

    async def test_a_credentials_directory_is_not_uploaded(
        self, tmp_path: Path
    ) -> None:
        import pytest

        from application_sdk.storage.batch import list_keys
        from application_sdk.storage.errors import UnsafeUploadPathError

        store = create_memory_store()
        aws = tmp_path / ".aws"
        aws.mkdir()
        (aws / "credentials").write_bytes(b"[default]\n")
        output = _TaskOutput(ref=FileReference(local_path=str(aws), is_durable=False))

        with pytest.raises(UnsafeUploadPathError):
            await persist_file_refs(store, output, output_path="artifacts/run")

        assert await list_keys("", store, normalize=False) == []

    async def test_an_env_file_is_not_uploaded(self, tmp_path: Path) -> None:
        import pytest

        from application_sdk.storage.errors import UnsafeUploadPathError

        env = tmp_path / ".env"
        env.write_bytes(b"TOKEN=placeholder\n")
        output = _TaskOutput(ref=FileReference(local_path=str(env), is_durable=False))

        with pytest.raises(UnsafeUploadPathError):
            await persist_file_refs(create_memory_store(), output)

    async def test_a_temp_directory_is_still_persisted(self) -> None:
        """The paths tasks really return — system temp dirs (``/private/var``
        on macOS) — pass the guard."""
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "part-0.json").write_bytes(b"{}")
            output = _TaskOutput(ref=FileReference(local_path=d, is_durable=False))

            persisted = await persist_file_refs(
                create_memory_store(), output, output_path="artifacts/run"
            )

        assert persisted.ref.is_durable is True
        assert persisted.ref.manifest_path is not None


class TestDirectoryUploadGuardCoversTheTree:
    """lens F-8a73a1 / F-4c4d7a on #4332: the guard checked only the root.

    An exact protected root (``/etc``) slipped past the ``"/etc/"`` prefix, and
    an ordinary directory holding a ``.env`` or ``.aws/credentials`` uploaded
    them. Both the interceptor's persist and ``transfer.upload`` refuse now.
    """

    @staticmethod
    def _tree_with(tmp_path: Path, rel: str) -> Path:
        root = tmp_path / "export"
        (root / "data").mkdir(parents=True)
        (root / "data" / "part-0.json").write_bytes(b"{}")
        secret = root / rel
        secret.parent.mkdir(parents=True, exist_ok=True)
        secret.write_bytes(b"placeholder\n")
        return root

    @pytest.mark.parametrize(
        "rel", [".env", "nested/.env.local", ".aws/credentials", "x/.ssh/id_rsa"]
    )
    @pytest.mark.parametrize("path", ["persist", "upload"])
    async def test_a_sensitive_file_inside_the_tree_refuses_the_upload(
        self, tmp_path: Path, rel: str, path: str
    ) -> None:
        from application_sdk.storage.batch import list_keys
        from application_sdk.storage.errors import UnsafeUploadPathError
        from application_sdk.storage.transfer import upload

        store = create_memory_store()
        root = self._tree_with(tmp_path, rel)

        with pytest.raises(UnsafeUploadPathError) as excinfo:
            if path == "persist":
                await persist_file_refs(
                    store,
                    _TaskOutput(
                        ref=FileReference(local_path=str(root), is_durable=False)
                    ),
                    output_path="artifacts/run",
                )
            else:
                await upload(str(root), "out/", store=store)

        assert excinfo.value.unsafe_path == str(root / rel)
        # Refused before any byte moved.
        assert await list_keys("", store, normalize=False) == []

    @pytest.mark.parametrize(
        "pattern",
        # The native spelling, built by the OS's own separator, and the
        # ``/`` spelling the docs use: each must block on every platform.
        [os.sep + "secrets" + os.sep, "/secrets/"],
        ids=["native-separator", "forward-slash"],
    )
    async def test_a_user_blocked_pattern_inside_the_tree_refuses_the_upload(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, pattern: str
    ) -> None:
        from application_sdk.storage.errors import UnsafeUploadPathError

        monkeypatch.setenv("ATLAN_UPLOAD_FILE_BLOCKED_PATHS", pattern)
        root = self._tree_with(tmp_path, str(Path("secrets") / "token.txt"))

        with pytest.raises(UnsafeUploadPathError):
            await persist_file_refs(
                create_memory_store(),
                _TaskOutput(ref=FileReference(local_path=str(root), is_durable=False)),
                output_path="artifacts/run",
            )

    @pytest.mark.skipif(sys.platform == "win32", reason="Unix-only system paths")
    @pytest.mark.parametrize("root", ["/etc", "/etc/", "/dev"])
    async def test_an_exact_protected_root_is_refused(self, root: str) -> None:
        from application_sdk.storage.errors import UnsafeUploadPathError
        from application_sdk.storage.transfer import upload

        with pytest.raises(UnsafeUploadPathError):
            await persist_file_refs(
                create_memory_store(),
                _TaskOutput(ref=FileReference(local_path=root, is_durable=False)),
                output_path="artifacts/run",
            )
        with pytest.raises(UnsafeUploadPathError):
            await upload(root, "out/", store=create_memory_store())


class TestGuardRefusesRootsUnderSensitiveAncestors:
    """lens F-afaa64 on #4332: a directory root *inside* ``.env*`` passed.

    The root check tested ``.env*`` only when the root was a file, and the
    tree check sees only paths below the root, so ``/tmp/.env.local/output``
    and everything in it was uploaded.
    """

    @pytest.mark.parametrize(
        "ancestor", [".env", ".env.local", ".aws", ".ssh"], ids=lambda a: a
    )
    @pytest.mark.parametrize("path", ["persist", "upload"])
    async def test_a_root_below_a_sensitive_directory_is_refused(
        self, tmp_path: Path, ancestor: str, path: str
    ) -> None:
        from application_sdk.storage.batch import list_keys
        from application_sdk.storage.errors import UnsafeUploadPathError
        from application_sdk.storage.transfer import upload

        root = tmp_path / ancestor / "output"
        root.mkdir(parents=True)
        (root / "part-0.json").write_bytes(b"{}")
        store = create_memory_store()

        with pytest.raises(UnsafeUploadPathError):
            if path == "persist":
                await persist_file_refs(
                    store,
                    _TaskOutput(
                        ref=FileReference(local_path=str(root), is_durable=False)
                    ),
                    output_path="artifacts/run",
                )
            else:
                await upload(str(root), "out/", store=store)

        assert await list_keys("", store, normalize=False) == []


class TestBlockedPathPatternsAreSeparatorAgnostic:
    """``ATLAN_UPLOAD_FILE_BLOCKED_PATHS`` matches whichever separator either
    side was written with. It compared against ``str(path)``, so on Windows a
    pattern written ``/custom/secrets/`` never matched. Pure paths make the
    Windows case run on every CI runner, not only the Windows jobs."""

    @pytest.mark.parametrize(
        "pattern", ["/secrets/", "\\secrets\\"], ids=["forward", "backslash"]
    )
    @pytest.mark.parametrize(
        "path",
        [
            PureWindowsPath("C:/work/export/secrets/token.txt"),
            PurePosixPath("/work/export/secrets/token.txt"),
        ],
        ids=["windows", "posix"],
    )
    def test_either_spelling_matches_either_platform(
        self, monkeypatch: pytest.MonkeyPatch, pattern: str, path: PurePath
    ) -> None:
        from application_sdk.storage.reference import (
            _is_user_blocked,
            _parse_blocked_paths,
        )

        monkeypatch.setenv("ATLAN_UPLOAD_FILE_BLOCKED_PATHS", pattern)

        assert _is_user_blocked(path, _parse_blocked_paths())

    def test_an_unrelated_path_is_not_blocked(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from application_sdk.storage.reference import (
            _is_user_blocked,
            _parse_blocked_paths,
        )

        monkeypatch.setenv("ATLAN_UPLOAD_FILE_BLOCKED_PATHS", "/secrets/")

        assert not _is_user_blocked(
            PureWindowsPath("C:/work/export/secretsauce/t.txt"),
            _parse_blocked_paths(),
        )


# ---------------------------------------------------------------------------
# First failure: no sibling outlives the raise (FND-4277)
# ---------------------------------------------------------------------------


class _ThreeRefOutput(Output, allow_unbounded_fields=True):
    r0: FileReference = Field(default_factory=FileReference)
    r1: FileReference = Field(default_factory=FileReference)
    r2: FileReference = Field(default_factory=FileReference)


class TestFirstFailureStopsSiblings:
    async def test_materialize_failure_cancels_and_drains_siblings(
        self, monkeypatch
    ) -> None:
        from application_sdk.storage import reference as _ref_mod

        probe = SiblingProbe(siblings=2)
        order = {"p/r0": 0, "p/r1": 1}

        async def _materialize(store, ref, **kwargs):
            if ref.storage_path == "p/bad":
                await probe.fail(StorageError("bad ref"))
            await probe.sibling(order[ref.storage_path])
            return ref

        monkeypatch.setattr(_ref_mod, "materialize_file_reference", _materialize)
        inp = _MultiRefInput(
            ref_a=FileReference(is_durable=True, storage_path="p/r0"),
            ref_b=FileReference(is_durable=True, storage_path="p/bad"),
            ref_c=FileReference(is_durable=True, storage_path="p/r1"),
        )

        with pytest.raises(StorageError, match="bad ref"):
            await materialize_file_refs(create_memory_store(), inp)

        await probe.assert_no_sibling_outlived_the_raise()

    async def test_persist_failure_cancels_drains_and_stays_typed(
        self, monkeypatch, tmp_path
    ) -> None:
        """A lone ``AppError`` that is not a ``StorageError`` reaches the
        activity boundary bare, as it did through ``asyncio.gather`` — a group
        would lose the typed, non-retryable translation it maps to."""
        from application_sdk.storage import reference as _ref_mod

        probe = SiblingProbe(siblings=2)
        paths = {}
        for name in ("r0", "r1", "bad"):
            path = tmp_path / name
            path.write_bytes(b"x")
            paths[str(path)] = name

        async def _persist(store, ref, **kwargs):
            name = paths[ref.local_path]
            if name == "bad":
                await probe.fail(UnsafeUploadPathError(unsafe_path=ref.local_path))
            await probe.sibling(int(name[1:]))
            return ref

        monkeypatch.setattr(_ref_mod, "persist_file_reference", _persist)
        by_name = {name: path for path, name in paths.items()}
        output = _ThreeRefOutput(
            r0=FileReference(local_path=by_name["r0"]),
            r1=FileReference(local_path=by_name["bad"]),
            r2=FileReference(local_path=by_name["r1"]),
        )

        with pytest.raises(UnsafeUploadPathError) as exc_info:
            await persist_file_refs(create_memory_store(), output)

        assert not isinstance(exc_info.value, BaseExceptionGroup)
        await probe.assert_no_sibling_outlived_the_raise()

    async def test_check_failure_cancels_and_drains_siblings(self, monkeypatch) -> None:
        """The needs-materialise pass hashes local files in threads; one check
        failing must not leave the others hashing after the raise."""
        from application_sdk.storage import file_ref_sync as _sync_mod

        probe = SiblingProbe(siblings=2)
        order = {"p/r0": 0, "p/r1": 1}

        async def _needs(ref, rehashes=None):
            if ref.storage_path == "p/bad":
                await probe.fail(OSError("unreadable local copy"))
            await probe.sibling(order[ref.storage_path])
            return False

        monkeypatch.setattr(_sync_mod, "_needs_materialize", _needs)
        inp = _MultiRefInput(
            ref_a=FileReference(is_durable=True, storage_path="p/r0"),
            ref_b=FileReference(is_durable=True, storage_path="p/bad"),
            ref_c=FileReference(is_durable=True, storage_path="p/r1"),
        )

        with pytest.raises(OSError, match="unreadable local copy"):
            await materialize_file_refs(create_memory_store(), inp)

        await probe.assert_no_sibling_outlived_the_raise()

    async def test_check_failure_leaves_no_shared_rehash_running(
        self, monkeypatch, tmp_path
    ) -> None:
        """Two refs naming one UNVERIFIED local copy share a single rehash
        task, which the fan-out does not own. A third ref's check failing
        must not leave that rehash running after the raise."""
        from application_sdk.storage import file_ref_sync as _sync_mod

        shared = tmp_path / "shared.bin"
        shared.write_bytes(b"x")
        rehash_started = threading.Event()
        rehash_tasks: list[asyncio.Task[object]] = []

        def _local_copy(ref):
            if ref.storage_path == "p/bad":
                if not rehash_started.wait(5.0):
                    raise AssertionError("shared rehash did not start")
                raise OSError("unreadable local copy")
            return _sync_mod._LocalCopy.UNVERIFIED

        async def _rehash(local_path):
            task = asyncio.current_task()
            assert task is not None
            rehash_tasks.append(task)
            rehash_started.set()
            await asyncio.sleep(30)  # only cancellation ends it
            return True

        monkeypatch.setattr(_sync_mod, "_local_copy", _local_copy)
        monkeypatch.setattr(_sync_mod, "_rehash_matches_marker", _rehash)
        inp = _MultiRefInput(
            ref_a=FileReference(
                is_durable=True, storage_path="p/r0", local_path=str(shared)
            ),
            ref_b=FileReference(is_durable=True, storage_path="p/bad"),
            ref_c=FileReference(
                is_durable=True, storage_path="p/r1", local_path=str(shared)
            ),
        )

        with pytest.raises(OSError, match="unreadable local copy"):
            await materialize_file_refs(create_memory_store(), inp)

        assert len(rehash_tasks) == 1, "refs naming one path share one rehash"
        assert rehash_tasks[0].done(), "shared rehash still running after raise"


# ---------------------------------------------------------------------------
# A failed persist leaves nothing it uploaded behind (FND-5450)
# ---------------------------------------------------------------------------


class _TwoRefOutput(Output, allow_unbounded_fields=True):
    a: FileReference = Field(default_factory=FileReference)
    b: FileReference = Field(default_factory=FileReference)


async def _stored_keys(store) -> list[str]:
    import obstore

    return sorted(str(item["path"]) for batch in obstore.list(store) for item in batch)


def _fail_b_after_a(monkeypatch, failing_local_path: str) -> None:
    """Make the persist of *failing_local_path* raise once every other ref's
    real upload has finished, so the siblings are done, not cancelled."""
    from application_sdk.storage import reference as _ref_mod

    real_persist = _ref_mod.persist_file_reference
    others_done = asyncio.Event()

    async def _persist(store, ref, **kwargs):
        if ref.local_path == failing_local_path:
            await asyncio.wait_for(others_done.wait(), 5.0)
            raise StorageError("upload of b failed")
        result = await real_persist(store, ref, **kwargs)
        others_done.set()
        return result

    monkeypatch.setattr(_ref_mod, "persist_file_reference", _persist)


class TestFailedPersistDiscardsFinishedSiblings:
    async def test_two_file_refs_second_fails_leaves_store_empty(
        self, monkeypatch, tmp_path
    ) -> None:
        a = tmp_path / "a.json"
        a.write_bytes(b"rows of a")
        b = tmp_path / "b.json"
        b.write_bytes(b"rows of b")
        _fail_b_after_a(monkeypatch, str(b))
        store = create_memory_store()
        output = _TwoRefOutput(
            a=FileReference(local_path=str(a)), b=FileReference(local_path=str(b))
        )

        # Two attempts, as a Temporal retry would make: before the fix each
        # left a's object and sidecar under a fresh UUID key.
        for _ in range(2):
            with pytest.raises(StorageError, match="upload of b failed"):
                await persist_file_refs(store, output)

        assert await _stored_keys(store) == []

    async def test_empty_storage_path_counts_as_unpinned(
        self, monkeypatch, tmp_path
    ) -> None:
        """Persist reads ``storage_path=""`` as no pin and generates a key, so
        that key is this attempt's alone and is deleted too."""
        a = tmp_path / "a.json"
        a.write_bytes(b"rows of a")
        b = tmp_path / "b.json"
        b.write_bytes(b"rows of b")
        _fail_b_after_a(monkeypatch, str(b))
        store = create_memory_store()
        output = _TwoRefOutput(
            a=FileReference(local_path=str(a), storage_path=""),
            b=FileReference(local_path=str(b)),
        )

        with pytest.raises(StorageError, match="upload of b failed"):
            await persist_file_refs(store, output)

        assert await _stored_keys(store) == []

    async def test_directory_sibling_and_its_manifest_are_deleted(
        self, monkeypatch, tmp_path
    ) -> None:
        a = tmp_path / "a"
        (a / "sub").mkdir(parents=True)
        (a / "one.json").write_bytes(b"1")
        (a / "sub" / "two.json").write_bytes(b"2")
        b = tmp_path / "b.json"
        b.write_bytes(b"rows of b")
        _fail_b_after_a(monkeypatch, str(b))
        store = create_memory_store()
        output = _TwoRefOutput(
            a=FileReference(local_path=str(a)), b=FileReference(local_path=str(b))
        )

        with pytest.raises(StorageError, match="upload of b failed"):
            await persist_file_refs(store, output)

        assert await _stored_keys(store) == []

    async def test_pinned_sibling_is_kept(self, monkeypatch, tmp_path) -> None:
        """A pinned key is rewritten in place by the retry, and a PERSISTENT
        pin is shared across runs, so it is not this attempt's to delete."""
        a = tmp_path / "a.json"
        a.write_bytes(b"rows of a")
        b = tmp_path / "b.json"
        b.write_bytes(b"rows of b")
        _fail_b_after_a(monkeypatch, str(b))
        store = create_memory_store()
        output = _TwoRefOutput(
            a=FileReference(local_path=str(a), storage_path="pinned/a.json"),
            b=FileReference(local_path=str(b)),
        )

        with pytest.raises(StorageError, match="upload of b failed"):
            await persist_file_refs(store, output)

        assert await _stored_keys(store) == ["pinned/a.json", "pinned/a.json.sha256"]

    async def test_delete_failure_does_not_replace_the_persist_error(
        self, monkeypatch, tmp_path
    ) -> None:
        from application_sdk.storage import ops as _ops_mod

        a = tmp_path / "a.json"
        a.write_bytes(b"rows of a")
        b = tmp_path / "b.json"
        b.write_bytes(b"rows of b")
        _fail_b_after_a(monkeypatch, str(b))

        attempted: list[str] = []

        async def _delete(key, *args, **kwargs):
            attempted.append(key)
            raise StorageError("delete denied")

        monkeypatch.setattr(_ops_mod, "delete", _delete)
        output = _TwoRefOutput(
            a=FileReference(local_path=str(a)), b=FileReference(local_path=str(b))
        )

        with pytest.raises(StorageError, match="upload of b failed"):
            await persist_file_refs(create_memory_store(), output)

        assert len(attempted) == 1 and attempted[0].startswith("file_refs/")


# ---------------------------------------------------------------------------
# The shared walk (_walk_file_refs / _map_file_refs) — FND-6194
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _SlotBox:
    ref: FileReference
    note: str = "n"


@dataclass
class _PostInitBox:
    ref: FileReference
    derived: FileReference | None = dataclasses.field(default=None, init=False)
    post_init_calls: int = dataclasses.field(default=0, init=False)

    def __post_init__(self) -> None:
        self.post_init_calls += 1


@dataclass
class _PendingBox:
    ref: FileReference
    # No default and not in __init__: unset until app code assigns it.
    pending: FileReference = dataclasses.field(init=False)


class _Pair(NamedTuple):
    left: FileReference
    right: int


class _ExtrasModel(BaseModel):
    model_config = ConfigDict(extra="allow")
    typed: FileReference


def _tag(ref: FileReference) -> FileReference:
    return ref.model_copy(update={"storage_path": f"tagged/{ref.local_path}"})


class TestSharedWalk:
    def test_an_untouched_tree_is_returned_as_itself(self) -> None:
        tree = {
            "a": [frozenset({FileReference(local_path="x")})],
            "b": _SlotBox(ref=FileReference(local_path="y")),
            "c": deque([1, 2]),
        }

        assert _map_file_refs(tree, lambda r: r) is tree

    def test_a_named_tuple_keeps_its_class(self) -> None:
        out = _map_file_refs(_Pair(FileReference(local_path="a"), 1), _tag)

        assert isinstance(out, _Pair)
        assert out.left.storage_path == "tagged/a"

    def test_a_deque_keeps_its_maxlen(self) -> None:
        out = _map_file_refs(deque([FileReference(local_path="a")], maxlen=3), _tag)

        assert isinstance(out, deque) and out.maxlen == 3
        assert out[0].storage_path == "tagged/a"

    def test_a_frozen_slotted_dataclass_is_copied_not_mutated(self) -> None:
        box = _SlotBox(ref=FileReference(local_path="a"))

        out = _map_file_refs(box, _tag)

        assert isinstance(out, _SlotBox) and out is not box
        assert out.ref.storage_path == "tagged/a" and out.note == "n"
        assert box.ref.storage_path is None

    def test_a_dataclass_rebuild_skips_post_init_and_reaches_init_false_fields(
        self,
    ) -> None:
        box = _PostInitBox(ref=FileReference(local_path="a"))
        box.derived = FileReference(local_path="b")

        out = _map_file_refs(box, _tag)

        assert out.ref.storage_path == "tagged/a"
        assert out.derived.storage_path == "tagged/b"
        assert out.post_init_calls == 1

    async def test_an_unset_init_false_field_is_skipped_not_raised(
        self, tmp_path: Path
    ) -> None:
        """An unassigned ``init=False`` field holds nothing; its sibling still moves."""
        box = _PendingBox(ref=FileReference(local_path=_make_local_file(tmp_path)))
        assert not hasattr(box, "pending")

        assert [n.field for n in iter_named_file_refs(box)] == ["ref"]
        assert has_refs_to_persist(box)
        persisted = await persist_file_refs(create_memory_store(), box)

        assert isinstance(persisted, _PendingBox)
        assert persisted.ref.is_durable
        assert not hasattr(persisted, "pending")

    def test_model_extras_are_walked_and_rebuilt(self) -> None:
        model = _ExtrasModel(typed=FileReference(local_path="a"))
        model = model.model_copy(update={"state": [FileReference(local_path="b")]})

        named = list(iter_named_file_refs(model))
        out = _map_file_refs(model, _tag)

        assert [(n.field, n.owner, n.ref.local_path) for n in named] == [
            ("typed", _ExtrasModel, "a"),
            ("state", _ExtrasModel, "b"),
        ]
        assert out.typed.storage_path == "tagged/a"
        assert (out.model_extra or {})["state"][0].storage_path == "tagged/b"

    def test_a_dataclass_is_the_owner_of_its_fields(self) -> None:
        (named,) = iter_named_file_refs([_SlotBox(ref=FileReference())])

        assert (named.field, named.owner) == ("ref", _SlotBox)

    def test_descend_skips_a_field_in_both_forms(self) -> None:
        box = _SlotBox(ref=FileReference(local_path="a"))

        def skip_ref(parent: object, name: str, value: object) -> bool:
            return name != "ref"

        assert list(_walk_file_refs(box, descend=skip_ref)) == []
        assert _map_file_refs(box, _tag, descend=skip_ref) is box

    def test_on_dict_sees_the_mapped_copy(self) -> None:
        raw = {"store": "upstream", "n": 1}

        def rewrite(mapped: dict) -> dict:
            if "store" in mapped:
                mapped["store"] = "deployment"
            return mapped

        out = _map_file_refs({"inner": raw}, lambda r: r, on_dict=rewrite)

        assert out == {"inner": {"store": "deployment", "n": 1}}
        assert raw["store"] == "upstream"


# ---------------------------------------------------------------------------
# Persist: two refs pinned to one storage_path (FND-6196)
# ---------------------------------------------------------------------------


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
