"""Unit tests for SizingTelemetryInterceptor and the observation record."""

from __future__ import annotations

import asyncio
import threading
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, patch

import pytest

from application_sdk.execution._temporal.interceptors import (
    sizing as sizing_interceptor_module,
)
from application_sdk.execution._temporal.interceptors.sizing import (
    WILDCARD,
    SizingTelemetryInterceptor,
    _SizingActivityInboundInterceptor,
)
from application_sdk.execution.settings import load_interceptor_settings
from application_sdk.observability import sizing as sizing_module
from application_sdk.observability import sizing_inputs as sizing_inputs_module
from application_sdk.observability.cgroup import ContainerTrace
from application_sdk.observability.sizing import SizingObservation
from application_sdk.observability.sizing_inputs import report_input_bytes
from tests.unit._doubles import ActivityInfo, ExecuteInput

_ACTIVITY_TARGET = "application_sdk.execution._temporal.interceptors.sizing.activity"
_TRACKER_TARGET = (
    "application_sdk.execution._temporal.interceptors.sizing.track_container_usage"
)
_RECORD_TARGET = (
    "application_sdk.execution._temporal.interceptors.sizing.record_observation"
)
_HISTOGRAM_TARGET = "application_sdk.observability.sizing.create_histogram"
_DESCRIBE_TARGET = (
    "application_sdk.execution._temporal.interceptors.sizing.describe_inputs"
)
_RUN_IN_THREAD_TARGET = (
    "application_sdk.execution._temporal.interceptors.sizing.run_in_thread"
)
_LOGGER_TARGET = "application_sdk.execution._temporal.interceptors.sizing.logger"


@dataclass
class MockActivityInfo(ActivityInfo):
    """A ``merge`` activity, the one the interceptor under test is told to size."""

    activity_type: str = "merge"
    task_queue: str = "app-worker"
    workflow_type: str = "MergeWorkflow"


def _tracker(trace: ContainerTrace, *, fill_on_exit: ContainerTrace | None = None):
    """A stand-in for ``track_container_usage``."""
    import contextlib

    calls: list[dict] = []

    @contextlib.asynccontextmanager
    async def _cm(
        poll_interval_seconds: float = 1.0, allow_watermark_reset: bool = True
    ):
        calls.append({"allow_watermark_reset": allow_watermark_reset})
        try:
            yield trace
        finally:
            if fill_on_exit is not None:
                trace.peak_memory_bytes = fill_on_exit.peak_memory_bytes
                trace.peak_memory_fraction = fill_on_exit.peak_memory_fraction
                trace.peak_source = fill_on_exit.peak_source
                trace.cpu_seconds = fill_on_exit.cpu_seconds

    _cm.calls = calls  # type: ignore[attr-defined]
    return _cm


class TestSizingObservation:
    def test_mean_cpu_cores(self):
        obs = SizingObservation(
            activity_type="merge",
            task_queue="q",
            workflow_type="W",
            attempt=1,
            outcome="OK",
            duration_seconds=20.0,
            cpu_seconds=30.0,
        )
        assert obs.mean_cpu_cores == pytest.approx(1.5)

    def test_mean_cpu_cores_none_without_cpu(self):
        obs = SizingObservation(
            activity_type="merge",
            task_queue="q",
            workflow_type="W",
            attempt=1,
            outcome="OK",
            duration_seconds=20.0,
        )
        assert obs.mean_cpu_cores is None

    def test_mean_cpu_cores_none_for_zero_duration(self):
        """No divide-by-zero on a sub-tick activity."""
        obs = SizingObservation(
            activity_type="merge",
            task_queue="q",
            workflow_type="W",
            attempt=1,
            outcome="OK",
            duration_seconds=0.0,
            cpu_seconds=1.0,
        )
        assert obs.mean_cpu_cores is None

    def test_has_data_is_false_when_nothing_was_measured(self):
        """A non-cgroup host produces no row — a null read as zero fits the
        smallest tier to an activity nobody measured."""
        obs = SizingObservation(
            activity_type="merge",
            task_queue="q",
            workflow_type="W",
            attempt=1,
            outcome="OK",
            duration_seconds=1.0,
        )
        assert obs.has_data() is False

    def test_has_data_is_true_with_cpu_only(self):
        obs = SizingObservation(
            activity_type="merge",
            task_queue="q",
            workflow_type="W",
            attempt=1,
            outcome="OK",
            duration_seconds=1.0,
            cpu_seconds=0.5,
        )
        assert obs.has_data() is True

    def test_has_data_is_false_with_input_but_no_resource_reading(self):
        """Input alone is not enough: with no peak there is nothing to fit it against.

        Pinned because the behaviour is otherwise indistinguishable from an
        oversight. Only reachable where no cgroup exists (local macOS/Windows, or a
        pod without the memory controller), never on a Linux worker.
        """
        obs = SizingObservation(
            activity_type="merge",
            task_queue="q",
            workflow_type="W",
            attempt=1,
            outcome="OK",
            duration_seconds=1.0,
            input_bytes=500 * 1024**2,
            input_basis="reported",
        )
        assert obs.input_bytes is not None
        assert obs.has_data() is False

    def test_from_trace_carries_peak_source_and_throttling(self):
        trace = ContainerTrace(
            peak_memory_bytes=6 * 1024**3,
            peak_memory_fraction=0.75,
            peak_source="poll",
            memory_limit_bytes=8 * 1024**3,
            cpu_seconds=12.0,
            cpu_throttled_seconds=3.0,
            cpu_periods=100,
            cpu_throttled_periods=25,
            cpu_quota_cores=2.0,
        )
        obs = SizingObservation.from_trace(
            trace,
            activity_type="merge",
            task_queue="q",
            workflow_type="W",
            attempt=2,
            outcome="OK",
            duration_seconds=10.0,
        )
        assert obs.peak_source == "poll"
        assert obs.cpu_throttled_fraction == pytest.approx(0.25)
        assert obs.cpu_quota_cores == 2.0
        assert obs.attempt == 2

    def test_positional_construction_keeps_its_old_binding(self):
        """The working-set fields are appended, so a pre-v4 positional call
        still binds the usage peak, source and limit where it did."""
        obs = SizingObservation(
            "merge", "q", "W", 1, "OK", 10.0, 2048, 0.5, "poll", 4096, 512
        )
        assert obs.memory_limit_bytes == 4096
        assert obs.start_memory_bytes == 512
        assert obs.peak_working_set_bytes is None

    def test_from_trace_carries_the_working_set_peak(self):
        trace = ContainerTrace(
            peak_memory_bytes=8 * 1024**3,
            peak_memory_fraction=1.0,
            peak_working_set_bytes=256 * 1024**2,
            peak_working_set_fraction=0.03125,
            peak_source="watermark",
            memory_limit_bytes=8 * 1024**3,
        )
        obs = SizingObservation.from_trace(
            trace,
            activity_type="merge",
            task_queue="q",
            workflow_type="W",
            attempt=1,
            outcome="OK",
            duration_seconds=10.0,
        )
        assert obs.peak_working_set_bytes == 256 * 1024**2
        assert obs.peak_working_set_fraction == pytest.approx(0.03125)
        assert obs.peak_memory_fraction == 1.0


class TestRecordObservation:
    @pytest.fixture
    def mock_histogram(self):
        """Yields the patched instrument factory; ``.return_value`` is the instrument."""
        sizing_module._INSTRUMENTS.clear()
        with patch(_HISTOGRAM_TARGET) as factory:
            yield factory
        sizing_module._INSTRUMENTS.clear()

    def _obs(self, **overrides):
        base = {
            "activity_type": "merge",
            "task_queue": "app-worker",
            "workflow_type": "MergeWorkflow",
            "attempt": 1,
            "outcome": "OK",
            "duration_seconds": 10.0,
            "peak_memory_bytes": 2 * 1024**3,
            "peak_memory_fraction": 0.5,
            "peak_source": "watermark",
            "memory_limit_bytes": 4 * 1024**3,
            "cpu_seconds": 5.0,
            "cpu_throttled_fraction": 0.1,
            "cpu_quota_cores": 1.0,
        }
        base.update(overrides)
        return SizingObservation(**base)

    def test_records_peak_in_mib(self, mock_histogram):
        sizing_module.record_observation(self._obs())
        hist = mock_histogram.return_value
        recorded = [c[0][0] for c in hist.record.call_args_list]
        assert 2048.0 in recorded

    def test_records_the_working_set_histograms(self, mock_histogram):
        sizing_module._INSTRUMENTS.clear()
        sizing_module.record_observation(
            self._obs(
                peak_working_set_bytes=512 * 1024**2, peak_working_set_fraction=0.125
            )
        )
        names = [c[0][0] for c in mock_histogram.call_args_list]
        assert "activity.sizing.peak_working_set_mib" in names
        assert "activity.sizing.peak_working_set_fraction" in names
        recorded = [c[0][0] for c in mock_histogram.return_value.record.call_args_list]
        assert 512.0 in recorded
        assert 0.125 in recorded

    def test_no_working_set_histograms_without_a_reading(self, mock_histogram):
        """No memory.stat means unknown, not a zero working set."""
        sizing_module.record_observation(self._obs())
        names = [c[0][0] for c in mock_histogram.call_args_list]
        assert "activity.sizing.peak_working_set_mib" not in names
        assert "activity.sizing.peak_working_set_fraction" not in names

    def test_labels_are_bounded(self, mock_histogram):
        """No workflow_id — a UUID would blow up every histogram."""
        sizing_module.record_observation(self._obs())
        hist = mock_histogram.return_value
        attrs = hist.record.call_args_list[0][0][1]
        assert set(attrs) == {
            "activity.type",
            "temporal.task_queue",
            "outcome",
            "peak.source",
            "attributable",
        }

    def test_emits_nothing_when_there_is_no_data(self, mock_histogram):
        sizing_module.record_observation(
            self._obs(
                peak_memory_bytes=None,
                peak_memory_fraction=None,
                cpu_seconds=None,
                cpu_throttled_fraction=None,
            )
        )
        mock_histogram.return_value.record.assert_not_called()

    def test_never_raises_when_the_meter_is_broken(self, mock_histogram):
        """Called from an activity's finally; raising would replace its outcome."""
        mock_histogram.side_effect = RuntimeError("otel down")
        with patch.object(sizing_module, "_logger") as logger:
            sizing_module.record_observation(self._obs())  # must not raise

        mock_histogram.assert_called_once()
        logger.debug.assert_called_once_with(
            "sizing observation emission failed", exc_info=True
        )

    def test_logs_one_json_line_with_the_marker(self, mock_histogram):
        with patch.object(sizing_module, "_logger") as mock_log:
            sizing_module.record_observation(self._obs())
        msg, payload = mock_log.info.call_args[0]
        assert "activity_sizing_observation" in msg
        import msgspec

        parsed = msgspec.json.decode(payload)
        assert parsed["activity_type"] == "merge"
        assert parsed["peak_source"] == "watermark"
        assert parsed["mean_cpu_cores"] == pytest.approx(0.5)


class TestSizingInterceptor:
    async def test_returns_the_activity_result(self, mock_next):
        interceptor = _SizingActivityInboundInterceptor(
            mock_next, 1.0, frozenset({"merge"})
        )
        with (
            patch(_ACTIVITY_TARGET) as mock_act,
            patch(_TRACKER_TARGET, _tracker(ContainerTrace())),
            patch(_RECORD_TARGET),
        ):
            mock_act.info.return_value = MockActivityInfo()
            assert await interceptor.execute_activity(ExecuteInput()) == "ok"

    async def test_reads_the_trace_after_the_tracker_exits(self, mock_next):
        """Recording inside the ``async with`` would capture an empty trace and
        null every collected peak."""
        filled = ContainerTrace(
            peak_memory_bytes=9 * 1024**3,
            peak_memory_fraction=0.9,
            peak_source="watermark",
            cpu_seconds=4.0,
        )
        with (
            patch(_ACTIVITY_TARGET) as mock_act,
            patch(
                _TRACKER_TARGET,
                _tracker(ContainerTrace(), fill_on_exit=filled),
            ),
            patch(_RECORD_TARGET) as mock_record,
        ):
            mock_act.info.return_value = MockActivityInfo()
            await interceptor_execute(mock_next)

        obs = mock_record.call_args[0][0]
        assert obs.peak_memory_bytes == 9 * 1024**3
        assert obs.peak_source == "watermark"

    async def test_tags_a_failure_as_error_and_still_records(self, mock_next):
        """A failed activity is the most sizing-relevant sample there is."""
        mock_next.execute_activity = AsyncMock(side_effect=ValueError("boom"))
        interceptor = _SizingActivityInboundInterceptor(
            mock_next, 1.0, frozenset({"merge"})
        )
        trace = ContainerTrace(peak_memory_bytes=1024, peak_source="poll")
        with (
            patch(_ACTIVITY_TARGET) as mock_act,
            patch(_TRACKER_TARGET, _tracker(trace)),
            patch(_RECORD_TARGET) as mock_record,
        ):
            mock_act.info.return_value = MockActivityInfo()
            with pytest.raises(ValueError, match="boom"):
                await interceptor.execute_activity(ExecuteInput())

        obs = mock_record.call_args[0][0]
        assert obs.outcome == "ERROR"
        assert obs.peak_memory_bytes == 1024

    async def test_carries_the_activity_identity(self, mock_next):
        interceptor = _SizingActivityInboundInterceptor(
            mock_next, 1.0, frozenset({"merge"})
        )
        with (
            patch(_ACTIVITY_TARGET) as mock_act,
            patch(_TRACKER_TARGET, _tracker(ContainerTrace(peak_memory_bytes=1))),
            patch(_RECORD_TARGET) as mock_record,
        ):
            interceptor._activities = frozenset({"fetch_entities"})
            mock_act.info.return_value = MockActivityInfo(
                activity_type="fetch_entities", task_queue="heavy", attempt=3
            )
            await interceptor.execute_activity(ExecuteInput())

        obs = mock_record.call_args[0][0]
        assert obs.activity_type == "fetch_entities"
        assert obs.task_queue == "heavy"
        assert obs.attempt == 3
        assert obs.duration_seconds >= 0

    async def test_poll_interval_is_passed_through(self, mock_next):
        captured = {}

        import contextlib

        @contextlib.asynccontextmanager
        async def _cm(
            poll_interval_seconds: float = 1.0, allow_watermark_reset: bool = True
        ):
            captured["interval"] = poll_interval_seconds
            yield ContainerTrace()

        interceptor = SizingTelemetryInterceptor(
            poll_interval_seconds=0.25, activities=frozenset({"merge"})
        ).intercept_activity(mock_next)
        with (
            patch(_ACTIVITY_TARGET) as mock_act,
            patch(_TRACKER_TARGET, _cm),
            patch(_RECORD_TARGET),
        ):
            mock_act.info.return_value = MockActivityInfo()
            await interceptor.execute_activity(ExecuteInput())

        assert captured["interval"] == 0.25


class TestTelemetryNeverChangesTheOutcome:
    """The row is recorded after the activity finished; nothing there may replace
    its result, or Temporal retries work whose side effects already ran."""

    @staticmethod
    def _interceptor(mock_next):
        return _SizingActivityInboundInterceptor(mock_next, 1.0, frozenset({"merge"}))

    @staticmethod
    def _input():
        return ExecuteInput(args=[object(), object()])

    async def test_a_raising_describe_inputs_still_returns_the_result(self, mock_next):
        trace = ContainerTrace(peak_memory_bytes=1024, peak_source="poll")
        with (
            patch(_ACTIVITY_TARGET) as mock_act,
            patch(_TRACKER_TARGET, _tracker(trace)),
            patch(_DESCRIBE_TARGET, side_effect=RuntimeError("walk broke")),
            patch(_RECORD_TARGET) as mock_record,
            patch(_LOGGER_TARGET) as mock_logger,
        ):
            mock_act.info.return_value = MockActivityInfo()
            result = await self._interceptor(mock_next).execute_activity(self._input())

        assert result == "ok"
        mock_record.assert_not_called()
        mock_logger.warning.assert_called_once()

    async def test_a_raising_record_still_returns_the_result(self, mock_next):
        trace = ContainerTrace(peak_memory_bytes=1024, peak_source="poll")
        with (
            patch(_ACTIVITY_TARGET) as mock_act,
            patch(_TRACKER_TARGET, _tracker(trace)),
            patch(_RECORD_TARGET, side_effect=RuntimeError("sink broke")),
        ):
            mock_act.info.return_value = MockActivityInfo()
            result = await self._interceptor(mock_next).execute_activity(self._input())

        assert result == "ok"

    async def test_a_raising_describe_inputs_keeps_the_original_error(self, mock_next):
        mock_next.execute_activity = AsyncMock(side_effect=ValueError("boom"))
        trace = ContainerTrace(peak_memory_bytes=1024, peak_source="poll")
        with (
            patch(_ACTIVITY_TARGET) as mock_act,
            patch(_TRACKER_TARGET, _tracker(trace)),
            patch(_DESCRIBE_TARGET, side_effect=RuntimeError("walk broke")),
            patch(_RECORD_TARGET),
        ):
            mock_act.info.return_value = MockActivityInfo()
            with pytest.raises(ValueError, match="boom"):
                await self._interceptor(mock_next).execute_activity(self._input())

    async def test_a_cancel_during_telemetry_still_returns_the_result(self, mock_next):
        """A worker shutdown past its graceful timeout cancels the task; if that
        lands after the activity returned, the result must still be reported."""

        async def _cancelled_mid_walk(func, *args, **kwargs):
            task = asyncio.current_task()
            assert task is not None
            task.cancel()
            await asyncio.sleep(0)  # the cancel is delivered here
            raise AssertionError("unreachable: the cancel is delivered above")

        trace = ContainerTrace(peak_memory_bytes=1024, peak_source="poll")
        with (
            patch(_ACTIVITY_TARGET) as mock_act,
            patch(_TRACKER_TARGET, _tracker(trace)),
            patch(_RUN_IN_THREAD_TARGET, _cancelled_mid_walk),
            patch(_RECORD_TARGET) as mock_record,
        ):
            mock_act.info.return_value = MockActivityInfo()
            result = await self._interceptor(mock_next).execute_activity(self._input())
            task = asyncio.current_task()
            assert task is not None
            # Absorbed, not left pending for an enclosing timeout/TaskGroup.
            assert task.cancelling() == 0

        assert result == "ok"
        mock_record.assert_not_called()

    async def test_a_slow_walk_is_bounded_and_records_input_unknown(
        self, mock_next, monkeypatch
    ):
        monkeypatch.setattr(
            sizing_interceptor_module, "DESCRIBE_INPUTS_TIMEOUT_SECONDS", 0.01
        )
        never = asyncio.Event()

        async def _hangs(func, *args, **kwargs):
            await never.wait()

        trace = ContainerTrace(peak_memory_bytes=1024, peak_source="poll")
        with (
            patch(_ACTIVITY_TARGET) as mock_act,
            patch(_TRACKER_TARGET, _tracker(trace)),
            patch(_RUN_IN_THREAD_TARGET, _hangs),
            patch(_RECORD_TARGET) as mock_record,
        ):
            mock_act.info.return_value = MockActivityInfo()
            result = await asyncio.wait_for(
                self._interceptor(mock_next).execute_activity(self._input()),
                timeout=5,
            )

        assert result == "ok"
        obs = mock_record.call_args[0][0]
        assert obs.input_bytes is None
        assert obs.peak_memory_bytes == 1024

    async def test_the_collection_ends_even_when_telemetry_fails(self, mock_next):
        trace = ContainerTrace(peak_memory_bytes=1024, peak_source="poll")
        with (
            patch(_ACTIVITY_TARGET) as mock_act,
            patch(_TRACKER_TARGET, _tracker(trace)),
            patch(_DESCRIBE_TARGET, side_effect=RuntimeError("walk broke")),
            patch(_RECORD_TARGET),
        ):
            mock_act.info.return_value = MockActivityInfo()
            await self._interceptor(mock_next).execute_activity(self._input())

        report_input_bytes(100)  # would land in a leaked collector
        assert sizing_inputs_module._current_inputs.get() is None


_NOW = datetime(2026, 1, 1, 12, 0, 0, tzinfo=UTC)


class TestWalkBudget:
    """The walk runs inside the attempt, so it may never outlast the attempt."""

    def test_no_timeouts_gets_the_fixed_cap(self):
        info = MockActivityInfo(started_time=_NOW, scheduled_time=_NOW)
        budget = sizing_interceptor_module._walk_budget_seconds(info, _NOW)
        assert budget == sizing_interceptor_module.DESCRIBE_INPUTS_TIMEOUT_SECONDS

    def test_start_to_close_bounds_the_walk(self):
        """5s start_to_close, handler returned at 1s: 3s left after the margin,
        not the fixed 10s that would run past the deadline."""
        info = MockActivityInfo(
            started_time=_NOW - timedelta(seconds=1),
            start_to_close_timeout=timedelta(seconds=5),
        )
        budget = sizing_interceptor_module._walk_budget_seconds(info, _NOW)
        assert budget == pytest.approx(3.0)

    def test_the_tighter_of_the_two_deadlines_wins(self):
        info = MockActivityInfo(
            started_time=_NOW,
            start_to_close_timeout=timedelta(seconds=60),
            scheduled_time=_NOW - timedelta(seconds=58),
            schedule_to_close_timeout=timedelta(seconds=60),
        )
        budget = sizing_interceptor_module._walk_budget_seconds(info, _NOW)
        assert budget == pytest.approx(1.0)

    def test_heartbeat_timeout_bounds_the_walk(self):
        info = MockActivityInfo(heartbeat_timeout=timedelta(seconds=6))
        budget = sizing_interceptor_module._walk_budget_seconds(info, _NOW)
        assert budget == pytest.approx(3.0)

    def test_a_naive_server_time_is_read_as_utc(self):
        info = MockActivityInfo(
            started_time=(_NOW - timedelta(seconds=1)).replace(tzinfo=None),
            start_to_close_timeout=timedelta(seconds=5),
        )
        budget = sizing_interceptor_module._walk_budget_seconds(info, _NOW)
        assert budget == pytest.approx(3.0)


class TestWalkIsolation:
    @staticmethod
    def _interceptor(mock_next):
        return _SizingActivityInboundInterceptor(mock_next, 1.0, frozenset({"merge"}))

    @staticmethod
    def _input():
        return ExecuteInput(args=[object(), object()])

    async def test_no_time_left_skips_the_walk(self, mock_next):
        info = MockActivityInfo(
            started_time=datetime.now(UTC) - timedelta(seconds=5),
            start_to_close_timeout=timedelta(seconds=5),
        )
        trace = ContainerTrace(peak_memory_bytes=1024, peak_source="poll")
        with (
            patch(_ACTIVITY_TARGET) as mock_act,
            patch(_TRACKER_TARGET, _tracker(trace)),
            patch(_DESCRIBE_TARGET) as mock_describe,
            patch(_RECORD_TARGET) as mock_record,
        ):
            mock_act.info.return_value = info
            result = await self._interceptor(mock_next).execute_activity(self._input())

        assert result == "ok"
        mock_describe.assert_not_called()
        obs = mock_record.call_args[0][0]
        assert obs.input_bytes is None
        assert obs.peak_memory_bytes == 1024

    async def test_the_walk_runs_on_its_own_pool(self, mock_next):
        """A stuck walk must pin a sizing thread, not a shared offload slot."""
        threads: list[str] = []

        def _record_thread(_input_data):
            threads.append(threading.current_thread().name)
            return None

        with (
            patch(_ACTIVITY_TARGET) as mock_act,
            patch(_TRACKER_TARGET, _tracker(ContainerTrace(peak_memory_bytes=1))),
            patch(_DESCRIBE_TARGET, _record_thread),
            patch(_RECORD_TARGET),
        ):
            mock_act.info.return_value = MockActivityInfo()
            await self._interceptor(mock_next).execute_activity(self._input())

        assert len(threads) == 1
        assert threads[0].startswith("sdk-sizing-walk-")

    async def test_a_stuck_walk_skips_later_walks(self, mock_next, monkeypatch):
        """Nothing queues behind a walk that never returns: the next activity
        records input size unknown at once instead of waiting out its budget."""
        monkeypatch.setattr(
            sizing_interceptor_module, "DESCRIBE_INPUTS_TIMEOUT_SECONDS", 0.05
        )
        release = threading.Event()
        calls: list[int] = []

        def _stuck(_input_data):
            calls.append(1)
            release.wait(timeout=10)
            return None

        trace = ContainerTrace(peak_memory_bytes=1024, peak_source="poll")
        try:
            with (
                patch(_ACTIVITY_TARGET) as mock_act,
                patch(_TRACKER_TARGET, _tracker(trace)),
                patch(_DESCRIBE_TARGET, _stuck),
                patch(_RECORD_TARGET) as mock_record,
            ):
                mock_act.info.return_value = MockActivityInfo()
                interceptor = self._interceptor(mock_next)
                assert await interceptor.execute_activity(self._input()) == "ok"
                assert await interceptor.execute_activity(self._input()) == "ok"

            assert len(calls) == 1
            assert mock_record.call_count == 2
            assert all(c[0][0].input_bytes is None for c in mock_record.call_args_list)
        finally:
            release.set()
            # Let the stuck thread finish so later tests see an idle pool.
            await asyncio.get_running_loop().run_in_executor(
                sizing_interceptor_module._SIZING_WALK_EXECUTOR, lambda: None
            )
        assert not sizing_interceptor_module._WALKS.busy()


class TestAgainstTheRealTracker:
    """The doubles above pin the contract; this pins the wiring."""

    @pytest.fixture(autouse=True)
    def _no_host_cgroup_v2(self, tmp_path, monkeypatch):
        """A plain file resets like cgroup v1; keep a Linux runner's real v2
        memory.peak out of it, and start with no remembered failed reset."""
        from application_sdk.observability import cgroup

        monkeypatch.setattr(cgroup, "_MEMORY_PEAK_V2", str(tmp_path / "no-v2-peak"))
        monkeypatch.setattr(cgroup, "_v2_peak_reset_unsupported", False)

    async def test_a_peak_reaches_the_observation(self, tmp_path, monkeypatch):
        from application_sdk.observability import cgroup

        peak = tmp_path / "memory.peak"
        peak.write_text("5000")
        current = tmp_path / "memory.current"
        current.write_text("1000")
        limit = tmp_path / "memory.max"
        limit.write_text("20000")
        monkeypatch.setattr(cgroup, "_MEMORY_PEAK_V1", str(peak))
        monkeypatch.setattr(cgroup, "_MEMORY_CURRENT_PATHS", (str(current),))
        monkeypatch.setattr(cgroup, "_MEMORY_LIMIT_PATHS", (str(limit),))

        async def _work(_input):
            peak.write_text("15000")  # the kernel recording a spike mid-activity
            return "ok"

        nxt = AsyncMock()
        nxt.execute_activity = _work
        interceptor = _SizingActivityInboundInterceptor(nxt, 0, frozenset({"merge"}))

        with (
            patch(_ACTIVITY_TARGET) as mock_act,
            patch(_RECORD_TARGET) as mock_record,
        ):
            mock_act.info.return_value = MockActivityInfo()
            assert await interceptor.execute_activity(ExecuteInput()) == "ok"

        obs = mock_record.call_args[0][0]
        assert obs.peak_memory_bytes == 15000
        assert obs.peak_memory_fraction == pytest.approx(0.75)
        assert obs.peak_source == "watermark"
        assert obs.has_data() is True

    async def test_a_cache_only_peak_reaches_the_observation(
        self, tmp_path, monkeypatch
    ):
        """An activity that only writes files: usage at the limit, the working
        set near zero, and both on the row."""
        from application_sdk.observability import cgroup

        peak = tmp_path / "memory.peak"
        peak.write_text("1000")
        current = tmp_path / "memory.current"
        current.write_text("1000")
        stat = tmp_path / "memory.stat"
        stat.write_text("inactive_file 900\n")
        limit = tmp_path / "memory.max"
        limit.write_text("20000")
        monkeypatch.setattr(cgroup, "_MEMORY_PEAK_V1", str(peak))
        monkeypatch.setattr(cgroup, "_MEMORY_CURRENT_PATHS", (str(current),))
        monkeypatch.setattr(cgroup, "_MEMORY_STAT_PATHS", (str(stat),))
        monkeypatch.setattr(cgroup, "_MEMORY_LIMIT_PATHS", (str(limit),))

        async def _work(_input):
            # The file written lands in page cache: usage climbs, the working set does not.
            stat.write_text("inactive_file 19700\n")
            current.write_text("19900")
            peak.write_text("19900")
            return "ok"

        nxt = AsyncMock()
        nxt.execute_activity = _work
        interceptor = _SizingActivityInboundInterceptor(nxt, 0, frozenset({"merge"}))

        with (
            patch(_ACTIVITY_TARGET) as mock_act,
            patch(_RECORD_TARGET) as mock_record,
        ):
            mock_act.info.return_value = MockActivityInfo()
            assert await interceptor.execute_activity(ExecuteInput()) == "ok"

        obs = mock_record.call_args[0][0]
        assert obs.peak_memory_fraction == pytest.approx(0.995)
        assert obs.peak_working_set_bytes == 200
        assert obs.peak_working_set_fraction == pytest.approx(0.01)

    async def test_no_cgroup_produces_no_row(self, tmp_path, monkeypatch):
        """Nothing measured must mean nothing recorded."""
        from application_sdk.observability import cgroup

        missing = (str(tmp_path / "nope"),)
        monkeypatch.setattr(cgroup, "_MEMORY_PEAK_V1", missing[0])
        monkeypatch.setattr(cgroup, "_MEMORY_CURRENT_PATHS", missing)
        monkeypatch.setattr(cgroup, "_MEMORY_LIMIT_PATHS", missing)
        monkeypatch.setattr(cgroup, "_CPU_STAT_V2", str(tmp_path / "nope"))
        monkeypatch.setattr(cgroup, "_CPU_STAT_V1", str(tmp_path / "nope"))
        monkeypatch.delenv("K8S_POD_MEMORY_LIMIT", raising=False)

        nxt = AsyncMock()
        nxt.execute_activity = AsyncMock(return_value="ok")
        interceptor = _SizingActivityInboundInterceptor(nxt, 1.0, frozenset({"merge"}))

        with (
            patch(_ACTIVITY_TARGET) as mock_act,
            patch.object(sizing_module, "_logger") as mock_log,
            patch(_HISTOGRAM_TARGET) as mock_histogram,
        ):
            mock_act.info.return_value = MockActivityInfo()
            await interceptor.execute_activity(ExecuteInput())

        mock_log.info.assert_not_called()
        mock_histogram.assert_not_called()


class TestInputSizeReachesTheRecord:
    """The driver variable has to arrive on the same row as the peak."""

    def _input_with(self, tmp_path, size: int):
        from pydantic import BaseModel

        from application_sdk.contracts.types import FileReference

        f = tmp_path / "in.parquet"
        f.write_bytes(b"x" * size)

        class _In(BaseModel):
            ref: FileReference

        # args[0] is TaskContext, args[1] is the Input — matching the v3
        # activity signature the interceptor reads.
        return ExecuteInput(args=[object(), _In(ref=FileReference(local_path=str(f)))])

    async def _run(self, mock_next, activity_input):
        interceptor = _SizingActivityInboundInterceptor(
            mock_next, 1.0, frozenset({"merge"})
        )
        with (
            patch(_ACTIVITY_TARGET) as mock_act,
            patch(_TRACKER_TARGET, _tracker(ContainerTrace(peak_memory_bytes=3000))),
            patch(_RECORD_TARGET) as mock_record,
        ):
            mock_act.info.return_value = MockActivityInfo(activity_type="merge")
            await interceptor.execute_activity(activity_input)
        return mock_record.call_args[0][0]

    async def test_file_reference_size_is_recorded(self, mock_next, tmp_path):
        obs = await self._run(mock_next, self._input_with(tmp_path, 1000))
        assert obs.input_bytes == 1000
        assert obs.input_basis == "file_reference"
        assert obs.peak_per_input_byte == pytest.approx(3.0)
        assert obs.input_truncated is False

    async def test_capped_walk_is_recorded_as_truncated(
        self, mock_next, tmp_path, monkeypatch
    ):
        """A partial count reaches the row labelled, not passed off as complete."""
        from pydantic import BaseModel

        import application_sdk.observability.sizing_inputs as sizing_inputs
        from application_sdk.contracts.types import FileReference

        monkeypatch.setattr(sizing_inputs, "_MAX_FILES_WALKED", 1)
        d = tmp_path / "in"
        d.mkdir()
        for i in range(2):
            (d / f"{i}.parquet").write_bytes(b"x" * 100)

        class _In(BaseModel):
            ref: FileReference

        activity_input = ExecuteInput(
            args=[object(), _In(ref=FileReference(local_path=str(d)))]
        )
        obs = await self._run(mock_next, activity_input)
        assert obs.input_bytes == 100
        assert obs.input_truncated is True

    async def test_unknown_input_has_no_truncation_flag(self, mock_next):
        """No input size means "unknown", never "complete"."""
        obs = await self._run(mock_next, ExecuteInput())
        assert obs.input_truncated is None

    async def test_no_input_args_is_not_an_error(self, mock_next):
        """Activities with no Input still produce a peak row, just no driver."""
        obs = await self._run(mock_next, ExecuteInput())
        assert obs.input_bytes is None
        assert obs.peak_memory_bytes == 3000

    async def test_unsizeable_input_still_records_the_peak(self, mock_next):
        """An input the sizer cannot read must not cost the peak measurement."""
        obs = await self._run(mock_next, ExecuteInput(args=[object(), "not a model"]))
        assert obs.input_bytes is None
        assert obs.peak_memory_bytes == 3000


class TestConcurrencyAttribution:
    """The peak is pod-wide unless one activity had the process to itself."""

    @pytest.fixture(autouse=True)
    def clean_census(self):
        from application_sdk.observability.sizing_census import CENSUS

        CENSUS._reset_for_testing()
        yield
        CENSUS._reset_for_testing()

    async def test_alone_allows_the_watermark_reset(self, mock_next):
        tracker = _tracker(ContainerTrace(peak_memory_bytes=1))
        interceptor = _SizingActivityInboundInterceptor(
            mock_next, 1.0, frozenset({"merge"})
        )
        with (
            patch(_ACTIVITY_TARGET) as mock_act,
            patch(_TRACKER_TARGET, tracker),
            patch(_RECORD_TARGET) as mock_record,
        ):
            mock_act.info.return_value = MockActivityInfo(activity_type="merge")
            await interceptor.execute_activity(ExecuteInput())

        assert tracker.calls[0]["allow_watermark_reset"] is True
        obs = mock_record.call_args[0][0]
        assert obs.concurrency_max == 1
        assert obs.is_attributable is True

    async def test_concurrent_forbids_the_watermark_reset(self, mock_next):
        """Two activities resetting one kernel counter is cross-talk, not noise."""
        import asyncio

        started = asyncio.Event()
        release = asyncio.Event()

        async def slow(_input):
            started.set()
            await release.wait()
            return "ok"

        tracker = _tracker(ContainerTrace(peak_memory_bytes=1))
        first_next = AsyncMock()
        first_next.execute_activity = slow
        first = _SizingActivityInboundInterceptor(first_next, 1.0, frozenset({"merge"}))
        second = _SizingActivityInboundInterceptor(mock_next, 1.0, frozenset({"merge"}))

        with (
            patch(_ACTIVITY_TARGET) as mock_act,
            patch(_TRACKER_TARGET, tracker),
            patch(_RECORD_TARGET) as mock_record,
        ):
            mock_act.info.return_value = MockActivityInfo(activity_type="merge")
            task = asyncio.create_task(first.execute_activity(ExecuteInput()))
            await started.wait()
            # Second activity enters while the first is still in flight.
            await second.execute_activity(ExecuteInput())
            release.set()
            await task

        # The second saw concurrency 2 at entry, so it must not reset.
        assert tracker.calls[1]["allow_watermark_reset"] is False
        observations = [c[0][0] for c in mock_record.call_args_list]
        assert all(o.concurrency_max == 2 for o in observations)
        assert all(o.is_attributable is False for o in observations)

    async def test_first_activity_records_the_high_water_mark(self, mock_next):
        """It was alone at entry but not for its whole window."""
        import asyncio

        started = asyncio.Event()
        release = asyncio.Event()

        async def slow(_input):
            started.set()
            await release.wait()
            return "ok"

        first_next = AsyncMock()
        first_next.execute_activity = slow
        first = _SizingActivityInboundInterceptor(first_next, 1.0, frozenset({"merge"}))
        second = _SizingActivityInboundInterceptor(mock_next, 1.0, frozenset({"merge"}))

        with (
            patch(_ACTIVITY_TARGET) as mock_act,
            patch(_TRACKER_TARGET, _tracker(ContainerTrace(peak_memory_bytes=1))),
            patch(_RECORD_TARGET) as mock_record,
        ):
            mock_act.info.return_value = MockActivityInfo(activity_type="merge")
            task = asyncio.create_task(first.execute_activity(ExecuteInput()))
            await started.wait()
            await second.execute_activity(ExecuteInput())
            release.set()
            await task

        first_obs = [c[0][0] for c in mock_record.call_args_list][-1]
        assert first_obs.concurrency_max == 2
        assert first_obs.is_attributable is False

    async def test_records_the_join_keys(self, mock_next, monkeypatch):
        """pod + started_at + duration is what lets analysis rebuild the overlap."""
        monkeypatch.setenv("K8S_POD_NAME", "ae-heavy-7f9c")
        interceptor = _SizingActivityInboundInterceptor(
            mock_next, 1.0, frozenset({"merge"})
        )
        with (
            patch(_ACTIVITY_TARGET) as mock_act,
            patch(_TRACKER_TARGET, _tracker(ContainerTrace(peak_memory_bytes=1))),
            patch(_RECORD_TARGET) as mock_record,
        ):
            mock_act.info.return_value = MockActivityInfo(activity_type="merge")
            await interceptor.execute_activity(ExecuteInput())

        obs = mock_record.call_args[0][0]
        assert obs.pod == "ae-heavy-7f9c"
        assert obs.started_at is not None and obs.started_at > 1_600_000_000
        assert obs.duration_seconds >= 0

    async def test_falls_back_to_hostname(self, mock_next, monkeypatch):
        monkeypatch.delenv("K8S_POD_NAME", raising=False)
        monkeypatch.setenv("HOSTNAME", "worker-abc")
        interceptor = _SizingActivityInboundInterceptor(
            mock_next, 1.0, frozenset({"merge"})
        )
        with (
            patch(_ACTIVITY_TARGET) as mock_act,
            patch(_TRACKER_TARGET, _tracker(ContainerTrace(peak_memory_bytes=1))),
            patch(_RECORD_TARGET) as mock_record,
        ):
            mock_act.info.return_value = MockActivityInfo(activity_type="merge")
            await interceptor.execute_activity(ExecuteInput())

        assert mock_record.call_args[0][0].pod == "worker-abc"

    async def test_census_is_released_on_failure(self, mock_next):
        """A leaked census entry would inflate concurrency for the pod's lifetime."""
        from application_sdk.observability.sizing_census import CENSUS

        mock_next.execute_activity = AsyncMock(side_effect=ValueError("boom"))
        interceptor = _SizingActivityInboundInterceptor(
            mock_next, 1.0, frozenset({"merge"})
        )
        with (
            patch(_ACTIVITY_TARGET) as mock_act,
            patch(_TRACKER_TARGET, _tracker(ContainerTrace(peak_memory_bytes=1))),
            patch(_RECORD_TARGET),
        ):
            mock_act.info.return_value = MockActivityInfo(activity_type="merge")
            with pytest.raises(ValueError, match="boom"):
                await interceptor.execute_activity(ExecuteInput())

        assert CENSUS.active() == 0

    async def test_an_unmeasured_activity_still_invalidates_attribution(
        self, mock_next
    ):
        """The census counts every activity, not just the allow-listed ones."""
        import asyncio

        started = asyncio.Event()
        release = asyncio.Event()

        async def slow(_input):
            started.set()
            await release.wait()
            return "ok"

        untracked_next = AsyncMock()
        untracked_next.execute_activity = slow
        untracked = _SizingActivityInboundInterceptor(
            untracked_next, 1.0, frozenset({"merge"})
        )
        tracked = _SizingActivityInboundInterceptor(
            mock_next, 1.0, frozenset({"merge"})
        )

        with (
            patch(_ACTIVITY_TARGET) as mock_act,
            patch(_TRACKER_TARGET, _tracker(ContainerTrace(peak_memory_bytes=1))),
            patch(_RECORD_TARGET) as mock_record,
        ):
            # An activity NOT on the allow-list, holding the pod.
            mock_act.info.return_value = MockActivityInfo(activity_type="write_state")
            task = asyncio.create_task(untracked.execute_activity(ExecuteInput()))
            await started.wait()
            # Now a measured one runs alongside it.
            mock_act.info.return_value = MockActivityInfo(activity_type="merge")
            await tracked.execute_activity(ExecuteInput())
            release.set()
            await task

        # Only the merge produced a row, and it knows it was not alone.
        assert mock_record.call_count == 1
        obs = mock_record.call_args[0][0]
        assert obs.concurrency_max == 2
        assert obs.is_attributable is False

    async def test_the_census_is_released_for_unselected_activities(self, mock_next):
        """Counted, but never leaked — an unreleased slot would inflate forever."""
        from application_sdk.observability.sizing_census import CENSUS

        interceptor = _SizingActivityInboundInterceptor(
            mock_next, 1.0, frozenset({"merge"})
        )
        with patch(_ACTIVITY_TARGET) as mock_act:
            mock_act.info.return_value = MockActivityInfo(activity_type="other")
            await interceptor.execute_activity(ExecuteInput())

        assert CENSUS.active() == 0


async def interceptor_execute(mock_next):
    interceptor = _SizingActivityInboundInterceptor(
        mock_next, 1.0, frozenset({"merge"})
    )
    return await interceptor.execute_activity(ExecuteInput())


class TestActivityAllowList:
    """Only the activities a dev names get measured."""

    async def test_unselected_activity_is_never_measured(self, mock_next):
        interceptor = _SizingActivityInboundInterceptor(
            mock_next, 1.0, frozenset({"merge"})
        )
        with (
            patch(_ACTIVITY_TARGET) as mock_act,
            patch(_TRACKER_TARGET) as mock_tracker,
            patch(_RECORD_TARGET) as mock_record,
        ):
            mock_act.info.return_value = MockActivityInfo(activity_type="write_state")
            assert await interceptor.execute_activity(ExecuteInput()) == "ok"

        # Asserting on the tracker, not the record: filtering later would also
        # record nothing while still paying setup on every activity.
        mock_tracker.assert_not_called()
        mock_record.assert_not_called()

    async def test_selected_activity_is_measured(self, mock_next):
        interceptor = _SizingActivityInboundInterceptor(
            mock_next, 1.0, frozenset({"merge", "fetch_entities"})
        )
        with (
            patch(_ACTIVITY_TARGET) as mock_act,
            patch(_TRACKER_TARGET, _tracker(ContainerTrace(peak_memory_bytes=1))),
            patch(_RECORD_TARGET) as mock_record,
        ):
            mock_act.info.return_value = MockActivityInfo(activity_type="merge")
            await interceptor.execute_activity(ExecuteInput())
        mock_record.assert_called_once()

    async def test_empty_allow_list_measures_nothing(self, mock_next):
        """Fails closed: attached but empty must be inert."""
        interceptor = _SizingActivityInboundInterceptor(mock_next, 1.0, frozenset())
        with (
            patch(_ACTIVITY_TARGET) as mock_act,
            patch(_TRACKER_TARGET) as mock_tracker,
            patch(_RECORD_TARGET) as mock_record,
        ):
            mock_act.info.return_value = MockActivityInfo(activity_type="merge")
            await interceptor.execute_activity(ExecuteInput())
        mock_tracker.assert_not_called()
        mock_record.assert_not_called()

    async def test_wildcard_measures_everything(self, mock_next):
        interceptor = _SizingActivityInboundInterceptor(
            mock_next, 1.0, frozenset({WILDCARD})
        )
        with (
            patch(_ACTIVITY_TARGET) as mock_act,
            patch(_TRACKER_TARGET, _tracker(ContainerTrace(peak_memory_bytes=1))),
            patch(_RECORD_TARGET) as mock_record,
        ):
            mock_act.info.return_value = MockActivityInfo(activity_type="anything")
            await interceptor.execute_activity(ExecuteInput())
        mock_record.assert_called_once()

    async def test_bare_name_matches_the_qualified_activity_type(self, mock_next):
        """A v3 activity registers as "{app}:{task}" but a dev writes the task name;
        requiring the qualified form would silently collect nothing."""
        interceptor = _SizingActivityInboundInterceptor(
            mock_next, 1.0, frozenset({"merge"})
        )
        with (
            patch(_ACTIVITY_TARGET) as mock_act,
            patch(_TRACKER_TARGET, _tracker(ContainerTrace(peak_memory_bytes=1))),
            patch(_RECORD_TARGET) as mock_record,
        ):
            mock_act.info.return_value = MockActivityInfo(
                activity_type="automation-engine:merge"
            )
            await interceptor.execute_activity(ExecuteInput())
        mock_record.assert_called_once()
        assert mock_record.call_args[0][0].activity_type == "automation-engine:merge"

    async def test_qualified_name_also_matches(self, mock_next):
        """Both spellings work, so same-named tasks can be disambiguated."""
        interceptor = _SizingActivityInboundInterceptor(
            mock_next, 1.0, frozenset({"automation-engine:merge"})
        )
        with (
            patch(_ACTIVITY_TARGET) as mock_act,
            patch(_TRACKER_TARGET, _tracker(ContainerTrace(peak_memory_bytes=1))),
            patch(_RECORD_TARGET) as mock_record,
        ):
            mock_act.info.return_value = MockActivityInfo(
                activity_type="automation-engine:merge"
            )
            await interceptor.execute_activity(ExecuteInput())
        mock_record.assert_called_once()

    async def test_qualified_entry_does_not_match_another_app(self, mock_next):
        """The qualified form must stay a narrowing, not a no-op."""
        interceptor = _SizingActivityInboundInterceptor(
            mock_next, 1.0, frozenset({"automation-engine:merge"})
        )
        with (
            patch(_ACTIVITY_TARGET) as mock_act,
            patch(_TRACKER_TARGET) as mock_tracker,
            patch(_RECORD_TARGET) as mock_record,
        ):
            mock_act.info.return_value = MockActivityInfo(
                activity_type="publish-app:merge"
            )
            await interceptor.execute_activity(ExecuteInput())
        mock_tracker.assert_not_called()
        mock_record.assert_not_called()

    async def test_a_failing_unselected_activity_still_propagates(self, mock_next):
        """The passthrough path must not change failure behaviour."""
        mock_next.execute_activity = AsyncMock(side_effect=ValueError("boom"))
        interceptor = _SizingActivityInboundInterceptor(
            mock_next, 1.0, frozenset({"merge"})
        )
        with patch(_ACTIVITY_TARGET) as mock_act:
            mock_act.info.return_value = MockActivityInfo(activity_type="other")
            with pytest.raises(ValueError, match="boom"):
                await interceptor.execute_activity(ExecuteInput())


class TestSizingSettings:
    def test_off_by_default(self, monkeypatch):
        """A version bump alone must change nothing on any tenant."""
        monkeypatch.delenv("APPLICATION_SDK_ENABLE_SIZING_TELEMETRY", raising=False)
        assert load_interceptor_settings().enable_sizing_telemetry is False

    def test_enabled_by_env(self, monkeypatch):
        monkeypatch.setenv("APPLICATION_SDK_ENABLE_SIZING_TELEMETRY", "true")
        assert load_interceptor_settings().enable_sizing_telemetry is True

    def test_poll_seconds_default(self, monkeypatch):
        monkeypatch.delenv(
            "APPLICATION_SDK_SIZING_TELEMETRY_POLL_SECONDS", raising=False
        )
        assert load_interceptor_settings().sizing_telemetry_poll_seconds == 1.0

    def test_poll_seconds_override(self, monkeypatch):
        monkeypatch.setenv("APPLICATION_SDK_SIZING_TELEMETRY_POLL_SECONDS", "0.5")
        assert load_interceptor_settings().sizing_telemetry_poll_seconds == 0.5

    def test_garbage_poll_seconds_falls_back(self, monkeypatch):
        """A bad env value must not stop workers starting."""
        monkeypatch.setenv("APPLICATION_SDK_SIZING_TELEMETRY_POLL_SECONDS", "soon")
        assert load_interceptor_settings().sizing_telemetry_poll_seconds == 1.0

    def test_negative_poll_seconds_is_clamped(self, monkeypatch):
        monkeypatch.setenv("APPLICATION_SDK_SIZING_TELEMETRY_POLL_SECONDS", "-5")
        assert load_interceptor_settings().sizing_telemetry_poll_seconds == 0.0

    def test_activities_default_to_empty(self, monkeypatch):
        """Unset means nothing measured, never everything."""
        monkeypatch.delenv("APPLICATION_SDK_SIZING_TELEMETRY_ACTIVITIES", raising=False)
        assert load_interceptor_settings().sizing_telemetry_activities == frozenset()

    def test_activities_are_parsed(self, monkeypatch):
        monkeypatch.setenv(
            "APPLICATION_SDK_SIZING_TELEMETRY_ACTIVITIES", "merge,fetch_entities"
        )
        assert load_interceptor_settings().sizing_telemetry_activities == frozenset(
            {"merge", "fetch_entities"}
        )

    def test_activities_tolerate_helm_whitespace_and_empty_entries(self, monkeypatch):
        """Hand-edited in a values file, so stray whitespace has to work."""
        monkeypatch.setenv(
            "APPLICATION_SDK_SIZING_TELEMETRY_ACTIVITIES", " merge , , transform ,"
        )
        assert load_interceptor_settings().sizing_telemetry_activities == frozenset(
            {"merge", "transform"}
        )

    def test_wildcard_is_parsed(self, monkeypatch):
        monkeypatch.setenv("APPLICATION_SDK_SIZING_TELEMETRY_ACTIVITIES", "*")
        assert load_interceptor_settings().sizing_telemetry_activities == frozenset(
            {"*"}
        )
