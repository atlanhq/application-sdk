"""One category, one policy, whichever frame decides (FND-4102).

The gate activity decides a verdict it holds; the workflow frame decides from
the evidence a dead attempt left in the failure chain. Both now build a
``GateVerdict``, a ``Posture`` and an ``Attempt`` and call
:func:`~application_sdk.preflight.policy.gate_action`, so for every category
and posture the two must record, and enforce, the same decision. One category
per policy class is enough: the frames pass the category through, and the
policy for every category is the table's to pin.

The frame's evidence here is built by the activity's own marker builder, so
the two frames read one payload, exactly as they do in production.
"""

from __future__ import annotations

from datetime import UTC, datetime
from unittest import mock

import pytest
from temporalio.exceptions import TimeoutType

from application_sdk.app.base import _run_preflight_gate
from application_sdk.errors.categories import FailureCategory
from application_sdk.errors.leaves import AuthError
from application_sdk.errors.wire import FailureDetails
from application_sdk.execution._temporal import preflight_gate
from application_sdk.execution._temporal.preflight_gate import PreflightGateInput
from application_sdk.execution.errors import ApplicationError
from application_sdk.handler.contracts import (
    PreflightCheck,
    PreflightGateMode,
    PreflightOutput,
    PreflightStatus,
)
from application_sdk.observability.logger_adaptor import (
    GATE_DECISION_KEY,
    GATE_DECISION_REASON_KEY,
)
from application_sdk.preflight import policy
from tests.unit.app.test_preflight_gate import (
    _exec,
    _patched,
    _real_activity_error,
    _ResolvableInput,
    _temporal_timeout,
)
from tests.unit.execution._preflight_gate_activity_support import (
    _outcome_event,
    _verdict_gate,
)

#: One category per policy class: deterministic, retried, proceeds. Which
#: category falls in which class is pinned by the table in
#: ``tests/unit/preflight/test_gate_action.py``; these tests prove only that the
#: two frames hand ``gate_action()`` the same question.
CATEGORIES = [
    FailureCategory.AUTH,
    FailureCategory.SOURCE_UNAVAILABLE,
    FailureCategory.TIMEOUT,
]
MODES = list(PreflightGateMode)


def _details(category: FailureCategory) -> FailureDetails:
    return (
        AuthError(message="the source said no")
        .to_failure_details()
        .model_copy(update={"category": category})
    )


def _not_ready(category: FailureCategory) -> PreflightOutput:
    return PreflightOutput(
        status=PreflightStatus.NOT_READY,
        checks=[PreflightCheck(name="conn", passed=False, error=_details(category))],
    )


async def _activity_decision(
    category: FailureCategory, mode: PreflightGateMode, capture
) -> tuple[str, str, bool]:
    """The activity's final-attempt decision on a NOT_READY verdict."""
    blocked = False
    try:
        await _verdict_gate(_not_ready(category), mode=mode)(PreflightGateInput())
    except ApplicationError:
        blocked = True
    row = _outcome_event(capture)
    assert row is not None
    return row[GATE_DECISION_KEY], row[GATE_DECISION_REASON_KEY], blocked


async def _frame_decision(
    category: FailureCategory, mode: PreflightGateMode
) -> tuple[str, str, bool]:
    """The frame's decision on a killed attempt whose predecessor left the same
    verdict as evidence."""
    marker = preflight_gate._build_no_verdict_error(_not_ready(category), "myapp", 1)
    timeout = _temporal_timeout(TimeoutType.START_TO_CLOSE)
    timeout.__cause__ = marker
    _, exec_patch = _exec(side_effect=_real_activity_error(timeout))
    blocked = False
    with (
        mock.patch("application_sdk.app.base._safe_log") as safe_log,
        mock.patch(
            "application_sdk.app.base.workflow.now",
            return_value=datetime(2026, 1, 1, tzinfo=UTC),
        ),
        _patched(True),
        exec_patch,
    ):
        try:
            await _run_preflight_gate(
                _ResolvableInput(), "myapp", "crawl", gate_mode=mode.value
            )
        except ApplicationError:
            blocked = True
    (row,) = [c.kwargs for c in safe_log.call_args_list if "outcome" in c.kwargs]
    return row[GATE_DECISION_KEY], row[GATE_DECISION_REASON_KEY], blocked


@pytest.mark.parametrize("mode", MODES, ids=lambda m: m.value)
@pytest.mark.parametrize("category", CATEGORIES, ids=lambda c: c.value)
async def test_the_activity_and_the_frame_decide_a_category_alike(
    category: FailureCategory, mode: PreflightGateMode, capture_preflight_outcomes
) -> None:
    activity = await _activity_decision(category, mode, capture_preflight_outcomes)
    frame = await _frame_decision(category, mode)
    assert activity == frame
    # And both are the policy's final-attempt answer, not a local rule.
    expected = policy.gate_action(
        policy.GateVerdict(policy.VerdictKind.NOT_READY, category),
        policy.Posture(gate_mode=mode),
        policy.Attempt(final=True),
    )
    assert activity == (
        expected.decision.value,
        expected.reason.value,
        expected.action is policy.GateActionKind.BLOCK,
    )


class TestTheActivityAsksOnce:
    """One verdict, one ``gate_action()`` call: the deferral and the row's
    decision cannot come from two different questions.

    Runs every category, not one per class: it is the guard against a
    category-specific branch in the activity ahead of ``gate_action()``, which
    the table cannot see. The expectation is ``gate_action()``'s own answer, so
    a policy change fails only the table, never this test.
    """

    @pytest.mark.parametrize("final", [True, False], ids=["final", "earlier"])
    @pytest.mark.parametrize("mode", MODES, ids=lambda m: m.value)
    @pytest.mark.parametrize("category", list(FailureCategory), ids=lambda c: c.value)
    async def test_a_not_ready_verdict(
        self,
        category: FailureCategory,
        mode: PreflightGateMode,
        final: bool,
        capture_preflight_outcomes,
    ) -> None:
        calls: list[tuple[policy.GateVerdict, policy.Posture, policy.Attempt]] = []
        real = policy.gate_action

        def spy(verdict, posture, attempt):  # type: ignore[no-untyped-def]
            calls.append((verdict, posture, attempt))
            return real(verdict, posture, attempt)

        with (
            mock.patch.object(preflight_gate._policy, "gate_action", side_effect=spy),
            mock.patch.object(preflight_gate, "_is_final_attempt", return_value=final),
        ):
            raised: str | None = None
            try:
                await _verdict_gate(_not_ready(category), mode=mode)(
                    PreflightGateInput()
                )
            except ApplicationError as exc:
                raised = exc.type
        ((verdict, posture, attempt),) = calls
        assert verdict == policy.GateVerdict(policy.VerdictKind.NOT_READY, category)
        assert posture.gate_mode is mode
        assert attempt == policy.Attempt(final=final)
        action = real(verdict, posture, attempt)
        # The activity enforces the answer it got: a block fails the run, a
        # deferral raises the retry marker, a proceed raises nothing.
        assert (
            raised
            == {
                policy.GateActionKind.BLOCK: preflight_gate.PREFLIGHT_FAILED_ERROR_TYPE,
                policy.GateActionKind.DEFER: preflight_gate.PREFLIGHT_NO_VERDICT_ERROR_TYPE,
                policy.GateActionKind.PROCEED: None,
            }[action.action]
        )
        row = _outcome_event(capture_preflight_outcomes)
        if action.action is policy.GateActionKind.DEFER:
            # A deferring attempt raises the retry marker and emits no row.
            assert row is None
        else:
            assert row is not None
            assert row[GATE_DECISION_REASON_KEY] == action.reason.value
