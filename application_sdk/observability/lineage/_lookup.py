"""Settling a PENDING asset once the asset lookup reports. Private for now.

Stage 1 (the app) leaves an asset PENDING when it handed refs to the lookup.
:func:`settle` folds the lookup's per-ref outcomes into that asset. Nothing
calls it yet: neither lookup reports an outcome per ref, and how it will (one
outcome per ref or not, what counts as ambiguous, how a tie is picked) is the
lookup owners' design. Until that is agreed this module is private, so the
names and rules here can change without a deprecation cycle (ADR-0024).
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from enum import StrEnum

from application_sdk.observability.lineage.assessment import Assessment
from application_sdk.observability.lineage.taxonomy import (
    NonSqlSource,
    UpstreamNotInAtlan,
    UpstreamTypeNotRequested,
    Verdict,
)

__all__ = ["RefOutcome", "settle"]


class RefOutcome(StrEnum):
    """What the asset lookup did with one ref (stage 2)."""

    MATCHED = "MATCHED"
    MISSED = "MISSED"
    AMBIGUOUS = "AMBIGUOUS"
    """More than one candidate; the lookup picked one."""
    NOT_EXPECTED = "NOT_EXPECTED"
    """The producer marked the ref as not expected to resolve (a file source,
    say). The lookup may still report it as missed; settle ignores it."""
    TYPE_NOT_REQUESTED = "TYPE_NOT_REQUESTED"
    """A miss whose asset is in Atlan under a type the ref did not request
    (JoeStar: filtered_by_type). Counts as missed; the fix is the app's type list."""


def settle(assessment: Assessment, outcomes: Sequence[RefOutcome | None]) -> Assessment:
    """Fold the lookup's per-ref outcomes into a PENDING asset.

    An asset stays PENDING until every ref it emitted has an outcome (``None``
    means not reported yet). Anything that is not PENDING is returned as is.
    Refs marked ``NOT_EXPECTED`` don't count; an asset whose refs are all
    ``NOT_EXPECTED`` expects no lineage. A miss whose asset exists under a type
    the ref didn't request (``TYPE_NOT_REQUESTED``) is reported as such only when
    every miss is one; any plain miss reports the upstream as not in Atlan.

    A ref with several candidates (``AMBIGUOUS``) counts as matched: the lookup
    picked one and the edge exists. The asset stays VALID and
    ``ambiguous_refs`` says how many of its refs were a pick, so a reader can
    count them without the coverage rate treating a duplicate crawl as a gap.
    """
    if assessment.verdict is not Verdict.PENDING or not outcomes:
        return assessment
    if any(outcome is None for outcome in outcomes):
        return assessment
    outcomes = [
        outcome for outcome in outcomes if outcome is not RefOutcome.NOT_EXPECTED
    ]
    if not outcomes:
        if assessment.other_lineage:
            # The refs expected nothing, and the asset has lineage without them.
            if assessment.reason is not None:
                return Assessment(
                    Verdict.INVALID,
                    assessment.reason,
                    "lookup",
                    app_reason=assessment.reason,
                )
            return Assessment(Verdict.VALID, basis="lookup")
        return Assessment(
            Verdict.VALID_NONE,
            NonSqlSource,
            basis="lookup",
            app_reason=assessment.reason,
        )
    counts = Counter(outcomes)
    matched = counts[RefOutcome.MATCHED] + counts[RefOutcome.AMBIGUOUS]
    missed = counts[RefOutcome.MISSED] + counts[RefOutcome.TYPE_NOT_REQUESTED]
    miss_reason = (
        UpstreamNotInAtlan if counts[RefOutcome.MISSED] else UpstreamTypeNotRequested
    )
    # The lookup's reason takes the slot; the app's partial failure stays on
    # the assessment so neither explanation is lost.
    carried = assessment.reason
    picks = counts[RefOutcome.AMBIGUOUS]
    if matched == 0:
        verdict = Verdict.INVALID if assessment.other_lineage else Verdict.MISSING
        return Assessment(verdict, miss_reason, "lookup", app_reason=carried)
    if missed:
        return Assessment(
            Verdict.INVALID,
            miss_reason,
            "lookup",
            app_reason=carried,
            ambiguous_refs=picks,
        )
    if carried is not None:
        return Assessment(
            Verdict.INVALID,
            carried,
            "lookup",
            app_reason=carried,
            ambiguous_refs=picks,
        )
    return Assessment(Verdict.VALID, basis="lookup", ambiguous_refs=picks)
