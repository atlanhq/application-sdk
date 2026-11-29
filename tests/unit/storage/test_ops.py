"""Unit tests for storage ops using MemoryStore."""

from __future__ import annotations

import asyncio
import enum
import hashlib
import itertools
import math
import os
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import obstore
import orjson
import pytest

from application_sdk import constants
from application_sdk.errors.leaves import NonJsonValueError
from application_sdk.storage import _ops_seam
from application_sdk.storage.batch import download_prefix, list_keys
from application_sdk.storage.chunked import _part_path, _transfer_state_path
from application_sdk.storage.errors import StorageError, StorageNotFoundError
from application_sdk.storage.factory import create_local_store, create_memory_store
from application_sdk.storage.ops import (
    _exists_confirmed,
    _get_bytes,
    _get_file_meta_confirmed,
    _put,
    delete,
    download_file,
    download_file_chunked,
    exists,
    get_file_meta,
    get_file_size,
    normalize_key,
    put_json,
    upload_bytes,
    upload_file,
)
from tests.unit.private_stdlib import private_stdlib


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
        assert raw == orjson.dumps(payload)

    async def test_normalises_staging_path_by_default(self, store) -> None:
        staging = os.path.join(constants.TEMPORARY_PATH, "configs/wf-2.json")
        await put_json(staging, {"x": 1}, store)
        raw = await _get_bytes("configs/wf-2.json", store)
        assert raw == orjson.dumps({"x": 1})

    async def test_normalize_false_uses_exact_key(self, store) -> None:
        await put_json("exact/key.json", [1, 2, 3], store, normalize=False)
        raw = await _get_bytes("exact/key.json", store, normalize=False)
        assert raw == orjson.dumps([1, 2, 3])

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
            assert raw == orjson.dumps(value), f"serialisation mismatch for key={key!r}"

    async def test_writes_tuples_as_arrays(self, store) -> None:
        """A tuple keeps its items, so it is written, not refused: apps pass
        pydantic ``Tuple`` fields through ``model_dump()`` (FND-5458 audit)."""
        await put_json("tuples.json", {"cands": [("g", "q", "t")]}, store)
        raw = await _get_bytes("tuples.json", store)
        assert orjson.loads(raw) == {"cands": [["g", "q", "t"]]}

    async def test_writes_str_and_int_enums_as_their_value(self, store) -> None:
        """A StrEnum/IntEnum member is a str/int, written as its value."""

        class Colour(str, enum.Enum):
            RED = "red"

        class Size(enum.IntEnum):
            BIG = 3

        await put_json("enums.json", {"c": Colour.RED, "s": Size.BIG}, store)
        raw = await _get_bytes("enums.json", store)
        assert orjson.loads(raw) == {"c": "red", "s": 3}

    async def test_writes_a_value_shared_by_two_branches(self, store) -> None:
        """Only a container inside itself is a cycle, not one seen twice."""
        shared = {"x": [1, 2]}
        await put_json("shared.json", {"a": shared, "b": [shared, shared]}, store)
        raw = await _get_bytes("shared.json", store)
        assert orjson.loads(raw)["b"] == [{"x": [1, 2]}, {"x": [1, 2]}]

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
            pytest.param(
                {"t": datetime(2026, 1, 1, tzinfo=timezone.utc)}, "$.t", id="datetime"
            ),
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
# Typed not-found detection (BLDX-1155 #5: typed obstore exceptions)
# ---------------------------------------------------------------------------


class TestIsNotFound:
    """The not-found helper must recognise both built-in and typed exceptions."""

    def test_recognises_filenotfounderror(self) -> None:
        from application_sdk.storage.ops import _is_not_found

        assert _is_not_found(FileNotFoundError("/no/such")) is True

    def test_recognises_obstore_typed_notfounderror(self) -> None:
        """obstore.exceptions.NotFoundError must be classified as not-found."""
        from application_sdk.storage.ops import _is_not_found

        try:
            from obstore.exceptions import NotFoundError as ObstoreNotFoundError
        except ImportError:  # pragma: no cover — older obstore
            pytest.skip("obstore.exceptions.NotFoundError not available")

        assert _is_not_found(ObstoreNotFoundError("missing key")) is True

    def test_does_not_match_unrelated_messages(self) -> None:
        from application_sdk.storage.ops import _is_not_found

        assert _is_not_found(RuntimeError("internal failure")) is False
        assert _is_not_found(PermissionError("denied")) is False

    def test_substring_fallback_still_works(self) -> None:
        """Generic obstore errors carrying 404 strings remain identifiable."""
        from application_sdk.storage.ops import _is_not_found

        assert _is_not_found(RuntimeError("got HTTP 404 from S3")) is True
        assert _is_not_found(RuntimeError("key not found in bucket")) is True

    @pytest.mark.parametrize(
        "message",
        [
            "Access is denied. (os error 5)",
            "Unable to open file /tmp/t: Access is denied. (os error 5)",
            "Is a directory (os error 21)",
            "403 Forbidden: caller lacks storage.objects.delete",
        ],
        ids=["denied", "denied-opening-a-directory", "is-a-directory", "http-403"],
    )
    def test_permission_and_io_wordings_are_never_not_found(self, message) -> None:
        """FND-341: this helper backs delete(), exists(), the chunked download and
        delete_prefix, so anything it calls not-found is downgraded fleet-wide —
        delete()/exists() return False, delete_prefix() takes its benign path.
        A permission or I/O failure must never reach those paths; it has to raise.

        The Windows directory-stat shape is listed deliberately: the narrow
        relaxation for it lives in :func:`_is_local_dir_collision` and is consulted
        at exactly one call site, never widened into this shared classifier.
        """
        from application_sdk.storage.ops import _is_not_found

        assert _is_not_found(RuntimeError(message)) is False


class TestIsLocalDirCollision:
    """A local store key that resolves to a directory is 'no object', not a 403.

    FND-341: the relaxation exists so the root-marker probe does not read a
    directory stat as a permission failure. It must be decided by what the key
    resolves to — never by message wording alone, which would reclassify a
    genuine failure that happens to be worded the same way.
    """

    # The wording a Windows LocalStore produces when it stats a directory; used
    # to prove the *facts* outrank it in both directions.
    WINDOWS_DIR_STAT = (
        "Generic LocalFileSystem error: Unable to open file "
        "C:\\store\\t: Access is denied. (os error 5)"
    )

    def test_directory_key_is_a_collision(self, tmp_path) -> None:
        from application_sdk.storage.ops import _is_local_dir_collision

        store = create_local_store(tmp_path)
        (tmp_path / "t").mkdir()

        assert (
            _is_local_dir_collision(RuntimeError(self.WINDOWS_DIR_STAT), store, "t")
            is True
        )

    def test_nested_directory_key_is_a_collision(self, tmp_path) -> None:
        """Keys are '/'-separated regardless of the host OS separator."""
        from application_sdk.storage.ops import _is_local_dir_collision

        store = create_local_store(tmp_path)
        (tmp_path / "a" / "b").mkdir(parents=True)

        assert (
            _is_local_dir_collision(RuntimeError(self.WINDOWS_DIR_STAT), store, "a/b")
            is True
        )

    def test_regular_file_is_not_a_collision(self, tmp_path) -> None:
        """A regular *file* at the key is not a directory collision, even
        though the error is worded exactly like the directory stat. ``is_dir``
        is ``False`` for a file, so the probe leaves the failure fatal — this
        pins the dangerous ``is_dir() == True`` regression direction."""
        from application_sdk.storage.ops import _is_local_dir_collision

        store = create_local_store(tmp_path)
        (tmp_path / "t").write_bytes(b"x")

        assert (
            _is_local_dir_collision(RuntimeError(self.WINDOWS_DIR_STAT), store, "t")
            is False
        )

    def test_missing_key_is_not_a_collision(self, tmp_path) -> None:
        """Nothing at the key at all — `_is_not_found` owns that, not this."""
        from application_sdk.storage.ops import _is_local_dir_collision

        store = create_local_store(tmp_path)

        assert (
            _is_local_dir_collision(RuntimeError(self.WINDOWS_DIR_STAT), store, "t")
            is False
        )

    def test_non_local_store_is_never_a_collision(self) -> None:
        """Cloud backends have no directories, so a 403 worded like Windows'
        ERROR_ACCESS_DENIED must not be reclassified as a missing object."""
        from application_sdk.storage.ops import _is_local_dir_collision

        store = create_memory_store()

        assert (
            _is_local_dir_collision(RuntimeError(self.WINDOWS_DIR_STAT), store, "t")
            is False
        )

    @pytest.mark.parametrize(
        "message,expected",
        [
            (WINDOWS_DIR_STAT, True),
            (
                "Generic LocalFileSystem error: Unable to open file "
                "/store/t: Is a directory (os error 21)",
                True,
            ),
            ("Access is denied. (os error 5)", False),
            ("403 Forbidden: caller lacks storage.objects.get", False),
            (
                "Unable to open file /store/a.txt: Too many open files (os error 24)",
                False,
            ),
            ("internal failure", False),
        ],
        ids=[
            "windows-dir-stat",
            "posix-is-a-directory",
            "bare-denied",
            "http-403",
            "unrelated-open-failure",
            "unrelated",
        ],
    )
    def test_rootless_store_falls_back_to_the_conjunctive_message_shape(
        self, message, expected
    ) -> None:
        """A LocalStore with no prefix cannot resolve a key to a path here, so
        the message shape is all there is — and it stays conjunctive."""
        from obstore.store import LocalStore

        from application_sdk.storage.ops import _is_local_dir_collision

        store = LocalStore()
        assert store.prefix is None  # premise of the fallback branch

        assert _is_local_dir_collision(RuntimeError(message), store, "t") is expected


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
        new=AsyncMock(side_effect=RuntimeError("404")),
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


class TestClassifyTransferError:
    """Failure classification drives the error_family metric label (BLDX-1513)."""

    @pytest.mark.parametrize(
        "error_class, family",
        [
            (None, "none"),
            ("TimeoutError", "timeout"),
            ("BodyTimedOut", "timeout"),
            ("NotFoundError", "not_found"),
            ("GenericError", "generic"),
            ("PermissionError", "other"),
        ],
    )
    def test_families(self, error_class, family) -> None:
        from application_sdk.storage._telemetry import _classify_transfer_error

        assert _classify_transfer_error(error_class) == family


# ---------------------------------------------------------------------------
# BLDX-1513: download_file_chunked file_size (skip-HEAD) + prefix chunking
# ---------------------------------------------------------------------------


class TestChunkedFileSizeSkipsHead:
    """When the caller already knows the size, the chunked path must not HEAD —
    that's what lets a prefix download chunk large files without a per-file HEAD.
    """

    async def test_file_size_provided_skips_head_and_round_trips(
        self, store, tmp_path
    ) -> None:
        content = b"0123456789" * 5  # 50 bytes → 7 chunks at chunk_size=8
        await _put("big/f.bin", content, store, normalize=False)
        out = tmp_path / "f.bin"

        # HEAD blows up: the download must succeed anyway, proving file_size
        # short-circuited the HEAD.
        with patch(
            "application_sdk.storage.ops.obstore.head_async",
            new=AsyncMock(side_effect=AssertionError("HEAD must not be called")),
        ):
            digest = await download_file_chunked(
                "big/f.bin",
                out,
                store,
                chunk_size_bytes=8,
                compute_hash=True,
                normalize=False,
                file_size=len(content),
            )

        assert out.read_bytes() == content
        assert digest == hashlib.sha256(content).hexdigest()

    async def test_head_still_used_when_file_size_omitted(
        self, store, tmp_path
    ) -> None:
        content = b"z" * 40
        await _put("big/g.bin", content, store, normalize=False)
        out = tmp_path / "g.bin"
        # No file_size → the HEAD path runs; a broken HEAD surfaces as an error.
        with (
            patch(
                "application_sdk.storage.ops.obstore.head_async",
                new=AsyncMock(side_effect=RuntimeError("permission denied")),
            ),
            pytest.raises(StorageError),
        ):
            await download_file_chunked(
                "big/g.bin", out, store, chunk_size_bytes=8, normalize=False
            )


class TestResumableChunkedDownload:
    """Resume + etag version pinning for chunked downloads (BLDX-1523).

    Uses a real MemoryStore (which supports ``If-Match`` preconditions) with
    ``chunk_size_bytes=8`` so multi-chunk behaviour is exercised with tiny
    payloads. ``max_concurrent_chunks=1`` where determinism matters.
    """

    CONTENT = bytes(range(38))  # 5 chunks at chunk_size=8 (last chunk 6 bytes)

    def _state_path(self, out: Path) -> Path:
        state = _transfer_state_path(out)
        state.parent.mkdir(parents=True, exist_ok=True)
        return state

    async def test_fresh_download_pins_etag_and_removes_state(
        self, store, tmp_path
    ) -> None:
        await _put("res/f.bin", self.CONTENT, store, normalize=False)
        out = tmp_path / "f.bin"

        real_get = __import__("obstore").get_async
        seen_options: list[dict] = []

        async def counting_get(st, key, **kw):
            if key.endswith(".sha256"):  # the integrity sidecar read, not a range GET
                return await real_get(st, key, **kw)
            seen_options.append(kw.get("options") or {})
            return await real_get(st, key, **kw)

        with patch("application_sdk.storage.ops.obstore.get_async", new=counting_get):
            digest = await download_file_chunked(
                "res/f.bin",
                out,
                store,
                chunk_size_bytes=8,
                compute_hash=True,
                normalize=False,
            )

        assert out.read_bytes() == self.CONTENT
        assert digest == hashlib.sha256(self.CONTENT).hexdigest()
        # every range GET carried the etag pin from the internal HEAD
        assert len(seen_options) == 5
        assert all(o.get("if_match") for o in seen_options)
        # checkpoint removed on success — file is observably complete
        assert not self._state_path(out).exists()

    async def test_interrupted_download_keeps_partial_then_resumes(
        self, store, tmp_path
    ) -> None:
        await _put("res/g.bin", self.CONTENT, store, normalize=False)
        out = tmp_path / "g.bin"
        real_get = __import__("obstore").get_async

        async def failing_get(st, key, **kw):
            rng = (kw.get("options") or {}).get("range")
            if rng and rng[0] == 16:  # chunk index 2
                raise RuntimeError("simulated network drop")
            return await real_get(st, key, **kw)

        with (
            patch("application_sdk.storage.ops.obstore.get_async", new=failing_get),
            pytest.raises(StorageError),
        ):
            await download_file_chunked(
                "res/g.bin",
                out,
                store,
                chunk_size_bytes=8,
                max_concurrent_chunks=1,
                normalize=False,
            )

        assert _part_path(out).exists()
        assert not out.exists()
        state = orjson.loads(self._state_path(out).read_bytes())
        assert state["done"] == [0, 1]

        # Retry fetches ONLY the missing chunks (2,3,4).
        fetched_ranges: list[tuple] = []

        async def counting_get(st, key, **kw):
            if key.endswith(".sha256"):  # the integrity sidecar read, not a range GET
                return await real_get(st, key, **kw)
            fetched_ranges.append((kw.get("options") or {}).get("range"))
            return await real_get(st, key, **kw)

        with patch("application_sdk.storage.ops.obstore.get_async", new=counting_get):
            digest = await download_file_chunked(
                "res/g.bin",
                out,
                store,
                chunk_size_bytes=8,
                max_concurrent_chunks=1,
                compute_hash=True,
                normalize=False,
            )

        assert sorted(r[0] for r in fetched_ranges) == [16, 24, 32]
        assert out.read_bytes() == self.CONTENT
        assert digest == hashlib.sha256(self.CONTENT).hexdigest()
        assert not self._state_path(out).exists()

    async def test_object_rewritten_mid_download_restarts_fresh_once(
        self, store, tmp_path
    ) -> None:
        await _put("res/h.bin", self.CONTENT, store, normalize=False)
        out = tmp_path / "h.bin"
        # Force a stale etag: every pinned GET 412s, the restart re-HEADs and
        # succeeds against the current generation.
        digest = await download_file_chunked(
            "res/h.bin",
            out,
            store,
            chunk_size_bytes=8,
            compute_hash=True,
            normalize=False,
            file_size=len(self.CONTENT),
            etag='"stale-etag"',
        )
        assert out.read_bytes() == self.CONTENT
        assert digest == hashlib.sha256(self.CONTENT).hexdigest()
        assert not self._state_path(out).exists()

    async def test_persistent_precondition_failure_raises(
        self, store, tmp_path
    ) -> None:
        from obstore.exceptions import PreconditionError

        await _put("res/i.bin", self.CONTENT, store, normalize=False)
        out = tmp_path / "i.bin"

        async def always_412(st, key, **kw):
            raise PreconditionError("simulated: object keeps changing")

        with (
            patch("application_sdk.storage.ops.obstore.get_async", new=always_412),
            pytest.raises(StorageError, match="kept changing"),
        ):
            await download_file_chunked(
                "res/i.bin", out, store, chunk_size_bytes=8, normalize=False
            )
        # Mixed-generation partials are never left behind.
        assert not out.exists()
        assert not self._state_path(out).exists()

    async def test_restart_after_412_is_still_pinned(self, store, tmp_path) -> None:
        """The restart after a 412 must re-pin, not fall back to unpinned GETs.

        The restart clears ``etag`` along with ``file_size``, and reading only
        that half suggests attempt 2 runs unpinned — which would make a rewrite
        *during the restart* undetectable. It does not: clearing the etag is
        what lets the loop's ``if etag is None`` branch repopulate it from the
        fresh HEAD, re-pinning against the new generation.

        Pinned here means every range GET on attempt 2 carries ``If-Match``, so
        a third generation appearing mid-restart raises rather than silently
        splicing two generations into a right-length file. A review of this
        code read the clear without the repopulation and concluded the
        opposite, so the property is pinned rather than left to inspection.
        """
        await _put("res/pin.bin", self.CONTENT, store, normalize=False)
        out = tmp_path / "pin.bin"

        real_get = obstore.get_async
        real_get_range = obstore.get_range_async
        real_head = obstore.head_async
        pinned: list[str] = []
        # Both range-GET entry points are instrumented on purpose. The unpinned
        # branch calls get_range_async, NOT get_async, so a probe that watches
        # only get_async cannot see the failure mode at all — it would pass on
        # broken code by observing nothing.
        unpinned: list[int] = []
        heads = {"count": 0}
        fired_412 = {"done": False}

        async def counting_get(st, key, **kw):
            options = kw.get("options") or {}
            if "range" in options:
                pinned.append(options["if_match"])
                if not fired_412["done"]:
                    fired_412["done"] = True
                    from obstore.exceptions import PreconditionError

                    raise PreconditionError("simulated: object rewritten once")
            return await real_get(st, key, **kw)

        async def counting_get_range(st, key, *, start, length):
            unpinned.append(start)
            return await real_get_range(st, key, start=start, length=length)

        async def counting_head(st, key):
            heads["count"] += 1
            return await real_head(st, key)

        with (
            patch(
                "application_sdk.storage.chunked.obstore.get_async", new=counting_get
            ),
            patch(
                "application_sdk.storage.chunked.obstore.get_range_async",
                new=counting_get_range,
            ),
            patch(
                "application_sdk.storage.chunked.obstore.head_async", new=counting_head
            ),
        ):
            await download_file_chunked(
                "res/pin.bin", out, store, chunk_size_bytes=8, normalize=False
            )

        assert out.read_bytes() == self.CONTENT
        # The restart happened: one HEAD for the original attempt, one more to
        # re-resolve size + etag against the new generation.
        assert fired_412["done"], "the 412 never fired — test proves nothing"
        assert heads["count"] >= 2, f"no restart HEAD issued (heads={heads['count']})"
        # Every range GET across both attempts carried If-Match. A single
        # unpinned fetch means the restart lost the pin.
        assert not unpinned, (
            f"restart ran unpinned — {len(unpinned)} range GET(s) at offsets "
            f"{unpinned} bypassed If-Match"
        )
        assert all(tag is not None for tag in pinned)

    async def test_checkpoint_from_other_generation_is_discarded(
        self, store, tmp_path
    ) -> None:
        await _put("res/j.bin", self.CONTENT, store, normalize=False)
        out = tmp_path / "j.bin"
        # Plant a full-size file of zeros plus a checkpoint claiming all chunks
        # done — but for a DIFFERENT etag. The download must not trust it.
        out.write_bytes(b"\x00" * len(self.CONTENT))
        self._state_path(out).write_bytes(
            orjson.dumps(
                {
                    "key": "res/j.bin",
                    "file_size": len(self.CONTENT),
                    "chunk_size": 8,
                    "etag": "some-old-generation",
                    "done": [0, 1, 2, 3, 4],
                }
            )
        )
        digest = await download_file_chunked(
            "res/j.bin",
            out,
            store,
            chunk_size_bytes=8,
            compute_hash=True,
            normalize=False,
        )
        assert out.read_bytes() == self.CONTENT  # zeros were NOT trusted
        assert digest == hashlib.sha256(self.CONTENT).hexdigest()

    async def test_corrupt_checkpoint_falls_back_to_fresh(
        self, store, tmp_path
    ) -> None:
        await _put("res/k.bin", self.CONTENT, store, normalize=False)
        out = tmp_path / "k.bin"
        self._state_path(out).write_bytes(b"not json at all {{{")
        digest = await download_file_chunked(
            "res/k.bin",
            out,
            store,
            chunk_size_bytes=8,
            compute_hash=True,
            normalize=False,
        )
        assert out.read_bytes() == self.CONTENT
        assert digest == hashlib.sha256(self.CONTENT).hexdigest()
        assert not self._state_path(out).exists()

    async def test_resume_disabled_deletes_partial_on_failure(
        self, store, tmp_path
    ) -> None:
        await _put("res/l.bin", self.CONTENT, store, normalize=False)
        out = tmp_path / "l.bin"
        real_get = __import__("obstore").get_async

        async def failing_get(st, key, **kw):
            rng = (kw.get("options") or {}).get("range")
            if rng and rng[0] == 16:
                raise RuntimeError("boom")
            return await real_get(st, key, **kw)

        with (
            patch("application_sdk.storage.ops.obstore.get_async", new=failing_get),
            pytest.raises(StorageError),
        ):
            await download_file_chunked(
                "res/l.bin",
                out,
                store,
                chunk_size_bytes=8,
                max_concurrent_chunks=1,
                normalize=False,
                resume=False,
            )
        # Legacy behaviour: nothing left behind.
        assert not out.exists()
        assert not self._state_path(out).exists()

    async def test_small_file_leaves_no_checkpoint(self, store, tmp_path) -> None:
        await _put("res/small.bin", b"tiny", store, normalize=False)
        out = tmp_path / "small.bin"
        await download_file_chunked(
            "res/small.bin", out, store, chunk_size_bytes=8, normalize=False
        )
        assert out.read_bytes() == b"tiny"
        assert not self._state_path(out).exists()

    async def test_env_kill_switch_disables_resume_by_default(
        self, store, tmp_path
    ) -> None:
        # resume=None (the default every SDK call site uses) must follow
        # ATLAN_STORAGE_RESUME_DOWNLOADS — the fleet-wide kill-switch.
        await _put("res/m.bin", self.CONTENT, store, normalize=False)
        out = tmp_path / "m.bin"
        real_get = __import__("obstore").get_async

        async def failing_get(st, key, **kw):
            rng = (kw.get("options") or {}).get("range")
            if rng and rng[0] == 16:
                raise RuntimeError("boom")
            return await real_get(st, key, **kw)

        with (
            patch("application_sdk.constants.STORAGE_RESUME_DOWNLOADS", False),
            patch("application_sdk.storage.ops.obstore.get_async", new=failing_get),
            pytest.raises(StorageError),
        ):
            await download_file_chunked(
                "res/m.bin",
                out,
                store,
                chunk_size_bytes=8,
                max_concurrent_chunks=1,
                normalize=False,
            )
        # Kill-switch active → legacy behaviour: no partial, no checkpoint.
        assert not out.exists()
        assert not self._state_path(out).exists()

    @pytest.mark.parametrize(
        "bad_field, bad_value",
        [("file_size", 999), ("chunk_size", 4), ("key", "res/other.bin")],
    )
    async def test_checkpoint_generation_field_mismatch_is_discarded(
        self, store, tmp_path, bad_field, bad_value
    ) -> None:
        # The resume guard matches on key + file_size + chunk_size + etag; a
        # mismatch on ANY of them must discard the checkpoint, not resume.
        await _put("res/n.bin", self.CONTENT, store, normalize=False)
        out = tmp_path / "n.bin"
        meta = await get_file_meta("res/n.bin", store, normalize=False)
        assert meta is not None
        _, etag = meta
        out.write_bytes(b"\x00" * len(self.CONTENT))
        state = {
            "key": "res/n.bin",
            "file_size": len(self.CONTENT),
            "chunk_size": 8,
            "etag": etag,
            "done": [0, 1, 2, 3, 4],
        }
        state[bad_field] = bad_value
        self._state_path(out).write_bytes(orjson.dumps(state))

        fetched: list = []
        real_get = __import__("obstore").get_async

        async def counting_get(st, key, **kw):
            if key.endswith(".sha256"):  # the integrity sidecar read, not a range GET
                return await real_get(st, key, **kw)
            fetched.append((kw.get("options") or {}).get("range"))
            return await real_get(st, key, **kw)

        with patch("application_sdk.storage.ops.obstore.get_async", new=counting_get):
            await download_file_chunked(
                "res/n.bin", out, store, chunk_size_bytes=8, normalize=False
            )
        assert len(fetched) == 5  # checkpoint not trusted → all chunks re-fetched
        assert out.read_bytes() == self.CONTENT

    async def test_structurally_invalid_checkpoint_falls_back_to_fresh(
        self, store, tmp_path
    ) -> None:
        # Valid JSON, wrong shape ("done" not a list of ints) → same fallback
        # as unparseable JSON: fresh download, no crash.
        await _put("res/o.bin", self.CONTENT, store, normalize=False)
        out = tmp_path / "o.bin"
        self._state_path(out).write_bytes(
            orjson.dumps({"key": "res/o.bin", "done": "not-a-list"})
        )
        digest = await download_file_chunked(
            "res/o.bin",
            out,
            store,
            chunk_size_bytes=8,
            compute_hash=True,
            normalize=False,
        )
        assert out.read_bytes() == self.CONTENT
        assert digest == hashlib.sha256(self.CONTENT).hexdigest()
        assert not self._state_path(out).exists()

    async def test_unpinned_range_gets_when_etag_unavailable(
        self, store, tmp_path
    ) -> None:
        # file_size provided without etag → the HEAD is skipped, so no etag is
        # ever known: chunks must fetch via the unpinned get_range_async branch
        # and never touch the pinned get_async path.
        await _put("res/p.bin", self.CONTENT, store, normalize=False)
        out = tmp_path / "p.bin"
        with patch(
            "application_sdk.storage.ops.obstore.get_async",
            new=AsyncMock(
                side_effect=AssertionError("etag is None — must use get_range_async")
            ),
        ):
            digest = await download_file_chunked(
                "res/p.bin",
                out,
                store,
                chunk_size_bytes=8,
                compute_hash=True,
                normalize=False,
                file_size=len(self.CONTENT),
            )
        assert out.read_bytes() == self.CONTENT
        assert digest == hashlib.sha256(self.CONTENT).hexdigest()

    async def test_head_without_etag_downloads_unpinned(self, store, tmp_path) -> None:
        # A store whose HEAD carries no e_tag (allowed by the contract) must
        # fall back to unpinned get_range_async — no if_match anywhere.
        await _put("res/r.bin", self.CONTENT, store, normalize=False)
        out = tmp_path / "r.bin"
        real_range = __import__("obstore").get_range_async
        range_calls: list = []

        async def counting_range(st, key, **kw):
            range_calls.append(kw)
            return await real_range(st, key, **kw)

        with (
            patch(
                "application_sdk.storage.ops.obstore.head_async",
                new=AsyncMock(return_value={"size": len(self.CONTENT)}),
            ),
            patch(
                "application_sdk.storage.ops.obstore.get_async",
                new=AsyncMock(
                    side_effect=AssertionError("no etag — must not pin with if_match")
                ),
            ),
            patch(
                "application_sdk.storage.ops.obstore.get_range_async",
                new=counting_range,
            ),
        ):
            digest = await download_file_chunked(
                "res/r.bin",
                out,
                store,
                chunk_size_bytes=8,
                compute_hash=True,
                normalize=False,
            )
        assert out.read_bytes() == self.CONTENT
        assert digest == hashlib.sha256(self.CONTENT).hexdigest()
        assert len(range_calls) == 5
        assert all("if_match" not in kw and "options" not in kw for kw in range_calls)

    async def test_sibling_chunks_cancelled_and_drained_on_failure(
        self, store, tmp_path
    ) -> None:
        # gather() does not cancel siblings on first failure; the except path
        # must cancel + drain them BEFORE closing the fd (BLDX-1523 orphan fix).

        await _put("res/q.bin", self.CONTENT, store, normalize=False)
        out = tmp_path / "q.bin"
        real_get = __import__("obstore").get_async
        hang_started = asyncio.Event()
        sibling_cancelled = asyncio.Event()

        async def hanging_or_failing_get(st, key, **kw):
            rng = (kw.get("options") or {}).get("range")
            if rng and rng[0] == 0:
                hang_started.set()
                try:
                    await asyncio.sleep(60)
                except asyncio.CancelledError:
                    sibling_cancelled.set()
                    raise
            if rng and rng[0] == 8:
                await hang_started.wait()  # sibling is definitely in flight
                raise RuntimeError("boom")
            return await real_get(st, key, **kw)

        with (
            patch(
                "application_sdk.storage.ops.obstore.get_async",
                new=hanging_or_failing_get,
            ),
            pytest.raises(StorageError),
        ):
            await download_file_chunked(
                "res/q.bin",
                out,
                store,
                chunk_size_bytes=8,
                max_concurrent_chunks=2,
                normalize=False,
            )
        # The hung sibling was cancelled (and drained) rather than orphaned.
        assert sibling_cancelled.is_set()

    async def test_cancellation_drains_siblings_and_closes_fd(
        self, store, tmp_path
    ) -> None:
        # CancelledError is a BaseException: Temporal activity cancellation
        # must get the same sibling-drain + fd close as a chunk failure —
        # otherwise a long-lived worker leaks an fd (and an orphaned writer)
        # per cancelled download.

        await _put("res/s.bin", self.CONTENT, store, normalize=False)
        out = tmp_path / "s.bin"
        real_get = __import__("obstore").get_async
        real_open, real_close = os.open, os.close
        hang_started = asyncio.Event()
        sibling_cancelled = asyncio.Event()
        opened_fds: list[int] = []
        closed_fds: list[int] = []

        def recording_open(p, *a, **kw):
            fd = real_open(p, *a, **kw)
            if str(p) == str(_part_path(out)):
                opened_fds.append(fd)
            return fd

        def recording_close(fd):
            closed_fds.append(fd)
            real_close(fd)

        async def hanging_get(st, key, **kw):
            rng = (kw.get("options") or {}).get("range")
            if rng and rng[0] == 0:
                hang_started.set()
                try:
                    await asyncio.sleep(60)
                except asyncio.CancelledError:
                    sibling_cancelled.set()
                    raise
            return await real_get(st, key, **kw)

        with (
            patch("application_sdk.storage.ops.obstore.get_async", new=hanging_get),
            # The part file's fd is opened and closed in ``storage.chunked``.
            private_stdlib("application_sdk.storage.chunked", "os") as local_os,
            patch.object(local_os, "open", new=recording_open),
            patch.object(local_os, "close", new=recording_close),
        ):
            task = asyncio.create_task(
                download_file_chunked(
                    "res/s.bin",
                    out,
                    store,
                    chunk_size_bytes=8,
                    max_concurrent_chunks=2,
                    normalize=False,
                )
            )
            await hang_started.wait()
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task

        assert sibling_cancelled.is_set()
        assert opened_fds and all(fd in closed_fds for fd in opened_fds)
        assert _part_path(out).exists()
        assert not out.exists()

    async def test_50gb_equivalent_chunk_count_mechanics(self, store, tmp_path) -> None:
        # 50 GiB at the production 16 MiB chunk size is 3200 chunks. Validate
        # the mechanics AT that chunk count — checkpoint growth, semaphore
        # fan-out, interrupt + resume-only-missing — without moving 50 GiB,
        # by shrinking the chunk to 8 bytes.
        n_chunks = 3200
        chunk = 8
        content = os.urandom(n_chunks * chunk - 3)  # ragged final chunk
        await _put("res/big50.bin", content, store, normalize=False)
        out = tmp_path / "big50.bin"
        real_get = __import__("obstore").get_async

        calls = {"n": 0}
        fail_after = 2000  # die at ~60% like a mid-transfer egress collapse

        async def dying_get(st, key, **kw):
            calls["n"] += 1
            if calls["n"] > fail_after:
                raise RuntimeError("simulated egress death")
            return await real_get(st, key, **kw)

        with (
            patch("application_sdk.storage.ops.obstore.get_async", new=dying_get),
            pytest.raises(StorageError),
        ):
            await download_file_chunked(
                "res/big50.bin",
                out,
                store,
                chunk_size_bytes=chunk,
                max_concurrent_chunks=16,
                normalize=False,
            )

        state = orjson.loads(self._state_path(out).read_bytes())
        done_before = len(state["done"])
        assert 0 < done_before <= fail_after

        fetched: list[int] = []

        async def counting_get(st, key, **kw):
            if key.endswith(".sha256"):  # the integrity sidecar read, not a range GET
                return await real_get(st, key, **kw)
            fetched.append(1)
            return await real_get(st, key, **kw)

        with patch("application_sdk.storage.ops.obstore.get_async", new=counting_get):
            digest = await download_file_chunked(
                "res/big50.bin",
                out,
                store,
                chunk_size_bytes=chunk,
                max_concurrent_chunks=16,
                compute_hash=True,
                normalize=False,
            )

        # The retry fetched ONLY the ranges the checkpoint didn't cover.
        assert len(fetched) == n_chunks - done_before
        assert out.read_bytes() == content
        assert digest == hashlib.sha256(content).hexdigest()
        assert not self._state_path(out).exists()


class TestTransferMetrics:
    """Transfers emit metrics via the SDK metrics rail (BLDX-1513)."""

    async def test_download_success_records_throughput_and_bytes(
        self, store, tmp_path
    ) -> None:
        await _put("m/data.bin", b"x" * 4096, store, normalize=False)
        mock_metrics = MagicMock()
        with patch(
            "application_sdk.observability.metrics_adaptor.get_metrics",
            return_value=mock_metrics,
        ):
            await download_file(
                "m/data.bin", tmp_path / "out.bin", store, normalize=False
            )
        names = {c.kwargs["name"] for c in mock_metrics.record_metric.call_args_list}
        assert "storage_transfer_total" in names
        assert "storage_transfer_bytes" in names
        assert "storage_transfer_duration_ms" in names
        # outcome=success on the total counter
        total = next(
            c
            for c in mock_metrics.record_metric.call_args_list
            if c.kwargs["name"] == "storage_transfer_total"
        )
        assert total.kwargs["labels"]["outcome"] == "success"
        assert total.kwargs["labels"]["storage_op"] == "download"

    async def test_failure_records_error_family(self, tmp_path) -> None:
        mock_metrics = MagicMock()
        with (
            patch(
                "application_sdk.observability.metrics_adaptor.get_metrics",
                return_value=mock_metrics,
            ),
            patch(
                "application_sdk.storage.ops.obstore.get_async",
                new=AsyncMock(side_effect=RuntimeError("permission denied")),
            ),
            pytest.raises(StorageError),
        ):
            await download_file("k", tmp_path / "o.bin", MagicMock(), normalize=False)
        total = next(
            c
            for c in mock_metrics.record_metric.call_args_list
            if c.kwargs["name"] == "storage_transfer_total"
        )
        assert total.kwargs["labels"]["outcome"] == "failure"
        assert total.kwargs["labels"]["error_family"] == "other"

    async def test_metric_backend_failure_does_not_break_transfer(
        self, store, tmp_path
    ) -> None:
        await _put("m/ok.bin", b"payload", store, normalize=False)
        with patch(
            "application_sdk.observability.metrics_adaptor.get_metrics",
            side_effect=RuntimeError("metrics backend down"),
        ):
            # Transfer must still succeed despite the metrics backend blowing up.
            out = tmp_path / "ok.bin"
            await download_file("m/ok.bin", out, store, normalize=False)
        assert out.read_bytes() == b"payload"

    async def test_chunked_download_emits_terminal_metric(
        self, store, tmp_path
    ) -> None:
        content = b"c" * 50
        await _put("m/chunked.bin", content, store, normalize=False)
        mock_metrics = MagicMock()
        with patch(
            "application_sdk.observability.metrics_adaptor.get_metrics",
            return_value=mock_metrics,
        ):
            # chunk_size=8 forces the range-GET path (not the small-file delegate).
            await download_file_chunked(
                "m/chunked.bin",
                tmp_path / "c.bin",
                store,
                chunk_size_bytes=8,
                compute_hash=False,
                normalize=False,
                file_size=len(content),
            )
        names = {c.kwargs["name"] for c in mock_metrics.record_metric.call_args_list}
        assert "storage_transfer_total" in names


class TestTransferProgressHeartbeat:
    def test_emits_info_with_structured_fields(self) -> None:
        from application_sdk.storage._telemetry import _log_transfer_progress

        with patch("application_sdk.storage._telemetry.logger") as mock_logger:
            _log_transfer_progress(
                "download",
                "big/f.bin",
                bytes_so_far=50 * 1024 * 1024,
                elapsed_ms=50_000.0,
                total_bytes=100 * 1024 * 1024,
            )
        mock_logger.log.assert_called_once()
        args, kwargs = mock_logger.log.call_args
        # Logged at INFO with an "in_progress" human message carrying the percentage.
        assert args[0] == 20  # logging.INFO
        assert "in_progress" in args[1]
        assert "50%" in args[1]
        # Structured fields promote to OTLP attributes (all in _KNOWN_EXTRA_KEYS).
        # Passed as stdlib ``extra``, which both loggers take: the SDK logger
        # spreads it into the bound fields, a stdlib one (the API host) sets
        # them on the record.
        extra = kwargs["extra"]
        assert extra["storage_op"] == "download"
        assert extra["outcome"] == "in_progress"
        assert extra["size_bytes"] == 50 * 1024 * 1024
        assert extra["throughput_mibps"] == pytest.approx(1.0, rel=0.05)

    def test_no_total_omits_percentage(self) -> None:
        from application_sdk.storage._telemetry import _log_transfer_progress

        with patch("application_sdk.storage._telemetry.logger") as mock_logger:
            _log_transfer_progress("upload", "k", bytes_so_far=10, elapsed_ms=1000.0)
        args, _ = mock_logger.log.call_args
        assert "%" not in args[1]

    async def test_heartbeat_fires_during_chunked_download(
        self, store, tmp_path
    ) -> None:
        content = bytes(range(38))
        await _put("hb/f.bin", content, store, normalize=False)
        out = tmp_path / "f.bin"
        # Drive the module's clock seam, not wall time: in-memory chunks can
        # all land inside one coarse OS tick (~15.6ms on Windows), a zero delta
        # that never crosses the interval. Each read advances 1s, past the 0.5s
        # interval, so every chunk fires. Patching the seam rather than
        # time.monotonic leaves asyncio's loop clock alone.
        clock = itertools.count()
        with (
            patch(
                "application_sdk.constants.STORAGE_PROGRESS_LOG_INTERVAL_SECONDS",
                0.5,
            ),
            patch(
                "application_sdk.storage.chunked._monotonic",
                lambda: float(next(clock)),
            ),
            patch("application_sdk.storage.chunked._log_transfer_progress") as mock_hb,
        ):
            await download_file_chunked(
                "hb/f.bin",
                out,
                store,
                chunk_size_bytes=8,
                max_concurrent_chunks=1,
                normalize=False,
            )
        # One heartbeat per 8-byte chunk of the 38-byte object, in order.
        assert [c.kwargs["bytes_so_far"] for c in mock_hb.call_args_list] == [
            8,
            16,
            24,
            32,
            38,
        ]

    async def test_heartbeat_interval_zero_disables(self, store, tmp_path) -> None:
        content = bytes(range(38))
        await _put("hb/g.bin", content, store, normalize=False)
        out = tmp_path / "g.bin"
        with (
            patch("application_sdk.constants.STORAGE_PROGRESS_LOG_INTERVAL_SECONDS", 0),
            patch("application_sdk.storage.chunked._log_transfer_progress") as mock_hb,
        ):
            await download_file_chunked(
                "hb/g.bin",
                out,
                store,
                chunk_size_bytes=8,
                max_concurrent_chunks=1,
                normalize=False,
            )
        assert not mock_hb.called


class TestDownloadPrefixChunking:
    async def test_prefix_download_does_not_head_per_file(
        self, store, tmp_path
    ) -> None:
        # Sizes come from the listing, so a prefix download must never issue a
        # per-file HEAD (BLDX-1513).
        await _put("pre/a.txt", b"aaa", store, normalize=False)
        await _put("pre/b.txt", b"bbbb", store, normalize=False)

        with patch(
            "application_sdk.storage.ops.obstore.head_async",
            new=AsyncMock(
                side_effect=AssertionError("prefix download must not HEAD per file")
            ),
        ):
            dests = await download_prefix("pre/", tmp_path, store, normalize=False)

        got = {Path(d).read_bytes() for d in dests}
        assert got == {b"aaa", b"bbbb"}

    async def test_prefix_download_threads_size_and_etag_from_listing(
        self, store, tmp_path
    ) -> None:
        # The listing's per-object size AND etag must reach download_file_chunked
        # so large files chunk without a HEAD and range GETs stay version-pinned.
        await _put("pre2/a.bin", b"aaa", store, normalize=False)

        import application_sdk.storage.batch as batch_mod

        real = batch_mod.download_file_chunked
        calls: list[dict] = []

        async def spying(key, dest, st=None, **kw):
            calls.append({"key": key, **kw})
            return await real(key, dest, st, **kw)

        with patch("application_sdk.storage.batch.download_file_chunked", new=spying):
            await download_prefix("pre2/", tmp_path, store, normalize=False)

        assert len(calls) == 1
        assert calls[0]["file_size"] == 3
        assert calls[0]["etag"]  # etag from the listing, not a per-file HEAD


# ---------------------------------------------------------------------------
# download_file_chunked (BLDX-1155: new public function)
# ---------------------------------------------------------------------------


class TestDownloadFileChunked:
    async def test_small_file_falls_through_to_download_file(
        self, store, tmp_path
    ) -> None:
        """File <= chunk_size_bytes delegates to the single-stream download_file."""
        content = b"small"
        await _put("chunked/small.bin", content, store, normalize=False)
        dest = tmp_path / "out.bin"

        import application_sdk.storage.ops as ops_mod

        with patch.object(
            ops_mod, "download_file", wraps=ops_mod.download_file
        ) as mock_dl:
            result = await download_file_chunked(
                "chunked/small.bin",
                dest,
                store,
                chunk_size_bytes=1024,
                compute_hash=True,
                normalize=False,
            )

        mock_dl.assert_awaited_once()
        assert dest.read_bytes() == content
        assert result is not None
        assert len(result) == 64

    async def test_multi_chunk_produces_correct_content(self, store, tmp_path) -> None:
        """File split into multiple chunks is reassembled byte-for-byte correctly."""
        import hashlib

        content = b"ABCDEFGHIJ"  # 10 bytes → 4 chunks at chunk_size=3 (3,3,3,1)
        await _put("chunked/multi.bin", content, store, normalize=False)
        dest = tmp_path / "out.bin"

        sha = await download_file_chunked(
            "chunked/multi.bin",
            dest,
            store,
            chunk_size_bytes=3,
            max_concurrent_chunks=2,
            compute_hash=True,
            normalize=False,
        )

        assert dest.read_bytes() == content
        assert sha == hashlib.sha256(content).hexdigest()

    async def test_not_found_raises_storage_not_found_error(
        self, store, tmp_path
    ) -> None:
        with pytest.raises(StorageNotFoundError):
            await download_file_chunked(
                "no/such/key.bin",
                tmp_path / "out.bin",
                store,
                normalize=False,
            )

    async def test_compute_hash_false_returns_none(self, store, tmp_path) -> None:
        content = b"no hash needed"
        await _put("chunked/nohash.bin", content, store, normalize=False)
        dest = tmp_path / "out.bin"

        result = await download_file_chunked(
            "chunked/nohash.bin",
            dest,
            store,
            chunk_size_bytes=3,
            compute_hash=False,
            normalize=False,
        )

        assert result is None
        assert dest.read_bytes() == content

    async def test_compute_hash_true_returns_sha256(self, store, tmp_path) -> None:
        import hashlib

        content = b"hash me chunked"
        await _put("chunked/hash.bin", content, store, normalize=False)
        dest = tmp_path / "out.bin"

        result = await download_file_chunked(
            "chunked/hash.bin",
            dest,
            store,
            chunk_size_bytes=3,
            compute_hash=True,
            normalize=False,
        )

        assert result == hashlib.sha256(content).hexdigest()

    async def test_partial_file_cleaned_up_on_error(self, store, tmp_path) -> None:
        """With resume disabled, a chunk failure deletes the partial output file.

        (With resume enabled — the default since BLDX-1523 — the partial file
        and its checkpoint sidecar are intentionally KEPT; see
        TestResumableChunkedDownload for that contract.) Chunk fetches are
        version-pinned via ``get_async`` when the store provides an etag, so
        the failure is injected there.
        """
        content = b"ABCDEFGHIJ"
        await _put("chunked/boom.bin", content, store, normalize=False)
        dest = tmp_path / "out.bin"

        real_get = __import__("obstore").get_async
        call_count = 0

        async def flaky_get(st, key, **kw):
            nonlocal call_count
            call_count += 1
            if call_count == 2:
                raise RuntimeError("transient chunk failure")
            return await real_get(st, key, **kw)

        with (
            patch("application_sdk.storage.ops.obstore.get_async", new=flaky_get),
            pytest.raises((StorageError, RuntimeError)),
        ):
            await download_file_chunked(
                "chunked/boom.bin",
                dest,
                store,
                chunk_size_bytes=3,
                normalize=False,
                resume=False,
            )

        assert not dest.exists(), "partial file must be cleaned up after chunk failure"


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


# Azure container-not-found detection
# ---------------------------------------------------------------------------


class TestIsAzureContainerNotFound:
    """_is_azure_container_not_found must recognise container-absent errors."""

    def test_container_not_found_code(self) -> None:
        from application_sdk.storage._ops_errors import _is_azure_container_not_found

        assert (
            _is_azure_container_not_found(
                RuntimeError(
                    "AzureError: ContainerNotFound — "
                    "The specified container does not exist."
                )
            )
            is True
        )

    def test_prose_message(self) -> None:
        from application_sdk.storage._ops_errors import _is_azure_container_not_found

        assert (
            _is_azure_container_not_found(
                RuntimeError("The specified container does not exist.")
            )
            is True
        )

    def test_unrelated_error_returns_false(self) -> None:
        from application_sdk.storage._ops_errors import _is_azure_container_not_found

        assert _is_azure_container_not_found(RuntimeError("BlobNotFound")) is False
        assert _is_azure_container_not_found(RuntimeError("permission denied")) is False
        assert _is_azure_container_not_found(FileNotFoundError("key")) is False

    async def test_put_raises_storage_config_error_on_container_not_found(
        self, tmp_path
    ) -> None:
        """_put must re-raise as StorageConfigError for Azure container-absent."""
        from application_sdk.storage.errors import StorageConfigError
        from application_sdk.storage.factory import create_memory_store

        azure_err = RuntimeError(
            "AzureError: ContainerNotFound — The specified container does not exist."
        )
        store = create_memory_store()
        with patch("obstore.put_async", AsyncMock(side_effect=azure_err)):
            with pytest.raises(StorageConfigError, match="pre-create the container"):
                await _put("key/data.json", b"{}", store=store)

    async def test_upload_file_raises_storage_config_error_on_container_not_found(
        self, tmp_path
    ) -> None:
        """upload_file must re-raise as StorageConfigError for Azure container-absent."""
        from application_sdk.storage.errors import StorageConfigError
        from application_sdk.storage.factory import create_memory_store
        from application_sdk.storage.ops import upload_file

        src = tmp_path / "data.json"
        src.write_bytes(b"{}")
        azure_err = RuntimeError(
            "AzureError: ContainerNotFound — The specified container does not exist."
        )
        store = create_memory_store()
        with (
            patch(
                "application_sdk.storage.ops.obstore.open_writer_async",
                side_effect=azure_err,
            ),
            pytest.raises(StorageConfigError, match="pre-create the container"),
        ):
            await upload_file("key/data.json", src, store=store)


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


class TestUploadFileRelocationClassification:
    """A mid-run bucket relocation must surface typed, not as a generic StorageError.

    Defence in depth for the preflight storage probe: a relocation that starts
    *after* the gate passed still hits the upload path, and the failure must
    carry the platform-attributed relocation code and remediation hint instead
    of the generic DEPENDENCY_UNAVAILABLE_STORAGE.
    """

    _RELOCATION_MESSAGE = (
        "Generic GCS error: Server returned non-2xx status code: 400 Bad "
        "Request: <Error><Code>PreconditionFailed</Code><Message>Invalid "
        "precondition during a custom dual-region, or multi-region bucket "
        "relocation.</Message></Error>"
    )

    async def test_relocation_raises_typed_error(self, store, tmp_path) -> None:
        from unittest import mock

        from application_sdk.storage.errors import StorageBucketRelocationError

        f = tmp_path / "column.json"
        f.write_bytes(b"{}")
        with mock.patch(
            "application_sdk.storage.ops.obstore.open_writer_async",
            side_effect=Exception(self._RELOCATION_MESSAGE),
        ):
            with pytest.raises(StorageBucketRelocationError) as excinfo:
                await upload_file("test/column.json", f, store)
        err = excinfo.value
        assert err.code == "DEPENDENCY_UNAVAILABLE_STORAGE_RELOCATION"
        assert err.suggested_action and "relocation" in err.suggested_action
        assert err.key == "test/column.json"
        # The human-readable log line must carry the dedicated AAF code too —
        # dashboards keyed on AAF-STR-* must be able to tell a relocation from
        # the generic AAF-STR-004 the original incident was chased under.
        assert "[AAF-STR-008]" in str(err)

    async def test_ordinary_failure_still_generic(self, store, tmp_path) -> None:
        from unittest import mock

        from application_sdk.storage.errors import StorageError

        f = tmp_path / "column.json"
        f.write_bytes(b"{}")
        with mock.patch(
            "application_sdk.storage.ops.obstore.open_writer_async",
            side_effect=Exception("connection reset by peer"),
        ):
            with pytest.raises(StorageError) as excinfo:
                await upload_file("test/column.json", f, store)
        assert excinfo.value.code == "DEPENDENCY_UNAVAILABLE_STORAGE"


class TestUploadFileGatewayAuthClassification:
    """A blobstorage-gateway 401 must not read as a rejected credential.

    Atlan's ``/api/blobstorage`` proxy verifies SigV4 by looking the signing
    key's secret up in Keycloak per request, and maps every failure of that
    lookup — its own 30s timeout included — onto
    ``401 {"code": 1005, "error": "Invalid Client"}``. The credential is a
    static Keycloak client id/secret the SDR preflight already exercised at
    startup, so a 1005 mid-run is the gateway being unavailable. Surfacing it
    as "lacked valid authentication credentials" sends an operator to rotate
    working credentials. (FND-2076)
    """

    # Verbatim from a prior production failure, minus the tenant host. The
    # 30.19s is the plugin's own ``context.WithTimeout(30*time.Second)`` on the
    # Keycloak call expiring — the tell that separates this from a genuinely
    # bad key.
    _GATEWAY_401 = (
        "Error performing PUT https://tenant.example.com/api/blobstorage/"
        "atlan-bucket/artifacts/apps/example/workflows/run-extract/raw/"
        "folders/0.json in 30.191040891s - Server returned non-2xx status "
        'code: 401 Unauthorized: {"code":1005,"error":"Invalid Client",'
        '"message":"Client authentication failed"}'
    )

    async def test_gateway_401_raises_typed_error(self, store, tmp_path) -> None:
        from unittest import mock

        from application_sdk.storage.errors import StorageGatewayAuthUnavailableError

        f = tmp_path / "column.json"
        f.write_bytes(b"{}")
        with mock.patch(
            "application_sdk.storage.ops.obstore.open_writer_async",
            side_effect=Exception(self._GATEWAY_401),
        ):
            with pytest.raises(StorageGatewayAuthUnavailableError) as excinfo:
                await upload_file("test/column.json", f, store)
        err = excinfo.value
        assert err.code == "DEPENDENCY_UNAVAILABLE_STORAGE_GATEWAY_AUTH"
        assert "[AAF-STR-010]" in str(err)
        assert err.http_status == 401
        assert err.provider_code == "1005"
        # The remediation is the whole point of the leaf: an operator must be
        # told *not* to touch credentials that are working.
        assert err.suggested_action and "Do not rotate" in err.suggested_action

    async def test_gateway_401_is_still_retryable(self, store, tmp_path) -> None:
        """Classification must not turn a transient into a terminal failure."""
        from unittest import mock

        from application_sdk.storage.errors import StorageError

        f = tmp_path / "column.json"
        f.write_bytes(b"{}")
        with mock.patch(
            "application_sdk.storage.ops.obstore.open_writer_async",
            side_effect=Exception(self._GATEWAY_401),
        ):
            with pytest.raises(StorageError) as excinfo:
                await upload_file("test/column.json", f, store)
        assert excinfo.value.effective_retryable is True

    async def test_ordinary_401_stays_generic(self, store, tmp_path) -> None:
        """Only the gateway's own code routes here — a bare 401 must not.

        The store-side 401s this leaf must never swallow are the ones where the
        credential really is wrong. They carry no ``1005``, so they fall
        through to the generic StorageError exactly as before.
        """
        from unittest import mock

        from application_sdk.storage.errors import (
            StorageError,
            StorageGatewayAuthUnavailableError,
        )

        f = tmp_path / "column.json"
        f.write_bytes(b"{}")
        with mock.patch(
            "application_sdk.storage.ops.obstore.open_writer_async",
            side_effect=Exception(
                "Error performing PUT https://s3.example.com/b/k in 0.2s - "
                "Server returned non-2xx status code: 401 Unauthorized: "
                "<Error><Code>InvalidAccessKeyId</Code></Error>"
            ),
        ):
            with pytest.raises(StorageError) as excinfo:
                await upload_file("test/column.json", f, store)
        assert not isinstance(excinfo.value, StorageGatewayAuthUnavailableError)
        assert excinfo.value.code == "DEPENDENCY_UNAVAILABLE_STORAGE"

    async def test_gateway_code_on_a_non_401_stays_generic(
        self, store, tmp_path
    ) -> None:
        """Both halves of the pair are load-bearing, not just the code."""
        from unittest import mock

        from application_sdk.storage.errors import (
            StorageError,
            StorageGatewayAuthUnavailableError,
        )

        f = tmp_path / "column.json"
        f.write_bytes(b"{}")
        with mock.patch(
            "application_sdk.storage.ops.obstore.open_writer_async",
            side_effect=Exception(
                "Error performing PUT https://tenant.example.com/api/"
                "blobstorage/b/k in 0.2s - Server returned non-2xx status "
                'code: 500 Internal Server Error: {"code":1005}'
            ),
        ):
            with pytest.raises(StorageError) as excinfo:
                await upload_file("test/column.json", f, store)
        assert not isinstance(excinfo.value, StorageGatewayAuthUnavailableError)

    @pytest.mark.parametrize(
        ("op", "obstore_fn", "call"),
        [
            ("exists", "head_async", lambda s: exists("test/k.json", s)),
            ("get_file_meta", "head_async", lambda s: get_file_meta("test/k.json", s)),
            ("_get_bytes", "get_async", lambda s: _get_bytes("test/k.json", s)),
            ("delete", "delete_async", lambda s: delete("test/k.json", s)),
            (
                "download_file",
                "get_async",
                lambda s: download_file("test/k.json", "/tmp/unused-k.json", s),
            ),
            ("list_keys", "list", lambda s: list_keys("test/", s)),
        ],
    )
    async def test_every_read_path_classifies_the_gateway_401(
        self, store, op, obstore_fn, call
    ) -> None:
        """Not just the write paths.

        `verify_refs` HEADs through `exists()`, and the third and final attempt
        of the run that motivated this leaf died on exactly that HEAD. A leaf
        wired only into `upload_file`/`put` would have let the op the run
        actually failed on keep reporting a rejected credential. Each of these
        previously raised a bare `StorageError` built in place, bypassing
        `_storage_error_for` entirely — and with it the http_status /
        provider_code / target evidence every other failure carries.
        """
        from unittest import mock

        from application_sdk.storage.errors import StorageGatewayAuthUnavailableError

        # One patch covers `batch` too: both modules reference the same
        # `obstore` module object, so patching the attribute there patches it
        # for every importer.
        with mock.patch(
            f"application_sdk.storage.ops.obstore.{obstore_fn}",
            side_effect=Exception(self._GATEWAY_401),
        ):
            with pytest.raises(StorageGatewayAuthUnavailableError) as excinfo:
                await call(store)
        assert excinfo.value.http_status == 401
        assert excinfo.value.provider_code == "1005"
        assert excinfo.value.suggested_action

    @pytest.mark.parametrize(
        ("obstore_fn", "call", "expected"),
        [
            ("head_async", lambda s: exists("test/k.json", s), False),
            ("head_async", lambda s: get_file_meta("test/k.json", s), None),
            ("get_async", lambda s: _get_bytes("test/k.json", s), None),
            ("delete_async", lambda s: delete("test/k.json", s), False),
        ],
    )
    async def test_not_found_contracts_are_unchanged(
        self, store, obstore_fn, call, expected
    ) -> None:
        """Routing through the classifier must not swallow the None/False API.

        These four document "missing key" as a return value, not an exception.
        The classifier sits *after* that short-circuit, so it must stay
        unreachable for a 404.
        """
        from unittest import mock

        with mock.patch(
            f"application_sdk.storage.ops.obstore.{obstore_fn}",
            side_effect=FileNotFoundError("Object at location test/k.json not found"),
        ):
            assert await call(store) is expected


# ---------------------------------------------------------------------------
# HEAD-miss confirmation (FND-4896)
# ---------------------------------------------------------------------------

_GATEWAY_LIST_404 = (
    "Server returned non-2xx status code: 404 Not Found: "
    '{"message":"no Route matched with those values"}'
)


def _bodiless_head_404(missed: set[str] | None = None):
    """Make HEAD answer a bodiless 404 — the shape a gateway without routes
    gives — for *missed* keys (every key when ``None``), and hit the store
    for the rest."""
    real_head = obstore.head_async

    async def head(st, key):
        if missed is None or key in missed:
            raise FileNotFoundError(f"Object at location {key} not found")
        return await real_head(st, key)

    return patch("application_sdk.storage.ops.obstore.head_async", side_effect=head)


class TestConfirmedHeadMiss:
    async def test_bodiless_head_miss_on_a_present_object_is_overruled_by_listing(
        self, store
    ) -> None:
        await _put("a/b/data.json", b"0123456789", store, normalize=False)

        with _bodiless_head_404():
            # The plain lookups report the existing object absent ...
            assert await get_file_meta("a/b/data.json", store, normalize=False) is None
            assert await exists("a/b/data.json", store, normalize=False) is False
            # ... the confirmed ones do not, and carry the listed size.
            meta = await _get_file_meta_confirmed(
                "a/b/data.json", store, normalize=False
            )
            assert await _exists_confirmed("a/b/data.json", store, normalize=False)

        assert meta is not None
        assert meta[0] == 10

    async def test_real_miss_stays_a_miss(self, store) -> None:
        await _put("a/b/other.json", b"{}", store, normalize=False)
        await _put("a/b/data.json.sha256", b"{}", store, normalize=False)

        # A sibling, and the key's own sidecar, cannot stand in for the key.
        assert (
            await _get_file_meta_confirmed("a/b/data.json", store, normalize=False)
            is None
        )
        assert not await _exists_confirmed("a/b/data.json", store, normalize=False)

    async def test_zero_byte_key_with_children_is_not_filtered_as_a_marker(
        self, store
    ) -> None:
        """A real zero-byte ``dir`` beside ``dir/child`` looks like a folder
        marker; the marker filter HEADs it (and the gateway 404s that too), so
        the confirming listing must not filter it out."""
        await _put("a/dir", b"", store, normalize=False)
        await _put("a/dir/child.json", b"{}", store, normalize=False)

        with _bodiless_head_404():
            meta = await _get_file_meta_confirmed("a/dir", store, normalize=False)

        assert meta is not None
        assert meta[0] == 0

    async def test_root_level_key_is_confirmed_under_the_bucket_root(
        self, store
    ) -> None:
        await _put("leaf.json", b"{}", store, normalize=False)

        with _bodiless_head_404():
            assert await _exists_confirmed("leaf.json", store, normalize=False)

    async def test_normalize_applies_to_the_key_before_the_lookup(self, store) -> None:
        key = normalize_key("a/data.json")
        await _put(key, b"{}", store, normalize=False)

        with _bodiless_head_404():
            assert await _exists_confirmed("a/data.json", store)

    async def test_head_hit_does_not_list(self, store) -> None:
        await _put("a/data.json", b"{}", store, normalize=False)

        with patch(
            "application_sdk.storage.ops.obstore.list",
            side_effect=AssertionError("listed on a hit"),
        ):
            assert await _exists_confirmed("a/data.json", store, normalize=False)

    async def test_shared_listing_cache_lists_each_parent_once(self, store) -> None:
        keys = [f"a/b/chunk-{i}.json" for i in range(5)]
        for key in keys:
            await _put(key, b"{}", store, normalize=False)
        cache: dict[str, dict[str, tuple[int, str | None]]] = {}
        real_list = obstore.list

        with (
            _bodiless_head_404(),
            patch(
                "application_sdk.storage.ops.obstore.list", side_effect=real_list
            ) as listing,
        ):
            for key in keys:
                assert await _exists_confirmed(
                    key, store, normalize=False, listing_cache=cache
                )

        assert listing.call_count == 1
        assert set(cache) == {"a/b/"}

    async def test_failed_listing_raises_retryable_error_not_absent(
        self, store
    ) -> None:
        from application_sdk.storage.errors import StorageGatewayNoRouteError

        async def listing(_store, *, prefix):
            raise RuntimeError(_GATEWAY_LIST_404)
            yield []  # Make the stand-in an async listing stream.

        with (
            _bodiless_head_404(),
            patch("application_sdk.storage.ops.obstore.list", side_effect=listing),
            patch.object(_ops_seam, "_retry_sleep", AsyncMock()),
            pytest.raises(StorageGatewayNoRouteError) as exc,
        ):
            await _get_file_meta_confirmed("a/data.json", store, normalize=False)

        assert exc.value.effective_retryable is True

    async def test_upload_readback_survives_a_bodiless_head_miss(
        self, store, tmp_path
    ) -> None:
        """The upload landed; a gateway's bodiless HEAD 404 on the readback
        must not report it absent and fail the upload."""
        f = tmp_path / "x.json"
        f.write_bytes(b"0123456789")

        with _bodiless_head_404({"up/x.json"}):
            digest = await upload_file("up/x.json", f, store, normalize=False)

        assert digest == hashlib.sha256(b"0123456789").hexdigest()
