"""Unit tests for storage ops using MemoryStore.

Covers the core put/get/delete/list/normalize surface, ``upload_file``,
``upload_bytes``, ``put_json``, ``get_bytes``/``get_json``, ``download_file``/``download_prefix``,
structured transfer logs, file size/meta lookups, put-attribute resolution
and upload part-size configuration. Chunked/resumable downloads live in
``test_ops_chunked.py``; error classification lives in
``test_ops_error_classification.py``.
"""

from __future__ import annotations

import asyncio
import enum
import hashlib
import math
import os
from datetime import UTC, datetime
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock, patch

import msgspec
import obstore
import pytest

from application_sdk import constants
from application_sdk.errors.categories import Audience, FailureCategory
from application_sdk.errors.leaves import InvalidInputError, NonJsonValueError
from application_sdk.storage import ops as ops_mod
from application_sdk.storage.batch import download_prefix, list_keys
from application_sdk.storage.errors import (
    StorageError,
    StorageNotFoundError,
    StorageObjectTooLargeError,
)
from application_sdk.storage.ops import (
    _get_bytes,
    _put,
    delete,
    download_file,
    exists,
    get_bytes,
    get_file_meta,
    get_file_size,
    get_json,
    normalize_key,
    put_json,
    upload_bytes,
    upload_file,
)


class TestPutAndGet:
    async def test_put_then_get_returns_data(self, store) -> None:
        await _put("hello.txt", b"world", store)
        result = await _get_bytes("hello.txt", store)
        assert result == b"world"

    async def test_get_missing_key_returns_none(self, store) -> None:
        result = await _get_bytes("nonexistent/key.bin", store)
        assert result is None

    async def test_put_overwrites(self, store) -> None:
        await _put("key", b"v1", store)
        await _put("key", b"v2", store)
        assert await _get_bytes("key", store) == b"v2"

    async def test_put_empty_bytes(self, store) -> None:
        await _put("empty", b"", store)
        result = await _get_bytes("empty", store)
        assert result == b""


class TestGetBytesAndGetJson:
    """The public small-object readers (FND-5633)."""

    def test_exported_from_ops_and_storage(self) -> None:
        import application_sdk.storage as storage_pkg

        for name in ("get_bytes", "get_json"):
            assert name in ops_mod.__all__
            assert name in storage_pkg.__all__
            assert getattr(storage_pkg, name) is getattr(ops_mod, name)

    async def test_put_json_then_get_json_round_trips(self, store) -> None:
        payload = {"marker": "done", "count": 3, "items": [1, "a", None]}
        await put_json("markers/run-1.json", payload, store=store)
        assert await get_json("markers/run-1.json", store=store) == payload

    @pytest.mark.parametrize("value", [[1, 2], "hello", 99, 1.5, True, {}])
    async def test_get_json_round_trips_every_json_shape(self, store, value) -> None:
        await put_json("v.json", value, store=store)
        assert await get_json("v.json", store=store) == value

    async def test_upload_bytes_then_get_bytes_round_trips(self, store) -> None:
        await upload_bytes("blobs/b.bin", b"\x00\x01payload", store=store)
        assert await get_bytes("blobs/b.bin", store=store) == b"\x00\x01payload"

    async def test_get_bytes_miss_returns_none(self, store) -> None:
        assert await get_bytes("missing/key.bin", store=store) is None

    async def test_get_json_miss_returns_none(self, store) -> None:
        assert await get_json("missing/key.json", store=store) is None

    async def test_stored_null_and_miss_are_told_apart_by_get_bytes(
        self, store
    ) -> None:
        """get_json reads both as None; get_bytes is the documented way to
        tell a written ``null`` from a missing key."""
        await put_json("null.json", None, store=store)
        assert await get_json("null.json", store=store) is None
        assert await get_bytes("null.json", store=store) == b"null"
        assert await get_bytes("absent.json", store=store) is None

    async def test_normalises_staging_path_by_default(self, store) -> None:
        await put_json("configs/wf.json", {"x": 1}, store=store)
        staging = os.path.join(constants.TEMPORARY_PATH, "configs/wf.json")
        assert await get_json(staging, store=store) == {"x": 1}
        assert await get_bytes(staging, store=store) == b'{"x":1}'

    async def test_normalize_false_uses_exact_key(self, store) -> None:
        await _put("configs/exact.json", b"[1]", store)
        staging = os.path.join(constants.TEMPORARY_PATH, "configs/exact.json")
        assert await get_json("configs/exact.json", store=store, normalize=False) == [1]
        assert await get_json(staging, store=store, normalize=False) is None

    async def test_get_json_on_non_json_raises(self, store) -> None:
        await _put("not-json.txt", b"plain text", store)
        with pytest.raises(msgspec.DecodeError):
            await get_json("not-json.txt", store=store)

    async def test_store_is_keyword_only(self, store) -> None:
        with pytest.raises(TypeError):
            await get_bytes("k", store)  # type: ignore[misc]
        with pytest.raises(TypeError):
            await get_json("k", store)  # type: ignore[misc]

    async def test_non_404_failure_raises_storage_error(self, store) -> None:
        with patch.object(
            obstore, "get_async", AsyncMock(side_effect=RuntimeError("boom"))
        ):
            with pytest.raises(StorageError):
                await get_bytes("k", store=store)
            with pytest.raises(StorageError):
                await get_json("k", store=store)

    async def test_over_max_bytes_raises_before_reading_the_body(self) -> None:
        """The cap is checked against the response's size header, so an
        oversized object is never pulled into memory."""
        result = MagicMock()
        result.meta = {"size": 11}
        result.bytes_async = AsyncMock(return_value=b"x" * 11)
        with patch.object(obstore, "get_async", AsyncMock(return_value=result)):
            with pytest.raises(StorageObjectTooLargeError) as excinfo:
                await get_bytes("big.bin", store=MagicMock(), max_bytes=10)
        result.bytes_async.assert_not_awaited()
        err = excinfo.value
        assert (err.key, err.size, err.max_bytes) == ("big.bin", 11, 10)
        assert "download_file" in str(err)

    async def test_at_max_bytes_reads(self, store) -> None:
        await _put("exact.bin", b"x" * 10, store)
        assert await get_bytes("exact.bin", store=store, max_bytes=10) == b"x" * 10
        with pytest.raises(StorageObjectTooLargeError):
            await get_bytes("exact.bin", store=store, max_bytes=9)

    async def test_get_json_applies_max_bytes(self, store) -> None:
        await put_json("cfg.json", {"k": "v" * 20}, store=store)
        with pytest.raises(StorageObjectTooLargeError):
            await get_json("cfg.json", store=store, max_bytes=8)
        assert await get_json("cfg.json", store=store, max_bytes=1024) == {
            "k": "v" * 20
        }

    async def test_default_cap_is_8_mib_and_private_reader_is_uncapped(
        self, store
    ) -> None:
        cap = 8 * 1024 * 1024
        await _put("at-cap.bin", b"\0" * cap, store)
        await _put("over-cap.bin", b"\0" * (cap + 1), store)
        assert len(await get_bytes("at-cap.bin", store=store) or b"") == cap
        with pytest.raises(StorageObjectTooLargeError):
            await get_bytes("over-cap.bin", store=store)
        with pytest.raises(StorageObjectTooLargeError):
            await get_json("over-cap.bin", store=store)
        # The SDK's internal reader keeps reading any size.
        assert len(await _get_bytes("over-cap.bin", store) or b"") == cap + 1

    def test_too_large_error_routes_to_app_owner_not_retried(self) -> None:
        err = StorageObjectTooLargeError("m", key="k", size=2, max_bytes=1)
        assert isinstance(err, StorageError)
        assert isinstance(err, InvalidInputError)
        assert err.category is FailureCategory.INVALID_INPUT
        assert err.audience is Audience.APP_OWNER
        assert err.default_retryable is False
        assert err.code == "INVALID_INPUT_STORAGE_OBJECT_TOO_LARGE"

    async def test_private_alias_still_reads(self, store) -> None:
        """Apps imported ``_get_bytes`` before the public reader existed."""
        await _put("legacy.bin", b"v", store)
        assert await _get_bytes("legacy.bin", store) == b"v"
        assert await _get_bytes("absent.bin", store) is None


class TestDelete:
    async def test_delete_existing_key(self, store) -> None:
        await _put("del-me", b"data", store)
        deleted = await delete("del-me", store)
        assert deleted is True
        assert await _get_bytes("del-me", store) is None

    async def test_delete_missing_key_does_not_raise(self, store) -> None:
        # MemoryStore silently succeeds on delete of non-existent key
        result = await delete("not-there", store)
        assert isinstance(result, bool)


class TestListKeys:
    async def test_list_all_keys(self, store) -> None:
        await _put("a/b.txt", b"1", store)
        await _put("a/c.txt", b"2", store)
        keys = await list_keys(store=store)
        assert "a/b.txt" in keys
        assert "a/c.txt" in keys

    async def test_list_with_prefix(self, store) -> None:
        await _put("docs/x.txt", b"x", store)
        await _put("docs/y.txt", b"y", store)
        await _put("images/z.png", b"z", store)
        keys = await list_keys("docs/", store)
        assert "docs/x.txt" in keys
        assert "docs/y.txt" in keys
        assert "images/z.png" not in keys

    async def test_list_empty_store(self, store) -> None:
        keys = await list_keys(store=store)
        assert keys == []


class TestNormalizeKey:
    """Tests for normalize_key() — v2-compatible path normalisation."""

    def test_already_clean_key_is_unchanged(self) -> None:
        assert (
            normalize_key("artifacts/apps/foo/bar.jsonl")
            == "artifacts/apps/foo/bar.jsonl"
        )

    def test_leading_slash_is_stripped(self) -> None:
        assert normalize_key("/artifacts/foo.txt") == "artifacts/foo.txt"

    def test_trailing_slash_is_stripped(self) -> None:
        assert normalize_key("artifacts/foo/") == "artifacts/foo"

    def test_empty_string_returns_empty(self) -> None:
        assert normalize_key("") == ""

    def test_staging_path_strips_temporary_prefix(self) -> None:
        from application_sdk.constants import TEMPORARY_PATH

        staging = os.path.join(TEMPORARY_PATH, "artifacts/apps/myapp/run-1/out.json")
        assert normalize_key(staging) == "artifacts/apps/myapp/run-1/out.json"

    def test_staging_root_returns_empty(self) -> None:
        from application_sdk.constants import TEMPORARY_PATH

        assert normalize_key(TEMPORARY_PATH) == ""

    def test_absolute_path_strips_leading_slash(self) -> None:
        assert normalize_key("/data/output.parquet") == "data/output.parquet"

    def test_file_refs_key_is_unchanged(self) -> None:
        assert normalize_key("file_refs/abc123.jsonl") == "file_refs/abc123.jsonl"


class TestNormalizeIntegration:
    """normalize=True (default) round-trips staging paths transparently."""

    async def test_put_staging_path_readable_as_store_key(self, store) -> None:
        from application_sdk.constants import TEMPORARY_PATH

        staging = os.path.join(TEMPORARY_PATH, "artifacts/apps/app/wf/run/data.bin")
        await _put(staging, b"payload", store)
        # Can be retrieved with the normalised key
        result = await _get_bytes("artifacts/apps/app/wf/run/data.bin", store)
        assert result == b"payload"

    async def test_put_and_get_with_normalize_false_uses_exact_key(self, store) -> None:
        await _put("exact/key.bin", b"data", store, normalize=False)
        result = await _get_bytes("exact/key.bin", store, normalize=False)
        assert result == b"data"

    async def test_list_keys_adds_trailing_slash_to_prefix(self, store) -> None:
        await _put("docs/a.txt", b"a", store, normalize=False)
        await _put("docs_extra/b.txt", b"b", store, normalize=False)
        # "docs" without trailing slash should NOT match "docs_extra/"
        keys = await list_keys("docs", store, normalize=True)
        assert "docs/a.txt" in keys
        assert "docs_extra/b.txt" not in keys

    async def test_list_keys_suffix_filter(self, store) -> None:
        await _put("data/table.parquet", b"p", store, normalize=False)
        await _put("data/table.json", b"j", store, normalize=False)
        await _put("data/stats.parquet", b"p2", store, normalize=False)

        parquet_keys = await list_keys("data", store, suffix=".parquet")
        assert len(parquet_keys) == 2
        assert "data/table.parquet" in parquet_keys
        assert "data/stats.parquet" in parquet_keys
        assert "data/table.json" not in parquet_keys

        json_keys = await list_keys("data", store, suffix=".json")
        assert json_keys == ["data/table.json"]

        all_keys = await list_keys("data", store)
        assert len(all_keys) == 3


class TestUploadFile:
    async def test_upload_file_roundtrip(self, store, tmp_path) -> None:
        f = tmp_path / "data.bin"
        content = b"hello streaming world"
        f.write_bytes(content)

        sha256 = await upload_file("test/data.bin", f, store)
        assert len(sha256) == 64  # hex SHA-256

        # Verify what was stored
        dest = tmp_path / "out.bin"
        dl_sha256 = await download_file("test/data.bin", dest, store, compute_hash=True)
        assert dest.read_bytes() == content
        assert dl_sha256 == sha256

    async def test_upload_file_returns_correct_sha256(self, store, tmp_path) -> None:
        import hashlib

        content = b"checksum me"
        f = tmp_path / "check.bin"
        f.write_bytes(content)
        expected = hashlib.sha256(content).hexdigest()

        sha256 = await upload_file("check.bin", f, store)
        assert sha256 == expected

    async def test_upload_file_compute_hash_false_returns_none(
        self, store, tmp_path
    ) -> None:
        """``compute_hash=False`` skips the digest and returns None.

        Regression guard: PR #1624 introduced ``compute_hash`` so external
        stores (CloudStore) can avoid the integrity sidecar.  Removing the
        parameter would silently start computing hashes for every external
        upload — this test pins the contract.
        """
        f = tmp_path / "no_hash.bin"
        f.write_bytes(b"do not hash me")

        result = await upload_file("no_hash.bin", f, store, compute_hash=False)
        assert result is None

    async def test_upload_file_compute_hash_default_returns_digest(
        self, store, tmp_path
    ) -> None:
        """The default ``compute_hash=True`` continues to return a hex digest."""
        import hashlib

        content = b"default behaviour"
        f = tmp_path / "default.bin"
        f.write_bytes(content)

        result = await upload_file("default.bin", f, store)
        assert result == hashlib.sha256(content).hexdigest()

    async def test_upload_file_normalize_false(self, store, tmp_path) -> None:
        f = tmp_path / "x.bin"
        f.write_bytes(b"exact")
        await upload_file("exact/key.bin", f, store, normalize=False)
        raw = await _get_bytes("exact/key.bin", store, normalize=False)
        assert raw == b"exact"

    async def test_upload_file_retain_local_copy_true(self, store, tmp_path) -> None:
        f = tmp_path / "keep.bin"
        f.write_bytes(b"keep me")
        await upload_file("keep.bin", f, store, retain_local_copy=True)
        assert f.exists(), "Local file should be retained"

    async def test_upload_file_retain_local_copy_false_in_staging(
        self, store, tmp_path
    ) -> None:
        # Simulate file inside TEMPORARY_PATH so it's allowed to be deleted
        staging = tmp_path / "staging"
        staging.mkdir()
        f = staging / "delete_me.bin"
        f.write_bytes(b"delete me")

        with patch.object(constants, "TEMPORARY_PATH", str(staging)):
            await upload_file("del.bin", f, store, retain_local_copy=False)
        assert not f.exists(), "Local file should be deleted after upload"

    async def test_upload_file_retain_local_copy_false_outside_staging(
        self, store, tmp_path
    ) -> None:
        # File outside TEMPORARY_PATH should NOT be deleted (path traversal protection)
        f = tmp_path / "safe.bin"
        f.write_bytes(b"safe")

        with patch.object(constants, "TEMPORARY_PATH", str(tmp_path / "other")):
            await upload_file("safe.bin", f, store, retain_local_copy=False)
        assert f.exists(), "File outside staging should NOT be deleted"


class TestDownloadPrefix:
    async def test_download_prefix_basic(self, store, tmp_path) -> None:
        await _put("myprefix/a.txt", b"aaa", store, normalize=False)
        await _put("myprefix/b.txt", b"bbb", store, normalize=False)
        await _put("other/c.txt", b"ccc", store, normalize=False)

        paths = await download_prefix("myprefix", tmp_path, store=store)
        assert len(paths) == 2
        assert (tmp_path / "myprefix" / "a.txt").read_bytes() == b"aaa"
        assert (tmp_path / "myprefix" / "b.txt").read_bytes() == b"bbb"

    async def test_download_prefix_with_suffix_filter(self, store, tmp_path) -> None:
        await _put("data/file.parquet", b"pq", store, normalize=False)
        await _put("data/file.json", b"js", store, normalize=False)

        paths = await download_prefix("data", tmp_path, store=store, suffix=".parquet")
        assert len(paths) == 1
        assert paths[0].endswith("file.parquet")

    async def test_download_prefix_concurrent(self, store, tmp_path) -> None:
        """Verify multiple files are downloaded concurrently."""
        for i in range(8):
            await _put(
                f"batch/file_{i}.txt", f"content_{i}".encode(), store, normalize=False
            )

        paths = await download_prefix("batch", tmp_path, store=store, max_concurrency=3)
        assert len(paths) == 8
        for i in range(8):
            assert (
                tmp_path / f"batch/file_{i}.txt"
            ).read_bytes() == f"content_{i}".encode()

    async def test_download_prefix_empty(self, store, tmp_path) -> None:
        """Empty prefix returns no files."""
        paths = await download_prefix("nonexistent", tmp_path, store=store)
        assert paths == []

    async def test_download_prefix_respects_max_concurrency(
        self, store, tmp_path
    ) -> None:
        """Verify semaphore limits concurrent downloads."""
        from unittest.mock import patch

        for i in range(6):
            await _put(f"sem/f_{i}.txt", b"x", store, normalize=False)

        max_active = 0
        active = 0
        original_download = download_file

        async def tracking_download(*args, **kwargs):
            nonlocal active, max_active
            active += 1
            max_active = max(max_active, active)
            try:
                return await original_download(*args, **kwargs)
            finally:
                active -= 1

        with patch(
            "application_sdk.storage.ops.download_file", side_effect=tracking_download
        ):
            await download_prefix("sem", tmp_path, store=store, max_concurrency=2)

        assert max_active <= 2, f"Expected max 2 concurrent, got {max_active}"


class TestDownloadFile:
    async def test_download_file_missing_key_raises(self, store, tmp_path) -> None:
        with pytest.raises(StorageNotFoundError):
            await download_file("no/such/key.bin", tmp_path / "out.bin", store)

    async def test_download_file_no_hash(self, store, tmp_path) -> None:
        f = tmp_path / "src.bin"
        f.write_bytes(b"payload")
        await upload_file("payload.bin", f, store)

        dest = tmp_path / "dest.bin"
        result = await download_file("payload.bin", dest, store, compute_hash=False)
        assert result is None
        assert dest.read_bytes() == b"payload"

    async def test_download_file_creates_parent_dirs(self, store, tmp_path) -> None:
        f = tmp_path / "src.bin"
        f.write_bytes(b"nested")
        await upload_file("n.bin", f, store)

        dest = tmp_path / "a" / "b" / "c" / "out.bin"
        await download_file("n.bin", dest, store)
        assert dest.read_bytes() == b"nested"

    @pytest.mark.skipif(
        os.name == "nt", reason="POSIX file-mode bits not meaningful on Windows"
    )
    async def test_download_file_is_owner_only(self, store, tmp_path) -> None:
        """Downloaded artifacts must not be group/other-readable (umask-independent)."""
        f = tmp_path / "src.bin"
        f.write_bytes(b"secret")
        await upload_file("perm.bin", f, store)

        dest = tmp_path / "out.bin"
        await download_file("perm.bin", dest, store)
        assert dest.stat().st_mode & 0o077 == 0


class TestUploadBytes:
    """The byte-put primitive: same write-side integrity as upload_file."""

    async def test_writes_bytes_and_sidecar_returns_digest(self, store) -> None:
        sha = await upload_bytes("out/blob.bin", b"payload", store)
        assert sha == hashlib.sha256(b"payload").hexdigest()
        assert await _get_bytes("out/blob.bin", store) == b"payload"
        assert await _get_bytes("out/blob.bin.sha256", store) == sha.encode()

    async def test_normalises_staging_path_by_default(self, store) -> None:
        staging = os.path.join(constants.TEMPORARY_PATH, "out/staged.bin")
        await upload_bytes(staging, b"x", store)
        assert await _get_bytes("out/staged.bin", store, normalize=False) == b"x"

    async def test_compute_hash_false_writes_no_sidecar(self, store) -> None:
        assert await upload_bytes("ext/x.bin", b"x", store, compute_hash=False) is None
        assert await _get_bytes("ext/x.bin", store) == b"x"
        assert await _get_bytes("ext/x.bin.sha256", store) is None

    async def test_empty_payload(self, store) -> None:
        sha = await upload_bytes("out/zero.bin", b"", store)
        assert sha == hashlib.sha256(b"").hexdigest()
        assert await _get_bytes("out/zero.bin", store) == b""

    async def test_object_absent_after_put_raises(self, store) -> None:
        """A store that drops the object is caught by the readback HEAD."""
        with patch.object(obstore, "open_writer_async", _DiscardingWriter):
            with pytest.raises(StorageError, match="absent from the store"):
                await upload_bytes("out/dropped.bin", b"data", store, verify=True)
        assert await _get_bytes("out/dropped.bin.sha256", store) is None

    async def test_bound_store_put_attributes_reach_the_writer(self, store) -> None:
        from application_sdk.storage.ops import BoundStore

        real_open = obstore.open_writer_async
        seen: list[object] = []

        def _open_spy(st, key, **kwargs):
            seen.append(kwargs.get("attributes"))
            kwargs.pop("attributes", None)  # MemoryStore keeps no attributes
            return real_open(st, key, **kwargs)

        attrs = {"Storage-Class": "STANDARD_IA"}
        with patch.object(obstore, "open_writer_async", _open_spy):
            await upload_bytes(
                "k.bin", b"v", BoundStore(store, attrs), compute_hash=False
            )
        assert seen == [attrs]

    async def test_large_payload_streams_like_a_file(self, store, monkeypatch) -> None:
        """Same transport as upload_file: deployment part size, budget, marks.

        The old temp-file path got these from upload_file; a bare put_async
        would skip all three.
        """
        from application_sdk.storage import _ops_stream
        from application_sdk.storage._budget import transfer_budget

        part = 1024 * 1024
        monkeypatch.setattr(constants, "STORAGE_UPLOAD_PART_SIZE_BYTES", part)
        monkeypatch.setattr(constants, "STORAGE_UPLOAD_PART_SIZE_OVERRIDDEN", True)
        marks: list[str] = []
        tracker = MagicMock()
        tracker.mark_progress.side_effect = marks.append
        monkeypatch.setattr(_ops_stream, "current_progress_tracker", lambda: tracker)
        real_open = obstore.open_writer_async
        buffer_sizes: list[int] = []

        def _open_spy(st, key, **kwargs):
            buffer_sizes.append(kwargs["buffer_size"])
            return real_open(st, key, **kwargs)

        data = os.urandom(3 * part + 17)
        with patch.object(obstore, "open_writer_async", _open_spy):
            sha = await upload_bytes("big.bin", data, store)

        assert sha == hashlib.sha256(data).hexdigest()
        assert await _get_bytes("big.bin", store) == data
        assert buffer_sizes == [part]
        assert marks == ["storage.upload_part"] * 4
        assert transfer_budget().peak > 0

    async def test_upload_failure_emits_storage_telemetry(self, store) -> None:
        from application_sdk.storage import _ops_stream

        def _boom(*_a, **_k):
            raise RuntimeError("store unavailable")

        with (
            patch.object(obstore, "open_writer_async", _boom),
            patch.object(_ops_stream, "_log_storage_event") as event,
            pytest.raises(StorageError),
        ):
            await upload_bytes("k.bin", b"v", store)
        assert event.call_args.kwargs["outcome"] == "failure"


class _DiscardingWriter:
    """An ``open_writer_async`` stand-in that accepts every byte and stores none."""

    def __init__(self, *_args: object, **_kwargs: object) -> None:
        pass

    async def __aenter__(self) -> _DiscardingWriter:
        return self

    async def __aexit__(self, *_exc: object) -> None:
        return None

    async def write(self, buffer: bytes | memoryview) -> int:
        return len(buffer)


class _PlainEnum(enum.Enum):
    A = 1


class TestPutJson:
    """Tests for the public put_json() helper."""

    async def test_serialises_dict_and_writes(self, store) -> None:
        payload = {"workflow_id": "wf-1", "count": 42}
        await put_json("configs/wf-1.json", payload, store)
        raw = await _get_bytes("configs/wf-1.json", store)
        assert raw == msgspec.json.encode(payload)

    async def test_normalises_staging_path_by_default(self, store) -> None:
        staging = os.path.join(constants.TEMPORARY_PATH, "configs/wf-2.json")
        await put_json(staging, {"x": 1}, store)
        raw = await _get_bytes("configs/wf-2.json", store)
        assert raw == msgspec.json.encode({"x": 1})

    async def test_normalize_false_uses_exact_key(self, store) -> None:
        await put_json("exact/key.json", [1, 2, 3], store, normalize=False)
        raw = await _get_bytes("exact/key.json", store, normalize=False)
        assert raw == msgspec.json.encode([1, 2, 3])

    async def test_accepts_list_and_primitives(self, store) -> None:
        for value, key in [
            ([1, 2], "list.json"),
            ("hello", "str.json"),
            (99, "int.json"),
            (True, "bool.json"),
            (None, "null.json"),
        ]:
            await put_json(key, value, store)
            raw = await _get_bytes(key, store)
            assert raw == msgspec.json.encode(value), (
                f"serialisation mismatch for key={key!r}"
            )

    async def test_writes_tuples_as_arrays(self, store) -> None:
        """A tuple keeps its items, so it is written, not refused: apps pass
        pydantic ``Tuple`` fields through ``model_dump()`` (FND-5458 audit)."""
        await put_json("tuples.json", {"cands": [("g", "q", "t")]}, store)
        raw = await _get_bytes("tuples.json", store)
        assert msgspec.json.decode(raw) == {"cands": [["g", "q", "t"]]}

    async def test_writes_str_and_int_enums_as_their_value(self, store) -> None:
        """A StrEnum/IntEnum member is a str/int, written as its value."""

        class Colour(str, enum.Enum):
            RED = "red"

        class Size(enum.IntEnum):
            BIG = 3

        await put_json("enums.json", {"c": Colour.RED, "s": Size.BIG}, store)
        raw = await _get_bytes("enums.json", store)
        assert msgspec.json.decode(raw) == {"c": "red", "s": 3}

    async def test_writes_a_value_shared_by_two_branches(self, store) -> None:
        """Only a container inside itself is a cycle, not one seen twice."""
        shared = {"x": [1, 2]}
        await put_json("shared.json", {"a": shared, "b": [shared, shared]}, store)
        raw = await _get_bytes("shared.json", store)
        assert msgspec.json.decode(raw)["b"] == [{"x": [1, 2]}, {"x": [1, 2]}]

    async def test_depth_matches_the_encoder_limit(self, store) -> None:
        def nested(levels: int) -> list:
            value: list = []
            for _ in range(levels - 1):
                value = [value]
            return value

        await put_json("deep.json", nested(254), store)
        with pytest.raises(NonJsonValueError) as exc:
            await put_json("deeper.json", nested(255), store)
        assert exc.value.value_summary == "list (nested deeper than 254 levels)"

    @pytest.mark.parametrize("shape", ["dict", "list", "fan-out"])
    async def test_refuses_a_container_that_contains_itself(self, store, shape) -> None:
        """Refused at once, not walked forever (lens F-721481)."""
        value: object
        if shape == "dict":
            value = {}
            value["self"] = value
            path = "$.self"
        else:
            value = []
            value.append(value)
            if shape == "fan-out":
                # Two children per level: a depth cap alone would walk 2**254.
                value.append(value)
            path = "$[0]"
        with pytest.raises(NonJsonValueError) as exc:
            await asyncio.wait_for(put_json("cycle.json", value, store), timeout=5)
        assert exc.value.field == path
        assert exc.value.value_summary.endswith("(contains itself)")

    @pytest.mark.parametrize(
        ("value", "path"),
        [
            pytest.param({"t": datetime(2026, 1, 1, tzinfo=UTC)}, "$.t", id="datetime"),
            pytest.param({"d": Decimal("1.5")}, "$.d", id="decimal"),
            pytest.param({"ratio": math.nan}, "$.ratio", id="nan"),
            pytest.param({"pairs": [("a", math.inf)]}, "$.pairs[0][1]", id="in-tuple"),
            pytest.param({"e": _PlainEnum.A}, "$.e", id="plain-enum"),
            pytest.param({"s": "\ud800"}, "$.s", id="lone-surrogate"),
            pytest.param({"k": {"\ud800": 1}}, "$.k", id="lone-surrogate-key"),
        ],
    )
    async def test_refuses_non_json_value_before_writing(
        self, store, value, path
    ) -> None:
        """Same rule as the state store and pub/sub: a value JSON would change
        (datetime to string, NaN to null) is refused, not written (FND-5458)."""
        with pytest.raises(NonJsonValueError) as exc:
            await put_json("configs/bad.json", value, store)
        assert exc.value.field == path
        assert exc.value.operation == "put_json"
        assert await _get_bytes("configs/bad.json", store) is None


# ---------------------------------------------------------------------------
# Structured transfer logs (BLDX-1155 #6: surface what's actually happening)
# ---------------------------------------------------------------------------


class TestTransferLogging:
    """upload_file / download_file must emit structured per-attempt log events.

    A prior RCA was wrong-footed by the absence of these fields: we said
    "single attempt" when ~5–6 attempts had actually happened in the Rust
    layer. Even though we cannot count Rust retries directly, we *can*
    expose what the SDK observed: bytes, elapsed, throughput, outcome, error
    class. That alone closes the worst gap.
    """

    async def test_upload_emits_success_log_with_metrics(
        self, store, tmp_path, loguru_capture
    ) -> None:
        f = tmp_path / "p.bin"
        f.write_bytes(b"x" * (256 * 1024))
        await upload_file("metrics/up.bin", f, store)

        events = [r for r in loguru_capture if r["extra"].get("storage_op")]
        outcome_events = [r for r in events if r["extra"].get("outcome") == "success"]
        assert outcome_events, (
            "expected at least one structured 'success' upload event; "
            f"got events: {[r['message'] for r in events]}"
        )
        evt = outcome_events[-1]
        assert evt["extra"].get("storage_op") == "upload"
        assert evt["extra"].get("size_bytes") == 256 * 1024
        assert evt["extra"].get("elapsed_ms") is not None
        assert evt["extra"].get("store_path") == "metrics/up.bin"

    async def test_download_emits_failure_log_with_error_class(
        self, store, tmp_path, loguru_capture
    ) -> None:
        with pytest.raises(StorageNotFoundError):
            await download_file("no/such/key.bin", tmp_path / "out.bin", store)

        events = [r for r in loguru_capture if r["extra"].get("storage_op")]
        failure_events = [r for r in events if r["extra"].get("outcome") == "failure"]
        assert failure_events, (
            "expected at least one structured 'failure' download event; "
            f"got events: {[r['message'] for r in events]}"
        )
        evt = failure_events[-1]
        assert evt["extra"].get("storage_op") == "download"
        assert evt["extra"].get("error_class") is not None
        # Not-found should be classified explicitly.
        assert evt["extra"].get("error_class") in {
            "StorageNotFoundError",
            "FileNotFoundError",
        } or "NotFound" in evt["extra"].get("error_class", "")


# ---------------------------------------------------------------------------
# delete / exists / upload / download — error handling and behaviour
# ---------------------------------------------------------------------------


async def test_delete_wraps_non_404_failure() -> None:
    store = MagicMock()
    with (
        patch(
            "application_sdk.storage.ops.obstore.delete_async",
            new=AsyncMock(side_effect=RuntimeError("permission denied")),
        ),
        pytest.raises(StorageError),
    ):
        await delete("k", store, normalize=False)


async def test_delete_returns_false_on_404() -> None:
    store = MagicMock()
    with patch(
        "application_sdk.storage.ops.obstore.delete_async",
        new=AsyncMock(side_effect=RuntimeError("status code: 404 Not Found")),
    ):
        assert await delete("k", store, normalize=False) is False


async def test_exists_returns_false_on_404() -> None:
    store = MagicMock()
    with patch(
        "application_sdk.storage.ops.obstore.head_async",
        new=AsyncMock(side_effect=RuntimeError("not found")),
    ):
        assert await exists("k", store, normalize=False) is False


async def test_exists_wraps_non_404_failure() -> None:
    store = MagicMock()
    with (
        patch(
            "application_sdk.storage.ops.obstore.head_async",
            new=AsyncMock(side_effect=RuntimeError("server error")),
        ),
        pytest.raises(StorageError),
    ):
        await exists("k", store, normalize=False)


async def test_exists_returns_true_on_success() -> None:
    store = MagicMock()
    with patch(
        "application_sdk.storage.ops.obstore.head_async",
        new=AsyncMock(return_value=MagicMock()),
    ):
        assert await exists("k", store, normalize=False) is True


async def test_upload_file_wraps_failure_as_storage_error(tmp_path) -> None:
    """The writer raises mid-upload; ops must wrap it as StorageError."""
    f = tmp_path / "x.bin"
    f.write_bytes(b"data")

    class _BoomCM:
        async def __aenter__(self) -> None:
            raise RuntimeError("network")

        async def __aexit__(self, *exc) -> None:  # pragma: no cover - not reached
            return None

    with (
        patch(
            "application_sdk.storage.ops.obstore.open_writer_async",
            return_value=_BoomCM(),
        ),
        pytest.raises(StorageError) as excinfo,
    ):
        await upload_file("k", f, MagicMock(), normalize=False)
    assert excinfo.value.key == "k"


async def test_download_file_translates_404_to_not_found(tmp_path) -> None:
    """Download must translate a 404 from obstore into StorageNotFoundError."""
    with (
        patch(
            "application_sdk.storage.ops.obstore.get_async",
            new=AsyncMock(side_effect=RuntimeError("Key not found")),
        ),
        pytest.raises(StorageNotFoundError),
    ):
        await download_file("k", tmp_path / "out.bin", MagicMock(), normalize=False)


async def test_download_file_wraps_non_404_get_failure(tmp_path) -> None:
    with (
        patch(
            "application_sdk.storage.ops.obstore.get_async",
            new=AsyncMock(side_effect=RuntimeError("permission denied")),
        ),
        pytest.raises(StorageError) as excinfo,
    ):
        await download_file("k", tmp_path / "out.bin", MagicMock(), normalize=False)
    assert not isinstance(excinfo.value, StorageNotFoundError)


# ---------------------------------------------------------------------------
# get_file_size (BLDX-1155: new public function)
# ---------------------------------------------------------------------------


class TestGetFileSize:
    async def test_returns_size_for_existing_key(self, store, tmp_path) -> None:
        content = b"hello world"
        await _put("size/file.bin", content, store, normalize=False)
        size = await get_file_size("size/file.bin", store, normalize=False)
        assert size == len(content)

    async def test_returns_none_for_missing_key(self, store) -> None:
        size = await get_file_size("no/such/key.bin", store, normalize=False)
        assert size is None

    async def test_non_404_error_raises_storage_error(self) -> None:
        store = MagicMock()
        with (
            patch(
                "application_sdk.storage.ops.obstore.head_async",
                new=AsyncMock(side_effect=RuntimeError("permission denied")),
            ),
            pytest.raises(StorageError),
        ):
            await get_file_size("k", store, normalize=False)


class TestGetFileMeta:
    """get_file_meta returns (size, e_tag) in one HEAD (BLDX-1523)."""

    async def test_returns_size_and_etag(self, store) -> None:
        await _put("meta/f.bin", b"hello", store, normalize=False)
        meta = await get_file_meta("meta/f.bin", store, normalize=False)
        assert meta is not None
        size, etag = meta
        assert size == 5
        assert etag  # MemoryStore supplies an etag; callers pin range GETs on it

    async def test_missing_key_returns_none(self, store) -> None:
        assert await get_file_meta("no/such.bin", store, normalize=False) is None

    async def test_non_404_error_raises_storage_error(self) -> None:
        store = MagicMock()
        with (
            patch(
                "application_sdk.storage.ops.obstore.head_async",
                new=AsyncMock(side_effect=RuntimeError("permission denied")),
            ),
            pytest.raises(StorageError),
        ):
            await get_file_meta("k", store, normalize=False)


async def test_download_file_wraps_stream_failure(tmp_path) -> None:
    """If streaming raises mid-download, the failure must be wrapped."""

    class _BoomStream:
        def __aiter__(self):
            return self

        async def __anext__(self):
            raise RuntimeError("disk full")

    result_obj = MagicMock()
    result_obj.stream.return_value = _BoomStream()

    with (
        patch(
            "application_sdk.storage.ops.obstore.get_async",
            new=AsyncMock(return_value=result_obj),
        ),
        pytest.raises(StorageError),
    ):
        await download_file("k", tmp_path / "out.bin", MagicMock(), normalize=False)


async def test_upload_file_does_not_delete_when_retain_local_copy_true(
    tmp_path,
) -> None:
    """Retain flag honoured even when path is inside staging."""
    f = tmp_path / "kept.bin"
    f.write_bytes(b"data")

    class _DummyCM:
        async def __aenter__(self):
            self.writer = AsyncMock()
            self.writer.write = AsyncMock()
            return self.writer

        async def __aexit__(self, *exc):
            return None

    with patch(
        "application_sdk.storage.ops.obstore.open_writer_async",
        return_value=_DummyCM(),
    ):
        # verify=False: open_writer_async is stubbed, so nothing actually
        # lands in the store and the post-upload readback has nothing to find.
        digest = await upload_file(
            "k",
            f,
            MagicMock(),
            retain_local_copy=True,
            normalize=False,
            verify=False,
        )
    assert isinstance(digest, str)
    assert f.exists()


# ---------------------------------------------------------------------------
# _safe_join_under — containment guard for prefix downloads (issue #1694)
# ---------------------------------------------------------------------------


class TestSafeJoinUnder:
    def test_simple_key_resolves_inside_root(self, tmp_path) -> None:
        from application_sdk.storage.ops import _safe_join_under

        result = _safe_join_under(tmp_path, "sub/file.txt")
        assert result == (tmp_path / "sub" / "file.txt").resolve()
        assert result.is_relative_to(tmp_path.resolve())

    def test_leading_slash_stripped(self, tmp_path) -> None:
        from application_sdk.storage.ops import _safe_join_under

        result = _safe_join_under(tmp_path, "/a/b.txt")
        assert result == (tmp_path / "a" / "b.txt").resolve()

    def test_parent_traversal_rejected(self, tmp_path) -> None:
        from application_sdk.storage.ops import _safe_join_under

        with pytest.raises(StorageError, match="Path traversal"):
            _safe_join_under(tmp_path, "../escape.txt")

    def test_mixed_traversal_rejected(self, tmp_path) -> None:
        from application_sdk.storage.ops import _safe_join_under

        with pytest.raises(StorageError, match="Path traversal"):
            _safe_join_under(tmp_path, "safe/../../escape.txt")

    def test_empty_rel_returns_root(self, tmp_path) -> None:
        from application_sdk.storage.ops import _safe_join_under

        result = _safe_join_under(tmp_path, "")
        assert result == tmp_path.resolve()


# ---------------------------------------------------------------------------
# _resolve_put_attributes — identity-based infra-store matching
# ---------------------------------------------------------------------------


class TestResolvePutAttributes:
    """_resolve_put_attributes returns the correct put attributes for every store variant.

    Covers:
    - BoundStore: returns embedded put_attributes directly (no infra lookup needed).
    - store=None: returns infra.storage_put_attributes.
    - store IS infra.storage: identity match, returns infra.storage_put_attributes.
    - store IS infra.upstream_storage: returns infra.upstream_storage_put_attributes.
    - unrelated store: returns None.
    - no infra context: returns None.
    """

    def _make_infra(
        self, store, put_attrs, *, upstream_store=None, upstream_put_attrs=None
    ):
        from application_sdk.infrastructure.context import InfrastructureContext

        return InfrastructureContext(
            storage=store,
            storage_put_attributes=put_attrs,
            upstream_storage=upstream_store,
            upstream_storage_put_attributes=upstream_put_attrs,
        )

    def test_none_store_returns_infra_put_attributes(self) -> None:
        from application_sdk.infrastructure.context import set_infrastructure
        from application_sdk.storage.factory import create_memory_store
        from application_sdk.storage.ops import _resolve_put_attributes

        store = create_memory_store()
        put_attrs = {"Storage-Class": "STANDARD_IA"}
        set_infrastructure(self._make_infra(store, put_attrs))
        assert _resolve_put_attributes(None) == put_attrs

    def test_explicit_infra_store_returns_put_attributes(self) -> None:
        """Identity match: explicit store IS infra.storage → attributes returned."""
        from application_sdk.infrastructure.context import set_infrastructure
        from application_sdk.storage.factory import create_memory_store
        from application_sdk.storage.ops import _resolve_put_attributes

        store = create_memory_store()
        put_attrs = {"Storage-Class": "STANDARD_IA"}
        set_infrastructure(self._make_infra(store, put_attrs))
        assert _resolve_put_attributes(store) == put_attrs

    def test_upstream_store_returns_upstream_put_attributes(self) -> None:
        """SDR mode: store IS infra.upstream_storage → upstream put_attributes returned."""
        from application_sdk.infrastructure.context import set_infrastructure
        from application_sdk.storage.factory import create_memory_store
        from application_sdk.storage.ops import _resolve_put_attributes

        deploy_store = create_memory_store()
        upstream_store = create_memory_store()
        upstream_put_attrs = {"Storage-Class": "INTELLIGENT_TIERING"}
        set_infrastructure(
            self._make_infra(
                deploy_store,
                {"Storage-Class": "STANDARD_IA"},
                upstream_store=upstream_store,
                upstream_put_attrs=upstream_put_attrs,
            )
        )
        assert _resolve_put_attributes(upstream_store) == upstream_put_attrs

    def test_bound_store_returns_embedded_put_attributes(self) -> None:
        """BoundStore: put_attributes read from the wrapper, no infra context needed."""
        from application_sdk.storage.factory import create_memory_store
        from application_sdk.storage.ops import BoundStore, _resolve_put_attributes

        raw = create_memory_store()
        put_attrs = {"Storage-Class": "GLACIER"}
        bound = BoundStore(raw, put_attrs)
        assert _resolve_put_attributes(bound) == put_attrs

    def test_bound_store_none_put_attributes(self) -> None:
        """BoundStore with no put_attributes returns None."""
        from application_sdk.storage.factory import create_memory_store
        from application_sdk.storage.ops import BoundStore, _resolve_put_attributes

        bound = BoundStore(create_memory_store(), None)
        assert _resolve_put_attributes(bound) is None

    def test_resolve_store_unwraps_bound_store(self) -> None:
        """_resolve_store returns the inner ObjectStore when given a BoundStore."""
        from application_sdk.storage.factory import create_memory_store
        from application_sdk.storage.ops import BoundStore, _resolve_store

        raw = create_memory_store()
        bound = BoundStore(raw, {"Storage-Class": "GLACIER"})
        assert _resolve_store(bound) is raw

    def test_unrelated_store_returns_none(self) -> None:
        """A different store (e.g. CloudStore, test store) must not get infra attrs."""
        from application_sdk.infrastructure.context import set_infrastructure
        from application_sdk.storage.factory import create_memory_store
        from application_sdk.storage.ops import _resolve_put_attributes

        infra_store = create_memory_store()
        other_store = create_memory_store()
        set_infrastructure(
            self._make_infra(infra_store, {"Storage-Class": "STANDARD_IA"})
        )
        assert _resolve_put_attributes(other_store) is None

    def test_no_infra_context_returns_none(self) -> None:
        from application_sdk.storage.factory import create_memory_store
        from application_sdk.storage.ops import _resolve_put_attributes

        assert _resolve_put_attributes(None) is None
        assert _resolve_put_attributes(create_memory_store()) is None


class TestUploadPartSizeConfiguration:
    """Part size and concurrency are deployment-tunable (DISTR-899).

    A destination that emulates multipart with GCS ``compose`` pays one
    sequential round trip per part while sending no response bytes, so part
    *count* — not part size — decides whether an upload outruns a gateway idle
    timeout.  Deployments behind such a proxy need to raise the part size
    without a code change.

    ``verify=False`` throughout: the writer is stubbed, so no object reaches
    the store for the post-upload readback to find.
    """

    async def test_default_part_size_comes_from_constant(
        self, store, tmp_path, monkeypatch
    ) -> None:
        monkeypatch.setattr(
            "application_sdk.constants.STORAGE_UPLOAD_PART_SIZE_BYTES",
            32 * 1024 * 1024,
        )
        f = tmp_path / "a.bin"
        f.write_bytes(b"x" * 1024)

        with patch("application_sdk.storage.ops.obstore.open_writer_async") as writer:
            writer.return_value.__aenter__ = AsyncMock()
            writer.return_value.__aexit__ = AsyncMock(return_value=False)
            await upload_file("k", f, store, normalize=False, verify=False)

        assert writer.call_args.kwargs["buffer_size"] == 32 * 1024 * 1024

    async def test_env_overrides_an_explicit_chunk_size(
        self, store, tmp_path, monkeypatch
    ) -> None:
        """The operator outranks the caller: an app cannot know which tenant
        it lands on, so it must not pin a size the operator cannot correct."""
        monkeypatch.setattr(
            "application_sdk.constants.STORAGE_UPLOAD_PART_SIZE_BYTES",
            32 * 1024 * 1024,
        )
        monkeypatch.setattr(
            "application_sdk.constants.STORAGE_UPLOAD_PART_SIZE_OVERRIDDEN", True
        )
        f = tmp_path / "b.bin"
        f.write_bytes(b"x" * 1024)

        with patch("application_sdk.storage.ops.obstore.open_writer_async") as writer:
            writer.return_value.__aenter__ = AsyncMock()
            writer.return_value.__aexit__ = AsyncMock(return_value=False)
            await upload_file(
                "k",
                f,
                store,
                chunk_size=5 * 1024 * 1024,
                normalize=False,
                verify=False,
            )

        assert writer.call_args.kwargs["buffer_size"] == 32 * 1024 * 1024

    async def test_explicit_chunk_size_used_when_env_unset(
        self, store, tmp_path, monkeypatch
    ) -> None:
        """With no deployment override, calling code still chooses."""
        monkeypatch.setattr(
            "application_sdk.constants.STORAGE_UPLOAD_PART_SIZE_OVERRIDDEN", False
        )
        monkeypatch.setattr(
            "application_sdk.constants.STORAGE_UPLOAD_PART_SIZE_BYTES",
            32 * 1024 * 1024,
        )
        f = tmp_path / "b.bin"
        f.write_bytes(b"x" * 1024)

        with patch("application_sdk.storage.ops.obstore.open_writer_async") as writer:
            writer.return_value.__aenter__ = AsyncMock()
            writer.return_value.__aexit__ = AsyncMock(return_value=False)
            await upload_file(
                "k",
                f,
                store,
                chunk_size=5 * 1024 * 1024,
                normalize=False,
                verify=False,
            )

        assert writer.call_args.kwargs["buffer_size"] == 5 * 1024 * 1024

    async def test_max_concurrency_is_passed_through(
        self, store, tmp_path, monkeypatch
    ) -> None:
        """Peak memory is part_size * max_concurrency, so both must be tunable."""
        monkeypatch.setattr(
            "application_sdk.constants.STORAGE_UPLOAD_MAX_CONCURRENCY", 4
        )
        f = tmp_path / "c.bin"
        f.write_bytes(b"x" * 1024)

        with patch("application_sdk.storage.ops.obstore.open_writer_async") as writer:
            writer.return_value.__aenter__ = AsyncMock()
            writer.return_value.__aexit__ = AsyncMock(return_value=False)
            await upload_file("k", f, store, normalize=False, verify=False)

        assert writer.call_args.kwargs["max_concurrency"] == 4
