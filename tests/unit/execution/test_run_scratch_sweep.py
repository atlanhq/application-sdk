"""FND-5451: a worker removes a closed run's scratch directory on its own disk.

``cleanup_files`` removes the run scratch directory only on the worker it runs
on, and not at all when the run is terminated or times out. Every other worker
that ran one of the run's tasks keeps whatever the run wrote there — raw
records, skip files, downloaded inputs — unless its run-state sweeper removes
it once the run has closed.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path
from unittest import mock

import pytest
from temporalio.client import WorkflowExecutionStatus

from application_sdk import constants
from application_sdk.app import base as app_base
from application_sdk.app._run_scratch import run_scratch_dir
from application_sdk.contracts.base import Input, Output
from application_sdk.execution._temporal import credential_sweep

_APP = "scratch-sweep-app"


@pytest.fixture(autouse=True)
def _isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """A private TEMPORARY_PATH and an empty app-state registry."""
    temp_root = tmp_path / "tmp"
    temp_root.mkdir()
    monkeypatch.setattr(constants, "TEMPORARY_PATH", str(temp_root))
    with app_base._app_state_lock:
        app_base._app_state.clear()
    yield temp_root
    with app_base._app_state_lock:
        app_base._app_state.clear()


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


class TestClosedRunScratchDirIsRemoved:
    async def test_untracked_files_go_with_a_closed_runs_slot(self) -> None:
        done = _scratch_with_untracked_file("wf-a", "run-done")
        live = _scratch_with_untracked_file("wf-b", "run-live")
        app_base._note_run_on_worker(("wf-a", "run-done"), _APP)
        app_base._note_run_on_worker(("wf-b", "run-live"), _APP)

        await credential_sweep.sweep_closed_runs(
            _temporal(
                {
                    "run-done": WorkflowExecutionStatus.TERMINATED,
                    "run-live": WorkflowExecutionStatus.RUNNING,
                }
            )
        )

        assert not done.exists()
        assert live.exists()
        assert app_base._runs_with_app_state() == [("wf-b", "run-live")]

    async def test_other_runs_of_the_same_workflow_are_kept(self) -> None:
        done = _scratch_with_untracked_file("wf-a", "run-1")
        sibling = _scratch_with_untracked_file("wf-a", "run-2")
        app_base._note_run_on_worker(("wf-a", "run-1"), _APP)

        await app_base._release_run_state(("wf-a", "run-1"))

        assert not done.exists()
        assert sibling.exists()

    async def test_scratch_dir_stays_when_cleanup_is_off(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("APPLICATION_SDK_ENABLE_CLEANUP_INTERCEPTOR", "false")
        scratch = _scratch_with_untracked_file("wf-a", "run-done")
        app_base._note_run_on_worker(("wf-a", "run-done"), _APP)

        await app_base._release_run_state(("wf-a", "run-done"))

        assert scratch.exists()
        assert app_base._runs_with_app_state() == []

    async def test_a_run_without_a_run_id_never_removes_the_workflow_dir(
        self,
    ) -> None:
        sibling = _scratch_with_untracked_file("wf-a", "run-other")
        app_base._note_run_on_worker(("wf-a", ""), _APP)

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
        app_base._note_run_on_worker(("wf-a", "run-done"), _APP)

        await app_base._release_run_state(("wf-a", "run-done"))

        assert (outside / "keep.txt").exists()
        assert app_base._runs_with_app_state() == []

    async def test_a_missing_scratch_dir_is_nothing_to_do(self) -> None:
        app_base._note_run_on_worker(("wf-a", "run-done"), _APP)

        await app_base._release_run_state(("wf-a", "run-done"))

        assert app_base._runs_with_app_state() == []


class _FailIn(Input, allow_unbounded_fields=True):
    pass


class _FailOut(Output, allow_unbounded_fields=True):
    pass


class TestRunWithOnlyAFailedAttemptHere:
    async def test_failed_attempts_scratch_is_removed_once_the_run_closes(
        self,
    ) -> None:
        """The real activity wrapper gives the run a slot before the body runs.

        The task writes raw rows into ``run_temp_dir()`` and fails, so nothing
        is tracked on success. The sweeper must still see the run and remove
        its scratch directory once Temporal reports it closed.

        A sweep that lands mid-attempt, before the task has written anything,
        drops the slot without asking Temporal; the wrapper notes the run
        again when the attempt ends, so the directory written after that
        sweep is still found.
        """
        import application_sdk.execution._temporal.activities as act_mod
        from application_sdk.app.base import App
        from application_sdk.app.registry import TaskRegistry
        from application_sdk.app.task import task
        from application_sdk.execution._temporal.activity_utils import run_temp_dir

        written: list[Path] = []
        dropped_mid_attempt: list[bool] = []

        class _ScratchFailsHereApp(App):
            @task(timeout_seconds=60, retry_max_attempts=1)
            async def extract(self, input: _FailIn) -> _FailOut:
                dropped_mid_attempt.append(
                    await app_base._drop_slot_if_nothing_to_release(
                        ("wf-failed", "run-failed")
                    )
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
        )
        info = mock.MagicMock(workflow_id="wf-failed", workflow_run_id="run-failed")
        with (
            mock.patch.object(act_mod.activity, "info", return_value=info),
            mock.patch(
                "application_sdk.infrastructure.context.get_infrastructure",
                return_value=None,
            ),
        ):
            with pytest.raises(Exception, match="source dropped the connection"):
                await activity_fn(ctx, _FailIn())

        assert dropped_mid_attempt == [True]
        assert written and written[0].exists()
        scratch = Path(run_scratch_dir(app_name, "wf-failed", "run-failed"))
        assert written[0].is_relative_to(scratch)
        assert app_base._runs_with_app_state() == [("wf-failed", "run-failed")]

        await credential_sweep.sweep_closed_runs(
            _temporal({"run-failed": WorkflowExecutionStatus.FAILED})
        )

        assert not scratch.exists()
        assert app_base._runs_with_app_state() == []


class TestSweeperSkipsRunsWithNothingToRelease:
    async def test_a_slot_with_no_scratch_dir_is_dropped_without_asking_temporal(
        self,
    ) -> None:
        app_base._note_run_on_worker(("wf-a", "run-live"), _APP)
        temporal = _temporal({"run-live": WorkflowExecutionStatus.RUNNING})

        await credential_sweep.sweep_closed_runs(temporal)

        temporal.get_workflow_handle.assert_not_called()
        assert app_base._runs_with_app_state() == []

    async def test_a_slot_with_a_scratch_dir_is_asked_about_and_kept_while_open(
        self,
    ) -> None:
        scratch = _scratch_with_untracked_file("wf-a", "run-live")
        app_base._note_run_on_worker(("wf-a", "run-live"), _APP)
        temporal = _temporal({"run-live": WorkflowExecutionStatus.RUNNING})

        await credential_sweep.sweep_closed_runs(temporal)

        temporal.get_workflow_handle.assert_called_once()
        assert scratch.exists()
        assert app_base._runs_with_app_state() == [("wf-a", "run-live")]

    async def test_a_slot_holding_anything_else_is_asked_about(self) -> None:
        app_base._note_run_on_worker(("wf-a", "run-live"), _APP)
        app_base._app_state[("wf-a", "run-live")]["client"] = object()
        temporal = _temporal({"run-live": WorkflowExecutionStatus.RUNNING})

        await credential_sweep.sweep_closed_runs(temporal)

        temporal.get_workflow_handle.assert_called_once()
        assert app_base._runs_with_app_state() == [("wf-a", "run-live")]

    async def test_with_cleanup_off_a_scratch_dir_does_not_keep_the_slot(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("APPLICATION_SDK_ENABLE_CLEANUP_INTERCEPTOR", "false")
        scratch = _scratch_with_untracked_file("wf-a", "run-live")
        app_base._note_run_on_worker(("wf-a", "run-live"), _APP)
        temporal = _temporal({"run-live": WorkflowExecutionStatus.RUNNING})

        await credential_sweep.sweep_closed_runs(temporal)

        temporal.get_workflow_handle.assert_not_called()
        assert scratch.exists()
        assert app_base._runs_with_app_state() == []


class TestShutdownKeepsOpenRunsScratch:
    async def test_only_closed_runs_lose_their_scratch_dir_at_shutdown(
        self,
    ) -> None:
        done = _scratch_with_untracked_file("wf-a", "run-done")
        live = _scratch_with_untracked_file("wf-b", "run-live")
        app_base._note_run_on_worker(("wf-a", "run-done"), _APP)
        app_base._note_run_on_worker(("wf-b", "run-live"), _APP)

        await credential_sweep.release_all_runs(
            _temporal(
                {
                    "run-done": WorkflowExecutionStatus.COMPLETED,
                    "run-live": WorkflowExecutionStatus.RUNNING,
                }
            )
        )

        assert not done.exists()
        assert live.exists()
        assert app_base._runs_with_app_state() == []

    async def test_without_a_client_every_scratch_dir_is_kept(self) -> None:
        scratch = _scratch_with_untracked_file("wf-a", "run-done")
        app_base._note_run_on_worker(("wf-a", "run-done"), _APP)

        await credential_sweep.release_all_runs()

        assert scratch.exists()
        assert app_base._runs_with_app_state() == []

    async def test_a_run_whose_status_cannot_be_read_keeps_its_scratch_dir(
        self,
    ) -> None:
        scratch = _scratch_with_untracked_file("wf-a", "run-done")
        app_base._note_run_on_worker(("wf-a", "run-done"), _APP)
        temporal = mock.Mock()
        temporal.get_workflow_handle = mock.Mock(side_effect=ConnectionError("down"))

        await credential_sweep.release_all_runs(temporal)

        assert scratch.exists()
        assert app_base._runs_with_app_state() == []

    async def test_a_status_call_that_hangs_counts_as_open(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import asyncio

        monkeypatch.setattr(credential_sweep, "_SHUTDOWN_STATUS_TIMEOUT_SECONDS", 0.05)
        scratch = _scratch_with_untracked_file("wf-a", "run-done")
        app_base._note_run_on_worker(("wf-a", "run-done"), _APP)

        async def _hang() -> None:
            await asyncio.Event().wait()

        handle = mock.Mock()
        handle.describe = mock.AsyncMock(side_effect=_hang)
        temporal = mock.Mock()
        temporal.get_workflow_handle = mock.Mock(return_value=handle)

        await credential_sweep.release_all_runs(temporal)

        assert scratch.exists()
        assert app_base._runs_with_app_state() == []
