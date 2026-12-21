"""Stage-1 verdicts, settling PENDING with lookup outcomes, and run counts."""

from __future__ import annotations

import pytest

from application_sdk.observability.lineage import (
    Assessment,
    CoverageCounts,
    CustomSqlParserFailure,
    GapCategory,
    LineageStatus,
    NonSqlSource,
    UninstrumentedPath,
    UpstreamIdentityTooSparse,
    UpstreamNotInAtlan,
    Verdict,
    assess,
)
from application_sdk.observability.lineage._lookup import RefOutcome, RefResult, settle

M, X, A = RefOutcome.HIT, RefOutcome.NOT_FOUND, RefResult(RefOutcome.HIT, candidates=2)


def test_has_lineage_is_valid_with_no_gap():
    result = assess(LineageStatus.HAS_LINEAGE)
    assert result.verdict is Verdict.VALID
    assert result.gap is None


def test_missing_takes_the_reason_gap():
    result = assess(LineageStatus.MISSING_LINEAGE, CustomSqlParserFailure)
    assert result.verdict is Verdict.MISSING
    assert result.gap is GapCategory.PROCESSING
    row = result.to_row()
    assert row["reasonCode"] == "CUSTOM_SQL_PARSER_FAILURE"
    assert row["funnelBucket"] == "PARSE_ERROR"


def test_row_has_no_funnel_bucket_when_nothing_failed():
    assert assess(LineageStatus.HAS_LINEAGE).to_row()["funnelBucket"] is None


def test_missing_with_expected_reason_is_valid_none():
    result = assess(LineageStatus.MISSING_LINEAGE, NonSqlSource)
    assert result.verdict is Verdict.VALID_NONE
    assert result.gap is None
    assert result.basis == "by_design"


def test_missing_without_reason_is_uninstrumented():
    result = assess(LineageStatus.MISSING_LINEAGE)
    assert result.reason is UninstrumentedPath
    assert result.gap is None


def test_partial_is_invalid():
    result = assess(LineageStatus.PARTIAL_LINEAGE, UpstreamIdentityTooSparse)
    assert result.verdict is Verdict.INVALID
    assert result.gap is GapCategory.SOURCE


def test_pending_is_not_a_gap_yet():
    # Nothing has failed until the lookup reports, so a query on a gap must not
    # count assets that are only waiting.
    result = assess(LineageStatus.PENDING)
    assert result.verdict is Verdict.PENDING
    assert result.gap is None
    assert result.to_row()["gapCategory"] is None


@pytest.mark.parametrize(
    ("outcomes", "verdict", "reason"),
    [
        ([M, M], Verdict.VALID, None),
        ([X, X], Verdict.MISSING, UpstreamNotInAtlan),
        ([M, X], Verdict.INVALID, UpstreamNotInAtlan),
        ([M, A], Verdict.VALID, None),
        ([A], Verdict.VALID, None),
    ],
)
def test_settle(outcomes, verdict, reason):
    result = settle(assess(LineageStatus.PENDING), outcomes)
    assert result.verdict is verdict
    assert result.reason is reason
    assert result.basis == "lookup"


def test_settle_waits_for_every_ref():
    pending = assess(LineageStatus.PENDING)
    assert settle(pending, [M, None]) is pending
    assert settle(pending, []) is pending


def test_settle_keeps_an_app_side_partial_failure():
    pending = assess(LineageStatus.PENDING, UpstreamIdentityTooSparse)
    result = settle(pending, [M, M])
    assert result.verdict is Verdict.INVALID
    assert result.reason is UpstreamIdentityTooSparse


def test_settle_leaves_settled_assets_alone():
    missing = assess(LineageStatus.MISSING_LINEAGE, CustomSqlParserFailure)
    assert settle(missing, [M]) is missing


def test_coverage_rate_excludes_pending_and_valid_none():
    counts = CoverageCounts()
    counts.extend(
        [
            assess(LineageStatus.HAS_LINEAGE),
            assess(LineageStatus.HAS_LINEAGE),
            assess(LineageStatus.HAS_LINEAGE),
            assess(LineageStatus.MISSING_LINEAGE, CustomSqlParserFailure),
            assess(LineageStatus.MISSING_LINEAGE, NonSqlSource),
            assess(LineageStatus.PENDING),
        ]
    )
    assert counts.total == 6
    assert counts.coverage_rate == 0.75
    assert counts.gaps == {GapCategory.PROCESSING: 1}
    assert counts.categories == {"PARSER_FAILURE": 1}


def test_coverage_rate_is_none_with_nothing_settled():
    counts = CoverageCounts()
    counts.add(Assessment(Verdict.PENDING))
    assert counts.coverage_rate is None


def test_settle_keeps_the_apps_reason_when_the_lookup_takes_the_slot():
    pending = assess(LineageStatus.PENDING, UpstreamIdentityTooSparse)
    result = settle(pending, [RefOutcome.HIT, RefOutcome.NOT_FOUND])
    assert result.verdict is Verdict.INVALID
    assert result.reason is UpstreamNotInAtlan
    assert result.app_reason is UpstreamIdentityTooSparse
    row = result.to_row()
    assert (row["reasonCode"], row["appReasonCode"]) == (
        "UPSTREAM_NOT_IN_ATLAN",
        "UPSTREAM_IDENTITY_TOO_SPARSE",
    )
    assert assess(LineageStatus.HAS_LINEAGE).to_row()["appReasonCode"] is None


def test_an_ambiguous_pick_is_lineage_with_a_count():
    # The lookup picked one of several candidates: the edge exists, so the asset
    # is VALID and the count says how many refs were a pick.
    result = settle(assess(LineageStatus.PENDING), [M, A, A])
    assert (result.verdict, result.reason, result.ambiguous_refs) == (
        Verdict.VALID,
        None,
        2,
    )
    assert result.to_row()["ambiguousRefCount"] == 2
    assert CoverageCounts().coverage_rate is None
    counts = CoverageCounts()
    counts.add(result)
    assert counts.coverage_rate == 1.0


def test_a_miss_still_decides_when_other_refs_were_picks():
    result = settle(assess(LineageStatus.PENDING), [A, X])
    assert (result.verdict, result.reason, result.ambiguous_refs) == (
        Verdict.INVALID,
        UpstreamNotInAtlan,
        1,
    )
    assert settle(assess(LineageStatus.PENDING), [X, X]).ambiguous_refs == 0
    assert assess(LineageStatus.HAS_LINEAGE).to_row()["ambiguousRefCount"] == 0


def test_an_apps_partial_failure_still_decides_when_refs_were_picks():
    pending = assess(LineageStatus.PENDING, UpstreamIdentityTooSparse)
    result = settle(pending, [M, A])
    assert (result.verdict, result.reason, result.ambiguous_refs) == (
        Verdict.INVALID,
        UpstreamIdentityTooSparse,
        1,
    )


def test_the_apps_reason_is_always_in_its_own_slot_once_settled():
    pending = assess(LineageStatus.PENDING, UpstreamIdentityTooSparse)
    for outcomes in ([M, M], [X, X], [M, X], [M, A]):
        row = settle(pending, outcomes).to_row()
        assert row["appReasonCode"] == "UPSTREAM_IDENTITY_TOO_SPARSE", outcomes


def test_refs_that_expected_nothing_leave_other_lineage_as_it_is():
    from dataclasses import replace

    N = RefOutcome.NOT_EXPECTED
    alone = settle(assess(LineageStatus.PENDING), [N, N])
    assert alone.verdict is Verdict.VALID_NONE
    linked = replace(assess(LineageStatus.PENDING), other_lineage=True)
    assert settle(linked, [N]).verdict is Verdict.VALID
    partial = replace(
        assess(LineageStatus.PENDING, UpstreamIdentityTooSparse), other_lineage=True
    )
    settled = settle(partial, [N])
    assert (settled.verdict, settled.reason, settled.app_reason) == (
        Verdict.INVALID,
        UpstreamIdentityTooSparse,
        UpstreamIdentityTooSparse,
    )
    kept = settle(assess(LineageStatus.PENDING, UpstreamIdentityTooSparse), [N])
    assert kept.to_row()["appReasonCode"] == "UPSTREAM_IDENTITY_TOO_SPARSE"
