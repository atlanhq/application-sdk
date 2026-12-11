"""The gate's outcome row records what the gate did with the run (FND-4104).

A NOT_READY verdict reads the same whether the gate stopped the run or let it go
on (soft mode, or a hard gate on a category it does not block on). Every row the
worker gate decides on therefore carries ``gate_decision`` and
``gate_decision_reason``, taken from the same
:func:`~application_sdk.preflight.policy.gate_action` answer the gate enforced.
``skipped`` rows, where no gate ran, and the interactive ``/check`` and SDR
rows, which decide nothing, carry neither.
"""

from __future__ import annotations

from datetime import UTC, datetime
from unittest import mock

import pytest
from temporalio.exceptions import TimeoutType

from application_sdk.app.base import _run_preflight_gate
from application_sdk.errors.categories import FailureCategory
from application_sdk.errors.leaves import AppTimeoutError, AuthError
from application_sdk.execution._temporal.preflight_gate import (
    GATE_DECISION_ROW_KEYS,
    GATE_OUTCOME_ROW_KEYS,
    PreflightClassification,
    PreflightGateInput,
    gate_outcome_row,
)
from application_sdk.execution.errors import ApplicationError
from application_sdk.handler._preflight_outcome import (
    PreflightRowOutcome,
    PreflightSurface,
    emit_preflight_check_outcome,
)
from application_sdk.handler.contracts import (
    PreflightCheck,
    PreflightGateMode,
    PreflightOutput,
    PreflightStatus,
)
from application_sdk.observability.logger_adaptor import (
    _KNOWN_EXTRA_KEYS,
    GATE_DECISION_KEY,
    GATE_DECISION_REASON_KEY,
)
from application_sdk.preflight.policy import (
    Attempt,
    GateActionKind,
    GateDecision,
    GateReason,
    GateVerdict,
    Posture,
    VerdictKind,
    gate_action,
)
from tests.unit.app.test_preflight_gate import (
    _exec,
    _killed_attempt_after_marker,
    _patched,
    _real_activity_error,
    _ResolvableInput,
    _temporal_timeout,
)
from tests.unit.execution._preflight_gate_activity_support import (
    _outcome_event,
    _verdict_gate,
)


def _not_ready(category_error: Exception) -> PreflightOutput:
    return PreflightOutput(
        status=PreflightStatus.NOT_READY,
        checks=[PreflightCheck(name="conn", passed=False, error=category_error)],
    )


class TestTheVocabulary:
    def test_the_wire_strings_are_pinned(self) -> None:
        # Dashboards filter on these; renaming one is a breaking change.
        assert {d.value for d in GateDecision} == {"blocked", "proceeded", "deferred"}

    @pytest.mark.parametrize(
        ("kind", "decision"),
        [
            (GateActionKind.BLOCK, GateDecision.BLOCKED),
            (GateActionKind.PROCEED, GateDecision.PROCEEDED),
            (GateActionKind.DEFER, GateDecision.DEFERRED),
        ],
    )
    def test_every_action_has_a_decision(
        self, kind: GateActionKind, decision: GateDecision
    ) -> None:
        from application_sdk.preflight.policy import GateAction

        assert GateAction(kind, GateReason.READY).decision is decision

    def test_both_keys_survive_the_log_allowlist(self) -> None:
        # A key outside _KNOWN_EXTRA_KEYS is dropped before export.
        assert set(GATE_DECISION_ROW_KEYS) <= _KNOWN_EXTRA_KEYS

    def test_the_decision_keys_are_not_on_every_row(self) -> None:
        # A skipped row decided nothing, so the keys are conditional.
        assert not set(GATE_DECISION_ROW_KEYS) & set(GATE_OUTCOME_ROW_KEYS)


def _row(decision):  # type: ignore[no-untyped-def]
    return gate_outcome_row(
        app_name="myapp",
        entrypoint="crawl",
        outcome=PreflightRowOutcome.WOULD_BLOCK,
        reason="AUTH",
        checks=[],
        mode=PreflightGateMode.SOFT,
        classification=PreflightClassification.VERDICT,
        duration_ms=1.0,
        budget_seconds=150,
        attempt=1,
        decision=decision,
    )


class TestTheRowBuilder:
    def test_stamps_the_decision_and_the_row_of_the_table_behind_it(self) -> None:
        row = _row(
            gate_action(
                GateVerdict(VerdictKind.NOT_READY, FailureCategory.AUTH),
                Posture(gate_mode=PreflightGateMode.SOFT),
                Attempt(final=True),
            )
        )
        assert row[GATE_DECISION_KEY] == "proceeded"
        assert row[GATE_DECISION_REASON_KEY] == "soft_posture"

    def test_no_decision_means_no_keys(self) -> None:
        row = _row(None)
        assert not set(GATE_DECISION_ROW_KEYS) & row.keys()


class TestTheActivityRow:
    """Every activity-side row records the decision the gate enforced."""

    async def test_ready_proceeds(self, capture_preflight_outcomes) -> None:
        out = PreflightOutput(status=PreflightStatus.READY, checks=[])
        await _verdict_gate(out)(PreflightGateInput())
        ev = _outcome_event(capture_preflight_outcomes)
        assert ev[GATE_DECISION_KEY] == "proceeded"
        assert ev[GATE_DECISION_REASON_KEY] == "ready"

    async def test_soft_not_ready_proceeds_on_the_soft_posture(
        self, capture_preflight_outcomes
    ) -> None:
        out = _not_ready(AuthError(message="bad password"))
        result = await _verdict_gate(out, mode=PreflightGateMode.SOFT)(
            PreflightGateInput()
        )
        # The verdict the run carries is still the handler's NOT_READY; the row
        # says the run went on anyway.
        assert result.status is PreflightStatus.NOT_READY
        ev = _outcome_event(capture_preflight_outcomes)
        assert ev["outcome"] == "would_block"
        assert ev[GATE_DECISION_KEY] == "proceeded"
        assert ev[GATE_DECISION_REASON_KEY] == "soft_posture"

    async def test_hard_not_ready_on_a_blocking_category_blocks(
        self, capture_preflight_outcomes
    ) -> None:
        out = _not_ready(AuthError(message="bad password"))
        with pytest.raises(ApplicationError):
            await _verdict_gate(out)(PreflightGateInput())
        ev = _outcome_event(capture_preflight_outcomes)
        assert ev["outcome"] == "blocked"
        assert ev[GATE_DECISION_KEY] == "blocked"
        assert ev[GATE_DECISION_REASON_KEY] == "blocking_category"

    async def test_hard_not_ready_on_a_non_blocking_category_proceeds(
        self, capture_preflight_outcomes
    ) -> None:
        # The case the issue names: hard mode, NOT_READY, and the run still
        # went on. Without the decision a reader cannot tell this from a block
        # without knowing the category policy.
        out = _not_ready(AppTimeoutError(message="slow"))
        result = await _verdict_gate(out)(PreflightGateInput())
        assert result.status is PreflightStatus.NOT_READY
        ev = _outcome_event(capture_preflight_outcomes)
        assert ev["outcome"] == "would_block"
        assert ev[GATE_DECISION_KEY] == "proceeded"
        assert ev[GATE_DECISION_REASON_KEY] == "non_blocking_category"

    async def test_an_unidentifiable_connection_blocks_in_soft_mode(
        self, capture_preflight_outcomes
    ) -> None:
        out = PreflightOutput(status=PreflightStatus.READY, checks=[])
        # A qualified name that is present but malformed blocks like a
        # missing one (CONNECT-1738), before the handler runs.
        gate_input = PreflightGateInput(
            extraction_snapshot={"connection_qualified_name": "not-a-qualified-name"}
        )
        with pytest.raises(ApplicationError):
            await _verdict_gate(out, mode=PreflightGateMode.SOFT)(gate_input)
        ev = _outcome_event(capture_preflight_outcomes)
        assert ev["outcome"] == "blocked"
        assert ev[GATE_DECISION_KEY] == "blocked"
        assert ev[GATE_DECISION_REASON_KEY] == "unidentifiable_connection"


@pytest.fixture
def safe_log():
    with mock.patch("application_sdk.app.base._safe_log") as m:
        yield m


@pytest.fixture
def _workflow_now():
    with mock.patch(
        "application_sdk.app.base.workflow.now",
        return_value=datetime(2026, 1, 1, tzinfo=UTC),
    ):
        yield


def _frame_rows(safe_log) -> list[dict]:  # type: ignore[no-untyped-def]
    return [c.kwargs for c in safe_log.call_args_list if "outcome" in c.kwargs]


@pytest.mark.usefixtures("_workflow_now")
class TestTheWorkflowFrameRow:
    """The rows the workflow frame emits record its decision too."""

    async def test_skipped_decides_nothing(self, safe_log) -> None:
        exec_mock, exec_patch = _exec()
        with _patched(False), exec_patch:
            await _run_preflight_gate(_ResolvableInput(), "myapp", "crawl")
        (row,) = _frame_rows(safe_log)
        assert row["outcome"] == "skipped"
        assert not set(GATE_DECISION_ROW_KEYS) & row.keys()

    async def test_the_gates_own_plumbing_proceeds_as_gate_broken(
        self, safe_log
    ) -> None:
        from temporalio.exceptions import ApplicationError as TemporalApplicationError

        _, exec_patch = _exec(side_effect=TemporalApplicationError("store down"))
        with _patched(True), exec_patch:
            await _run_preflight_gate(
                _ResolvableInput(), "myapp", "crawl", gate_mode="hard"
            )
        (row,) = _frame_rows(safe_log)
        assert row["outcome"] == "no_verdict"
        assert row[GATE_DECISION_KEY] == "proceeded"
        assert row[GATE_DECISION_REASON_KEY] == "gate_broken"

    async def test_evidence_from_an_earlier_attempt_blocks_a_hard_gate(
        self, safe_log
    ) -> None:
        _, exec_patch = _exec(side_effect=_killed_attempt_after_marker())
        with _patched(True), exec_patch:
            with pytest.raises(ApplicationError):
                await _run_preflight_gate(
                    _ResolvableInput(), "mssql", "crawler", gate_mode="hard"
                )
        (row,) = _frame_rows(safe_log)
        assert row["outcome"] == "blocked"
        assert row[GATE_DECISION_KEY] == "blocked"
        assert row[GATE_DECISION_REASON_KEY] == "blocking_category"

    async def test_a_lost_frame_proceeds_a_hard_gate(self, safe_log) -> None:
        killed = _real_activity_error(_temporal_timeout(TimeoutType.HEARTBEAT))
        _, exec_patch = _exec(side_effect=killed)
        with _patched(True), exec_patch:
            await _run_preflight_gate(
                _ResolvableInput(), "mssql", "crawler", gate_mode="hard"
            )
        (row,) = _frame_rows(safe_log)
        assert row["outcome"] == "would_block"
        assert row[GATE_DECISION_KEY] == "proceeded"
        assert row[GATE_DECISION_REASON_KEY] == "non_blocking_category"


class TestTheInteractiveRow:
    """``/check`` and SDR return a verdict and decide nothing."""

    @pytest.mark.parametrize("surface", list(PreflightSurface))
    def test_carries_no_decision(self, surface: PreflightSurface) -> None:
        log = mock.MagicMock()
        emit_preflight_check_outcome(
            log, "myapp", _not_ready(AuthError(message="x")), surface=surface
        )
        (call,) = log.error.call_args_list or log.info.call_args_list
        assert not set(GATE_DECISION_ROW_KEYS) & call.kwargs.keys()
