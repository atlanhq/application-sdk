"""Attempt liveness, heartbeating and verdict persistence for the preflight gate.

Which attempts may still emit (orphaned, live, cancelled, abandoned), that
heartbeat cleanup never outranks the verdict, that the activity heartbeats
while the handler runs, and that every verdict is persisted without a
results-store failure ever failing the run.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest import mock

import pytest

from application_sdk.errors.leaves import (
    AuthError,
)
from application_sdk.execution._temporal.preflight_gate import (
    PreflightGateInput,
    build_preflight_gate_activity,
    gate_heartbeat_timings,
    gate_timeouts,
    is_preflight_block,
)
from application_sdk.execution.errors import ApplicationError
from application_sdk.handler.base import DefaultHandler
from application_sdk.handler.contracts import (
    PreflightCheck,
    PreflightGateMode,
    PreflightInput,
    PreflightOutput,
    PreflightStatus,
)
from application_sdk.preflight.outcome import OutcomeRow, PreflightRowOutcome
from tests.unit.execution._preflight_gate_activity_support import (
    _GATE,
    _outcome_event,
    _verdict_gate,
)


class TestOrphanedAttemptEmission:
    """CONNECT-1170 gap 1: an attempt Temporal already abandoned still emits.

    On a production run, attempt 1 was killed at ``start_to_close`` but kept
    running (no heartbeat, so cancellation is never delivered) and wrote its
    ``would_block`` verdict row seconds after the deadline; attempt 2 then
    wrote ``proceeded``. The documented dedupe key ``(workflow_run_id,
    outcome)`` keeps both rows, so a consumer records a block for a run that
    passed — corrupting the series hard mode is decided from.
    """

    async def test_attempt_past_its_deadline_emits_no_verdict_row(
        self, capture_preflight_outcomes
    ) -> None:
        out = PreflightOutput(
            status=PreflightStatus.NOT_READY,
            checks=[PreflightCheck(name="connectivity", passed=False)],
        )
        gate = _verdict_gate(out, mode=PreflightGateMode.SOFT)
        # activity.info() as the abandoned attempt sees it: its start_to_close
        # deadline passed minutes ago, so Temporal has stopped waiting and may
        # already be running the next attempt.
        dead_attempt = SimpleNamespace(
            attempt=1,
            start_to_close_timeout=timedelta(seconds=60),
            started_time=datetime.now(UTC) - timedelta(seconds=300),
        )
        with (
            mock.patch(f"{_GATE}.activity.info", return_value=dead_attempt),
        ):
            await gate(PreflightGateInput())
        assert _outcome_event(capture_preflight_outcomes) is None


class TestHeartbeatCleanupCannotOutrankTheVerdict:
    """CONNECT-1170 Round 1 Must fix 1: cleanup must never replace the verdict.

    A heartbeat task that ignores its stop event and swallows cancellation
    makes ``finally`` raise ``CancelledError`` — a ``BaseException`` that
    replaces the block the gate just decided on, turning a hard-mode block
    into a fail-open proceed.
    """

    @staticmethod
    async def _unstoppable_loop(**kwargs):
        while True:
            await asyncio.sleep(60)

    async def test_hard_mode_block_survives_a_stuck_heartbeat_task(self) -> None:
        out = PreflightOutput(
            status=PreflightStatus.NOT_READY,
            checks=[PreflightCheck(name="connectivity", passed=False)],
        )
        gate = _verdict_gate(out, mode=PreflightGateMode.HARD)
        with (
            mock.patch(
                "application_sdk.execution.heartbeat.auto_heartbeat_loop",
                self._unstoppable_loop,
            ),
            mock.patch(f"{_GATE}.gate_heartbeat_timings", return_value=(60.0, 0.01)),
        ):
            with pytest.raises(
                ApplicationError, match="Preflight check failed"
            ) as excinfo:
                await gate(PreflightGateInput())
        assert is_preflight_block(excinfo.value) is True
        assert not isinstance(excinfo.value, asyncio.CancelledError)

    async def test_soft_mode_ready_survives_a_stuck_heartbeat_task(self) -> None:
        gate = _verdict_gate(
            PreflightOutput(status=PreflightStatus.READY, checks=[]),
            mode=PreflightGateMode.SOFT,
        )
        with (
            mock.patch(
                "application_sdk.execution.heartbeat.auto_heartbeat_loop",
                self._unstoppable_loop,
            ),
            mock.patch(f"{_GATE}.gate_heartbeat_timings", return_value=(60.0, 0.01)),
        ):
            result = await gate(PreflightGateInput())
        assert result.status is PreflightStatus.READY


class TestLiveAttemptStillEmits:
    """CONNECT-1170 gap 1: the liveness guard must not over-suppress.

    A live attempt — one inside its start_to_close window — keeps its verdict
    row; suppression is only for attempts Temporal has already abandoned.
    """

    async def test_live_attempt_still_emits_verdict_row(
        self, capture_preflight_outcomes
    ) -> None:
        out = PreflightOutput(
            status=PreflightStatus.NOT_READY,
            checks=[PreflightCheck(name="connectivity", passed=False)],
        )
        gate = _verdict_gate(out, mode=PreflightGateMode.SOFT)
        live_attempt = SimpleNamespace(
            attempt=1,
            start_to_close_timeout=timedelta(seconds=60),
            started_time=datetime.now(UTC),
        )
        with (
            mock.patch(f"{_GATE}.activity.info", return_value=live_attempt),
        ):
            await gate(PreflightGateInput())
        event = _outcome_event(capture_preflight_outcomes)
        assert event is not None
        assert event["outcome"] == "would_block"

    async def test_attempt_near_its_deadline_still_emits_verdict_row(
        self, capture_preflight_outcomes
    ) -> None:
        # Production geometry: the gate emits ~5s before the deadline (the
        # headroom GATE_ACTIVITY_HEADROOM_SECONDS reserves). A guard that
        # suppresses there is the over-suppression that would actually bite.
        out = PreflightOutput(
            status=PreflightStatus.NOT_READY,
            checks=[PreflightCheck(name="connectivity", passed=False)],
        )
        gate = _verdict_gate(out, mode=PreflightGateMode.SOFT)
        near_deadline = SimpleNamespace(
            attempt=1,
            start_to_close_timeout=timedelta(seconds=60),
            started_time=datetime.now(UTC) - timedelta(seconds=55),
        )
        with (
            mock.patch(f"{_GATE}.activity.info", return_value=near_deadline),
        ):
            await gate(PreflightGateInput())
        event = _outcome_event(capture_preflight_outcomes)
        assert event is not None
        assert event["outcome"] == "would_block"


class TestGateHeartbeat:
    """CONNECT-1170 gap 3: the activity heartbeats while the handler runs."""

    async def test_heartbeat_sent_while_handler_runs(self) -> None:
        beat = asyncio.Event()
        beats: list[int] = []

        def _record_beat(attempt: int) -> None:
            beats.append(attempt)
            beat.set()

        class _WaitingReadyHandler(DefaultHandler):
            async def preflight_check(self, input: PreflightInput) -> PreflightOutput:
                await beat.wait()
                return PreflightOutput(status=PreflightStatus.READY, checks=[])

        gate = build_preflight_gate_activity(
            _WaitingReadyHandler(),
            app_name="myapp",
            mode=PreflightGateMode.SOFT,
            budget_seconds=2,
        )
        with (
            mock.patch(f"{_GATE}.gate_heartbeat_timings", return_value=(60.0, 0.01)),
            mock.patch(f"{_GATE}.activity.heartbeat", side_effect=_record_beat),
        ):
            result = await gate(PreflightGateInput())
        assert result.status is PreflightStatus.READY
        assert beats[0] == 1

    async def test_min_budget_heartbeat_still_fits_inside_start_to_close(self) -> None:
        # The knobs are derived, not fixed: at the 5s budget floor a fixed 60s
        # timeout would be server-capped to start_to_close and never fire
        # first, silently disabling stall detection for short-budget apps.
        start_to_close, _ = gate_timeouts(5, 1)
        timeout, interval = gate_heartbeat_timings(start_to_close.total_seconds())
        assert timeout < start_to_close.total_seconds()
        assert 0 < interval < timeout

    async def test_default_budget_reproduces_the_sdk_wide_pair(self) -> None:
        start_to_close, _ = gate_timeouts(None, None)
        timeout, interval = gate_heartbeat_timings(start_to_close.total_seconds())
        assert (timeout, interval) == (60.0, 10.0)


class TestCancelledAttemptSuppression:
    """Cancellation is the primary liveness signal — no clocks involved."""

    async def test_cancelled_attempt_emits_no_verdict_row(
        self, capture_preflight_outcomes
    ) -> None:
        # Temporal delivers cancellation in heartbeat responses; a cancelled
        # attempt is abandoned even while still inside its deadline window.
        out = PreflightOutput(
            status=PreflightStatus.NOT_READY,
            checks=[PreflightCheck(name="connectivity", passed=False)],
        )
        gate = _verdict_gate(out, mode=PreflightGateMode.SOFT)
        inside_deadline = SimpleNamespace(
            attempt=1,
            start_to_close_timeout=timedelta(seconds=60),
            started_time=datetime.now(UTC),
        )
        with (
            mock.patch(f"{_GATE}.activity.info", return_value=inside_deadline),
            mock.patch(f"{_GATE}.activity.is_cancelled", return_value=True),
        ):
            await gate(PreflightGateInput())
        assert _outcome_event(capture_preflight_outcomes) is None

    async def test_naive_started_time_live_and_expired(
        self, capture_preflight_outcomes
    ) -> None:
        # temporalio stamps aware datetimes today; the naive branch is the
        # compatibility path and must judge liveness the same way.
        out = PreflightOutput(
            status=PreflightStatus.NOT_READY,
            checks=[PreflightCheck(name="connectivity", passed=False)],
        )
        for age_seconds, expect_row in ((0, True), (300, False)):
            rows_before = len(capture_preflight_outcomes.rows)
            gate = _verdict_gate(out, mode=PreflightGateMode.SOFT)
            naive = SimpleNamespace(
                attempt=1,
                start_to_close_timeout=timedelta(seconds=60),
                started_time=datetime.now(UTC).replace(tzinfo=None)
                - timedelta(seconds=age_seconds),
            )
            with mock.patch(f"{_GATE}.activity.info", return_value=naive):
                await gate(PreflightGateInput())
            emitted = len(capture_preflight_outcomes.rows) > rows_before
            assert emitted is expect_row

    async def test_incident_geometry_is_suppressed(
        self, capture_preflight_outcomes
    ) -> None:
        # The row that motivated gap 1 landed 3.2s past its deadline. The
        # 2s skew grace must not wave it through — a 5s grace did, which is
        # why the grace is tighter than the 5s emit headroom.
        out = PreflightOutput(
            status=PreflightStatus.NOT_READY,
            checks=[PreflightCheck(name="connectivity", passed=False)],
        )
        gate = _verdict_gate(out, mode=PreflightGateMode.SOFT)
        incident = SimpleNamespace(
            attempt=1,
            start_to_close_timeout=timedelta(seconds=155),
            started_time=datetime.now(UTC) - timedelta(seconds=158.2),
        )
        with (
            mock.patch(f"{_GATE}.activity.info", return_value=incident),
        ):
            await gate(PreflightGateInput())
        assert _outcome_event(capture_preflight_outcomes) is None


class TestAnAbandonedAttemptWritesNothingAnywhere:
    """The suppression covers the store, not only the log.

    Gap 1 was an orphaned attempt corrupting the outcome *series*; once the
    verdict is also persisted (CONNECT-1142) the same attempt can corrupt the
    *store* the same way — appending a stale verdict beside the live attempt's
    row. These assert the converse of "an outcome row implies a store row":
    no row means no write, on both abandonment signals.
    """

    @staticmethod
    def _not_ready() -> PreflightOutput:
        return PreflightOutput(
            status=PreflightStatus.NOT_READY,
            checks=[PreflightCheck(name="connectivity", passed=False)],
        )

    async def test_an_attempt_past_its_deadline_does_not_persist(
        self, capture_preflight_outcomes
    ) -> None:
        gate = _verdict_gate(self._not_ready(), mode=PreflightGateMode.SOFT)
        dead_attempt = SimpleNamespace(
            attempt=1,
            start_to_close_timeout=timedelta(seconds=60),
            started_time=datetime.now(UTC) - timedelta(seconds=300),
        )
        with (
            mock.patch(f"{_GATE}.activity.info", return_value=dead_attempt),
            mock.patch(f"{_GATE}.persist_check_result") as persist,
        ):
            await gate(PreflightGateInput())
        assert _outcome_event(capture_preflight_outcomes) is None
        persist.assert_not_called()

    async def test_a_cancelled_attempt_does_not_persist(
        self, capture_preflight_outcomes
    ) -> None:
        gate = _verdict_gate(self._not_ready(), mode=PreflightGateMode.SOFT)
        inside_deadline = SimpleNamespace(
            attempt=1,
            start_to_close_timeout=timedelta(seconds=60),
            started_time=datetime.now(UTC),
        )
        with (
            mock.patch(f"{_GATE}.activity.info", return_value=inside_deadline),
            mock.patch(f"{_GATE}.activity.is_cancelled", return_value=True),
            mock.patch(f"{_GATE}.persist_check_result") as persist,
        ):
            await gate(PreflightGateInput())
        assert _outcome_event(capture_preflight_outcomes) is None
        persist.assert_not_called()

    async def test_an_abandoned_proceed_does_not_persist(
        self, capture_preflight_outcomes
    ) -> None:
        # The READY path too: it reaches _emit_outcome by a different branch,
        # and a stale "this source is fine" row is the worse one to leave.
        gate = _verdict_gate(
            PreflightOutput(status=PreflightStatus.READY, checks=[]),
            mode=PreflightGateMode.SOFT,
        )
        dead_attempt = SimpleNamespace(
            attempt=1,
            start_to_close_timeout=timedelta(seconds=60),
            started_time=datetime.now(UTC) - timedelta(seconds=300),
        )
        with (
            mock.patch(f"{_GATE}.activity.info", return_value=dead_attempt),
            mock.patch(f"{_GATE}.persist_check_result") as persist,
        ):
            await gate(PreflightGateInput())
        assert _outcome_event(capture_preflight_outcomes) is None
        persist.assert_not_called()

    async def test_an_abandoned_unverifiable_source_does_not_persist(
        self, capture_preflight_outcomes
    ) -> None:
        # And the no_verdict path, the third _emit_outcome call site.
        class _Crashing(DefaultHandler):
            async def preflight_check(self, input: PreflightInput) -> PreflightOutput:
                raise RuntimeError("driver blew up")

        # attempts=1 so this abandoned attempt is also the final one: on a
        # non-final attempt _no_verdict defers by raising and never reaches the
        # emit site, which would make the assertion below vacuous.
        gate = build_preflight_gate_activity(
            _Crashing(), app_name="myapp", mode=PreflightGateMode.SOFT, attempts=1
        )
        dead_attempt = SimpleNamespace(
            attempt=1,
            start_to_close_timeout=timedelta(seconds=60),
            started_time=datetime.now(UTC) - timedelta(seconds=300),
        )
        with (
            mock.patch(f"{_GATE}.activity.info", return_value=dead_attempt),
            mock.patch(f"{_GATE}.persist_check_result") as persist,
        ):
            result = await gate(PreflightGateInput())
        assert result.status is PreflightStatus.NOT_READY
        assert _outcome_event(capture_preflight_outcomes) is None
        persist.assert_not_called()


class TestTheVerdictIsPersisted:
    """Every outcome the gate emits also leaves a row in the tenant's store.

    One rule rather than three call sites: the extraction and the write itself are
    covered in ``test_preflight_persist.py``, so these assert only *that* the gate
    hands each verdict over, and that it does so before any hard-mode raise.
    """

    SLUG = "example-source-aBcD1234"

    def _input(self) -> PreflightGateInput:
        return PreflightGateInput(entrypoint="crawl", workflow_slug=self.SLUG)

    async def test_a_proceeding_run_is_persisted(self) -> None:
        gate = _verdict_gate(PreflightOutput(status=PreflightStatus.READY))
        with mock.patch(f"{_GATE}.persist_check_result") as persist:
            await gate(self._input())
        assert persist.call_count == 1
        # The store is handed the logged row itself, and writes its verdict:
        # the log row and the store row are two views of one OutcomeRow.
        row = persist.call_args.args[1]
        assert isinstance(row, OutcomeRow)
        assert row.verdict is not None
        assert row.verdict.status is PreflightStatus.READY
        assert row.outcome is PreflightRowOutcome.PROCEEDED

    async def test_a_soft_mode_block_is_persisted(self) -> None:
        out = PreflightOutput(
            status=PreflightStatus.NOT_READY,
            checks=[
                PreflightCheck(name="auth", passed=False, error=AuthError(message="x"))
            ],
        )
        gate = _verdict_gate(out, mode=PreflightGateMode.SOFT)
        with mock.patch(f"{_GATE}.persist_check_result") as persist:
            await gate(self._input())
        assert persist.call_count == 1

    async def test_a_hard_mode_block_is_persisted_before_it_raises(self) -> None:
        # The row must survive the abort: a blocked run is the one whose verdict
        # the store most needs.
        out = PreflightOutput(
            status=PreflightStatus.NOT_READY,
            checks=[
                PreflightCheck(name="auth", passed=False, error=AuthError(message="x"))
            ],
        )
        gate = _verdict_gate(out, mode=PreflightGateMode.HARD)
        with mock.patch(f"{_GATE}.persist_check_result") as persist:
            with pytest.raises(ApplicationError):
                await gate(self._input())
        assert persist.call_count == 1

    async def test_a_source_that_could_not_be_verified_is_persisted(self) -> None:
        class _Crashing(DefaultHandler):
            async def preflight_check(self, input: PreflightInput) -> PreflightOutput:
                raise RuntimeError("driver blew up")

        gate = build_preflight_gate_activity(
            _Crashing(), app_name="myapp", mode=PreflightGateMode.SOFT
        )
        with mock.patch(f"{_GATE}.persist_check_result") as persist:
            result = await gate(self._input())
        assert result.status is PreflightStatus.NOT_READY
        assert persist.call_count == 1

    async def test_the_slug_travels_into_the_row_builder(self) -> None:
        gate = _verdict_gate(PreflightOutput(status=PreflightStatus.READY))
        with mock.patch(f"{_GATE}.persist_check_result") as persist:
            await gate(self._input())
        assert persist.call_args.args[0].workflow_slug == self.SLUG


class TestPersistenceCanNeverFailTheRun:
    """A results store is not allowed to break a customer's run.

    ``persist_check_result`` swallows its own failures, so these raise *through*
    it — the boundary the gate itself must hold, whatever the module below does.
    Every outcome is covered, because the two that raise are the ones where a
    stray exception would be hardest to tell apart from the deliberate block.
    """

    SLUG = "example-source-aBcD1234"

    def _input(self) -> PreflightGateInput:
        return PreflightGateInput(entrypoint="crawl", workflow_slug=self.SLUG)

    @staticmethod
    def _exploding():
        return mock.patch(
            f"{_GATE}.persist_check_result", side_effect=RuntimeError("store down")
        )

    @staticmethod
    def _not_ready() -> PreflightOutput:
        return PreflightOutput(
            status=PreflightStatus.NOT_READY,
            checks=[
                PreflightCheck(name="auth", passed=False, error=AuthError(message="x"))
            ],
        )

    async def test_a_healthy_run_still_proceeds(self) -> None:
        gate = _verdict_gate(PreflightOutput(status=PreflightStatus.READY))
        with self._exploding():
            result = await gate(self._input())
        assert result.status is PreflightStatus.READY

    async def test_a_soft_mode_verdict_is_still_returned(self) -> None:
        gate = _verdict_gate(self._not_ready(), mode=PreflightGateMode.SOFT)
        with self._exploding():
            result = await gate(self._input())
        assert result.status is PreflightStatus.NOT_READY

    async def test_a_hard_mode_block_still_raises_the_block_and_not_the_store(
        self,
    ) -> None:
        # The failure mode this guards: a store error escaping here would abort
        # the run too, but as an untyped fault — so the workflow would fail open
        # instead of reporting a preflight block, and the customer would see the
        # wrong reason for the wrong outcome.
        gate = _verdict_gate(self._not_ready(), mode=PreflightGateMode.HARD)
        with self._exploding(), pytest.raises(ApplicationError) as excinfo:
            await gate(self._input())
        assert "store down" not in str(excinfo.value)

    async def test_an_unverifiable_source_still_reaches_its_verdict(self) -> None:
        class _Crashing(DefaultHandler):
            async def preflight_check(self, input: PreflightInput) -> PreflightOutput:
                raise RuntimeError("driver blew up")

        gate = build_preflight_gate_activity(
            _Crashing(), app_name="myapp", mode=PreflightGateMode.SOFT
        )
        with self._exploding():
            result = await gate(self._input())
        assert result.status is PreflightStatus.NOT_READY


class TestACancelledGateCancelsTheHandler:
    """FND-5716: cancelling the gate must not leave the handler probing.

    Temporal cancels the gate on workflow cancel, heartbeat timeout and worker
    shutdown. A handler left running holds a source connection and the bound
    credentials, and the next attempt starts a second probe beside it.
    """

    async def test_handler_sees_cancelled_error(self) -> None:
        started = asyncio.Event()
        cancelled = asyncio.Event()

        class _SlowProbe(DefaultHandler):
            async def preflight_check(self, input: PreflightInput) -> PreflightOutput:
                started.set()
                try:
                    await asyncio.sleep(30)
                except asyncio.CancelledError:
                    cancelled.set()
                    raise
                return PreflightOutput(status=PreflightStatus.READY)

        gate = build_preflight_gate_activity(
            _SlowProbe(), app_name="myapp", mode=PreflightGateMode.SOFT
        )
        caller = asyncio.ensure_future(gate(PreflightGateInput()))
        await asyncio.wait_for(started.wait(), timeout=5)
        caller.cancel()
        with pytest.raises(asyncio.CancelledError):
            await caller
        await asyncio.wait_for(cancelled.wait(), timeout=5)
