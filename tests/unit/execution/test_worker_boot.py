"""Boot-time policy the worker resolves and logs.

Pool-to-queue resolution, the ``needs_lock`` no-effect warning, the
failure-exception types that fail a run instead of retrying it, the artifact
validation posture, the storage-verification wiring and the gate policy the
worker and workflow must agree on.
"""

from __future__ import annotations

import asyncio
from datetime import UTC
from unittest import mock

import pydantic
import pytest
from temporalio.exceptions import ActivityError
from temporalio.worker.workflow_sandbox import RestrictedWorkflowAccessError
from temporalio.workflow import NondeterminismError

from application_sdk.app.base import App
from application_sdk.app.task import task
from application_sdk.errors.leaves import (
    AppTimeoutError,
    DependencyUnavailableError,
    RateLimitedError,
)
from application_sdk.execution._temporal import preflight_gate as _preflight_gate_module
from application_sdk.execution._temporal.worker import (
    _resolve_verify_storage,
    create_worker,
)
from application_sdk.observability.logger_adaptor import GATE_MODE_KEY, GATE_TIMEOUT_KEY
from tests.unit.execution._worker_support import (
    _make_mock_client,
    _WorkerInput,
    _WorkerOutput,
)


class TestWorkerPoolQueueResolution:
    """ADR-0016 §3: startup pool→queue diagnostic log emitted by create_worker."""

    def _register_pooled_app(self, pool: str) -> None:
        class _PoolApp(App):
            @task(pool=pool)
            async def heavy_work(self, input: _WorkerInput) -> _WorkerOutput:
                return _WorkerOutput()

            async def run(self, input: _WorkerInput) -> _WorkerOutput:
                return _WorkerOutput()

    def _pool_map_from_info_calls(self, mock_logger: mock.MagicMock) -> dict | None:
        """Extract the pool-queue dict from logger.info('Pool queue map: %s', ...)."""
        for call in mock_logger.info.call_args_list:
            if call.args and "Pool queue map" in str(call.args[0]):
                return call.args[1]
        return None

    def test_explicit_env_var_logged(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Explicit ATLAN_POOL_HEAVY_QUEUE value appears in the startup info log."""
        monkeypatch.setenv("ATLAN_POOL_HEAVY_QUEUE", "dedicated-heavy")
        monkeypatch.delenv("ATLAN_TASK_QUEUE", raising=False)
        self._register_pooled_app("heavy")
        client = _make_mock_client()
        mock_logger = mock.MagicMock()
        with (
            mock.patch(
                "application_sdk.execution._temporal.worker.Worker"
            ) as MockWorker,
            mock.patch(
                "application_sdk.execution._temporal.worker.logger", mock_logger
            ),
        ):
            MockWorker.return_value = mock.MagicMock()
            create_worker(client)
        pool_map = self._pool_map_from_info_calls(mock_logger)
        assert pool_map is not None
        assert pool_map.get("heavy") == "dedicated-heavy"

    def test_derived_queue_logged(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """When no explicit override is set, derived queue appears in startup info log."""
        monkeypatch.delenv("ATLAN_POOL_HEAVY_QUEUE", raising=False)
        monkeypatch.setenv("ATLAN_TASK_QUEUE", "base-queue")
        self._register_pooled_app("heavy")
        client = _make_mock_client()
        mock_logger = mock.MagicMock()
        with (
            mock.patch(
                "application_sdk.execution._temporal.worker.Worker"
            ) as MockWorker,
            mock.patch(
                "application_sdk.execution._temporal.worker.logger", mock_logger
            ),
        ):
            MockWorker.return_value = mock.MagicMock()
            create_worker(client)
        pool_map = self._pool_map_from_info_calls(mock_logger)
        assert pool_map is not None
        assert pool_map.get("heavy") == "base-queue-heavy"

    def test_no_queue_warns(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """When neither env var is set, a warning naming the pool is emitted."""
        monkeypatch.delenv("ATLAN_POOL_HEAVY_QUEUE", raising=False)
        monkeypatch.delenv("ATLAN_TASK_QUEUE", raising=False)
        self._register_pooled_app("heavy")
        client = _make_mock_client()
        mock_logger = mock.MagicMock()
        with (
            mock.patch(
                "application_sdk.execution._temporal.worker.Worker"
            ) as MockWorker,
            mock.patch(
                "application_sdk.execution._temporal.worker.logger", mock_logger
            ),
        ):
            MockWorker.return_value = mock.MagicMock()
            create_worker(client)
        pool_warn = next(
            (
                c
                for c in mock_logger.warning.call_args_list
                if c.args and "no resolvable queue" in str(c.args[0])
            ),
            None,
        )
        assert pool_warn is not None
        assert pool_warn.args[1] == "heavy"


class TestNeedsLockNoEffectWarning:
    """FND-4888: needs_lock has no effect, so create_worker says so in its log.

    The decorator's DeprecationWarning fires at import, where default filters
    hide it in production; this warning is the one operators see.
    """

    def _lock_warnings(self, locked: bool) -> list[mock._Call]:
        from application_sdk.execution import needs_lock

        def _maybe_lock(fn):
            if not locked:
                return fn
            with pytest.warns(DeprecationWarning, match="needs_lock has no effect"):
                return needs_lock(max_locks=2)(fn)

        class _LockApp(App):
            @task
            @_maybe_lock
            async def fetch_tables(self, input: _WorkerInput) -> _WorkerOutput:
                return _WorkerOutput()

            async def run(self, input: _WorkerInput) -> _WorkerOutput:
                return _WorkerOutput()

        mock_logger = mock.MagicMock()
        with (
            mock.patch(
                "application_sdk.execution._temporal.worker.Worker"
            ) as MockWorker,
            mock.patch(
                "application_sdk.execution._temporal.worker.logger", mock_logger
            ),
        ):
            MockWorker.return_value = mock.MagicMock()
            create_worker(_make_mock_client())
        return [
            c
            for c in mock_logger.warning.call_args_list
            if c.args and "needs_lock" in str(c.args[0])
        ]

    def test_locked_task_is_named_in_a_warning(self) -> None:
        calls = self._lock_warnings(locked=True)
        assert len(calls) == 1
        assert "has no effect" in calls[0].args[0]
        assert calls[0].args[1] == ["fetch_tables"]

    def test_no_warning_without_needs_lock(self) -> None:
        assert self._lock_warnings(locked=False) == []


class TestWorkflowFailureExceptionTypes:
    """Pre-user-code failures must fail the run, not retry the task forever."""

    @staticmethod
    def _declared_types(
        fail_run_on_nondeterminism: bool = False,
    ) -> tuple[type[BaseException], ...]:
        class _FailureTypesApp(App):
            @task(timeout_seconds=60)
            async def do_work(self, input: _WorkerInput) -> _WorkerOutput:
                return _WorkerOutput()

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
            create_worker(
                _make_mock_client(),
                fail_run_on_nondeterminism=fail_run_on_nondeterminism,
            )

        return tuple(captured["workflow_failure_exception_types"])

    def test_undecodable_input_fails_the_run_terminally(self) -> None:
        assert issubclass(pydantic.ValidationError, self._declared_types())

    def test_retryable_errors_are_not_declared(self) -> None:
        declared = self._declared_types()
        for retryable in (
            RateLimitedError,
            DependencyUnavailableError,
            AppTimeoutError,
        ):
            assert not issubclass(retryable, declared), (
                f"{retryable.__name__} has default_retryable=True and must stay "
                "retryable; workflow_failure_exception_types is matched by type "
                "and cannot consult effective_retryable"
            )

    def test_cancellation_is_not_declared(self) -> None:
        declared = self._declared_types()
        assert not issubclass(asyncio.CancelledError, declared)
        assert not issubclass(ActivityError, declared)

    def test_production_retries_a_sandbox_refusal(self) -> None:
        """By default a non-deterministic workflow task waits for a fixed build."""
        declared = self._declared_types()
        assert not issubclass(RestrictedWorkflowAccessError, declared)
        assert not issubclass(NondeterminismError, declared)

    def test_opt_in_fails_the_run_on_nondeterminism(self) -> None:
        """A test worker fails the run, so its caller sees the error (FND-5513)."""
        declared = self._declared_types(fail_run_on_nondeterminism=True)
        assert issubclass(RestrictedWorkflowAccessError, declared)
        assert issubclass(NondeterminismError, declared)
        # Additive: the terminal input-decode failure is still declared.
        assert issubclass(pydantic.ValidationError, declared)


class TestArtifactValidationPostureAtBoot:
    """The boot-time denominator for artifact validation (FND-692, ADR-0020).

    Artifact validation rides the activity interceptor rather than a registered
    activity, so the worker's only job for it is this row — and the row has to fire
    for **every** app, because an app whose tasks hand off no artifacts emits no
    outcome row at all and is otherwise indistinguishable from one that never
    registered.
    """

    @staticmethod
    def _posture_rows(logger: mock.MagicMock) -> list[dict]:
        from application_sdk.observability.events import (
            ARTIFACT_VALIDATION_POSTURE_EVENT,
        )

        return [
            call.kwargs
            for call in logger.info.call_args_list
            if call.args and call.args[0] == ARTIFACT_VALIDATION_POSTURE_EVENT
        ]

    def _build(self, monkeypatch: pytest.MonkeyPatch) -> list[dict]:
        from application_sdk.validation import interceptor as interceptor_module

        client = _make_mock_client()
        with mock.patch(
            "application_sdk.execution._temporal.worker.Worker"
        ) as MockWorker:
            MockWorker.return_value = mock.MagicMock()
            with mock.patch.object(interceptor_module, "logger") as logger:
                create_worker(client)
            return self._posture_rows(logger)

    def test_a_soft_app_still_emits_exactly_one_row(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv("ATLAN_ARTIFACT_VALIDATION_MODE", raising=False)

        class _SoftPostureApp(App):
            @task(timeout_seconds=60)
            async def do_work(self, input: _WorkerInput) -> _WorkerOutput:
                return _WorkerOutput()

            async def run(self, input: _WorkerInput) -> _WorkerOutput:
                return _WorkerOutput()

        rows = self._build(monkeypatch)
        assert len(rows) == 1
        assert rows[0]["app_name"] == "_soft-posture-app"
        assert rows[0]["artifact_validation_mode"] == "soft"

    def test_a_hard_app_reports_hard(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.delenv("ATLAN_ARTIFACT_VALIDATION_MODE", raising=False)

        class _HardPostureApp(App):
            artifact_validation_mode = "hard"

            @task(timeout_seconds=60)
            async def do_work(self, input: _WorkerInput) -> _WorkerOutput:
                return _WorkerOutput()

            async def run(self, input: _WorkerInput) -> _WorkerOutput:
                return _WorkerOutput()

        rows = self._build(monkeypatch)
        assert [r["artifact_validation_mode"] for r in rows] == ["hard"]

    def test_the_env_override_is_what_the_row_reports(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Otherwise the boot row would advertise a posture the deployment had
        already stood down."""
        monkeypatch.setenv("ATLAN_ARTIFACT_VALIDATION_MODE", "soft")

        class _OverriddenPostureApp(App):
            artifact_validation_mode = "hard"

            @task(timeout_seconds=60)
            async def do_work(self, input: _WorkerInput) -> _WorkerOutput:
                return _WorkerOutput()

            async def run(self, input: _WorkerInput) -> _WorkerOutput:
                return _WorkerOutput()

        rows = self._build(monkeypatch)
        assert [r["artifact_validation_mode"] for r in rows] == ["soft"]

    def test_the_kill_switch_reports_off_rather_than_a_posture(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv("ATLAN_ARTIFACT_VALIDATION_MODE", raising=False)
        monkeypatch.setattr(
            "application_sdk.constants.VALIDATE_ARTIFACTS", False, raising=False
        )

        class _DisabledPostureApp(App):
            artifact_validation_mode = "hard"

            @task(timeout_seconds=60)
            async def do_work(self, input: _WorkerInput) -> _WorkerOutput:
                return _WorkerOutput()

            async def run(self, input: _WorkerInput) -> _WorkerOutput:
                return _WorkerOutput()

        rows = self._build(monkeypatch)
        assert [r["artifact_validation_mode"] for r in rows] == ["off"]

    def test_one_row_per_app_not_per_task(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The posture is a property of the app; emitting it per task would
        multiply the denominator by an app's task count."""
        monkeypatch.delenv("ATLAN_ARTIFACT_VALIDATION_MODE", raising=False)

        class _MultiTaskPostureApp(App):
            @task(timeout_seconds=60)
            async def first(self, input: _WorkerInput) -> _WorkerOutput:
                return _WorkerOutput()

            @task(timeout_seconds=60)
            async def second(self, input: _WorkerInput) -> _WorkerOutput:
                return _WorkerOutput()

            async def run(self, input: _WorkerInput) -> _WorkerOutput:
                return _WorkerOutput()

        assert len(self._build(monkeypatch)) == 1


class TestPreflightVerifyStorageWiring:
    """``App.preflight_verify_storage`` -> the gate activity's ``verify_storage``.

    The activity-level suite passes ``verify_storage=True`` straight to
    ``build_preflight_gate_activity``, so nothing there exercises the ClassVar or
    the worker glue that reads it: both could regress to permanently-off with
    every existing test still green.
    """

    @staticmethod
    def _captured_verify_storage(monkeypatch) -> list[bool]:
        """Build a worker, returning the ``verify_storage`` of every gate built."""
        seen: list[bool] = []
        real = _preflight_gate_module.build_preflight_gate_activity

        def spy(*args, **kwargs):
            seen.append(kwargs["verify_storage"])
            return real(*args, **kwargs)

        with (
            mock.patch.object(
                _preflight_gate_module, "build_preflight_gate_activity", spy
            ),
            mock.patch("application_sdk.execution._temporal.worker.Worker"),
        ):
            create_worker(_make_mock_client())
        return seen

    def test_declared_true_reaches_the_gate(self, monkeypatch) -> None:
        """The ClassVar is the opt-in: declaring it must switch the gate on."""

        class _VerifyingApp(App):
            preflight_verify_storage = True

            async def run(self, input: _WorkerInput) -> _WorkerOutput:
                return _WorkerOutput()

        assert self._captured_verify_storage(monkeypatch) == [True]

    def test_default_is_off(self, monkeypatch) -> None:
        """An app that declares nothing must not be probing storage."""

        class _PlainApp(App):
            async def run(self, input: _WorkerInput) -> _WorkerOutput:
                return _WorkerOutput()

        assert self._captured_verify_storage(monkeypatch) == [False]

    def test_resolver_handles_an_unresolvable_app(self) -> None:
        """``app_cls`` is ``None`` when no app is SDR-registered.

        ``gate_app_names`` falls back to the resolved service name while
        ``name_to_app_cls`` stays empty, so the gate is still registered with no
        class to read. Reading the ClassVar directly off ``None`` would raise and
        take out worker boot.
        """
        assert _resolve_verify_storage(None) is False

    def test_resolver_reads_the_declared_classvar(self) -> None:
        class _On(App):
            preflight_verify_storage = True

            async def run(self, input: _WorkerInput) -> _WorkerOutput:
                return _WorkerOutput()

        class _Off(App):
            async def run(self, input: _WorkerInput) -> _WorkerOutput:
                return _WorkerOutput()

        assert _resolve_verify_storage(_On) is True
        assert _resolve_verify_storage(_Off) is False


class _GateRoutedInput:
    """Carries credential routing, so the workflow frame schedules the gate."""

    extraction_method = "direct"
    credential_guid = "g-1"
    agent_json = None
    credential_ref = None


class TestWorkerAndWorkflowResolveTheSameGatePolicy:
    """The worker bakes mode, budget and attempts into the gate activity; the
    workflow reads the same ClassVars to build the retry policy and to apply
    the mode to a dead frame. For one app class the two frames must agree,
    malformed declarations included, or a hard block could be retried, or a
    soft app blocked, by whichever frame disagrees.
    """

    @staticmethod
    def _worker_side() -> dict:
        seen: list[dict] = []
        real = _preflight_gate_module.build_preflight_gate_activity

        def spy(*args, **kwargs):
            seen.append(kwargs)
            return real(*args, **kwargs)

        with (
            mock.patch.object(
                _preflight_gate_module, "build_preflight_gate_activity", spy
            ),
            mock.patch("application_sdk.execution._temporal.worker.Worker"),
        ):
            create_worker(_make_mock_client())
        (kwargs,) = seen
        return kwargs

    @staticmethod
    async def _workflow_side(app_cls: type) -> tuple[dict, int]:
        """Drive the workflow frame to a fail-open row, which reports the mode
        and budget it resolved; return that row and the retry policy's cap."""
        from datetime import datetime

        from temporalio.exceptions import ApplicationError as TemporalApplicationError

        from application_sdk.app.base import _run_preflight_gate

        exec_mock = mock.AsyncMock(side_effect=TemporalApplicationError("store down"))
        with (
            mock.patch("application_sdk.app.base.workflow.patched", return_value=True),
            mock.patch("application_sdk.app.base.workflow.execute_activity", exec_mock),
            mock.patch(
                "application_sdk.app.base.workflow.now",
                return_value=datetime(2026, 1, 1, tzinfo=UTC),
            ),
            mock.patch("application_sdk.app.base._safe_log") as safe_log,
        ):
            await _run_preflight_gate(
                _GateRoutedInput(),
                "app",
                "run",
                getattr(app_cls, "preflight_gate_timeout_seconds", None),
                getattr(app_cls, "preflight_gate_max_attempts", None),
                getattr(app_cls, "preflight_gate_mode", None),
            )
        (row,) = [c.kwargs for c in safe_log.call_args_list if "outcome" in c.kwargs]
        return row, exec_mock.call_args.kwargs["retry_policy"].maximum_attempts

    @pytest.mark.parametrize(
        ("mode", "attempts", "budget"),
        [
            (None, None, None),
            ("hard", 1, 90),
            (" HARD ", 3, 30),
            (_preflight_gate_module.PreflightGateMode.HARD, 99, 4),
            ("on", "garbage", 10_000),
        ],
        ids=["undeclared", "hard", "padded", "enum_clamped", "malformed"],
    )
    async def test_both_frames_resolve_the_declared_classvars_alike(
        self, mode: object, attempts: object, budget: object
    ) -> None:
        class _GatedApp(App):
            preflight_gate_mode = mode
            preflight_gate_max_attempts = attempts
            preflight_gate_timeout_seconds = budget

            async def run(self, input: _WorkerInput) -> _WorkerOutput:
                return _WorkerOutput()

        worker = self._worker_side()
        row, workflow_attempts = await self._workflow_side(_GatedApp)

        assert row["outcome"] == "no_verdict"
        assert row[GATE_MODE_KEY] == worker["mode"].value
        assert row[GATE_TIMEOUT_KEY] == worker["budget_seconds"]
        assert workflow_attempts == worker["attempts"]
