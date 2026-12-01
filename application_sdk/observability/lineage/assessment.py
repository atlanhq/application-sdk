"""Per-asset verdicts, settling PENDING once the lookup reports, and run counts.

Two stages decide an asset's lineage. The app (stage 1) knows whether it built
lineage, why not, or that it handed refs to the asset lookup. The lookup
(stage 2) knows what happened to each ref. :func:`assess` covers stage 1;
:func:`settle` folds stage 2's :class:`RefOutcome` values into a PENDING asset.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from application_sdk.observability.lineage.funnel import funnel_bucket
from application_sdk.observability.lineage.taxonomy import (
    GapCategory,
    LineageReason,
    NonSqlSource,
    UninstrumentedPath,
    UpstreamNotInAtlan,
    UpstreamTypeNotRequested,
    Verdict,
)

__all__ = [
    "Assessment",
    "CoverageCounts",
    "LineageStatus",
    "RefOutcome",
    "assess",
    "settle",
]


class LineageStatus(StrEnum):
    """What the app itself did for an asset. Same values as application-sdk#2204."""

    HAS_LINEAGE = "HAS_LINEAGE"
    PARTIAL_LINEAGE = "PARTIAL_LINEAGE"
    MISSING_LINEAGE = "MISSING_LINEAGE"
    PENDING = "PENDING"
    """The app emitted refs the asset lookup must resolve."""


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


@dataclass(frozen=True)
class Assessment:
    """One asset's verdict and, when lineage is missing or partial, why."""

    verdict: Verdict
    reason: type[LineageReason] | None = None
    basis: str = "default"
    #: The app's own partial-failure reason, kept when the lookup's outcome
    #: takes the ``reason`` slot (:func:`settle`).
    app_reason: type[LineageReason] | None = None
    #: Refs the lookup matched to more than one asset and picked one for. The
    #: pick is kept as lineage; this count is the flag that it was a pick.
    ambiguous_refs: int = 0
    #: A PENDING asset that has lineage besides its refs (an input naming an
    #: asset outright, or a relationship). If every ref then misses, lineage is
    #: partial, not missing.
    other_lineage: bool = False

    @property
    def gap(self) -> GapCategory | None:
        # PENDING is not a gap yet: nothing has failed until the lookup reports.
        if self.verdict in (Verdict.VALID, Verdict.VALID_NONE, Verdict.PENDING):
            return None
        return self.reason.gap if self.reason else None

    def to_row(self) -> dict[str, Any]:
        reason = self.reason
        return {
            "verdict": self.verdict.value,
            "reasonCode": reason.code if reason else None,
            "reasonCategory": reason.category.value if reason else None,
            "gapCategory": self.gap.value if self.gap else None,
            "expectedBasis": self.basis,
            "customerMessage": reason.customer_message if reason else None,
            "funnelBucket": funnel_bucket(self),
            "appReasonCode": self.app_reason.code if self.app_reason else None,
            "ambiguousRefCount": self.ambiguous_refs,
            "otherLineage": self.other_lineage,
        }


def assess(
    status: LineageStatus, reason: type[LineageReason] | None = None
) -> Assessment:
    """Stage-1 verdict from what the app did.

    Args:
        status: What the app did for the asset.
        reason: Why lineage is missing or partial. For ``PENDING`` it is an
            app-side partial failure carried until the asset is settled.
    """
    if status is LineageStatus.HAS_LINEAGE:
        return Assessment(Verdict.VALID)
    if status is LineageStatus.PARTIAL_LINEAGE:
        return Assessment(Verdict.INVALID, reason or UninstrumentedPath)
    if status is LineageStatus.PENDING:
        return Assessment(Verdict.PENDING, reason)
    reason = reason or UninstrumentedPath
    if reason.expected:
        return Assessment(Verdict.VALID_NONE, reason, basis="by_design")
    return Assessment(Verdict.MISSING, reason)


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


@dataclass
class CoverageCounts:
    """Run totals. PENDING and VALID_NONE stay out of the coverage rate."""

    verdicts: Counter[Verdict] = field(default_factory=Counter)
    gaps: Counter[GapCategory] = field(default_factory=Counter)
    categories: Counter[str] = field(default_factory=Counter)

    def add(self, assessment: Assessment) -> None:
        self.verdicts[assessment.verdict] += 1
        if assessment.verdict in (Verdict.MISSING, Verdict.INVALID):
            gap = assessment.gap
            if gap is not None:
                self.gaps[gap] += 1
            if assessment.reason is not None:
                self.categories[assessment.reason.category.value] += 1

    def extend(self, assessments: Iterable[Assessment]) -> None:
        for assessment in assessments:
            self.add(assessment)

    @property
    def total(self) -> int:
        return sum(self.verdicts.values())

    @property
    def coverage_rate(self) -> float | None:
        """VALID over settled assets that should have lineage; ``None`` if none."""
        settled = (
            self.verdicts[Verdict.VALID]
            + self.verdicts[Verdict.INVALID]
            + self.verdicts[Verdict.MISSING]
        )
        return self.verdicts[Verdict.VALID] / settled if settled else None
