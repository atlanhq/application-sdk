"""Which stage of the lineage funnel a verdict falls in. Private for now.

The stages follow the label support puts on a closed lineage ticket, and have
been checked against few tickets. Until the mapping is calibrated this module
is private, so the stages can change without a deprecation cycle (ADR-0024).
Rows still carry the stage as ``funnelBucket``; treat its values as provisional.

Support closes each lineage ticket with one ``lineage-funnel`` label. Giving
every verdict the same stage lets run-time counts be compared with closed
tickets (calibration). The SDK owns the stage as a closed set of stable codes
(:class:`FunnelBucket`), written to the row as ``funnelBucket``. The label text
a team shows for a code is theirs to own and rename; it is not in the SDK.

The stage comes from the reason's category; a few verdicts refine it, and some
combinations have no stage yet (``None``), which is reported as a gap rather
than forced into a near fit.
"""

from __future__ import annotations

import contextlib
from enum import StrEnum
from typing import TYPE_CHECKING

from application_sdk.observability.lineage.taxonomy import ReasonCategory, Verdict

if TYPE_CHECKING:
    from application_sdk.observability.lineage.assessment import Assessment

__all__ = ["FunnelBucket", "funnel_bucket"]


class FunnelBucket(StrEnum):
    """Funnel stages. Values are written to rows: add members, never rename."""

    PARSE_ERROR = "PARSE_ERROR"
    PARTIAL_PARSE = "PARTIAL_PARSE"
    """The dataflow was too complex for the parser: some of it parsed."""
    NOT_EXTRACTED = "NOT_EXTRACTED"
    """Assets or query history were not extracted."""
    LOOKUP_ALL_SOURCES = "LOOKUP_ALL_SOURCES"
    """No source table resolved in the asset lookup."""
    SOURCE_SPECIFIC = "SOURCE_SPECIFIC"
    """Lineage derivation that is particular to the source."""
    PROCESS_NOT_CREATED = "PROCESS_NOT_CREATED"
    EXPECTATION_MISMATCH = "EXPECTATION_MISMATCH"
    """Lineage is not expected by design; the product's behaviour was the surprise."""
    NOT_PUBLISHED = "NOT_PUBLISHED"
    """Built by the app, not processed by publish."""


_BY_CATEGORY: dict[ReasonCategory, FunnelBucket | None] = {
    ReasonCategory.PARSER_FAILURE: FunnelBucket.PARSE_ERROR,
    ReasonCategory.ASSET_NOT_FOUND: FunnelBucket.NOT_EXTRACTED,
    ReasonCategory.LOOKUP_MISS: FunnelBucket.LOOKUP_ALL_SOURCES,
    ReasonCategory.UNSUPPORTED_SOURCE_FEATURE: FunnelBucket.SOURCE_SPECIFIC,
    ReasonCategory.MISSING_METADATA: FunnelBucket.SOURCE_SPECIFIC,
    ReasonCategory.NO_UPSTREAM_DATA: FunnelBucket.SOURCE_SPECIFIC,
    ReasonCategory.NO_SEARCHABLE_DIALECT: FunnelBucket.SOURCE_SPECIFIC,
    ReasonCategory.PROCESS_MAPPING_FAILURE: FunnelBucket.PROCESS_NOT_CREATED,
    ReasonCategory.CONNECTOR_LIMITATION: FunnelBucket.EXPECTATION_MISMATCH,
    # No stage: not a lineage failure, or nothing known about it.
    ReasonCategory.RELATIONSHIP_FALLBACK: None,
    ReasonCategory.OBSERVABILITY_DISABLED: None,
    ReasonCategory.UNINSTRUMENTED_PATH: None,
}
"""Default stage per category. Every category must appear (tested)."""


def funnel_bucket(assessment: Assessment) -> str | None:
    """The funnel stage (a :class:`FunnelBucket` value) for one asset's verdict,
    or ``None``.

    - VALID and PENDING have no bucket: nothing failed (yet).
    - VALID_NONE (lineage not expected by design) is a product expectation.
    - A lookup miss that left some upstreams in place (INVALID) has no bucket:
      the funnel's lookup bucket means *no* source table resolved.
    - A reason may override its category's bucket with a ``funnel`` ClassVar;
      ``""`` means no bucket.
    """
    verdict = assessment.verdict
    if verdict in (Verdict.VALID, Verdict.PENDING):
        return None
    if verdict is Verdict.VALID_NONE:
        return FunnelBucket.EXPECTATION_MISMATCH.value
    reason = assessment.reason
    if reason is None:
        return None
    override = getattr(reason, "funnel", None)
    if override == "":
        return None
    if override is not None:
        # Only a FunnelBucket code is written; anything else an app set (label
        # text, say) is ignored in favour of the category's stage.
        with contextlib.suppress(ValueError):
            return FunnelBucket(str(override)).value
    bucket = _BY_CATEGORY.get(reason.category)
    if bucket is FunnelBucket.LOOKUP_ALL_SOURCES and verdict is Verdict.INVALID:
        return None
    return bucket.value if bucket else None
