"""Unit tests for Temporal activity creation from tasks."""

from __future__ import annotations

from datetime import timedelta
from unittest import mock

import pytest

from application_sdk.app.base import App, NonRetryableError
from application_sdk.app.registry import AppRegistry, TaskRegistry
from application_sdk.app.task import task
from application_sdk.contracts.base import Input, Output
from application_sdk.contracts.types import FileReference

# These tests intentionally import private Temporal helpers because they verify
# the task-to-activity adapter used internally by the SDK.
from application_sdk.execution._temporal import activities as activities_module
from application_sdk.execution._temporal.activities import (
    TaskContext,
    _track_file_refs,
    create_activity_from_task,
    get_all_task_activities,
)


# Module-level types so get_type_hints can resolve them
class _ActInput(Input, allow_unbounded_fields=True):
    name: str = "default"


class _ActOutput(Output, allow_unbounded_fields=True):
    greeting: str = ""


class _AppAInput(Input, allow_unbounded_fields=True):
    x: str = ""


class _AppAOutput(Output, allow_unbounded_fields=True):
    y: str = ""


class _AppBInput(Input, allow_unbounded_fields=True):
    x: str = ""


class _AppBOutput(Output, allow_unbounded_fields=True):
    y: str = ""


class _In1(Input, allow_unbounded_fields=True):
    x: str = ""


class _Out1(Output, allow_unbounded_fields=True):
    y: str = ""


class _In2(Input, allow_unbounded_fields=True):
    x: str = ""


class _Out2(Output, allow_unbounded_fields=True):
    y: str = ""


class _PrimaryIn(Input, allow_unbounded_fields=True):
    x: str = ""


class _PrimaryOut(Output, allow_unbounded_fields=True):
    y: str = ""


class _SecondaryIn(Input, allow_unbounded_fields=True):
    x: str = ""


class _SecondaryOut(Output, allow_unbounded_fields=True):
    y: str = ""


class _UnrelatedIn(Input, allow_unbounded_fields=True):
    x: str = ""


class _UnrelatedOut(Output, allow_unbounded_fields=True):
    y: str = ""


class TestCreateActivityFromTask:
    """Tests for create_activity_from_task()."""

    def _make_app_with_task(self) -> type[App]:
        class _GreeterApp(App):
            @task(timeout_seconds=60)
            async def greet(self, input: _ActInput) -> _ActOutput:
                return _ActOutput(greeting=f"Hello {input.name}")

            async def run(self, input: _ActInput) -> _ActOutput:
                return await self.greet(input)

        return _GreeterApp

    def test_returns_callable(self) -> None:
        self._make_app_with_task()
        task_registry = TaskRegistry.get_instance()
        tasks = task_registry.get_tasks_for_app("_greeter-app")
        assert len(tasks) > 0
        activity_fn = create_activity_from_task(tasks[0])
        assert callable(activity_fn)

    def test_has_activity_defn_name(self) -> None:
        self._make_app_with_task()
        task_registry = TaskRegistry.get_instance()
        tasks = task_registry.get_tasks_for_app("_greeter-app")
        activity_fn = create_activity_from_task(tasks[0])
        # Temporal sets __temporal_activity_definition on decorated activities
        assert hasattr(activity_fn, "__temporal_activity_definition")

    def test_has_task_metadata_attribute(self) -> None:
        self._make_app_with_task()
        task_registry = TaskRegistry.get_instance()
        tasks = task_registry.get_tasks_for_app("_greeter-app")
        activity_fn = create_activity_from_task(tasks[0])
        assert hasattr(activity_fn, "_task_metadata")

    def test_annotations_match_task_types(self) -> None:
        self._make_app_with_task()
        task_registry = TaskRegistry.get_instance()
        tasks = task_registry.get_tasks_for_app("_greeter-app")
        # Find the user-defined greet task (not the framework upload/download tasks)
        greet_task = next(t for t in tasks if t.name == "greet")
        create_activity_from_task(greet_task)
        # Check that input type matches
        assert greet_task.input_type is _ActInput
        assert greet_task.output_type is _ActOutput

    def test_activity_name_is_app_qualified(self) -> None:
        self._make_app_with_task()
        task_registry = TaskRegistry.get_instance()
        tasks = task_registry.get_tasks_for_app("_greeter-app")
        task_meta = tasks[0]
        activity_fn = create_activity_from_task(task_meta)
        defn = getattr(activity_fn, "__temporal_activity_definition")
        # Activity names are now qualified as '{app_name}:{task_name}'
        assert defn.name == f"{task_meta.app_name}:{task_meta.name}"


class TestGetAllTaskActivities:
    """Tests for get_all_task_activities()."""

    def test_returns_empty_when_no_apps(self) -> None:
        activities = get_all_task_activities()
        assert activities == []

    def test_returns_activities_for_registered_tasks(self) -> None:
        class _MultiApp(App):
            @task(timeout_seconds=60)
            async def step_one(self, input: _ActInput) -> _ActOutput:
                return _ActOutput()

            @task(timeout_seconds=60)
            async def step_two(self, input: _ActInput) -> _ActOutput:
                return _ActOutput()

            async def run(self, input: _ActInput) -> _ActOutput:
                return _ActOutput()

        activities = get_all_task_activities()
        # 2 user tasks + 8 framework tasks (upload, download, verify_refs,
        # upload_refs, cleanup_files, cleanup_storage, merge_skipped_records,
        # merge_fetch_failures) = 10
        assert len(activities) == 10

    def test_returns_activities_for_all_apps(self) -> None:
        class _AppA(App):
            @task(timeout_seconds=60)
            async def task_a(self, input: _AppAInput) -> _AppAOutput:
                return _AppAOutput()

            async def run(self, input: _AppAInput) -> _AppAOutput:
                return _AppAOutput()

        class _AppB(App):
            @task(timeout_seconds=60)
            async def task_b(self, input: _AppBInput) -> _AppBOutput:
                return _AppBOutput()

            async def run(self, input: _AppBInput) -> _AppBOutput:
                return _AppBOutput()

        activities = get_all_task_activities()
        app_names_used = {
            a._task_metadata.app_name  # type: ignore[attr-defined]
            for a in activities
            if hasattr(a, "_task_metadata")
        }
        assert "_app-a" in app_names_used
        assert "_app-b" in app_names_used

    def test_all_returns_both_apps_tasks(self) -> None:
        class _App1(App):
            @task(timeout_seconds=60)
            async def do_one(self, input: _In1) -> _Out1:
                return _Out1()

            async def run(self, input: _In1) -> _Out1:
                return _Out1()

        class _App2(App):
            @task(timeout_seconds=60)
            async def do_two(self, input: _In2) -> _Out2:
                return _Out2()

            async def run(self, input: _In2) -> _Out2:
                return _Out2()

        activities = get_all_task_activities()
        # 1 user task per app (2) + 8 framework tasks per app (16) = 18
        # (no dedup — each app has its own qualified activity names)
        assert len(activities) == 18
        activity_names = [
            a._task_metadata.name  # type: ignore[attr-defined]
            for a in activities
            if hasattr(a, "_task_metadata")
        ]
        assert "do_one" in activity_names
        assert "do_two" in activity_names


class TestAllAppsActivities:
    """Tests for get_all_task_activities() — includes all registered apps' tasks."""

    def test_all_apps_tasks_are_included(self) -> None:
        """Tasks from all registered apps should be included."""

        class _PrimaryApp(App):
            @task(timeout_seconds=60)
            async def primary_task(self, input: _PrimaryIn) -> _PrimaryOut:
                return _PrimaryOut()

            async def run(self, input: _PrimaryIn) -> _PrimaryOut:
                return _PrimaryOut()

        class _UnrelatedApp(App):
            @task(timeout_seconds=60)
            async def unrelated_task(self, input: _UnrelatedIn) -> _UnrelatedOut:
                return _UnrelatedOut()

            async def run(self, input: _UnrelatedIn) -> _UnrelatedOut:
                return _UnrelatedOut()

        activities = get_all_task_activities()
        activity_names = [
            a._task_metadata.name  # type: ignore[attr-defined]
            for a in activities
            if hasattr(a, "_task_metadata")
        ]
        assert "primary_task" in activity_names
        assert "unrelated_task" in activity_names

    def test_multi_app_all_tasks_included(self) -> None:
        """Tasks from all registered apps are included."""

        class _AppPrimary(App):
            @task(timeout_seconds=60)
            async def extract(self, input: _PrimaryIn) -> _PrimaryOut:
                return _PrimaryOut()

            async def run(self, input: _PrimaryIn) -> _PrimaryOut:
                return _PrimaryOut()

        class _AppSecondary(App):
            @task(timeout_seconds=60)
            async def lineage(self, input: _SecondaryIn) -> _SecondaryOut:
                return _SecondaryOut()

            async def run(self, input: _SecondaryIn) -> _SecondaryOut:
                return _SecondaryOut()

        activities = get_all_task_activities()
        activity_names = [
            a._task_metadata.name  # type: ignore[attr-defined]
            for a in activities
            if hasattr(a, "_task_metadata")
        ]
        assert "extract" in activity_names
        assert "lineage" in activity_names

    def test_activity_names_are_app_qualified(self) -> None:
        """Activity names use '{app_name}:{task_name}' format, eliminating name collisions."""

        class _DedupPrimary(App):
            @task(timeout_seconds=60)
            async def task_p(self, input: _PrimaryIn) -> _PrimaryOut:
                return _PrimaryOut()

            async def run(self, input: _PrimaryIn) -> _PrimaryOut:
                return _PrimaryOut()

        class _DedupSecondary(App):
            @task(timeout_seconds=60)
            async def task_s(self, input: _SecondaryIn) -> _SecondaryOut:
                return _SecondaryOut()

            async def run(self, input: _SecondaryIn) -> _SecondaryOut:
                return _SecondaryOut()

        activities = get_all_task_activities()
        # Verify qualified names exist in Temporal definitions
        defn_names = {
            getattr(a, "__temporal_activity_definition").name
            for a in activities
            if hasattr(a, "__temporal_activity_definition")
        }
        assert "_dedup-primary:task_p" in defn_names
        assert "_dedup-secondary:task_s" in defn_names


class TestGetActivityOptionsIsDeprecated:
    """The builder is off every dispatch path; it warns until v4.0.0 removes it."""

    def test_warns_and_still_returns_options(self) -> None:
        from application_sdk.app.task import TaskMetadata
        from application_sdk.execution._temporal.activities import (
            get_activity_options,
        )

        meta = TaskMetadata(
            name="t",
            app_name="_a",
            func=lambda: None,
            input_type=_ActInput,
            output_type=_ActOutput,
            timeout_seconds=300,
            retry_max_attempts=5,
        )
        with pytest.warns(DeprecationWarning, match="removed in v4.0.0"):
            options = get_activity_options(meta)  # pyright: ignore[reportDeprecated]

        assert options["start_to_close_timeout"] == timedelta(seconds=300)
        assert options["retry_policy"].maximum_attempts == 5


# ---------------------------------------------------------------------------
# Additional activity wrapper coverage.
# These exercise the activity_fn body, which holds 11 inline imports.
# ---------------------------------------------------------------------------


class _AfnIn(Input, allow_unbounded_fields=True):
    name: str = "x"


class _AfnOut(Output, allow_unbounded_fields=True):
    greeting: str = ""


class _WfIdOut(Output, allow_unbounded_fields=True):
    captured_workflow_id: str = ""


class TestTrackFileRefs:
    """Tests for _track_file_refs (exercises inline import of _app_state*)."""

    def test_noop_when_no_refs(self) -> None:
        # No refs → does not import _app_state, does not raise.
        _track_file_refs(("wf-1", "run-1"))

    def test_adds_refs_to_app_state(self) -> None:
        from application_sdk.app.base import _app_state

        ref = FileReference(local_path="/tmp/foo")
        _track_file_refs(("wf-test-track", "run-1"), ref)
        from application_sdk.constants import TRACKED_FILE_REFS_KEY

        assert ref in _app_state[("wf-test-track", "run-1")][TRACKED_FILE_REFS_KEY]

    def test_upload_refs_output_retained_refs_are_tracked_beside_transient_twin(
        self,
    ) -> None:
        # cleanup_storage's durable-alias guard relies on the RETAINED copies
        # ``upload_refs`` returns reaching the tracked set — and on a TRANSIENT
        # ref with the same key not collapsing into them.
        from application_sdk.app.base import _app_state
        from application_sdk.constants import TRACKED_FILE_REFS_KEY
        from application_sdk.contracts.storage import UploadRefsOutput
        from application_sdk.contracts.types import StorageTier
        from application_sdk.storage.file_ref_sync import _find_file_refs

        key = "artifacts/apps/a/workflows/w/r/transformed/table/entities.json"
        retained = FileReference(storage_path=key, tier=StorageTier.RETAINED)
        transient = FileReference(storage_path=key, tier=StorageTier.TRANSIENT)
        found = _find_file_refs(UploadRefsOutput(prefix="p", refs=[retained]))
        assert found == [retained]

        _track_file_refs(("wf-test-upload-refs", "run-1"), *found, transient)
        tracked = _app_state[("wf-test-upload-refs", "run-1")][TRACKED_FILE_REFS_KEY]
        assert {retained, transient} <= tracked


class TestActivityFnExecution:
    """Tests for the activity_fn returned by create_activity_from_task.

    These exercise the full happy path through the activity body, hitting
    11 inline imports — a regression in any of them fails these tests.
    """

    def _make_app_and_get_activity(self) -> tuple[type[App], object]:
        class _AfnApp(App):
            @task(timeout_seconds=60)
            async def greet(self, input: _AfnIn) -> _AfnOut:
                return _AfnOut(greeting=f"hi {input.name}")

            async def run(self, input: _AfnIn) -> _AfnOut:
                return await self.greet(input)

        task_registry = TaskRegistry.get_instance()
        tasks = task_registry.get_tasks_for_app("_afn-app")
        greet_task = next(t for t in tasks if t.name == "greet")
        activity_fn = create_activity_from_task(greet_task)
        return _AfnApp, activity_fn

    async def test_happy_path_executes_task_method(self) -> None:
        _, activity_fn = self._make_app_and_get_activity()
        ctx = TaskContext(
            app_name="_afn-app",
            task_name="greet",
            run_id="run-1",
            heartbeat_timeout_seconds=None,  # disable heartbeat path
            auto_heartbeat_seconds=None,
        )
        info_mock = mock.MagicMock(workflow_id="wf-1")
        with (
            mock.patch.object(
                activities_module.activity, "info", return_value=info_mock
            ),
            mock.patch(
                "application_sdk.infrastructure.context.get_infrastructure",
                return_value=None,
            ),
        ):
            result = await activity_fn(ctx, _AfnIn(name="vee"))
        assert isinstance(result, _AfnOut)
        assert result.greeting == "hi vee"

    async def test_non_retryable_error_wrapped_as_application_error(self) -> None:
        """A NonRetryableError raised inside a task is converted to ApplicationError."""

        class _FailApp(App):
            @task(timeout_seconds=60)
            async def boom(self, input: _AfnIn) -> _AfnOut:
                raise NonRetryableError("bad input", app_name="_fail-app")

            async def run(self, input: _AfnIn) -> _AfnOut:
                return await self.boom(input)

        from application_sdk.execution.errors import ApplicationError

        task_registry = TaskRegistry.get_instance()
        tasks = task_registry.get_tasks_for_app("_fail-app")
        boom_task = next(t for t in tasks if t.name == "boom")
        activity_fn = create_activity_from_task(boom_task)

        ctx = TaskContext(
            app_name="_fail-app",
            task_name="boom",
            run_id="run-1",
            heartbeat_timeout_seconds=None,
            auto_heartbeat_seconds=None,
        )

        with (
            mock.patch.object(
                activities_module.activity,
                "info",
                return_value=mock.MagicMock(workflow_id="wf-2"),
            ),
            mock.patch(
                "application_sdk.infrastructure.context.get_infrastructure",
                return_value=None,
            ),
            pytest.raises(ApplicationError) as exc_info,
        ):
            await activity_fn(ctx, _AfnIn(name="x"))
        # ApplicationError should be flagged non-retryable.
        assert exc_info.value.non_retryable is True

    async def test_retryable_exception_propagates_unchanged(self) -> None:
        class _PlainErrApp(App):
            @task(timeout_seconds=60)
            async def fail(self, input: _AfnIn) -> _AfnOut:
                raise ValueError("ordinary failure")

            async def run(self, input: _AfnIn) -> _AfnOut:
                return await self.fail(input)

        task_registry = TaskRegistry.get_instance()
        tasks = task_registry.get_tasks_for_app("_plain-err-app")
        fail_task = next(t for t in tasks if t.name == "fail")
        activity_fn = create_activity_from_task(fail_task)

        ctx = TaskContext(
            app_name="_plain-err-app",
            task_name="fail",
            run_id="run-1",
            heartbeat_timeout_seconds=None,
            auto_heartbeat_seconds=None,
        )

        with (
            mock.patch.object(
                activities_module.activity,
                "info",
                return_value=mock.MagicMock(workflow_id="wf-3"),
            ),
            mock.patch(
                "application_sdk.infrastructure.context.get_infrastructure",
                return_value=None,
            ),
            pytest.raises(ValueError, match="ordinary failure"),
        ):
            await activity_fn(ctx, _AfnIn(name="x"))

    async def test_starts_and_stops_auto_heartbeat_loop(self) -> None:
        """Heartbeat path runs when heartbeat_timeout_seconds and auto_heartbeat_seconds are set."""
        _, activity_fn = self._make_app_and_get_activity()
        ctx = TaskContext(
            app_name="_afn-app",
            task_name="greet",
            run_id="run-1",
            heartbeat_timeout_seconds=60,
            auto_heartbeat_seconds=10,
        )

        # Patch auto_heartbeat_loop so it returns immediately when stop_event set.
        async def fake_loop(
            *, interval_seconds, heartbeat_fn, stop_event, task_name, **_watchdog
        ):
            await stop_event.wait()

        with (
            mock.patch.object(
                activities_module.activity,
                "info",
                return_value=mock.MagicMock(workflow_id="wf-hb"),
            ),
            mock.patch(
                "application_sdk.infrastructure.context.get_infrastructure",
                return_value=None,
            ),
            mock.patch(
                "application_sdk.execution.heartbeat.auto_heartbeat_loop",
                new=fake_loop,
            ),
        ):
            result = await activity_fn(ctx, _AfnIn(name="hb"))
        assert result.greeting == "hi hb"

    async def test_uses_infrastructure_when_available(self) -> None:
        """Validates the get_infrastructure() inline import path.

        When infrastructure is configured, app_context fields should be wired
        from it. We don't assert internals — only that the activity completes
        without error when infra is non-None.
        """
        _, activity_fn = self._make_app_and_get_activity()
        ctx = TaskContext(
            app_name="_afn-app",
            task_name="greet",
            run_id="run-1",
            heartbeat_timeout_seconds=None,
            auto_heartbeat_seconds=None,
        )

        infra = mock.MagicMock()
        infra.state_store = mock.MagicMock()
        infra.secret_store = mock.MagicMock()
        infra.storage = None  # Avoid file_ref_sync paths

        with (
            mock.patch.object(
                activities_module.activity,
                "info",
                return_value=mock.MagicMock(workflow_id="wf-infra"),
            ),
            mock.patch(
                "application_sdk.infrastructure.context.get_infrastructure",
                return_value=infra,
            ),
        ):
            result = await activity_fn(ctx, _AfnIn(name="i"))
        assert result.greeting == "hi i"

    async def test_workflow_id_plumbed_through_task_context(self) -> None:
        """workflow_id must flow from TaskContext into app_context.workflow_id.

        Regression guard: previously AppContext was constructed without workflow_id,
        so it silently fell back to the 'local-no-temporal' sentinel. This caused
        App.upload() to write under the wrong object-store prefix in production.

        TaskContext is now the single transport — the workflow side sets workflow_id
        once; the activity side reads it from context rather than activity.info().
        """

        class _WfIdApp(App):
            @task(timeout_seconds=60)
            async def capture(self, input: _AfnIn) -> _WfIdOut:
                return _WfIdOut(captured_workflow_id=self.context.workflow_id)

            async def run(self, input: _AfnIn) -> _WfIdOut:
                return await self.capture(input)

        task_registry = TaskRegistry.get_instance()
        tasks = task_registry.get_tasks_for_app("_wf-id-app")
        capture_task = next(t for t in tasks if t.name == "capture")
        activity_fn = create_activity_from_task(capture_task)

        ctx = TaskContext(
            app_name="_wf-id-app",
            task_name="capture",
            run_id="run-wfid",
            workflow_id="wf-from-temporal",
            heartbeat_timeout_seconds=None,
            auto_heartbeat_seconds=None,
        )

        with (
            mock.patch.object(
                activities_module.activity,
                "info",
                return_value=mock.MagicMock(workflow_id="wf-should-not-be-used"),
            ),
            mock.patch(
                "application_sdk.infrastructure.context.get_infrastructure",
                return_value=None,
            ),
        ):
            result = await activity_fn(ctx, _AfnIn(name="x"))

        assert result.captured_workflow_id == "wf-from-temporal"


class TestSqlWrapRetryabilityReachesTheWire:
    """End-to-end guard for CONAT-747.

    The SQL client wraps unclassified driver exceptions in
    ``SqlPandasResultError``; the activity wrapper then translates any AppError
    into ``ApplicationError(non_retryable=not effective_retryable)``. If the
    wrap asserts non-retryability, Temporal records
    ``RETRY_STATE_NON_RETRYABLE_FAILURE`` and the activity's declared
    ``maximum_attempts`` never applies. This asserts the whole chain, not just
    the flag on the exception.
    """

    async def _run_task_raising(self, err: Exception):
        from application_sdk.execution.errors import ApplicationError

        class _SqlFailApp(App):
            @task(timeout_seconds=60)
            async def crawl(self, input: _AfnIn) -> _AfnOut:
                raise err

            async def run(self, input: _AfnIn) -> _AfnOut:
                return await self.crawl(input)

        app_slug = "_sql-fail-app"
        tasks = TaskRegistry.get_instance().get_tasks_for_app(app_slug)
        activity_fn = create_activity_from_task(
            next(t for t in tasks if t.name == "crawl")
        )
        ctx = TaskContext(
            app_name=app_slug,
            task_name="crawl",
            run_id="run-1",
            heartbeat_timeout_seconds=None,
            auto_heartbeat_seconds=None,
        )
        with (
            mock.patch.object(
                activities_module.activity,
                "info",
                return_value=mock.MagicMock(workflow_id="wf-sql"),
            ),
            mock.patch(
                "application_sdk.infrastructure.context.get_infrastructure",
                return_value=None,
            ),
            pytest.raises(ApplicationError) as exc_info,
        ):
            await activity_fn(ctx, _AfnIn(name="x"))
        return exc_info.value

    async def test_unclassified_sql_wrap_is_not_flagged_non_retryable(self) -> None:
        from application_sdk.clients.sql_errors import SqlPandasResultError

        err = SqlPandasResultError(
            message="Error executing SQL query",
            cause=Exception("could not open relation with OID 328245688"),
            retryable=True,
        )
        app_err = await self._run_task_raising(err)
        assert app_err.non_retryable is False

    async def test_sql_invariant_violation_is_flagged_non_retryable(self) -> None:
        from application_sdk.clients.sql_errors import SqlPandasResultError

        err = SqlPandasResultError(
            invariant="_execute_async_read_operation must return a pd.DataFrame"
        )
        app_err = await self._run_task_raising(err)
        assert app_err.non_retryable is True


class TestFailureMessageIsRedactedAtTheActivityBoundary:
    """FND-4894: the Temporal failure message gets the envelope's redaction.

    ``ApplicationError.message`` is written to workflow history beside
    ``details[0]`` (the ``FailureDetails`` envelope, redacted on construction).
    Many ``AppError.__str__`` overrides append the cause verbatim, so without
    redaction at the activity boundary the same failure appears there twice:
    once redacted, once not.
    """

    async def _run_task_raising(self, err: Exception):
        from application_sdk.execution.errors import ApplicationError

        class _RedactFailApp(App):
            @task(timeout_seconds=60)
            async def crawl(self, input: _AfnIn) -> _AfnOut:
                raise err

            async def run(self, input: _AfnIn) -> _AfnOut:
                return await self.crawl(input)

        app_slug = "_redact-fail-app"
        tasks = TaskRegistry.get_instance().get_tasks_for_app(app_slug)
        activity_fn = create_activity_from_task(
            next(t for t in tasks if t.name == "crawl")
        )
        ctx = TaskContext(
            app_name=app_slug,
            task_name="crawl",
            run_id="run-1",
            heartbeat_timeout_seconds=None,
            auto_heartbeat_seconds=None,
        )
        with (
            mock.patch.object(
                activities_module.activity,
                "info",
                return_value=mock.MagicMock(workflow_id="wf-redact"),
            ),
            mock.patch(
                "application_sdk.infrastructure.context.get_infrastructure",
                return_value=None,
            ),
            pytest.raises(ApplicationError) as exc_info,
        ):
            await activity_fn(ctx, _AfnIn(name="x"))
        return exc_info.value

    @staticmethod
    def _history_text(err: BaseException) -> str:
        """Serialise ``err`` exactly as the worker does and return the proto text.

        Runs the SDK's data converter (``backend.py``), whose failure converter
        walks every ``__cause__`` link into ``Failure.cause``. The protobuf text
        form prints each nested ``message`` and each payload's bytes, so a scan
        of it sees everything workflow history would hold.
        """
        from temporalio.api.failure.v1 import Failure
        from temporalio.contrib.pydantic import pydantic_data_converter

        failure = Failure()
        pydantic_data_converter.failure_converter.to_failure(
            err, pydantic_data_converter.payload_converter, failure
        )
        return str(failure)

    async def test_no_link_of_the_serialised_failure_carries_the_secret(
        self,
    ) -> None:
        from application_sdk.storage.errors import StorageError

        err = StorageError(
            "upload failed",
            key="artifacts/k.json",
            cause=RuntimeError("connect postgres://svc:hunter2@db/x?token=abc123"),
        )

        app_err = await self._run_task_raising(err)
        text = self._history_text(app_err)

        assert "hunter2" not in text
        assert "abc123" not in text
        # The chain keeps Temporal's shape: each link's class name as its type.
        assert 'type: "StorageError"' in text
        assert 'type: "RuntimeError"' in text
        assert "RuntimeError: connect postgres://" in text

    async def test_cause_appended_by_str_is_redacted(self) -> None:
        from application_sdk.errors.leaves import DependencyUnavailableError

        # An app-defined error whose __str__ appends ``{type(cause).__name__}:
        # {cause}`` without redaction — the shape SDK classes had before the
        # shared mixin (FND-4917). The boundary must not rely on __str__.
        class _LeakyStrError(DependencyUnavailableError):
            def __str__(self) -> str:
                return (
                    f"{self.message} | key=artifacts/k.json | "
                    f"caused_by={type(self.cause).__name__}: {self.cause}"
                )

        err = _LeakyStrError(
            message="upload failed",
            cause=RuntimeError("connect postgres://svc:hunter2@db/x?token=abc123"),
        )
        assert "hunter2" in str(err)  # precondition: the class does not redact

        app_err = await self._run_task_raising(err)

        assert "hunter2" not in app_err.message
        assert "abc123" not in app_err.message
        # The diagnostic survives: only the secret-bearing parts are masked.
        assert "upload failed" in app_err.message
        assert "key=artifacts/k.json" in app_err.message
        assert "RuntimeError: connect postgres://" in app_err.message

    async def test_long_message_is_capped_keeping_both_ends(self) -> None:
        from application_sdk.storage.errors import StorageError

        err = StorageError(
            "HEAD-" + "x" * 5000,
            cause=RuntimeError("provider said: TAIL-REASON"),
        )

        app_err = await self._run_task_raising(err)

        assert len(app_err.message) < len(str(err))
        assert "chars elided]" in app_err.message
        assert "HEAD-" in app_err.message
        assert app_err.message.endswith("TAIL-REASON")

    async def test_message_matches_the_envelope_redaction(self) -> None:
        from application_sdk.errors.leaves import AuthError

        err = AuthError(message="login failed for postgres://u:pw@h/db")

        app_err = await self._run_task_raising(err)

        assert "pw@" not in app_err.message
        assert "pw@" not in app_err.details[0].message


class _ChainWrapperError(Exception):
    """The middle link: a wrapper whose own text is harmless."""


def _secret_bearing_chain() -> BaseException:
    """A cause chain whose secret sits two links down, as a driver error would."""
    wrapper = _ChainWrapperError("source call failed")
    wrapper.__cause__ = RuntimeError("connect postgres://svc:hunter2@db/x?token=abc123")
    return wrapper


class TestEveryTranslatingBranchRedactsTheCauseChain:
    """FND-5481: every branch that translates a failure chains the redacted mirror.

    The activity wrapper translates six kinds of failure into an
    ``ApplicationError``: a stall kill, a worker eviction, an ``AppError``, an
    escaped ``RecordSkipped``, a read-only ``OSError`` and a disk-full
    ``OSError``. Each must raise
    ``from _redacted_cause_chain(e)``. ``from e`` hands Temporal the raw chain,
    and its failure converter writes every link's text into workflow history
    verbatim. The redaction primitive is tested on its own in
    :class:`TestRedactedCauseChain`; this pins the wiring on each branch, by
    serialising the raised failure exactly as the worker would.
    """

    @staticmethod
    async def _run_branch(branch: str) -> BaseException:
        import asyncio
        import contextlib
        import errno

        from application_sdk.execution import shutdown as shutdown_module
        from application_sdk.execution.errors import ApplicationError
        from application_sdk.execution.progress import ProgressWatchdogMode
        from application_sdk.outputs import BlankIdentity
        from application_sdk.storage.errors import StorageError

        def _raise_for_branch() -> None:
            if branch == "app_error":
                raise StorageError("upload failed") from _secret_bearing_chain()
            if branch == "record_skipped":
                raise BlankIdentity(
                    {"id": "t1"}, record_id="t1", entity_type="Table"
                ) from _secret_bearing_chain()
            if branch == "unwritable_oserror":
                raise OSError(
                    errno.EROFS, "Read-only file system", "artifacts"
                ) from _secret_bearing_chain()
            if branch == "disk_full_oserror":
                raise OSError(
                    errno.ENOSPC, "No space left on device", "artifacts"
                ) from _secret_bearing_chain()
            # stall and eviction: a cancellation carrying the chain, as when
            # cleanup code re-raises the cancel from the error it was handling.
            raise asyncio.CancelledError() from _secret_bearing_chain()

        class _ChainApp(App):
            @task(timeout_seconds=60)
            async def crawl(self, input: _AfnIn) -> _AfnOut:
                if branch == "stall":
                    try:
                        # The watchdog below cancels this wait.
                        await asyncio.sleep(3600)
                    except asyncio.CancelledError:
                        _raise_for_branch()
                _raise_for_branch()
                return _AfnOut()

            async def run(self, input: _AfnIn) -> _AfnOut:
                return await self.crawl(input)

        async def _stalling_watchdog(*, on_stall, **_kwargs) -> None:  # type: ignore[no-untyped-def]
            on_stall(120.0, "")

        app_slug = "_chain-app"
        tasks = TaskRegistry.get_instance().get_tasks_for_app(app_slug)
        activity_fn = create_activity_from_task(
            next(t for t in tasks if t.name == "crawl")
        )
        stall = branch == "stall"
        ctx = TaskContext(
            app_name=app_slug,
            task_name="crawl",
            run_id="run-1",
            heartbeat_timeout_seconds=60 if stall else None,
            auto_heartbeat_seconds=10 if stall else None,
            progress_watchdog=ProgressWatchdogMode.ENFORCE if stall else None,
        )
        shutdown_module.reset_worker_shutting_down()
        if branch == "eviction":
            shutdown_module.mark_worker_shutting_down()
        try:
            with (
                mock.patch.object(
                    activities_module.activity,
                    "info",
                    return_value=mock.MagicMock(workflow_id="wf-chain"),
                ),
                mock.patch(
                    "application_sdk.infrastructure.context.get_infrastructure",
                    return_value=None,
                ),
                (
                    mock.patch(
                        "application_sdk.execution.heartbeat.auto_heartbeat_loop",
                        new=_stalling_watchdog,
                    )
                    if stall
                    else contextlib.nullcontext()
                ),
                pytest.raises(ApplicationError) as exc_info,
            ):
                await activity_fn(ctx, _AfnIn(name="x"))
        finally:
            shutdown_module.reset_worker_shutting_down()
        return exc_info.value

    @pytest.mark.parametrize(
        ("branch", "wire_type"),
        [
            ("stall", "TaskStalledError"),
            ("eviction", "WorkerEvicted"),
            ("app_error", "StorageError"),
            ("record_skipped", "InternalError"),
            ("unwritable_oserror", "LocalVolumeUnwritableError"),
            ("disk_full_oserror", "DiskFullError"),
        ],
    )
    async def test_no_link_of_the_serialised_failure_carries_the_secret(
        self, branch: str, wire_type: str
    ) -> None:
        app_err = await self._run_branch(branch)
        # The branch under test is the one that fired.
        assert getattr(app_err, "type", None) == wire_type

        text = TestFailureMessageIsRedactedAtTheActivityBoundary._history_text(app_err)

        assert "hunter2" not in text
        assert "abc123" not in text
        # Non-vacuous: the converter walked down to the secret's link, and kept
        # Temporal's shape there, so the secret's absence is the redaction's.
        assert 'type: "_ChainWrapperError"' in text
        assert 'type: "RuntimeError"' in text
        assert "connect postgres://" in text


class TestRedactedCauseChain:
    """``_redacted_cause_chain`` mirrors a chain the way Temporal walks it."""

    def test_mirrors_types_and_redacts_each_link(self) -> None:
        from application_sdk.execution._temporal.activities import (
            _redacted_cause_chain,
        )

        root = ValueError("password=hunter2")
        mid = KeyError("k")
        mid.__cause__ = root
        head = RuntimeError("top")
        head.__cause__ = mid

        mirror = _redacted_cause_chain(head)

        types: list[str | None] = []
        messages: list[str] = []
        link: BaseException | None = mirror
        while link is not None:
            types.append(getattr(link, "type", None))
            messages.append(getattr(link, "message", ""))
            link = link.__cause__
        assert types == ["RuntimeError", "KeyError", "ValueError"]
        assert "hunter2" not in "".join(messages)
        assert head.__cause__ is mid  # the original chain is not mutated

    def test_plain_exception_context_is_not_followed(self) -> None:
        # Temporal follows only ``__cause__`` from a plain exception; an implicit
        # ``__context__`` never reached history, so the mirror must not add it.
        from application_sdk.execution._temporal.activities import (
            _redacted_cause_chain,
        )

        head = RuntimeError("top")
        head.__context__ = ValueError("other")

        assert _redacted_cause_chain(head).__cause__ is None

    def test_cyclic_chain_terminates(self) -> None:
        from application_sdk.execution._temporal.activities import (
            _MAX_CHAIN_DEPTH,
            _redacted_cause_chain,
        )

        a = RuntimeError("a")
        b = RuntimeError("b")
        a.__cause__ = b
        b.__cause__ = a

        mirror = _redacted_cause_chain(a)

        depth = 0
        link: BaseException | None = mirror
        while link is not None:
            depth += 1
            link = link.__cause__
        assert depth == 2
        assert depth <= _MAX_CHAIN_DEPTH


class TestRunPrefixUsesTheTaskApp:
    """FND-4921: the task wrapper composes the run prefix from the task's own App.

    With two Apps registered and ``ATLAN_APPLICATION_NAME`` naming neither, the
    registry resolver falls back to the env name, while ``App.upload`` writes
    under the App's own name. The wrapper records the task's App for the whole
    activity, so ref persistence (and every other run-scoped path built in the
    activity) lands under the same prefix.
    """

    def _activity(self) -> object:
        class _PrefixApp(App):
            @task(timeout_seconds=60)
            async def greet(self, input: _AfnIn) -> _AfnOut:
                return _AfnOut(greeting="hi")

            async def run(self, input: _AfnIn) -> _AfnOut:
                return await self.greet(input)

        class _OtherApp(App):
            async def run(self, input: _AfnIn) -> _AfnOut:
                return _AfnOut(greeting="")

        assert len(AppRegistry.get_instance().list_apps()) == 2
        tasks = TaskRegistry.get_instance().get_tasks_for_app("_prefix-app")
        return create_activity_from_task(next(t for t in tasks if t.name == "greet"))

    async def test_refs_and_the_activity_scope_use_the_task_app_name(self) -> None:
        from application_sdk.app.registry import _running_app_name

        activity_fn = self._activity()
        ctx = TaskContext(
            app_name="_prefix-app",
            task_name="greet",
            run_id="run-1",
            workflow_id="wf-1",
            heartbeat_timeout_seconds=None,
            auto_heartbeat_seconds=None,
        )
        infra = mock.MagicMock()
        infra.upstream_storage = None
        persist = mock.AsyncMock(side_effect=lambda store, result, **_: result)
        # Stands in for the output interceptor's activity-wide scope.
        token = _running_app_name.set("")
        try:
            with (
                mock.patch.object(
                    activities_module.activity,
                    "info",
                    return_value=mock.MagicMock(
                        workflow_id="wf-1", workflow_run_id="run-1"
                    ),
                ),
                mock.patch(
                    "application_sdk.infrastructure.context.get_infrastructure",
                    return_value=infra,
                ),
                mock.patch("application_sdk.constants.APPLICATION_NAME", "env-app"),
                mock.patch(
                    "application_sdk.storage.file_ref_sync.has_refs_to_persist",
                    return_value=True,
                ),
                mock.patch(
                    "application_sdk.storage.file_ref_sync.persist_file_refs", persist
                ),
            ):
                await activity_fn(ctx, _AfnIn(name="x"))
            # Still set after the wrapper returns, for the skipped-records part
            # the output interceptor persists next.
            assert _running_app_name.get() == "_prefix-app"
        finally:
            _running_app_name.reset(token)

        assert (
            persist.await_args.kwargs["output_path"]
            == "artifacts/apps/_prefix-app/workflows/wf-1/run-1"
        )


class _RefRowsOut(Output, allow_unbounded_fields=True):
    rows: int = 0
    ref: FileReference = FileReference()


class TestUndecodableResultUploadsNothing:
    """FND-5629: the decode check runs before persist, not after it.

    A result that fails the check is never recorded, so anything persist had
    already uploaded would stay in the store, named by no task result.
    """

    async def test_undecodable_output_with_ephemeral_ref_leaves_store_empty(
        self, tmp_path
    ) -> None:
        import obstore

        from application_sdk.execution.errors import ApplicationError
        from application_sdk.storage.factory import create_memory_store

        local = tmp_path / "rows.json"
        local.write_bytes(b"rows")

        class _UndecodableApp(App):
            @task(timeout_seconds=60)
            async def emit(self, input: _AfnIn) -> _RefRowsOut:
                out = _RefRowsOut(rows=1, ref=FileReference(local_path=str(local)))
                # pydantic does not validate assignment: the workflow-side
                # decode into _RefRowsOut rejects this None.
                out.rows = None  # type: ignore[assignment]
                return out

            async def run(self, input: _AfnIn) -> _RefRowsOut:
                return await self.emit(input)

        tasks = TaskRegistry.get_instance().get_tasks_for_app("_undecodable-app")
        activity_fn = create_activity_from_task(
            next(t for t in tasks if t.name == "emit")
        )
        ctx = TaskContext(
            app_name="_undecodable-app",
            task_name="emit",
            run_id="run-1",
            workflow_id="wf-1",
            heartbeat_timeout_seconds=None,
            auto_heartbeat_seconds=None,
        )
        store = create_memory_store()
        infra = mock.MagicMock()
        infra.storage = store
        infra.storage_put_attributes = None
        infra.upstream_storage = None
        info = mock.MagicMock(
            workflow_id="wf-1", workflow_run_id="run-1", activity_type="emit"
        )
        with (
            mock.patch.object(activities_module.activity, "info", return_value=info),
            mock.patch(
                "application_sdk.execution._temporal.interceptors.outputs.activity.info",
                return_value=info,
            ),
            mock.patch(
                "application_sdk.infrastructure.context.get_infrastructure",
                return_value=infra,
            ),
            pytest.raises(ApplicationError, match="does not decode"),
        ):
            await activity_fn(ctx, _AfnIn(name="x"))

        keys = [str(item["path"]) for batch in obstore.list(store) for item in batch]
        assert keys == []


class _BlobOut(Output, allow_unbounded_fields=True):
    blob: str = ""
    ref: FileReference = FileReference()


class TestOverLimitResultUploadsNothing:
    """FND-5737: the payload-size check runs before persist, not after it.

    temporalio refuses a result over the server's payload limit only when the
    activity completes. A refused result is never recorded, so anything
    persist had already uploaded would stay in the store, named by no result.
    """

    @pytest.fixture(autouse=True)
    def _fresh_limit_cache(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(activities_module, "_payload_error_limits", {})

    async def _run(
        self,
        tmp_path,
        blob_size: int,
        client: object | None = None,
        auto_materialize: bool = True,
    ) -> tuple[object, list[str]]:
        """Run a task returning a ``blob_size``-char result holding one
        ephemeral RETAINED ref; return the raised error (or None) and the
        store's keys."""
        import obstore

        from application_sdk.contracts.types import StorageTier
        from application_sdk.storage.factory import create_memory_store

        local = tmp_path / "rows.json"
        local.write_bytes(b"rows")

        class _OversizeApp(App):
            @task(timeout_seconds=60)
            async def emit(self, input: _AfnIn) -> _BlobOut:
                return _BlobOut(
                    blob="x" * blob_size,
                    ref=FileReference(
                        local_path=str(local),
                        tier=StorageTier.RETAINED,
                        auto_materialize=auto_materialize,
                    ),
                )

            async def run(self, input: _AfnIn) -> _BlobOut:
                return await self.emit(input)

        tasks = TaskRegistry.get_instance().get_tasks_for_app("_oversize-app")
        activity_fn = create_activity_from_task(
            next(t for t in tasks if t.name == "emit")
        )
        ctx = TaskContext(
            app_name="_oversize-app",
            task_name="emit",
            run_id="run-1",
            workflow_id="wf-1",
            heartbeat_timeout_seconds=None,
            auto_heartbeat_seconds=None,
        )
        store = create_memory_store()
        infra = mock.MagicMock()
        infra.storage = store
        infra.storage_put_attributes = None
        infra.upstream_storage = None
        info = mock.MagicMock(
            workflow_id="wf-1", workflow_run_id="run-1", activity_type="emit"
        )
        client_patch = (
            mock.patch.object(
                activities_module.activity,
                "client",
                side_effect=RuntimeError("Not in activity context"),
            )
            if client is None
            else mock.patch.object(
                activities_module.activity, "client", return_value=client
            )
        )
        error: object = None
        with (
            mock.patch.object(activities_module.activity, "info", return_value=info),
            mock.patch(
                "application_sdk.infrastructure.context.get_infrastructure",
                return_value=infra,
            ),
            client_patch,
        ):
            try:
                await activity_fn(ctx, _AfnIn(name="x"))
            except Exception as exc:  # noqa: BLE001 — returned for the caller to assert on
                error = exc
        keys = [str(item["path"]) for batch in obstore.list(store) for item in batch]
        return error, keys

    @staticmethod
    def _client(
        limit: int, host: str = "frontend:7233", data_converter: object = None
    ) -> mock.MagicMock:
        from temporalio.api.namespace.v1 import NamespaceInfo
        from temporalio.api.workflowservice.v1 import DescribeNamespaceResponse

        from application_sdk.execution._temporal.converter import (
            create_data_converter,
        )

        client = mock.MagicMock()
        client.namespace = "ns"
        client.service_client.config.target_host = host
        client.data_converter = data_converter or create_data_converter()
        client.workflow_service.describe_namespace = mock.AsyncMock(
            return_value=DescribeNamespaceResponse(
                namespace_info=NamespaceInfo(
                    limits=NamespaceInfo.Limits(blob_size_limit_error=limit)
                )
            )
        )
        return client

    async def test_result_over_default_limit_leaves_store_empty(self, tmp_path) -> None:
        from application_sdk.execution.errors import ApplicationError

        error, keys = await self._run(tmp_path, blob_size=2 * 1024 * 1024 + 1)

        assert isinstance(error, ApplicationError)
        assert error.type == "PayloadsTooLarge"
        assert error.non_retryable
        assert keys == []

    async def test_server_reported_limit_is_used_and_cached(self, tmp_path) -> None:
        from application_sdk.execution.errors import ApplicationError

        client = self._client(limit=16 * 1024)

        error, keys = await self._run(tmp_path, blob_size=32 * 1024, client=client)
        assert isinstance(error, ApplicationError)
        assert error.type == "PayloadsTooLarge"
        assert keys == []

        # Under the reported limit: persist runs and uploads the ref.
        error, keys = await self._run(tmp_path, blob_size=1024, client=client)
        assert error is None
        assert keys

        client.workflow_service.describe_namespace.assert_awaited_once()

    async def test_margin_covers_the_paths_persist_adds(self, tmp_path) -> None:
        from application_sdk.execution.errors import ApplicationError

        # Fits before persist, but not with the room persist needs for the
        # ref's storage paths.
        error, keys = await self._run(
            tmp_path, blob_size=15 * 1024 + 512, client=self._client(16 * 1024)
        )

        assert isinstance(error, ApplicationError)
        assert error.type == "PayloadsTooLarge"
        assert keys == []

    async def test_unreported_limit_falls_back_to_server_default(
        self, tmp_path
    ) -> None:
        # An older server reports 0: the 2 MiB default applies, not "no limit".
        error, keys = await self._run(
            tmp_path, blob_size=32 * 1024, client=self._client(limit=0)
        )
        assert error is None
        assert keys

        error, keys = await self._run(
            tmp_path, blob_size=2 * 1024 * 1024 + 1, client=self._client(limit=0)
        )
        assert getattr(error, "type", None) == "PayloadsTooLarge"
        assert keys == []

    async def test_measures_with_the_workers_codec(self, tmp_path) -> None:
        """F-0850e0: the size is the one the worker sends, after its codec."""
        import dataclasses as _dc

        from temporalio.api.common.v1 import Payload
        from temporalio.converter import PayloadCodec

        from application_sdk.execution._temporal.converter import (
            create_data_converter,
        )

        class _Doubling(PayloadCodec):
            async def encode(self, payloads):  # type: ignore[override]
                return [
                    Payload(metadata=dict(p.metadata), data=p.data + p.data)
                    for p in payloads
                ]

            async def decode(self, payloads):  # type: ignore[override]
                return [
                    Payload(metadata=dict(p.metadata), data=p.data[: len(p.data) // 2])
                    for p in payloads
                ]

        converter = _dc.replace(create_data_converter(), payload_codec=_Doubling())
        # 10 KiB fits a 16 KiB limit unencoded, but not once the codec doubles it.
        error, keys = await self._run(
            tmp_path,
            blob_size=10 * 1024,
            client=self._client(16 * 1024, data_converter=converter),
        )
        assert getattr(error, "type", None) == "PayloadsTooLarge"
        assert keys == []

    async def test_external_storage_converter_is_not_checked(self, tmp_path) -> None:
        """Such a converter offloads a large payload rather than failing it."""
        import dataclasses as _dc

        from application_sdk.execution._temporal.converter import (
            create_data_converter,
        )

        converter = _dc.replace(create_data_converter())
        object.__setattr__(converter, "external_storage", mock.MagicMock())
        error, keys = await self._run(
            tmp_path,
            blob_size=32 * 1024,
            client=self._client(16 * 1024, data_converter=converter),
        )
        assert error is None
        assert keys

    async def test_opt_out_ref_adds_no_persist_margin(self, tmp_path) -> None:
        """F-54a847: persist skips an ``auto_materialize=False`` ref, so it
        gains no paths and takes no margin."""
        # The size that the margin tips over the limit for a persisted ref.
        error, keys = await self._run(
            tmp_path,
            blob_size=15 * 1024 + 512,
            client=self._client(16 * 1024),
            auto_materialize=False,
        )
        assert error is None
        assert keys == []  # persist left the opt-out ref alone

    async def test_limit_cached_per_endpoint_not_only_namespace(self) -> None:
        """F-24fe8e: two clusters sharing a namespace name keep their own limits."""
        low = self._client(16 * 1024, host="cluster-a:7233")
        high = self._client(64 * 1024, host="cluster-b:7233")

        assert await activities_module._payload_error_limit(low) == 16 * 1024
        assert await activities_module._payload_error_limit(high) == 64 * 1024
        assert await activities_module._payload_error_limit(low) == 16 * 1024
        low.workflow_service.describe_namespace.assert_awaited_once()
        high.workflow_service.describe_namespace.assert_awaited_once()

    async def test_concurrent_cold_lookups_share_one_rpc(self) -> None:
        """F-a65935: a burst on a cold cache sends one DescribeNamespace."""
        import asyncio

        client = self._client(16 * 1024)
        reply = client.workflow_service.describe_namespace.return_value
        release = asyncio.Event()

        async def _slow(*_args: object, **_kwargs: object) -> object:
            await release.wait()
            return reply

        client.workflow_service.describe_namespace.side_effect = _slow
        burst = [
            asyncio.ensure_future(activities_module._payload_error_limit(client))
            for _ in range(8)
        ]
        await asyncio.sleep(0)
        release.set()

        assert await asyncio.gather(*burst) == [16 * 1024] * 8
        client.workflow_service.describe_namespace.assert_awaited_once()

    async def test_failed_lookup_is_not_cached(self) -> None:
        client = self._client(16 * 1024)
        reply = client.workflow_service.describe_namespace.return_value
        client.workflow_service.describe_namespace.side_effect = [
            RuntimeError("frontend unavailable"),
            reply,
        ]

        default = activities_module._DEFAULT_PAYLOAD_ERROR_LIMIT_BYTES
        assert await activities_module._payload_error_limit(client) == default
        assert await activities_module._payload_error_limit(client) == 16 * 1024
