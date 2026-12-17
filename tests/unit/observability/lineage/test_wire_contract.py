"""Values other repos read. See docs/standards/cross-repo-contracts.md.

- the asset row keys: support's tooling and each app's lakehouse mapping;
- the outcome event keys: ClickHouse queries over the fleet;
- the identity hash input is pinned in test_identity.py.

A failure here means a consumer outside this repo breaks. Change the entry in
the standard and bump ``LEDGER_VERSION`` with any change to the row keys.
"""

from __future__ import annotations

import inspect
import json
from pathlib import Path

import application_sdk.observability.lineage as lineage
from application_sdk.observability.lineage import (
    AssetRule,
    CoverageRecorder,
    CoverageSpec,
    CustomSqlParserFailure,
    LineageReason,
    ReasonRegistry,
    run_coverage_step,
)
from application_sdk.observability.lineage.run import (
    ASSETS_FILE,
    LEDGER_VERSION,
    REFS_FILE,
    SUMMARY_FILE,
)
from application_sdk.observability.logger_adaptor import LINEAGE_COVERAGE_KEYS

ALWAYS = {
    "ambiguousRefCount",
    "appReasonCode",
    "assetKey",
    "assetType",
    "columnRefCount",
    "concreteInputCount",
    "crossSourceInputCount",
    "customerMessage",
    "expectedBasis",
    "fieldsPending",
    "fieldsTotal",
    "fieldsWithLineage",
    "funnelBucket",
    "gapCategory",
    "hasLineage",
    "inputCount",
    "lineageKind",
    "name",
    "otherLineage",
    "processCount",
    "processQualifiedName",
    "qualifiedName",
    "reasonCategory",
    "reasonCode",
    "refConnectors",
    "refCount",
    "resolvableColumnRefCount",
    "resolvableRefCount",
    "verdict",
}
WHEN_RECORDED = {
    "attributes",
    "entityAttributes",
    "failedAttempts",
    "fieldReasons",
    "partialFailures",
    "reasonDetails",
    "recordedCode",
    "unusable",
}
REF_ROW = {
    "componentsHash",
    "components",
    "expected",
    "identityVersion",
    "matchTypeNames",
    "noMatchAction",
    "processQualifiedName",
    "qualifiedName",
}
OUTCOME = {
    "app_name",
    "lineage_assets_total",
    "lineage_coverage_rate",
    "lineage_coverage_status",
    "lineage_coverage_summary",
    "lineage_invalid",
    "lineage_missing",
    "lineage_pending",
    "lineage_valid",
    "lineage_valid_none",
}


def _run(tmp_path: Path) -> tuple[dict, list[dict], list[dict]]:
    records = [
        {"typeName": "T", "attributes": {"qualifiedName": "c/a", "name": "a", "k": 1}},
        {"typeName": "T", "attributes": {"qualifiedName": "c/b", "name": "b"}},
        {
            "typeName": "Process",
            "attributes": {
                "qualifiedName": "c/p",
                "outputs": [{"uniqueAttributes": {"qualifiedName": "c/a"}}],
                "inputs": [
                    {
                        "typeName": "Table",
                        "attributes": {
                            "arsIdentity": {"components": {"connectorType": "x"}}
                        },
                    }
                ],
            },
        },
    ]
    path = tmp_path / "out.json"
    path.write_text("".join(json.dumps(r) + "\n" for r in records))
    recorder = CoverageRecorder()
    recorder.missing("c/a", CustomSqlParserFailure, {"line": 1})
    recorder.missing("c/b", "NOT_A_KNOWN_CODE")
    recorder.partial("c/a", CustomSqlParserFailure)
    recorder.unusable("c/b", "NOT_A_KNOWN_CODE")
    recorder.note("c/a", kind="x")
    recorder.field_missing("c/a", "F")
    spec = CoverageSpec(
        app_name="example-app", assets=(AssetRule("T", keep_attributes=("k",)),)
    )
    out = tmp_path / "cov"
    summary = run_coverage_step([str(path)], str(out), spec, recorder, ReasonRegistry())
    assets = [json.loads(x) for x in (out / ASSETS_FILE).read_text().splitlines()]
    refs = [json.loads(x) for x in (out / REFS_FILE).read_text().splitlines()]
    return summary, assets, refs


def test_file_names_and_ledger_version():
    assert (ASSETS_FILE, REFS_FILE, SUMMARY_FILE) == (
        "lineage-coverage-assets.json",
        "lineage-coverage-refs.json",
        "lineage-coverage.json",
    )
    # Bump with any change to ALWAYS, WHEN_RECORDED or what a key means.
    assert LEDGER_VERSION == 9


def test_asset_row_keys(tmp_path):
    _, assets, _ = _run(tmp_path)
    seen: set[str] = set()
    for row in assets:
        assert ALWAYS <= set(row)
        seen |= set(row)
    assert seen == ALWAYS | WHEN_RECORDED


def test_ref_row_keys(tmp_path):
    _, _, refs = _run(tmp_path)
    assert refs and all(set(row) == REF_ROW for row in refs)


def test_outcome_event_keys(tmp_path):
    summary, _, _ = _run(tmp_path)
    assert set(summary["outcome"]) == OUTCOME
    # Every key but app_name (already known to the log pipeline) is allowed
    # through to OTLP, or the event reaches ClickHouse without it.
    assert OUTCOME - {"app_name"} == set(LINEAGE_COVERAGE_KEYS)


def test_summary_keys(tmp_path):
    summary, _, _ = _run(tmp_path)
    assert set(summary) == {
        "appName",
        "ledgerVersion",
        "coverageStatus",
        "recorderError",
        "recorderSkippedCalls",
        "refineErrors",
        "recorderUnreadableParts",
        "recorderPartsMissing",
        "orphanRecordedKeys",
        "orphanRecordedAssetKeys",
        "orphanRecordedReasons",
        "unregisteredReasonCodes",
        "warnings",
        "run",
        "totals",
        "verdicts",
        "byType",
        "byKind",
        "gaps",
        "categories",
        "read",
        "outcome",
    }
    assert set(summary["totals"]) == {
        "assets",
        "withLineage",
        "refs",
        "resolvableRefs",
        "coverageRate",
        "coverageRateByKind",
    }
    # The kinds a row's lineageKind can hold; "UNKNOWN" is the summary's key
    # for a row with none.
    assert {k.value for k in lineage.LineageKind} == {"RELATIONSHIP", "CROSS_SOURCE"}
    assert set(summary["read"]) == {
        "files",
        "entities",
        "processes",
        "columnProcesses",
        "unreadableLines",
        "recordsWithoutIdentity",
        "processOutputsWithoutAnAsset",
        "processOutputsWithoutAnEntity",
    }


def test_status_values(tmp_path):
    summary, _, _ = _run(tmp_path)
    assert summary["coverageStatus"] in ("OK", "DEGRADED")
    failed = run_coverage_step(
        ["/nonexistent/out.json"],
        str(tmp_path / "f"),
        CoverageSpec(app_name="example-app", assets=()),
        CoverageRecorder(),
        ReasonRegistry(),
    )
    assert failed["coverageStatus"] == "FAILED"
    assert set(failed["outcome"]) == OUTCOME


def test_reasons_that_expect_no_lineage():
    # A reason with expected=True turns MISSING into VALID_NONE and drops the
    # asset from the coverage rate. Adding one changes every app's rate.
    expected = {
        reason.code
        for reason in vars(lineage).values()
        if inspect.isclass(reason)
        and issubclass(reason, LineageReason)
        and reason.expected
    }
    assert expected == {
        "BI_UPSTREAM_EXCLUDED_BY_FILTER",
        "LINEAGE_DISABLED_BY_SETTING",
        "NON_SQL_SOURCE",
    }
