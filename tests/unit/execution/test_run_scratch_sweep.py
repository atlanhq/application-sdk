"""FND-5451: a worker removes a closed run's scratch directory on its own disk.

``cleanup_files`` removes the run scratch directory only on the worker it runs
on, and not at all when the run is terminated or times out. Every other worker
that ran one of the run's tasks keeps whatever the run wrote there — raw
records, skip files, downloaded inputs — unless its run-state sweeper removes
it once the run has closed, and only once nothing of the run still runs there.
"""

from __future__ import annotations

import asyncio
import os
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from unittest import mock

import pytest
from temporalio.client import WorkflowExecutionStatus

from application_sdk import constants
from application_sdk._runtime import run_holds
from application_sdk.app import base as app_base
from application_sdk.app._run_scratch import run_scratch_dir
from application_sdk.contracts.base import Input, Output
from application_sdk.execution._temporal import credential_sweep

_APP = "scratch-sweep-app"


def _reset() -> None:
    with app_base._app_state_lock:
        app_base._app_state.clear()
        app_base._runs_on_worker.clear()
    with run_holds._lock:
        run_holds._holds.clear()
        run_holds._generations.clear()


@pytest.fixture(autouse=True)
def _isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """A private TEMPORARY_PATH and empty run registries."""
    temp_root = tmp_path / "tmp"
    temp_root.mkdir()
    monkeypatch.setattr(constants, "TEMPORARY_PATH", str(temp_root))
    _reset()
    yield temp_root
    _reset()


def _temporal(statuses: dict[str, WorkflowExecutionStatus]) -> mock.Mock:
    """A Temporal client whose describe() answers per run_id."""

    def get_workflow_handle(workflow_id: str, *, run_id: str) -> mock.Mock:
        handle = mock.Mock()
        handle.describe = mock.AsyncMock(
            return_value=mock.Mock(status=statuses[run_id])
        )
        return handle

    client = mock.Mock()
    client.get_workflow_handle = mock.Mock(side_effect=get_workflow_handle)
    return client


def _scratch_with_untracked_file(workflow_id: str, run_id: str) -> Path:
    """The run's scratch dir holding a raw file no FileReference tracks."""
    scratch = Path(run_scratch_dir(_APP, workflow_id, run_id))
    (scratch / "raw" / "table").mkdir(parents=True)
    (scratch / "raw" / "table" / "records.json").write_text('{"secret": 1}')
    return scratch


@contextmanager
def _held_elsewhere(run: tuple[str, str]) -> Iterator[None]:
    """A hold taken by an attempt in another task, as the sweeper sees one.

    Not ``holding_run``: that also makes *run* the current run of this task,
    so the sweeper's own offloaded checks would take holds of their own.
    """
    run_holds.acquire(run)
    try:
        yield
    finally:
        run_holds.release(run)


def _note(run: tuple[str, str], *, cleanup: bool = True) -> None:
    app_base._note_run_on_worker(run, _APP, cleanup=cleanup)


_CLOSED = WorkflowExecutionStatus.TERMINATED
_OPEN = WorkflowExecutionStatus.RUNNING


class TestClosedRunScratchDirIsRemoved:
    async def test_untracked_files_go_with_a_closed_run(self) -> None:
        done = _scratch_with_untracked_file("wf-a", "run-done")
        live = _scratch_with_untracked_file("wf-b", "run-live")
        _note(("wf-a", "run-done"))
        _note(("wf-b", "run-live"))

        await credential_sweep.sweep_closed_runs(
            _temporal({"run-done": _CLOSED, "run-live": _OPEN})
        )

        assert not done.exists()
        assert live.exists()
        assert app_base._runs_with_app_state() == [("wf-b", "run-live")]

    async def test_other_runs_of_the_same_workflow_are_kept(self) -> None:
        done = _scratch_with_untracked_file("wf-a", "run-1")
        sibling = _scratch_with_untracked_file("wf-a", "run-2")
        _note(("wf-a", "run-1"))

        await app_base._release_run_state(("wf-a", "run-1"))

        assert not done.exists()
        assert sibling.exists()

    async def test_a_run_without_a_run_id_never_removes_the_workflow_dir(
        self,
    ) -> None:
        sibling = _scratch_with_untracked_file("wf-a", "run-other")
        _note(("wf-a", ""))

        await app_base._release_run_state(("wf-a", ""))

        assert sibling.exists()
        assert app_base._runs_with_app_state() == []

    @pytest.mark.skipif(os.name == "nt", reason="symlinks need privileges on Windows")
    async def test_a_scratch_dir_symlinked_outside_is_not_followed(
        self, tmp_path: Path
    ) -> None:
        outside = tmp_path / "outside"
        outside.mkdir()
        (outside / "keep.txt").write_text("not the run's")
        scratch = Path(run_scratch_dir(_APP, "wf-a", "run-done"))
        scratch.parent.mkdir(parents=True)
        scratch.symlink_to(outside, target_is_directory=True)
        _note(("wf-a", "run-done"))

        await app_base._release_run_state(("wf-a", "run-done"))

        assert (outside / "keep.txt").exists()
        assert app_base._runs_with_app_state() == []

    async def test_a_missing_scratch_dir_is_nothing_to_do(self) -> None:
        _note(("wf-a", "run-done"))

        await app_base._release_run_state(("wf-a", "run-done"))

        assert app_base._runs_with_app_state() == []


class TestRunPinnedCleanupFlag:
    """F-5cc01c: the run's pinned cleanup flag decides, not this pod's env."""

    async def test_a_run_pinned_cleanup_off_keeps_its_scratch_dir(self) -> None:
        scratch = _scratch_with_untracked_file("wf-a", "run-done")
        _note(("wf-a", "run-done"), cleanup=False)

        await credential_sweep.sweep_closed_runs(_temporal({"run-done": _CLOSED}))

        assert scratch.exists()
        assert app_base._runs_with_app_state() == []

    async def test_one_task_with_cleanup_off_keeps_the_dir_for_the_run(self) -> None:
        scratch = _scratch_with_untracked_file("wf-a", "run-done")
        _note(("wf-a", "run-done"), cleanup=True)
        _note(("wf-a", "run-done"), cleanup=False)

        await app_base._release_run_state(("wf-a", "run-done"))

        assert scratch.exists()

    async def test_a_run_pinned_on_is_cleaned_on_a_pod_with_cleanup_off(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("APPLICATION_SDK_ENABLE_CLEANUP_INTERCEPTOR", "false")
        scratch = _scratch_with_untracked_file("wf-a", "run-done")
        _note(("wf-a", "run-done"), cleanup=True)

        await app_base._release_run_state(("wf-a", "run-done"))

        assert not scratch.exists()


def _track_file(run: tuple[str, str], path: Path) -> None:
    """Seed *run*'s slot with a tracked ref to *path* and its sidecar."""
    from application_sdk.constants import TRACKED_FILE_REFS_KEY
    from application_sdk.contracts.types import FileReference

    path.write_bytes(b"rows")
    Path(f"{path}.sha256").write_text("abc")
    with app_base._app_state_lock:
        app_base._app_state[run] = {
            TRACKED_FILE_REFS_KEY: {FileReference(local_path=str(path))}
        }


class TestTrackedFilesFollowTheRunsPinnedFlag:
    """FND-6141: a closed run's tracked local files follow the run's pinned
    cleanup flag, as its scratch directory does, not the releasing pod's env."""

    async def test_a_run_pinned_off_keeps_its_tracked_files_on_a_pod_with_cleanup_on(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("APPLICATION_SDK_ENABLE_CLEANUP_INTERCEPTOR", "true")
        tracked = tmp_path / "part-0.parquet"
        _track_file(("wf-a", "run-done"), tracked)
        _note(("wf-a", "run-done"), cleanup=False)

        await credential_sweep.sweep_closed_runs(_temporal({"run-done": _CLOSED}))

        assert tracked.exists()
        assert Path(f"{tracked}.sha256").exists()
        assert app_base._runs_with_app_state() == []

    async def test_a_run_pinned_on_loses_its_tracked_files_on_a_pod_with_cleanup_off(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("APPLICATION_SDK_ENABLE_CLEANUP_INTERCEPTOR", "false")
        tracked = tmp_path / "part-0.parquet"
        _track_file(("wf-a", "run-done"), tracked)
        _note(("wf-a", "run-done"), cleanup=True)

        await app_base._release_run_state(("wf-a", "run-done"))

        assert not tracked.exists()
        assert not Path(f"{tracked}.sha256").exists()

    async def test_one_task_pinned_off_keeps_the_runs_tracked_files(
        self, tmp_path: Path
    ) -> None:
        tracked = tmp_path / "part-0.parquet"
        _track_file(("wf-a", "run-done"), tracked)
        _note(("wf-a", "run-done"), cleanup=True)
        _note(("wf-a", "run-done"), cleanup=False)

        await app_base._release_run_state(("wf-a", "run-done"))

        assert tracked.exists()

    @pytest.mark.parametrize(("env", "kept"), [("true", False), ("false", True)])
    async def test_a_slot_no_task_noted_falls_back_to_the_pods_env(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, env: str, kept: bool
    ) -> None:
        monkeypatch.setenv("APPLICATION_SDK_ENABLE_CLEANUP_INTERCEPTOR", env)
        tracked = tmp_path / "part-0.parquet"
        _track_file(("wf-a", "run-done"), tracked)

        await app_base._release_run_state(("wf-a", "run-done"))

        assert tracked.exists() is kept


class TestInternalMarkerStaysOutOfAppState:
    """F-4828b8 / F-21ff50: app keys never collide with the run marker."""

    async def test_an_app_key_named_like_the_old_marker_is_app_state(self) -> None:
        scratch = _scratch_with_untracked_file("wf-a", "run-live")
        closer = mock.AsyncMock()
        value = mock.Mock(aclose=closer)
        _note(("wf-a", "run-live"))
        with app_base._app_state_lock:
            app_base._app_state[("wf-a", "run-live")] = {"_run_app_name": value}
        temporal = _temporal({"run-live": _OPEN})

        await credential_sweep.sweep_closed_runs(temporal)

        # Open run with app state: asked about, nothing dropped or closed.
        temporal.get_workflow_handle.assert_called_once()
        assert app_base._app_state[("wf-a", "run-live")] == {"_run_app_name": value}
        closer.assert_not_awaited()

        await app_base._release_run_state(("wf-a", "run-live"))

        closer.assert_awaited_once()
        assert not scratch.exists()  # named by the marker, not the app's value


class TestSweeperSkipsRunsWithNothingToRelease:
    async def test_a_run_with_no_scratch_dir_is_forgotten_without_asking_temporal(
        self,
    ) -> None:
        _note(("wf-a", "run-live"))
        temporal = _temporal({"run-live": _OPEN})

        await credential_sweep.sweep_closed_runs(temporal)

        temporal.get_workflow_handle.assert_not_called()
        assert app_base._runs_with_app_state() == []

    async def test_a_run_with_a_scratch_dir_is_asked_about_and_kept_while_open(
        self,
    ) -> None:
        scratch = _scratch_with_untracked_file("wf-a", "run-live")
        _note(("wf-a", "run-live"))
        temporal = _temporal({"run-live": _OPEN})

        await credential_sweep.sweep_closed_runs(temporal)

        temporal.get_workflow_handle.assert_called_once()
        assert scratch.exists()
        assert app_base._runs_with_app_state() == [("wf-a", "run-live")]

    async def test_a_run_with_app_state_is_asked_about(self) -> None:
        _note(("wf-a", "run-live"))
        with app_base._app_state_lock:
            app_base._app_state[("wf-a", "run-live")] = {"client": object()}
        temporal = _temporal({"run-live": _OPEN})

        await credential_sweep.sweep_closed_runs(temporal)

        temporal.get_workflow_handle.assert_called_once()
        assert app_base._runs_with_app_state() == [("wf-a", "run-live")]

    async def test_a_run_whose_scratch_is_kept_is_forgotten_without_asking(
        self,
    ) -> None:
        scratch = _scratch_with_untracked_file("wf-a", "run-live")
        _note(("wf-a", "run-live"), cleanup=False)
        temporal = _temporal({"run-live": _OPEN})

        await credential_sweep.sweep_closed_runs(temporal)

        temporal.get_workflow_handle.assert_not_called()
        assert scratch.exists()
        assert app_base._runs_with_app_state() == []

    async def test_a_held_run_is_not_forgotten(self) -> None:
        _note(("wf-a", "run-live"))
        temporal = _temporal({"run-live": _OPEN})

        with _held_elsewhere(("wf-a", "run-live")):
            await credential_sweep.sweep_closed_runs(temporal)

        assert app_base._runs_with_app_state() == [("wf-a", "run-live")]

    async def test_work_that_starts_or_ends_during_the_disk_check_keeps_the_run(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """F-3cdee0: an attempt that writes the dir and ends mid-check is seen."""
        run = ("wf-a", "run-live")
        _note(run)
        real_run_in_thread = app_base.run_in_thread

        async def _attempt_runs_meanwhile(func: Any, *args: Any) -> Any:
            answer = await real_run_in_thread(func, *args)
            with run_holds.holding_run(run):
                _scratch_with_untracked_file(*run)
            return answer

        monkeypatch.setattr(app_base, "run_in_thread", _attempt_runs_meanwhile)

        assert await app_base._drop_run_if_nothing_to_release(run) is False
        assert app_base._runs_with_app_state() == [run]


class TestHeldRunsAreNotSweptFromUnderTheirWork:
    """F-1757c8 / F-14b485: nothing is deleted while the run still runs here."""

    async def test_a_closed_run_with_an_attempt_still_running_is_deferred(
        self,
    ) -> None:
        run = ("wf-a", "run-done")
        scratch = _scratch_with_untracked_file(*run)
        _note(run)
        temporal = _temporal({"run-done": _CLOSED})

        with _held_elsewhere(run):
            await credential_sweep.sweep_closed_runs(temporal)
            assert scratch.exists()
            assert app_base._runs_with_app_state() == [run]

        await credential_sweep.sweep_closed_runs(temporal)

        assert not scratch.exists()
        assert app_base._runs_with_app_state() == []

    async def test_a_stranded_thread_holds_its_run_after_the_attempt_ends(
        self,
    ) -> None:
        from application_sdk._runtime.offload import run_in_thread

        run = ("wf-a", "run-done")
        scratch = _scratch_with_untracked_file(*run)
        _note(run)
        temporal = _temporal({"run-done": _CLOSED})
        started, finish = threading.Event(), threading.Event()

        def _blocking_write() -> None:
            started.set()
            finish.wait(5)
            (scratch / "late.json").write_text("{}")

        with run_holds.holding_run(run):
            call = asyncio.create_task(run_in_thread(_blocking_write))
            await asyncio.to_thread(started.wait, 5)
            call.cancel()  # the attempt is cancelled; its thread runs on
            with pytest.raises(asyncio.CancelledError):
                await call

        await credential_sweep.sweep_closed_runs(temporal)
        assert scratch.exists()  # the stranded thread still holds the run

        finish.set()
        for _ in range(100):
            if run_holds.snapshot(run)[0] == 0:
                break
            await asyncio.sleep(0.01)
        await credential_sweep.sweep_closed_runs(temporal)

        assert not scratch.exists()
        assert app_base._runs_with_app_state() == []


class _FailIn(Input, allow_unbounded_fields=True):
    pass


class _FailOut(Output, allow_unbounded_fields=True):
    pass


class TestRunWithOnlyAFailedAttemptHere:
    async def test_failed_attempts_scratch_is_removed_once_the_run_closes(
        self,
    ) -> None:
        """The real activity wrapper records the run before the body runs.

        The task writes raw rows into ``run_temp_dir()`` and fails, so nothing
        is tracked on success. The sweeper must still see the run and remove
        its scratch directory once Temporal reports it closed. A sweep that
        lands mid-attempt finds the run held and leaves it alone.
        """
        import application_sdk.execution._temporal.activities as act_mod
        from application_sdk.app.base import App
        from application_sdk.app.registry import TaskRegistry
        from application_sdk.app.task import task
        from application_sdk.execution._temporal.activity_utils import run_temp_dir

        run = ("wf-failed", "run-failed")
        written: list[Path] = []
        forgotten_mid_attempt: list[bool] = []

        class _ScratchFailsHereApp(App):
            @task(timeout_seconds=60, retry_max_attempts=1)
            async def extract(self, input: _FailIn) -> _FailOut:
                forgotten_mid_attempt.append(
                    await app_base._drop_run_if_nothing_to_release(run)
                )
                raw = Path(run_temp_dir()) / "raw" / "records.json"
                raw.parent.mkdir(parents=True)
                raw.write_text('{"row": 1}')
                written.append(raw)
                raise RuntimeError("source dropped the connection")

            async def run(self, input: _FailIn) -> _FailOut:
                return await self.extract(input)

        app_name = _ScratchFailsHereApp._app_name
        meta = next(
            t
            for t in TaskRegistry.get_instance().get_tasks_for_app(app_name)
            if t.name == "extract"
        )
        activity_fn = act_mod.create_activity_from_task(meta)
        ctx = act_mod.TaskContext(
            app_name=app_name,
            task_name="extract",
            run_id="run-failed",
            heartbeat_timeout_seconds=None,
            auto_heartbeat_seconds=None,
            cleanup_enabled=True,
        )
        info = mock.MagicMock(workflow_id="wf-failed", workflow_run_id="run-failed")
        with (
            mock.patch.object(act_mod.activity, "info", return_value=info),
            mock.patch(
                "application_sdk.infrastructure.context.get_infrastructure",
                return_value=None,
            ),
            run_holds.holding_run(run),  # what the run-hold interceptor does
        ):
            with pytest.raises(Exception, match="source dropped the connection"):
                await activity_fn(ctx, _FailIn())

        assert forgotten_mid_attempt == [False]
        assert written and written[0].exists()
        scratch = Path(run_scratch_dir(app_name, *run))
        assert written[0].is_relative_to(scratch)
        assert app_base._runs_with_app_state() == [run]

        await credential_sweep.sweep_closed_runs(
            _temporal({"run-failed": WorkflowExecutionStatus.FAILED})
        )

        assert not scratch.exists()
        assert app_base._runs_with_app_state() == []

    @pytest.mark.parametrize(
        ("pinned", "env", "keeps"),
        [(False, "true", True), (True, "false", False), (None, "false", True)],
    )
    async def test_the_wrapper_records_the_runs_pinned_cleanup(
        self,
        monkeypatch: pytest.MonkeyPatch,
        pinned: bool | None,
        env: str,
        keeps: bool,
    ) -> None:
        import application_sdk.execution._temporal.activities as act_mod
        from application_sdk.app.base import App
        from application_sdk.app.registry import TaskRegistry
        from application_sdk.app.task import task

        monkeypatch.setenv("APPLICATION_SDK_ENABLE_CLEANUP_INTERCEPTOR", env)

        class _PinnedCleanupApp(App):
            @task(timeout_seconds=60)
            async def noop(self, input: _FailIn) -> _FailOut:
                return _FailOut()

            async def run(self, input: _FailIn) -> _FailOut:
                return await self.noop(input)

        name = f"{_PinnedCleanupApp._app_name}"
        meta = next(
            t
            for t in TaskRegistry.get_instance().get_tasks_for_app(name)
            if t.name == "noop"
        )
        ctx = act_mod.TaskContext(
            app_name=name,
            task_name="noop",
            run_id="run-p",
            heartbeat_timeout_seconds=None,
            auto_heartbeat_seconds=None,
            cleanup_enabled=pinned,
        )
        info = mock.MagicMock(workflow_id="wf-p", workflow_run_id="run-p")
        with (
            mock.patch.object(act_mod.activity, "info", return_value=info),
            mock.patch(
                "application_sdk.infrastructure.context.get_infrastructure",
                return_value=None,
            ),
        ):
            await act_mod.create_activity_from_task(meta)(ctx, _FailIn())

        assert app_base._runs_on_worker[("wf-p", "run-p")].keep_local_files is keeps


class TestShutdownKeepsOpenRunsScratch:
    async def test_only_closed_runs_lose_their_scratch_dir_at_shutdown(
        self,
    ) -> None:
        done = _scratch_with_untracked_file("wf-a", "run-done")
        live = _scratch_with_untracked_file("wf-b", "run-live")
        _note(("wf-a", "run-done"))
        _note(("wf-b", "run-live"))

        await credential_sweep.release_all_runs(
            _temporal(
                {
                    "run-done": WorkflowExecutionStatus.COMPLETED,
                    "run-live": _OPEN,
                }
            )
        )

        assert not done.exists()
        assert live.exists()
        assert app_base._runs_with_app_state() == []

    async def test_a_closed_run_still_held_at_shutdown_keeps_its_scratch(
        self,
    ) -> None:
        run = ("wf-a", "run-done")
        scratch = _scratch_with_untracked_file(*run)
        _note(run)

        with _held_elsewhere(run):  # a stranded thread, say
            await credential_sweep.release_all_runs(_temporal({"run-done": _CLOSED}))

        assert scratch.exists()
        assert app_base._runs_with_app_state() == []

    async def test_without_a_client_every_scratch_dir_is_kept(self) -> None:
        scratch = _scratch_with_untracked_file("wf-a", "run-done")
        _note(("wf-a", "run-done"))

        await credential_sweep.release_all_runs()

        assert scratch.exists()
        assert app_base._runs_with_app_state() == []

    async def test_a_run_whose_status_cannot_be_read_keeps_its_scratch_dir(
        self,
    ) -> None:
        scratch = _scratch_with_untracked_file("wf-a", "run-done")
        _note(("wf-a", "run-done"))
        temporal = mock.Mock()
        temporal.get_workflow_handle = mock.Mock(side_effect=ConnectionError("down"))

        await credential_sweep.release_all_runs(temporal)

        assert scratch.exists()
        assert app_base._runs_with_app_state() == []

    async def test_a_status_call_that_hangs_counts_as_open(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(credential_sweep, "_SHUTDOWN_STATUS_TIMEOUT_SECONDS", 0.05)
        scratch = _scratch_with_untracked_file("wf-a", "run-done")
        _note(("wf-a", "run-done"))

        async def _hang() -> None:
            await asyncio.Event().wait()

        handle = mock.Mock()
        handle.describe = mock.AsyncMock(side_effect=_hang)
        temporal = mock.Mock()
        temporal.get_workflow_handle = mock.Mock(return_value=handle)

        await credential_sweep.release_all_runs(temporal)

        assert scratch.exists()
        assert app_base._runs_with_app_state() == []


class TestRunHoldInterceptor:
    """F-b68fa5: the hold spans every activity interceptor, the output one too."""

    async def test_the_run_is_held_for_the_whole_attempt(self) -> None:
        from application_sdk.execution._temporal.interceptors import run_hold

        seen: list[tuple[int, int]] = []
        inner = mock.Mock()

        async def _execute(_input: object) -> str:
            seen.append(run_holds.snapshot(("wf-a", "run-1")))
            raise RuntimeError("boom")

        inner.execute_activity = _execute
        interceptor = run_hold._RunHoldInterceptor().intercept_activity(inner)
        info = mock.Mock(workflow_id="wf-a", workflow_run_id="run-1")

        with mock.patch.object(run_hold.activity, "info", return_value=info):
            with pytest.raises(RuntimeError, match="boom"):
                await interceptor.execute_activity(mock.Mock())

        assert seen[0][0] == 1
        assert run_holds.snapshot(("wf-a", "run-1"))[0] == 0

    def test_it_is_the_outermost_activity_interceptor(self) -> None:
        from temporalio.worker import Interceptor

        from application_sdk.execution._temporal.interceptors.outputs import (
            OutputInterceptor,
        )
        from application_sdk.execution._temporal.interceptors.run_hold import (
            _RunHoldInterceptor,
        )
        from application_sdk.execution._temporal.worker import build_interceptors
        from application_sdk.execution.settings import InterceptorSettings

        chain = build_interceptors(InterceptorSettings(enable_output_interceptor=True))
        activity_interceptors = [
            i
            for i in chain
            if type(i).intercept_activity is not Interceptor.intercept_activity
        ]
        assert isinstance(activity_interceptors[0], _RunHoldInterceptor)
        assert any(isinstance(i, OutputInterceptor) for i in activity_interceptors)


class TestDispatchCarriesThePinnedFlag:
    @pytest.mark.parametrize(
        ("flags", "expected"),
        [
            (None, None),
            ("unpinned", None),
            ("off", False),
            ("on", True),
        ],
    )
    def test_pinned_cleanup(self, flags: str | None, expected: bool | None) -> None:
        from application_sdk.execution._temporal import app_workflow
        from application_sdk.execution._temporal.run_flags import RunFlags

        value = {
            None: None,
            "unpinned": RunFlags(events=True, cleanup=False, pinned=False),
            "off": RunFlags(events=True, cleanup=False),
            "on": RunFlags(events=True, cleanup=True),
        }[flags]
        with mock.patch.object(app_workflow, "current_run_flags", return_value=value):
            assert app_workflow._pinned_cleanup() is expected
