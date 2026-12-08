"""The gate's category policy as data (FND-4100).

:mod:`application_sdk.preflight.policy` is the one written form of which
categories a hard gate blocks on. These tests pin the sets' relationships, show
that :func:`~application_sdk.preflight.policy.describe` says what the gate's own
decision functions do, and keep the module importable without worker code.
"""

from __future__ import annotations

import pytest

from application_sdk.errors.categories import FailureCategory
from application_sdk.errors.wire import FailureDetails
from application_sdk.execution._temporal import preflight_gate
from application_sdk.handler import _preflight_outcome, _warmup
from application_sdk.handler.contracts import (
    PreflightGateMode,
    WarmupObservation,
    WarmupState,
)
from application_sdk.preflight import policy
from application_sdk.preflight.policy import GateBehaviour, WarmupBehaviour
from tests.unit._doubles import loaded_after_importing


class TestSets:
    def test_retried_categories_are_blocking(self) -> None:
        assert policy.RETRIED <= policy.BLOCKING

    def test_deterministic_blocking_is_blocking_minus_retried(self) -> None:
        assert policy.DETERMINISTIC_BLOCKING == policy.BLOCKING - policy.RETRIED

    def test_never_blocking_is_disjoint_from_blocking(self) -> None:
        assert not policy.NEVER_BLOCKING & policy.BLOCKING

    def test_deprecated_fail_open_never_blocks(self) -> None:
        """The deprecated raise idiom still never blocks after its removal."""
        assert policy.DEPRECATED_FAIL_OPEN <= policy.NEVER_BLOCKING

    def test_warmup_terminal_categories_block_at_once(self) -> None:
        """A raise that ends the warmup wait is then enforced by category, and
        each such category blocks a hard gate on any attempt."""
        assert policy.WARMUP_TERMINAL <= policy.DETERMINISTIC_BLOCKING


class TestOldNamesAreThePolicy:
    """The names callers import from the gate and the handler are the policy's
    own objects, not copies that could drift."""

    @pytest.mark.parametrize(
        ("old", "new"),
        [
            (_preflight_outcome.GATE_BLOCKING_CATEGORIES, policy.BLOCKING),
            (_preflight_outcome.GATE_RETRIED_CATEGORIES, policy.RETRIED),
            (preflight_gate.GATE_BLOCKING_CATEGORIES, policy.BLOCKING),
            (preflight_gate.GATE_RETRIED_CATEGORIES, policy.RETRIED),
            (preflight_gate.GATE_NEVER_BLOCKING_CATEGORIES, policy.NEVER_BLOCKING),
            (
                preflight_gate.DEPRECATED_FAIL_OPEN_CATEGORIES,
                policy.DEPRECATED_FAIL_OPEN,
            ),
            (_warmup.WARMUP_TERMINAL_CATEGORIES, policy.WARMUP_TERMINAL),
            (preflight_gate.WARMUP_TERMINAL_CATEGORIES, policy.WARMUP_TERMINAL),
        ],
    )
    def test_reexport_is_the_same_object(
        self, old: frozenset[FailureCategory], new: frozenset[FailureCategory]
    ) -> None:
        assert old is new

    def test_removal_version_is_the_policy_one(self) -> None:
        assert (
            preflight_gate.DEPRECATED_FAIL_OPEN_REMOVED_IN
            == policy.DEPRECATED_FAIL_OPEN_REMOVED_IN
        )


class TestDescribe:
    def test_covers_every_category_in_declaration_order(self) -> None:
        assert list(policy.describe()) == list(FailureCategory)

    def test_is_read_only(self) -> None:
        described = policy.describe()
        with pytest.raises(TypeError):
            described[FailureCategory.AUTH] = described[FailureCategory.TIMEOUT]  # type: ignore[index]

    @pytest.mark.parametrize("category", list(FailureCategory), ids=lambda c: c.value)
    def test_soft_matches_the_gate(self, category: FailureCategory) -> None:
        row = policy.describe()[category]
        assert not preflight_gate.gate_blocks(PreflightGateMode.SOFT, category)
        assert row.soft is GateBehaviour.PROCEED

    @pytest.mark.parametrize("final_attempt", [False, True], ids=["earlier", "final"])
    @pytest.mark.parametrize("category", list(FailureCategory), ids=lambda c: c.value)
    def test_hard_matches_the_gate(
        self,
        category: FailureCategory,
        final_attempt: bool,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Each hard-mode cell is what ``gate_blocks`` and ``_defers_to_retry``
        decide for that category on that attempt."""
        monkeypatch.setattr(
            preflight_gate, "_is_final_attempt", lambda attempts: final_attempt
        )
        mode = PreflightGateMode.HARD
        if preflight_gate._defers_to_retry(mode, category, attempts=2):
            expected = GateBehaviour.RETRY
        elif preflight_gate.gate_blocks(mode, category):
            expected = GateBehaviour.BLOCK
        else:
            expected = GateBehaviour.PROCEED
        row = policy.describe()[category]
        cell = row.hard_final_attempt if final_attempt else row.hard_earlier_attempt
        assert cell is expected

    @pytest.mark.parametrize("category", list(FailureCategory), ids=lambda c: c.value)
    def test_never_blocking_never_blocks(self, category: FailureCategory) -> None:
        row = policy.describe()[category]
        if category in policy.NEVER_BLOCKING:
            assert row.hard_earlier_attempt is GateBehaviour.PROCEED
            assert row.hard_final_attempt is GateBehaviour.PROCEED

    @pytest.mark.parametrize("category", list(FailureCategory), ids=lambda c: c.value)
    def test_warmup_matches_the_wait(self, category: FailureCategory) -> None:
        """The warmup cell is what the gate's poll of a raising probe decides."""
        poll = preflight_gate.WarmupPoll(
            observation=WarmupObservation(state=WarmupState.WARMING),
            error=FailureDetails(
                category=category, code="PROBE", retryable=True, message="probe"
            ),
        )
        terminal = poll.is_terminal
        row = policy.describe()[category]
        assert row.warmup_raise is (
            WarmupBehaviour.END_WAIT if terminal else WarmupBehaviour.KEEP_POLLING
        )

    @pytest.mark.parametrize("category", list(FailureCategory), ids=lambda c: c.value)
    def test_deprecated_fail_open_flag(self, category: FailureCategory) -> None:
        assert policy.describe()[category].deprecated_fail_open is (
            category in preflight_gate.DEPRECATED_FAIL_OPEN_CATEGORIES
        )


#: What the api distribution may not load: the policy must stay importable on
#: the shared host, which has no Temporal, storage or worker.
_FORBIDDEN_PREFIXES = (
    "temporalio",
    "application_sdk.execution",
    "application_sdk.storage",
    "application_sdk.worker",
    "obstore",
)


def test_policy_imports_no_temporal_storage_or_worker_code() -> None:
    loaded = loaded_after_importing("application_sdk.preflight.policy")
    offenders = sorted(
        name
        for name in loaded
        if any(name == p or name.startswith(p + ".") for p in _FORBIDDEN_PREFIXES)
    )
    assert not offenders, offenders
