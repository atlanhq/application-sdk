"""The calls an app makes (``coverage.*``), the recorder behind them, and the
type-level reason. None of them may raise or change what the app does."""

from __future__ import annotations

import json
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from application_sdk.observability.lineage import (
    AssetRule,
    CoverageRecorder,
    CoverageSpec,
    CustomSqlParserFailure,
    LineageDisabledBySetting,
    ReasonRegistry,
    UpstreamIdentityTooSparse,
    coverage,
    run_coverage_step,
)
from application_sdk.observability.lineage.run import ASSETS_FILE

CONN = "default/bi/1"
SPEC = CoverageSpec(
    app_name="bi",
    assets=(AssetRule("BiDataset"), AssetRule("BiBook")),
    sql_connectors=frozenset({"snowflake"}),
)


def entity(type_name: str, name: str) -> dict:
    return {
        "typeName": type_name,
        "attributes": {"qualifiedName": f"{CONN}/{name}", "name": name},
    }


def process(name: str, output: str, inputs: list) -> dict:
    return {
        "typeName": "Process",
        "attributes": {
            "qualifiedName": f"{CONN}/{name}",
            "inputs": inputs,
            "outputs": [
                {
                    "typeName": "X",
                    "uniqueAttributes": {"qualifiedName": f"{CONN}/{output}"},
                }
            ],
        },
    }


def link(name: str) -> dict:
    return {"typeName": "X", "uniqueAttributes": {"qualifiedName": f"{CONN}/{name}"}}


@pytest.fixture
def run_files(tmp_path: Path) -> list[str]:
    records = [
        entity("BiDataset", "built"),
        entity("BiDataset", "bare"),
        entity("BiBook", "book-with"),
        entity("BiBook", "book-without"),
        entity("BiBook", "book-flagged"),
        process("p1", "built", [link("bare")]),
        process("p2", "book-with", [link("built")]),
    ]
    path = tmp_path / "t" / "all.json"
    path.parent.mkdir(parents=True)
    path.write_text("".join(json.dumps(r) + "\n" for r in records))
    return [str(path)]


def rows(out: Path) -> dict[str, dict]:
    lines = (out / ASSETS_FILE).read_text().splitlines()
    return {json.loads(x)["name"]: json.loads(x) for x in lines}


# -- with coverage off, every call returns at once --------------------------------


def test_every_call_is_a_no_op_with_no_recorder():
    assert coverage.recording() is False
    coverage.missing(CustomSqlParserFailure, asset="a")
    coverage.partial(CustomSqlParserFailure, asset="a")
    coverage.unusable(CustomSqlParserFailure, asset="a")
    coverage.note("a", kind="x")
    coverage.field_missing("FIELD_X", parent="a")
    coverage.missing_for_type("BiBook", LineageDisabledBySetting)
    coverage.merge(b"not json")
    assert coverage.export() == b""
    assert coverage.recorded("a") is None
    with coverage.asset("a"):
        coverage.missing(CustomSqlParserFailure)
    assert coverage.bound(lambda: 7)() == 7


# -- the calls reach the recorder in scope ----------------------------------------


def test_calls_reach_the_recorder_in_scope():
    with coverage.use(CoverageRecorder()) as recorder:
        assert coverage.recording() is True
        coverage.missing(CustomSqlParserFailure, asset="a", details={"line": 3})
        coverage.partial(UpstreamIdentityTooSparse, asset="a")
        coverage.unusable("SOME_CODE", asset="b")
        coverage.note("a", kind="extract")
        coverage.field_missing("FIELD_X", parent="a", count=2)
        coverage.missing_for_type("BiBook", LineageDisabledBySetting, basis="s=off")
        assert coverage.recorded("a").missing == ["CUSTOM_SQL_PARSER_FAILURE"]
    assert coverage.recording() is False
    held = recorder.get("a")
    assert held.partial == ["UPSTREAM_IDENTITY_TOO_SPARSE"]
    assert held.details == {"CUSTOM_SQL_PARSER_FAILURE": {"line": 3}}
    assert held.attributes == {"kind": "extract"}
    assert dict(held.field_missing) == {"FIELD_X": 2}
    assert recorder.get("b").unusable == ["SOME_CODE"]
    assert recorder.type_reason("BiBook") == ("LINEAGE_DISABLED_BY_SETTING", "s=off")
    assert recorder.skipped_calls == 0


def test_an_asset_block_names_the_asset_and_blocks_nest():
    with coverage.use(CoverageRecorder()) as recorder:
        with coverage.asset("outer"):
            coverage.missing(CustomSqlParserFailure)
            with coverage.asset("inner"):
                coverage.missing(UpstreamIdentityTooSparse)
                coverage.note(kind="x")
            coverage.partial(UpstreamIdentityTooSparse)
            # An explicit asset wins over the block.
            coverage.missing(CustomSqlParserFailure, asset="other")
    assert recorder.get("outer").missing == ["CUSTOM_SQL_PARSER_FAILURE"]
    assert recorder.get("outer").partial == ["UPSTREAM_IDENTITY_TOO_SPARSE"]
    assert recorder.get("inner").missing == ["UPSTREAM_IDENTITY_TOO_SPARSE"]
    assert recorder.get("inner").attributes == {"kind": "x"}
    assert recorder.get("other").missing == ["CUSTOM_SQL_PARSER_FAILURE"]


def test_a_call_with_no_asset_and_no_block_is_counted(run_files, tmp_path):
    with coverage.use(CoverageRecorder()) as recorder:
        coverage.missing(CustomSqlParserFailure)
        coverage.note(kind="x")
        coverage.field_missing("FIELD_X")
    assert recorder.skipped_calls == 3
    summary = run_coverage_step(
        run_files, str(tmp_path / "cov"), SPEC, recorder, ReasonRegistry()
    )
    assert summary["warnings"] == ["RECORDER_SKIPPED_CALLS"]


# -- an exception that leaves a block is recorded and raised again, unchanged -----


def test_an_exception_leaving_a_block_is_recorded_and_raised_unchanged():
    boom = ValueError("the app's own error")
    with coverage.use(CoverageRecorder()) as recorder:
        with pytest.raises(ValueError, match="the app's own error") as caught:
            with coverage.asset("a"):
                raise boom
        assert caught.value is boom
        # The scope is closed again: the next call has no asset.
        coverage.missing(CustomSqlParserFailure)
    assert recorder.get("a").partial == ["EDGE_BUILD_FAILED"]
    assert recorder.get("a").details == {
        "EDGE_BUILD_FAILED": {"exception": "ValueError"}
    }
    assert recorder.skipped_calls == 1


def test_an_exception_the_app_catches_inside_a_block_is_not_recorded():
    with coverage.use(CoverageRecorder()) as recorder:
        with coverage.asset("a"):
            try:
                raise ValueError("handled")
            except ValueError:
                pass
    assert recorder.get("a") is None


def test_a_block_never_swallows_and_never_records_an_interrupt():
    with coverage.use(CoverageRecorder()) as recorder:
        with pytest.raises(KeyboardInterrupt):
            with coverage.asset("a"):
                raise KeyboardInterrupt
    assert recorder.get("a") is None


@pytest.mark.parametrize("key", [None, 3, object()])
def test_a_block_with_an_odd_key_still_runs_its_body(key):
    ran = []
    with coverage.use(CoverageRecorder()):
        with coverage.asset(key):  # type: ignore[arg-type]
            ran.append(1)
    assert ran == [1]


# -- a recorder that breaks never breaks the app ----------------------------------


class Broken(CoverageRecorder):
    def _get(self, key):
        raise RuntimeError("recorder bug")


def test_a_recorder_error_stops_recording_and_is_swallowed():
    with coverage.use(Broken()) as recorder:
        coverage.missing(CustomSqlParserFailure, asset="a")
        coverage.partial(CustomSqlParserFailure, asset="a")
        coverage.note("a", kind="x")
        with coverage.asset("a"):
            coverage.missing(CustomSqlParserFailure)
    assert recorder.enabled is False
    assert recorder.error == "RuntimeError"


class NotARecorder:
    """Something that is not a recorder, bound by mistake."""


def test_a_wrong_object_in_scope_is_swallowed():
    with coverage.use(NotARecorder()):  # type: ignore[arg-type]
        coverage.missing(CustomSqlParserFailure, asset="a")
        coverage.note("a", kind="x")
        coverage.field_missing("X", parent="a")
        coverage.missing_for_type("BiBook", LineageDisabledBySetting)
        assert coverage.export() == b""
        coverage.merge(b"{}")


# -- threads and process pools ----------------------------------------------------


def test_a_bare_thread_records_nothing_and_a_bound_one_does():
    with coverage.use(CoverageRecorder()) as recorder:

        def work(name: str) -> None:
            coverage.missing(CustomSqlParserFailure, asset=name)

        bare = threading.Thread(target=work, args=("bare",))
        bare.start()
        bare.join()
        with ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(coverage.bound(work), [f"k{i}" for i in range(200)]))
    assert recorder.get("bare") is None
    assert recorder.recorded_keys == 200


def test_bound_carries_the_asset_in_scope_and_returns_what_the_function_does():
    with coverage.use(CoverageRecorder()) as recorder:
        with coverage.asset("a"):
            run = coverage.bound(lambda: coverage.missing(CustomSqlParserFailure) or 5)
        thread_result = []
        thread = threading.Thread(target=lambda: thread_result.append(run()))
        thread.start()
        thread.join()
    assert thread_result == [5]
    assert recorder.get("a").missing == ["CUSTOM_SQL_PARSER_FAILURE"]


def test_bound_does_not_swallow_the_function_s_error():
    with coverage.use(CoverageRecorder()):
        run = coverage.bound(lambda: 1 / 0)
    with pytest.raises(ZeroDivisionError):
        run()


def test_many_threads_share_one_recorder_without_losing_a_count():
    with coverage.use(CoverageRecorder()) as recorder:

        def work(_: int) -> None:
            for _ in range(200):
                coverage.field_missing("FIELD_X", parent="p")

        with ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(coverage.bound(work), range(8)))
    assert recorder.get("p").field_missing["FIELD_X"] == 1600


def test_what_a_child_exports_merges_into_the_parent():
    # The child: its own recorder, exported with its result.
    with coverage.collect() as child:
        coverage.missing(CustomSqlParserFailure, asset="a", details={"n": 1})
        coverage.field_missing("FIELD_X", parent="a", count=2)
        exported = coverage.export()
    assert child is not None
    # The parent: the activity's recorder.
    with coverage.use(CoverageRecorder()) as parent:
        coverage.missing(UpstreamIdentityTooSparse, asset="a")
        coverage.field_missing("FIELD_X", parent="a")
        coverage.merge(exported)
        coverage.merge(b"")
        coverage.merge(b"\x00 not a recorder")
    held = parent.get("a")
    # The parent's own reason came first and stands.
    assert held.missing == ["UPSTREAM_IDENTITY_TOO_SPARSE", "CUSTOM_SQL_PARSER_FAILURE"]
    assert held.field_missing["FIELD_X"] == 3
    assert held.details == {"CUSTOM_SQL_PARSER_FAILURE": {"n": 1}}
    # The unreadable bytes are an empty recorder that carries its error.
    assert parent.error == "JSONDecodeError"


# -- a reason for a whole type ----------------------------------------------------


def test_a_type_reason_explains_only_assets_with_no_process(run_files, tmp_path):
    recorder = CoverageRecorder()
    recorder.missing_for_type(
        "BiBook", LineageDisabledBySetting, "setting=include_book_lineage:false"
    )
    # A path recorded its own miss on the way: the setting still explains it.
    recorder.missing(f"{CONN}/book-without", CustomSqlParserFailure)
    # The app flagged this one itself: that is not the setting.
    recorder.unusable(f"{CONN}/book-flagged", CustomSqlParserFailure)
    summary = run_coverage_step(
        run_files, str(tmp_path / "cov"), SPEC, recorder, ReasonRegistry()
    )
    got = rows(tmp_path / "cov")
    assert (summary["coverageStatus"], summary["warnings"]) == ("OK", [])
    assert (got["book-with"]["verdict"], got["book-with"]["reasonCode"]) == (
        "VALID",
        None,
    )
    without = got["book-without"]
    assert (without["verdict"], without["reasonCode"], without["expectedBasis"]) == (
        "VALID_NONE",
        "LINEAGE_DISABLED_BY_SETTING",
        "setting=include_book_lineage:false",
    )
    assert without["failedAttempts"] == ["CUSTOM_SQL_PARSER_FAILURE"]
    assert (got["book-flagged"]["verdict"], got["book-flagged"]["reasonCode"]) == (
        "MISSING",
        "CUSTOM_SQL_PARSER_FAILURE",
    )
    # Another type is untouched.
    assert got["bare"]["reasonCode"] == "UNINSTRUMENTED_PATH"


def test_a_type_reason_survives_a_save_and_the_first_one_stands(run_files, tmp_path):
    recorder = CoverageRecorder()
    recorder.missing_for_type("BiBook", LineageDisabledBySetting, "first")
    recorder.missing_for_type("BiBook", CustomSqlParserFailure, "second")
    path = str(tmp_path / "recorded.json")
    recorder.save(path)
    loaded = CoverageRecorder.load(path)
    assert loaded.type_reason("BiBook") == ("LINEAGE_DISABLED_BY_SETTING", "first")
    direct = run_coverage_step(
        run_files, str(tmp_path / "a"), SPEC, recorder, ReasonRegistry()
    )
    again = run_coverage_step(
        run_files, str(tmp_path / "b"), SPEC, loaded, ReasonRegistry()
    )
    assert direct["verdicts"] == again["verdicts"]
    assert rows(tmp_path / "a") == rows(tmp_path / "b")


@pytest.mark.parametrize("type_name, reason", [("", "X"), (None, "X"), ("BiBook", 3)])
def test_a_type_reason_that_is_not_usable_is_skipped(type_name, reason):
    recorder = CoverageRecorder()
    recorder.missing_for_type(type_name, reason)
    assert recorder.skipped_calls == 1
    assert recorder.type_reason("BiBook") is None


def test_an_unregistered_type_reason_code_degrades_the_run(run_files, tmp_path):
    recorder = CoverageRecorder()
    recorder.missing_for_type("BiBook", "NOT_A_CODE")
    summary = run_coverage_step(
        run_files, str(tmp_path / "cov"), SPEC, recorder, ReasonRegistry()
    )
    assert summary["warnings"] == ["UNREGISTERED_REASON_CODES"]


# -- merging recorders ------------------------------------------------------------


def test_a_merge_keeps_the_first_recorder_s_reasons_first():
    first, second = CoverageRecorder(), CoverageRecorder()
    first.missing("a", CustomSqlParserFailure, {"from": "first"})
    first.note("a", kind="first", only_first=1)
    second.missing("a", UpstreamIdentityTooSparse)
    second.missing("a", CustomSqlParserFailure, {"from": "second"})
    second.note("a", kind="second")
    second.partial("b", CustomSqlParserFailure)
    second.missing_for_type("BiBook", LineageDisabledBySetting)
    second.skipped_calls = 2
    second.error = "Later"
    first.merge(second)
    held = first.get("a")
    assert held.missing == ["CUSTOM_SQL_PARSER_FAILURE", "UPSTREAM_IDENTITY_TOO_SPARSE"]
    assert held.details == {"CUSTOM_SQL_PARSER_FAILURE": {"from": "first"}}
    assert held.attributes == {"kind": "second", "only_first": 1}
    assert first.get("b").partial == ["CUSTOM_SQL_PARSER_FAILURE"]
    assert first.type_reason("BiBook") == ("LINEAGE_DISABLED_BY_SETTING", None)
    assert (first.skipped_calls, first.error) == (2, "Later")
    assert (
        first.reason_class("UPSTREAM_IDENTITY_TOO_SPARSE") is UpstreamIdentityTooSparse
    )


def test_a_merge_never_raises():
    recorder = CoverageRecorder()
    recorder.merge(object())  # type: ignore[arg-type]
    assert recorder.error == "AttributeError"


def test_bytes_round_trip_like_a_file(tmp_path):
    recorder = CoverageRecorder()
    recorder.missing("a", CustomSqlParserFailure, {"n": 1})
    recorder.field_missing("a", "FIELD_X", 2)
    path = tmp_path / "recorded.json"
    recorder.save(str(path))
    assert path.read_bytes() == recorder.dumps()
    again = CoverageRecorder.loads(recorder.dumps())
    assert again.dumps() == recorder.dumps()
    assert again.has_records() and not CoverageRecorder().has_records()


# -- reasons register themselves --------------------------------------------------


def test_a_registry_for_a_package_finds_the_reasons_it_defined():
    from tests.unit.observability.lineage import _coverage_app

    registry = ReasonRegistry.for_package(_coverage_app.__name__)
    assert registry.get("APP_ONLY_REASON") is _coverage_app.AppOnlyReason
    # The SDK's own are always there; another package's are not.
    assert registry.get("CUSTOM_SQL_PARSER_FAILURE") is CustomSqlParserFailure
    assert "APP_ONLY_REASON" not in ReasonRegistry.for_package("some_other_package")


def test_a_code_declared_twice_in_a_package_is_named_not_raised():
    import types

    module = types.ModuleType("clashing_pkg.reasons")

    def declare(name: str) -> None:
        body = {"code": "CLASHING_CODE", "__module__": module.__name__}
        type(name, (CustomSqlParserFailure,), body)

    declare("First")
    declare("Second")
    registry = ReasonRegistry.for_package("clashing_pkg")
    assert registry.clashes == ["CLASHING_CODE"]
    assert registry.get("CLASHING_CODE").__name__ == "First"


def test_a_rebuilt_reason_class_is_not_listed_under_the_sdk():
    recorder = CoverageRecorder()

    class Local(CustomSqlParserFailure):
        code = "ONLY_IN_A_FILE"

    recorder.missing("a", Local)
    CoverageRecorder.loads(recorder.dumps())
    assert "ONLY_IN_A_FILE" not in ReasonRegistry.for_package("application_sdk")
