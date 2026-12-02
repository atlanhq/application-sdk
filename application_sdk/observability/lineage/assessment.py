"""Per-asset verdicts and run counts.

Two stages decide an asset's lineage. The app (stage 1) knows whether it built
lineage, why not, or that it handed refs to the asset lookup. The lookup
(stage 2) knows what happened to each ref. :func:`assess` covers stage 1.
Folding the lookup's outcomes into a PENDING asset is not public yet: the
lookup does not report per ref, so that code is in the private ``_lookup``
module until its shape is agreed with the lookup's owners (ADR-0024).
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from application_sdk.observability.lineage._funnel import funnel_bucket
from application_sdk.observability.lineage.taxonomy import (
    GapCategory,
    LineageReason,
    UninstrumentedPath,
    Verdict,
)

__all__ = [
    "Assessment",
    "CoverageCounts",
    "LineageStatus",
    "assess",
]


class LineageStatus(StrEnum):
    """What the app itself did for an asset. Same values as application-sdk#2204."""

    HAS_LINEAGE = "HAS_LINEAGE"
    PARTIAL_LINEAGE = "PARTIAL_LINEAGE"
    MISSING_LINEAGE = "MISSING_LINEAGE"
    PENDING = "PENDING"
    """The app emitted refs the asset lookup must resolve."""


@dataclass(frozen=True)
class Assessment:
    """One asset's verdict and, when lineage is missing or partial, why."""

    verdict: Verdict
    reason: type[LineageReason] | None = None
    basis: str = "default"
    #: The app's own partial-failure reason, kept when the lookup's outcome
    #: takes the ``reason`` slot. Provisional: only the private settle step
    #: sets it (ADR-0024).
    app_reason: type[LineageReason] | None = None
    #: Refs the lookup matched to more than one asset and picked one for. The
    #: pick is kept as lineage; this count is the flag that it was a pick.
    #: Provisional: only the private settle step sets it (ADR-0024).
    ambiguous_refs: int = 0
    #: A PENDING asset that has lineage besides its refs (an input naming an
    #: asset outright). If every ref then misses, lineage is partial, not
    #: missing.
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


def _rate(verdicts: Counter[Verdict]) -> float | None:
    """VALID over settled assets that should have lineage; ``None`` if none."""
    settled = (
        verdicts[Verdict.VALID] + verdicts[Verdict.INVALID] + verdicts[Verdict.MISSING]
    )
    return verdicts[Verdict.VALID] / settled if settled else None


#: The ``by_kind`` key for an asset whose lineage kind is not known.
UNKNOWN_KIND = "UNKNOWN"


@dataclass
class CoverageCounts:
    """Run totals. PENDING and VALID_NONE stay out of the coverage rate."""

    verdicts: Counter[Verdict] = field(default_factory=Counter)
    gaps: Counter[GapCategory] = field(default_factory=Counter)
    categories: Counter[str] = field(default_factory=Counter)
    #: Verdicts per lineage kind (relationship, cross-source, unknown). One
    #: rate over both hides which kind is missing.
    kinds: dict[str, Counter[Verdict]] = field(default_factory=dict)

    def add(self, assessment: Assessment, kind: object = None) -> None:
        self.verdicts[assessment.verdict] += 1
        # A caller may pass the enum member: the key is always its plain value.
        key = str(getattr(kind, "value", kind) or UNKNOWN_KIND)
        self.kinds.setdefault(key, Counter())[assessment.verdict] += 1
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
        return _rate(self.verdicts)

    @property
    def by_kind(self) -> dict[str, dict[str, int]]:
        """Verdict counts per lineage kind, as plain values for a summary."""
        return {
            kind: {v.value: n for v, n in sorted(verdicts.items())}
            for kind, verdicts in sorted(self.kinds.items())
        }

    @property
    def coverage_rate_by_kind(self) -> dict[str, float | None]:
        """:attr:`coverage_rate` within each lineage kind."""
        return {kind: _rate(verdicts) for kind, verdicts in sorted(self.kinds.items())}
