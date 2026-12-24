"""Atomic-publish behaviour of the download paths (CONNECT-1126).

Reproductions written red-first against the in-place ``O_TRUNC`` writes, plus
the failure-path guarantees the fix added: a 412/404 discard must not delete a
published destination, and a cancelled download must not strand its staging
file.
"""

from __future__ import annotations

import asyncio
import errno
import inspect
import os
from pathlib import Path
from typing import ClassVar
from unittest.mock import AsyncMock, MagicMock, patch

import obstore
import pytest

from application_sdk.common._listing import PARTIAL_DIRNAME
from application_sdk.errors import DiskFullError
from application_sdk.errors._legacy_codes import STORAGE_DISK_FULL, legacy_code_for
from application_sdk.storage import chunked as chunked_module
from application_sdk.storage._concurrency import _run_bounded
from application_sdk.storage.batch import download_prefix
from application_sdk.storage.chunked import (
    _TRANSFER_LOCKS,
    _discard_transfer_state,
    _part_path,
    _transfer_state_path,
)
from application_sdk.storage.errors import StorageDiskFullError, StorageError
from application_sdk.storage.factory import create_memory_store
from application_sdk.storage.ops import _put, download_file, download_file_chunked
from application_sdk.storage.reference import _materialize_lock
from tests.unit.private_stdlib import private_stdlib


class TestDownloadAtomicPublish:
    """Downloads must publish atomically at the destination (CONNECT-1126).

    A ``FileReference.local_path`` is a deterministic function of
    (run, stage, entity), so concurrent activities of one run share the
    destination by construction. A reader — or a second downloader — must
    never observe a partial file at that path: at any instant the path holds
    either the previous complete content, the new complete content, or
    nothing.
    """

    async def test_download_never_exposes_partial_file(self, tmp_path) -> None:
        old = b'{"row": "old"}\n' * 4
        new = b'{"row": "new"}\n' * 4
        path = tmp_path / "records.json"
        path.write_bytes(old)

        wrote_first = asyncio.Event()
        may_finish = asyncio.Event()
        result = MagicMock()
        result.meta = {"size": len(new)}

        async def gen(min_chunk_size=None):
            yield new[: len(new) // 2]
            wrote_first.set()
            await may_finish.wait()
            yield new[len(new) // 2 :]

        result.stream = gen
        with patch(
            "application_sdk.storage.ops.obstore.get_async",
            new=AsyncMock(return_value=result),
        ):
            task = asyncio.create_task(
                download_file("k", path, MagicMock(), normalize=False, verify=False)
            )
            await wrote_first.wait()
            observed = path.read_bytes()
            may_finish.set()
            await task

        assert observed == old, f"reader-visible partial download: {observed!r}"
        assert path.read_bytes() == new

    async def test_interleaved_downloads_never_expose_nul_hole(self, tmp_path) -> None:
        """The production incident signature: download B opens (and, in-place,
        truncates) the destination while download A still holds a file offset
        past the truncation point. A's next write then leaves a zero-filled
        hole at the start of the file, and a JSONL reader fails at
        line 1 column 1 (char 0). Both downloads report success and A's
        streamed digest matches the object, so verification never fires.

        Chunks must exceed the 8 KiB ``io.BufferedWriter`` buffer so each
        write reaches the fd immediately, as production's 10 MiB chunks do.
        """
        content = b'{"row": 1}\n' * 2000
        half = len(content) // 2
        path = tmp_path / "records.json"

        a_wrote_first = asyncio.Event()
        a_may_finish = asyncio.Event()
        b_opened = asyncio.Event()
        b_may_write = asyncio.Event()

        def _result(gen):
            r = MagicMock()
            r.meta = {"size": len(content)}
            r.stream = gen
            return r

        async def gen_a(min_chunk_size=None):
            yield content[:half]
            a_wrote_first.set()
            await a_may_finish.wait()
            yield content[half:]

        async def gen_b(min_chunk_size=None):
            b_opened.set()
            await b_may_write.wait()
            yield content

        with patch(
            "application_sdk.storage.ops.obstore.get_async",
            new=AsyncMock(side_effect=[_result(gen_a), _result(gen_b)]),
        ):
            task_a = asyncio.create_task(
                download_file("k", path, MagicMock(), normalize=False, verify=False)
            )
            await a_wrote_first.wait()
            task_b = asyncio.create_task(
                download_file("k", path, MagicMock(), normalize=False, verify=False)
            )
            await b_opened.wait()
            a_may_finish.set()
            await task_a
            observed = path.read_bytes()
            b_may_write.set()
            await task_b

        assert observed == content, (
            f"reader-visible corruption after download A completed: {observed!r}"
        )
        assert path.read_bytes() == content

    async def test_chunked_download_never_exposes_preallocated_file(
        self, store, tmp_path
    ) -> None:
        content = bytes(range(20))
        await _put("atomic/c.bin", content, store, normalize=False)
        old = b"previous complete generation"
        path = tmp_path / "c.bin"
        path.write_bytes(old)

        real_get = obstore.get_async
        second_chunk_requested = asyncio.Event()
        may_serve = asyncio.Event()

        async def gated_get(st, key, **kw):
            rng = (kw.get("options") or {}).get("range")
            if rng and rng[0] == 10:
                second_chunk_requested.set()
                await may_serve.wait()
            return await real_get(st, key, **kw)

        with patch("application_sdk.storage.ops.obstore.get_async", new=gated_get):
            task = asyncio.create_task(
                download_file_chunked(
                    "atomic/c.bin",
                    path,
                    store,
                    chunk_size_bytes=10,
                    max_concurrent_chunks=1,
                    normalize=False,
                    verify=False,
                )
            )
            await second_chunk_requested.wait()
            observed = path.read_bytes()
            may_serve.set()
            await task

        assert observed == old, (
            f"reader-visible preallocated/partial file: {observed!r}"
        )
        assert path.read_bytes() == content


class TestDiscardKeepsDestination:
    """A 412/404 discard removes only in-flight state — never the published file."""

    def test_discard_transfer_state_preserves_published_destination(
        self, tmp_path
    ) -> None:
        dest = tmp_path / "records.json"
        dest.write_bytes(b"previous complete generation")
        part = _part_path(dest)
        part.parent.mkdir(parents=True, exist_ok=True)
        part.write_bytes(b"half a new generation")
        state = _transfer_state_path(dest)
        state.write_bytes(b"{}")

        _discard_transfer_state(dest)

        assert dest.read_bytes() == b"previous complete generation"
        assert not part.exists()
        assert not state.exists()


class TestCleanupCannotReplaceTheTransferResult:
    """Staging cleanup is best-effort in fact, not only in the docstring.

    ``missing_ok=True`` covers ``FileNotFoundError`` and nothing else, so an
    undeletable staging file (EPERM, EBUSY, a read-only remount) would escape
    the cleanup and *replace* whatever the caller was about to report: the
    412/404 path would raise a bare ``OSError`` where the contract promises
    ``StorageNotFoundError`` / ``StorageError``, and a copy that had already
    succeeded would fail on the way out. Leaving a file behind is the lesser
    fault in both.
    """

    @staticmethod
    def _deny_unlink(*denied: Path):
        """Patch ``Path.unlink`` to raise EPERM for *denied*, else pass through."""
        real_unlink = Path.unlink
        targets = {str(d) for d in denied}

        def unlink(self, missing_ok=False):
            if str(self) in targets:
                raise PermissionError(13, "Operation not permitted")
            return real_unlink(self, missing_ok=missing_ok)

        return patch.object(Path, "unlink", unlink)

    def test_discard_survives_an_undeletable_part_file(self, tmp_path) -> None:
        dest = tmp_path / "records.json"
        part = _part_path(dest)
        part.parent.mkdir(parents=True, exist_ok=True)
        part.write_bytes(b"stuck")
        state = _transfer_state_path(dest)
        state.write_bytes(b"{}")

        with self._deny_unlink(part):
            _discard_transfer_state(dest)  # must not raise

        assert part.exists()  # genuinely undeletable, so the test is not vacuous
        assert not state.exists(), (
            "the second unlink was skipped because the first failed — cleanup "
            "should attempt both"
        )

    async def test_404_still_raises_the_typed_error_when_cleanup_fails(
        self, store, tmp_path
    ) -> None:
        """The reported shape: a stuck part file on the 404 path must not turn
        ``StorageNotFoundError`` into a bare ``OSError``."""
        from application_sdk.storage.errors import StorageNotFoundError

        content = bytes(range(256)) * 4
        await _put("gone/c.bin", content, store, normalize=False)
        path = tmp_path / "c.bin"
        part = _part_path(path)

        real_get = obstore.get_async

        async def vanish(st, key, **kw):
            if (kw.get("options") or {}).get("range"):
                raise FileNotFoundError(f"no such key: {key}")
            return await real_get(st, key, **kw)

        def _download():
            return download_file_chunked(
                "gone/c.bin",
                path,
                store,
                chunk_size_bytes=64,
                max_concurrent_chunks=1,
                normalize=False,
                verify=False,
                resume=False,
            )

        with (
            patch("application_sdk.storage.ops.obstore.get_async", new=vanish),
            self._deny_unlink(part),
        ):
            with pytest.raises(StorageNotFoundError):
                await _download()

    async def test_successful_copy_survives_an_undeletable_part_file(
        self, store, tmp_path
    ) -> None:
        """``_upload_from_store``'s ``finally`` runs after a copy has already
        succeeded, so cleanup there must never turn success into failure."""
        from application_sdk.storage.transfer import _upload_from_store

        content = bytes(range(256)) * 4
        await _put("copy/ok.bin", content, store, normalize=False)
        target = create_memory_store()

        parts: list[Path] = []
        real_replace = os.replace

        def record_and_publish(src, dst, *args, **kwargs):
            src_path = Path(src)
            if src_path.parent.name == PARTIAL_DIRNAME:
                parts.append(src_path)
            return real_replace(src, dst, *args, **kwargs)

        real_unlink = Path.unlink

        def deny_part_unlink(self, missing_ok=False):
            if self.parent.name == PARTIAL_DIRNAME and self.suffix == ".part":
                raise PermissionError(13, "Operation not permitted")
            return real_unlink(self, missing_ok=missing_ok)

        with (
            patch.dict(
                inspect.unwrap(download_file_chunked).__kwdefaults__,
                {"chunk_size_bytes": 64},
            ),
            private_stdlib("application_sdk.storage.chunked", "os") as local_os,
            patch.object(local_os, "replace", new=record_and_publish),
            patch.object(Path, "unlink", deny_part_unlink),
        ):
            # A third element, the copied object's digest, since FND-3796:
            # the directory engine's manifest records it.
            transferred, reason, sha256 = await _upload_from_store(
                store, "copy/ok.bin", target, "copy/ok.bin"
            )

        assert (transferred, reason) == (True, "uploaded")
        assert sha256 is not None
        assert parts, "the chunked path never published — test proves nothing"

    async def test_small_file_delegate_survives_undeletable_stale_staging(
        self, store, tmp_path
    ) -> None:
        """The chunked entry point clears stale staging before delegating to the
        single-stream path. An undeletable leftover must not fail the download
        before it starts — the delegate publishes without consulting it."""
        content = b"small enough to delegate"
        await _put("small/s.bin", content, store, normalize=False)
        path = tmp_path / "s.bin"
        part = _part_path(path)
        part.parent.mkdir(parents=True, exist_ok=True)
        part.write_bytes(b"stale generation")
        _transfer_state_path(path).write_bytes(b"{}")

        with self._deny_unlink(part):
            await download_file_chunked(
                "small/s.bin",
                path,
                store,
                chunk_size_bytes=4096,
                normalize=False,
                verify=False,
            )

        assert path.read_bytes() == content
        assert part.exists()  # undeletable, so the test is not vacuous

    async def test_unpinned_resume_survives_an_undeletable_checkpoint(
        self, store, tmp_path
    ) -> None:
        """With no etag the download always starts fresh, so it drops the
        checkpoint first. A stuck sidecar there must not become a bare OSError
        in place of that fresh download."""
        content = bytes(range(256)) * 4
        await _put("unpinned/u.bin", content, store, normalize=False)
        path = tmp_path / "u.bin"
        state = _transfer_state_path(path)
        state.parent.mkdir(parents=True, exist_ok=True)
        state.write_bytes(b"{}")

        with self._deny_unlink(state):
            await download_file_chunked(
                "unpinned/u.bin",
                path,
                store,
                chunk_size_bytes=64,
                max_concurrent_chunks=1,
                normalize=False,
                verify=False,
                # resume requested, but the generation stays unpinned, which is
                # the branch under test. file_size is what keeps it unpinned:
                # passing it skips the internal HEAD that would otherwise
                # capture an e_tag — the real shape being a prefix download
                # whose listing carried sizes but whose store reports no etag.
                resume=True,
                file_size=len(content),
                etag=None,
            )

        assert path.read_bytes() == content

    async def test_download_file_survives_an_undeletable_staging_temp(
        self, store, tmp_path
    ) -> None:
        """``download_file``'s `finally` removes its per-attempt staging temp.
        A raise there would replace the typed StorageError the caller is about
        to receive with an OSError about the temp file."""
        from application_sdk.storage.errors import StorageError

        await _put("fail/f.bin", b"x" * 32, store, normalize=False)
        path = tmp_path / "f.bin"

        real_unlink = Path.unlink

        def deny_staging_unlink(self, missing_ok=False):
            if self.parent.name == PARTIAL_DIRNAME:
                raise PermissionError(13, "Operation not permitted")
            return real_unlink(self, missing_ok=missing_ok)

        class _Boom:
            def stream(self, **kw):
                raise OSError("disk fell over mid-stream")

        with (
            patch(
                "application_sdk.storage.ops.obstore.get_async",
                new=AsyncMock(return_value=_Boom()),
            ),
            patch.object(Path, "unlink", deny_staging_unlink),
        ):
            with pytest.raises(StorageError, match="Failed to write downloaded file"):
                await download_file("fail/f.bin", path, store, normalize=False)


class TestCancellationCleanup:
    """A cancelled download must not strand a uniquely-named staging file."""

    async def test_cancelled_download_leaves_no_staging_orphan(self, tmp_path) -> None:
        path = tmp_path / "records.json"
        entered = asyncio.Event()

        result = MagicMock()
        result.meta = {"size": 8}

        async def gen(min_chunk_size=None):
            yield b"1234"
            entered.set()
            await asyncio.sleep(60)
            yield b"5678"

        result.stream = gen
        with patch(
            "application_sdk.storage.ops.obstore.get_async",
            new=AsyncMock(return_value=result),
        ):
            task = asyncio.create_task(
                download_file("k", path, MagicMock(), normalize=False, verify=False)
            )
            await entered.wait()
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task

        staging = path.parent / PARTIAL_DIRNAME
        assert not path.exists()
        assert not staging.exists() or list(staging.iterdir()) == []


class TestMaterializeLockRegistry:
    """The per-path lock must work from more than one event loop."""

    def test_lock_usable_across_two_event_loops(self, tmp_path) -> None:
        target = str(tmp_path / "records.json")

        async def contend() -> None:
            lock = _materialize_lock(target)
            async with lock:
                waiter = asyncio.ensure_future(lock.acquire())
                await asyncio.sleep(0)
                assert not waiter.done()
                waiter.cancel()

        asyncio.run(contend())
        asyncio.run(contend())


class TestTransferLockRegistry:
    """The transfer-layer lock guards the resource, not just the materialise path."""

    async def test_transfer_and_materialize_locks_are_distinct(self, tmp_path) -> None:
        """Materialise holds its guard and then calls into the transfer layer,
        so the two registries must hand out different lock objects for one
        destination — same object would be a self-deadlock."""
        target = str(tmp_path / "records.json")
        assert _TRANSFER_LOCKS.lock(target) is not _materialize_lock(target)

    async def test_guard_releases_on_exception(self, tmp_path) -> None:
        target = str(tmp_path / "records.json")
        with pytest.raises(RuntimeError):
            async with _TRANSFER_LOCKS.guard(target):
                raise RuntimeError("boom")
        assert not _TRANSFER_LOCKS.lock(target).locked()

    async def test_concurrent_chunked_downloads_serialise_on_destination(
        self, store, tmp_path
    ) -> None:
        """Two concurrent ``download_file_chunked`` calls on one destination
        share the deterministic ``.part`` + checkpoint, so the second must not
        touch the store (or the staging files) until the first has published.
        Every public entry point — ``download_prefix``, ``batch``, the
        ``common.utils`` helper — reaches this code path unlocked, so the
        exclusion has to live in the primitive itself."""
        content = bytes(range(20))
        await _put("lock/c.bin", content, store, normalize=False)
        path = tmp_path / "c.bin"

        real_get = obstore.get_async
        gets: list[object] = []
        second_chunk_requested = asyncio.Event()
        may_serve = asyncio.Event()

        async def gated_get(st, key, **kw):
            gets.append(kw.get("options"))
            rng = (kw.get("options") or {}).get("range")
            if rng and rng[0] == 10:
                second_chunk_requested.set()
                await may_serve.wait()
            return await real_get(st, key, **kw)

        def _download():
            return download_file_chunked(
                "lock/c.bin",
                path,
                store,
                chunk_size_bytes=10,
                max_concurrent_chunks=1,
                normalize=False,
                verify=False,
            )

        with patch("application_sdk.storage.ops.obstore.get_async", new=gated_get):
            task_a = asyncio.create_task(_download())
            await second_chunk_requested.wait()
            gets_before_b = len(gets)
            # The destination lock task_a holds. Once task_b calls its acquire
            # it is parked there until task_a lets go, so the check below runs
            # at a known point instead of after a guessed delay.
            lock = chunked_module._TRANSFER_LOCKS.lock(str(path))
            real_acquire = lock.acquire
            b_queued = asyncio.Event()

            async def queued_acquire() -> bool:
                b_queued.set()
                return await real_acquire()

            with patch.object(lock, "acquire", new=queued_acquire):
                task_b = asyncio.create_task(_download())
                await asyncio.wait_for(b_queued.wait(), timeout=5)
            assert len(gets) == gets_before_b, (
                "second download reached the store while the first still "
                "held the shared staging file"
            )
            may_serve.set()
            await task_a
            await task_b

        assert path.read_bytes() == content
        assert not _part_path(path).exists()
        assert not _transfer_state_path(path).exists()


class TestPublishFailureIsResumable:
    """A failed ``os.replace`` publish must leave part + checkpoint as a valid
    resume state, so the retry re-runs only the publish — never the fetch."""

    async def test_replace_failure_keeps_part_and_checkpoint(
        self, store, tmp_path
    ) -> None:
        content = bytes(range(20))
        await _put("pub/c.bin", content, store, normalize=False)
        path = tmp_path / "c.bin"

        def _download():
            return download_file_chunked(
                "pub/c.bin",
                path,
                store,
                chunk_size_bytes=10,
                max_concurrent_chunks=1,
                normalize=False,
                verify=False,
                resume=True,
            )

        part = _part_path(path)
        state = _transfer_state_path(path)
        real_replace = os.replace

        def failing_publish(src, dst, *args, **kwargs):
            if Path(src) == part:
                raise OSError("transient rename failure")
            return real_replace(src, dst, *args, **kwargs)

        with (
            private_stdlib("application_sdk.storage.chunked", "os") as local_os,
            patch.object(local_os, "replace", new=failing_publish),
        ):
            with pytest.raises(StorageError, match="Failed to publish"):
                await _download()
        assert not path.exists()
        assert part.exists() and part.stat().st_size == len(content)
        assert state.exists()

        real_get = obstore.get_async
        range_gets: list[object] = []

        async def counting_get(st, key, **kw):
            if (kw.get("options") or {}).get("range"):
                range_gets.append(kw["options"]["range"])
            return await real_get(st, key, **kw)

        with patch("application_sdk.storage.ops.obstore.get_async", new=counting_get):
            await _download()

        assert range_gets == [], "retry re-fetched chunks a valid checkpoint covers"
        assert path.read_bytes() == content
        assert not part.exists()
        assert not state.exists()

    async def test_checkpoint_unlink_failure_does_not_fail_published_download(
        self, store, tmp_path
    ) -> None:
        """Once the publish has succeeded, a failed checkpoint unlink (EPERM,
        EROFS) must not report the download as failed — the stale checkpoint
        is discarded by validation on the next attempt because the part file
        is gone."""
        content = bytes(range(20))
        await _put("pub/u.bin", content, store, normalize=False)
        path = tmp_path / "u.bin"
        state = _transfer_state_path(path)

        def _download():
            return download_file_chunked(
                "pub/u.bin",
                path,
                store,
                chunk_size_bytes=10,
                max_concurrent_chunks=1,
                normalize=False,
                verify=False,
                resume=True,
            )

        real_unlink = Path.unlink

        def deny_state_unlink(self, missing_ok=False):
            if self == state:
                raise PermissionError(13, "Operation not permitted")
            return real_unlink(self, missing_ok=missing_ok)

        with patch.object(Path, "unlink", deny_state_unlink):
            await _download()

        assert path.read_bytes() == content
        assert state.exists()

        await _download()
        assert path.read_bytes() == content
        assert not state.exists()


class TestStagingFilesInvisibleToWalks:
    """Both in-flight files live in ``.sdk-partial/``, so no SDK tree walk —
    a directory ``FileReference``, a prefix upload — can adopt them."""

    def test_checkpoint_and_part_are_not_listed(self, tmp_path) -> None:
        artifact = tmp_path / "records.json"
        artifact.write_bytes(b'{"row": 1}\n')
        part = _part_path(artifact)
        part.parent.mkdir(parents=True, exist_ok=True)
        part.write_bytes(b"half a generation")
        _transfer_state_path(artifact).write_bytes(b"{}")

        from application_sdk.common._listing import safe_list_directory

        assert safe_list_directory(tmp_path) == [artifact]


class TestOwnedTempCleanupRemovesBothStagingFiles:
    """A ``mkstemp`` destination can never be resumed, so nothing later will
    ever claim its staging files — the caller has to remove them itself.

    The part file is the one that survives ``resume=False``: a chunk failure
    deletes it (``_handle_chunk_failure``), but a *publish* failure leaves it
    on disk deliberately, as a valid resume state. With a fresh temp name per
    call that state is unreachable, so it strands under ``/tmp`` until the pod
    restarts. Both cleanup sites in ``transfer.py`` defer to the writer's own
    ``_discard_transfer_state``, so a future move of the staging layout cannot
    leave them silently pointing at nothing — which is what happened when the
    checkpoint moved into ``.sdk-partial/``.
    """

    async def test_copy_leaves_no_staging_residue_when_publish_fails(
        self, store, tmp_path
    ) -> None:
        from application_sdk.storage.transfer import _upload_from_store

        content = bytes(range(256)) * 4
        await _put("copy/src.bin", content, store, normalize=False)
        target = create_memory_store()

        staged: list[Path] = []
        real_replace = os.replace

        def failing_publish(src, dst, *args, **kwargs):
            staged.append(Path(src))
            # `resume=False` means the transfer writes no checkpoint of its
            # own, so without this the checkpoint half of the cleanup has
            # nothing to remove and a regression that drops it would pass.
            # A stale sidecar at a reused temp name is the shape being pinned.
            _transfer_state_path(Path(dst)).write_bytes(b"{}")
            raise OSError("transient rename failure")

        # _upload_from_store passes no chunk_size_bytes, so a small object would
        # take the single-stream delegate — whose own `finally` cleans up, and
        # which never creates a `.part` at all. Shrink the keyword default so
        # the object under test actually goes down the chunked path.
        with (
            patch.dict(
                inspect.unwrap(download_file_chunked).__kwdefaults__,
                {"chunk_size_bytes": 64},
            ),
            private_stdlib("application_sdk.storage.chunked", "os") as local_os,
            patch.object(local_os, "replace", new=failing_publish),
        ):
            with pytest.raises(StorageError):
                await _upload_from_store(store, "copy/src.bin", target, "copy/dst.bin")

        assert staged, "the publish never reached os.replace — test proves nothing"
        part = staged[0]
        assert part.parent.name == PARTIAL_DIRNAME, (
            f"expected the chunked staging file, got {part} — the small-file "
            "delegate ran instead and this test is not exercising the leak"
        )
        assert not part.exists(), (
            f"{part} survived the failed copy; with a fresh mkstemp name per "
            "call no later attempt can ever claim it, so it strands until the "
            "pod restarts"
        )
        # Same destination the failing publish seeded the sidecar for: the
        # `.part` name minus its suffix.
        dest = part.parent.parent / part.name[: -len(".part")]
        assert not _transfer_state_path(dest).exists(), (
            "the checkpoint half of the cleanup was skipped — a stale sidecar "
            "at a temp name strands exactly like the part file does"
        )
        assert real_replace is os.replace  # patch scoped, not leaked

    async def test_cleanup_paths_defer_to_the_writers_discard(self) -> None:
        """Both cleanup sites must call ``_discard_transfer_state``.

        Pinning the call, not just the effect. The original spelling was
        ``Path(str(tmp) + ".transfer-state")``, which kept passing every
        behavioural test after the checkpoint moved into ``.sdk-partial/`` —
        it simply unlinked a path that could no longer exist. Re-spelling the
        two deletions from the helpers fixed that instance without removing
        the class: a third site would drift the same way on the next move.
        Calling the function the writer itself runs on 412/404 does.
        """
        import inspect

        from application_sdk.storage import reference, transfer

        # transfer.download owns no temp cleanup since FND-3795: its owned
        # temps are created and discarded by _materialize_single_file.
        for func in (
            transfer._upload_from_store,
            reference._materialize_single_file,
        ):
            source = inspect.getsource(func)
            where = f"{func.__module__}.{func.__name__}"
            assert '+ ".transfer-state"' not in source, (
                f"{where} rebuilds the checkpoint name by string concatenation; "
                "call _discard_transfer_state so the cleanup cannot drift from "
                "the writer"
            )
            assert "_discard_transfer_state(" in source, (
                f"{where} cleans up an owned temp destination without the "
                "writer's own discard, so it can silently stop matching the "
                "staging layout"
            )


class TestDiskFullDuringDownload:
    """A full volume while writing the downloaded file is a disk-full failure,
    not a generic storage dependency failure: the two need different fixes,
    and only the typed error lets a reader of the failure tell them apart."""

    @staticmethod
    def _failing_stream(code: int):
        class _Result:
            meta: ClassVar[dict[str, int]] = {"size": 64}

            async def stream(self, **kw):
                yield b"x" * 32
                raise OSError(code, os.strerror(code))

        return _Result()

    @pytest.mark.parametrize("code", [errno.ENOSPC, errno.EDQUOT])
    async def test_a_full_volume_mid_stream_is_a_disk_full_error(
        self, tmp_path, code
    ) -> None:
        path = tmp_path / "f.bin"
        with patch(
            "application_sdk.storage.ops.obstore.get_async",
            new=AsyncMock(return_value=self._failing_stream(code)),
        ):
            with pytest.raises(DiskFullError) as caught:
                await download_file(
                    "k", path, MagicMock(), normalize=False, verify=False
                )

        assert caught.value.code == "RESOURCE_EXHAUSTED_DISK_FULL"
        assert isinstance(caught.value, StorageError), (
            "except StorageError: blocks keep catching it"
        )
        assert caught.value.key == "k" and caught.value.required_bytes == 64
        assert (
            isinstance(caught.value.__cause__, OSError)
            and caught.value.__cause__.errno == code
        )
        assert not path.exists(), "the destination never holds a partial file"
        assert not list((tmp_path / PARTIAL_DIRNAME).glob("*")), (
            "no staging file is stranded"
        )

    async def test_a_full_volume_at_writeback_is_a_disk_full_error(
        self, tmp_path
    ) -> None:
        """On a delayed-allocation filesystem ENOSPC can surface only at the
        fsync that precedes the publish."""

        class _Result:
            meta: ClassVar[dict[str, int]] = {"size": 4}

            async def stream(self, **kw):
                yield b"data"

        with (
            patch(
                "application_sdk.storage.ops.obstore.get_async",
                new=AsyncMock(return_value=_Result()),
            ),
            private_stdlib("application_sdk.storage._ops_stream", "os") as local_os,
            patch.object(
                local_os, "fsync", side_effect=OSError(errno.ENOSPC, "no space")
            ),
        ):
            with pytest.raises(DiskFullError):
                await download_file(
                    "k", tmp_path / "f.bin", MagicMock(), normalize=False, verify=False
                )

    async def test_another_write_error_is_still_a_storage_error(self, tmp_path) -> None:
        """The classification is narrow to a full volume: an I/O error keeps the
        generic wrapper."""
        with patch(
            "application_sdk.storage.ops.obstore.get_async",
            new=AsyncMock(return_value=self._failing_stream(errno.EIO)),
        ):
            with pytest.raises(StorageError, match="Failed to write downloaded file"):
                await download_file(
                    "k", tmp_path / "f.bin", MagicMock(), normalize=False, verify=False
                )

    @staticmethod
    def _mkdir_failing_for(directory: Path, code: int):
        """``Path.mkdir`` with no room for *directory*, and normal elsewhere."""
        real_mkdir = Path.mkdir

        def mkdir(self, *args, **kwargs):
            if self == directory:
                raise OSError(code, os.strerror(code), str(self))
            return real_mkdir(self, *args, **kwargs)

        return patch.object(Path, "mkdir", mkdir)

    @pytest.mark.parametrize("code", [errno.ENOSPC, errno.EDQUOT])
    async def test_chunked_download_with_no_room_for_the_directory(
        self, store, tmp_path, code
    ) -> None:
        await _put("df/table/a.json", b"{}", store, normalize=False)

        with self._mkdir_failing_for(tmp_path / "table", code):
            with pytest.raises(StorageDiskFullError) as caught:
                await download_file_chunked(
                    "df/table/a.json",
                    local_path=tmp_path / "table" / "a.json",
                    store=store,
                    normalize=False,
                )

        assert caught.value.key == "df/table/a.json"
        assert isinstance(caught.value.__cause__, OSError)
        assert caught.value.__cause__.errno == code

    async def test_prefix_download_with_no_room_for_a_directory_is_not_a_group(
        self, store, tmp_path
    ) -> None:
        """A bare OSError leaf would surface as an ExceptionGroup, which no
        ``except StorageError`` or ``except DiskFullError`` catches."""
        await _put("df/table/a.json", b"{}", store, normalize=False)

        with self._mkdir_failing_for(tmp_path / "table", errno.ENOSPC):
            with pytest.raises(StorageDiskFullError):
                await download_prefix(
                    "df",
                    local_dir=tmp_path,
                    store=store,
                    normalize=False,
                    strip_prefix=True,
                )

    async def test_chunked_download_keeps_other_mkdir_errors(
        self, store, tmp_path
    ) -> None:
        with self._mkdir_failing_for(tmp_path / "table", errno.EACCES):
            with pytest.raises(PermissionError):
                await download_file_chunked(
                    "df/table/a.json",
                    local_path=tmp_path / "table" / "a.json",
                    store=store,
                )

    async def test_chunked_download_fails_a_full_volume_before_fetching(
        self, store, tmp_path
    ) -> None:
        """The checkpoint is not fsynced, so on a flush-time-ENOSPC filesystem
        nothing would report a full volume until the publish fsync, after the
        whole object. The free-space check fails it before the first range GET."""
        await _put("df/c.bin", bytes(40), store, normalize=False)
        range_gets: list[object] = []
        real_get = obstore.get_async

        async def counting_get(st, key, **kw):
            range_gets.append(kw)
            return await real_get(st, key, **kw)

        with (
            patch("application_sdk.common.atomic._free_bytes", return_value=39),
            patch("application_sdk.storage.ops.obstore.get_async", new=counting_get),
        ):
            with pytest.raises(StorageDiskFullError) as caught:
                await download_file_chunked(
                    "df/c.bin",
                    tmp_path / "c.bin",
                    store,
                    chunk_size_bytes=10,
                    normalize=False,
                    verify=False,
                    resume=True,
                )

        assert caught.value.key == "df/c.bin"
        assert caught.value.required_bytes == 40
        assert range_gets == []

    async def test_chunked_resume_needs_room_only_for_the_missing_chunks(
        self, store, tmp_path
    ) -> None:
        content = bytes(range(40))
        await _put("df/r.bin", content, store, normalize=False)
        path = tmp_path / "r.bin"

        def _download():
            return download_file_chunked(
                "df/r.bin",
                path,
                store,
                chunk_size_bytes=10,
                max_concurrent_chunks=1,
                normalize=False,
                verify=False,
                resume=True,
            )

        # First attempt checkpoints three chunks, then fails on the fourth's
        # checkpoint: a resume state with one chunk (10 bytes) left to fetch.
        import application_sdk.storage.chunked as chunked

        real_save = chunked._save_transfer_state
        saves = 0

        def save_three(state_path, state):
            nonlocal saves
            saves += 1
            if saves > 3:
                raise OSError("stop after three chunks")
            real_save(state_path, state)

        with patch.object(chunked, "_save_transfer_state", save_three):
            with pytest.raises(StorageError):
                await _download()

        # 10 bytes free: enough for the one missing chunk, not the object.
        with patch("application_sdk.common.atomic._free_bytes", return_value=10):
            await _download()
        assert path.read_bytes() == content

    async def test_fresh_attempt_drops_a_stale_part_before_the_space_check(
        self, store, tmp_path
    ) -> None:
        """A part file left by an earlier attempt holds blocks the fresh
        download is about to truncate; counted against free space, it would fail
        a volume that has room once the stale part is gone."""
        await _put("df/s.bin", bytes(40), store, normalize=False)
        path = tmp_path / "s.bin"
        part = _part_path(path)
        part.parent.mkdir(parents=True, exist_ok=True)
        part.write_bytes(b"\xff" * 40)
        seen: list[bool] = []

        import application_sdk.storage.chunked as chunked

        real_check = chunked.ensure_free_space

        def recording_check(p, required, *, operation):
            seen.append(part.exists())
            real_check(p, required, operation=operation)

        with patch.object(chunked, "ensure_free_space", recording_check):
            await download_file_chunked(
                "df/s.bin",
                path,
                store,
                chunk_size_bytes=10,
                normalize=False,
                verify=False,
                resume=False,
            )

        assert seen == [False]
        assert path.read_bytes() == bytes(40)

    @pytest.mark.parametrize("bad", [-1, 4])
    def test_a_checkpoint_naming_a_chunk_outside_the_object_is_not_trusted(
        self, tmp_path, bad
    ) -> None:
        """done=[-1] would count the last chunk as on disk while every chunk is
        still fetched, so the free-space check would undercount."""
        from application_sdk.storage.chunked import (
            _load_and_validate_checkpoint,
            _save_transfer_state,
        )

        part = tmp_path / "x.part"
        part.write_bytes(bytes(40))
        state = tmp_path / "x.transfer-state"
        identity = {"key": "k", "file_size": 40, "chunk_size": 10, "etag": "e"}
        _save_transfer_state(state, {**identity, "done": [0, bad]})

        done = _load_and_validate_checkpoint(
            state, key="k", size=40, chunk_size_bytes=10, etag="e", path=part
        )

        assert done == set()
        assert not state.exists()
        _save_transfer_state(state, {**identity, "done": [0, 3]})
        assert _load_and_validate_checkpoint(
            state, key="k", size=40, chunk_size_bytes=10, etag="e", path=part
        ) == {0, 3}

    def test_the_code_is_the_disk_full_code_both_classes_share(self) -> None:
        """Consumers classify a full disk by this code, so the subclass must not drift from it."""
        assert (
            StorageDiskFullError.code
            == DiskFullError.code
            == "RESOURCE_EXHAUSTED_DISK_FULL"
        )

    def test_the_legacy_error_code_is_its_own_not_the_generic_storage_one(
        self,
    ) -> None:
        """Every typed storage error declares its own legacy code; inheriting
        StorageError's would label a full disk as a generic store failure."""
        err = StorageDiskFullError("no space", key="k")
        assert legacy_code_for(StorageDiskFullError) is STORAGE_DISK_FULL
        assert str(err).startswith(f"[{STORAGE_DISK_FULL.code}] no space")

    async def test_concurrent_downloads_surface_the_typed_error_not_a_group(
        self, tmp_path
    ) -> None:
        """Fan-out paths (`download_prefix`, `FileReference` materialize) run their
        downloads through `_run_bounded`, which unwraps a group only when every
        leaf is a StorageError. A full volume on several at once must reach the
        caller as one typed error with its code, not a bare ExceptionGroup."""
        with patch(
            "application_sdk.storage.ops.obstore.get_async",
            new=AsyncMock(
                side_effect=lambda *a, **k: self._failing_stream(errno.ENOSPC)
            ),
        ):
            coros = [
                download_file(
                    f"k{i}",
                    local_path=tmp_path / f"f{i}.bin",
                    store=MagicMock(),
                    normalize=False,
                    verify=False,
                )
                for i in range(3)
            ]
            with pytest.raises(StorageError) as caught:
                await _run_bounded(coros, None)

        assert isinstance(caught.value, StorageDiskFullError)
        assert caught.value.code == "RESOURCE_EXHAUSTED_DISK_FULL"

    async def test_download_prefix_surfaces_the_typed_error_not_a_group(
        self, store, tmp_path
    ) -> None:
        """The fan-out path end to end: a prefix download runs through `_run_bounded`,
        and a volume that fills during it must reach the caller typed."""
        for i in range(3):
            await _put(f"pfx/f{i}.bin", b"x" * 8, store, normalize=False)

        with patch(
            "application_sdk.storage.ops.obstore.get_async",
            new=AsyncMock(
                side_effect=lambda *a, **k: self._failing_stream(errno.ENOSPC)
            ),
        ):
            with pytest.raises(StorageError) as caught:
                await download_prefix("pfx", tmp_path / "out", store, normalize=False)

        assert isinstance(caught.value, StorageDiskFullError)
        assert caught.value.code == "RESOURCE_EXHAUSTED_DISK_FULL"

    async def test_a_volume_that_cannot_hold_the_object_fails_before_streaming(
        self, tmp_path
    ) -> None:
        """The declared size is known before the first byte arrives: a plainly
        undersized volume fails in seconds, naming what was needed and what is
        free, instead of part-way through the transfer."""

        class _Result:
            meta: ClassVar[dict[str, int]] = {"size": 64}

            def stream(self, **kw):
                raise AssertionError(
                    "the transfer must not start on a volume that cannot hold it"
                )

        with (
            patch(
                "application_sdk.storage.ops.obstore.get_async",
                new=AsyncMock(return_value=_Result()),
            ),
            patch("application_sdk.common.atomic._free_bytes", return_value=10),
        ):
            with pytest.raises(StorageDiskFullError) as caught:
                await download_file(
                    "k", tmp_path / "f.bin", MagicMock(), normalize=False, verify=False
                )

        assert caught.value.required_bytes == 64 and caught.value.free_bytes == 10

    async def test_a_full_volume_creating_the_parent_is_a_disk_full_error(
        self, tmp_path
    ) -> None:
        """Creating a missing destination directory needs room too: an ENOSPC
        there must reach the caller typed, not as a bare OSError."""

        class _Result:
            meta: ClassVar[dict[str, int]] = {"size": 4}

            async def stream(self, **kw):
                yield b"data"

        with (
            patch(
                "application_sdk.storage.ops.obstore.get_async",
                new=AsyncMock(return_value=_Result()),
            ),
            patch(
                "pathlib.Path.mkdir",
                side_effect=OSError(errno.ENOSPC, "No space left on device"),
            ),
        ):
            with pytest.raises(StorageDiskFullError) as caught:
                await download_file(
                    "k",
                    tmp_path / "missing" / "f.bin",
                    MagicMock(),
                    normalize=False,
                    verify=False,
                )

        assert caught.value.code == "RESOURCE_EXHAUSTED_DISK_FULL"
        assert caught.value.key == "k"
