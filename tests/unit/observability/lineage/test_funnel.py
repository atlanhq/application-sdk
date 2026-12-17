from __future__ import annotations

from application_sdk.observability.lineage import Assessment, Verdict
from application_sdk.observability.lineage._funnel import (
    _BY_CATEGORY as FUNNEL_BY_CATEGORY,
)
from application_sdk.observability.lineage._funnel import (
    FunnelBucket,
    funnel_bucket,
)
from application_sdk.observability.lineage._lookup import RefOutcome, settle
from application_sdk.observability.lineage.taxonomy import (
    BiDefinitionUnavailable,
    BiReferenceAmbiguous,
    BiReferenceUnresolved,
    BiUpstreamExcludedByFilter,
    BiUpstreamNotExtracted,
    CustomSqlParserFailure,
    EdgeBuildFailed,
    GapCategory,
    LineageDisabledBySetting,
    NonSqlSource,
    ReasonCategory,
    TemplatedSqlUnresolved,
    UpstreamNotInAtlan,
)


def test_every_category_has_a_funnel_entry():
    assert set(FUNNEL_BY_CATEGORY) == set(ReasonCategory)


def test_no_bucket_while_valid_or_pending():
    assert funnel_bucket(Assessment(Verdict.VALID)) is None
    assert funnel_bucket(Assessment(Verdict.PENDING)) is None


def test_expected_none_is_an_expectation_bucket():
    assert (
        funnel_bucket(Assessment(Verdict.VALID_NONE, NonSqlSource))
        == FunnelBucket.EXPECTATION_MISMATCH
    )


def test_parser_failure_maps_to_parse_error():
    assert (
        funnel_bucket(Assessment(Verdict.MISSING, CustomSqlParserFailure))
        == FunnelBucket.PARSE_ERROR
    )


def test_lookup_miss_buckets_only_when_nothing_resolved():
    assert (
        funnel_bucket(Assessment(Verdict.MISSING, UpstreamNotInAtlan))
        == FunnelBucket.LOOKUP_ALL_SOURCES
    )
    assert funnel_bucket(Assessment(Verdict.INVALID, UpstreamNotInAtlan)) is None


def test_reason_can_override_its_category_bucket():
    class SomeQueriesNotParsed(CustomSqlParserFailure):
        code = "TEST_SOME_QUERIES_NOT_PARSED"
        funnel = FunnelBucket.PARTIAL_PARSE

    assert (
        funnel_bucket(Assessment(Verdict.INVALID, SomeQueriesNotParsed))
        == FunnelBucket.PARTIAL_PARSE
    )


def test_an_empty_override_means_no_bucket():
    class AppViewPickAmbiguous(BiReferenceAmbiguous):
        code = "TEST_VIEW_PICK_AMBIGUOUS"

    assert funnel_bucket(Assessment(Verdict.INVALID, BiReferenceAmbiguous)) is None
    assert funnel_bucket(Assessment(Verdict.INVALID, AppViewPickAmbiguous)) is None


def test_bi_internal_sub_reasons():
    assert BiUpstreamExcludedByFilter.verdict() is Verdict.VALID_NONE
    assert LineageDisabledBySetting.verdict() is Verdict.VALID_NONE
    assert BiUpstreamNotExtracted.gap is GapCategory.SOURCE
    assert BiDefinitionUnavailable.gap is GapCategory.SOURCE
    assert BiReferenceUnresolved.gap is GapCategory.PROCESSING
    assert (
        funnel_bucket(Assessment(Verdict.MISSING, BiUpstreamNotExtracted))
        == FunnelBucket.NOT_EXTRACTED
    )
    assert (
        funnel_bucket(Assessment(Verdict.MISSING, EdgeBuildFailed))
        == FunnelBucket.PROCESS_NOT_CREATED
    )
    assert (
        funnel_bucket(Assessment(Verdict.MISSING, TemplatedSqlUnresolved))
        == FunnelBucket.SOURCE_SPECIFIC
    )


def test_settle_ignores_refs_not_expected_to_resolve():
    pending = Assessment(Verdict.PENDING)
    mixed = [RefOutcome.HIT, RefOutcome.NOT_EXPECTED, RefOutcome.NOT_EXPECTED]
    assert settle(pending, mixed).verdict is Verdict.VALID


def test_settle_with_only_not_expected_refs_expects_no_lineage():
    settled = settle(Assessment(Verdict.PENDING), [RefOutcome.NOT_EXPECTED])
    assert settled.verdict is Verdict.VALID_NONE
    assert settled.reason is NonSqlSource


def test_settle_still_waits_for_unreported_refs():
    pending = Assessment(Verdict.PENDING)
    assert settle(pending, [RefOutcome.NOT_EXPECTED, None]).verdict is Verdict.PENDING


def test_settle_names_a_filtered_miss_when_every_miss_is_one():
    from application_sdk.observability.lineage import UpstreamFiltered

    pending = Assessment(Verdict.PENDING)
    settled = settle(pending, [RefOutcome.FILTERED])
    assert (settled.verdict, settled.reason) == (
        Verdict.MISSING,
        UpstreamFiltered,
    )
    assert settled.gap.value == "PROCESSING"
    partial = settle(pending, [RefOutcome.HIT, RefOutcome.FILTERED])
    assert (partial.verdict, partial.reason) == (
        Verdict.INVALID,
        UpstreamFiltered,
    )


def test_a_plain_miss_outranks_a_filtered_one():
    pending = Assessment(Verdict.PENDING)
    settled = settle(pending, [RefOutcome.NOT_FOUND, RefOutcome.FILTERED])
    assert (settled.verdict, settled.reason) == (Verdict.MISSING, UpstreamNotInAtlan)


def test_no_matching_connection_reads_as_not_in_atlan():
    pending = Assessment(Verdict.PENDING)
    settled = settle(pending, [RefOutcome.NO_MATCHING_CONNECTION, RefOutcome.FILTERED])
    assert (settled.verdict, settled.reason) == (Verdict.MISSING, UpstreamNotInAtlan)


def test_bucket_values_are_stable_codes_not_label_text():
    # The values are written to rows in tenants' stores. The label a team shows
    # for a code can change; the code can't.
    assert {bucket.value for bucket in FunnelBucket} == {
        "PARSE_ERROR",
        "PARTIAL_PARSE",
        "NOT_EXTRACTED",
        "LOOKUP_ALL_SOURCES",
        "SOURCE_SPECIFIC",
        "PROCESS_NOT_CREATED",
        "EXPECTATION_MISMATCH",
        "NOT_PUBLISHED",
    }
    row = Assessment(Verdict.MISSING, CustomSqlParserFailure).to_row()
    assert row["funnelBucket"] == "PARSE_ERROR"


def test_an_override_that_is_not_a_bucket_code_is_ignored():
    class LabelText(CustomSqlParserFailure):
        code = "TEST_LABEL_TEXT_OVERRIDE"
        funnel = "Parse error but in words"

    class Code(CustomSqlParserFailure):
        code = "TEST_CODE_OVERRIDE"
        funnel = "PARTIAL_PARSE"

    assert (
        funnel_bucket(Assessment(Verdict.MISSING, LabelText))
        == FunnelBucket.PARSE_ERROR
    )
    assert funnel_bucket(Assessment(Verdict.MISSING, Code)) == "PARTIAL_PARSE"
