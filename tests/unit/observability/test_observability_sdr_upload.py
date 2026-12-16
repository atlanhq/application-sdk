"""SDR-mode coverage for AtlanObservability upstream object-store upload.

In SDR mode (``ENABLE_ATLAN_UPLOAD=true``) the app runs on customer infra and
must push observability signals to the *upstream* (Atlan) object store in
addition to the customer's deployment store, under an
``artifacts/apps/observability/sdr/{logs,metrics,traces}`` prefix.

The existing suite (``test_logger_adaptor.py::TestFlushRecordsSinglePass``)
covers only the deployment-store / non-SDR path.  These tests cover the
SDR-active surface:

* the import-time-derived ``_OBS_MODE`` / prefix maps flip to ``sdr`` when the
  flag is set,
* ``_upload_and_delete`` fans out to the *upstream* store (``_get_upstream_store``)
  in addition to the deployment store, with the same remote key, and
* an upstream-store upload failure is swallowed by ``_flush_records`` and never
  crashes the flush.

It also covers the batch-flush tasks ``add_record`` starts on the way to those
stores: ``flush_all`` must wait for them, and a stalled store must not let
them pile up.

Stores are always mocked — no real cloud calls.
"""

from __future__ import annotations

import asyncio
import gzip
import importlib.util
import threading
from collections.abc import Iterator
from contextlib import ExitStack
from datetime import UTC, datetime
from typing import Any
from unittest import mock

import pytest

from application_sdk.constants import LOG_FILE_NAME, METRICS_FILE_NAME, TRACES_FILE_NAME
from application_sdk.observability import observability as obs_module
from application_sdk.observability.background_loop import (
    ObservabilityLoop,
)
from application_sdk.observability.observability import AtlanObservability


def _load_observability_with_flag(enable_atlan_upload: bool):
    """Load a fresh, throwaway copy of the observability module with
    ``ENABLE_ATLAN_UPLOAD`` patched at import time.

    ``_OBS_MODE`` and the two prefix maps are derived at *import* time from the
    flag, so a plain runtime ``mock.patch`` of the constant does not recompute
    them.  This re-executes the module source into a private namespace (never
    touching the real ``sys.modules`` entry, so global test isolation is
    preserved) with the constant patched, and returns the fresh module.
    """
    import application_sdk.observability.observability as obs

    spec = importlib.util.spec_from_file_location(
        "observability_fresh_import_for_test", obs.__file__
    )
    module = importlib.util.module_from_spec(spec)
    with mock.patch(
        "application_sdk.constants.ENABLE_ATLAN_UPLOAD", enable_atlan_upload
    ):
        spec.loader.exec_module(module)
    return module


class _ConcreteObs(AtlanObservability):
    """Minimal concrete subclass so the abstract base can be instantiated.

    The upload machinery under test (``_flush_records`` / ``_upload_and_delete``
    / ``_build_remote_key``) all lives on the base class; ``process_record`` and
    ``export_record`` are the only abstract methods and are irrelevant here.
    """

    def process_record(self, record: Any) -> dict[str, Any]:
        return record

    def export_record(self, record: Any) -> None:
        pass


@pytest.fixture()
def obs_instance(tmp_path):
    """A concrete AtlanObservability writing logs into an isolated tmp dir."""
    AtlanObservability._reset_for_testing()
    inst = _ConcreteObs(
        batch_size=100,
        flush_interval=60,
        data_dir=str(tmp_path),
        file_name=LOG_FILE_NAME,  # → signal type "logs"
    )
    yield inst
    AtlanObservability._reset_for_testing()


def _make_record(ts: float, message: str = "test") -> dict[str, Any]:
    return {
        "timestamp": ts,
        "level": "INFO",
        "logger_name": "test",
        "message": message,
        "file": "test.py",
        "line": 1,
        "function": "test_fn",
        "extra": {},
    }


class TestObsModeDerivation:
    """(a) ``_OBS_MODE`` and prefix maps flip on ``ENABLE_ATLAN_UPLOAD``."""

    def test_sdr_mode_when_atlan_upload_enabled(self):
        mod = _load_observability_with_flag(True)
        assert mod._OBS_MODE == "sdr"
        assert mod.LOCAL_OBS_SUBDIR_MAP == {
            "logs": "sdr/logs",
            "metrics": "sdr/metrics",
            "traces": "sdr/traces",
            "sizing": "sdr/sizing",
            "prometheus-metrics": "sdr/prometheus-metrics",
        }
        assert mod.OBSERVABILITY_S3_PREFIX_MAP == {
            "logs": "artifacts/apps/observability/sdr/logs",
            "metrics": "artifacts/apps/observability/sdr/metrics",
            "traces": "artifacts/apps/observability/sdr/traces",
            "sizing": "artifacts/apps/observability/sdr/sizing",
            "prometheus-metrics": "artifacts/apps/observability/sdr/prometheus-metrics",
        }

    def test_non_sdr_mode_when_atlan_upload_disabled(self):
        mod = _load_observability_with_flag(False)
        assert mod._OBS_MODE == "non-sdr"
        assert mod.LOCAL_OBS_SUBDIR_MAP["logs"] == "non-sdr/logs"
        assert (
            mod.OBSERVABILITY_S3_PREFIX_MAP["logs"]
            == "artifacts/apps/observability/non-sdr/logs"
        )

    @pytest.mark.parametrize(
        ("file_name", "signal"),
        [
            (LOG_FILE_NAME, "logs"),
            (METRICS_FILE_NAME, "metrics"),
            (TRACES_FILE_NAME, "traces"),
        ],
    )
    def test_sdr_remote_key_built_with_sdr_prefix(self, file_name, signal):
        """A fresh SDR-mode module builds ``sdr/<signal>/``-prefixed remote keys.

        Parametrized across all three signals — the buffered upload path
        (``AtlanObservability``) backs the logs, metrics AND traces adaptors, so
        the ``sdr/`` prefix must hold for every ``_get_signal_type()`` value, not
        only ``logs``.
        """
        mod = _load_observability_with_flag(True)

        class _Obs(mod.AtlanObservability):
            def process_record(self, record):
                return record

            def export_record(self, record):
                pass

        mod.AtlanObservability._reset_for_testing()
        try:
            inst = _Obs(
                batch_size=1,
                flush_interval=60,
                data_dir="/tmp/does-not-need-to-exist-obs-test",
                file_name=file_name,
            )
            key = inst._build_remote_key(
                datetime(2025, 6, 15, 14, 0, 0, tzinfo=UTC), "file.json.gz"
            )
            # Assert the object-store key STRUCTURE, not the runner's path sep:
            # _build_remote_key uses os.path.join, which yields "\" on a Windows
            # CI runner. The SDR runtime is Linux (keys are always "/"), so
            # normalize here rather than couple the test to the runner's OS.
            key = key.replace("\\", "/")
            assert key.startswith(f"artifacts/apps/observability/sdr/{signal}/")
            assert "year=2025" in key and "hour=14" in key
        finally:
            mod.AtlanObservability._reset_for_testing()


class TestUpstreamUploadFanOut:
    """(b) ``_upload_and_delete`` fans out to the upstream store in SDR mode."""

    async def test_targets_both_deployment_and_upstream_store(
        self, obs_instance, tmp_path
    ):
        local = tmp_path / "part.json.gz"
        local.write_bytes(b"payload")
        deployment_store = mock.MagicMock(name="deployment_store")
        upstream_store = mock.MagicMock(name="upstream_store")
        remote_key = "artifacts/apps/observability/sdr/logs/x.json.gz"

        calls: list[tuple[str, str, Any]] = []

        async def _fake_upload_file(key, local_path, store=None, **_kw):
            calls.append((key, local_path, store))

        with (
            mock.patch(
                "application_sdk.observability.observability.ENABLE_ATLAN_UPLOAD",
                True,
            ),
            mock.patch(
                "application_sdk.storage.upload_file", side_effect=_fake_upload_file
            ),
            mock.patch.object(
                obs_instance, "_get_deployment_store", return_value=deployment_store
            ),
            mock.patch.object(
                obs_instance, "_get_upstream_store", return_value=upstream_store
            ),
        ):
            await obs_instance._upload_and_delete(str(local), remote_key)

        # Two uploads: deployment + upstream, both with the identical remote key.
        assert len(calls) == 2, calls
        stores_used = [c[2] for c in calls]
        assert deployment_store in stores_used
        assert upstream_store in stores_used
        assert all(c[0] == remote_key for c in calls)
        # Local file is always deleted afterwards (no disk leak).
        assert not local.exists()

    async def test_no_upstream_upload_when_flag_disabled(self, obs_instance, tmp_path):
        """Sanity: with the flag off, only the deployment store is targeted."""
        local = tmp_path / "part.json.gz"
        local.write_bytes(b"payload")
        deployment_store = mock.MagicMock(name="deployment_store")
        calls: list[Any] = []

        async def _fake_upload_file(key, local_path, store=None, **_kw):
            calls.append(store)

        with (
            mock.patch(
                "application_sdk.observability.observability.ENABLE_ATLAN_UPLOAD",
                False,
            ),
            mock.patch(
                "application_sdk.storage.upload_file", side_effect=_fake_upload_file
            ),
            mock.patch.object(
                obs_instance, "_get_deployment_store", return_value=deployment_store
            ),
            mock.patch.object(obs_instance, "_get_upstream_store") as get_upstream,
        ):
            await obs_instance._upload_and_delete(str(local), "some/key.json.gz")

        assert calls == [deployment_store]
        get_upstream.assert_not_called()

    async def test_flush_records_reaches_upstream_store(self, obs_instance, tmp_path):
        """End-to-end via ``_flush_records``: a real batch reaches the upstream
        store when SDR mode is on."""
        obs_instance.data_dir = str(tmp_path)
        base_ts = datetime(2025, 6, 15, 10, 30, 0, tzinfo=UTC).timestamp()
        records = [_make_record(base_ts + i, f"msg-{i}") for i in range(3)]

        deployment_store = mock.MagicMock(name="deployment_store")
        upstream_store = mock.MagicMock(name="upstream_store")
        upstream_uploads: list[str] = []

        async def _fake_upload_file(key, local_path, store=None, **_kw):
            if store is upstream_store:
                upstream_uploads.append(key)

        with (
            mock.patch(
                "application_sdk.observability.observability.ENABLE_ATLAN_UPLOAD",
                True,
            ),
            mock.patch(
                "application_sdk.observability.observability.ENABLE_OBSERVABILITY_STORE_SINK",
                True,
            ),
            mock.patch(
                "application_sdk.storage.upload_file", side_effect=_fake_upload_file
            ),
            mock.patch.object(
                obs_instance, "_get_deployment_store", return_value=deployment_store
            ),
            mock.patch.object(
                obs_instance, "_get_upstream_store", return_value=upstream_store
            ),
        ):
            await obs_instance._flush_records(records)

        assert len(upstream_uploads) == 1, upstream_uploads


class TestUpstreamUploadFailureSwallowed:
    """(c) An upstream-upload failure must not crash the flush."""

    async def test_flush_records_swallows_upstream_failure(
        self, obs_instance, tmp_path
    ):
        obs_instance.data_dir = str(tmp_path)
        base_ts = datetime(2025, 6, 15, 10, 30, 0, tzinfo=UTC).timestamp()
        records = [_make_record(base_ts, "msg")]

        deployment_store = mock.MagicMock(name="deployment_store")
        upstream_store = mock.MagicMock(name="upstream_store")
        seen_stores: list[Any] = []

        async def _fake_upload_file(key, local_path, store=None, **_kw):
            seen_stores.append(store)
            if store is upstream_store:
                raise OSError("simulated upstream upload failure")

        with (
            mock.patch(
                "application_sdk.observability.observability.ENABLE_ATLAN_UPLOAD",
                True,
            ),
            mock.patch(
                "application_sdk.observability.observability.ENABLE_OBSERVABILITY_STORE_SINK",
                True,
            ),
            mock.patch(
                "application_sdk.storage.upload_file", side_effect=_fake_upload_file
            ),
            mock.patch.object(
                obs_instance, "_get_deployment_store", return_value=deployment_store
            ),
            mock.patch.object(
                obs_instance, "_get_upstream_store", return_value=upstream_store
            ),
        ):
            # Must return normally despite the upstream store raising.
            await obs_instance._flush_records(records)

        # Deployment upload was reached first, then the upstream attempt raised.
        assert deployment_store in seen_stores
        assert upstream_store in seen_stores
        # No orphaned local partition files left behind after the swallowed error.
        leftovers = list(tmp_path.rglob("*.json.gz"))
        assert leftovers == [], leftovers

    async def test_upload_and_delete_deletes_local_file_even_on_upstream_failure(
        self, obs_instance, tmp_path
    ):
        """The local file is unlinked in the ``finally`` even when the upstream
        upload raises (the exception propagates out of ``_upload_and_delete``)."""
        local = tmp_path / "part.json.gz"
        with gzip.open(local, "wb") as fh:
            fh.write(b'{"x": 1}\n')
        upstream_store = mock.MagicMock(name="upstream_store")

        async def _fake_upload_file(key, local_path, store=None, **_kw):
            if store is upstream_store:
                raise RuntimeError("upstream boom")

        with (
            mock.patch(
                "application_sdk.observability.observability.ENABLE_ATLAN_UPLOAD",
                True,
            ),
            mock.patch(
                "application_sdk.storage.upload_file", side_effect=_fake_upload_file
            ),
            mock.patch.object(
                obs_instance,
                "_get_deployment_store",
                return_value=mock.MagicMock(name="deployment_store"),
            ),
            mock.patch.object(
                obs_instance, "_get_upstream_store", return_value=upstream_store
            ),
        ):
            with pytest.raises(RuntimeError, match="upstream boom"):
                await obs_instance._upload_and_delete(str(local), "sdr/logs/x.json.gz")

        # Even though the upstream upload raised, the local file is cleaned up.
        assert not local.exists()


# ---------------------------------------------------------------------------
# add_record batch-flush tasks: tracked, awaited by flush_all, capped
# ---------------------------------------------------------------------------


def _store_sink(sink: list[dict[str, Any]], release: asyncio.Event | None = None):
    """A fake ``upload_file`` that reads each uploaded partition into *sink*.

    With *release*, every upload first waits for it — a stalled object store.
    Without, it still yields once so the upload is genuinely asynchronous.
    """
    import msgspec

    async def _upload(key, local_path, store=None, **_kw):
        if release is not None:
            await release.wait()
        else:
            await asyncio.sleep(0.01)
        with gzip.open(local_path, "rb") as fh:
            sink.extend(msgspec.json.decode(line) for line in fh if line.strip())

    return _upload


def _patched_sink(obs_instance, upload):
    return (
        mock.patch(
            "application_sdk.observability.observability.ENABLE_OBSERVABILITY_STORE_SINK",
            True,
        ),
        mock.patch(
            "application_sdk.observability.observability.ENABLE_ATLAN_UPLOAD", False
        ),
        mock.patch("application_sdk.storage.upload_file", side_effect=upload),
        mock.patch.object(
            obs_instance, "_get_deployment_store", return_value=mock.MagicMock()
        ),
    )


class TestAddRecordFlushTasks:
    async def test_flush_all_delivers_every_record(self, obs_instance):
        """Records whose batch flush is still uploading when ``flush_all`` runs
        reach the sink before ``flush_all`` returns. Previously ``flush_all``
        only drained the buffer, so at shutdown ``asyncio.run`` cancelled the
        in-flight upload and deleted its half-written file."""
        obs_instance._batch_size = 5
        sink: list[dict[str, Any]] = []
        base_ts = datetime(2025, 6, 15, 10, 30, 0, tzinfo=UTC).timestamp()
        p1, p2, p3, p4 = _patched_sink(obs_instance, _store_sink(sink))
        with p1, p2, p3, p4:
            for i in range(23):
                obs_instance.add_record(_make_record(base_ts + i, f"msg-{i}"))
            # Batch flushes are in flight; 3 records are still buffered.
            assert obs_instance._flush_tasks
            await AtlanObservability.flush_all()

        assert sorted(r["message"] for r in sink) == sorted(
            f"msg-{i}" for i in range(23)
        )
        assert not obs_instance._flush_tasks

    async def test_flush_all_waits_for_flushes_started_while_it_waits(
        self, obs_instance
    ):
        """A batch flush that ``add_record`` starts while ``flush_all`` is
        waiting on earlier ones is awaited too. Its batch has already left the
        buffer, so ``flush_all``'s own drain cannot pick it up; a one-time
        snapshot of in-flight tasks returned with it still uploading."""
        import msgspec

        obs_instance._batch_size = 2
        sink: list[dict[str, Any]] = []
        first_upload = asyncio.Event()
        uploads = 0

        async def _upload(key, local_path, store=None, **_kw):
            nonlocal uploads
            uploads += 1
            if uploads == 1:
                await first_upload.wait()
            else:
                # Later uploads outlast the first, so a flush_all that stopped
                # after the first returns before they finish.
                await asyncio.sleep(0.05)
            with gzip.open(local_path, "rb") as fh:
                sink.extend(msgspec.json.decode(line) for line in fh if line.strip())

        base_ts = datetime(2025, 6, 15, 10, 30, 0, tzinfo=UTC).timestamp()
        p1, p2, p3, p4 = _patched_sink(obs_instance, _upload)
        with p1, p2, p3, p4:
            for i in range(2):
                obs_instance.add_record(_make_record(base_ts + i, f"msg-{i}"))
            await asyncio.sleep(0)  # first flush reaches its stalled upload
            drain = asyncio.get_running_loop().create_task(
                AtlanObservability.flush_all()
            )
            await asyncio.sleep(0)  # flush_all is now waiting on the first
            for i in range(2, 4):
                obs_instance.add_record(_make_record(base_ts + i, f"msg-{i}"))
            first_upload.set()
            await drain
            delivered = sorted(r["message"] for r in sink)

        assert delivered == [f"msg-{i}" for i in range(4)]
        assert not obs_instance._flush_tasks

    async def test_stalled_store_bounds_inflight_flushes(self, obs_instance):
        """With uploads stalled, ``add_record`` keeps at most
        ``_MAX_INFLIGHT_FLUSHES`` flush tasks; further records wait in the
        buffer instead of each batch spawning another task. Nothing is lost
        once the store recovers."""
        obs_instance._batch_size = 2
        sink: list[dict[str, Any]] = []
        release = asyncio.Event()
        base_ts = datetime(2025, 6, 15, 10, 30, 0, tzinfo=UTC).timestamp()
        tasks_before = len(asyncio.all_tasks())
        p1, p2, p3, p4 = _patched_sink(obs_instance, _store_sink(sink, release))
        with p1, p2, p3, p4:
            for i in range(200):
                obs_instance.add_record(_make_record(base_ts + i, f"msg-{i}"))
                if i % 10 == 0:
                    await asyncio.sleep(0)  # let started flushes reach the stall
            cap = obs_module._MAX_INFLIGHT_FLUSHES
            assert len(obs_instance._flush_tasks) == cap
            assert len(asyncio.all_tasks()) - tasks_before <= cap
            assert len(obs_instance._buffer) == 200 - cap * 2

            release.set()
            await AtlanObservability.flush_all()

        assert len(sink) == 200
        assert not obs_instance._flush_tasks

    async def test_flush_all_yields_when_a_finished_flush_is_still_tracked(
        self, obs_instance
    ):
        """``flush_all`` returns when a flush task has finished but its
        ``_discard_flush_task`` callback has not run yet (ARUN-1391).

        That callback is queued with ``call_soon``, so it only runs when the
        loop turns. ``gather`` over finished tasks completes without yielding
        (Python 3.12+), so ``_await_flush_tasks`` used to re-check the same
        finished task forever, never letting the loop run the callback. The
        forwarder's main thread was pinned at a full core and ignored SIGTERM.
        The pass counter turns that hang into a failure.
        """
        max_passes = 50

        class _PassCountingSet(set):
            passes = 0

            def __iter__(self):
                type(self).passes += 1
                if type(self).passes > max_passes:
                    raise RuntimeError("_await_flush_tasks never yielded")
                return super().__iter__()

        obs_instance._flush_tasks = _PassCountingSet()

        async def _finished_flush() -> None:
            return None

        task = asyncio.get_running_loop().create_task(_finished_flush())
        obs_instance._flush_tasks.add(task)
        task.add_done_callback(obs_instance._discard_flush_task)
        # The task runs and finishes in this turn of the loop; its discard
        # callback is queued behind this coroutine's resumption.
        await asyncio.sleep(0)
        assert task.done()
        assert task in obs_instance._flush_tasks  # __contains__: not a pass

        with mock.patch.object(obs_module.logging, "error") as log_error:
            await AtlanObservability.flush_all()

        log_error.assert_not_called()
        assert _PassCountingSet.passes <= 2
        assert not obs_instance._flush_tasks
        await asyncio.sleep(0)  # the queued discard callback is now a no-op

    async def test_flush_all_reports_a_finished_flush_that_failed(self, obs_instance):
        """A flush task that already failed when ``flush_all`` looks is still
        reported, exactly once, as a waited-on failure would be. Skipping
        finished tasks (so the wait always yields) must not leave the error to
        asyncio's "exception was never retrieved" handler."""

        async def _failed_flush() -> None:
            raise OSError("unlink failed")

        task = asyncio.get_running_loop().create_task(_failed_flush())
        obs_instance._flush_tasks.add(task)
        task.add_done_callback(obs_instance._discard_flush_task)
        await asyncio.sleep(0)
        assert task.done()
        assert task in obs_instance._flush_tasks

        with mock.patch.object(obs_module.logging, "warning") as log_warning:
            await AtlanObservability.flush_all()

        failures = [
            c
            for c in log_warning.call_args_list
            if c.args == ("Observability batch flush failed",)
        ]
        assert len(failures) == 1
        assert failures[0].kwargs["exc_info"][1] is task.exception()
        assert not obs_instance._flush_tasks


class TestPeriodicFlushSurvivesErrors:
    async def test_failed_flush_does_not_stop_periodic_flushing(self, obs_instance):
        """A flush that raises is logged and the next interval flushes again.
        The ``try`` used to wrap the whole loop, so one error ended periodic
        flushing for the life of the process."""
        obs_instance._flush_interval = 0
        calls = 0
        third_call = asyncio.Event()

        async def _flaky_flush(force=False):
            nonlocal calls
            calls += 1
            if calls == 3:
                third_call.set()
            if calls == 1:
                raise RuntimeError("store down")

        with mock.patch.object(obs_instance, "_flush_buffer", side_effect=_flaky_flush):
            task = asyncio.get_running_loop().create_task(
                obs_instance._periodic_flush()
            )
            await asyncio.wait_for(third_call.wait(), timeout=5)
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

        assert calls >= 3


class TestStoreStateLockAfterFork:
    """A forked child must not inherit ``_store_state_lock`` held by a parent
    thread that no longer exists in it: its restarted flushes would block on
    their next store resolution forever."""

    def test_child_gets_a_fresh_store_state_lock(self):
        from application_sdk.observability import background_loop

        assert obs_module._reset_store_state_lock_after_fork in (
            background_loop._after_fork_resets
        )

        inherited = obs_module._store_state_lock
        # The state a fork can leave behind: held, with no owner to release it.
        inherited.acquire()
        try:
            obs_module._reset_store_state_lock_after_fork()
            store = mock.MagicMock(name="store")
            resolved: list[Any] = []
            worker = threading.Thread(
                target=lambda: resolved.append(
                    obs_module._store_or_none("objectstore", lambda: store)
                ),
                daemon=True,
            )
            worker.start()
            worker.join(timeout=5)
            assert not worker.is_alive(), (
                "store resolution blocked on the inherited lock"
            )
            assert resolved == [store]
        finally:
            inherited.release()


class TestResetStopsDroppedSinks:
    """``_reset_for_testing`` stops the flush work of every sink it drops.

    ``_patched_sink`` patches ``upload_file`` for the whole process, so any
    sink still flushing inside a test's patch window delivers into that test's
    sink. A reset that only forgot the instances left their periodic flushes
    running on the shared loop: a metrics batch from an earlier test, with no
    ``message`` key, reached a later test's sink.
    """

    @pytest.fixture
    def own_loop(self, monkeypatch) -> Iterator[ObservabilityLoop]:
        """A private observability loop, so the process-wide one is untouched."""
        loop = ObservabilityLoop()
        monkeypatch.setattr(obs_module, "observability_loop", loop)
        try:
            yield loop
        finally:
            loop.shutdown(timeout=5)
            AtlanObservability._reset_for_testing()

    @staticmethod
    def _stray(tmp_path, batch_size: int = 1000) -> _ConcreteObs:
        return _ConcreteObs(
            batch_size=batch_size,
            flush_interval=60,
            data_dir=str(tmp_path / "stray"),
            file_name=METRICS_FILE_NAME,
        )

    @staticmethod
    def _metric(name: str) -> dict[str, Any]:
        # Metrics-shaped: no ``message`` key, like the batch that leaked.
        return {
            "timestamp": datetime(2025, 6, 15, 10, 30, 0, tzinfo=UTC).timestamp(),
            "metric_name": name,
        }

    def test_dropped_sinks_periodic_flush_never_reaches_a_later_sink(
        self, own_loop, tmp_path
    ):
        import msgspec

        AtlanObservability._reset_for_testing()
        stray = self._stray(tmp_path)
        # Short, so a flush still running after the reset lands in the window
        # below many times over.
        stray._flush_interval = 0.01  # type: ignore[assignment]
        delivered: list[dict[str, Any]] = []
        reached = threading.Event()

        async def _upload(key, local_path, store=None, **_kw):
            with gzip.open(local_path, "rb") as fh:
                delivered.extend(
                    msgspec.json.decode(line) for line in fh if line.strip()
                )
            reached.set()

        # Every sink's store, not one instance's: the stray must be able to
        # reach the later patch window if its flush survives the reset.
        with ExitStack() as patches:
            for p in _patched_sink(AtlanObservability, _upload):
                patches.enter_context(p)
            handle = stray._start_periodic_flush()
            assert handle is not None
            # Precondition: inside a patch window, this sink's periodic flush
            # does reach the patched store.
            with stray._buffer_lock:
                stray._buffer.append(self._metric("before"))
            assert reached.wait(30)

        with stray._buffer_lock:
            stray._buffer.append(self._metric("pending"))
        AtlanObservability._reset_for_testing()
        assert handle.done(), "the dropped sink's periodic flush is still running"

        delivered.clear()
        reached.clear()
        with ExitStack() as patches:
            for p in _patched_sink(AtlanObservability, _upload):
                patches.enter_context(p)
            # A record that reaches the dropped sink after the reset, e.g.
            # from code still holding a reference to it.
            with stray._buffer_lock:
                stray._buffer.append(self._metric("after"))
            # Twenty of the stray's flush intervals.
            reached.wait(0.2)
        assert delivered == []

    def test_reset_cancels_a_dropped_sinks_batch_flush_on_another_loop(
        self, own_loop, tmp_path
    ):
        """A batch flush ``add_record`` started on a loop running on another
        thread is cancelled and waited for: it never finishes its upload, and
        its half-written partition is deleted."""
        AtlanObservability._reset_for_testing()
        stray = self._stray(tmp_path, batch_size=1)
        upload_started = threading.Event()
        finished: list[str] = []

        async def _upload(key, local_path, store=None, **_kw):
            upload_started.set()
            await asyncio.sleep(3600)  # a stalled store
            finished.append(key)

        async def _add() -> None:
            stray.add_record(self._metric("inflight"))

        with ExitStack() as patches:
            for p in _patched_sink(AtlanObservability, _upload):
                patches.enter_context(p)
            submitted = own_loop.submit(_add())
            assert submitted is not None
            submitted.result(timeout=30)
            assert upload_started.wait(30)
            with stray._buffer_lock:
                (task,) = stray._flush_tasks

            AtlanObservability._reset_for_testing()

            assert task.done(), "the dropped sink's batch flush is still uploading"
            assert task.cancelled()
        assert finished == []
        assert not list((tmp_path / "stray").rglob("*.json.gz"))

    async def test_reset_on_the_flush_tasks_own_loop_cancels_without_waiting(
        self, tmp_path
    ):
        """Called on the loop that owns a batch flush, the reset cannot wait
        for it (the flush only runs once the caller yields), so it cancels it
        and returns at once instead of blocking its own loop."""
        AtlanObservability._reset_for_testing()
        stray = self._stray(tmp_path, batch_size=1)
        upload_started = asyncio.Event()

        async def _upload(key, local_path, store=None, **_kw):
            upload_started.set()
            await asyncio.sleep(3600)  # a stalled store

        try:
            with ExitStack() as patches:
                for p in _patched_sink(AtlanObservability, _upload):
                    patches.enter_context(p)
                stray.add_record(self._metric("inflight"))
                await asyncio.wait_for(upload_started.wait(), timeout=30)
                with stray._buffer_lock:
                    (task,) = stray._flush_tasks

                AtlanObservability._reset_for_testing()

                await asyncio.wait({task}, timeout=30)
                assert task.cancelled()
        finally:
            AtlanObservability._reset_for_testing()

    def test_reset_cancels_a_batch_flush_started_while_it_stops_the_others(
        self, own_loop, tmp_path
    ):
        """A batch flush ``add_record`` starts while the reset is stopping the
        sink's earlier ones is stopped too, not left uploading past the reset.
        Here the record arrives from the first flush's cancellation, the
        window between the reset's look at the sink and its return."""
        AtlanObservability._reset_for_testing()
        stray = self._stray(tmp_path, batch_size=1)
        upload_started = threading.Event()
        late_tasks: list[asyncio.Task[None]] = []

        async def _upload(key, local_path, store=None, **_kw):
            upload_started.set()
            try:
                await asyncio.sleep(3600)  # a stalled store
            except asyncio.CancelledError:
                if not late_tasks:
                    with stray._buffer_lock:
                        before = set(stray._flush_tasks)
                    stray.add_record(self._metric("late"))
                    with stray._buffer_lock:
                        late_tasks.extend(stray._flush_tasks - before)
                raise

        async def _add() -> None:
            stray.add_record(self._metric("inflight"))

        with ExitStack() as patches:
            for p in _patched_sink(AtlanObservability, _upload):
                patches.enter_context(p)
            submitted = own_loop.submit(_add())
            assert submitted is not None
            submitted.result(timeout=30)
            assert upload_started.wait(30)

            AtlanObservability._reset_for_testing()

            assert len(late_tasks) == 1, "the late record started no batch flush"
            assert late_tasks[0].done(), "a batch flush started mid-reset escaped it"

    def test_reset_clears_a_class_flush_guard_set_without_a_flush(
        self, own_loop, tmp_path
    ):
        """An adaptor built after the loop shut down records its flush as
        started though ``_start_periodic_flush`` returned no handle. The reset
        clears that guard, so the next adaptor of the class starts a flush."""

        class _Adaptor(_ConcreteObs):
            def __init__(self, data_dir: str) -> None:
                super().__init__(
                    batch_size=1000,
                    flush_interval=60,
                    data_dir=data_dir,
                    file_name=METRICS_FILE_NAME,
                )
                self._ensure_periodic_flush()

        AtlanObservability._reset_for_testing()
        own_loop.shutdown(timeout=5)
        adaptor = _Adaptor(str(tmp_path / "late"))
        assert adaptor._periodic_flush_task is None
        assert AtlanObservability._periodic_flush_owners.get(_Adaptor) is adaptor

        AtlanObservability._reset_for_testing()

        assert _Adaptor not in AtlanObservability._periodic_flush_owners


class TestEnsurePeriodicFlush:
    """``_ensure_periodic_flush`` claims the class under its lock, then starts
    the flush with the lock released (FND-4918).

    Starting calls overridable methods and, on failure, logging handlers the
    process installed. Held across them, the lock hung any of them that built
    another sink: that sink's own call waited on this thread's lock for good.
    """

    @pytest.fixture
    def own_loop(self, monkeypatch) -> Iterator[ObservabilityLoop]:
        """A private observability loop, so the process-wide one is untouched."""
        AtlanObservability._reset_for_testing()
        loop = ObservabilityLoop()
        monkeypatch.setattr(obs_module, "observability_loop", loop)
        try:
            yield loop
        finally:
            AtlanObservability._reset_for_testing()
            loop.shutdown(timeout=5)

    @staticmethod
    def _build_off_thread(build) -> None:
        """Run *build* on a daemon thread; fail if it is still running at 10s."""
        errors: list[BaseException] = []

        def run() -> None:
            try:
                build()
            except BaseException as exc:  # noqa: BLE001 — re-raised on the test thread
                errors.append(exc)

        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        thread.join(timeout=10)
        assert not thread.is_alive(), "building a sink hung on the flush lock"
        if errors:
            raise errors[0]

    def test_a_sink_built_while_the_flush_starts_does_not_hang(
        self, own_loop, tmp_path
    ):
        built: list[_ConcreteObs] = []

        class _Nesting(_ConcreteObs):
            def __init__(self, data_dir: str) -> None:
                super().__init__(
                    batch_size=1000,
                    flush_interval=60,
                    data_dir=data_dir,
                    file_name=METRICS_FILE_NAME,
                )
                built.append(self)
                self._ensure_periodic_flush()

            def _start_periodic_flush(self):
                if len(built) == 1:
                    _Nesting(str(tmp_path / "inner"))
                return super()._start_periodic_flush()

        self._build_off_thread(lambda: _Nesting(str(tmp_path / "outer")))

        outer, inner = built
        assert AtlanObservability._periodic_flush_owners.get(_Nesting) is outer
        assert outer._periodic_flush_task is not None
        assert inner._periodic_flush_task is None, "a second flush was started"

    def test_a_sink_built_by_a_log_handler_on_failure_does_not_hang(
        self, own_loop, tmp_path
    ):
        built: list[_ConcreteObs] = []

        class _Failing(_ConcreteObs):
            def __init__(self, data_dir: str) -> None:
                super().__init__(
                    batch_size=1000,
                    flush_interval=60,
                    data_dir=data_dir,
                    file_name=METRICS_FILE_NAME,
                )
                built.append(self)
                self._ensure_periodic_flush()

            def _start_periodic_flush(self):
                raise RuntimeError("loop unavailable")

        def build_on_log(*_args: Any, **_kwargs: Any) -> None:
            if len(built) == 1:
                _Failing(str(tmp_path / "from-handler"))

        with mock.patch.object(obs_module.logging, "warning", build_on_log):
            self._build_off_thread(lambda: _Failing(str(tmp_path / "first")))

        assert len(built) == 2
        assert _Failing not in AtlanObservability._periodic_flush_owners, (
            "a failed start left the class claimed; no later sink would retry"
        )

    def test_a_reset_during_the_start_stops_the_new_flush(self, own_loop, tmp_path):
        """The reset finds no handle to stop yet; the flush it would have
        missed is stopped when its start returns."""
        started: list[Any] = []

        class _ResetMidStart(_ConcreteObs):
            def __init__(self, data_dir: str) -> None:
                super().__init__(
                    batch_size=1000,
                    flush_interval=60,
                    data_dir=data_dir,
                    file_name=METRICS_FILE_NAME,
                )
                self._ensure_periodic_flush()

            def _start_periodic_flush(self):
                type(self)._stop_class_flushes_for_testing()
                handle = super()._start_periodic_flush()
                started.append(handle)
                return handle

        sink = _ResetMidStart(str(tmp_path))

        (handle,) = started
        assert handle is not None, "no flush was started: vacuous"
        assert handle.wait(timeout=10), "the flush outlived the reset"
        assert sink._periodic_flush_task is None
        assert _ResetMidStart not in AtlanObservability._periodic_flush_owners

    def test_a_fork_mid_start_leaves_the_class_free_to_start_a_flush(
        self, own_loop, tmp_path
    ):
        """A claim with no handle (the fork caught its sink mid-start) is
        released in the child, so the class's next sink starts a flush."""

        class _Claimed(_ConcreteObs):
            def __init__(self, data_dir: str) -> None:
                super().__init__(
                    batch_size=1000,
                    flush_interval=60,
                    data_dir=data_dir,
                    file_name=METRICS_FILE_NAME,
                )

        stuck = _Claimed(str(tmp_path / "stuck"))
        AtlanObservability._periodic_flush_owners[_Claimed] = stuck
        assert stuck._periodic_flush_task is None

        AtlanObservability._restart_periodic_flushes_after_fork()

        assert _Claimed not in AtlanObservability._periodic_flush_owners
        fresh = _Claimed(str(tmp_path / "fresh"))
        fresh._ensure_periodic_flush()
        assert AtlanObservability._periodic_flush_owners.get(_Claimed) is fresh
        assert fresh._periodic_flush_task is not None
