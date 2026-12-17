"""The shared coverage machinery: guard, recorder, output reader, coverage step."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from application_sdk.observability.lineage import (
    AssetRule,
    CoverageGuard,
    CoverageRecorder,
    CoverageSpec,
    CustomSqlParserFailure,
    NonSqlSource,
    NoOpCoverageRecorder,
    NoUpstreamData,
    UpstreamIdentityTooSparse,
    components_hash,
    create_recorder,
    read_run_output,
    run_coverage_step,
)
from application_sdk.observability.lineage.run import (
    ASSETS_FILE,
    REFS_FILE,
    SUMMARY_FILE,
)
from tests.unit.observability.lineage._step_support import (
    CONN,
    REGISTRY,
    SPEC,
    entity,
    link,
    process,
    ref,
    rows,
    write,
)


def test_rows_come_from_the_output_and_the_recorder(run_files, tmp_path):
    recorder = CoverageRecorder()
    recorder.missing(f"{CONN}/why", CustomSqlParserFailure, {"line": 3})
    recorder.missing(f"{CONN}/why", UpstreamIdentityTooSparse)  # a later fallback
    recorder.missing(f"{CONN}/pending", CustomSqlParserFailure)  # another path built it
    recorder.unusable(f"{CONN}/fallback", CustomSqlParserFailure)
    recorder.partial(f"{CONN}/sparse", UpstreamIdentityTooSparse)
    recorder.note(f"{CONN}/pending", kind="published", skipped=None)
    recorder.field_missing(f"{CONN}/pending", "FIELD_X", 2)
    out = tmp_path / "cov"

    summary = run_coverage_step(run_files, str(out), SPEC, recorder, REGISTRY)

    assert summary["coverageStatus"] == "OK"
    got = rows(out)
    verdicts = {name: (r["verdict"], r["reasonCode"]) for name, r in got.items()}
    assert verdicts == {
        "pending": ("PENDING", None),
        "internal": ("VALID", None),
        "nothing": ("MISSING", "UNINSTRUMENTED_PATH"),
        "why": ("MISSING", "CUSTOM_SQL_PARSER_FAILURE"),
        "generic": ("MISSING", "GENERIC_CONNECTION_TYPE"),
        "file": ("VALID_NONE", "NON_SQL_SOURCE"),
        "system": ("VALID_NONE", "NON_SQL_SOURCE"),
        "fallback": ("MISSING", "CUSTOM_SQL_PARSER_FAILURE"),
        "sparse": ("PENDING", "UPSTREAM_IDENTITY_TOO_SPARSE"),
        "report": ("MISSING", "UNINSTRUMENTED_PATH"),
        # A relationship with no Process is hierarchy, not lineage: "linked"
        # names a dataset and "book" is named by one, and neither has a Process.
        "linked": ("MISSING", "UNINSTRUMENTED_PATH"),
        "book": ("MISSING", "UNINSTRUMENTED_PATH"),
        "empty-book": ("MISSING", "UNINSTRUMENTED_PATH"),
    }
    pending = got["pending"]
    assert (pending["refCount"], pending["resolvableRefCount"]) == (2, 2)
    assert pending["processQualifiedName"] == f"{CONN}/p1"
    assert pending["refConnectors"] == ["snowflake"]
    assert pending["inputCount"] == 2 and got["internal"]["inputCount"] == 1
    assert (pending["columnRefCount"], pending["resolvableColumnRefCount"]) == (1, 1)
    assert summary["totals"]["withLineage"] == 7
    assert summary["totals"]["resolvableRefs"] == 4
    assert (
        pending["fieldsTotal"],
        pending["fieldsWithLineage"],
        pending["fieldsPending"],
    ) == (3, 2, 1)
    assert pending["failedAttempts"] == ["CUSTOM_SQL_PARSER_FAILURE"]
    assert got["why"]["failedAttempts"] == [
        "CUSTOM_SQL_PARSER_FAILURE",
        "UPSTREAM_IDENTITY_TOO_SPARSE",
    ]
    assert pending["attributes"] == {"kind": "published"}
    assert pending["entityAttributes"] == {"kind": "extract"}
    assert "entityAttributes" not in got["why"]
    assert pending["fieldReasons"] == {"FIELD_X": 2}
    assert got["why"]["reasonDetails"] == {"CUSTOM_SQL_PARSER_FAILURE": {"line": 3}}
    # A field that names its parent in an attribute is counted there.
    assert (got["linked"]["fieldsTotal"], got["linked"]["fieldsWithLineage"]) == (1, 1)
    assert summary["read"]["unreadableLines"] == 0
    assert summary["read"]["processOutputsWithoutAnAsset"] == 1
    assert summary["verdicts"] == {
        "MISSING": 8,
        "PENDING": 2,
        "VALID": 1,
        "VALID_NONE": 2,
    }
    assert summary["outcome"]["lineage_assets_total"] == 13

    refs = [json.loads(x) for x in (out / REFS_FILE).read_text().splitlines()]
    mine = [r for r in refs if r["qualifiedName"] == f"{CONN}/pending"]
    assert {r["componentsHash"] for r in mine} == {
        components_hash(ref(table=t)["attributes"]["arsIdentity"]["components"])
        for t in ("A", "B")
    }
    assert [r["expected"] for r in refs if r["qualifiedName"].endswith("/file")] == [
        False
    ]


def test_an_incomplete_copy_of_the_output_is_degraded_not_ok(run_files, tmp_path):
    # The Process file is there but the entity files are not: every Process
    # names an output no entity file contains, so rows would undercount.
    only_processes = [p for p in run_files if "resolvable" in p]
    summary = run_coverage_step(
        only_processes, str(tmp_path / "cov"), SPEC, CoverageRecorder(), REGISTRY
    )
    assert summary["coverageStatus"] == "DEGRADED"
    assert summary["warnings"] == ["PROCESS_OUTPUTS_WITHOUT_AN_ENTITY"]
    assert summary["read"]["processOutputsWithoutAnEntity"] == 8
    assert summary["totals"]["assets"] == 0


def test_an_output_of_an_undeclared_type_is_not_a_warning(run_files, tmp_path):
    summary = run_coverage_step(
        run_files, str(tmp_path / "cov"), SPEC, CoverageRecorder(), REGISTRY
    )
    # "ignored" is a BiFolder: an entity exists, the app just didn't declare it.
    assert summary["read"]["processOutputsWithoutAnAsset"] == 1
    assert summary["read"]["processOutputsWithoutAnEntity"] == 0
    assert (summary["coverageStatus"], summary["warnings"]) == ("OK", [])


def test_a_partial_failure_explains_an_asset_with_no_lineage(run_files, tmp_path):
    recorder = CoverageRecorder()
    recorder.partial(f"{CONN}/nothing", UpstreamIdentityTooSparse)
    run_coverage_step(run_files, str(tmp_path / "cov"), SPEC, recorder, REGISTRY)
    row = rows(tmp_path / "cov")["nothing"]
    assert (row["verdict"], row["reasonCode"]) == (
        "MISSING",
        "UPSTREAM_IDENTITY_TOO_SPARSE",
    )


def test_an_app_can_key_its_recorder_by_its_own_id(run_files, tmp_path):
    spec = CoverageSpec(
        app_name="bi",
        assets=SPEC.assets,
        key_for=lambda type_name, qn: qn.rsplit("/", 1)[-1],
    )
    recorder = CoverageRecorder()
    recorder.missing("why", "CUSTOM_SQL_PARSER_FAILURE")
    recorder.missing("nothing", "NOT_A_KNOWN_CODE")
    run_coverage_step(run_files, str(tmp_path / "cov"), spec, recorder, REGISTRY)
    got = rows(tmp_path / "cov")
    assert got["why"]["reasonCode"] == "CUSTOM_SQL_PARSER_FAILURE"
    # An unknown code is never counted as covered, and stays visible.
    assert got["nothing"]["reasonCode"] == "UNINSTRUMENTED_PATH"
    assert got["nothing"]["recordedCode"] == "NOT_A_KNOWN_CODE"


def test_coverage_off_holds_nothing_and_still_reads_the_output(run_files, tmp_path):
    recorder = create_recorder(False)
    assert isinstance(recorder, NoOpCoverageRecorder)
    recorder.missing("k", CustomSqlParserFailure)
    recorder.note("k", a=1)
    assert recorder.get("k") is None and recorder.recorded_keys == 0
    summary = run_coverage_step(
        run_files, str(tmp_path / "cov"), SPEC, recorder, REGISTRY
    )
    assert summary["coverageStatus"] == "OK"
    assert rows(tmp_path / "cov")["why"]["reasonCode"] == "UNINSTRUMENTED_PATH"


def test_an_empty_recorder_is_truthy():
    # App code writes ``tracker or NoOp()``; an empty recorder must survive it.
    assert CoverageRecorder() and NoOpCoverageRecorder()
    assert CoverageRecorder().recorded_keys == 0


def test_a_saved_recorder_gives_the_same_rows(run_files, tmp_path):
    recorder = CoverageRecorder()
    recorder.missing(f"{CONN}/why", CustomSqlParserFailure, {"line": 3})
    recorder.unusable(f"{CONN}/fallback", CustomSqlParserFailure)
    recorder.partial(f"{CONN}/sparse", UpstreamIdentityTooSparse)
    recorder.note(f"{CONN}/pending", kind="published", when={1, 2})
    recorder.field_missing(f"{CONN}/pending", "FIELD_X", 2)
    recorder.save(str(tmp_path / "state" / "recorded.json"))
    assert recorder.error is None
    loaded = CoverageRecorder.load(str(tmp_path / "state" / "recorded.json"))
    loaded.missing("late", CustomSqlParserFailure)  # read-only
    assert loaded.get("late") is None

    run_coverage_step(run_files, str(tmp_path / "a"), SPEC, recorder, REGISTRY)
    run_coverage_step(run_files, str(tmp_path / "b"), SPEC, loaded, REGISTRY)
    a, b = rows(tmp_path / "a"), rows(tmp_path / "b")
    # A value JSON can't hold is written as text, not a failed run.
    assert a["pending"]["attributes"].pop("when") == "{1, 2}"
    assert b["pending"]["attributes"].pop("when") == "{1, 2}"
    assert a == b


def test_saving_never_raises_and_a_stopped_recorder_stays_degraded(tmp_path, run_files):
    recorder = CoverageRecorder()
    (tmp_path / "blocked").write_text("a file")
    recorder.save(str(tmp_path / "blocked" / "recorded.json"))
    assert recorder.error in ("NotADirectoryError", "FileExistsError")
    stopped = CoverageRecorder()
    with CoverageGuard(stopped):
        raise Boom("injected")
    stopped.save(str(tmp_path / "recorded.json"))
    loaded = CoverageRecorder.load(str(tmp_path / "recorded.json"))
    summary = run_coverage_step(run_files, str(tmp_path / "c"), SPEC, loaded, REGISTRY)
    assert summary["coverageStatus"] == "DEGRADED"
    assert summary["recorderError"] == "Boom"


class Boom(RuntimeError):
    pass


def boom(*args, **kwargs):
    raise Boom("injected")


@pytest.mark.parametrize(
    "call",
    [
        lambda r: r.missing("k", CustomSqlParserFailure),
        lambda r: r.partial("k", CustomSqlParserFailure),
        lambda r: r.unusable("k", CustomSqlParserFailure),
        lambda r: r.note("k", a=1),
        lambda r: r.field_missing("k", CustomSqlParserFailure),
    ],
)
def test_a_recorder_error_stops_recording_and_is_swallowed(call, monkeypatch):
    recorder = CoverageRecorder()
    monkeypatch.setattr(recorder, "_get", boom)
    assert call(recorder) is None
    assert recorder.enabled is False and recorder.error == "Boom"
    monkeypatch.undo()
    recorder.missing("later", CustomSqlParserFailure)  # off: nothing recorded
    assert recorder.get("later") is None


@pytest.mark.parametrize("bad", [None, object(), "", 7])
def test_a_call_with_an_unusable_reason_is_skipped_and_counted(bad):
    recorder = CoverageRecorder()
    recorder.missing("k", bad)  # type: ignore[arg-type]
    recorder.partial("k", bad)  # type: ignore[arg-type]
    recorder.unusable("k", bad)  # type: ignore[arg-type]
    recorder.field_missing("k", bad)  # type: ignore[arg-type]
    # Recording carries on: one bad call costs one reason, not the run's.
    assert recorder.enabled is True and recorder.error is None
    assert recorder.skipped_calls == 4
    recorder.missing("later", CustomSqlParserFailure)
    assert recorder.get("later").missing == ["CUSTOM_SQL_PARSER_FAILURE"]


def test_skipped_calls_degrade_the_run_and_survive_a_save(run_files, tmp_path):
    recorder = CoverageRecorder()
    recorder.missing(f"{CONN}/why", None)  # type: ignore[arg-type]
    recorder.save(str(tmp_path / "recorded.json"))
    loaded = CoverageRecorder.load(str(tmp_path / "recorded.json"))
    summary = run_coverage_step(
        run_files, str(tmp_path / "cov"), SPEC, loaded, REGISTRY
    )
    assert summary["coverageStatus"] == "DEGRADED"
    assert summary["warnings"] == ["RECORDER_SKIPPED_CALLS"]
    assert summary["recorderSkippedCalls"] == 1
    assert summary["recorderError"] is None


def test_guard_swallows_exceptions_only():
    recorder = CoverageRecorder()
    with CoverageGuard(recorder):
        raise Boom("injected")
    assert recorder.error == "Boom"
    with CoverageGuard(None):
        raise Boom("no owner")
    with pytest.raises(KeyboardInterrupt):
        with CoverageGuard(recorder):
            raise KeyboardInterrupt


def test_a_stopped_recorder_degrades_the_run(run_files, tmp_path):
    recorder = CoverageRecorder()
    with CoverageGuard(recorder):
        raise Boom("injected")
    summary = run_coverage_step(
        run_files, str(tmp_path / "cov"), SPEC, recorder, REGISTRY
    )
    assert summary["coverageStatus"] == "DEGRADED"
    assert summary["recorderError"] == "Boom"
    assert len(rows(tmp_path / "cov")) == 13


class BrokenRecorder:
    error = None

    def get(self, key):
        raise Boom("injected")


@pytest.mark.parametrize(
    "case",
    ["missing_file", "recorder", "key_for", "registry", "output_dir"],
)
def test_the_step_never_raises(case, run_files, tmp_path):
    spec, recorder, registry = SPEC, CoverageRecorder(), REGISTRY
    paths, out = list(run_files), tmp_path / "cov"
    if case == "missing_file":
        paths.append(str(tmp_path / "gone.json"))
    elif case == "recorder":
        recorder = BrokenRecorder()
    elif case == "key_for":
        spec = CoverageSpec(app_name="bi", assets=SPEC.assets, key_for=boom)
    elif case == "registry":
        registry = None
        recorder.missing(f"{CONN}/why", "X")
    elif case == "output_dir":
        out.write_text("a file where the directory should be")

    summary = run_coverage_step(paths, str(out), spec, recorder, registry)

    assert summary["coverageStatus"] == "FAILED"
    assert summary["coverageError"]
    # The count row is there to log even when nothing was assessed.
    assert summary["outcome"]["lineage_coverage_status"] == "FAILED"
    assert summary["outcome"]["lineage_assets_total"] == 0
    if case != "output_dir":
        assert (
            json.loads((out / SUMMARY_FILE).read_text())["coverageStatus"] == "FAILED"
        )
        assert not (out / ASSETS_FILE).exists() and not (out / REFS_FILE).exists()


def test_reading_does_not_touch_the_input(run_files):
    before = {p: Path(p).read_bytes() for p in run_files}
    list(read_run_output(run_files, SPEC))
    assert before == {p: Path(p).read_bytes() for p in run_files}


# -- what the output shows wins over what the refs can do ----------------------


def one_asset(tmp_path: Path, records: list, spec: CoverageSpec = SPEC, **kwargs):
    """Run the step on ``records`` plus one BiDataset named ``d``; return its
    row (or ``None``) and the summary."""
    path = write(tmp_path / "in" / "out.json", [entity("BiDataset", "d"), *records])
    summary = run_coverage_step(
        [path], str(tmp_path / "cov"), spec, CoverageRecorder(), REGISTRY, **kwargs
    )
    return rows(tmp_path / "cov").get("d"), summary


@pytest.mark.parametrize("connector", ["excel", "odbc"])
def test_an_input_that_names_an_asset_is_lineage_whatever_the_refs_say(
    connector, tmp_path
):
    row, _ = one_asset(
        tmp_path, [process("p", "d", [link("upstream"), ref(connector)])]
    )
    assert (row["verdict"], row["reasonCode"], row["hasLineage"]) == (
        "VALID",
        None,
        True,
    )
    assert (row["inputCount"], row["refCount"], row["resolvableRefCount"]) == (2, 1, 0)


def test_a_resolvable_ref_keeps_an_asset_with_a_named_input_pending(tmp_path):
    row, _ = one_asset(tmp_path, [process("p", "d", [link("upstream"), ref()])])
    assert row["verdict"] == "PENDING"


def test_a_process_with_no_inputs_is_not_lineage(tmp_path):
    row, _ = one_asset(tmp_path, [process("p", "d", [])])
    assert (row["verdict"], row["hasLineage"], row["processCount"]) == (
        "MISSING",
        False,
        1,
    )


def test_a_bi_process_is_lineage(tmp_path):
    record = process("p", "d", [link("upstream")])
    record["typeName"] = "BIProcess"
    row, summary = one_asset(tmp_path, [record])
    assert (row["verdict"], row["hasLineage"]) == ("VALID", True)
    assert summary["read"]["processes"] == 1


def test_an_app_can_declare_its_own_process_types(tmp_path):
    record = process("p", "d", [link("upstream")])
    record["typeName"] = "BiFlow"
    spec = CoverageSpec(
        app_name="bi",
        assets=SPEC.assets,
        process_types=frozenset({"BiFlow"}),
    )
    row, _ = one_asset(tmp_path, [record], spec)
    assert row["verdict"] == "VALID"


def test_connector_sets_are_compared_case_insensitively(tmp_path):
    spec = CoverageSpec(
        app_name="bi",
        assets=SPEC.assets,
        sql_connectors=frozenset({"Snowflake"}),
        generic_connectors=frozenset({"ODBC"}),
        system_schemas=frozenset({"sys"}),
    )
    assert spec.sql_connectors == {"snowflake"}
    assert spec.generic_connectors == {"odbc"}
    row, _ = one_asset(tmp_path / "a", [process("p", "d", [ref("snowflake")])], spec)
    assert row["verdict"] == "PENDING"
    row, _ = one_asset(tmp_path / "b", [process("p", "d", [ref("odbc")])], spec)
    assert row["reasonCode"] == "GENERIC_CONNECTION_TYPE"
    row, _ = one_asset(tmp_path / "c", [process("p", "d", [ref(schema="SYS")])], spec)
    assert row["verdict"] == "VALID_NONE"


@pytest.mark.parametrize(
    "connector, verdict, reason, resolvable",
    [
        # Any one connector that can resolve keeps the ref resolvable.
        ("synapse|snowflake", "PENDING", None, 1),
        (" Snowflake | synapse ", "PENDING", None, 1),
        ("odbc|snowflake", "PENDING", None, 1),
        # None can: the asset reads as its connectors do.
        ("excel|csv", "VALID_NONE", "NON_SQL_SOURCE", 0),
        ("odbc|ODBC", "MISSING", "GENERIC_CONNECTION_TYPE", 0),
        ("odbc|excel", "VALID_NONE", "NON_SQL_SOURCE", 0),
        ("|", "VALID_NONE", "NON_SQL_SOURCE", 0),
    ],
)
def test_a_ref_that_names_several_connectors_resolves_if_any_can(
    connector, verdict, reason, resolvable, tmp_path
):
    row, _ = one_asset(tmp_path, [process("p", "d", [ref(connector)])])
    assert (row["verdict"], row["reasonCode"], row["resolvableRefCount"]) == (
        verdict,
        reason,
        resolvable,
    )
    # The row keeps the connector as the app wrote it.
    assert row["refConnectors"] == [connector.lower()]


def test_several_connectors_with_no_sql_list_resolve_unless_all_are_generic(tmp_path):
    spec = CoverageSpec(
        app_name="bi", assets=SPEC.assets, generic_connectors=frozenset({"odbc"})
    )
    row, _ = one_asset(tmp_path / "a", [process("p", "d", [ref("odbc|mssql")])], spec)
    assert (row["verdict"], row["resolvableRefCount"]) == ("PENDING", 1)
    row, _ = one_asset(tmp_path / "b", [process("p", "d", [ref("odbc|odbc")])], spec)
    assert row["reasonCode"] == "GENERIC_CONNECTION_TYPE"


def test_a_generic_connector_never_resolves_even_with_no_sql_list(tmp_path):
    spec = CoverageSpec(
        app_name="bi", assets=SPEC.assets, generic_connectors=frozenset({"odbc"})
    )
    row, _ = one_asset(tmp_path, [process("p", "d", [ref("odbc")])], spec)
    assert (row["verdict"], row["reasonCode"]) == (
        "MISSING",
        "GENERIC_CONNECTION_TYPE",
    )
    assert row["resolvableRefCount"] == 0


def test_an_apps_non_sql_reason_that_expects_lineage_is_missing(tmp_path):
    class FileSourceShouldResolve(CustomSqlParserFailure):
        code = "FILE_SOURCE_SHOULD_RESOLVE"
        expected = False

    spec = CoverageSpec(
        app_name="bi",
        assets=SPEC.assets,
        sql_connectors=SPEC.sql_connectors,
        non_sql_reason=FileSourceShouldResolve,
    )
    row, _ = one_asset(tmp_path, [process("p", "d", [ref("excel")])], spec)
    assert (row["verdict"], row["reasonCode"]) == (
        "MISSING",
        "FILE_SOURCE_SHOULD_RESOLVE",
    )


# -- the run says so when its rows are incomplete --------------------------------


def test_a_truncated_line_degrades_the_run(run_files, tmp_path):
    cut = tmp_path / "t" / "cut.json"
    cut.write_text(json.dumps(entity("BiDataset", "lost"))[:-5] + "\n")
    summary = run_coverage_step(
        [*run_files, str(cut)],
        str(tmp_path / "cov"),
        SPEC,
        CoverageRecorder(),
        REGISTRY,
    )
    assert summary["coverageStatus"] == "DEGRADED"
    assert summary["warnings"] == ["UNREADABLE_LINES"]
    assert summary["read"]["unreadableLines"] == 1
    assert "lost" not in rows(tmp_path / "cov")


def test_an_app_whose_processes_output_other_assets_is_not_degraded(tmp_path):
    elsewhere = process("p2", "d", [link("upstream")])
    elsewhere["attributes"]["outputs"] = [
        {"typeName": "Table", "uniqueAttributes": {"qualifiedName": "default/wh/1/T"}}
    ]
    _, summary = one_asset(tmp_path / "bi", [elsewhere])
    assert summary["warnings"] == ["PROCESS_OUTPUTS_WITHOUT_AN_ENTITY"]
    spec = CoverageSpec(app_name="etl", assets=SPEC.assets, outputs_have_entities=False)
    _, summary = one_asset(tmp_path / "etl", [elsewhere], spec)
    assert (summary["coverageStatus"], summary["warnings"]) == ("OK", [])
    assert summary["read"]["processOutputsWithoutAnAsset"] == 1


def test_a_failing_refine_hook_keeps_the_rows(run_files, tmp_path):
    summary = run_coverage_step(
        run_files,
        str(tmp_path / "cov"),
        SPEC,
        CoverageRecorder(),
        REGISTRY,
        refine=boom,
    )
    assert summary["coverageStatus"] == "DEGRADED"
    assert summary["warnings"] == ["REFINE_ERRORS"]
    assert summary["refineErrors"] == 13
    got = rows(tmp_path / "cov")
    assert len(got) == 13 and got["internal"]["verdict"] == "VALID"


def test_an_unknown_code_recorded_as_partial_stays_visible(run_files, tmp_path):
    recorder = CoverageRecorder()
    recorder.partial(f"{CONN}/internal", "NOT_A_KNOWN_CODE")
    run_coverage_step(run_files, str(tmp_path / "cov"), SPEC, recorder, REGISTRY)
    row = rows(tmp_path / "cov")["internal"]
    assert (row["verdict"], row["reasonCode"], row["recordedCode"]) == (
        "INVALID",
        "UNINSTRUMENTED_PATH",
        "NOT_A_KNOWN_CODE",
    )


# -- the step logs the run's count row itself ------------------------------------


@pytest.mark.parametrize("failing", [False, True])
def test_the_step_logs_the_outcome_event_once(
    failing, run_files, tmp_path, monkeypatch
):
    from application_sdk.observability.lineage import run as run_module
    from application_sdk.observability.lineage.outcome import LINEAGE_COVERAGE_EVENT

    logged = []
    monkeypatch.setattr(
        run_module.logger,
        "info",
        lambda event, **fields: logged.append((event, fields)),
    )
    paths = [*run_files, str(tmp_path / "gone.json")] if failing else run_files
    summary = run_coverage_step(
        paths, str(tmp_path / "cov"), SPEC, CoverageRecorder(), REGISTRY
    )
    assert logged == [(LINEAGE_COVERAGE_EVENT, summary["outcome"])]
    assert summary["outcome"]["lineage_coverage_status"] == (
        "FAILED" if failing else "OK"
    )


def test_a_logger_that_raises_does_not_fail_the_step(run_files, tmp_path, monkeypatch):
    from application_sdk.observability.lineage import run as run_module

    monkeypatch.setattr(run_module.logger, "info", boom)
    summary = run_coverage_step(
        run_files, str(tmp_path / "cov"), SPEC, CoverageRecorder(), REGISTRY
    )
    assert summary["coverageStatus"] == "OK"


# -- saving ----------------------------------------------------------------------


def test_a_save_keeps_details_with_keys_that_are_not_strings(tmp_path):
    recorder = CoverageRecorder()
    recorder.missing("k", CustomSqlParserFailure, {"ids": {1: "a"}})
    path = tmp_path / "recorded.json"
    recorder.save(str(path))
    assert recorder.error is None and not (tmp_path / "recorded.json.tmp").exists()
    loaded = CoverageRecorder.load(str(path))
    assert loaded.get("k").details == {"CUSTOM_SQL_PARSER_FAILURE": {"ids": {"1": "a"}}}


def test_a_save_that_cannot_serialise_writes_the_error_not_an_empty_file(
    run_files, tmp_path
):
    recorder = CoverageRecorder()
    recorder.missing("k", CustomSqlParserFailure, {"ids": {(1, 2): "a"}})
    path = tmp_path / "recorded.json"
    recorder.save(str(path))
    assert path.stat().st_size > 0
    loaded = CoverageRecorder.load(str(path))
    assert loaded.error == "TypeError" and loaded.recorded_keys == 0
    summary = run_coverage_step(
        run_files, str(tmp_path / "cov"), SPEC, loaded, REGISTRY
    )
    assert summary["coverageStatus"] == "DEGRADED"


def test_a_guard_with_no_recorder_warns_once(monkeypatch):
    from application_sdk.observability.lineage import guard as guard_module

    warned = []
    monkeypatch.setattr(guard_module, "_ownerless_warned", set())
    monkeypatch.setattr(
        guard_module.logger, "warning", lambda *args, **kwargs: warned.append(args)
    )
    for _ in range(3):
        with CoverageGuard(None):
            raise Boom("no owner")
    assert len(warned) == 1
    # A different kind of error is not silenced by the first.
    with CoverageGuard(None):
        raise KeyError("another")
    assert len(warned) == 2


# -- second pass: what a second reviewer broke ------------------------------------


@pytest.mark.parametrize(
    "hollow",
    [
        {"typeName": "Table", "uniqueAttributes": {"qualifiedName": None}},
        {},
        None,
        {"typeName": "Table", "attributes": {"arsIdentity": {}}},
    ],
)
def test_an_input_that_names_nothing_is_not_lineage(hollow, tmp_path):
    # Only an input with a qualifiedName counts as naming an asset.
    row, _ = one_asset(tmp_path / "a", [process("p", "d", [hollow, ref("odbc")])])
    assert (row["verdict"], row["reasonCode"]) == ("MISSING", "GENERIC_CONNECTION_TYPE")
    row, _ = one_asset(tmp_path / "b", [process("p", "d", [hollow])])
    assert (row["verdict"], row["hasLineage"]) == ("MISSING", False)


def test_a_relationship_without_a_process_is_not_lineage(tmp_path):
    # Hierarchy (a report's dataset attribute) is not read: the Process decides.
    expected = {
        "odbc": ("MISSING", "GENERIC_CONNECTION_TYPE"),
        "excel": ("VALID_NONE", "NON_SQL_SOURCE"),
        None: ("MISSING", "UNINSTRUMENTED_PATH"),
    }
    for connector, want in expected.items():
        records = [entity("BiReport", "r", dataset=link("d"))]
        if connector:
            records.append(process("p", "r", [ref(connector)]))
        folder = tmp_path / str(connector)
        path = write(folder / "out.json", records)
        run_coverage_step(
            [path], str(folder / "cov"), SPEC, CoverageRecorder(), REGISTRY
        )
        row = rows(folder / "cov")["r"]
        assert (row["verdict"], row["reasonCode"]) == want


def other(name: str) -> dict:
    """An input named under another connection."""
    return {
        "typeName": "Table",
        "uniqueAttributes": {"qualifiedName": f"default/snowflake/9/DB/S/{name}"},
    }


def test_lineage_kind_is_relationship_or_cross_source(tmp_path):
    from application_sdk.observability.lineage import LineageKind

    spec = CoverageSpec(
        app_name="bi",
        assets=(
            AssetRule("BiDataset", expected_kind=LineageKind.CROSS_SOURCE),
            AssetRule("BiReport", expected_kind="not a kind"),  # type: ignore[arg-type]
        ),
        sql_connectors=frozenset({"snowflake"}),
    )
    records = [
        entity("BiDataset", "inside"),
        entity("BiDataset", "ref"),
        entity("BiDataset", "named-elsewhere"),
        entity("BiDataset", "both"),
        entity("BiDataset", "by-guid"),
        entity("BiDataset", "file"),
        entity("BiDataset", "file-and-inside"),
        entity("BiDataset", "none"),
        entity("BiReport", "report"),
        entity("BiReport", "no-report-lineage"),
        process("p1", "inside", [link("ref")]),
        process("p2", "ref", [ref()]),
        process("p3", "named-elsewhere", [other("T")]),
        process("p4", "both", [link("ref"), other("T"), other("U")]),
        process("p5", "by-guid", [{"typeName": "X", "guid": "g-1"}]),
        process("p6", "file", [ref("excel")]),
        process("p7", "report", [link("inside")]),
        process("p8", "file-and-inside", [ref("excel"), link("inside")]),
    ]
    path = write(tmp_path / "out.json", records)
    out = tmp_path / "cov"
    summary = run_coverage_step([path], str(out), spec, CoverageRecorder(), REGISTRY)

    got = {
        name: (r["lineageKind"], r["crossSourceInputCount"], r["verdict"])
        for name, r in rows(out).items()
    }
    assert got == {
        "inside": ("RELATIONSHIP", 0, "VALID"),
        "ref": ("CROSS_SOURCE", 0, "PENDING"),
        "named-elsewhere": ("CROSS_SOURCE", 1, "VALID"),
        "both": ("CROSS_SOURCE", 2, "VALID"),
        # Named by guid alone: nothing says which connection it is under.
        "by-guid": (None, 0, "VALID"),
        "file": ("CROSS_SOURCE", 0, "VALID_NONE"),
        # The input inside the connection is what links it; a ref that can
        # never resolve must not count it as cross-source lineage.
        "file-and-inside": ("RELATIONSHIP", 0, "VALID"),
        # No lineage: the kind the rule declares, or none.
        "none": ("CROSS_SOURCE", 0, "MISSING"),
        "report": ("RELATIONSHIP", 0, "VALID"),
        "no-report-lineage": (None, 0, "MISSING"),
    }
    assert summary["coverageStatus"] == "OK"
    assert summary["byKind"] == {
        "CROSS_SOURCE": {"MISSING": 1, "PENDING": 1, "VALID": 2, "VALID_NONE": 1},
        "RELATIONSHIP": {"VALID": 3},
        "UNKNOWN": {"MISSING": 1, "VALID": 1},
    }
    assert summary["totals"]["coverageRateByKind"] == {
        "CROSS_SOURCE": 2 / 3,
        "RELATIONSHIP": 1.0,
        "UNKNOWN": 0.5,
    }
    # Every row is in exactly one kind.
    assert sum(sum(v.values()) for v in summary["byKind"].values()) == len(got)
    kinds = json.loads(summary["outcome"]["lineage_coverage_summary"])["kind"]
    assert kinds == summary["byKind"]


def test_lineage_kind_when_a_connection_cannot_be_compared(tmp_path):
    # A qualifiedName with no more than a connection's three segments has no
    # connection to compare, so the kind is not known rather than guessed.
    spec = CoverageSpec(app_name="x", assets=(AssetRule("T"),))
    records = [
        {"typeName": "T", "attributes": {"qualifiedName": "c/a", "name": "short"}},
        {
            "typeName": "Process",
            "attributes": {
                "qualifiedName": "c/p",
                "inputs": [other("T")],
                "outputs": [{"uniqueAttributes": {"qualifiedName": "c/a"}}],
            },
        },
        # One Process, two outputs in different connections: each is compared
        # with its own connection.
        {
            "typeName": "T",
            "attributes": {"qualifiedName": "default/bi/1/x", "name": "here"},
        },
        {
            "typeName": "T",
            "attributes": {"qualifiedName": "default/bi/2/y", "name": "there"},
        },
        {
            "typeName": "Process",
            "attributes": {
                "qualifiedName": "default/bi/1/p2",
                "inputs": [{"uniqueAttributes": {"qualifiedName": "default/bi/1/z"}}],
                "outputs": [
                    {"uniqueAttributes": {"qualifiedName": "default/bi/1/x"}},
                    {"uniqueAttributes": {"qualifiedName": "default/bi/2/y"}},
                ],
            },
        },
    ]
    path = write(tmp_path / "out.json", records)
    out = tmp_path / "cov"
    summary = run_coverage_step([path], str(out), spec, CoverageRecorder(), REGISTRY)
    got = {n: (r["lineageKind"], r["verdict"]) for n, r in rows(out).items()}
    assert got == {
        "short": (None, "VALID"),
        "here": ("RELATIONSHIP", "VALID"),
        "there": ("CROSS_SOURCE", "VALID"),
    }
    assert summary["byKind"]["UNKNOWN"] == {"VALID": 1}


def test_a_kind_set_by_the_refine_hook_as_text_does_not_fail_the_step(tmp_path):
    def refine(asset, recorded, assessment):
        asset.expected_kind = "CROSS_SOURCE" if asset.name == "a" else "nonsense"
        return None

    spec = CoverageSpec(app_name="x", assets=(AssetRule("BiDataset"),))
    path = write(
        tmp_path / "out.json", [entity("BiDataset", "a"), entity("BiDataset", "b")]
    )
    out = tmp_path / "cov"
    summary = run_coverage_step(
        [path], str(out), spec, CoverageRecorder(), REGISTRY, None, refine
    )
    assert summary["coverageStatus"] == "OK"
    assert {n: r["lineageKind"] for n, r in rows(out).items()} == {
        "a": "CROSS_SOURCE",
        "b": None,
    }


def test_counts_take_the_kind_as_text_or_as_the_enum_member():
    from application_sdk.observability.lineage import (
        Assessment,
        CoverageCounts,
        LineageKind,
        Verdict,
    )
    from application_sdk.observability.lineage.outcome import coverage_outcome_fields

    counts = CoverageCounts()
    counts.add(Assessment(Verdict.VALID), LineageKind.RELATIONSHIP)
    counts.add(Assessment(Verdict.VALID), "RELATIONSHIP")
    counts.add(Assessment(Verdict.PENDING))
    assert counts.by_kind == {"RELATIONSHIP": {"VALID": 2}, "UNKNOWN": {"PENDING": 1}}
    fields = coverage_outcome_fields(counts, "example-app")
    assert json.loads(fields["lineage_coverage_summary"])["kind"] == counts.by_kind


def test_a_lookup_miss_on_an_asset_with_other_lineage_is_partial_not_missing(
    tmp_path,
):
    from application_sdk.observability.lineage import Verdict, classify
    from application_sdk.observability.lineage._lookup import RefOutcome, settle
    from application_sdk.observability.lineage.reader import DerivedAsset

    mixed = DerivedAsset(
        "BiDataset",
        "q",
        processes=1,
        inputs=2,
        refs=1,
        resolvable_refs=1,
        concrete_inputs=1,
    )
    refs_only = DerivedAsset(
        "BiDataset", "q", processes=1, inputs=1, refs=1, resolvable_refs=1
    )
    pending = classify(mixed, None, SPEC, REGISTRY)
    assert pending.verdict is Verdict.PENDING and pending.other_lineage
    assert settle(pending, [RefOutcome.NOT_FOUND]).verdict is Verdict.INVALID
    alone = classify(refs_only, None, SPEC, REGISTRY)
    assert settle(alone, [RefOutcome.NOT_FOUND]).verdict is Verdict.MISSING


def test_a_column_process_with_no_inputs_is_not_field_lineage(tmp_path):
    records = [
        entity("BiField", "d/f1"),
        entity("BiField", "d/f2"),
        process("c1", "d/f1", [], column=True),
        process("c2", "d/f2", [link("x")], column=True),
    ]
    row, summary = one_asset(tmp_path, records)
    assert (row["fieldsTotal"], row["fieldsWithLineage"]) == (2, 1)
    assert summary["read"]["columnProcesses"] == 2


def test_an_app_can_declare_its_own_column_process_types(tmp_path):
    record = process("c1", "d/f1", [link("x")])
    record["typeName"] = "BiFieldFlow"
    spec = CoverageSpec(
        app_name="bi",
        assets=SPEC.assets,
        fields=SPEC.fields,
        column_process_types=["BiFieldFlow"],  # type: ignore[arg-type]
    )
    row, summary = one_asset(tmp_path, [entity("BiField", "d/f1"), record], spec)
    assert row["fieldsWithLineage"] == 1
    assert (summary["read"]["processes"], summary["read"]["columnProcesses"]) == (0, 1)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"sql_connectors": None},
        {"sql_connectors": {None, 1, "Snowflake"}},
        {"generic_connectors": ["ODBC"]},
        {"process_types": "Process"},
        {"process_types": ["Process", "BIProcess"]},
        {"column_process_types": None},
        {"system_schemas": 7},
    ],
)
def test_a_spec_never_raises_on_what_the_app_passed(kwargs, tmp_path):
    # A spec is built in app code, outside any guard.
    spec = CoverageSpec(app_name="bi", assets=SPEC.assets, **kwargs)
    for name in (
        "sql_connectors",
        "generic_connectors",
        "system_schemas",
        "process_types",
        "column_process_types",
    ):
        assert isinstance(getattr(spec, name), frozenset)
    _, summary = one_asset(tmp_path, [process("p", "d", [link("u")])], spec)
    assert summary["coverageStatus"] in ("OK", "DEGRADED")


def test_a_line_that_is_json_but_not_a_record_degrades_the_run(run_files, tmp_path):
    odd = tmp_path / "t" / "odd.json"
    odd.write_text("[1, 2]\n")
    summary = run_coverage_step(
        [*run_files, str(odd)],
        str(tmp_path / "cov"),
        SPEC,
        CoverageRecorder(),
        REGISTRY,
    )
    assert summary["warnings"] == ["UNREADABLE_LINES"]
    assert summary["outcome"]["lineage_coverage_status"] == "DEGRADED"


def test_the_recorded_code_on_a_pending_row_is_the_partial_one(run_files, tmp_path):
    recorder = CoverageRecorder()
    recorder.missing(f"{CONN}/pending", CustomSqlParserFailure)
    recorder.partial(f"{CONN}/pending", "NOT_A_KNOWN_CODE")
    run_coverage_step(run_files, str(tmp_path / "cov"), SPEC, recorder, REGISTRY)
    row = rows(tmp_path / "cov")["pending"]
    assert (row["verdict"], row["reasonCode"], row["recordedCode"]) == (
        "PENDING",
        "UNINSTRUMENTED_PATH",
        "NOT_A_KNOWN_CODE",
    )


def test_a_recorded_uninstrumented_path_is_not_echoed_as_a_recorded_code(
    run_files, tmp_path
):
    recorder = CoverageRecorder()
    recorder.missing(f"{CONN}/nothing", "UNINSTRUMENTED_PATH")
    run_coverage_step(run_files, str(tmp_path / "cov"), SPEC, recorder, REGISTRY)
    assert "recordedCode" not in rows(tmp_path / "cov")["nothing"]


def test_the_basis_of_an_asset_whose_refs_expect_no_lineage(run_files, tmp_path):
    run_coverage_step(
        run_files, str(tmp_path / "cov"), SPEC, CoverageRecorder(), REGISTRY
    )
    assert rows(tmp_path / "cov")["file"]["expectedBasis"] == "refs_not_sql"


@pytest.mark.parametrize("returned", ["VALID", True, {"verdict": "VALID"}])
def test_a_refine_hook_that_returns_something_else_keeps_the_rows(
    returned, run_files, tmp_path
):
    summary = run_coverage_step(
        run_files,
        str(tmp_path / "cov"),
        SPEC,
        CoverageRecorder(),
        REGISTRY,
        refine=lambda *args: returned,
    )
    assert summary["coverageStatus"] == "DEGRADED"
    assert summary["warnings"] == ["REFINE_ERRORS"]
    assert len(rows(tmp_path / "cov")) == 13


def test_a_refine_hook_that_fails_for_one_asset_costs_only_that_one(
    run_files, tmp_path
):
    def refine(asset, recorded, assessment):
        if asset.name == "why":
            raise Boom("injected")
        return None

    summary = run_coverage_step(
        run_files,
        str(tmp_path / "cov"),
        SPEC,
        CoverageRecorder(),
        REGISTRY,
        refine=refine,
    )
    assert (summary["refineErrors"], len(rows(tmp_path / "cov"))) == (1, 13)


def test_a_failing_logger_still_cleans_up_a_failed_run(
    run_files, tmp_path, monkeypatch
):
    from application_sdk.observability.lineage import run as run_module

    monkeypatch.setattr(run_module.logger, "warning", boom)
    out = tmp_path / "cov"
    summary = run_coverage_step(
        [*run_files, str(tmp_path / "gone.json")],
        str(out),
        SPEC,
        CoverageRecorder(),
        REGISTRY,
    )
    assert summary["coverageStatus"] == "FAILED"
    assert json.loads((out / SUMMARY_FILE).read_text())["coverageStatus"] == "FAILED"
    assert not (out / ASSETS_FILE).exists() and not (out / REFS_FILE).exists()


# -- the recorder file ------------------------------------------------------------


@pytest.mark.parametrize(
    "content",
    [
        None,  # no file
        b"",
        b'{"keys": {"k": {"missing": ["X"]',  # truncated
        b"[1, 2]",
        b'{"keys": 7}',
        b'{"skippedCalls": "abc"}',
    ],
)
def test_loading_never_raises_and_a_bad_file_is_degraded(content, run_files, tmp_path):
    path = tmp_path / "recorded.json"
    if content is not None:
        path.write_bytes(content)
    loaded = CoverageRecorder.load(str(path))
    assert loaded.enabled is False and loaded.recorded_keys == 0
    summary = run_coverage_step(
        run_files, str(tmp_path / "cov"), SPEC, loaded, REGISTRY
    )
    assert summary["coverageStatus"] == "DEGRADED" and summary["recorderError"]
    assert len(rows(tmp_path / "cov")) == 13


def test_a_malformed_entry_is_dropped_and_the_rest_are_kept(tmp_path):
    path = tmp_path / "recorded.json"
    path.write_text(json.dumps({"keys": {"bad": None, "good": {"missing": ["X"]}}}))
    loaded = CoverageRecorder.load(str(path))
    assert loaded.get("good").missing == ["X"] and loaded.get("bad") is None
    assert loaded.error == "MalformedRecorderEntry"


def test_a_file_from_before_the_new_keys_still_loads(tmp_path):
    path = tmp_path / "recorded.json"
    path.write_text(json.dumps({"error": None, "keys": {"k": {"partial": ["P"]}}}))
    loaded = CoverageRecorder.load(str(path))
    assert loaded.get("k").partial == ["P"]
    assert (loaded.error, loaded.skipped_calls) == (None, 0)


def test_a_failed_rename_leaves_the_old_file_and_no_temp_file(tmp_path, monkeypatch):
    path = tmp_path / "recorded.json"
    first = CoverageRecorder()
    first.missing("k", CustomSqlParserFailure)
    first.save(str(path))
    before = path.read_bytes()

    import os as os_module

    monkeypatch.setattr(os_module, "replace", boom)
    second = CoverageRecorder()
    second.missing("other", CustomSqlParserFailure)
    second.save(str(path))
    assert second.error == "Boom"
    assert path.read_bytes() == before  # never half-written
    assert [p.name for p in tmp_path.iterdir()] == ["recorded.json"]


def test_a_save_goes_through_a_temp_file(tmp_path, monkeypatch):
    import os as os_module

    renamed = []
    real = os_module.replace
    monkeypatch.setattr(
        os_module, "replace", lambda a, b: (renamed.append((a, b)), real(a, b))[1]
    )
    path = tmp_path / "recorded.json"
    CoverageRecorder().save(str(path))
    assert len(renamed) == 1 and renamed[0][1] == str(path)
    assert renamed[0][0] != str(path)


def test_the_error_only_file_keeps_the_skipped_count(tmp_path):
    recorder = CoverageRecorder()
    recorder.missing("a", None)  # type: ignore[arg-type]
    recorder.missing("k", CustomSqlParserFailure, {"ids": {(1, 2): "a"}})
    path = tmp_path / "recorded.json"
    recorder.save(str(path))
    loaded = CoverageRecorder.load(str(path))
    assert (loaded.error, loaded.skipped_calls) == ("TypeError", 1)


@pytest.mark.parametrize("details", ["oops", [1, 2], 7])
def test_details_that_are_not_a_mapping_are_kept_as_text(details):
    recorder = CoverageRecorder()
    recorder.missing("k", CustomSqlParserFailure, details)  # type: ignore[arg-type]
    assert recorder.enabled is True
    assert recorder.get("k").details == {
        "CUSTOM_SQL_PARSER_FAILURE": {"detail": str(details)}
    }


@pytest.mark.parametrize("count", [None, "3", 1.5, True])
def test_a_field_count_that_is_not_a_number_is_skipped(count):
    recorder = CoverageRecorder()
    recorder.field_missing("k", "F", count)  # type: ignore[arg-type]
    assert recorder.enabled is True and recorder.skipped_calls == 1


def test_the_no_op_recorder_reports_no_skipped_calls(run_files, tmp_path):
    recorder = NoOpCoverageRecorder()
    recorder.missing("k", None)
    assert recorder.skipped_calls == 0
    summary = run_coverage_step(
        run_files, str(tmp_path / "cov"), SPEC, recorder, REGISTRY
    )
    assert (summary["recorderSkippedCalls"], summary["warnings"]) == (0, [])


# -- third pass --------------------------------------------------------------------


@pytest.mark.parametrize(
    "named",
    [
        {"typeName": "Table", "guid": "-1234"},
        {"typeName": "Table", "attributes": {"qualifiedName": "a/b"}},
        {"typeName": "Table", "uniqueAttributes": {"qualifiedName": "a/b"}},
        "a/b",
    ],
)
def test_an_input_names_an_asset_by_qualified_name_or_guid(named, tmp_path):
    row, _ = one_asset(tmp_path, [process("p", "d", [named])])
    assert (row["verdict"], row["concreteInputCount"]) == ("VALID", 1)


def test_the_row_says_when_a_pending_asset_has_lineage_besides_its_refs(tmp_path):
    row, _ = one_asset(tmp_path / "a", [process("p", "d", [link("u"), ref()])])
    assert (row["verdict"], row["otherLineage"], row["concreteInputCount"]) == (
        "PENDING",
        True,
        1,
    )
    row, _ = one_asset(tmp_path / "b", [process("p", "d", [ref()])])
    assert (row["verdict"], row["otherLineage"], row["concreteInputCount"]) == (
        "PENDING",
        False,
        0,
    )


def test_a_refine_hook_cannot_drop_what_the_output_showed(tmp_path):
    from application_sdk.observability.lineage import Assessment

    row, summary = one_asset(
        tmp_path,
        [process("p", "d", [link("u"), ref()])],
        refine=lambda asset, recorded, a: Assessment(a.verdict, a.reason, "app"),
    )
    assert (row["otherLineage"], row["expectedBasis"]) == (True, "app")
    assert summary["refineErrors"] == 0


def test_a_refine_hook_returning_a_broken_assessment_keeps_the_rows(
    run_files, tmp_path
):
    from application_sdk.observability.lineage import Assessment, Verdict

    summary = run_coverage_step(
        run_files,
        str(tmp_path / "cov"),
        SPEC,
        CoverageRecorder(),
        REGISTRY,
        refine=lambda *args: Assessment(Verdict.MISSING, "A_CODE_STRING"),  # type: ignore[arg-type]
    )
    assert summary["coverageStatus"] == "DEGRADED"
    assert len(rows(tmp_path / "cov")) == 13


def broken_process(**changes) -> dict:
    record = process("p", "d", [link("u")])
    record["attributes"].update(changes)
    return record


@pytest.mark.parametrize(
    "record",
    [
        broken_process(inputs={"not": "a list"}),
        broken_process(inputs="abc"),
        broken_process(outputs={"not": "a list"}),
        broken_process(qualifiedName=["p"]),
        {"typeName": "Process", "attributes": ["not", "a", "dict"]},
        process("p", "d", [{"typeName": "T", "attributes": ["x"]}]),
        process("p", "d", [{"typeName": "T", "attributes": {"arsIdentity": "x"}}]),
        process(
            "p",
            "d",
            [{"typeName": "T", "attributes": {"arsIdentity": {"components": 7}}}],
        ),
        process("p", "d", [link("u")]) | {"typeName": ["Process"]},
        {"typeName": "BiDataset", "attributes": ["not", "a", "dict"]},
        {"typeName": "BiDataset", "attributes": "text"},
        {"typeName": {"a": 1}, "attributes": {"qualifiedName": "q"}},
        {"typeName": "BiDataset", "attributes": {"qualifiedName": ["q"]}},
        {"typeName": "BiField", "attributes": {"qualifiedName": 7}},
        {"typeName": "BiDataset"},
    ],
)
def test_a_malformed_record_costs_its_own_row_not_the_run(record, tmp_path):
    row, summary = one_asset(tmp_path, [record])
    # The well-formed asset still gets its row and the step does not fail.
    assert summary["coverageStatus"] != "FAILED", summary.get("coverageError")
    assert row is not None and summary["totals"]["assets"] == 1


def test_records_with_no_identity_are_counted_not_a_warning(tmp_path):
    _, summary = one_asset(
        tmp_path,
        [{"typeName": "BiDataset"}, {"stats": 1}, {"typeName": "", "attributes": {}}],
    )
    assert summary["read"]["recordsWithoutIdentity"] == 3
    assert (summary["coverageStatus"], summary["warnings"]) == ("OK", [])


def test_spec_names_are_taken_as_given_not_split_or_guessed():
    spec = CoverageSpec(
        app_name="bi",
        assets=SPEC.assets,
        sql_connectors={None, 1, "Snowflake"},  # type: ignore[arg-type]
        generic_connectors="ODBC",  # type: ignore[arg-type]
        process_types="BiFlow",  # type: ignore[arg-type]
        column_process_types=None,  # type: ignore[arg-type]
    )
    assert spec.sql_connectors == {"1", "snowflake"}
    assert spec.generic_connectors == {"odbc"}  # one name, not four letters
    assert spec.process_types == {"BiFlow"}
    # None means the default, never "no process types".
    assert spec.column_process_types == {"ColumnProcess"}
    assert CoverageSpec(
        app_name="bi",
        assets=SPEC.assets,
        process_types=None,  # type: ignore[arg-type]
    ).process_types == {"Process", "BIProcess"}


@pytest.mark.parametrize(
    "entry",
    [
        {"missing": [{"a": 1}]},
        {"unusable": [[1]]},
        {"missing": "ABC"},
        {"partial": [""]},
        {"details": [1]},
        {"fieldMissing": {"F": "many"}},
    ],
)
def test_a_recorder_entry_of_the_wrong_shape_is_dropped(entry, run_files, tmp_path):
    path = tmp_path / "recorded.json"
    path.write_text(json.dumps({"keys": {f"{CONN}/why": entry}}))
    loaded = CoverageRecorder.load(str(path))
    assert loaded.get(f"{CONN}/why") is None
    assert loaded.error == "MalformedRecorderEntry"
    summary = run_coverage_step(
        run_files, str(tmp_path / "cov"), SPEC, loaded, REGISTRY
    )
    assert summary["coverageStatus"] == "DEGRADED"
    assert len(rows(tmp_path / "cov")) == 13


def test_two_saves_to_one_path_use_different_temp_files(tmp_path, monkeypatch):
    import os as os_module

    temps = []
    real = os_module.replace
    monkeypatch.setattr(
        os_module, "replace", lambda a, b: (temps.append(a), real(a, b))[1]
    )
    path = str(tmp_path / "recorded.json")
    CoverageRecorder().save(path)
    CoverageRecorder().save(path)
    assert len(set(temps)) == 2


# -- field reasons explain an asset with no asset-level partial ---------------


def _field_rows(run_files, tmp_path, record) -> dict[str, dict]:
    recorder = CoverageRecorder()
    record(recorder)
    out = tmp_path / "cov"
    run_coverage_step(run_files, str(out), SPEC, recorder, REGISTRY)
    return rows(out)


def test_field_misses_make_an_asset_with_refs_invalid(run_files, tmp_path):
    """The pilot's shape: an asset with a Process and resolvable refs, no
    asset-level partial, and ten field misses over two reasons. Its fields
    already miss lineage, so it is INVALID with the most frequent field
    reason, not PENDING with none."""

    def record(recorder: CoverageRecorder) -> None:
        recorder.field_missing(f"{CONN}/pending", UpstreamIdentityTooSparse, 7)
        recorder.field_missing(f"{CONN}/pending", NoUpstreamData, 3)

    row = _field_rows(run_files, tmp_path, record)["pending"]
    assert (row["verdict"], row["reasonCode"], row["funnelBucket"]) == (
        "INVALID",
        "UPSTREAM_IDENTITY_TOO_SPARSE",
        "SOURCE_SPECIFIC",
    )


def test_field_misses_leave_a_valid_asset_valid(run_files, tmp_path):
    """Only an asset that would stay PENDING takes a field reason. One the
    output already shows VALID keeps its verdict whatever its fields say."""

    def record(recorder: CoverageRecorder) -> None:
        recorder.field_missing(f"{CONN}/internal", NoUpstreamData, 2)

    row = _field_rows(run_files, tmp_path, record)["internal"]
    assert (row["verdict"], row["reasonCode"], row["funnelBucket"]) == (
        "VALID",
        None,
        None,
    )


def test_with_no_field_misses_nothing_changes(run_files, tmp_path):
    got = _field_rows(run_files, tmp_path, lambda recorder: None)
    assert (got["pending"]["verdict"], got["pending"]["reasonCode"]) == (
        "PENDING",
        None,
    )
    assert (got["internal"]["verdict"], got["internal"]["reasonCode"]) == (
        "VALID",
        None,
    )


@pytest.mark.parametrize(
    "codes",
    [[NonSqlSource], ["FIELD_NOBODY_DECLARED"]],
    ids=["expected-by-design", "unregistered"],
)
def test_field_reasons_that_explain_nothing_change_nothing(run_files, tmp_path, codes):
    """A field reason that expects no lineage is not a gap, and a code no
    reason class declares can't say why: neither makes the asset INVALID."""

    def record(recorder: CoverageRecorder) -> None:
        for code in codes:
            recorder.field_missing(f"{CONN}/pending", code, 5)
            recorder.field_missing(f"{CONN}/internal", code, 5)

    got = _field_rows(run_files, tmp_path, record)
    assert (got["pending"]["verdict"], got["pending"]["reasonCode"]) == (
        "PENDING",
        None,
    )
    assert (got["internal"]["verdict"], got["internal"]["reasonCode"]) == (
        "VALID",
        None,
    )


def test_a_tie_between_field_reasons_goes_to_the_first_recorded(run_files, tmp_path):
    def record(recorder: CoverageRecorder) -> None:
        recorder.field_missing(f"{CONN}/pending", NoUpstreamData, 4)
        recorder.field_missing(f"{CONN}/pending", UpstreamIdentityTooSparse, 4)
        recorder.field_missing(f"{CONN}/pending", NonSqlSource, 9)  # expected

    row = _field_rows(run_files, tmp_path, record)["pending"]
    assert (row["verdict"], row["reasonCode"]) == ("INVALID", "NO_UPSTREAM_DATA")


def test_an_asset_level_partial_still_comes_first(run_files, tmp_path):
    def record(recorder: CoverageRecorder) -> None:
        recorder.partial(f"{CONN}/pending", CustomSqlParserFailure)
        recorder.field_missing(f"{CONN}/pending", NoUpstreamData, 9)

    row = _field_rows(run_files, tmp_path, record)["pending"]
    assert (row["verdict"], row["reasonCode"]) == (
        "PENDING",
        "CUSTOM_SQL_PARSER_FAILURE",
    )
