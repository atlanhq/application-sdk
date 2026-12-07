"""The budget the preflight gate enforces (CNCT-99).

Per-app budget resolution and clamping, the timeouts derived from it, the
remaining budget handed to the handler, cancellation at the advertised
deadline even for an uncooperative handler, and credential resolution running
under the same deadline.
"""

from __future__ import annotations

import asyncio
from datetime import timedelta
from unittest import mock

import pytest

from application_sdk.errors.categories import FailureCategory
from application_sdk.execution._temporal.preflight_gate import (
    GATE_ATTEMPTS_DEFAULT,
    GATE_TIMEOUT_DEFAULT_SECONDS,
    GATE_TIMEOUT_MAX_SECONDS,
    GATE_TIMEOUT_MIN_SECONDS,
    PreflightClassification,
    PreflightGateInput,
    build_preflight_gate_activity,
    gate_budget_seconds,
    gate_timeouts,
)
from application_sdk.execution.errors import ApplicationError
from application_sdk.handler.base import DefaultHandler
from application_sdk.handler.contracts import (
    PreflightGateMode,
    PreflightInput,
    PreflightOutput,
    PreflightStatus,
)
from application_sdk.observability.logger_adaptor import (
    GATE_CLASSIFICATION_KEY,
    GATE_TIMEOUT_KEY,
)
from tests.unit.execution._preflight_gate_classification_support import (
    _GATE,
    _gate,
    _patched_resolution,
    _primary_details,
    _RecordingHandler,
    _SlowHandler,
)


class TestBudgetResolution:
    """The per-app budget is clamped once and the complaint travels with it.

    Pure and silent: the worker logs the complaint once at boot, the workflow
    discards it, and both land on the same number.
    """

    def test_default_when_unset(self) -> None:
        assert gate_budget_seconds(None) == (GATE_TIMEOUT_DEFAULT_SECONDS, "")

    def test_in_range_value_is_honoured(self) -> None:
        assert gate_budget_seconds(60) == (60, "")

    def test_numeric_string_is_accepted(self) -> None:
        assert gate_budget_seconds("60") == (60, "")

    @pytest.mark.parametrize(
        ("raw", "expected"),
        [(500, GATE_TIMEOUT_MAX_SECONDS), (2, GATE_TIMEOUT_MIN_SECONDS)],
    )
    def test_out_of_range_is_clamped_with_a_complaint(self, raw, expected) -> None:
        budget, complaint = gate_budget_seconds(raw)
        assert budget == expected
        assert "outside the supported" in complaint

    @pytest.mark.parametrize("raw", ["abc", "", [], {}, object(), True])
    def test_garbage_falls_back_to_default_with_a_complaint(self, raw) -> None:
        budget, complaint = gate_budget_seconds(raw)
        assert budget == GATE_TIMEOUT_DEFAULT_SECONDS
        assert complaint


class TestTimeoutDerivation:
    """start_to_close and schedule_to_close both derive from the one budget."""

    def test_start_to_close_adds_headroom_for_classification(self) -> None:
        # The activity's own wait_for must fire *before* Temporal's timeout,
        # otherwise the activity never runs its except and the classification
        # is lost — which is the whole CNCT-99 defect.
        start_to_close, _ = gate_timeouts(25)
        assert start_to_close.total_seconds() > 25

    def test_schedule_to_close_fits_two_attempts(self) -> None:
        # Otherwise the retry policy is cosmetic: the second attempt cannot start
        # before the schedule cap fires.
        for budget in (GATE_TIMEOUT_MIN_SECONDS, 25, GATE_TIMEOUT_MAX_SECONDS):
            start_to_close, schedule_to_close = gate_timeouts(budget)
            assert schedule_to_close.total_seconds() >= (
                GATE_ATTEMPTS_DEFAULT * start_to_close.total_seconds()
            )

    def test_scales_with_budget(self) -> None:
        small, _ = gate_timeouts(GATE_TIMEOUT_MIN_SECONDS)
        large, _ = gate_timeouts(GATE_TIMEOUT_MAX_SECONDS)
        assert large > small

    @pytest.mark.parametrize("raw", [None, "abc", 10_000, -5, True])
    def test_clamps_its_own_input_silently(self, raw, gate_records) -> None:
        # The workflow sizes activity timeouts from this on every run, so it must
        # land on the same number the activity was built with — without
        # re-warning per run about a value the worker already complained about
        # once at boot.
        start_to_close, schedule_to_close = gate_timeouts(raw)
        assert start_to_close.total_seconds() > GATE_TIMEOUT_MIN_SECONDS
        assert schedule_to_close > start_to_close
        assert gate_records("WARNING") == []

    def test_agrees_with_the_worker_side_resolution(self) -> None:
        # Two independent readers of the same ClassVar: the workflow (timeouts)
        # and the worker (activity budget). If they diverged, Temporal's timeout
        # could beat the activity's own and the classification would be lost.
        for raw in (None, "abc", 10_000, 60):
            budget, _ = gate_budget_seconds(raw)
            from_workflow, _ = gate_timeouts(raw)
            assert from_workflow.total_seconds() > budget


class TestRemainingBudget:
    """The handler is handed what is *left*, not the nominal budget."""

    async def test_handler_receives_budget_minus_resolution(self) -> None:
        handler = _RecordingHandler()
        gate = _gate(handler, mode=PreflightGateMode.SOFT, budget=30)

        with _patched_resolution(sleep=0.2):
            await gate(PreflightGateInput())

        assert handler.preflight_input is not None
        # Strictly less than the nominal budget: resolution already spent some.
        assert handler.preflight_input.timeout_seconds < 30


class _CancellationSwallowingHandler(DefaultHandler):
    """Catches the gate's cancellation and keeps going — the defensive-handler
    shape that defeats ``asyncio.wait_for`` entirely."""

    def __init__(self, *, then_return: bool) -> None:
        self._then_return = then_return
        self.finished = False

    async def preflight_check(self, input: PreflightInput) -> PreflightOutput:
        try:
            await asyncio.sleep(5)
        except BaseException:
            if self._then_return:
                # wait_for would hand this straight back as a real verdict.
                return PreflightOutput(status=PreflightStatus.READY, checks=[])
            await asyncio.sleep(5)  # ignores the cancel and keeps working
        self.finished = True
        return PreflightOutput(status=PreflightStatus.READY, checks=[])


class TestUncooperativeHandlerCannotDefeatTheBudget:
    """The budget must hold even when the handler does not cooperate.

    ``asyncio.wait_for`` cancels the handler and then *awaits* it, so a handler
    that swallows CancelledError either returns a value (enforcement silently
    skipped) or runs past start_to_close (Temporal kills the activity and the
    classification is lost — the original CNCT-99 defect through another door).
    """

    async def test_swallow_and_return_does_not_become_a_verdict(
        self, capture_preflight_outcomes
    ) -> None:
        gate = _gate(
            _CancellationSwallowingHandler(then_return=True),
            mode=PreflightGateMode.HARD,
            budget=0.3,
        )
        result = await gate(PreflightGateInput())
        # The handler's READY never reaches the caller: the overrun is the
        # verdict. TIMEOUT is reported, not blocked, in hard mode (FND-3040).
        assert result.status is PreflightStatus.NOT_READY
        event = capture_preflight_outcomes.one
        assert event["outcome"] == "would_block"
        assert event["reason"] == "TIMEOUT"
        assert (
            event[GATE_CLASSIFICATION_KEY]
            == PreflightClassification.SOURCE_UNVERIFIABLE
        )

    async def test_ignoring_the_cancel_does_not_hold_the_activity_open(
        self, capture_preflight_outcomes
    ) -> None:
        # The gate must classify at the deadline, not wait for the handler to
        # unwind — otherwise it blows start_to_close and loses the verdict.
        handler = _CancellationSwallowingHandler(then_return=False)
        gate = _gate(handler, mode=PreflightGateMode.HARD, budget=0.3)
        result = await gate(PreflightGateInput())
        assert result.status is PreflightStatus.NOT_READY
        assert capture_preflight_outcomes.one["reason"] == "TIMEOUT"
        # The handler is still working off the cancel it swallowed: the gate
        # returned without waiting for it. Asserted on the handler, not on
        # elapsed time, which measured the runner (FND-4233).
        assert not handler.finished, "gate waited for an uncooperative handler"


class TestCeilingRaisedToThreeHundred:
    """A source that genuinely needs two minutes must be declarable.

    Measured p95 for one federated source sits near 124s, so the previous 120s
    ceiling could not express a budget that source could actually meet.
    """

    def test_ceiling_is_three_hundred(self) -> None:
        assert GATE_TIMEOUT_MAX_SECONDS == 300

    def test_a_slow_source_budget_survives_resolution(self) -> None:
        assert gate_budget_seconds(180)[0] == 180

    def test_schedule_to_close_tracks_attempts(self) -> None:
        # One attempt at the ceiling must not reserve the two-attempt window:
        # that would hold a worker slot for twice as long as the owner asked.
        _, one = gate_timeouts(GATE_TIMEOUT_MAX_SECONDS, attempts=1)
        _, two = gate_timeouts(GATE_TIMEOUT_MAX_SECONDS, attempts=2)
        assert one < two

    def test_single_attempt_still_fits_its_own_attempt(self) -> None:
        start_to_close, schedule_to_close = gate_timeouts(
            GATE_TIMEOUT_MAX_SECONDS, attempts=1
        )
        assert schedule_to_close > start_to_close


class TestResolutionRunsUnderTheBudget:
    """Credential resolution shares the gate's deadline instead of having none."""

    async def test_hung_resolution_ends_at_the_budget_as_plumbing(
        self, capture_preflight_outcomes
    ) -> None:
        handler = _RecordingHandler()
        gate = _gate(handler, mode=PreflightGateMode.HARD, budget=0.4)
        with (
            _patched_resolution(sleep=60),
        ):
            with pytest.raises(ApplicationError) as excinfo:
                # Resolution hangs for 60s; a gate that waited on it past its
                # own budget could not finish inside this bound.
                await asyncio.wait_for(gate(PreflightGateInput()), 30)

        assert excinfo.value.type == "DependencyUnavailableError"
        details = _primary_details(excinfo.value)
        assert details.category is FailureCategory.DEPENDENCY_UNAVAILABLE
        assert "consumed the entire preflight budget" in details.message
        assert handler.preflight_input is None
        assert not capture_preflight_outcomes.rows

    async def test_resolution_inside_the_budget_still_reaches_the_handler(self) -> None:
        handler = _RecordingHandler()
        gate = _gate(handler, mode=PreflightGateMode.HARD, budget=5)
        with _patched_resolution(sleep=0.05):
            await gate(PreflightGateInput())
        assert handler.preflight_input is not None


class TestResolutionTimeoutIsOnlyExhaustionWhenTheClockAgrees:
    """``asyncio.TimeoutError`` is the builtin ``TimeoutError``; a socket raises it too."""

    async def test_a_quick_socket_timeout_is_not_reported_as_budget_exhaustion(
        self,
    ) -> None:
        gate = _gate(_RecordingHandler(), mode=PreflightGateMode.HARD, budget=30)
        with (
            _patched_resolution(raises=TimeoutError("socket read timed out")),
        ):
            with pytest.raises(ApplicationError) as excinfo:
                await gate(PreflightGateInput())
        message = _primary_details(excinfo.value).message
        assert "consumed the entire preflight budget" not in message
        assert "socket read timed out" in message


class TestHandlerIsCancelledAtTheAdvertisedBudget:
    """The deadline the gate enforces is the number it hands the handler.

    With storage verification opted in, a reserve is carved out of the
    advertised ``timeout_seconds``. A handler that sizes its probes to that
    field must be cancelled at that field, or the reserve is advisory and the
    timeout message blames the handler for a deadline it was never given.
    """

    async def test_storage_reserve_is_enforced_not_just_advertised(
        self, capture_preflight_outcomes
    ) -> None:
        handler = _SlowHandler(3.0)
        gate = build_preflight_gate_activity(
            handler,
            app_name="myapp",
            mode=PreflightGateMode.SOFT,
            budget_seconds=5,
            verify_storage=True,
        )
        result = await gate(PreflightGateInput())
        assert result.status is PreflightStatus.NOT_READY
        # Cancelled before its 3s of work completed, so at the advertised 2s,
        # not at the 5s budget the reserve was carved from.
        assert handler.completed is False
        row = capture_preflight_outcomes.one
        assert row["outcome"] == "would_block"
        assert "2s budget" in result.checks[0].resolved_message


class TestTheRowReportsTheBudgetTheHandlerGot:
    """``gate_timeout`` on the row is the enforced budget, not the declared one.

    ``_effective_budget`` clamps the declared budget under the ``start_to_close``
    Temporal actually scheduled, which differs during a rolling deploy. A row
    stamped with the declared number would make a consumer compute headroom
    against a budget the handler never had.
    """

    async def test_a_clamped_budget_is_what_the_row_carries(
        self, capture_preflight_outcomes
    ) -> None:
        info = mock.MagicMock()
        info.attempt = 1
        info.started_time = None
        info.heartbeat_timeout = None
        info.start_to_close_timeout = timedelta(seconds=10)
        gate = _gate(_RecordingHandler(), mode=PreflightGateMode.SOFT, budget=300)
        with (
            mock.patch(f"{_GATE}.activity.info", return_value=info),
        ):
            await gate(PreflightGateInput())
        assert capture_preflight_outcomes.one[GATE_TIMEOUT_KEY] == 5


class TestDeadlineReachedTakesTheClockResolutionIntoAccount:
    """asyncio fires a timer up to one clock resolution early.

    A ``wait_for`` that expired on the loop's clock can read a hair short on a
    fresh ``time.monotonic()`` reading, about 15 ms on Windows. Without the
    tolerance a budget the loop did spend was reported as a socket timeout.
    """

    def test_exactly_at_the_deadline(self) -> None:
        from application_sdk.execution._temporal.preflight_gate import _deadline_reached

        assert _deadline_reached(0.4, 0.4) is True

    def test_short_by_less_than_one_clock_resolution_counts_as_reached(self) -> None:
        import time

        from application_sdk.execution._temporal.preflight_gate import _deadline_reached

        resolution = time.get_clock_info("monotonic").resolution
        assert _deadline_reached(0.4 - resolution / 2, 0.4) is True

    def test_well_short_is_not_reached(self) -> None:
        from application_sdk.execution._temporal.preflight_gate import _deadline_reached

        assert _deadline_reached(0.2, 0.4) is False

    def test_a_socket_timeout_early_in_a_real_budget_is_not_exhaustion(self) -> None:
        from application_sdk.execution._temporal.preflight_gate import _deadline_reached

        assert _deadline_reached(2.0, 149.0) is False
