"""Per-attempt behaviour of the preflight gate (CNCT-99).

A source fault is a verdict on the attempt it happens on; attempts are
resolved per app; a dead or silent attempt suppresses the outcome row but
never the block; and every gate error names the attempt that ran.
"""

from __future__ import annotations

import asyncio
from datetime import timedelta
from unittest import mock

import pytest

from application_sdk.errors.categories import Audience, FailureCategory
from application_sdk.errors.leaves import (
    AuthError,
    DependencyUnavailableError,
    SourceUnavailableError,
)
from application_sdk.execution._temporal.preflight_gate import (
    GATE_ATTEMPTS_DEFAULT,
    GATE_ATTEMPTS_MAX,
    GATE_ATTEMPTS_MIN,
    PREFLIGHT_FAILED_ERROR_TYPE,
    PREFLIGHT_NO_VERDICT_ERROR_TYPE,
    PreflightGateInput,
    build_preflight_gate_activity,
    gate_attempts,
)
from application_sdk.execution.errors import ApplicationError
from application_sdk.handler.contracts import (
    PreflightCheck,
    PreflightGateMode,
    PreflightOutput,
    PreflightStatus,
)
from application_sdk.observability.logger_adaptor import (
    GATE_ATTEMPTS_KEY,
    GATE_MODE_KEY,
)
from tests.unit.execution._preflight_gate_classification_support import (
    _GATE,
    _gate,
    _primary_details,
    _RaisingHandler,
    _ReturningHandler,
    _SlowHandler,
)


def _non_final_attempt():
    info = mock.MagicMock()
    info.attempt = 1
    info.start_to_close_timeout = timedelta(seconds=30)
    return mock.patch(f"{_GATE}.activity.info", return_value=info)


class TestVerdictOnAnyAttempt:
    """A source fault is a verdict on the attempt it happens; nothing waits for a retry."""

    async def test_first_attempt_overrun_is_reported_not_blocked_in_hard_mode(
        self, capture_preflight_outcomes
    ) -> None:
        # Still a verdict on attempt 1 (no retry marker), but TIMEOUT is one a
        # hard gate reports rather than blocks on (FND-3040).
        gate = _gate(_SlowHandler(), mode=PreflightGateMode.HARD, budget=0.3)
        with _non_final_attempt():
            result = await gate(PreflightGateInput())
        assert result.status is PreflightStatus.NOT_READY
        row = capture_preflight_outcomes.one
        assert row["outcome"] == "would_block"
        assert row[GATE_MODE_KEY] == "hard"
        assert row[GATE_ATTEMPTS_KEY] == 1

    async def test_first_attempt_typed_source_fault_blocks_in_hard_mode(
        self, capture_preflight_outcomes
    ) -> None:
        exc = AuthError(message="The source rejected the credential")
        gate = _gate(_RaisingHandler(exc), mode=PreflightGateMode.HARD)
        with _non_final_attempt():
            with pytest.raises(ApplicationError) as excinfo:
                await gate(PreflightGateInput())
        err = excinfo.value
        assert err.type == PREFLIGHT_FAILED_ERROR_TYPE
        assert err.non_retryable is True
        details = _primary_details(err)
        assert details.category is FailureCategory.AUTH
        assert details.audience is Audience.USER
        assert details.app_name == "myapp"
        assert err.details[1]["status"] == PreflightStatus.NOT_READY.value
        (check,) = err.details[1]["checks"]
        assert check["passed"] is False
        assert capture_preflight_outcomes.one["outcome"] == "blocked"

    async def test_first_attempt_source_fault_reports_in_soft_mode(
        self, capture_preflight_outcomes
    ) -> None:
        exc = SourceUnavailableError(message="The source did not answer")
        gate = _gate(_RaisingHandler(exc), mode=PreflightGateMode.SOFT)
        with _non_final_attempt():
            result = await gate(PreflightGateInput())
        assert result.status is PreflightStatus.NOT_READY
        assert capture_preflight_outcomes.one["outcome"] == "would_block"

    async def test_store_probe_failure_on_a_non_final_attempt_still_retries(
        self, capture_preflight_outcomes
    ) -> None:
        async def _fail_store(result: PreflightOutput, budget, started) -> bool:
            result.checks.append(
                PreflightCheck(
                    name="objectStoreAccess:deployment",
                    passed=False,
                    error=DependencyUnavailableError(
                        message="store relocated", service="objectstore"
                    ).to_failure_details(),
                )
            )
            return True

        gate = build_preflight_gate_activity(
            _ReturningHandler(PreflightOutput(status=PreflightStatus.READY, checks=[])),
            app_name="myapp",
            mode=PreflightGateMode.HARD,
            budget_seconds=5,
            verify_storage=True,
        )
        with (
            _non_final_attempt(),
            mock.patch(f"{_GATE}._append_storage_checks", _fail_store),
        ):
            with pytest.raises(ApplicationError) as excinfo:
                await gate(PreflightGateInput())
        err = excinfo.value
        assert err.type == PREFLIGHT_NO_VERDICT_ERROR_TYPE
        assert err.non_retryable is False
        assert _primary_details(err).category is FailureCategory.DEPENDENCY_UNAVAILABLE
        assert not capture_preflight_outcomes.rows

    async def test_final_attempt_applies_mode(self, capture_preflight_outcomes) -> None:
        # A blocking category, so the mode shows up as a block rather than the
        # would_block row a non-blocking one shares with soft.
        gate = _gate(
            _RaisingHandler(AuthError(message="bad creds")), mode=PreflightGateMode.HARD
        )
        info = mock.MagicMock()
        info.attempt = GATE_ATTEMPTS_DEFAULT
        info.start_to_close_timeout = timedelta(seconds=30)
        with (
            mock.patch(f"{_GATE}.activity.info", return_value=info),
        ):
            with pytest.raises(ApplicationError, match="bad creds") as excinfo:
                await gate(PreflightGateInput())

        assert getattr(excinfo.value, "type", None) == PREFLIGHT_FAILED_ERROR_TYPE
        assert capture_preflight_outcomes.one["outcome"] == "blocked"

    async def test_missing_activity_context_treated_as_final(
        self, capture_preflight_outcomes
    ) -> None:
        # Outside an activity (unit tests, direct calls) enforcement must not be
        # silently skipped — default to producing the verdict.
        gate = _gate(
            _RaisingHandler(AuthError(message="bad creds")), mode=PreflightGateMode.HARD
        )
        with (
            mock.patch(f"{_GATE}.activity.info", side_effect=RuntimeError("no ctx")),
        ):
            with pytest.raises(ApplicationError, match="bad creds") as excinfo:
                await gate(PreflightGateInput())
        assert getattr(excinfo.value, "type", None) == PREFLIGHT_FAILED_ERROR_TYPE
        assert capture_preflight_outcomes.one["outcome"] == "blocked"


class TestAttemptResolution:
    """Attempts are per-app, clamped, and never raise at boot."""

    def test_default_when_unset(self) -> None:
        assert gate_attempts(None) == (GATE_ATTEMPTS_DEFAULT, "")

    def test_in_range_value_is_honoured(self) -> None:
        assert gate_attempts(1) == (1, "")

    @pytest.mark.parametrize(
        ("raw", "expected"), [(0, GATE_ATTEMPTS_MIN), (9, GATE_ATTEMPTS_MAX)]
    )
    def test_out_of_range_is_clamped_with_a_complaint(self, raw, expected) -> None:
        attempts, complaint = gate_attempts(raw)
        assert attempts == expected
        assert "outside the supported" in complaint

    @pytest.mark.parametrize("raw", ["abc", [], object(), True])
    def test_garbage_falls_back_to_default_with_a_complaint(self, raw) -> None:
        attempts, complaint = gate_attempts(raw)
        assert attempts == GATE_ATTEMPTS_DEFAULT
        assert complaint


class TestFinalAttemptFollowsThePerAppPolicy:
    """``_is_final_attempt`` must read the app's attempts, not a module default."""

    async def test_single_attempt_app_reaches_a_verdict_on_attempt_one(
        self, capture_preflight_outcomes
    ) -> None:
        # With attempts=1 there is no retry to wait for, so attempt 1 is final
        # and the no-verdict must be applied rather than deferred.
        gate = build_preflight_gate_activity(
            _SlowHandler(5.0),
            app_name="myapp",
            mode=PreflightGateMode.SOFT,
            budget_seconds=0.3,
            attempts=1,
        )
        with mock.patch(f"{_GATE}.activity.info") as info:
            info.return_value = mock.Mock(attempt=1, start_to_close_timeout=None)
            await gate(PreflightGateInput())
        assert capture_preflight_outcomes.one["outcome"] == "would_block"


class TestADeadAttemptSuppressesTheRowButNotTheBlock:
    """Liveness guards the outcome row, never the hard-mode raise.

    A genuinely dead attempt's raise is rejected by Temporal exactly like its
    return, so raising costs nothing. A live attempt the local clocks misjudged
    as dead would otherwise return ``NOT_READY`` as a successful completion,
    the workflow would discard the value, and extraction would run against a
    source the gate refused. The block carries the full payload into Temporal
    history, so a block without a row is still a run with a record of why.
    """

    @staticmethod
    def _not_ready() -> PreflightOutput:
        return PreflightOutput(
            status=PreflightStatus.NOT_READY,
            checks=[PreflightCheck(name="auth", passed=False, message="bad creds")],
        )

    async def test_not_ready_verdict_on_a_dead_attempt_still_blocks(
        self, capture_preflight_outcomes
    ) -> None:
        gate = _gate(_ReturningHandler(self._not_ready()), mode=PreflightGateMode.HARD)
        with (
            mock.patch(f"{_GATE}._attempt_is_live", return_value=False),
        ):
            with pytest.raises(ApplicationError) as excinfo:
                await gate(PreflightGateInput())
        assert excinfo.value.type == PREFLIGHT_FAILED_ERROR_TYPE
        assert excinfo.value.details[1]["status"] == "not_ready"
        assert not capture_preflight_outcomes.rows

    async def test_handler_raise_on_a_dead_attempt_still_blocks(
        self, capture_preflight_outcomes
    ) -> None:
        gate = _gate(
            _RaisingHandler(AuthError(message="bad")), mode=PreflightGateMode.HARD
        )
        with (
            mock.patch(f"{_GATE}._attempt_is_live", return_value=False),
        ):
            with pytest.raises(ApplicationError) as excinfo:
                await gate(PreflightGateInput())
        assert excinfo.value.type == PREFLIGHT_FAILED_ERROR_TYPE
        assert _primary_details(excinfo.value).category is FailureCategory.AUTH
        assert not capture_preflight_outcomes.rows

    async def test_soft_mode_on_a_dead_attempt_returns_quietly(
        self, capture_preflight_outcomes
    ) -> None:
        gate = _gate(_ReturningHandler(self._not_ready()), mode=PreflightGateMode.SOFT)
        with (
            mock.patch(f"{_GATE}._attempt_is_live", return_value=False),
        ):
            result = await gate(PreflightGateInput())
        assert result.status is PreflightStatus.NOT_READY
        assert not capture_preflight_outcomes.rows


class TestAnAttemptThatStoppedBeatingIsDead:
    """An attempt silent for longer than its heartbeat timeout has been timed out.

    Reproduced live: a worker frozen mid-attempt and resumed saw its probe fail
    in the first second back, before the heartbeat loop could learn from the
    server that the attempt was gone, and emitted a second ``blocked`` row next
    to the workflow's ``frame_lost`` row. The last send time is a local
    monotonic reading, so no clocks have to agree.
    """

    @staticmethod
    def _info(heartbeat_timeout: float | None) -> mock.MagicMock:
        info = mock.MagicMock()
        info.attempt = 1
        info.started_time = None
        info.start_to_close_timeout = timedelta(seconds=30)
        info.heartbeat_timeout = (
            timedelta(seconds=heartbeat_timeout) if heartbeat_timeout else None
        )
        return info

    def test_overdue_heartbeat_means_dead(self) -> None:
        from application_sdk.execution._temporal.preflight_gate import (
            _attempt_is_live,
            _Beats,
        )

        beats = _Beats()
        beats.last_sent -= 5.0
        with (
            mock.patch(f"{_GATE}.activity.info", return_value=self._info(1.0)),
            mock.patch(f"{_GATE}.activity.is_cancelled", return_value=False),
        ):
            assert _attempt_is_live(beats) is False

    def test_overdue_within_the_clock_grace_stays_live(self) -> None:
        """The server measures from receipt, the worker from send; the gap is
        one-way latency plus the timeout sweep. Over-suppressing a live attempt
        is the worse failure, so the heartbeat signal carries the same grace as
        the deadline signal."""
        from application_sdk.execution._temporal.preflight_gate import (
            GATE_LIVENESS_CLOCK_GRACE_SECONDS,
            _attempt_is_live,
            _Beats,
        )

        beats = _Beats()
        beats.last_sent -= 1.0 + GATE_LIVENESS_CLOCK_GRACE_SECONDS / 2
        with (
            mock.patch(f"{_GATE}.activity.info", return_value=self._info(1.0)),
            mock.patch(f"{_GATE}.activity.is_cancelled", return_value=False),
        ):
            assert _attempt_is_live(beats) is True

    def test_recent_heartbeat_means_live(self) -> None:
        from application_sdk.execution._temporal.preflight_gate import (
            _attempt_is_live,
            _Beats,
        )

        with (
            mock.patch(f"{_GATE}.activity.info", return_value=self._info(60.0)),
            mock.patch(f"{_GATE}.activity.is_cancelled", return_value=False),
        ):
            assert _attempt_is_live(_Beats()) is True

    def test_no_heartbeat_timeout_declared_stays_live(self) -> None:
        from application_sdk.execution._temporal.preflight_gate import (
            _attempt_is_live,
            _Beats,
        )

        beats = _Beats()
        beats.last_sent -= 500.0
        with (
            mock.patch(f"{_GATE}.activity.info", return_value=self._info(None)),
            mock.patch(f"{_GATE}.activity.is_cancelled", return_value=False),
        ):
            assert _attempt_is_live(beats) is True

    async def test_a_silent_attempt_emits_no_row_but_still_blocks(
        self, capture_preflight_outcomes
    ) -> None:
        output = PreflightOutput(
            status=PreflightStatus.NOT_READY,
            checks=[PreflightCheck(name="auth", passed=False, message="bad creds")],
        )
        handler = _ReturningHandler(output)

        async def _slow_return(input):
            await asyncio.sleep(0.3)
            return output

        handler.preflight_check = _slow_return
        gate = _gate(handler, mode=PreflightGateMode.HARD, budget=5)
        with (
            mock.patch(f"{_GATE}.activity.info", return_value=self._info(0.1)),
            mock.patch(f"{_GATE}.activity.is_cancelled", return_value=False),
            mock.patch(f"{_GATE}.GATE_LIVENESS_CLOCK_GRACE_SECONDS", 0),
            mock.patch(f"{_GATE}.gate_heartbeat_timings", return_value=(60.0, 600.0)),
        ):
            with pytest.raises(ApplicationError) as excinfo:
                await gate(PreflightGateInput())
        assert excinfo.value.type == PREFLIGHT_FAILED_ERROR_TYPE
        assert not capture_preflight_outcomes.rows


class TestEveryGateErrorCarriesTheAttempt:
    """``details[1].attempt`` on the block and the marker names the attempt that ran."""

    async def test_block_carries_the_current_attempt(self) -> None:
        gate = _gate(
            _RaisingHandler(AuthError(message="bad")), mode=PreflightGateMode.HARD
        )
        info = mock.MagicMock()
        info.attempt = 2
        info.start_to_close_timeout = timedelta(seconds=30)
        with (
            mock.patch(f"{_GATE}.activity.info", return_value=info),
        ):
            with pytest.raises(ApplicationError) as excinfo:
                await gate(PreflightGateInput())
        assert excinfo.value.details[1]["attempt"] == 2

    async def test_block_outside_an_activity_reports_attempt_one(self) -> None:
        gate = _gate(
            _RaisingHandler(AuthError(message="bad")), mode=PreflightGateMode.HARD
        )
        with pytest.raises(ApplicationError) as excinfo:
            await gate(PreflightGateInput())
        assert excinfo.value.details[1]["attempt"] == 1
