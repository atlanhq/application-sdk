"""Unit tests for Temporal worker creation and configuration.

Covers ``create_worker()``, the ``AppWorker`` wrapper and liveness-interceptor
wiring.

Drain/shutdown diagnostics and boot-time policy wiring live in the sibling
``test_worker_*.py`` modules.
"""

from __future__ import annotations

from collections.abc import Iterator
from unittest import mock

import pytest

from application_sdk.app.base import App
from application_sdk.app.registry import AppRegistry
from application_sdk.app.task import task
from application_sdk.constants import SHUTDOWN_DRAIN_DELAY_SECONDS
from application_sdk.contracts.base import Input, Output
from application_sdk.execution._temporal._activity_errors import (
    WorkerActivityNameCollisionError,
    WorkerInterceptorDuplicateError,
)
from application_sdk.execution._temporal.worker import (
    AppWorker,
    create_worker,
)
from tests.unit.execution._worker_support import (
    _make_mock_client,
    _WorkerInput,
    _WorkerOutput,
)


class _FilterIn1(Input, allow_unbounded_fields=True):
    x: str = ""


class _FilterOut1(Output, allow_unbounded_fields=True):
    y: str = ""


class _FilterIn2(Input, allow_unbounded_fields=True):
    x: str = ""


class _FilterOut2(Output, allow_unbounded_fields=True):
    y: str = ""


def _WorkerWrapperForDrain(*, shutdown_drain_delay_seconds: float = 0.0):
    """A real ``AppWorker`` with its worker and pusher stubbed, so the test drives
    the production ``__aexit__`` — a fake would pass while shutdown stayed broken.

    The drain delay defaults to zero here. These tests are about what
    ``__aexit__`` flushes, not about the yield that precedes it, and the
    production default of five seconds is five real seconds of sleep per test
    (FND-962). The delay itself is asserted by
    ``TestShutdownDrainDelay`` below, which is the only place that cares.
    """
    from application_sdk.execution._temporal.worker import AppWorker

    w = object.__new__(AppWorker)

    class _NullWorker:
        async def __aexit__(self, *a: object) -> None:
            return None

    w._worker = _NullWorker()
    w._pusher = None
    w._credential_sweeper = None
    w._start_event_params = {}
    w._shutdown_drain_delay_seconds = shutdown_drain_delay_seconds
    w._on_drained = None
    return w


class TestCreateWorker:
    """Tests for create_worker()."""

    def test_returns_app_worker_instance(self) -> None:
        class _WorkerTestApp(App):
            @task(timeout_seconds=60)
            async def do_work(self, input: _WorkerInput) -> _WorkerOutput:
                return _WorkerOutput()

            async def run(self, input: _WorkerInput) -> _WorkerOutput:
                return _WorkerOutput()

        client = _make_mock_client()

        with mock.patch(
            "application_sdk.execution._temporal.worker.Worker"
        ) as MockWorker:
            MockWorker.return_value = mock.MagicMock()
            result = create_worker(client)

        assert isinstance(result, AppWorker)

    def test_drain_delay_defaults_to_the_constant_and_forwards_an_override(
        self,
    ) -> None:
        """A worker from ``create_worker`` keeps the production drain unless
        asked otherwise; the integration suite asks for zero (FND-4305)."""

        class _DrainApp(App):
            @task(timeout_seconds=60)
            async def do_work(self, input: _WorkerInput) -> _WorkerOutput:
                return _WorkerOutput()

            async def run(self, input: _WorkerInput) -> _WorkerOutput:
                return _WorkerOutput()

        client = _make_mock_client()

        with mock.patch(
            "application_sdk.execution._temporal.worker.Worker"
        ) as MockWorker:
            MockWorker.return_value = mock.MagicMock()
            default = create_worker(client)
            zeroed = create_worker(client, shutdown_drain_delay_seconds=0)

        assert default._shutdown_drain_delay_seconds == SHUTDOWN_DRAIN_DELAY_SECONDS
        assert SHUTDOWN_DRAIN_DELAY_SECONDS > 0
        assert zeroed._shutdown_drain_delay_seconds == 0

    def test_create_worker_includes_observability_trio(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """LogInterceptor, MetricsInterceptor, TraceInterceptor are
        unconditional, behind RunFlagsInterceptor, which pins the run-shaping
        flags ahead of every interceptor that reads them."""
        monkeypatch.setenv("APPLICATION_SDK_ENABLE_EVENT_INTERCEPTOR", "true")
        monkeypatch.setenv("APPLICATION_SDK_ENABLE_CLEANUP_INTERCEPTOR", "true")

        class _InterceptorApp(App):
            @task(timeout_seconds=60)
            async def some_task(self, input: _WorkerInput) -> _WorkerOutput:
                return _WorkerOutput()

            async def run(self, input: _WorkerInput) -> _WorkerOutput:
                return _WorkerOutput()

        client = _make_mock_client()
        interceptors_used: list = []

        def capture_worker(*args, **kwargs):
            interceptors_used.extend(kwargs.get("interceptors", []))
            return mock.MagicMock()

        with mock.patch(
            "application_sdk.execution._temporal.worker.Worker",
            side_effect=capture_worker,
        ):
            create_worker(client)

        interceptor_types = [type(i).__name__ for i in interceptors_used]
        assert interceptor_types[0] == "RunFlagsInterceptor"
        assert "LogInterceptor" in interceptor_types
        assert "MetricsInterceptor" in interceptor_types
        assert "TraceInterceptor" in interceptor_types
        assert "EventInterceptor" in interceptor_types
        # CleanupInterceptor is no longer registered — cleanup is via App.on_complete()
        assert "CleanupInterceptor" not in interceptor_types

    def test_event_interceptor_stays_registered_when_disabled_via_env(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Events off at worker start no longer drops the event interceptor.

        A run that started on a pod with events on must replay here, and its
        history has ``publish_event`` commands. So the workflow side and the
        ``publish_event`` activity stay registered, and the worker's "off" is
        carried by RunFlagsInterceptor, which pins it on runs this worker
        starts. Only the activity start/end events (not workflow commands)
        follow the worker's value directly.
        """
        monkeypatch.setenv("APPLICATION_SDK_ENABLE_EVENT_INTERCEPTOR", "false")
        monkeypatch.setenv("APPLICATION_SDK_ENABLE_CLEANUP_INTERCEPTOR", "true")

        class _NoEventApp(App):
            @task(timeout_seconds=60)
            async def no_event_task(self, input: _WorkerInput) -> _WorkerOutput:
                return _WorkerOutput()

            async def run(self, input: _WorkerInput) -> _WorkerOutput:
                return _WorkerOutput()

        from application_sdk.execution._temporal.interceptors.events import (
            EventActivityInboundInterceptor,
            EventInterceptor,
            publish_event,
        )
        from application_sdk.execution._temporal.run_flags import (
            RunFlags,
            RunFlagsInterceptor,
        )

        client = _make_mock_client()
        interceptors_used: list = []
        activities_used: list = []

        def capture_worker(*args, **kwargs):
            interceptors_used.extend(kwargs.get("interceptors", []))
            activities_used.extend(kwargs.get("activities", []))
            return mock.MagicMock()

        with mock.patch(
            "application_sdk.execution._temporal.worker.Worker",
            side_effect=capture_worker,
        ):
            create_worker(client)

        interceptor_types = [type(i).__name__ for i in interceptors_used]
        assert "EventInterceptor" in interceptor_types
        assert publish_event in activities_used
        run_flags = interceptors_used[0]
        assert isinstance(run_flags, RunFlagsInterceptor)
        assert run_flags._inbound_cls._live == RunFlags(events=False, cleanup=True)
        (events,) = [i for i in interceptors_used if isinstance(i, EventInterceptor)]
        assert not isinstance(
            events.intercept_activity(mock.MagicMock()),
            EventActivityInboundInterceptor,
        )
        # The observability trio still runs.
        assert "LogInterceptor" in interceptor_types
        assert "MetricsInterceptor" in interceptor_types
        assert "TraceInterceptor" in interceptor_types

    def test_all_registered_apps_activities_included(self) -> None:
        class _FilterAppA(App):
            @task(timeout_seconds=60)
            async def task_alpha(self, input: _FilterIn1) -> _FilterOut1:
                return _FilterOut1()

            async def run(self, input: _FilterIn1) -> _FilterOut1:
                return _FilterOut1()

        class _FilterAppB(App):
            @task(timeout_seconds=60)
            async def task_beta(self, input: _FilterIn2) -> _FilterOut2:
                return _FilterOut2()

            async def run(self, input: _FilterIn2) -> _FilterOut2:
                return _FilterOut2()

        client = _make_mock_client()
        activities_used: list = []

        def capture_worker(*args, **kwargs):
            activities_used.extend(kwargs.get("activities", []))
            return mock.MagicMock()

        with mock.patch(
            "application_sdk.execution._temporal.worker.Worker",
            side_effect=capture_worker,
        ):
            create_worker(client)

        # Activities from both apps should be present
        user_app_names = {
            a._task_metadata.app_name  # type: ignore[attr-defined]
            for a in activities_used
            if hasattr(a, "_task_metadata")
        }
        assert "_filter-app-a" in user_app_names
        assert "_filter-app-b" in user_app_names

    def test_gate_registration_deduped_across_versions(self) -> None:
        """An app registered under multiple versions must register the gate
        activity ONCE — list_all() returns one entry per version, and two
        activities named {app}:preflight crash the worker at boot."""

        class _MultiVersionApp(App):
            async def run(self, input: _WorkerInput) -> _WorkerOutput:
                return _WorkerOutput()

        meta = AppRegistry.get_instance().list_all()[0]
        AppRegistry.get_instance().register(
            name=meta.name,
            version="9.9.9",
            app_cls=meta.app_cls,
            input_type=meta.input_type,
            output_type=meta.output_type,
        )
        assert len(AppRegistry.get_instance().list_all()) == 2

        client = _make_mock_client()
        captured: dict = {}

        def capture_worker(*args, **kwargs):
            captured["activities"] = list(kwargs.get("activities", []))
            return mock.MagicMock()

        with mock.patch(
            "application_sdk.execution._temporal.worker.Worker",
            side_effect=capture_worker,
        ):
            create_worker(client)

        gate_names = [
            getattr(a, "__temporal_activity_definition").name
            for a in captured["activities"]
            if hasattr(a, "__temporal_activity_definition")
            and getattr(a, "__temporal_activity_definition").name.endswith(":preflight")
        ]
        assert gate_names == list(dict.fromkeys(gate_names))  # no duplicate names
        assert len(gate_names) == 1

    def test_hard_app_registers_gate_and_logs_boot_line(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """An app declaring ``preflight_gate_mode = "hard"`` drives the
        ``create_worker`` glue end to end: the ``name -> app_cls`` map resolves
        ``enforce=True``, the gate activity registers under ``{app}:preflight``,
        and the boot INFO line fires so the hard posture is visible in logs."""

        class _HardGateApp(App):
            preflight_gate_mode = "hard"

            async def run(self, input: _WorkerInput) -> _WorkerOutput:
                return _WorkerOutput()

        app_name = AppRegistry.get_instance().list_all()[0].name

        client = _make_mock_client()
        captured: dict = {}

        def capture_worker(*args, **kwargs):
            captured["activities"] = list(kwargs.get("activities", []))
            return mock.MagicMock()

        with (
            mock.patch(
                "application_sdk.execution._temporal.worker.Worker",
                side_effect=capture_worker,
            ),
            mock.patch(
                "application_sdk.execution._temporal.worker.logger"
            ) as mock_logger,
        ):
            create_worker(client)

        gate_names = [
            getattr(a, "__temporal_activity_definition").name
            for a in captured["activities"]
            if hasattr(a, "__temporal_activity_definition")
            and getattr(a, "__temporal_activity_definition").name.endswith(":preflight")
        ]
        assert f"{app_name}:preflight" in gate_names

        hard_boot_calls = [
            call
            for call in mock_logger.info.call_args_list
            if call.args and "HARD" in call.args[0] and app_name in call.args
        ]
        assert len(hard_boot_calls) == 1

    def test_task_named_preflight_collides_with_gate(self) -> None:
        """A bare @task named `preflight` registers as {app}:preflight, colliding
        with the injected gate. create_worker must fail with a descriptive error,
        not the opaque temporalio duplicate-activity ValueError."""

        class _CollidingApp(App):
            @task(timeout_seconds=60)
            async def preflight(self, input: _WorkerInput) -> _WorkerOutput:
                return _WorkerOutput()

            async def run(self, input: _WorkerInput) -> _WorkerOutput:
                return _WorkerOutput()

        client = _make_mock_client()
        with pytest.raises(WorkerActivityNameCollisionError) as excinfo:
            create_worker(client)
        assert "preflight" in str(excinfo.value)

    def test_store_assert_workflow_registered_on_every_worker(self) -> None:
        """FND-3571: registered whatever ATLAN_STORE_ASSERT_ENABLED says — the
        gate is checked at run time, so start-up is identical everywhere."""
        from application_sdk.execution._temporal.store_assert import (
            STORE_ASSERT_ACTIVITY_NAME,
            StoreAssertWorkflow,
        )

        class _PlainApp(App):
            async def run(self, input: _WorkerInput) -> _WorkerOutput:
                return _WorkerOutput()

        captured: dict = {}

        def capture_worker(*args, **kwargs):
            captured.update(kwargs)
            return mock.MagicMock()

        with mock.patch(
            "application_sdk.execution._temporal.worker.Worker",
            side_effect=capture_worker,
        ):
            create_worker(_make_mock_client())

        assert StoreAssertWorkflow in captured["workflows"]
        activity_names = {
            getattr(a, "__temporal_activity_definition").name  # type: ignore[union-attr]
            for a in captured["activities"]
            if hasattr(a, "__temporal_activity_definition")
        }
        assert STORE_ASSERT_ACTIVITY_NAME in activity_names

    def test_task_named_like_store_assert_collides(self) -> None:
        class Sdk(App):
            @task(timeout_seconds=60, name="store-assert")
            async def clash(self, input: _WorkerInput) -> _WorkerOutput:
                return _WorkerOutput()

            async def run(self, input: _WorkerInput) -> _WorkerOutput:
                return _WorkerOutput()

        with pytest.raises(WorkerActivityNameCollisionError, match="sdk:store-assert"):
            create_worker(_make_mock_client())

    def test_rejects_caller_supplied_log_interceptor(self) -> None:
        """``create_worker(interceptors=[LogInterceptor()])`` must fail loudly:
        the SDK adds the observability trio automatically and a duplicate would
        double-count metrics and emit duplicate lifecycle log lines."""
        from application_sdk.execution._temporal.interceptors.log import LogInterceptor

        class _DupApp(App):
            async def run(self, input: _WorkerInput) -> _WorkerOutput:
                return _WorkerOutput()

        client = _make_mock_client()
        with pytest.raises(WorkerInterceptorDuplicateError):
            create_worker(client, interceptors=[LogInterceptor()])

    def test_rejects_caller_supplied_metrics_interceptor(self) -> None:
        from application_sdk.execution._temporal.interceptors.metrics import (
            MetricsInterceptor,
        )

        class _DupApp(App):
            async def run(self, input: _WorkerInput) -> _WorkerOutput:
                return _WorkerOutput()

        client = _make_mock_client()
        with pytest.raises(WorkerInterceptorDuplicateError):
            create_worker(client, interceptors=[MetricsInterceptor()])

    def test_rejects_caller_supplied_trace_interceptor(self) -> None:
        from application_sdk.execution._temporal.interceptors.trace import (
            TraceInterceptor,
        )

        class _DupApp(App):
            async def run(self, input: _WorkerInput) -> _WorkerOutput:
                return _WorkerOutput()

        client = _make_mock_client()
        with pytest.raises(WorkerInterceptorDuplicateError):
            create_worker(client, interceptors=[TraceInterceptor()])

    # ── sizing telemetry wiring ───────────────────────────────────────────

    def _interceptors_for(self, monkeypatch, **env) -> list:
        """Return the interceptor list ``create_worker`` hands to Temporal."""

        class _SizingApp(App):
            async def run(self, input: _WorkerInput) -> _WorkerOutput:
                return _WorkerOutput()

        for key in (
            "APPLICATION_SDK_ENABLE_SIZING_TELEMETRY",
            "APPLICATION_SDK_SIZING_TELEMETRY_ACTIVITIES",
        ):
            monkeypatch.delenv(key, raising=False)
        for key, value in env.items():
            monkeypatch.setenv(key, value)

        client = _make_mock_client()
        captured: dict = {}

        def capture_worker(*args, **kwargs):
            captured.update(kwargs)
            return mock.MagicMock()

        with mock.patch(
            "application_sdk.execution._temporal.worker.Worker",
            side_effect=capture_worker,
        ):
            create_worker(client)
        return list(captured.get("interceptors") or [])

    def _has_sizing(self, interceptors: list) -> bool:
        return any(
            type(i).__name__ == "SizingTelemetryInterceptor" for i in interceptors
        )

    def test_sizing_interceptor_absent_by_default(self, monkeypatch) -> None:
        """A version bump alone must not start measuring anything."""
        assert self._has_sizing(self._interceptors_for(monkeypatch)) is False

    def test_sizing_interceptor_absent_when_enabled_with_no_allow_list(
        self, monkeypatch
    ) -> None:
        """Enabled but unnamed collects nothing — and is not even attached."""
        interceptors = self._interceptors_for(
            monkeypatch, APPLICATION_SDK_ENABLE_SIZING_TELEMETRY="true"
        )
        assert self._has_sizing(interceptors) is False

    def test_sizing_interceptor_attached_for_named_activities(
        self, monkeypatch
    ) -> None:
        interceptors = self._interceptors_for(
            monkeypatch,
            APPLICATION_SDK_ENABLE_SIZING_TELEMETRY="true",
            APPLICATION_SDK_SIZING_TELEMETRY_ACTIVITIES="merge,fetch_entities",
        )
        sizing = [
            i for i in interceptors if type(i).__name__ == "SizingTelemetryInterceptor"
        ]
        assert len(sizing) == 1
        assert sizing[0]._activities == frozenset({"merge", "fetch_entities"})

    # ── sizing drain on shutdown ──────────────────────────────────────────

    async def test_shutdown_drains_buffered_sizing_rows(self, monkeypatch) -> None:
        """The last batch of a pod's life must not die with the process: these pools
        scale to zero, so the tail of every pod would be lost.
        """
        monkeypatch.setenv("APPLICATION_SDK_ENABLE_SIZING_TELEMETRY", "true")
        monkeypatch.setenv("APPLICATION_SDK_SIZING_TELEMETRY_ACTIVITIES", "merge")

        drained = []

        async def fake_drain() -> None:
            drained.append(True)

        monkeypatch.setattr(
            "application_sdk.observability.sizing_sink.drain", fake_drain
        )

        wrapper = _WorkerWrapperForDrain()
        await wrapper.__aexit__(None)
        assert drained == [True], "shutdown did not drain the sizing sink"

    async def test_shutdown_skips_drain_when_collection_is_off(
        self, monkeypatch
    ) -> None:
        """The default path must not import or touch the sink at all."""
        monkeypatch.delenv("APPLICATION_SDK_ENABLE_SIZING_TELEMETRY", raising=False)

        drained = []

        async def fake_drain() -> None:
            drained.append(True)

        monkeypatch.setattr(
            "application_sdk.observability.sizing_sink.drain", fake_drain
        )

        wrapper = _WorkerWrapperForDrain()
        await wrapper.__aexit__(None)
        assert drained == []

    async def test_a_failing_drain_does_not_break_shutdown(self, monkeypatch) -> None:
        """Telemetry must never hold up or fail a shutdown."""
        monkeypatch.setenv("APPLICATION_SDK_ENABLE_SIZING_TELEMETRY", "true")
        monkeypatch.setenv("APPLICATION_SDK_SIZING_TELEMETRY_ACTIVITIES", "merge")

        async def boom() -> None:
            raise RuntimeError("object store unreachable")

        monkeypatch.setattr("application_sdk.observability.sizing_sink.drain", boom)

        wrapper = _WorkerWrapperForDrain()
        await wrapper.__aexit__(None)  # must not raise

    def test_sizing_interceptor_absent_when_list_set_but_switch_off(
        self, monkeypatch
    ) -> None:
        """The master switch wins, so collection stops without editing lists."""
        interceptors = self._interceptors_for(
            monkeypatch, APPLICATION_SDK_SIZING_TELEMETRY_ACTIVITIES="merge"
        )
        assert self._has_sizing(interceptors) is False

    # ── max_concurrent_workflow_tasks (BLDX-1282) ─────────────────────────

    def test_max_concurrent_workflow_tasks_forwarded_when_set(self) -> None:
        """When set, max_concurrent_workflow_tasks reaches Temporal's Worker(...)."""

        class _MCWTApp(App):
            async def run(self, input: _WorkerInput) -> _WorkerOutput:
                return _WorkerOutput()

        client = _make_mock_client()
        captured: dict = {}

        def capture_worker(*args, **kwargs):
            captured.update(kwargs)
            return mock.MagicMock()

        with mock.patch(
            "application_sdk.execution._temporal.worker.Worker",
            side_effect=capture_worker,
        ):
            create_worker(client, max_concurrent_workflow_tasks=5)

        assert captured["max_concurrent_workflow_tasks"] == 5

    def test_max_concurrent_workflow_tasks_omitted_when_none(self) -> None:
        """When None (default), the kwarg is NOT forwarded — leaves Temporal's default in effect."""

        class _MCWTDefaultApp(App):
            async def run(self, input: _WorkerInput) -> _WorkerOutput:
                return _WorkerOutput()

        client = _make_mock_client()
        captured: dict = {}

        def capture_worker(*args, **kwargs):
            captured.update(kwargs)
            return mock.MagicMock()

        with mock.patch(
            "application_sdk.execution._temporal.worker.Worker",
            side_effect=capture_worker,
        ):
            create_worker(client)

        # Critical: passing None would override Temporal's default with None
        # and break worker construction. The param must be absent entirely.
        assert "max_concurrent_workflow_tasks" not in captured

    # ── max_concurrent_activities default (FND-4646) ──────────────────────

    def _create_capturing(self, **kwargs: int) -> tuple[dict, mock.MagicMock]:
        class _SlotsApp(App):
            async def run(self, input: _WorkerInput) -> _WorkerOutput:
                return _WorkerOutput()

        captured: dict = {}

        def capture_worker(*args, **kwargs):
            captured.update(kwargs)
            return mock.MagicMock()

        mock_logger = mock.MagicMock()
        with (
            mock.patch(
                "application_sdk.execution._temporal.worker.Worker",
                side_effect=capture_worker,
            ),
            mock.patch(
                "application_sdk.execution._temporal.worker.logger", mock_logger
            ),
        ):
            create_worker(_make_mock_client(), **kwargs)
        return captured, mock_logger

    @staticmethod
    def _slots_log(mock_logger: mock.MagicMock) -> str:
        for call in mock_logger.info.call_args_list:
            if call.args and str(call.args[0]).startswith("Activity slots"):
                return str(call.args[0]) % call.args[1:]
        raise AssertionError("no 'Activity slots' startup log")

    def test_activity_slots_derived_from_a_small_pod(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A 1-CPU, 512 MiB pod on a big node lands on the floor, 16, not 100."""
        monkeypatch.delenv("TEMPORAL_MAX_CONCURRENT_ACTIVITIES", raising=False)
        monkeypatch.setenv("K8S_POD_MEMORY_LIMIT", "512Mi")
        monkeypatch.setattr(
            "application_sdk.execution._temporal.worker.available_cpus", lambda: 1
        )

        captured, mock_logger = self._create_capturing()

        assert captured["max_concurrent_activities"] == 16
        line = self._slots_log(mock_logger)
        assert "derived from 1 available CPUs" in line
        assert str(512 * 1024**2) in line

    def test_activity_slots_bounded_by_the_cgroup_memory_limit(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path
    ) -> None:
        """The enforced cgroup limit, not only the env var, bounds the slots."""
        from application_sdk.observability import cgroup

        limit = tmp_path / "memory.max"
        limit.write_text(str(3 * 1024**3))
        monkeypatch.setattr(cgroup, "_MEMORY_LIMIT_PATHS", (str(limit),))
        monkeypatch.delenv("TEMPORAL_MAX_CONCURRENT_ACTIVITIES", raising=False)
        monkeypatch.delenv("K8S_POD_MEMORY_LIMIT", raising=False)
        monkeypatch.setattr(
            "application_sdk.execution._temporal.worker.available_cpus", lambda: 16
        )

        captured, _ = self._create_capturing()

        # min(100, 32 x 16, 3 GiB // 64 MiB) = 48
        assert captured["max_concurrent_activities"] == 48

    def test_activity_slots_env_override_wins(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("TEMPORAL_MAX_CONCURRENT_ACTIVITIES", "37")
        monkeypatch.setenv("K8S_POD_MEMORY_LIMIT", "1Gi")
        monkeypatch.setattr(
            "application_sdk.execution._temporal.worker.available_cpus", lambda: 1
        )

        captured, mock_logger = self._create_capturing()

        assert captured["max_concurrent_activities"] == 37
        assert self._slots_log(mock_logger) == (
            "Activity slots: 37 (TEMPORAL_MAX_CONCURRENT_ACTIVITIES)"
        )

    def test_activity_slots_passed_by_caller_win_and_are_logged(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("TEMPORAL_MAX_CONCURRENT_ACTIVITIES", "37")
        monkeypatch.setattr(
            "application_sdk.execution._temporal.worker.available_cpus",
            mock.Mock(side_effect=AssertionError("must not read the cgroup")),
        )

        captured, mock_logger = self._create_capturing(max_concurrent_activities=5)

        assert captured["max_concurrent_activities"] == 5
        assert self._slots_log(mock_logger) == (
            "Activity slots: 5 (passed to create_worker)"
        )

    def test_max_concurrent_workflow_tasks_in_start_event_params(self) -> None:
        """The configured value lands in worker_start observability params."""

        class _MCWTObsApp(App):
            async def run(self, input: _WorkerInput) -> _WorkerOutput:
                return _WorkerOutput()

        client = _make_mock_client()

        with mock.patch(
            "application_sdk.execution._temporal.worker.Worker",
            return_value=mock.MagicMock(),
        ):
            app_worker = create_worker(client, max_concurrent_workflow_tasks=3)

        assert app_worker._start_event_params["max_concurrent_workflow_tasks"] == 3

    def test_gate_registered_but_sdr_skipped_when_no_handler(
        self,
    ) -> None:
        """With no app Handler: the mandatory gate ({app}:preflight) is still
        registered (bound to DefaultHandler, no-op safe), but SDR is NOT — binding
        DefaultHandler to sdr:test_auth would fake a green auth check for an app
        that implements none. SDR exposes only capabilities the app actually has."""

        class _NoHandlerApp(App):
            async def run(self, input: _WorkerInput) -> _WorkerOutput:
                return _WorkerOutput()

        client = _make_mock_client()
        captured: dict = {}

        def capture_worker(*args, **kwargs):
            captured["workflows"] = list(kwargs.get("workflows", []))
            captured["activities"] = list(kwargs.get("activities", []))
            return mock.MagicMock()

        with mock.patch(
            "application_sdk.execution._temporal.worker.Worker",
            side_effect=capture_worker,
        ):
            create_worker(client)

        from application_sdk.execution._temporal.sdr import SDR_WORKFLOWS

        activity_names = {
            getattr(a, "__temporal_activity_definition").name  # type: ignore[union-attr]
            for a in captured["activities"]
            if hasattr(a, "__temporal_activity_definition")
        }
        # Gate is always registered.
        assert any(n.endswith(":preflight") for n in activity_names)
        # SDR is skipped entirely — no workflows, no sdr:* activities.
        for sdr_wf in SDR_WORKFLOWS:
            assert sdr_wf not in captured["workflows"]
        assert not any(n.startswith("sdr:") for n in activity_names)

    def test_sdr_workflows_registered_when_real_handler_provided(self) -> None:
        """When a REAL handler is provided (a DefaultHandler subclass counts),
        SDR workflows + activities are appended."""

        from application_sdk.handler.base import DefaultHandler

        class _RealHandler(DefaultHandler):
            """A real handler — not the bare DefaultHandler sentinel."""

        class _WithHandlerApp(App):
            async def run(self, input: _WorkerInput) -> _WorkerOutput:
                return _WorkerOutput()

        client = _make_mock_client()
        captured: dict = {}

        def capture_worker(*args, **kwargs):
            captured["workflows"] = list(kwargs.get("workflows", []))
            captured["activities"] = list(kwargs.get("activities", []))
            return mock.MagicMock()

        with mock.patch(
            "application_sdk.execution._temporal.worker.Worker",
            side_effect=capture_worker,
        ):
            create_worker(client, handler=_RealHandler())

        from application_sdk.execution._temporal.sdr import SDR_WORKFLOWS

        for sdr_wf in SDR_WORKFLOWS:
            assert sdr_wf in captured["workflows"]
        activity_names = {
            getattr(a, "__temporal_activity_definition").name  # type: ignore[union-attr]
            for a in captured["activities"]
            if hasattr(a, "__temporal_activity_definition")
        }
        assert {
            "sdr:test_auth",
            "sdr:preflight_check",
            "sdr:fetch_metadata",
        }.issubset(activity_names)

    def test_sdr_skipped_for_bare_default_handler(self) -> None:
        """Combined mode passes a bare DefaultHandler() (to also serve HTTP) for a
        handler-less app. SDR must still be skipped — binding it would fake a green
        sdr:test_auth — while the mandatory gate is registered."""

        from application_sdk.handler.base import DefaultHandler

        class _BareApp(App):
            async def run(self, input: _WorkerInput) -> _WorkerOutput:
                return _WorkerOutput()

        client = _make_mock_client()
        captured: dict = {}

        def capture_worker(*args, **kwargs):
            captured["workflows"] = list(kwargs.get("workflows", []))
            captured["activities"] = list(kwargs.get("activities", []))
            return mock.MagicMock()

        with mock.patch(
            "application_sdk.execution._temporal.worker.Worker",
            side_effect=capture_worker,
        ):
            create_worker(client, handler=DefaultHandler())

        from application_sdk.execution._temporal.sdr import SDR_WORKFLOWS

        activity_names = {
            getattr(a, "__temporal_activity_definition").name  # type: ignore[union-attr]
            for a in captured["activities"]
            if hasattr(a, "__temporal_activity_definition")
        }
        assert any(n.endswith(":preflight") for n in activity_names)  # gate present
        for sdr_wf in SDR_WORKFLOWS:
            assert sdr_wf not in captured["workflows"]
        assert not any(n.startswith("sdr:") for n in activity_names)

    def test_sdr_opt_out_via_enable_sdr_flag(self) -> None:
        """``enable_sdr=False`` suppresses SDR even when a real handler is provided."""

        from application_sdk.handler.base import DefaultHandler

        class _RealHandler(DefaultHandler):
            """A real handler — so the skip is attributable to enable_sdr=False."""

        class _OptOutApp(App):
            async def run(self, input: _WorkerInput) -> _WorkerOutput:
                return _WorkerOutput()

        client = _make_mock_client()
        captured: dict = {}

        def capture_worker(*args, **kwargs):
            captured["workflows"] = list(kwargs.get("workflows", []))
            captured["activities"] = list(kwargs.get("activities", []))
            return mock.MagicMock()

        with mock.patch(
            "application_sdk.execution._temporal.worker.Worker",
            side_effect=capture_worker,
        ):
            create_worker(client, handler=_RealHandler(), enable_sdr=False)

        from application_sdk.execution._temporal.sdr import SDR_WORKFLOWS

        for sdr_wf in SDR_WORKFLOWS:
            assert sdr_wf not in captured["workflows"]
        activity_names = {
            getattr(a, "__temporal_activity_definition").name  # type: ignore[union-attr]
            for a in captured["activities"]
            if hasattr(a, "__temporal_activity_definition")
        }
        # SDR activities suppressed, but the mandatory preflight gate is a core
        # lifecycle activity — it must register regardless of the SDR opt-out.
        assert not any(n.startswith("sdr:") for n in activity_names)
        assert any(n.endswith(":preflight") for n in activity_names)

    def test_passthrough_modules_included_in_sandbox(self) -> None:
        class _SandboxApp(App):
            async def run(self, input: _WorkerInput) -> _WorkerOutput:
                return _WorkerOutput()

        client = _make_mock_client()
        sandbox_configs: list = []

        def capture_worker(*args, **kwargs):
            runner = kwargs.get("workflow_runner")
            if runner is not None:
                sandbox_configs.append(runner)
            return mock.MagicMock()

        with mock.patch(
            "application_sdk.execution._temporal.worker.Worker",
            side_effect=capture_worker,
        ):
            create_worker(client, passthrough_modules={"my_custom_module"})

        assert len(sandbox_configs) == 1
        assert "my_custom_module" in sandbox_configs[0].restrictions.passthrough_modules

    def test_app_package_is_sandboxed_and_host_libraries_pass_through(self) -> None:
        """The app's own package is re-imported in the sandbox; libraries are not.

        create_worker used to pass every registered app module through, so
        app workflow code ran as host code that the sandbox never checked.
        """

        class _SandboxedApp(App):
            async def run(self, input: _WorkerInput) -> _WorkerOutput:
                return _WorkerOutput()

        client = _make_mock_client()
        runners: list = []

        def capture_worker(*args, **kwargs):
            runners.append(kwargs["workflow_runner"])
            return mock.MagicMock()

        with mock.patch(
            "application_sdk.execution._temporal.worker.Worker",
            side_effect=capture_worker,
        ):
            create_worker(client)

        passthrough = runners[0].restrictions.passthrough_modules
        app_package = _SandboxedApp.__module__.partition(".")[0]
        assert app_package == "tests"
        assert app_package not in passthrough
        assert _SandboxedApp.__module__ not in passthrough
        # A third-party library the host already imported passes through.
        assert "pydantic" in passthrough and "pytest" in passthrough
        # No package-root entry: the templates stay sandboxed.
        assert "application_sdk" not in passthrough
        assert "application_sdk.templates" not in passthrough
        assert "application_sdk.app" in passthrough


class TestAppWorker:
    """Tests for AppWorker wrapper."""

    @pytest.fixture(autouse=True)
    def _no_dapr_sidecar(self) -> Iterator[None]:
        """Answer the worker_start binding-type read without a sidecar.

        ``_emit_worker_start_event`` asks the live Dapr sidecar for its
        component types. Unpatched, every test here opened a real connection
        to ``localhost:3500``: refused at once on Linux, but ~1s per address on
        Windows, which runs without the socket guard (FND-4304). An empty map
        is what the best-effort read returns when no sidecar answers.
        """
        with mock.patch(
            "application_sdk.infrastructure._dapr.http.get_dapr_component_types",
            new=mock.AsyncMock(return_value={}),
        ):
            yield

    async def test_run_emits_worker_start_event_before_delegating(self) -> None:
        mock_inner = mock.AsyncMock()
        mock_inner.run = mock.AsyncMock(return_value=None)

        app_worker = AppWorker(
            mock_inner,
            start_event_params={
                "task_queue": "test-queue",
                "app_name": "test-app",
                "workflow_count": 1,
                "activity_count": 2,
                "max_concurrent_activities": 100,
                "host": "localhost:7233",
                "namespace": "default",
            },
        )

        with mock.patch(
            "application_sdk.execution._temporal.worker._emit_worker_start_event"
        ) as mock_emit:
            mock_emit.return_value = None
            await app_worker.run()

        mock_emit.assert_called_once()
        mock_inner.run.assert_called_once()

    async def test_emit_worker_start_event_suppresses_binding_error(
        self,
    ) -> None:
        """BindingUnavailableError from missing eventstore binding is suppressed; worker starts normally."""
        from application_sdk.infrastructure.bindings import BindingUnavailableError

        mock_inner = mock.AsyncMock()
        mock_inner.run = mock.AsyncMock(return_value=None)

        app_worker = AppWorker(
            mock_inner,
            start_event_params={
                "task_queue": "test-queue",
                "app_name": "test-app",
                "workflow_count": 1,
                "activity_count": 2,
                "max_concurrent_activities": 100,
                "host": "localhost:7233",
                "namespace": "default",
            },
        )

        with mock.patch(
            "application_sdk.execution._temporal.interceptors.events._publish_event_via_binding",
            new=mock.AsyncMock(
                side_effect=BindingUnavailableError(message="binding not found")
            ),
        ):
            # Should NOT raise — BindingUnavailableError is caught inside _emit_worker_start_event
            await app_worker.run()

        mock_inner.run.assert_called_once()

    async def test_emit_worker_start_event_passes_direct_publish_timeout(
        self,
    ) -> None:
        """worker_start opts into the 20s direct-publish budget, not the 5s default."""
        from application_sdk.execution._temporal.interceptors.events import (
            WORKER_START_DIRECT_PUBLISH_TIMEOUT_SECONDS,
        )

        mock_inner = mock.AsyncMock()
        mock_inner.run = mock.AsyncMock(return_value=None)

        app_worker = AppWorker(
            mock_inner,
            start_event_params={
                "task_queue": "test-queue",
                "app_name": "test-app",
                "workflow_count": 1,
                "activity_count": 2,
                "max_concurrent_activities": 100,
                "host": "localhost:7233",
                "namespace": "default",
            },
        )

        with mock.patch(
            "application_sdk.execution._temporal.interceptors.events._publish_event_via_binding",
            new=mock.AsyncMock(),
        ) as mock_publish:
            await app_worker.run()

        mock_publish.assert_called_once()
        assert (
            mock_publish.call_args.kwargs["direct_publish_timeout"]
            == WORKER_START_DIRECT_PUBLISH_TIMEOUT_SECONDS
        )
        mock_inner.run.assert_called_once()

    async def test_emit_worker_start_event_suppresses_unexpected_errors(
        self,
    ) -> None:
        """All exceptions from event emission are suppressed; worker starts normally."""
        mock_inner = mock.AsyncMock()
        mock_inner.run = mock.AsyncMock(return_value=None)

        app_worker = AppWorker(
            mock_inner,
            start_event_params={
                "task_queue": "test-queue",
                "app_name": "test-app",
                "workflow_count": 1,
                "activity_count": 2,
                "max_concurrent_activities": 100,
                "host": "localhost:7233",
                "namespace": "default",
            },
        )

        with mock.patch(
            "application_sdk.execution._temporal.interceptors.events._publish_event_via_binding",
            new=mock.AsyncMock(side_effect=RuntimeError("unexpected")),
        ):
            # Should NOT raise — event emission is never on the critical path
            await app_worker.run()

        mock_inner.run.assert_called_once()

    async def test_a_key_derivation_failure_does_not_stop_the_worker(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """An SDR worker that cannot derive its agent_json key still starts.

        worker_start then carries no key, so Atlan keeps sending it plaintext.
        """
        from cryptography.exceptions import UnsupportedAlgorithm

        from application_sdk.credentials import envelope

        monkeypatch.setattr(envelope, "_is_sdr_agent", lambda: True)
        monkeypatch.setattr(envelope, "_derivation_failure_logged", False)

        def _boom() -> None:
            raise UnsupportedAlgorithm("no ML-KEM")

        monkeypatch.setattr(envelope, "worker_key_pair", _boom)
        mock_inner = mock.AsyncMock()
        mock_inner.run = mock.AsyncMock(return_value=None)
        app_worker = AppWorker(
            mock_inner,
            start_event_params={
                "task_queue": "test-queue",
                "app_name": "test-app",
                "workflow_count": 1,
                "activity_count": 2,
                "max_concurrent_activities": 100,
                "host": "localhost:7233",
                "namespace": "default",
            },
        )

        with mock.patch(
            "application_sdk.execution._temporal.interceptors.events._publish_event_via_binding",
            new=mock.AsyncMock(),
        ) as mock_publish:
            await app_worker.run()

        mock_publish.assert_called_once()
        assert mock_publish.call_args[0][0].data.get("agent_json_public_key") is None
        mock_inner.run.assert_called_once()

    async def test_aenter_emits_event_and_returns_inner_worker(self) -> None:
        mock_inner = mock.AsyncMock()
        mock_inner.__aenter__ = mock.AsyncMock(return_value=mock_inner)
        mock_inner.__aexit__ = mock.AsyncMock(return_value=None)

        app_worker = AppWorker(
            mock_inner,
            start_event_params={
                "task_queue": "test-queue",
                "app_name": "test-app",
                "workflow_count": 0,
                "activity_count": 0,
                "max_concurrent_activities": 100,
            },
        )

        with mock.patch(
            "application_sdk.execution._temporal.worker._emit_worker_start_event"
        ) as mock_emit:
            mock_emit.return_value = None
            result = await app_worker.__aenter__()

        mock_emit.assert_called_once()
        assert result is mock_inner


class TestLivenessInterceptorWiring:
    """create_worker wires the LivenessInterceptor only when on_activity given."""

    @staticmethod
    def _interceptor_types(on_activity) -> list[str]:
        class _LivenessApp(App):
            async def run(self, input: _WorkerInput) -> _WorkerOutput:
                return _WorkerOutput()

        client = _make_mock_client()
        captured: list = []

        def capture_worker(*args, **kwargs):
            captured.extend(kwargs.get("interceptors", []))
            return mock.MagicMock()

        with mock.patch(
            "application_sdk.execution._temporal.worker.Worker",
            side_effect=capture_worker,
        ):
            create_worker(client, on_activity=on_activity)

        return [type(i).__name__ for i in captured]

    def test_liveness_interceptor_registered_when_callback_supplied(self) -> None:
        types = self._interceptor_types(lambda: None)
        assert "LivenessInterceptor" in types

    def test_no_liveness_interceptor_without_callback(self) -> None:
        types = self._interceptor_types(None)
        assert "LivenessInterceptor" not in types
