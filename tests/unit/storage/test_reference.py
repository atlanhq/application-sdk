"""Unit tests for storage.reference using MemoryStore (no real I/O)."""

from __future__ import annotations

import asyncio
import hashlib
from pathlib import Path
from typing import ClassVar
from unittest.mock import patch

import pytest

from application_sdk.contracts.types import FileReference, StorageTier
from application_sdk.storage import ops
from application_sdk.storage._local_marker import read_local_marker
from application_sdk.storage.errors import StorageError, StorageNotFoundError
from application_sdk.storage.ops import ObjectMeta, _get_bytes, _put, get_file_meta
from application_sdk.storage.reference import (
    _materialize_single_file,
    _write_local_sidecar,
    materialize_file_reference,
    persist_file_reference,
)


def _hash_bytes(data: bytes) -> str:
    h = hashlib.sha256()
    h.update(data)
    return h.hexdigest()


def _marker_digest(local: Path) -> str | None:
    """The digest the local ``.sha256`` marker beside *local* records."""
    marker = read_local_marker(str(local))
    return marker.sha256 if marker is not None else None


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


# ``_sha256_hex_file`` / ``_sha256_hex_file_async`` moved to
# ``storage.integrity.sha256_file`` — the one implementation every transfer
# path shares. Its tests (including the event-loop-blocking regression from
# the dbt:process heartbeat-timeout RCA) live in ``test_integrity.py``.


class TestWriteLocalSidecar:
    def test_writes_sidecar(self, tmp_path) -> None:
        local = tmp_path / "f.txt"
        local.write_bytes(b"x")
        digest = "d" * 64
        # The digest plus the stat of the hashed bytes, as the caller took it —
        # not a fresh stat, which could bless a later write.
        _write_local_sidecar(str(local), digest, (1, 2, 3))
        assert (tmp_path / "f.txt.sha256").read_text() == f"{digest} 1 2 3"

    def test_no_fingerprint_writes_a_digest_only_marker(self, tmp_path) -> None:
        local = tmp_path / "f.txt"
        local.write_bytes(b"x")
        _write_local_sidecar(str(local), "d" * 64, None)
        assert (tmp_path / "f.txt.sha256").read_text() == "d" * 64

    def test_failure_swallowed(self, tmp_path) -> None:
        # Pointing at a directory that doesn't exist → write fails → swallowed
        bogus = str(tmp_path / "no_such_dir" / "x.txt")
        # Should NOT raise
        _write_local_sidecar(bogus, "abc", None)


class TestConcurrentMaterialize:
    """Concurrent activities sharing one local_path must not race (CONNECT-1126).

    ``local_path`` is a deterministic function of (run, stage, entity), so two
    activities of one run dispatched together hand the SDK the same
    destination. The materialise-and-verify step must hold a per-path lock:
    the second caller waits, re-checks, and reuses the file — it must not
    start a second download under the first.
    """

    async def test_shared_local_path_downloads_once(self, store, tmp_path) -> None:
        content = b'{"row": 1}\n'
        digest = _hash_bytes(content)
        await _put("runs/raw/records.json", content, store, normalize=False)
        await _put(
            "runs/raw/records.json.sha256", digest.encode(), store, normalize=False
        )

        local = tmp_path / "records.json"

        def make_ref() -> FileReference:
            return FileReference(
                local_path=str(local),
                storage_path="runs/raw/records.json",
                is_durable=True,
            )

        calls = 0

        async def slow_download(key, *, local_path, store, **kw):
            nonlocal calls
            calls += 1
            await asyncio.sleep(0.05)
            Path(local_path).write_bytes(content)
            return digest

        with patch("application_sdk.storage.ops.download_file", new=slow_download):
            ref_a, ref_b = await asyncio.gather(
                materialize_file_reference(store, make_ref()),
                materialize_file_reference(store, make_ref()),
            )

        assert calls == 1, "second concurrent materialise started a duplicate download"
        assert local.read_bytes() == content
        assert ref_a.local_path == ref_b.local_path == str(local)


# ---------------------------------------------------------------------------
# persist_file_reference
# ---------------------------------------------------------------------------


class TestPersistFileReference:
    async def test_already_durable_short_circuits(self, store) -> None:
        ref = FileReference(local_path="/tmp/x", is_durable=True, storage_path="k/x")
        result = await persist_file_reference(store, ref)
        assert result is ref

    async def test_local_path_none_raises_storage_error(self, store) -> None:
        """BLDX-1129 anchor: exercises function-local
        `from application_sdk.storage.errors import StorageError`."""
        ref = FileReference(local_path=None, is_durable=False)
        with pytest.raises(StorageError):
            await persist_file_reference(store, ref)

    async def test_single_file_upload_with_explicit_key(self, store, tmp_path) -> None:
        f = tmp_path / "data.bin"
        f.write_bytes(b"payload")
        ref = FileReference(local_path=str(f))
        result = await persist_file_reference(store, ref, key="explicit/path.bin")
        assert result.is_durable is True
        assert result.storage_path == "explicit/path.bin"
        # Stored content roundtrips
        assert (
            await _get_bytes("explicit/path.bin", store, normalize=False) == b"payload"
        )
        # Stored sidecar present
        sidecar = await _get_bytes("explicit/path.bin.sha256", store, normalize=False)
        assert sidecar is not None
        assert sidecar.decode().strip() == _hash_bytes(b"payload")
        # Local sidecar created
        assert _marker_digest(tmp_path / "data.bin") == _hash_bytes(b"payload")

    async def test_single_file_generates_storage_path_when_no_key(
        self, store, tmp_path
    ) -> None:
        f = tmp_path / "data.txt"
        f.write_bytes(b"abc")
        ref = FileReference(local_path=str(f), tier=StorageTier.TRANSIENT)
        result = await persist_file_reference(store, ref)
        assert result.is_durable is True
        assert result.storage_path is not None
        # TRANSIENT tier → starts with file_refs/
        assert result.storage_path.startswith("file_refs/")
        assert result.storage_path.endswith(".txt")

    async def test_directory_upload(self, store, tmp_path) -> None:
        (tmp_path / "sub").mkdir()
        (tmp_path / "sub" / "a.txt").write_bytes(b"a")
        (tmp_path / "b.txt").write_bytes(b"b")
        ref = FileReference(local_path=str(tmp_path), tier=StorageTier.TRANSIENT)

        result = await persist_file_reference(store, ref)
        assert result.is_durable is True
        assert result.file_count == 2
        # Verify each uploaded file plus its sidecar
        prefix = result.storage_path
        assert prefix is not None
        a_key = f"{prefix}sub/a.txt"
        b_key = f"{prefix}b.txt"
        assert await _get_bytes(a_key, store, normalize=False) == b"a"
        assert await _get_bytes(b_key, store, normalize=False) == b"b"
        # Sidecars
        a_side = await _get_bytes(a_key + ".sha256", store, normalize=False)
        assert a_side is not None
        assert a_side.decode().strip() == _hash_bytes(b"a")

    async def test_retained_tier_requires_run_prefix(self, store, tmp_path) -> None:
        from application_sdk.contracts.types_errors import RunPrefixRequiredError

        f = tmp_path / "data.bin"
        f.write_bytes(b"x")
        ref = FileReference(local_path=str(f), tier=StorageTier.RETAINED)
        with pytest.raises(RunPrefixRequiredError) as exc_info:
            await persist_file_reference(store, ref)
        assert exc_info.value.code == "INVALID_INPUT_RUN_PREFIX_REQUIRED"

    async def test_retained_tier_with_output_path(self, store, tmp_path) -> None:
        f = tmp_path / "data.bin"
        f.write_bytes(b"x")
        ref = FileReference(local_path=str(f), tier=StorageTier.RETAINED)
        result = await persist_file_reference(store, ref, output_path="run/abc/123")
        assert result.is_durable is True
        assert result.storage_path is not None
        assert result.storage_path.startswith("run/abc/123/file_refs/")

    async def test_sidecar_write_failure_swallowed(self, store, tmp_path) -> None:
        """If _put for sidecar fails, persist still returns durable ref."""
        f = tmp_path / "data.bin"
        f.write_bytes(b"x")
        ref = FileReference(local_path=str(f))

        # Patch the inline-imported _put used inside persist_file_reference
        # to raise on sidecar puts (key endswith .sha256), pass-through otherwise.
        from application_sdk.storage import ops as ops_mod

        real_put = ops_mod._put

        async def flaky_put(key, data, st, **kwargs):
            if key.endswith(".sha256"):
                raise RuntimeError("sidecar fail")
            return await real_put(key, data, st, **kwargs)

        with patch.object(ops_mod, "_put", side_effect=flaky_put):
            result = await persist_file_reference(store, ref, key="some/key.bin")
        assert result.is_durable is True

    async def test_directory_sidecar_write_failure_swallowed(
        self, store, tmp_path
    ) -> None:
        (tmp_path / "a.txt").write_bytes(b"a")
        ref = FileReference(local_path=str(tmp_path), tier=StorageTier.TRANSIENT)

        from application_sdk.storage import ops as ops_mod

        real_put = ops_mod._put

        async def flaky_put(key, data, st, **kwargs):
            if key.endswith(".sha256"):
                raise RuntimeError("sidecar fail")
            return await real_put(key, data, st, **kwargs)

        with patch.object(ops_mod, "_put", side_effect=flaky_put):
            result = await persist_file_reference(store, ref)
        assert result.is_durable is True
        assert result.file_count == 1


class TestDirectoryLocalSidecars:
    """A persisted directory ref must be a same-pod cache hit (FND-3213).

    The single-file branch writes a local ``{local_path}.sha256`` sidecar on
    persist; the directory branch used to write only the store-side one, so
    the first same-pod materialize re-downloaded every file of the handoff.
    """

    _FILES: ClassVar[dict[str, bytes]] = {
        "chunk-0-part0.json": b'{"row": 0}\n',
        "chunk-1-part0.json": b'{"row": 1}\n',
        "sub/chunk-2-part0.json": b'{"row": 2}\n',
    }

    def _write_tree(self, root: Path) -> None:
        for rel, data in self._FILES.items():
            (root / rel).parent.mkdir(parents=True, exist_ok=True)
            (root / rel).write_bytes(data)

    async def _materialize_counting(self, store, ref: FileReference) -> int:
        calls = 0
        real = ops.download_file_chunked

        async def counting(*args, **kwargs):
            nonlocal calls
            calls += 1
            return await real(*args, **kwargs)

        with patch.object(ops, "download_file_chunked", new=counting):
            await materialize_file_reference(store, ref)
        return calls

    async def test_persist_writes_local_sidecar_per_file(self, store, tmp_path) -> None:
        self._write_tree(tmp_path)
        ref = FileReference(local_path=str(tmp_path), tier=StorageTier.TRANSIENT)

        await persist_file_reference(store, ref)

        for rel, data in self._FILES.items():
            assert _marker_digest(tmp_path / rel) == _hash_bytes(data), rel

    async def test_same_pod_materialize_after_persist_downloads_nothing(
        self, store, tmp_path
    ) -> None:
        self._write_tree(tmp_path)
        durable = await persist_file_reference(
            store, FileReference(local_path=str(tmp_path), tier=StorageTier.TRANSIENT)
        )

        assert await self._materialize_counting(store, durable) == 0
        for rel, data in self._FILES.items():
            assert (tmp_path / rel).read_bytes() == data

    async def test_cross_pod_materialize_downloads_and_verifies_every_file(
        self, store, tmp_path
    ) -> None:
        producer = tmp_path / "producer"
        producer.mkdir()
        self._write_tree(producer)
        durable = await persist_file_reference(
            store, FileReference(local_path=str(producer), tier=StorageTier.TRANSIENT)
        )
        consumer = tmp_path / "consumer"
        cross_pod = FileReference(
            local_path=str(consumer),
            is_durable=True,
            storage_path=durable.storage_path,
            file_count=durable.file_count,
            tier=durable.tier,
        )

        assert await self._materialize_counting(store, cross_pod) == len(self._FILES)
        for rel, data in self._FILES.items():
            assert (consumer / rel).read_bytes() == data
            assert _marker_digest(consumer / rel) == _hash_bytes(data)

    async def test_repersist_does_not_upload_local_sidecars(
        self, store, tmp_path
    ) -> None:
        """A tree that already carries local sidecars ships only its data."""
        self._write_tree(tmp_path)
        await persist_file_reference(
            store, FileReference(local_path=str(tmp_path), tier=StorageTier.TRANSIENT)
        )

        again = await persist_file_reference(
            store, FileReference(local_path=str(tmp_path), tier=StorageTier.TRANSIENT)
        )

        assert again.file_count == len(self._FILES)
        assert again.storage_path is not None
        for rel, data in self._FILES.items():
            stored = await _get_bytes(
                f"{again.storage_path}{rel}.sha256", store, normalize=False
            )
            assert stored is not None
            assert stored.decode().strip() == _hash_bytes(data)
            assert (
                await _get_bytes(
                    f"{again.storage_path}{rel}.sha256.sha256", store, normalize=False
                )
                is None
            )


# ---------------------------------------------------------------------------
# materialize_file_reference
# ---------------------------------------------------------------------------


class TestMaterializeFileReference:
    async def test_non_durable_short_circuits(self, store) -> None:
        ref = FileReference(local_path="/tmp/x", is_durable=False)
        result = await materialize_file_reference(store, ref)
        assert result is ref

    async def test_no_storage_path_short_circuits(self, store) -> None:
        ref = FileReference(local_path="/tmp/x", is_durable=True, storage_path=None)
        result = await materialize_file_reference(store, ref)
        assert result is ref

    async def test_empty_prefix_with_directory_local_path_returns_the_ref(
        self, store, tmp_path
    ) -> None:
        """A directory-backed ref over an empty prefix must not be hashed.

        This is the shape ``download()`` returns for a prefix holding no
        objects: ``local_path`` is a fresh empty temp DIRECTORY and
        ``file_count`` is 0. An empty listing is also what a single object at
        an exact key looks like, so routing on the listing alone sent this ref
        down the single-file branch, which hashes ``local_path`` to decide
        whether it may skip the download — and hashing a directory raised
        ``IsADirectoryError`` out of ``open(path, "rb")``.

        Regression: a connector DAG node crashed here instead of seeing that
        its upstream had produced nothing.
        """
        empty_dir = tmp_path / "empty-prefix-dest"
        empty_dir.mkdir()
        ref = FileReference(
            local_path=str(empty_dir),
            storage_path="k/nothing-was-written-here/",
            is_durable=True,
            file_count=0,
        )

        result = await materialize_file_reference(store, ref)

        # Returned as-is, naming the empty directory it already had: the
        # storage layer reports what is there and leaves the meaning of an
        # empty hand-off to the consumer.
        assert result is ref
        assert Path(result.local_path).is_dir()
        assert list(Path(result.local_path).iterdir()) == []

    async def test_empty_prefix_with_directory_local_path_does_not_raise(
        self, store, tmp_path
    ) -> None:
        """Pin the exception itself, not just the happy return value.

        The test above would still pass if a future refactor swapped
        ``IsADirectoryError`` for some other failure; this one fails on any
        exception at all, which is the property the DAG node depends on.
        """
        empty_dir = tmp_path / "another-empty-dest"
        empty_dir.mkdir()
        ref = FileReference(
            local_path=str(empty_dir),
            storage_path="k/also-empty/",
            is_durable=True,
            file_count=0,
        )

        try:
            await materialize_file_reference(store, ref)
        except Exception as exc:  # noqa: BLE001 — the assertion IS "nothing raised"
            pytest.fail(
                f"materialising an empty prefix must not raise, got "
                f"{type(exc).__name__}: {exc}"
            )

    async def test_zero_byte_directory_marker_returns_the_ref(
        self, store, tmp_path
    ) -> None:
        """A 0-byte marker at the bare key is an empty directory, not a file.

        Object stores have no directories, so an empty one is a 0-byte marker
        object, and this SDK puts the marker for ``D/`` at the bare key ``D``
        (``delete_prefix``'s ``root_marker``). obstore strips the trailing
        delimiter when it parses a key, so ``HEAD("D/")`` and ``HEAD("D")`` are
        the same request: the HEAD that resolves single-file vs empty prefix
        finds the marker even though the listing under ``D/`` is empty.

        Without the 0-byte check the ref is routed to the single-file branch and
        dies publishing those zero bytes over its directory destination — the
        very crash this whole path exists to prevent, on any store that writes
        directory markers.
        """
        await _put("k/emptydir", b"", store, normalize=False)  # the marker
        meta = await get_file_meta("k/emptydir/", store, normalize=False)
        assert meta is not None
        assert (meta.size, meta.etag) == (
            0,
            '"0"',
        ), "premise: HEAD on the slash-terminated key finds the bare-key marker"

        empty_dir = tmp_path / "marker-dest"
        empty_dir.mkdir()
        ref = FileReference(
            local_path=str(empty_dir),
            storage_path="k/emptydir/",
            is_durable=True,
            file_count=0,
        )

        result = await materialize_file_reference(store, ref)

        assert result is ref
        assert list(Path(result.local_path).iterdir()) == []

    async def test_zero_byte_marker_without_trailing_slash_returns_the_ref(
        self, store, tmp_path
    ) -> None:
        """The marker check cannot lean on the trailing slash alone.

        ``_materialize_directory`` re-adds the delimiter itself
        (``storage_path.rstrip("/") + "/"``), so a directory ref is not
        guaranteed to carry one. A directory-backed ref is identified by its
        ``local_path`` here, exactly as in the no-object case.
        """
        await _put("k/emptydir", b"", store, normalize=False)
        empty_dir = tmp_path / "marker-dest-bare"
        empty_dir.mkdir()
        ref = FileReference(
            local_path=str(empty_dir),
            storage_path="k/emptydir",  # no trailing delimiter
            is_durable=True,
            file_count=0,
        )

        result = await materialize_file_reference(store, ref)

        assert result is ref

    async def test_zero_byte_single_file_still_materialises(
        self, store, tmp_path
    ) -> None:
        """Guard against reading every 0-byte object as a directory marker.

        An empty file is a legitimate artifact. Nothing about this ref is
        directory-shaped — no trailing delimiter, and ``local_path`` names a
        file — so the zero bytes are materialised, not handed back as an empty
        directory.
        """
        await _put("k/zero.bin", b"", store, normalize=False)
        out = tmp_path / "zero.bin"
        ref = FileReference(
            local_path=str(out), is_durable=True, storage_path="k/zero.bin"
        )

        result = await materialize_file_reference(store, ref)

        assert Path(result.local_path).is_file()
        assert Path(result.local_path).read_bytes() == b""

    async def test_empty_prefix_without_local_path_still_raises(self, store) -> None:
        """The empty-prefix branch must not swallow a genuinely missing key.

        Nothing under the prefix, nothing at the exact key, and no local
        directory to hand back: this is a wrong path, an upstream that never
        ran, or credentials without list/read permission here. All three must
        stay loud — the empty-prefix return is for refs that already name a
        directory, not a blanket "empty is fine".
        """
        ref = FileReference(
            local_path=None, is_durable=True, storage_path="k/no-such-key"
        )

        with pytest.raises(StorageNotFoundError):
            await materialize_file_reference(store, ref)

    async def test_real_object_at_exact_key_beats_a_directory_local_path(
        self, store, tmp_path
    ) -> None:
        """An object at the exact key is a single file, whatever the disk says.

        The empty-prefix branch is reached on an empty *listing*, and a real
        single object at the exact key lists empty too (``list_keys`` appends a
        trailing slash). Routing on ``local_path.is_dir()`` alone would answer
        a question about the store with a fact about the local disk, and hand
        this ref back undownloaded — the caller would receive a directory where
        a file was promised, silently. The HEAD on the exact key is what makes
        the routing decisive, so this ref must NOT come back as-is.
        """
        await _put("k/data.bin", b"server", store, normalize=False)
        d = tmp_path / "not-a-file"
        d.mkdir()
        ref = FileReference(
            local_path=str(d), is_durable=True, storage_path="k/data.bin"
        )

        # The spy turns "the fast path hashed a directory" into a distinct
        # failure, so a regression cannot hide inside the expected StorageError.
        with patch(
            "application_sdk.storage.integrity.sha256_file",
            side_effect=AssertionError("fast path hashed a directory"),
        ):
            # It reaches the transfer and fails writing to a directory
            # destination — rather than being quietly handed back as-is.
            with pytest.raises(StorageError) as excinfo:
                await materialize_file_reference(store, ref)

        # ``OSError``, not ``IsADirectoryError``: POSIX raises EISDIR publishing
        # over a directory, Windows raises PermissionError (WinError 5) from the
        # same ``os.replace``. The portable property is that the failure came
        # from the filesystem write — hashing the directory instead would have
        # come out of the spy above as an AssertionError, which is not an
        # OSError and is not wrapped in StorageError either.
        assert isinstance(excinfo.value.__cause__, OSError), excinfo.value

    async def test_single_file_helper_never_hashes_a_directory(
        self, store, tmp_path
    ) -> None:
        """``is_file()``, not ``exists()``: the fast path declines a directory.

        Defence in depth for a ref that reaches the helper without going
        through the dispatcher's routing — this calls it directly, which is the
        only way to exercise the guard now that the dispatcher HEADs first.
        A directory also ``exists()``, and the line after the guard opens the
        path to hash it, which is where the production ``IsADirectoryError``
        came from.

        ``test_single_file_helper_hashes_a_real_file`` is the control: it
        proves this patch actually intercepts the hash, so "not called" here
        cannot pass on a mis-wired spy.
        """
        await _put("k/data.bin", b"server", store, normalize=False)
        d = tmp_path / "not-a-file"
        d.mkdir()
        ref = FileReference(
            local_path=str(d), is_durable=True, storage_path="k/data.bin"
        )

        with patch("application_sdk.storage.integrity.sha256_file") as sha256_file:
            # The transfer fails publishing over a directory destination —
            # a later and more honest failure than hashing one, and the
            # reason this guard is defence in depth rather than a repair.
            with pytest.raises(StorageError) as excinfo:
                await _materialize_single_file(store, ref, None)

        sha256_file.assert_not_called()
        # ``OSError``, not ``IsADirectoryError``: POSIX raises EISDIR publishing
        # over a directory, Windows raises PermissionError (WinError 5) from the
        # same ``os.replace``. The portable property is that the failure came
        # from the filesystem write — hashing the directory instead would have
        # come out of the spy above as an AssertionError, which is not an
        # OSError and is not wrapped in StorageError either.
        assert isinstance(excinfo.value.__cause__, OSError), excinfo.value

    async def test_single_file_helper_hashes_a_real_file(self, store, tmp_path) -> None:
        """Control for the guard test above: a real file DOES take the fast path."""
        f = tmp_path / "data.bin"
        f.write_bytes(b"payload")
        await _put("k/data.bin", b"payload", store, normalize=False)
        await _put(
            "k/data.bin.sha256",
            _hash_bytes(b"payload").encode(),
            store,
            normalize=False,
        )
        ref = FileReference(
            local_path=str(f), is_durable=True, storage_path="k/data.bin"
        )

        with patch(
            "application_sdk.storage.integrity.sha256_file",
            return_value=_hash_bytes(b"payload"),
        ) as sha256_file:
            result, downloaded = await _materialize_single_file(store, ref, None)

        sha256_file.assert_called_once()
        assert result is ref
        assert downloaded == 0

    async def test_single_file_materialize_heads_the_key_once(
        self, store, tmp_path
    ) -> None:
        """The hoisted HEAD is handed down, not repeated.

        The dispatcher HEADs the exact key to decide single-file vs empty
        prefix; the single-file branch needs that same ``(size, etag)`` to pick
        chunked vs streaming and to version-pin its range GETs. One round trip
        must serve both, or the hot path pays for the routing fix.
        """
        await _put("k/data.bin", b"server", store, normalize=False)
        ref = FileReference(
            local_path=str(tmp_path / "out.bin"),
            is_durable=True,
            storage_path="k/data.bin",
        )

        real_get_file_meta = ops.get_file_meta
        target = store
        calls: list[str] = []

        async def _counting_get_file_meta(key, *, store=None, **kwargs):
            # The patch is process-wide: a transfer an earlier test on this
            # worker left running HEADs through it too. Count this store only.
            if store is target:
                calls.append(key)
            return await real_get_file_meta(key, store=store, **kwargs)

        with patch.object(ops, "get_file_meta", _counting_get_file_meta):
            result = await materialize_file_reference(store, ref)

        assert Path(result.local_path).read_bytes() == b"server"
        assert calls == ["k/data.bin"], calls

    async def test_single_file_fast_path_with_matching_sidecar(
        self, store, tmp_path
    ) -> None:
        """File present locally + remote sidecar matches → no re-download."""
        # Upload a file via persist to set up store + sidecar.
        f = tmp_path / "data.bin"
        f.write_bytes(b"payload")
        # Stage file in store + remote sidecar
        await _put("k/data.bin", b"payload", store, normalize=False)
        await _put(
            "k/data.bin.sha256",
            _hash_bytes(b"payload").encode(),
            store,
            normalize=False,
        )
        ref = FileReference(
            local_path=str(f), is_durable=True, storage_path="k/data.bin"
        )
        result = await materialize_file_reference(store, ref)
        # Returned the same ref; local sidecar written.
        assert result is ref
        assert _marker_digest(tmp_path / "data.bin") == _hash_bytes(b"payload")

    async def test_single_file_hash_mismatch_redownloads(self, store, tmp_path) -> None:
        """Local file present, remote sidecar exists but mismatches → re-download."""
        await _put("k/data.bin", b"correct", store, normalize=False)
        await _put(
            "k/data.bin.sha256",
            _hash_bytes(b"correct").encode(),
            store,
            normalize=False,
        )
        # Local file has wrong content
        f = tmp_path / "data.bin"
        f.write_bytes(b"WRONG")
        ref = FileReference(
            local_path=str(f), is_durable=True, storage_path="k/data.bin"
        )
        result = await materialize_file_reference(store, ref)
        # local_path was rewritten with correct content
        assert Path(result.local_path).read_bytes() == b"correct"

    async def test_single_file_no_sidecar_redownloads(self, store, tmp_path) -> None:
        """Local file exists; no stored sidecar → conservative re-download path."""
        await _put("k/data.bin", b"server", store, normalize=False)
        f = tmp_path / "data.bin"
        f.write_bytes(b"local")
        ref = FileReference(
            local_path=str(f), is_durable=True, storage_path="k/data.bin"
        )
        result = await materialize_file_reference(store, ref)
        assert Path(result.local_path).read_bytes() == b"server"

    async def test_single_file_no_local_path_uses_tempfile(
        self, store, tmp_path
    ) -> None:
        await _put("k/file.bin", b"hello", store, normalize=False)
        await _put(
            "k/file.bin.sha256",
            _hash_bytes(b"hello").encode(),
            store,
            normalize=False,
        )
        ref = FileReference(local_path=None, is_durable=True, storage_path="k/file.bin")
        result = await materialize_file_reference(store, ref, local_dir=str(tmp_path))
        assert result.local_path is not None
        assert Path(result.local_path).read_bytes() == b"hello"
        assert result.local_path.endswith(".bin")

    async def test_single_file_no_local_path_no_local_dir(
        self, store, tmp_path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Without local_path or local_dir, and no run: under TEMPORARY_PATH.

        FND-4282: this used to be the system temp directory, which no cleanup
        root covers.
        """
        from application_sdk.testing.fixtures import _redirect_temporary_path

        sdk_tmp = tmp_path / "sdk-tmp"
        _redirect_temporary_path(monkeypatch, str(sdk_tmp))
        await _put("k/x.txt", b"sys-temp", store, normalize=False)
        await _put(
            "k/x.txt.sha256",
            _hash_bytes(b"sys-temp").encode(),
            store,
            normalize=False,
        )
        ref = FileReference(is_durable=True, storage_path="k/x.txt")
        result = await materialize_file_reference(store, ref)
        assert result.local_path is not None
        assert Path(result.local_path).read_bytes() == b"sys-temp"
        unscoped = (sdk_tmp / "file-refs").resolve()
        assert Path(result.local_path).resolve().parent == unscoped
        Path(result.local_path).unlink()
        Path(result.local_path + ".sha256").unlink(missing_ok=True)

    async def test_a_climbing_workflow_id_writes_nothing_outside_temporary_path(
        self, store, tmp_path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A caller-chosen workflow ID with ``..`` must not move the download root."""
        from types import SimpleNamespace

        from temporalio import activity

        from application_sdk.execution._temporal._activity_errors import (
            RunTempDirEscapeError,
        )
        from application_sdk.testing.fixtures import _redirect_temporary_path

        sdk_tmp = tmp_path / "a" / "b" / "c" / "sdk-tmp"
        _redirect_temporary_path(monkeypatch, str(sdk_tmp))
        monkeypatch.setattr(
            activity,
            "info",
            lambda: SimpleNamespace(
                workflow_id="../../../../../../../../outside",
                workflow_run_id="run-1",
            ),
        )
        await _put("k/one.bin", b"one", store, normalize=False)
        await _put("d/a.txt", b"a", store, normalize=False)

        with pytest.raises(RunTempDirEscapeError):
            await materialize_file_reference(
                store, FileReference(is_durable=True, storage_path="k/one.bin")
            )
        with pytest.raises(RunTempDirEscapeError):
            await materialize_file_reference(
                store, FileReference(is_durable=True, storage_path="d/")
            )
        assert not (tmp_path / "a" / "outside").exists()
        assert [p for p in tmp_path.rglob("*") if p.is_file()] == []

    async def test_path_less_refs_land_in_the_run_scratch_dir(
        self, store, tmp_path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """FND-4282: inside a run, both shapes land where cleanup_files sweeps."""
        from types import SimpleNamespace

        from temporalio import activity

        from application_sdk.execution._temporal.activity_utils import run_temp_dir
        from application_sdk.testing.fixtures import _redirect_temporary_path

        _redirect_temporary_path(monkeypatch, str(tmp_path / "sdk-tmp"))
        monkeypatch.setattr(
            activity,
            "info",
            lambda: SimpleNamespace(workflow_id="wf-1", workflow_run_id="run-1"),
        )
        await _put("k/one.bin", b"one", store, normalize=False)
        await _put("d/a.txt", b"a", store, normalize=False)
        await _put("d/b.txt", b"b", store, normalize=False)

        file_out = await materialize_file_reference(
            store, FileReference(is_durable=True, storage_path="k/one.bin")
        )
        dir_out = await materialize_file_reference(
            store,
            FileReference(is_durable=True, storage_path="d/", file_count=2),
        )

        run_dir = Path(run_temp_dir()).resolve()
        assert run_dir.is_relative_to((tmp_path / "sdk-tmp").resolve())
        assert run_dir.parts[-2:] == ("wf-1", "run-1")
        assert file_out.local_path is not None and dir_out.local_path is not None
        assert Path(file_out.local_path).resolve().parent == run_dir
        assert Path(dir_out.local_path).resolve().parent == run_dir
        assert Path(file_out.local_path).read_bytes() == b"one"
        assert (Path(dir_out.local_path) / "a.txt").read_bytes() == b"a"

    async def test_single_file_not_found_raises(self, store, tmp_path) -> None:
        """Storage path absent → StorageNotFoundError.

        BLDX-1129 anchor: exercises function-local imports of
        `download_file`, `StorageNotFoundError`, and `list_keys`.
        """
        ref = FileReference(
            local_path=str(tmp_path / "absent.bin"),
            is_durable=True,
            storage_path="missing/key.bin",
        )
        with pytest.raises(StorageNotFoundError):
            await materialize_file_reference(store, ref)

    async def test_single_file_bodiless_head_miss_still_downloads(
        self, store, tmp_path
    ) -> None:
        """A gateway instance without routes answers HEAD with a bodiless 404.

        Taken at its word, that raised the non-retryable, user-facing
        ``StorageNotFoundError`` for an object that is there. The miss is
        confirmed by a listing first, so the download goes ahead.
        """
        await _put("k/present.bin", b"payload", store, normalize=False)
        ref = FileReference(
            local_path=str(tmp_path / "present.bin"),
            is_durable=True,
            storage_path="k/present.bin",
        )
        real_head = ops.obstore.head_async

        async def head(st, key):
            if key == "k/present.bin":
                raise FileNotFoundError(f"Object at location {key} not found")
            return await real_head(st, key)

        with patch.object(ops.obstore, "head_async", side_effect=head):
            result = await materialize_file_reference(store, ref)

        assert Path(result.local_path).read_bytes() == b"payload"

    async def test_single_file_sha256_mismatch_after_download_raises(
        self, store, tmp_path
    ) -> None:
        """If downloaded hash != stored sidecar hash → StorageError."""
        await _put("k/x.bin", b"server", store, normalize=False)
        # Stored sidecar lies about the hash
        await _put(
            "k/x.bin.sha256", b"deadbeef" * 8, store, normalize=False
        )  # wrong hash
        ref = FileReference(
            local_path=str(tmp_path / "out.bin"),
            is_durable=True,
            storage_path="k/x.bin",
        )
        with pytest.raises(StorageError):
            await materialize_file_reference(store, ref)

    async def test_directory_materialize(self, store, tmp_path) -> None:
        """Directory prefix → all files re-downloaded."""
        await _put("dirkey/a.txt", b"alpha", store, normalize=False)
        await _put("dirkey/sub/b.txt", b"beta", store, normalize=False)
        # Sidecars under the prefix are excluded from the listing (they are
        # not data objects) but are consumed as the integrity expectation for
        # the object they sit next to, so this one must carry a real digest.
        await _put(
            "dirkey/a.txt.sha256",
            _hash_bytes(b"alpha").encode(),
            store,
            normalize=False,
        )

        local_dir = tmp_path / "out"
        ref = FileReference(
            local_path=str(local_dir),
            is_durable=True,
            storage_path="dirkey",
        )
        result = await materialize_file_reference(store, ref)
        assert result.file_count == 2
        assert (local_dir / "a.txt").read_bytes() == b"alpha"
        assert (local_dir / "sub" / "b.txt").read_bytes() == b"beta"

    async def test_directory_materialize_no_local_path_uses_local_dir(
        self, store, tmp_path
    ) -> None:
        await _put("dk/a.txt", b"alpha", store, normalize=False)
        ref = FileReference(local_path=None, is_durable=True, storage_path="dk")
        result = await materialize_file_reference(
            store, ref, local_dir=str(tmp_path / "ldir")
        )
        assert result.local_path == str(tmp_path / "ldir")
        assert (tmp_path / "ldir" / "a.txt").read_bytes() == b"alpha"

    async def test_directory_materialize_no_local_path_no_local_dir(
        self, store
    ) -> None:
        await _put("dk2/x.txt", b"data", store, normalize=False)
        ref = FileReference(local_path=None, is_durable=True, storage_path="dk2")
        result = await materialize_file_reference(store, ref)
        assert result.local_path is not None
        # Cleanup
        Path(result.local_path).joinpath("x.txt").unlink(missing_ok=True)

    async def test_directory_materialize_path_traversal_rejected(
        self, store, tmp_path
    ) -> None:
        """A listed key containing ``..`` must not write outside *local_path*.

        obstore rejects ``..`` keys on put, so we patch ``list_keys_with_meta``
        to plant a hostile listing and assert the containment guard fires before
        any write happens (issue #1694).
        """
        from unittest.mock import AsyncMock

        local_dir = tmp_path / "out"
        canary = tmp_path / "canary.txt"
        ref = FileReference(
            local_path=str(local_dir),
            is_durable=True,
            storage_path="dirkey",
        )
        with (
            patch(
                "application_sdk.storage.batch.list_keys_with_meta",
                new=AsyncMock(
                    return_value=[ObjectMeta("dirkey/../../canary.txt", 10, None)]
                ),
            ),
            pytest.raises(StorageError, match="Path traversal"),
        ):
            await materialize_file_reference(store, ref)
        assert not canary.exists()


# ---------------------------------------------------------------------------
# Sidecar fetch error handling (best-effort)
# ---------------------------------------------------------------------------


class TestStoredSidecarFailureSwallowed:
    async def test_download_returns_none_raises_not_found(
        self, store, tmp_path
    ) -> None:
        """If download_file returns None (no data), raise StorageNotFoundError.

        download_file is patched to simulate the rare 'returned None' branch —
        with MemoryStore it normally raises, never returns None.
        """
        # Stage list_keys such that the storage_path is treated as single-file
        # (i.e. no sub-keys). We have no objects under "phantom/key.bin/".
        from application_sdk.storage import ops as ops_mod

        async def fake_download(*args, **kwargs):
            return None

        ref = FileReference(
            local_path=str(tmp_path / "out.bin"),
            is_durable=True,
            storage_path="phantom/key.bin",
        )
        with patch.object(ops_mod, "download_file", side_effect=fake_download):
            with pytest.raises(StorageNotFoundError):
                await materialize_file_reference(store, ref)

    async def test_get_stored_sidecar_failure_falls_back_to_redownload(
        self, store, tmp_path
    ) -> None:
        """If sidecar fetch raises, materialize falls through (no crash)."""
        await _put("k/x.bin", b"actual", store, normalize=False)
        # Patch the function-local import inside reference.py
        f = tmp_path / "x.bin"
        f.write_bytes(b"actual")
        from application_sdk.storage import ops as ops_mod

        real_get_bytes = ops_mod._get_bytes

        async def flaky_get_bytes(key, st, **kwargs):
            if key.endswith(".sha256"):
                raise RuntimeError("transient sidecar failure")
            return await real_get_bytes(key, st, **kwargs)

        ref = FileReference(local_path=str(f), is_durable=True, storage_path="k/x.bin")
        with patch.object(ops_mod, "_get_bytes", side_effect=flaky_get_bytes):
            # Sidecar fetch fails → returns None → conservative re-download path.
            result = await materialize_file_reference(store, ref)
        assert Path(result.local_path).read_bytes() == b"actual"


# ---------------------------------------------------------------------------
# Directory materialize — per-file sidecar fast-path (BLDX-1155)
# ---------------------------------------------------------------------------


class TestDirectoryMaterializeSidecarFastPath:
    async def test_matching_sidecar_skips_download(self, store, tmp_path) -> None:
        """File whose local hash matches local sidecar is skipped entirely."""
        await _put("dir/a.txt", b"aaa", store, normalize=False)

        local_dir = tmp_path / "out"
        local_dir.mkdir()
        (local_dir / "a.txt").write_bytes(b"aaa")
        (local_dir / "a.txt.sha256").write_text(_hash_bytes(b"aaa"))

        ref = FileReference(
            local_path=str(local_dir), is_durable=True, storage_path="dir"
        )

        import application_sdk.storage.ops as ops_mod

        with patch.object(
            ops_mod, "download_file", wraps=ops_mod.download_file
        ) as mock_dl:
            result = await materialize_file_reference(store, ref)

        mock_dl.assert_not_awaited()
        assert result.file_count == 1
        assert (local_dir / "a.txt").read_bytes() == b"aaa"

    async def test_hash_mismatch_triggers_redownload(self, store, tmp_path) -> None:
        """Local file hash doesn't match local sidecar → falls through to re-download.

        The fast-path checks local_hash == local_sidecar_content.  When they
        disagree (corrupt local file or sidecar written for a different version),
        the file is re-downloaded from the store.
        """
        await _put("dir2/f.txt", b"server-version", store, normalize=False)

        local_dir = tmp_path / "out"
        local_dir.mkdir()
        (local_dir / "f.txt").write_bytes(b"stale-local")
        # Sidecar records a DIFFERENT hash than the actual local file has,
        # so local_hash != sidecar → fast-path falls through to re-download.
        (local_dir / "f.txt.sha256").write_text(_hash_bytes(b"server-version"))

        ref = FileReference(
            local_path=str(local_dir), is_durable=True, storage_path="dir2"
        )
        result = await materialize_file_reference(store, ref)

        assert (local_dir / "f.txt").read_bytes() == b"server-version"
        assert result.file_count == 1

    async def test_mixed_cached_and_new_files(self, store, tmp_path) -> None:
        """Cached files are skipped; only uncached files are downloaded."""
        await _put("dir3/cached.txt", b"cached", store, normalize=False)
        await _put("dir3/fresh.txt", b"fresh", store, normalize=False)

        local_dir = tmp_path / "out"
        local_dir.mkdir()
        # Pre-populate one file with a matching sidecar
        (local_dir / "cached.txt").write_bytes(b"cached")
        (local_dir / "cached.txt.sha256").write_text(_hash_bytes(b"cached"))
        # fresh.txt is absent locally

        ref = FileReference(
            local_path=str(local_dir), is_durable=True, storage_path="dir3"
        )

        import application_sdk.storage.ops as ops_mod

        download_calls: list[str] = []
        real_dl = ops_mod.download_file

        async def tracking_dl(key, *args, **kwargs):
            download_calls.append(key)
            return await real_dl(key, *args, **kwargs)

        with patch.object(ops_mod, "download_file", side_effect=tracking_dl):
            result = await materialize_file_reference(store, ref)

        # Only fresh.txt should have been downloaded
        assert len(download_calls) == 1
        assert download_calls[0].endswith("fresh.txt")
        assert result.file_count == 2
        assert (local_dir / "cached.txt").read_bytes() == b"cached"
        assert (local_dir / "fresh.txt").read_bytes() == b"fresh"

    async def test_all_cached_no_downloads(self, store, tmp_path) -> None:
        """When all files are cached with matching sidecars, zero downloads occur."""
        await _put("dir4/x.txt", b"xxx", store, normalize=False)
        await _put("dir4/y.txt", b"yyy", store, normalize=False)

        local_dir = tmp_path / "out"
        local_dir.mkdir()
        for name, content in [("x.txt", b"xxx"), ("y.txt", b"yyy")]:
            (local_dir / name).write_bytes(content)
            (local_dir / f"{name}.sha256").write_text(_hash_bytes(content))

        ref = FileReference(
            local_path=str(local_dir), is_durable=True, storage_path="dir4"
        )

        import application_sdk.storage.ops as ops_mod

        with patch.object(
            ops_mod, "download_file", wraps=ops_mod.download_file
        ) as mock_dl:
            result = await materialize_file_reference(store, ref)

        mock_dl.assert_not_awaited()
        assert result.file_count == 2

    async def test_nested_subdirectory_files_downloaded(self, store, tmp_path) -> None:
        """Files in subdirs within a prefix are placed at the correct local paths."""
        await _put("dir5/sub/deep.txt", b"deep", store, normalize=False)
        await _put("dir5/top.txt", b"top", store, normalize=False)

        local_dir = tmp_path / "out"
        ref = FileReference(
            local_path=str(local_dir), is_durable=True, storage_path="dir5"
        )
        result = await materialize_file_reference(store, ref)

        assert result.file_count == 2
        assert (local_dir / "top.txt").read_bytes() == b"top"
        assert (local_dir / "sub" / "deep.txt").read_bytes() == b"deep"


# ---------------------------------------------------------------------------
# Directory persist — concurrent upload (BLDX-1155)
# ---------------------------------------------------------------------------


class TestDirectoryPersistConcurrent:
    async def test_all_files_uploaded_with_sidecars(self, store, tmp_path) -> None:
        """Every file in the directory is uploaded with a remote .sha256 sidecar."""
        (tmp_path / "a.txt").write_bytes(b"aaa")
        (tmp_path / "sub").mkdir()
        (tmp_path / "sub" / "b.txt").write_bytes(b"bbb")

        ref = FileReference(local_path=str(tmp_path), tier=StorageTier.TRANSIENT)
        result = await persist_file_reference(store, ref)

        assert result.is_durable is True
        assert result.file_count == 2
        prefix = result.storage_path
        assert await _get_bytes(f"{prefix}a.txt", store, normalize=False) == b"aaa"
        assert await _get_bytes(f"{prefix}sub/b.txt", store, normalize=False) == b"bbb"
        sidecar = await _get_bytes(f"{prefix}a.txt.sha256", store, normalize=False)
        assert sidecar is not None
        assert sidecar.decode().strip() == _hash_bytes(b"aaa")

    async def test_concurrent_uploads_respect_semaphore(self, store, tmp_path) -> None:
        """Upload concurrency is bounded by MAX_CONCURRENT_STORAGE_TRANSFERS."""
        from unittest.mock import patch

        import application_sdk.storage.ops as ops_mod

        for i in range(6):
            (tmp_path / f"f{i}.bin").write_bytes(f"content{i}".encode())

        max_active = 0
        active = 0
        real_upload = ops_mod.upload_file

        async def tracking_upload(*args, **kwargs):
            nonlocal active, max_active
            active += 1
            max_active = max(max_active, active)
            try:
                return await real_upload(*args, **kwargs)
            finally:
                active -= 1

        with patch.object(ops_mod, "upload_file", side_effect=tracking_upload):
            from application_sdk import constants

            with patch.object(constants, "MAX_CONCURRENT_STORAGE_TRANSFERS", 2):
                ref = FileReference(
                    local_path=str(tmp_path), tier=StorageTier.TRANSIENT
                )
                result = await persist_file_reference(store, ref)

        assert result.file_count == 6
        assert max_active <= 2, f"Expected max 2 concurrent uploads, got {max_active}"


class TestPersistFileReferenceListingRace:
    """Inject the rglob listing transient (cpython#146646) and assert
    ``persist_file_reference`` still uploads every file.
    """

    async def test_directory_upload_finds_files_when_rglob_returns_empty(
        self, store, tmp_path, monkeypatch
    ) -> None:
        (tmp_path / "a.txt").write_bytes(b"a")
        (tmp_path / "b.txt").write_bytes(b"b")
        sub = tmp_path / "sub"
        sub.mkdir()
        (sub / "c.txt").write_bytes(b"c")

        ref = FileReference(local_path=str(tmp_path), tier=StorageTier.TRANSIENT)

        # Inject the listing race.
        # Regression guard: a future revert to Path.rglob would re-trigger this mock.
        monkeypatch.setattr(Path, "rglob", lambda self, pat: iter([]))

        result = await persist_file_reference(store, ref)

        # On main: file_count == 0 (the bug). After fix: 3.
        assert result.file_count == 3
        # And the bytes actually made it to storage
        prefix = result.storage_path
        assert prefix is not None
        assert await _get_bytes(f"{prefix}a.txt", store, normalize=False) == b"a"
        assert await _get_bytes(f"{prefix}b.txt", store, normalize=False) == b"b"
        assert await _get_bytes(f"{prefix}sub/c.txt", store, normalize=False) == b"c"
