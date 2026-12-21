"""Settling a PENDING asset once the asset lookup reports. Private for now.

Stage 1 (the app) leaves an asset PENDING when it handed refs to the lookup.
:func:`settle` folds the lookup's per-ref outcomes into that asset. Nothing
calls it yet: neither lookup reports an outcome per ref, and how it will (one
outcome per ref or not, what counts as ambiguous, how a tie is picked) is the
lookup owners' design. Until that is agreed this module is private, so the
names and rules here can change without a deprecation cycle (ADR-0024).

The outcomes follow JoeStar's answer, the resolver every lookup goes through
(publish's ARS included): a hit carrying its candidates, or a miss carrying a
``MissReason``.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum

from application_sdk.observability.lineage.assessment import Assessment
from application_sdk.observability.lineage.taxonomy import (
    NonSqlSource,
    UpstreamFiltered,
    UpstreamNotInAtlan,
    Verdict,
)

__all__ = ["RefOutcome", "RefResult", "settle"]


class RefOutcome(StrEnum):
    """What the asset lookup did with one ref (stage 2)."""

    HIT = "HIT"
    """The lookup matched an asset. With several candidates it picked one;
    :attr:`RefResult.candidates` says how many there were."""
    NOT_FOUND = "NOT_FOUND"
    """No asset at the ref's path (JoeStar ``not_found``)."""
    FILTERED = "FILTERED"
    """Assets at the path, none of a type the ref asked for or inside the
    lookup's scope (JoeStar ``filtered``). The fix is how the app asks."""
    NO_MATCHING_CONNECTION = "NO_MATCHING_CONNECTION"
    """No connection carries the attributes the ref asked for (JoeStar
    ``no_matching_connection``)."""
    NOT_EXPECTED = "NOT_EXPECTED"
    """The producer marked the ref as not expected to resolve (a file source,
    say). Not a lookup answer: the lookup may still report it as missed;
    settle ignores it."""


@dataclass(frozen=True)
class RefResult:
    """One ref's answer from the lookup."""

    outcome: RefOutcome
    candidates: int = 1
    """Catalog assets the ref matched (JoeStar ``Hit.candidates``). More than 1
    on a hit means the lookup picked one of several."""


def settle(
    assessment: Assessment, outcomes: Sequence[RefResult | RefOutcome | None]
) -> Assessment:
    """Fold the lookup's per-ref outcomes into a PENDING asset.

    An asset stays PENDING until every ref it emitted has an outcome (``None``
    means not reported yet). Anything that is not PENDING is returned as is. A
    bare :class:`RefOutcome` is a :class:`RefResult` with one candidate.

    Refs marked ``NOT_EXPECTED`` don't count; an asset whose refs are all
    ``NOT_EXPECTED`` expects no lineage. A miss the lookup filtered out
    (``FILTERED``) is reported as such only when every miss is one; any miss
    with nothing at the path (``NOT_FOUND``, ``NO_MATCHING_CONNECTION``) reports
    the upstream as not in Atlan.

    A hit with several candidates counts as matched: the lookup picked one and
    the edge exists. The asset stays VALID and ``ambiguous_refs`` says how many
    of its refs were a pick, so a reader can count them without the coverage
    rate treating a duplicate crawl as a gap.
    """
    if assessment.verdict is not Verdict.PENDING or not outcomes:
        return assessment
    if any(outcome is None for outcome in outcomes):
        return assessment
    results = [
        RefResult(outcome) if isinstance(outcome, RefOutcome) else outcome
        for outcome in outcomes
        if outcome is not None
    ]
    results = [r for r in results if r.outcome is not RefOutcome.NOT_EXPECTED]
    if not results:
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
    hits = [r for r in results if r.outcome is RefOutcome.HIT]
    matched = len(hits)
    picks = sum(1 for r in hits if r.candidates > 1)
    absent = sum(
        1
        for r in results
        if r.outcome in (RefOutcome.NOT_FOUND, RefOutcome.NO_MATCHING_CONNECTION)
    )
    missed = absent + sum(1 for r in results if r.outcome is RefOutcome.FILTERED)
    miss_reason = UpstreamNotInAtlan if absent else UpstreamFiltered
    # The lookup's reason takes the slot; the app's partial failure stays on
    # the assessment so neither explanation is lost.
    carried = assessment.reason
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
