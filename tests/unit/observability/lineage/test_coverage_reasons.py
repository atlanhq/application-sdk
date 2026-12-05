"""Reasons that reach no row, codes no class declares, and recorded classes."""

from __future__ import annotations

import json

import pytest

from application_sdk.observability.lineage import (
    CoverageRecorder,
    CustomSqlParserFailure,
    NoOpCoverageRecorder,
    ReasonRegistry,
    run_coverage_step,
)
from tests.unit.observability.lineage._step_support import CONN, REGISTRY, SPEC, rows

# -- reasons that reach no row, and codes the registry doesn't know ---------------


def test_a_reason_recorded_under_a_key_no_asset_has_degrades_the_run(
    run_files, tmp_path
):
    clean = run_coverage_step(
        run_files, str(tmp_path / "clean"), SPEC, CoverageRecorder(), REGISTRY
    )
    recorder = CoverageRecorder()
    recorder.missing("not/a/key/in/the/output", CustomSqlParserFailure)
    recorder.partial("another/one", CustomSqlParserFailure)
    recorder.field_missing("another/one", "FIELD_X", 3)
    recorder.note("only/a/note", kind="x")  # no reason: nothing is lost
    summary = run_coverage_step(
        run_files, str(tmp_path / "cov"), SPEC, recorder, REGISTRY
    )
    assert (summary["coverageStatus"], summary["warnings"]) == (
        "DEGRADED",
        ["ORPHAN_RECORDED_KEYS"],
    )
    assert summary["orphanRecordedKeys"] == 2
    assert summary["orphanRecordedAssetKeys"] == 2
    assert summary["orphanRecordedReasons"] == {
        "CUSTOM_SQL_PARSER_FAILURE": 2,
        "FIELD_X": 3,
    }
    # The rows are what they were without those calls.
    assert (clean["coverageStatus"], clean["orphanRecordedKeys"]) == ("OK", 0)
    assert rows(tmp_path / "cov") == rows(tmp_path / "clean")


def test_a_code_the_registry_lacks_degrades_the_run(run_files, tmp_path):
    recorder = CoverageRecorder()
    recorder.missing(f"{CONN}/nothing", "NOT_A_KNOWN_CODE")
    recorder.partial(f"{CONN}/internal", "NOT_A_KNOWN_CODE")
    recorder.missing(f"{CONN}/why", "ANOTHER_ONE")
    recorder.missing(f"{CONN}/why", "ANOTHER_ONE")
    recorder.missing(f"{CONN}/sparse", CustomSqlParserFailure)
    summary = run_coverage_step(
        run_files, str(tmp_path / "cov"), SPEC, recorder, REGISTRY
    )
    assert (summary["coverageStatus"], summary["warnings"]) == (
        "DEGRADED",
        ["UNREGISTERED_REASON_CODES"],
    )
    # Assets per code, not calls.
    assert summary["unregisteredReasonCodes"] == {
        "ANOTHER_ONE": 1,
        "NOT_A_KNOWN_CODE": 2,
    }
    assert summary["orphanRecordedKeys"] == 0


def test_a_saved_recorder_still_reports_its_orphans(run_files, tmp_path):
    recorder = CoverageRecorder()
    recorder.missing("gone", CustomSqlParserFailure)
    path = str(tmp_path / "recorded.json")
    recorder.save(path)
    summary = run_coverage_step(
        run_files, str(tmp_path / "cov"), SPEC, CoverageRecorder.load(path), REGISTRY
    )
    assert summary["orphanRecordedKeys"] == 1


class GetOnly:
    """A recorder that can only answer for a key."""

    def get(self, key: str):
        return None


class BadKeys(GetOnly):
    def reason_keys(self):
        raise RuntimeError("no")


@pytest.mark.parametrize("recorder", [GetOnly(), BadKeys(), NoOpCoverageRecorder()])
def test_a_recorder_that_cannot_list_its_keys_is_not_a_warning(
    recorder, run_files, tmp_path
):
    summary = run_coverage_step(
        run_files, str(tmp_path / "cov"), SPEC, recorder, REGISTRY
    )
    assert (summary["coverageStatus"], summary["warnings"]) == ("OK", [])
    assert summary["orphanRecordedKeys"] == 0


def test_field_reasons_under_a_parent_the_run_lacks_are_counted_not_a_warning(
    run_files, tmp_path
):
    # A field's parent may be out of the run's scope: nothing an asset row
    # should have carried is lost, so the run stays OK.
    recorder = CoverageRecorder()
    recorder.field_missing("a/parent/outside/the/run", "FIELD_X", 4)
    summary = run_coverage_step(
        run_files, str(tmp_path / "cov"), SPEC, recorder, REGISTRY
    )
    assert (summary["coverageStatus"], summary["warnings"]) == ("OK", [])
    assert summary["orphanRecordedKeys"] == 1
    assert summary["orphanRecordedAssetKeys"] == 0
    assert summary["orphanRecordedReasons"] == {"FIELD_X": 4}


# -- a reason class no registry lists resolves to itself --------------------------


class OnlyRecorded(CustomSqlParserFailure):
    """Declared by an app and never put in its registry."""

    code = "ONLY_RECORDED"
    expected = True
    description = "Recorded as a class, listed nowhere"
    customer_message = "Told to the customer"


def _row_for(directory, name: str) -> dict:
    return rows(directory)[name]


def test_a_recorded_class_the_registry_lacks_resolves_to_itself(run_files, tmp_path):
    recorder = CoverageRecorder()
    recorder.missing(f"{CONN}/nothing", OnlyRecorded)
    summary = run_coverage_step(
        run_files, str(tmp_path / "cov"), SPEC, recorder, REGISTRY
    )
    assert (summary["coverageStatus"], summary["warnings"]) == ("OK", [])
    assert summary["unregisteredReasonCodes"] == {}
    row = _row_for(tmp_path / "cov", "nothing")
    assert (row["verdict"], row["reasonCode"], row["reasonCategory"]) == (
        "VALID_NONE",
        "ONLY_RECORDED",
        "PARSER_FAILURE",
    )
    assert row["customerMessage"] == "Told to the customer"
    assert "recordedCode" not in row


def test_a_recorded_class_survives_a_save_and_a_load(run_files, tmp_path):
    recorder = CoverageRecorder()
    recorder.missing(f"{CONN}/nothing", OnlyRecorded)
    path = str(tmp_path / "recorded.json")
    recorder.save(path)
    direct = run_coverage_step(
        run_files, str(tmp_path / "direct"), SPEC, recorder, REGISTRY
    )
    loaded = run_coverage_step(
        run_files, str(tmp_path / "loaded"), SPEC, CoverageRecorder.load(path), REGISTRY
    )
    assert loaded["coverageStatus"] == direct["coverageStatus"] == "OK"
    assert rows(tmp_path / "loaded") == rows(tmp_path / "direct")


def test_the_registry_wins_over_the_recorded_class(run_files, tmp_path):
    # An app's restatement in its registry is what the row reads, whatever
    # class the call site happened to pass.
    class Restated(CustomSqlParserFailure):
        code = "CUSTOM_SQL_PARSER_FAILURE"
        customer_message = "The app's own wording"

    recorder = CoverageRecorder()
    recorder.missing(f"{CONN}/nothing", CustomSqlParserFailure)
    run_coverage_step(
        run_files, str(tmp_path / "cov"), SPEC, recorder, ReasonRegistry([Restated])
    )
    assert (
        _row_for(tmp_path / "cov", "nothing")["customerMessage"]
        == "The app's own wording"
    )


@pytest.mark.parametrize(
    "saved",
    [None, "text", {}, {"category": "NOT_A_CATEGORY"}, {"category": 3, "gap": "X"}],
)
def test_a_saved_definition_that_cannot_be_rebuilt_reads_as_unregistered(
    saved, run_files, tmp_path
):
    path = tmp_path / "recorded.json"
    path.write_text(
        json.dumps(
            {
                "reasons": {"ONLY_RECORDED": saved},
                "keys": {f"{CONN}/nothing": {"missing": ["ONLY_RECORDED"]}},
            }
        )
    )
    summary = run_coverage_step(
        run_files,
        str(tmp_path / "cov"),
        SPEC,
        CoverageRecorder.load(str(path)),
        REGISTRY,
    )
    assert summary["warnings"] == ["UNREGISTERED_REASON_CODES"]
    assert _row_for(tmp_path / "cov", "nothing")["reasonCode"] == "UNINSTRUMENTED_PATH"


def test_a_recorder_whose_class_lookup_fails_falls_back_to_the_registry(
    run_files, tmp_path
):
    class Broken(CoverageRecorder):
        def reason_class(self, code):
            raise RuntimeError("no")

    recorder = Broken()
    recorder.missing(f"{CONN}/nothing", OnlyRecorded)
    summary = run_coverage_step(
        run_files, str(tmp_path / "cov"), SPEC, recorder, REGISTRY
    )
    assert summary["warnings"] == ["UNREGISTERED_REASON_CODES"]
