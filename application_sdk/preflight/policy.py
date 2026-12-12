"""The preflight gate's category policy: which failures block a run, as data.

The sets below are the policy. The gate (``execution/_temporal/preflight_gate.py``),
the handler-side attribution (``handler/_preflight_outcome.py``) and the warmup
wait (``handler/_warmup.py``) read them, and re-export them under their older
names. :func:`describe` turns them into one row per category, which the
documentation tables are generated from (``application_sdk/preflight/_policy_docs.py``).

A verdict is decided by the attributed failure's category (``details[0]``, the
failure the outcome row's ``reason`` names) and the app's posture:

- soft mode never blocks: a failure is reported as ``would_block`` and the run
  proceeds;
- hard mode blocks on :data:`BLOCKING`, except that :data:`RETRIED` blocks only
  on the gate's final attempt, and an earlier attempt hands it to the next one;
- a warmup probe's raise in :data:`WARMUP_TERMINAL` ends the wait at once, and
  any other raise is read as ``warming`` and polled again.

:func:`gate_action` is the run decision on top of the sets: given what the gate
found (:class:`GateVerdict`), the app's :class:`Posture` and the
:class:`Attempt`, whether the started run is blocked, proceeds, or is deferred
to the next attempt. Its table has one row per :class:`GateReason`, including
the decisions that never went through a category: a warmup that is UNAVAILABLE
or reaches its ceiling, a connection the run cannot address, a second published
workflow, the gate's own plumbing failing, a storage failure on an earlier
attempt and the deprecated fail-open raise. The verdict itself (READY or
NOT_READY) still comes from the handler on every surface; ``/check`` never
calls :func:`gate_action`.

The module imports nothing from Temporal, storage or the worker, so the api
distribution can import it.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from enum import Enum
from types import MappingProxyType

from application_sdk.errors.categories import FailureCategory
from application_sdk.handler.contracts import PreflightGateMode

__all__ = [
    "ATTRIBUTION_RANKS",
    "BLOCKING",
    "DEPRECATED_FAIL_OPEN",
    "DEPRECATED_FAIL_OPEN_REMOVED_IN",
    "DETERMINISTIC_BLOCKING",
    "NEVER_BLOCKING",
    "RETRIED",
    "WARMUP_TERMINAL",
    "Attempt",
    "CategoryPolicy",
    "GateAction",
    "GateActionKind",
    "GateBehaviour",
    "GateDecision",
    "GateReason",
    "GateVerdict",
    "Posture",
    "VerdictKind",
    "WarmupBehaviour",
    "coerce_gate_mode",
    "describe",
    "gate_action",
]

#: What a hard gate blocks on (FND-3040): failures that are deterministic, or
#: that outlasted the gate's retry, and that the customer can act on. Waiting
#: will not fix a wrong password or a missing grant, and a source still
#: unreachable, or a rate limit still exhausted, on the gate's final attempt
#: (FND-3774) would fail the run on that same fault later. An allowlist, so a
#: category added to :class:`FailureCategory` later proceeds until someone
#: decides it should block.
BLOCKING: frozenset[FailureCategory] = frozenset(
    {
        FailureCategory.AUTH,
        FailureCategory.PERMISSION,
        FailureCategory.INVALID_INPUT,
        FailureCategory.PRECONDITION,
        FailureCategory.NOT_FOUND,
        FailureCategory.SOURCE_UNAVAILABLE,
        FailureCategory.RATE_LIMITED,
    }
)

#: The blocking categories a hard gate retries before it blocks (FND-3774): an
#: unreachable source or a 429 can be a blip, so only the final attempt's
#: verdict counts. Both block then, under their own category, because they send
#: the customer to different people: an outage to the source's operator, an
#: exhausted limit to whoever is spending it. A source that is cold rather than
#: unreachable reports that through ``Handler.warmup``, never through these.
RETRIED: frozenset[FailureCategory] = frozenset(
    {FailureCategory.SOURCE_UNAVAILABLE, FailureCategory.RATE_LIMITED}
)

#: The blocking categories a hard gate blocks on at any attempt. Attribution
#: ranks these first, so a failed login is named ahead of an unreachable row.
DETERMINISTIC_BLOCKING: frozenset[FailureCategory] = BLOCKING - RETRIED

#: The pre-3.35 raise idiom. The gate used to treat a typed leaf in these
#: categories, raised from ``preflight_check``, as its own plumbing and failed
#: open. Until :data:`DEPRECATED_FAIL_OPEN_REMOVED_IN` such a raise keeps its
#: own row classification and a DeprecationWarning, because it loses the check
#: row a returned verdict would carry. The set itself is policy, not a shim
#: (FND-3040): every member is in :data:`NEVER_BLOCKING`, so after the removal
#: version the raise is reported as an unverifiable source and still never
#: blocks a hard gate. RATE_LIMITED left the set in FND-3774.
DEPRECATED_FAIL_OPEN: frozenset[FailureCategory] = frozenset(
    {
        FailureCategory.DEPENDENCY_UNAVAILABLE,
        FailureCategory.RESOURCE_EXHAUSTED,
        FailureCategory.CANCELLED,
    }
)

#: The SDK release that stops honouring a :data:`DEPRECATED_FAIL_OPEN` raise.
DEPRECATED_FAIL_OPEN_REMOVED_IN = "3.40.0"

#: What a hard gate never blocks on, whoever reports it: transient or
#: Atlan-side failures a retry, not the customer, resolves, and an overrun that
#: says nothing about the source. A subset of everything outside
#: :data:`BLOCKING`, published so the guarantee is a value a test pins rather
#: than a consequence of the allowlist.
NEVER_BLOCKING: frozenset[FailureCategory] = DEPRECATED_FAIL_OPEN | {
    FailureCategory.TIMEOUT
}

#: The order a NOT_READY verdict with no aggregate error is attributed in: the
#: first failed check in a deterministic blocking category, else the first in a
#: retried one, else the first at all. The gate decides on the failure this
#: picks, so an unreachable row listed ahead of a failed AUTH check cannot let a
#: run proceed on bad credentials, nor spend a retry on a fault waiting cannot
#: fix (FND-3774).
ATTRIBUTION_RANKS: tuple[frozenset[FailureCategory], ...] = (
    DETERMINISTIC_BLOCKING,
    RETRIED,
    frozenset(FailureCategory),
)

#: Categories a warmup probe can raise that end the wait at once: no amount of
#: waiting fixes a wrong password, a missing grant or a missing object. The
#: raise is then enforced like any other verdict, by its category.
WARMUP_TERMINAL: frozenset[FailureCategory] = frozenset(
    {FailureCategory.AUTH, FailureCategory.PERMISSION, FailureCategory.NOT_FOUND}
)


class GateBehaviour(Enum):
    """What the gate does with a started run on a failure in one category."""

    BLOCK = "block"
    """The run fails with ``PreflightFailed``."""

    RETRY = "retry"
    """The attempt raises the retryable ``PreflightNoVerdict`` marker, emits no
    row, and the next attempt answers."""

    PROCEED = "proceed"
    """The outcome row reports ``would_block`` and the run proceeds."""


class WarmupBehaviour(Enum):
    """What a warmup probe's raise in one category does to the gate's wait."""

    END_WAIT = "end_wait"
    """The wait ends at once and the raise is enforced by its category."""

    KEEP_POLLING = "keep_polling"
    """The raise reads as ``warming`` and the probe is polled again, until the
    warmup ceiling, which ``App.preflight_warmup_mode`` decides."""


@dataclass(frozen=True)
class CategoryPolicy:
    """The gate's behaviour on a failure in one category, in every posture."""

    category: FailureCategory
    soft: GateBehaviour
    """Any attempt of a soft gate."""
    hard_earlier_attempt: GateBehaviour
    """A hard gate's attempt before its final one."""
    hard_final_attempt: GateBehaviour
    """A hard gate's final attempt (``App.preflight_gate_max_attempts``)."""
    warmup_raise: WarmupBehaviour
    """A raise in this category from ``Handler.warmup``."""
    deprecated_fail_open: bool
    """A raise from ``preflight_check`` is the deprecated fail-open idiom."""


def _behaviour(
    category: FailureCategory, mode: PreflightGateMode, *, final_attempt: bool
) -> GateBehaviour:
    """:func:`gate_action`'s answer for a NOT_READY verdict, as a table cell."""
    action = gate_action(
        GateVerdict(VerdictKind.NOT_READY, category),
        Posture(gate_mode=mode),
        Attempt(final=final_attempt),
    ).action
    return _BEHAVIOUR_OF[action]


def describe() -> Mapping[FailureCategory, CategoryPolicy]:
    """Return the gate's behaviour for every category, in declaration order.

    One :class:`CategoryPolicy` per :class:`FailureCategory` member, computed
    from the sets above and :func:`gate_action`, so the mapping, the sets and
    the decision cannot disagree.
    """
    return MappingProxyType(
        {
            category: CategoryPolicy(
                category=category,
                soft=_behaviour(category, PreflightGateMode.SOFT, final_attempt=True),
                hard_earlier_attempt=_behaviour(
                    category, PreflightGateMode.HARD, final_attempt=False
                ),
                hard_final_attempt=_behaviour(
                    category, PreflightGateMode.HARD, final_attempt=True
                ),
                warmup_raise=(
                    WarmupBehaviour.END_WAIT
                    if category in WARMUP_TERMINAL
                    else WarmupBehaviour.KEEP_POLLING
                ),
                deprecated_fail_open=category in DEPRECATED_FAIL_OPEN,
            )
            for category in FailureCategory
        }
    )


class VerdictKind(Enum):
    """What the gate found, as :func:`gate_action` reads it.

    The gate's glue (the activity, and the workflow frame reading a failure
    chain) produces one of these; :func:`gate_action` never inspects an
    exception or a Temporal failure itself.
    """

    READY = "ready"
    """The handler's verdict lets the run go on: READY, PARTIAL or PENDING."""

    NOT_READY = "not_ready"
    """A NOT_READY verdict, an unverifiable source (the handler raised or ran
    out of budget), the typed evidence of an attempt whose frame died, or a
    warmup probe's terminal raise. Decided by the attributed failure's
    category."""

    STORAGE_FAILED = "storage_failed"
    """A run-path object-store probe failed (``App.preflight_verify_storage``).
    Its category is the one ``_storage_failure_details`` maps: in-cluster
    ``DEPENDENCY_UNAVAILABLE``, in SDR mode ``sdr._object_store_failure``'s."""

    UNIDENTIFIABLE_CONNECTION = "unidentifiable_connection"
    """The run's Connection has no well-formed qualifiedName (CONNECT-1738)."""

    DUPLICATE_WORKFLOW = "duplicate_workflow"
    """``App.one_workflow_per_connection`` refused the run: another workflow of
    the app is published on the connection, or the look could not be
    trusted."""

    GATE_BROKEN = "gate_broken"
    """The gate's own plumbing failed: credential resolution, a store probe's
    harness, no worker ran the attempt."""

    DEPRECATED_FAIL_OPEN = "deprecated_fail_open"
    """``preflight_check`` raised a leaf in :data:`DEPRECATED_FAIL_OPEN`."""

    WARMUP_UNAVAILABLE = "warmup_unavailable"
    """``Handler.warmup`` reported the source's compute UNAVAILABLE."""

    WARMUP_EXHAUSTED = "warmup_exhausted"
    """The source was still warming at ``App.preflight_warmup_ceiling_seconds``."""


#: The kinds whose decision reads :attr:`GateVerdict.category`.
_CATEGORISED: frozenset[VerdictKind] = frozenset(
    {VerdictKind.NOT_READY, VerdictKind.STORAGE_FAILED}
)


@dataclass(frozen=True)
class GateVerdict:
    """What the gate found, and the category of the failure it is attributed to.

    ``category`` is ``details[0]``'s, the failure the outcome row's ``reason``
    names, so the row and the decision cannot point at different checks. It is
    required for :attr:`VerdictKind.NOT_READY` and
    :attr:`VerdictKind.STORAGE_FAILED`, and ignored for every other kind.
    """

    kind: VerdictKind
    category: FailureCategory | None = None

    def __post_init__(self) -> None:
        if self.kind in _CATEGORISED and self.category is None:
            raise ValueError(f"a {self.kind.value} verdict needs its category")


def coerce_gate_mode(declared: object) -> PreflightGateMode:
    """The posture a declared gate or warmup mode value resolves to.

    Only the enum member or the literal ``"hard"``, case and whitespace aside,
    enforces. Anything else resolves to soft: blocking is a deliberate opt-in and
    a typo must never abort a run.
    """
    if isinstance(declared, PreflightGateMode):
        return declared
    if isinstance(declared, str) and declared.strip().lower() == "hard":
        return PreflightGateMode.HARD
    return PreflightGateMode.SOFT


@dataclass(frozen=True)
class Posture:
    """The app's declared preflight posture: every per-app preflight setting.

    Declared once on the App class as ``preflight_posture``; every field
    defaults to the SDK's default, so an app names only what it changes::

        class MyApp(App):
            preflight_posture = Posture(gate_mode=PreflightGateMode.HARD)

    The same value is what :func:`gate_action` reads. The numbers are kept as
    declared: the worker clamps each one into its range at boot and logs what it
    used, and the App class reports an out-of-range value when it is defined.

    ``App.one_workflow_per_connection`` is not here. It maps entrypoints to the
    automation engine's names for the app, which is data rather than a posture,
    and it blocks in every posture, so :func:`gate_action` never needs it.
    """

    gate_mode: PreflightGateMode = PreflightGateMode.SOFT
    """Whether a verdict blocks the run. Soft (default) reports a failure as
    ``would_block`` and proceeds; hard blocks on :data:`BLOCKING`."""

    warmup_mode: PreflightGateMode = PreflightGateMode.SOFT
    """Whether a warmup that is UNAVAILABLE or reaches its ceiling blocks the
    run, independent of :attr:`gate_mode`."""

    gate_timeout_seconds: int = 150
    """Seconds the handler gets to run all its checks. Clamped to 5-300. It
    bounds the whole handler call, not each check; an overrun is a ``TIMEOUT``,
    which a hard gate reports rather than blocks."""

    gate_max_attempts: int = 2
    """Attempts the gate activity may take. Clamped to 1-3. A hard gate blocks
    on :data:`RETRIED` only on the final one."""

    warmup_ceiling_seconds: int = 600
    """How long the gate waits, from gate start, for the source's warmup. Read
    only when the first ``Handler.warmup`` probe is not READY. Floor 30s, no
    cap."""

    warmup_probe_timeout_seconds: int = 10
    """How long one ``Handler.warmup`` probe may take. Floor 1s, at most the
    ceiling."""

    verify_storage: bool = False
    """Also probe the run's artifact object store(s) in the gate: a write, a
    HEAD and a multipart-forced write. Opt-in."""

    def __post_init__(self) -> None:
        for name in ("gate_mode", "warmup_mode"):
            if not isinstance(getattr(self, name), PreflightGateMode):
                raise TypeError(
                    f"Posture.{name} must be a PreflightGateMode "
                    f"(PreflightGateMode.HARD or PreflightGateMode.SOFT), "
                    f"got {getattr(self, name)!r}"
                )


@dataclass(frozen=True)
class Attempt:
    """Which gate attempt is deciding.

    ``final`` is whether it is the gate activity's last retry attempt
    (``App.preflight_gate_max_attempts``). The workflow frame decides after
    every attempt has run, and the warmup phase has no retry, so both pass
    ``final=True``. How a dead frame died reaches :func:`gate_action` already
    classified, as :attr:`VerdictKind.GATE_BROKEN` or as the category of the
    evidence the failure chain kept.
    """

    final: bool = True


class GateActionKind(Enum):
    """What the gate does with a started run."""

    BLOCK = "block"
    """The run fails with ``PreflightFailed``."""

    PROCEED = "proceed"
    """The run goes on. A failure is reported on the outcome row
    (``would_block`` or ``no_verdict``)."""

    DEFER = "defer"
    """The attempt raises the retryable ``PreflightNoVerdict`` marker, emits no
    row, and the next attempt answers."""


class GateReason(Enum):
    """Why :func:`gate_action` decided as it did: one value per row of its table."""

    READY = "ready"
    """The verdict lets the run go on."""

    SOFT_POSTURE = "soft_posture"
    """A soft gate never blocks on a verdict; the failure is ``would_block``."""

    BLOCKING_CATEGORY = "blocking_category"
    """A hard gate, a failure in :data:`BLOCKING`, on an attempt where it
    counts: any attempt for :data:`DETERMINISTIC_BLOCKING`, the final one for
    :data:`RETRIED`."""

    RETRIED_CATEGORY = "retried_category"
    """A hard gate, a failure in :data:`RETRIED`, before the final attempt."""

    NON_BLOCKING_CATEGORY = "non_blocking_category"
    """A hard gate, a failure outside :data:`BLOCKING`; reported, not enforced."""

    STORAGE_RETRY = "storage_retry"
    """A storage probe failed before the final attempt, in either posture: one
    flaky probe must not decide the run."""

    UNIDENTIFIABLE_CONNECTION = "unidentifiable_connection"
    """Input validation, not a readiness opinion: blocks in every posture."""

    DUPLICATE_WORKFLOW = "duplicate_workflow"
    """Guards the connection's saved state: blocks in every posture."""

    GATE_BROKEN = "gate_broken"
    """The gate's own plumbing says nothing about the source: fails open in
    every posture."""

    DEPRECATED_FAIL_OPEN = "deprecated_fail_open"
    """The pre-3.35 raise idiom fails open in every posture, with its own row.
    Deleted with :data:`DEPRECATED_FAIL_OPEN` once no app raises it."""

    WARMUP_POSTURE = "warmup_posture"
    """A warmup that is UNAVAILABLE or reached its ceiling: the warmup posture
    alone decides, never the category. Both read as SOURCE_UNAVAILABLE, which a
    hard gate would block on, and waiting for compute is the warmup posture's
    call (FND-3036, FND-3774)."""


class GateDecision(Enum):
    """What the gate did with a run, as the outcome row's ``gate_decision`` says.

    The wire form of :class:`GateActionKind`. A NOT_READY verdict reads the same
    whether the gate stopped the run or let it go on, so the row states which
    one it did. Only the worker gate writes it: HTTP ``/check`` and the SDR
    test-connection return a verdict and decide nothing, so their rows never
    carry it. Values are shipped wire strings and must not be reworded.
    """

    BLOCKED = "blocked"
    """The run failed with ``PreflightFailed``."""

    PROCEEDED = "proceeded"
    """The run went on, whatever the verdict said."""

    DEFERRED = "deferred"
    """This attempt handed the decision to the next one. A deferring attempt
    emits no row today, so no row carries this value yet; it is listed so the
    vocabulary covers every :class:`GateActionKind`."""


@dataclass(frozen=True)
class GateAction:
    """:func:`gate_action`'s answer: what the gate does, and which row said so."""

    action: GateActionKind
    reason: GateReason

    @property
    def decision(self) -> GateDecision:
        """:attr:`action` as the outcome row's ``gate_decision`` wire value."""
        return _DECISION_OF[self.action]


def _category_action(
    category: FailureCategory, posture: Posture, attempt: Attempt
) -> GateAction:
    if not posture.gate_mode.enforces:
        return GateAction(GateActionKind.PROCEED, GateReason.SOFT_POSTURE)
    if category not in BLOCKING:
        return GateAction(GateActionKind.PROCEED, GateReason.NON_BLOCKING_CATEGORY)
    if category in RETRIED and not attempt.final:
        return GateAction(GateActionKind.DEFER, GateReason.RETRIED_CATEGORY)
    return GateAction(GateActionKind.BLOCK, GateReason.BLOCKING_CATEGORY)


def gate_action(verdict: GateVerdict, posture: Posture, attempt: Attempt) -> GateAction:
    """Decide what the gate does with a started run.

    Pure: the same arguments always give the same answer, and nothing is read
    from the environment. The table, in the order it is consulted:

    ============================  ==========================  ===================
    Verdict                       Condition                   Action (reason)
    ============================  ==========================  ===================
    READY                         any                         PROCEED (READY)
    UNIDENTIFIABLE_CONNECTION     any                         BLOCK
    DUPLICATE_WORKFLOW            any                         BLOCK
    GATE_BROKEN                   any                         PROCEED
    DEPRECATED_FAIL_OPEN          any                         PROCEED
    WARMUP_UNAVAILABLE/EXHAUSTED  warmup mode hard            BLOCK (WARMUP_POSTURE)
    WARMUP_UNAVAILABLE/EXHAUSTED  warmup mode soft            PROCEED (WARMUP_POSTURE)
    STORAGE_FAILED                not the final attempt       DEFER (STORAGE_RETRY)
    NOT_READY, or STORAGE_FAILED  soft gate                   PROCEED (SOFT_POSTURE)
    on the final attempt          category not in BLOCKING    PROCEED (NON_BLOCKING_CATEGORY)
                                  RETRIED, not final          DEFER (RETRIED_CATEGORY)
                                  otherwise                   BLOCK (BLOCKING_CATEGORY)
    ============================  ==========================  ===================
    """
    kind = verdict.kind
    if kind is VerdictKind.READY:
        return GateAction(GateActionKind.PROCEED, GateReason.READY)
    if kind is VerdictKind.UNIDENTIFIABLE_CONNECTION:
        return GateAction(GateActionKind.BLOCK, GateReason.UNIDENTIFIABLE_CONNECTION)
    if kind is VerdictKind.DUPLICATE_WORKFLOW:
        return GateAction(GateActionKind.BLOCK, GateReason.DUPLICATE_WORKFLOW)
    if kind is VerdictKind.GATE_BROKEN:
        return GateAction(GateActionKind.PROCEED, GateReason.GATE_BROKEN)
    if kind is VerdictKind.DEPRECATED_FAIL_OPEN:
        return GateAction(GateActionKind.PROCEED, GateReason.DEPRECATED_FAIL_OPEN)
    if kind in (VerdictKind.WARMUP_UNAVAILABLE, VerdictKind.WARMUP_EXHAUSTED):
        return GateAction(
            GateActionKind.BLOCK
            if posture.warmup_mode.enforces
            else GateActionKind.PROCEED,
            GateReason.WARMUP_POSTURE,
        )
    if kind is VerdictKind.STORAGE_FAILED and not attempt.final:
        return GateAction(GateActionKind.DEFER, GateReason.STORAGE_RETRY)
    # NOT_READY, or STORAGE_FAILED on the final attempt.
    category = verdict.category
    if category is None:  # GateVerdict refuses this at construction
        raise ValueError(f"a {kind.value} verdict needs its category")
    return _category_action(category, posture, attempt)


_BEHAVIOUR_OF: Mapping[GateActionKind, GateBehaviour] = MappingProxyType(
    {
        GateActionKind.BLOCK: GateBehaviour.BLOCK,
        GateActionKind.DEFER: GateBehaviour.RETRY,
        GateActionKind.PROCEED: GateBehaviour.PROCEED,
    }
)


_DECISION_OF: Mapping[GateActionKind, GateDecision] = MappingProxyType(
    {
        GateActionKind.BLOCK: GateDecision.BLOCKED,
        GateActionKind.DEFER: GateDecision.DEFERRED,
        GateActionKind.PROCEED: GateDecision.PROCEEDED,
    }
)
