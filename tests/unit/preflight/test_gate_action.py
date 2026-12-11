"""The gate's run decision, as a table (FND-4101, FND-4103).

:func:`~application_sdk.preflight.policy.gate_action` is pinned by
:data:`TABLE`: one row per policy case, written out literally, never computed
from the policy's own sets. A test that derives its expectation from
``policy.BLOCKING`` passes whatever ``BLOCKING`` holds; this one fails when a
category moves, which :class:`TestTheTableCatchesAPolicyChange` proves by
moving each one.

The activity and the workflow frame both decide through ``gate_action()``
(FND-4102), so this table is where a policy case is proven. The frame tests
prove only the glue: which verdict, posture and attempt reach it, and that the
answer is enforced.
"""

from __future__ import annotations

import itertools
from collections.abc import Iterator
from contextlib import AbstractContextManager
from dataclasses import dataclass
from typing import Final, Literal
from unittest import mock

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

F = FailureCategory
K = VerdictKind
SOFT = PreflightGateMode.SOFT
HARD = PreflightGateMode.HARD
MODES: Final = (SOFT, HARD)

PolicyClass = Literal["deterministic", "retried", "proceeds"]
DETERMINISTIC: Final[PolicyClass] = "deterministic"
RETRIED: Final[PolicyClass] = "retried"
PROCEEDS: Final[PolicyClass] = "proceeds"
CLASSES: Final[tuple[PolicyClass, ...]] = (DETERMINISTIC, RETRIED, PROCEEDS)

#: The category policy, written out. A hard gate blocks a deterministic
#: category on any attempt, a retried one on the final attempt only, and never
#: blocks the rest. Every :class:`FailureCategory` member must appear, so a new
#: category fails :func:`test_every_category_is_classified` until someone
#: decides where it goes.
CLASS_OF: Final[dict[FailureCategory, PolicyClass]] = {
    F.AUTH: DETERMINISTIC,
    F.PERMISSION: DETERMINISTIC,
    F.INVALID_INPUT: DETERMINISTIC,
    F.PRECONDITION: DETERMINISTIC,
    F.NOT_FOUND: DETERMINISTIC,
    F.SOURCE_UNAVAILABLE: RETRIED,
    F.RATE_LIMITED: RETRIED,
    F.CANCELLED: PROCEEDS,
    F.TIMEOUT: PROCEEDS,
    F.ALREADY_EXISTS: PROCEEDS,
    F.DEPENDENCY_UNAVAILABLE: PROCEEDS,
    F.RESOURCE_EXHAUSTED: PROCEEDS,
    F.DATA_INTEGRITY: PROCEEDS,
    F.INTERNAL: PROCEEDS,
    F.UNIMPLEMENTED: PROCEEDS,
}


class _Any:
    """A table cell that matches every value of its column."""

    def __repr__(self) -> str:
        return "*"


ANY: Final = _Any()
EARLIER: Final = False
FINAL: Final = True

Category = PolicyClass | _Any
Mode = PreflightGateMode | _Any
AttemptCell = bool | _Any

BLOCK = GateActionKind.BLOCK
PROCEED = GateActionKind.PROCEED
DEFER = GateActionKind.DEFER
R = GateReason


@dataclass(frozen=True)
class Row:
    """One policy case: the inputs it covers and the answer it pins."""

    kind: VerdictKind
    category: Category
    gate_mode: Mode
    warmup_mode: Mode
    final: AttemptCell
    action: GateActionKind
    reason: GateReason

    @property
    def id(self) -> str:
        cells = [self.kind.value, self.category, self.gate_mode, self.warmup_mode]
        cells.append(ANY if self.final is ANY else "final" if self.final else "earlier")
        text = "-".join(
            str(c.value) if isinstance(c, PreflightGateMode) else str(c) for c in cells
        )
        return f"{text}->{self.action.value}"


def _category_rows(kind: VerdictKind, final: AttemptCell) -> list[Row]:
    """The category's rows, shared by NOT_READY and a final STORAGE_FAILED."""
    return [
        Row(kind, ANY, SOFT, ANY, final, PROCEED, R.SOFT_POSTURE),
        Row(kind, DETERMINISTIC, HARD, ANY, final, BLOCK, R.BLOCKING_CATEGORY),
        *(
            [
                Row(kind, RETRIED, HARD, ANY, EARLIER, DEFER, R.RETRIED_CATEGORY),
                Row(kind, RETRIED, HARD, ANY, FINAL, BLOCK, R.BLOCKING_CATEGORY),
            ]
            if final is ANY
            else [Row(kind, RETRIED, HARD, ANY, final, BLOCK, R.BLOCKING_CATEGORY)]
        ),
        Row(kind, PROCEEDS, HARD, ANY, final, PROCEED, R.NON_BLOCKING_CATEGORY),
    ]


#: Every decision ``gate_action()`` makes. Each concrete input matches exactly
#: one row (:func:`test_the_table_is_total_and_unambiguous`).
TABLE: Final[tuple[Row, ...]] = (
    # Kinds decided without a category, in every posture and on every attempt.
    Row(K.READY, ANY, ANY, ANY, ANY, PROCEED, R.READY),
    Row(
        K.UNIDENTIFIABLE_CONNECTION,
        ANY,
        ANY,
        ANY,
        ANY,
        BLOCK,
        R.UNIDENTIFIABLE_CONNECTION,
    ),
    Row(K.DUPLICATE_WORKFLOW, ANY, ANY, ANY, ANY, BLOCK, R.DUPLICATE_WORKFLOW),
    Row(K.GATE_BROKEN, ANY, ANY, ANY, ANY, PROCEED, R.GATE_BROKEN),
    Row(K.DEPRECATED_FAIL_OPEN, ANY, ANY, ANY, ANY, PROCEED, R.DEPRECATED_FAIL_OPEN),
    # A warmup that is UNAVAILABLE or ran out: the warmup posture alone decides.
    Row(K.WARMUP_UNAVAILABLE, ANY, ANY, HARD, ANY, BLOCK, R.WARMUP_POSTURE),
    Row(K.WARMUP_UNAVAILABLE, ANY, ANY, SOFT, ANY, PROCEED, R.WARMUP_POSTURE),
    Row(K.WARMUP_EXHAUSTED, ANY, ANY, HARD, ANY, BLOCK, R.WARMUP_POSTURE),
    Row(K.WARMUP_EXHAUSTED, ANY, ANY, SOFT, ANY, PROCEED, R.WARMUP_POSTURE),
    # A storage probe gets a retry in either posture, then follows its category.
    Row(K.STORAGE_FAILED, ANY, ANY, ANY, EARLIER, DEFER, R.STORAGE_RETRY),
    *_category_rows(K.STORAGE_FAILED, FINAL),
    # A NOT_READY verdict: category × gate mode × attempt. Warmup mode is
    # never read.
    *_category_rows(K.NOT_READY, ANY),
)

_CATEGORISED: Final = frozenset({K.NOT_READY, K.STORAGE_FAILED})


@dataclass(frozen=True)
class Cell:
    """One concrete input to ``gate_action()``."""

    kind: VerdictKind
    category: FailureCategory | None
    gate_mode: PreflightGateMode
    warmup_mode: PreflightGateMode
    final: bool

    def decide(self) -> GateAction:
        return gate_action(
            GateVerdict(self.kind, self.category),
            Posture(gate_mode=self.gate_mode, warmup_mode=self.warmup_mode),
            Attempt(final=self.final),
        )


def _all_cells() -> Iterator[Cell]:
    """Every input: each kind, with each category it accepts (a kind that
    ignores the category also gets None and every member, to prove it is not
    read), each gate and warmup mode, and each attempt."""
    for kind in VerdictKind:
        categories: list[FailureCategory | None] = list(FailureCategory)
        if kind not in _CATEGORISED:
            categories = [None, *categories]
        for category, gate_mode, warmup_mode, final in itertools.product(
            categories, MODES, MODES, (EARLIER, FINAL)
        ):
            yield Cell(kind, category, gate_mode, warmup_mode, final)


def _matches(row: Row, cell: Cell) -> bool:
    if row.kind is not cell.kind:
        return False
    if row.category is not ANY:
        if cell.category is None or CLASS_OF[cell.category] != row.category:
            return False
    for want, got in (
        (row.gate_mode, cell.gate_mode),
        (row.warmup_mode, cell.warmup_mode),
        (row.final, cell.final),
    ):
        if want is not ANY and want != got:
            return False
    return True


_CELLS: Final[tuple[Cell, ...]] = tuple(_all_cells())


def _row_for(cell: Cell) -> Row:
    (row,) = [row for row in TABLE if _matches(row, cell)]
    return row


def _mismatches() -> list[tuple[Cell, GateAction, Row]]:
    """Every cell where ``gate_action()`` disagrees with its table row."""
    out = []
    for cell in _CELLS:
        row = _row_for(cell)
        got = cell.decide()
        if got != GateAction(row.action, row.reason):
            out.append((cell, got, row))
    return out


def test_every_category_is_classified() -> None:
    assert set(CLASS_OF) == set(FailureCategory)


def test_the_table_is_total_and_unambiguous() -> None:
    """Each concrete input matches exactly one row, and each row matches some
    input: no case is missing, decided twice, or unreachable."""
    used: set[Row] = set()
    for cell in _CELLS:
        matching = [row for row in TABLE if _matches(row, cell)]
        assert len(matching) == 1, (cell, matching)
        used.add(matching[0])
    assert used == set(TABLE)


def test_every_reason_has_a_row() -> None:
    assert {row.reason for row in TABLE} == set(GateReason)


@pytest.mark.parametrize("row", TABLE, ids=lambda row: row.id)
def test_row(row: Row) -> None:
    cells = [cell for cell in _CELLS if _matches(row, cell)]
    assert cells
    for cell in cells:
        assert cell.decide() == GateAction(row.action, row.reason), cell


def _move(category: FailureCategory, to: PolicyClass) -> AbstractContextManager[object]:
    """Patch the policy's sets so ``category`` is in class ``to``."""
    blocking = set(policy.BLOCKING) - {category}
    retried = set(policy.RETRIED) - {category}
    if to in (DETERMINISTIC, RETRIED):
        blocking.add(category)
    if to == RETRIED:
        retried.add(category)
    return mock.patch.multiple(
        policy, BLOCKING=frozenset(blocking), RETRIED=frozenset(retried)
    )


class TestTheTableCatchesAPolicyChange:
    """A mutation check: move any one category to another class and at least
    one row fails. A table computed from the sets would pass every move."""

    def test_the_unmutated_policy_passes(self) -> None:
        assert _mismatches() == []

    @pytest.mark.parametrize("category", list(FailureCategory), ids=lambda c: c.value)
    def test_moving_a_category_fails_a_row(self, category: FailureCategory) -> None:
        for to in CLASSES:
            if to == CLASS_OF[category]:
                continue
            with _move(category, to):
                assert _mismatches(), f"{category.value} -> {to} failed no row"


class TestTheGateHelpersAreGateAction:
    """The activity's helpers answer what :func:`gate_action` answers."""

    @pytest.mark.parametrize("final", [EARLIER, FINAL], ids=["earlier", "final"])
    def test_this_attempt(self, final: bool, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(preflight_gate, "_is_final_attempt", lambda _: final)
        assert preflight_gate._this_attempt(2) == Attempt(final=final)

    @pytest.mark.parametrize("mode", MODES, ids=lambda m: m.value)
    @pytest.mark.parametrize("category", list(FailureCategory), ids=lambda c: c.value)
    def test_gate_blocks(
        self, category: FailureCategory, mode: PreflightGateMode
    ) -> None:
        cell = Cell(K.NOT_READY, category, mode, SOFT, FINAL)
        assert preflight_gate.gate_blocks(mode, category) is (
            _row_for(cell).action is BLOCK
        )


class TestVerdict:
    @pytest.mark.parametrize("kind", sorted(_CATEGORISED, key=lambda k: k.value))
    def test_categorised_kinds_need_a_category(self, kind: VerdictKind) -> None:
        with pytest.raises(ValueError, match="needs its category"):
            GateVerdict(kind)

    def test_defaults_are_the_soft_posture_and_the_final_attempt(self) -> None:
        assert Posture() == Posture(gate_mode=SOFT, warmup_mode=SOFT)
        assert Attempt() == Attempt(final=True)


def test_primary_failure_ranks_by_the_policy() -> None:
    assert _preflight_outcome._PRIMARY_CHECK_RANKS is policy.ATTRIBUTION_RANKS
    assert policy.ATTRIBUTION_RANKS == (
        policy.DETERMINISTIC_BLOCKING,
        policy.RETRIED,
        frozenset(FailureCategory),
    )
