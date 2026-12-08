"""The gate's run decision as one pure function (FND-4101).

:func:`~application_sdk.preflight.policy.gate_action` is pinned row by row,
and its category rows against the formulas the gate shipped before it existed,
so moving the decision into the policy changed no run's outcome.
"""

from __future__ import annotations

import pytest

from application_sdk.errors.categories import FailureCategory
from application_sdk.execution._temporal import preflight_gate
from application_sdk.handler import _preflight_outcome
from application_sdk.handler.contracts import PreflightGateMode
from application_sdk.preflight import policy
from application_sdk.preflight.policy import (
    Attempt,
    GateAction,
    GateActionKind,
    GateReason,
    GateVerdict,
    Posture,
    VerdictKind,
    gate_action,
)

SOFT = PreflightGateMode.SOFT
HARD = PreflightGateMode.HARD
MODES = [SOFT, HARD]
CATEGORIES = list(FailureCategory)
FINAL = [True, False]


def _action(
    kind: VerdictKind,
    category: FailureCategory | None = None,
    *,
    gate_mode: PreflightGateMode = SOFT,
    warmup_mode: PreflightGateMode = SOFT,
    final: bool = True,
) -> GateAction:
    return gate_action(
        GateVerdict(kind, category),
        Posture(gate_mode=gate_mode, warmup_mode=warmup_mode),
        Attempt(final=final),
    )


class TestCategoryRowsMatchTheShippedGate:
    """NOT_READY is decided exactly as ``gate_blocks`` and ``_defers_to_retry``
    decided it before they delegated to :func:`gate_action`."""

    @pytest.mark.parametrize("final", FINAL, ids=["final", "earlier"])
    @pytest.mark.parametrize("mode", MODES, ids=lambda m: m.value)
    @pytest.mark.parametrize("category", CATEGORIES, ids=lambda c: c.value)
    def test_not_ready(
        self, category: FailureCategory, mode: PreflightGateMode, final: bool
    ) -> None:
        # The pre-FND-4101 formulas, verbatim.
        defers = mode.enforces and category in policy.RETRIED and not final
        blocks = mode.enforces and category in policy.BLOCKING
        expected = (
            GateActionKind.DEFER
            if defers
            else GateActionKind.BLOCK
            if blocks
            else GateActionKind.PROCEED
        )
        got = _action(VerdictKind.NOT_READY, category, gate_mode=mode, final=final)
        assert got.action is expected

    @pytest.mark.parametrize("final", FINAL, ids=["final", "earlier"])
    @pytest.mark.parametrize("mode", MODES, ids=lambda m: m.value)
    @pytest.mark.parametrize("category", CATEGORIES, ids=lambda c: c.value)
    def test_gate_helpers_are_gate_action(
        self,
        category: FailureCategory,
        mode: PreflightGateMode,
        final: bool,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The gate's helpers answer what :func:`gate_action` answers."""
        monkeypatch.setattr(preflight_gate, "_is_final_attempt", lambda _: final)
        got = _action(VerdictKind.NOT_READY, category, gate_mode=mode, final=final)
        assert preflight_gate._defers_to_retry(mode, category, 2) is (
            got.action is GateActionKind.DEFER
        )
        storage = _action(
            VerdictKind.STORAGE_FAILED, category, gate_mode=mode, final=final
        )
        assert preflight_gate._storage_defers_to_retry(mode, category, 2) is (
            storage.action is GateActionKind.DEFER
        )
        final_answer = _action(VerdictKind.NOT_READY, category, gate_mode=mode)
        assert preflight_gate.gate_blocks(mode, category) is (
            final_answer.action is GateActionKind.BLOCK
        )


class TestReasons:
    @pytest.mark.parametrize("category", CATEGORIES, ids=lambda c: c.value)
    def test_soft_never_blocks_a_verdict(self, category: FailureCategory) -> None:
        for final in FINAL:
            assert _action(VerdictKind.NOT_READY, category, final=final) == GateAction(
                GateActionKind.PROCEED, GateReason.SOFT_POSTURE
            )

    @pytest.mark.parametrize(
        "category", sorted(policy.DETERMINISTIC_BLOCKING, key=lambda c: c.value)
    )
    def test_hard_blocks_deterministic_on_any_attempt(
        self, category: FailureCategory
    ) -> None:
        for final in FINAL:
            assert _action(
                VerdictKind.NOT_READY, category, gate_mode=HARD, final=final
            ) == GateAction(GateActionKind.BLOCK, GateReason.BLOCKING_CATEGORY)

    @pytest.mark.parametrize("category", sorted(policy.RETRIED, key=lambda c: c.value))
    def test_hard_retries_then_blocks_retried(self, category: FailureCategory) -> None:
        assert _action(
            VerdictKind.NOT_READY, category, gate_mode=HARD, final=False
        ) == GateAction(GateActionKind.DEFER, GateReason.RETRIED_CATEGORY)
        assert _action(
            VerdictKind.NOT_READY, category, gate_mode=HARD, final=True
        ) == GateAction(GateActionKind.BLOCK, GateReason.BLOCKING_CATEGORY)

    @pytest.mark.parametrize(
        "category",
        [c for c in CATEGORIES if c not in policy.BLOCKING],
        ids=lambda c: c.value,
    )
    def test_hard_reports_non_blocking(self, category: FailureCategory) -> None:
        for final in FINAL:
            assert _action(
                VerdictKind.NOT_READY, category, gate_mode=HARD, final=final
            ) == GateAction(GateActionKind.PROCEED, GateReason.NON_BLOCKING_CATEGORY)

    @pytest.mark.parametrize("final", FINAL, ids=["final", "earlier"])
    @pytest.mark.parametrize("warmup_mode", MODES, ids=lambda m: m.value)
    @pytest.mark.parametrize("mode", MODES, ids=lambda m: m.value)
    def test_ready_proceeds(
        self, mode: PreflightGateMode, warmup_mode: PreflightGateMode, final: bool
    ) -> None:
        assert _action(
            VerdictKind.READY, gate_mode=mode, warmup_mode=warmup_mode, final=final
        ) == GateAction(GateActionKind.PROCEED, GateReason.READY)


class TestRowsThatBypassTheCategory:
    """The decisions that never went through ``gate_blocks``: each is one row,
    whatever the gate posture, the attempt and any category passed along."""

    @pytest.mark.parametrize(
        ("kind", "expected"),
        [
            (
                VerdictKind.UNIDENTIFIABLE_CONNECTION,
                GateAction(GateActionKind.BLOCK, GateReason.UNIDENTIFIABLE_CONNECTION),
            ),
            (
                VerdictKind.DUPLICATE_WORKFLOW,
                GateAction(GateActionKind.BLOCK, GateReason.DUPLICATE_WORKFLOW),
            ),
            (
                VerdictKind.GATE_BROKEN,
                GateAction(GateActionKind.PROCEED, GateReason.GATE_BROKEN),
            ),
            (
                VerdictKind.DEPRECATED_FAIL_OPEN,
                GateAction(GateActionKind.PROCEED, GateReason.DEPRECATED_FAIL_OPEN),
            ),
        ],
        ids=lambda v: v.value if isinstance(v, VerdictKind) else "",
    )
    @pytest.mark.parametrize("final", FINAL, ids=["final", "earlier"])
    @pytest.mark.parametrize("warmup_mode", MODES, ids=lambda m: f"warmup-{m.value}")
    @pytest.mark.parametrize("mode", MODES, ids=lambda m: f"gate-{m.value}")
    def test_fixed_rows(
        self,
        mode: PreflightGateMode,
        warmup_mode: PreflightGateMode,
        final: bool,
        kind: VerdictKind,
        expected: GateAction,
    ) -> None:
        # A blocking category alongside proves the category is not read.
        for category in (None, FailureCategory.AUTH, FailureCategory.TIMEOUT):
            assert (
                _action(
                    kind,
                    category,
                    gate_mode=mode,
                    warmup_mode=warmup_mode,
                    final=final,
                )
                == expected
            )

    @pytest.mark.parametrize(
        "kind", [VerdictKind.WARMUP_UNAVAILABLE, VerdictKind.WARMUP_EXHAUSTED]
    )
    @pytest.mark.parametrize("mode", MODES, ids=lambda m: f"gate-{m.value}")
    def test_warmup_posture_alone_decides(
        self, kind: VerdictKind, mode: PreflightGateMode
    ) -> None:
        """Both read as SOURCE_UNAVAILABLE, which a hard gate would block on;
        the warmup posture decides instead, whatever the gate posture."""
        assert _action(
            kind, FailureCategory.SOURCE_UNAVAILABLE, gate_mode=mode, warmup_mode=HARD
        ) == GateAction(GateActionKind.BLOCK, GateReason.WARMUP_POSTURE)
        assert _action(
            kind, FailureCategory.SOURCE_UNAVAILABLE, gate_mode=mode, warmup_mode=SOFT
        ) == GateAction(GateActionKind.PROCEED, GateReason.WARMUP_POSTURE)

    @pytest.mark.parametrize("mode", MODES, ids=lambda m: m.value)
    @pytest.mark.parametrize("category", CATEGORIES, ids=lambda c: c.value)
    def test_storage_defers_before_the_final_attempt(
        self, category: FailureCategory, mode: PreflightGateMode
    ) -> None:
        """In either posture, including soft, which never defers a verdict."""
        assert _action(
            VerdictKind.STORAGE_FAILED, category, gate_mode=mode, final=False
        ) == GateAction(GateActionKind.DEFER, GateReason.STORAGE_RETRY)

    @pytest.mark.parametrize("mode", MODES, ids=lambda m: m.value)
    @pytest.mark.parametrize("category", CATEGORIES, ids=lambda c: c.value)
    def test_storage_follows_its_category_on_the_final_attempt(
        self, category: FailureCategory, mode: PreflightGateMode
    ) -> None:
        assert _action(VerdictKind.STORAGE_FAILED, category, gate_mode=mode) == _action(
            VerdictKind.NOT_READY, category, gate_mode=mode
        )

    def test_in_cluster_storage_failure_never_blocks(self) -> None:
        """In-cluster stores map to DEPENDENCY_UNAVAILABLE: Atlan-side, so even
        a hard gate's final attempt proceeds."""
        assert (
            _action(
                VerdictKind.STORAGE_FAILED,
                FailureCategory.DEPENDENCY_UNAVAILABLE,
                gate_mode=HARD,
            ).action
            is GateActionKind.PROCEED
        )


class TestVerdict:
    @pytest.mark.parametrize(
        "kind", [VerdictKind.NOT_READY, VerdictKind.STORAGE_FAILED]
    )
    def test_categorised_kinds_need_a_category(self, kind: VerdictKind) -> None:
        with pytest.raises(ValueError, match="needs its category"):
            GateVerdict(kind)

    def test_defaults_are_the_soft_posture_and_the_final_attempt(self) -> None:
        assert Posture() == Posture(gate_mode=SOFT, warmup_mode=SOFT)
        assert Attempt() == Attempt(final=True)

    def test_every_reason_is_reachable(self) -> None:
        reached = {
            _action(
                kind,
                category,
                gate_mode=mode,
                warmup_mode=warmup_mode,
                final=final,
            ).reason
            for kind in VerdictKind
            for category in CATEGORIES
            for mode in MODES
            for warmup_mode in MODES
            for final in FINAL
        }
        assert reached == set(GateReason)


def test_primary_failure_ranks_by_the_policy() -> None:
    assert _preflight_outcome._PRIMARY_CHECK_RANKS is policy.ATTRIBUTION_RANKS
    assert policy.ATTRIBUTION_RANKS == (
        policy.DETERMINISTIC_BLOCKING,
        policy.RETRIED,
        frozenset(FailureCategory),
    )
