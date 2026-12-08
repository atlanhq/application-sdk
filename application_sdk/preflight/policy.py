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

This module is data only. The decisions that do not go through a category (a
plumbing failure that fails open, a warmup that reaches its ceiling) still live
in the gate. It imports nothing beyond :class:`FailureCategory`, so the api
distribution can import it.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from enum import Enum
from types import MappingProxyType

from application_sdk.errors.categories import FailureCategory

__all__ = [
    "BLOCKING",
    "DEPRECATED_FAIL_OPEN",
    "DEPRECATED_FAIL_OPEN_REMOVED_IN",
    "DETERMINISTIC_BLOCKING",
    "NEVER_BLOCKING",
    "RETRIED",
    "WARMUP_TERMINAL",
    "CategoryPolicy",
    "GateBehaviour",
    "WarmupBehaviour",
    "describe",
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


def _hard(category: FailureCategory, *, final_attempt: bool) -> GateBehaviour:
    if category not in BLOCKING:
        return GateBehaviour.PROCEED
    if category in RETRIED and not final_attempt:
        return GateBehaviour.RETRY
    return GateBehaviour.BLOCK


def describe() -> Mapping[FailureCategory, CategoryPolicy]:
    """Return the gate's behaviour for every category, in declaration order.

    One :class:`CategoryPolicy` per :class:`FailureCategory` member, computed
    from the sets above, so the mapping and the sets cannot disagree.
    """
    return MappingProxyType(
        {
            category: CategoryPolicy(
                category=category,
                soft=GateBehaviour.PROCEED,
                hard_earlier_attempt=_hard(category, final_attempt=False),
                hard_final_attempt=_hard(category, final_attempt=True),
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
