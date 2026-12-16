"""The coverage task and the interceptor that feeds it. Neither may raise."""

from __future__ import annotations

import asyncio
import contextlib
import json
from concurrent.futures.process import BrokenProcessPool
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest

from application_sdk.contracts.base import Input, Output
from application_sdk.contracts.lineage_coverage import (
    LineageCoverageInput,
    LineageCoverageOutput,
)
from application_sdk.execution._temporal.interceptors import (
    lineage_coverage as interceptor_module,
)
from application_sdk.execution._temporal.interceptors.lineage_coverage import (
    LineageCoverageInterceptor,
)
from application_sdk.execution.settings import load_interceptor_settings
from application_sdk.observability.lineage import (
    CoverageRecorder,
    CustomSqlParserFailure,
    UpstreamIdentityTooSparse,
    coverage,
)
from application_sdk.observability.lineage import _task as task_module
from application_sdk.observability.lineage._task import (
    RECORDED_FILE,
    classify_run,
    merge_parts,
    part_key,
    run_lineage_coverage,
)
from application_sdk.observability.lineage.run import (
    ASSETS_FILE,
    REFS_FILE,
    SUMMARY_FILE,
)
from tests.unit.observability.lineage import _coverage_app
from tests.unit.observability.lineage._coverage_app import (
    FakeApp,
    NoSpecApp,
)
from tests.unit.private_stdlib import private_stdlib


# v3.58.1 has no shared test doubles module and no replay fixture app: the
# doubles and the two contracts this file needs.
@dataclass
class ActivityInfo:
    activity_id: str = "act-id"
    activity_type: str = "TestActivity"
    attempt: int = 1
    started_time: datetime = field(default_factory=lambda: datetime.now(UTC))
    scheduled_time: datetime = field(default_factory=lambda: datetime.now(UTC))
    start_to_close_timeout: timedelta | None = None
    schedule_to_close_timeout: timedelta | None = None
    heartbeat_timeout: timedelta | None = None


@dataclass
class ExecuteInput:
    fn: Any = None
    args: list[Any] = field(default_factory=list)


class ReplayInput(Input):
    value: int = 0


class ReplayOutput(Output):
    result: int = 0


CONN = "default/bi/1"
APP = _coverage_app.__name__
#: The real download wrapper; the ``local_task`` fixture replaces it.
REAL_FETCH = task_module._fetch


def entity(type_name: str, name: str) -> dict:
    return {
        "typeName": type_name,
        "attributes": {"qualifiedName": f"{CONN}/{name}", "name": name},
    }


def link(name: str) -> dict:
    return {"typeName": "X", "uniqueAttributes": {"qualifiedName": f"{CONN}/{name}"}}


@pytest.fixture
def output_dir(tmp_path: Path) -> Path:
    records = [
        entity("BiDataset", "built"),
        entity("BiDataset", "bare"),
        entity("BiDataset", "app-reason"),
        {
            "typeName": "Process",
            "attributes": {
                "qualifiedName": f"{CONN}/p1",
                "inputs": [link("bare")],
                "outputs": [link("built")],
            },
        },
    ]
    out = tmp_path / "run" / "transformed"
    (out / "assets").mkdir(parents=True)
    (out / "assets" / "result-0.json").write_text(
        "".join(json.dumps(r) + "\n" for r in records)
    )
    return out


def write_part(directory: Path, name: str, recorder: CoverageRecorder, started: str):
    payload = json.loads(recorder.dumps())
    payload["startedAt"] = started
    directory.mkdir(parents=True, exist_ok=True)
    (directory / f"{name}.json").write_text(json.dumps(payload))


def read_rows(directory: Path) -> dict[str, dict]:
    lines = (directory / ASSETS_FILE).read_text().splitlines()
    return {json.loads(x)["name"]: json.loads(x) for x in lines}


# -- parts ------------------------------------------------------------------------


def test_parts_merge_in_activity_start_order(tmp_path):
    later, earlier = CoverageRecorder(), CoverageRecorder()
    later.missing("a", UpstreamIdentityTooSparse)
    earlier.missing("a", CustomSqlParserFailure)
    # File names sort the other way round: the start time decides.
    write_part(tmp_path, "a-later", later, "2026-01-01T00:00:09+00:00")
    write_part(tmp_path, "z-earlier", earlier, "2026-01-01T00:00:01+00:00")
    merged = merge_parts(str(tmp_path))
    assert merged.get("a").missing == [
        "CUSTOM_SQL_PARSER_FAILURE",
        "UPSTREAM_IDENTITY_TOO_SPARSE",
    ]
    assert (merged.unreadable_parts, merged.error) == (0, None)


def test_an_unreadable_part_is_counted_and_the_rest_kept(tmp_path):
    good = CoverageRecorder()
    good.missing("a", CustomSqlParserFailure)
    write_part(tmp_path, "good", good, "2026-01-01T00:00:01+00:00")
    (tmp_path / "truncated.json").write_text('{"keys": {"a"')
    (tmp_path / "a-list.json").write_text("[]")
    merged = merge_parts(str(tmp_path))
    assert merged.unreadable_parts == 2
    assert merged.get("a").missing == ["CUSTOM_SQL_PARSER_FAILURE"]


def test_no_parts_is_an_empty_recorder(tmp_path):
    merged = merge_parts(str(tmp_path / "nothing-here"))
    assert (merged.recorded_keys, merged.unreadable_parts, merged.error) == (0, 0, None)


def test_a_part_key_is_safe_and_stable():
    key = part_key("artifacts/apps/bi/workflows/wf/run/", "7/../x y")
    assert (
        key == "artifacts/apps/bi/workflows/wf/run/lineage-coverage/parts/7_.._x_y.json"
    )
    assert part_key("p", "") == "p/lineage-coverage/parts/activity.json"


# -- the classifier the child process runs ---------------------------------------


def test_classify_run_reads_the_app_by_name(output_dir, tmp_path):
    coverage_dir = tmp_path / "cov"
    coverage_dir.mkdir()
    recorder = CoverageRecorder()
    # A code string: only the app's own registry knows it.
    recorder.missing(f"{CONN}/app-reason", "APP_ONLY_REASON")
    recorder.save(str(coverage_dir / RECORDED_FILE))
    summary = classify_run(
        APP, "FakeApp", "bi", str(output_dir), str(coverage_dir), {"runId": "r"}
    )
    assert (summary["coverageStatus"], summary["warnings"]) == ("OK", [])
    assert summary["appName"] == "bi"
    got = read_rows(coverage_dir)
    assert got["built"]["verdict"] == "VALID"
    assert got["app-reason"]["reasonCode"] == "APP_ONLY_REASON"
    assert got["bare"]["reasonCode"] == "UNINSTRUMENTED_PATH"


@pytest.mark.parametrize(
    "module, qualname",
    [("no.such.module", "X"), (APP, "NoSuchClass"), (APP, "NoSpecApp")],
)
def test_classify_run_never_raises(module, qualname, output_dir, tmp_path):
    summary = classify_run(
        module, qualname, "bi", str(output_dir), str(tmp_path / "cov"), {}
    )
    assert summary["coverageStatus"] == "FAILED"
    assert summary["outcome"]["lineage_coverage_status"] == "FAILED"


def test_an_app_s_refine_hook_that_raises_costs_no_rows(output_dir, tmp_path):
    coverage_dir = tmp_path / "cov"
    coverage_dir.mkdir()
    summary = classify_run(
        APP, "RefiningApp", "bi", str(output_dir), str(coverage_dir), {}
    )
    assert summary["warnings"] == ["REFINE_ERRORS"]
    assert len(read_rows(coverage_dir)) == 3


async def test_classify_run_works_in_a_child_process(output_dir, tmp_path):
    from application_sdk._runtime.offload import run_best_effort

    coverage_dir = tmp_path / "cov"
    coverage_dir.mkdir()
    CoverageRecorder().save(str(coverage_dir / RECORDED_FILE))
    summary = await run_best_effort(
        classify_run,
        APP,
        "FakeApp",
        "bi",
        str(output_dir),
        str(coverage_dir),
        {"runId": "r"},
        label="Lineage coverage",
        logger=task_module.logger,
        timeout=120,
        max_workers=1,
    )
    assert summary is not None and summary["coverageStatus"] == "OK"
    assert len(read_rows(coverage_dir)) == 3


async def test_a_running_classify_holds_no_shared_child(tmp_path, monkeypatch):
    """On a 1-CPU pod the default pool is one child wide. A classify of up to
    its whole timeout must not sit in it, or upload validation queues behind."""
    from application_sdk._runtime import offload

    monkeypatch.setattr(offload, "_default_process_pool_max_workers", lambda: 1)
    monkeypatch.setattr(task_module, "classify_run", _coverage_app.slow_classify)
    classifying = asyncio.ensure_future(
        task_module._classify(
            FakeApp(),  # type: ignore[arg-type]
            str(tmp_path),
            str(tmp_path),
            {},
            None,
        )
    )
    try:
        await asyncio.sleep(0.5)
        other = await offload.run_best_effort(
            _coverage_app.quick, 1, label="Other", logger=task_module.logger, timeout=60
        )
        assert other == 2
        assert not classifying.done()
    finally:
        classifying.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await classifying


# -- the task ---------------------------------------------------------------------


@pytest.fixture
def local_task(monkeypatch, tmp_path):
    """The task with no object store: the output is read from the local folder,
    and uploads are recorded, not sent."""
    uploads: list[tuple[str, str]] = []

    async def fake_upload_prefix(local_dir, prefix, store=None, **_):
        files = {p.name: p.read_bytes() for p in Path(local_dir).iterdir()}
        uploads.append((prefix, json.dumps(sorted(files))))
        fake_upload_prefix.files = files  # type: ignore[attr-defined]
        return []

    monkeypatch.setattr(task_module, "_ISOLATE", False)
    monkeypatch.setattr(task_module, "coverage_enabled", lambda: True)
    monkeypatch.setattr(task_module, "_fetch", AsyncMock(return_value=0))
    monkeypatch.setattr(task_module, "_run_prefix", lambda: "")
    monkeypatch.setattr("application_sdk.storage.upload_prefix", fake_upload_prefix)
    monkeypatch.setattr(
        "application_sdk.constants.TEMPORARY_PATH", str(tmp_path / "tmp")
    )
    FakeApp.stored.clear()
    FakeApp.store_result = "OK"
    fake_upload_prefix.uploads = uploads  # type: ignore[attr-defined]
    return fake_upload_prefix


async def test_the_task_writes_the_three_files_and_reports(local_task, output_dir):
    out = await run_lineage_coverage(
        FakeApp(),  # type: ignore[arg-type]
        LineageCoverageInput(
            output_prefix=str(output_dir),
            settings={"includeBookLineage": False},
            connection_qualified_name=CONN,
        ),
    )
    assert isinstance(out, LineageCoverageOutput)
    assert (out.coverage_status, out.error, out.warnings) == ("OK", "", [])
    assert (out.asset_rows, out.ref_rows) == (3, 0)
    assert out.coverage_rate == pytest.approx(1 / 3)
    assert out.coverage_prefix == f"{output_dir.parent}/lineage-coverage"
    assert (out.store_status, out.store_error) == ("OK", "")
    files = local_task.files
    assert set(files) == {ASSETS_FILE, REFS_FILE, SUMMARY_FILE, RECORDED_FILE}
    summary = json.loads(files[SUMMARY_FILE])
    assert summary["run"]["runId"] == "run-1"
    assert summary["run"]["workflowId"] == "wf-1"
    assert summary["run"]["appVersion"] == "1.2.3"
    assert summary["run"]["settings"] == {"includeBookLineage": False}
    assert summary["run"]["connectionQualifiedName"] == CONN
    assert FakeApp.stored and FakeApp.stored[0][1] == "OK"


async def test_no_spec_or_coverage_off_is_skipped(local_task, output_dir, monkeypatch):
    request = LineageCoverageInput(output_prefix=str(output_dir))
    out = await run_lineage_coverage(NoSpecApp(), request)  # type: ignore[arg-type]
    assert out.coverage_status == "SKIPPED"
    monkeypatch.setattr(task_module, "coverage_enabled", lambda: False)
    out = await run_lineage_coverage(FakeApp(), request)  # type: ignore[arg-type]
    assert out.coverage_status == "SKIPPED"
    assert local_task.uploads == []


@pytest.mark.parametrize(
    "cause", ["OutputNotFound", "OutputDownloadFailed", "InsufficientDisk"]
)
async def test_an_output_that_can_t_be_read_still_reaches_the_store(
    local_task, tmp_path, monkeypatch, cause
):
    """Nothing is classified, but the store still gets the run's FAILED row
    and the summary and the log name the real cause."""
    from application_sdk.observability.lineage import run as run_module

    if cause == "OutputDownloadFailed":
        monkeypatch.setattr(task_module, "_fetch", AsyncMock(return_value=None))
    if cause == "InsufficientDisk":
        monkeypatch.setattr(task_module, "_fits_on_disk", AsyncMock(return_value=False))
    warned: list[tuple] = []
    monkeypatch.setattr(
        run_module.logger, "warning", lambda *args, **kwargs: warned.append(args)
    )
    out = await run_lineage_coverage(
        FakeApp(),  # type: ignore[arg-type]
        LineageCoverageInput(output_prefix=str(tmp_path / "missing" / "transformed")),
    )
    assert (out.coverage_status, out.error) == ("FAILED", cause)
    assert [status for _, status in FakeApp.stored] == ["FAILED"]
    assert json.loads(local_task.files[SUMMARY_FILE])["coverageError"] == cause
    assert any(cause in args for args in warned)


@pytest.mark.parametrize("name", ["result-0.parquet", "result-0.jsonl", "a.json.gz"])
async def test_output_with_no_json_file_is_degraded_not_ok(local_task, tmp_path, name):
    """The task reads ``*.json`` only. Output in any other form gives zero
    rows, which must not read as a clean run."""
    out = tmp_path / "run" / "transformed"
    out.mkdir(parents=True)
    (out / name).write_bytes(b"not read")
    result = await run_lineage_coverage(
        FakeApp(),  # type: ignore[arg-type]
        LineageCoverageInput(output_prefix=str(out)),
    )
    assert result.coverage_status == "DEGRADED"
    assert "NO_JSON_OUTPUT" in result.warnings
    assert result.asset_rows == 0


async def test_a_download_error_is_failed_even_with_a_local_copy(
    local_task, output_dir, monkeypatch
):
    """A worker that holds part of the output from an earlier step must not
    classify that part when the download fails: the run reads FAILED."""
    monkeypatch.setattr(task_module, "_fetch", REAL_FETCH)
    monkeypatch.setattr(
        "application_sdk.storage.download_prefix",
        AsyncMock(side_effect=OSError("connection reset")),
    )
    out = await run_lineage_coverage(
        FakeApp(),  # type: ignore[arg-type]
        LineageCoverageInput(output_prefix=str(output_dir)),
    )
    assert (out.coverage_status, out.error) == ("FAILED", "OutputDownloadFailed")
    # Only the FAILED summary goes up: nothing was classified.
    assert [json.loads(files) for _, files in local_task.uploads] == [[SUMMARY_FILE]]


async def test_no_object_store_reads_the_local_folder(
    local_task, output_dir, monkeypatch
):
    """Local development has no object store: the prefix is the folder."""
    from application_sdk.storage.errors import ObjectStoreNotProvidedError

    monkeypatch.setattr(task_module, "_fetch", REAL_FETCH)
    monkeypatch.setattr(
        "application_sdk.storage.download_prefix",
        AsyncMock(side_effect=ObjectStoreNotProvidedError()),
    )
    out = await run_lineage_coverage(
        FakeApp(),  # type: ignore[arg-type]
        LineageCoverageInput(output_prefix=str(output_dir)),
    )
    assert (out.coverage_status, out.asset_rows) == ("OK", 3)


async def test_a_parts_download_error_is_degraded(local_task, output_dir, monkeypatch):
    """Reasons the activities saved but the task could not fetch are missing,
    so their assets would read uninstrumented: not a clean run."""

    async def download(prefix, **kwargs):
        if prefix.endswith("lineage-coverage/parts"):
            raise OSError("connection reset")
        return []

    monkeypatch.setattr(task_module, "_fetch", REAL_FETCH)
    monkeypatch.setattr(task_module, "_run_prefix", lambda: "artifacts/run")
    monkeypatch.setattr("application_sdk.storage.download_prefix", download)
    out = await run_lineage_coverage(
        FakeApp(),  # type: ignore[arg-type]
        LineageCoverageInput(output_prefix=str(output_dir)),
    )
    assert out.coverage_status == "DEGRADED"
    assert out.error == "PartsDownloadFailed"


async def test_output_too_big_for_the_disk_is_not_downloaded(
    local_task, output_dir, monkeypatch
):
    """A second copy of the output must not fill the pod's disk under the
    app's other activities: no room, no download."""
    from types import SimpleNamespace

    listing = AsyncMock(return_value=[("a.json", 10**9, None)])
    download = AsyncMock(return_value=[])
    monkeypatch.setattr("application_sdk.storage.list_keys_with_meta", listing)
    monkeypatch.setattr("application_sdk.storage.download_prefix", download)
    fetch = AsyncMock(return_value=1)
    monkeypatch.setattr(task_module, "_fetch", fetch)
    with private_stdlib(task_module, "shutil") as local_shutil:
        monkeypatch.setattr(
            local_shutil,
            "disk_usage",
            lambda path: SimpleNamespace(total=2 * 10**9, used=0, free=10**9),
        )
        out = await run_lineage_coverage(
            FakeApp(),  # type: ignore[arg-type]
            LineageCoverageInput(output_prefix=str(output_dir)),
        )
    assert (out.coverage_status, out.error) == ("FAILED", "InsufficientDisk")
    listing.assert_awaited_once()
    fetch.assert_not_awaited()
    download.assert_not_awaited()
    # Only the FAILED summary goes up: nothing was classified.
    assert [json.loads(files) for _, files in local_task.uploads] == [[SUMMARY_FILE]]


async def test_output_that_fits_or_cannot_be_sized_is_downloaded(
    local_task, output_dir, monkeypatch
):
    from types import SimpleNamespace

    listings = (
        AsyncMock(return_value=[("a.json", 10**6, None)]),
        AsyncMock(side_effect=OSError("no store")),
    )
    with private_stdlib(task_module, "shutil") as local_shutil:
        monkeypatch.setattr(
            local_shutil,
            "disk_usage",
            lambda path: SimpleNamespace(total=10**12, used=0, free=10**12),
        )
        for listing in listings:
            monkeypatch.setattr("application_sdk.storage.list_keys_with_meta", listing)
            fetch = AsyncMock(return_value=0)
            monkeypatch.setattr(task_module, "_fetch", fetch)
            out = await run_lineage_coverage(
                FakeApp(),  # type: ignore[arg-type]
                LineageCoverageInput(output_prefix=str(output_dir)),
            )
            assert out.coverage_status == "OK"
            fetch.assert_awaited()


@pytest.mark.parametrize(
    "result, expected",
    [
        ("SKIPPED", ("SKIPPED", "")),
        (None, ("SKIPPED", "")),
        ("nonsense", ("FAILED", "nonsense")),
        (RuntimeError("lake down"), ("FAILED", "RuntimeError")),
    ],
)
async def test_the_store_hook_never_costs_the_files(
    result, expected, local_task, output_dir
):
    FakeApp.store_result = result
    out = await run_lineage_coverage(
        FakeApp(),  # type: ignore[arg-type]
        LineageCoverageInput(output_prefix=str(output_dir)),
    )
    assert out.coverage_status == "OK"
    assert (out.store_status, out.store_error) == expected
    assert ASSETS_FILE in local_task.files


async def test_a_failed_upload_is_reported(local_task, output_dir, monkeypatch):
    async def broken(*args, **kwargs):
        raise OSError("bucket gone")

    monkeypatch.setattr("application_sdk.storage.upload_prefix", broken)
    out = await run_lineage_coverage(
        FakeApp(),  # type: ignore[arg-type]
        LineageCoverageInput(output_prefix=str(output_dir)),
    )
    assert (out.coverage_status, out.error) == ("FAILED", "OSError")


@pytest.mark.parametrize("code", ["ENOSPC", "EDQUOT"])
async def test_a_full_disk_at_the_temp_folder_still_reaches_the_store(
    local_task, output_dir, monkeypatch, code
):
    """The task can't create its scratch folder: nothing is read, but the
    store still gets the run's FAILED row, naming the cause. A full quota is
    a full disk too."""
    import errno
    import os

    from application_sdk.observability.lineage import run as run_module

    def full(*args, **kwargs):
        number = getattr(errno, code)
        raise OSError(number, os.strerror(number))

    seen: list[dict] = []
    folders: list = []

    async def store(self, coverage_dir, summary):
        folders.append(coverage_dir)
        seen.append(summary)
        return "OK"

    monkeypatch.setattr(FakeApp, "store_lineage_coverage", store)
    warned: list[tuple] = []
    monkeypatch.setattr(
        run_module.logger, "warning", lambda *args, **kwargs: warned.append(args)
    )
    with private_stdlib(task_module, "tempfile") as local_tempfile:
        monkeypatch.setattr(local_tempfile, "mkdtemp", full)
        out = await run_lineage_coverage(
            FakeApp(),  # type: ignore[arg-type]
            LineageCoverageInput(output_prefix=str(output_dir)),
        )
    assert (out.coverage_status, out.error) == ("FAILED", "InsufficientDisk")
    assert [(s["coverageStatus"], s["coverageError"]) for s in seen] == [
        ("FAILED", "InsufficientDisk")
    ]
    assert out.store_status == "OK"
    # No folder at all: None, so a hook that joins a path to it fails loudly
    # instead of reading the worker's current directory.
    assert folders == [None]
    assert any("InsufficientDisk" in args for args in warned)


@pytest.mark.parametrize(
    "failure, cause",
    [
        (TimeoutError("classify ran out of time"), "ClassifyTimeout"),
        (BrokenProcessPool("the child died"), "ClassifyChildDied"),
    ],
    ids=["timeout", "child-died"],
)
async def test_a_classify_timeout_and_a_dead_child_read_differently(
    local_task, output_dir, monkeypatch, failure, cause
):
    from application_sdk._runtime import offload

    async def fail(*args, **kwargs):
        raise failure

    monkeypatch.setattr(task_module, "_ISOLATE", True)
    monkeypatch.setattr(offload, "run_fault_isolated", fail)
    monkeypatch.setattr(task_module, "run_fault_isolated", fail)
    out = await run_lineage_coverage(
        FakeApp(),  # type: ignore[arg-type]
        LineageCoverageInput(output_prefix=str(output_dir)),
    )
    assert (out.coverage_status, out.error) == ("FAILED", cause)
    assert json.loads(local_task.files[SUMMARY_FILE])["coverageError"] == cause
    assert [status for _, status in FakeApp.stored] == ["FAILED"]


async def test_a_failed_upload_keeps_the_failed_run_s_own_cause(
    local_task, tmp_path, monkeypatch
):
    """The run had already FAILED for its own reason; the summary's upload
    failing too must not replace that reason in the step's result."""

    async def broken(*args, **kwargs):
        raise OSError("bucket gone")

    monkeypatch.setattr("application_sdk.storage.upload_prefix", broken)
    out = await run_lineage_coverage(
        FakeApp(),  # type: ignore[arg-type]
        LineageCoverageInput(output_prefix=str(tmp_path / "missing" / "transformed")),
    )
    assert (out.coverage_status, out.error) == ("FAILED", "OutputNotFound")


async def test_a_classify_failure_logs_its_traceback(
    local_task, output_dir, monkeypatch
):
    """The row names the cause; the log keeps the traceback, so the raise
    site (in the child, or around it) can be found."""
    from application_sdk._runtime import offload
    from application_sdk.observability.lineage import run as run_module

    async def fail(*args, **kwargs):
        raise ValueError("pickling failed")

    logged: list[dict] = []
    monkeypatch.setattr(task_module, "_ISOLATE", True)
    monkeypatch.setattr(offload, "run_fault_isolated", fail)
    monkeypatch.setattr(task_module, "run_fault_isolated", fail)
    monkeypatch.setattr(
        run_module.logger, "warning", lambda *args, **kwargs: logged.append(kwargs)
    )
    out = await run_lineage_coverage(
        FakeApp(),  # type: ignore[arg-type]
        LineageCoverageInput(output_prefix=str(output_dir)),
    )
    assert (out.coverage_status, out.error) == ("FAILED", "ValueError")
    raised = [kw["exc_info"] for kw in logged if kw.get("exc_info") is not None]
    assert len(raised) == 1 and isinstance(raised[0], ValueError)
    assert raised[0].__traceback__ is not None


async def test_a_dead_child_is_failed_not_raised(local_task, output_dir, monkeypatch):
    monkeypatch.setattr(task_module, "classify_run", lambda *args: None)
    out = await run_lineage_coverage(
        FakeApp(),  # type: ignore[arg-type]
        LineageCoverageInput(output_prefix=str(output_dir)),
    )
    assert out.coverage_status == "FAILED"
    assert json.loads(local_task.files[SUMMARY_FILE])["coverageError"] == (
        "ChildProcessError"
    )
    # The app's store still hears about the run, so it can hold the gap.
    assert FakeApp.stored and FakeApp.stored[0][1] == "FAILED"


async def test_the_task_never_raises(local_task, output_dir, monkeypatch):
    monkeypatch.setattr(task_module, "_run", AsyncMock(side_effect=RuntimeError("x")))
    out = await run_lineage_coverage(
        FakeApp(),  # type: ignore[arg-type]
        LineageCoverageInput(output_prefix=str(output_dir)),
    )
    assert (out.coverage_status, out.error) == ("FAILED", "RuntimeError")


async def test_the_task_reads_the_parts_the_activities_saved(
    local_task, output_dir, monkeypatch
):
    part = CoverageRecorder()
    part.missing(f"{CONN}/bare", CustomSqlParserFailure)

    async def fetch(prefix, local_dir, store):
        if prefix.endswith("lineage-coverage/parts"):
            write_part(Path(local_dir), "act-1", part, "2026-01-01T00:00:01+00:00")
            return 1
        return 0

    monkeypatch.setattr(task_module, "_fetch", fetch)
    monkeypatch.setattr(task_module, "_run_prefix", lambda: "artifacts/run")
    out = await run_lineage_coverage(
        FakeApp(),  # type: ignore[arg-type]
        LineageCoverageInput(output_prefix=str(output_dir)),
    )
    assert out.coverage_status == "OK"
    rows = {
        json.loads(line)["name"]: json.loads(line)
        for line in local_task.files[ASSETS_FILE].splitlines()
    }
    assert rows["bare"]["reasonCode"] == "CUSTOM_SQL_PARSER_FAILURE"


def _all_with_lineage(tmp_path: Path) -> Path:
    """An output where the one declared asset has a Process."""
    out_dir = tmp_path / "run" / "transformed"
    (out_dir / "assets").mkdir(parents=True)
    records = [
        entity("BiDataset", "built"),
        {
            "typeName": "Process",
            "attributes": {
                "qualifiedName": f"{CONN}/p1",
                "inputs": [link("upstream")],
                "outputs": [link("built")],
            },
        },
    ]
    (out_dir / "assets" / "result-0.json").write_text(
        "".join(json.dumps(r) + "\n" for r in records)
    )
    return out_dir


def _parts_landing(monkeypatch, parts: dict[str, CoverageRecorder]) -> None:
    """The parts download lands ``parts``; the output is the local folder."""

    async def fetch(prefix, local_dir, store):
        if prefix.endswith("lineage-coverage/parts"):
            for name, recorder in parts.items():
                write_part(Path(local_dir), name, recorder, "2026-01-01T00:00:01+00:00")
            return len(parts)
        return 0

    monkeypatch.setattr(task_module, "_fetch", fetch)
    monkeypatch.setattr(task_module, "_run_prefix", lambda: "artifacts/run")


async def test_the_only_part_lost_is_degraded_even_with_full_lineage(
    local_task, tmp_path, monkeypatch
):
    """The lost part said the asset's lineage was partial. Without it the
    asset reads VALID; the run must not read OK."""
    _parts_landing(monkeypatch, {})
    out = await run_lineage_coverage(
        FakeApp(),  # type: ignore[arg-type]
        LineageCoverageInput(
            output_prefix=str(_all_with_lineage(tmp_path)), expected_parts=1
        ),
    )
    assert out.coverage_status == "DEGRADED"
    assert "RECORDER_PARTS_MISSING" in out.warnings


async def test_one_of_two_parts_lost_is_degraded(local_task, output_dir, monkeypatch):
    """The asset whose part was lost reads uninstrumented: not a clean run."""
    kept = CoverageRecorder()
    kept.missing(f"{CONN}/app-reason", CustomSqlParserFailure)
    _parts_landing(monkeypatch, {"1": kept})
    out = await run_lineage_coverage(
        FakeApp(),  # type: ignore[arg-type]
        LineageCoverageInput(output_prefix=str(output_dir), expected_parts=2),
    )
    assert out.coverage_status == "DEGRADED"
    assert "RECORDER_PARTS_MISSING" in out.warnings
    summary = json.loads(local_task.files[SUMMARY_FILE])
    assert summary["recorderPartsMissing"] == 1


async def test_every_part_present_is_ok(local_task, tmp_path, monkeypatch):
    _parts_landing(monkeypatch, {"1": CoverageRecorder(), "2": CoverageRecorder()})
    out = await run_lineage_coverage(
        FakeApp(),  # type: ignore[arg-type]
        LineageCoverageInput(
            output_prefix=str(_all_with_lineage(tmp_path)), expected_parts=2
        ),
    )
    assert (out.coverage_status, out.warnings) == ("OK", [])


# -- the interceptor --------------------------------------------------------------


def _info(**overrides) -> ActivityInfo:
    return ActivityInfo(activity_id="7", activity_type="bi:build_lineage", **overrides)


async def _run_activity(
    body, info: ActivityInfo, upload: AsyncMock, *, declares: bool = True
):
    """Run ``body`` as the activity under the interceptor. ``declares``:
    whether the activity's app declares a lineage coverage spec."""

    class Next:
        async def execute_activity(self, input):
            return await body()

    inbound = LineageCoverageInterceptor().intercept_activity(Next())  # type: ignore[arg-type]
    with (
        patch.object(interceptor_module, "_declares_coverage", return_value=declares),
        patch.object(interceptor_module.activity, "info", return_value=info),
        patch("application_sdk.storage.upload_file_from_bytes", upload),
        patch(
            "application_sdk.execution._temporal.activity_utils.build_output_path",
            return_value="artifacts/apps/bi/workflows/wf/run",
        ),
    ):
        return await inbound.execute_activity(ExecuteInput())  # type: ignore[arg-type]


async def test_the_interceptor_saves_what_the_activity_recorded():
    upload = AsyncMock()

    async def body():
        assert coverage.recording()
        coverage.missing(CustomSqlParserFailure, asset="a")
        return "done"

    started = datetime(2026, 1, 1, tzinfo=UTC)
    assert await _run_activity(body, _info(started_time=started), upload) == "done"
    assert coverage.recording() is False
    key, data = upload.await_args.args[:2]
    assert key == "artifacts/apps/bi/workflows/wf/run/lineage-coverage/parts/7.json"
    payload = json.loads(data)
    assert payload["keys"]["a"]["missing"] == ["CUSTOM_SQL_PARSER_FAILURE"]
    assert payload["startedAt"] == "2026-01-01T00:00:00+00:00"
    assert payload["activity"] == "bi:build_lineage"
    assert CoverageRecorder.loads(data).get("a").missing == [
        "CUSTOM_SQL_PARSER_FAILURE"
    ]


def test_the_coverage_step_is_told_how_many_parts_to_expect():
    """In workflow code, the interceptor counts the app's own activities as
    they start and puts the count on the coverage step's input."""
    from types import SimpleNamespace

    sent: list = []

    class Next:
        def start_activity(self, input):
            sent.append(input)
            return input.activity

        def start_local_activity(self, input):
            sent.append(input)
            return input.activity

    outbound = interceptor_module._CountingOutbound(Next())  # type: ignore[arg-type]
    for name in ("bi:extract", "publish_event", "other:step"):
        outbound.start_activity(SimpleNamespace(activity=name, args=[]))  # type: ignore[arg-type]
    outbound.start_local_activity(SimpleNamespace(activity="bi:local", args=[]))  # type: ignore[arg-type]
    # The shape the SDK's task dispatch sends: the task context, then the input.
    step = SimpleNamespace(
        activity="bi:lineage_coverage_step",
        args=[object(), LineageCoverageInput(output_prefix="x")],
    )
    assert outbound.start_activity(step) == "bi:lineage_coverage_step"  # type: ignore[arg-type]
    given = sent[-1].args[1]
    assert (given.output_prefix, given.expected_parts) == ("x", 2)
    # Another app's coverage step counts that app's activities only.
    other = SimpleNamespace(
        activity="other:lineage_coverage_step",
        args=[object(), LineageCoverageInput(output_prefix="y")],
    )
    outbound.start_activity(other)  # type: ignore[arg-type]
    assert sent[-1].args[1].expected_parts == 1


@pytest.mark.parametrize("attempt", [1, 2])
async def test_an_app_without_a_spec_saves_no_part(attempt):
    """Coverage on for the worker is not coverage on for every app on it: an
    app that declares no spec writes nothing, even on a retry or if its code
    calls ``coverage.*``."""
    upload = AsyncMock()

    async def body():
        assert coverage.recording() is False
        coverage.missing(CustomSqlParserFailure, asset="a")
        return 1

    out = await _run_activity(body, _info(attempt=attempt), upload, declares=False)
    assert out == 1
    upload.assert_not_awaited()


def test_an_activity_s_app_is_found_by_its_type(
    clean_app_registry, clean_task_registry
):
    from application_sdk.app.base import App
    from application_sdk.app.task import task

    class CoverageSpecApp(App):
        lineage_coverage = _coverage_app.SPEC

        @task(timeout_seconds=30)
        async def step(self, input: ReplayInput) -> ReplayOutput:
            return ReplayOutput()

        async def run(self, input: ReplayInput) -> ReplayOutput:
            return await self.step(input)

    class NoCoverageSpecApp(CoverageSpecApp):
        lineage_coverage = None

    declares = interceptor_module._declares_coverage
    assert declares(f"{CoverageSpecApp._app_name}:step") is True
    assert declares(f"{NoCoverageSpecApp._app_name}:step") is False
    assert declares("publish_event") is False
    assert declares("unknown-app:step") is False


@pytest.mark.parametrize("attempt", [1, 2])
async def test_an_activity_that_recorded_nothing_still_saves_its_part(attempt):
    """Every activity of an app with a spec saves a part, so the coverage
    task can tell a part that was lost from one with nothing in it."""
    upload = AsyncMock()

    async def body():
        return 1

    assert await _run_activity(body, _info(attempt=attempt), upload) == 1
    upload.assert_awaited_once()
    assert CoverageRecorder.loads(upload.await_args.args[1]).has_records() is False


async def test_a_retry_that_records_nothing_replaces_the_earlier_part(tmp_path):
    """Attempt 1's reasons belong to an attempt that did not stand. A retry
    that records nothing must not leave them to be merged."""
    store: dict[str, bytes] = {}

    async def upload(key, data, **kwargs):
        store[key] = data

    async def records():
        coverage.missing(CustomSqlParserFailure, asset="a")

    async def records_nothing():
        return None

    await _run_activity(records, _info(attempt=1), AsyncMock(side_effect=upload))
    await _run_activity(
        records_nothing, _info(attempt=2), AsyncMock(side_effect=upload)
    )
    assert len(store) == 1
    for key, data in store.items():
        (tmp_path / Path(key).name).write_bytes(data)
    merged = merge_parts(str(tmp_path))
    assert merged.get("a") is None
    assert merged.recorded_keys == 0


async def test_the_activity_s_own_error_passes_through_and_its_part_is_saved():
    upload = AsyncMock()
    boom = ValueError("the activity failed")

    async def body():
        coverage.missing(CustomSqlParserFailure, asset="a")
        raise boom

    with pytest.raises(ValueError, match="the activity failed") as caught:
        await _run_activity(body, _info(), upload)
    assert caught.value is boom
    upload.assert_awaited_once()


async def test_a_save_that_fails_never_fails_the_activity():
    upload = AsyncMock(side_effect=OSError("store down"))

    async def body():
        coverage.missing(CustomSqlParserFailure, asset="a")
        return "kept"

    assert await _run_activity(body, _info(), upload) == "kept"


@pytest.mark.parametrize(
    "upload, info",
    [
        (AsyncMock(side_effect=OSError("store down")), {}),
        (
            AsyncMock(),
            {
                "started_time": datetime.now(UTC) - timedelta(seconds=60),
                "start_to_close_timeout": timedelta(seconds=60),
            },
        ),
    ],
    ids=["save-fails", "no-time-left"],
)
async def test_a_logger_that_raises_never_fails_the_activity(upload, info, monkeypatch):
    def broken(*args, **kwargs):
        raise RuntimeError("logger down")

    monkeypatch.setattr(interceptor_module.logger, "warning", broken)

    async def body():
        coverage.missing(CustomSqlParserFailure, asset="a")
        return "kept"

    assert await _run_activity(body, _info(**info), upload) == "kept"


async def test_a_save_that_hangs_is_cut_off(monkeypatch):
    monkeypatch.setattr(interceptor_module, "SAVE_PART_TIMEOUT_SECONDS", 0.05)

    async def hang(*args, **kwargs):
        await asyncio.sleep(30)

    async def body():
        coverage.missing(CustomSqlParserFailure, asset="a")
        return "kept"

    assert await _run_activity(body, _info(), AsyncMock(side_effect=hang)) == "kept"


async def test_a_hung_save_delays_the_activity_s_error_by_about_a_second():
    """The full save budget is for a completed activity. A failed one's error
    must not wait on a hung store for that long."""
    assert interceptor_module.SAVE_PART_TIMEOUT_SECONDS >= 10

    returned = False

    async def hang(*args, **kwargs):
        nonlocal returned
        await asyncio.sleep(30)
        returned = True

    async def body():
        coverage.missing(CustomSqlParserFailure, asset="a")
        raise ValueError("the activity failed")

    # v3.58.1 forbids wall-clock asserts (test_no_wall_clock_asserts.py). The
    # 5 s bound only decides how long a regression takes to fail: with the full
    # save budget (10 s) the activity is still saving then. asyncio.wait does
    # not cancel it, so a late cancel can't stand in for the bound.
    run = asyncio.ensure_future(
        _run_activity(body, _info(), AsyncMock(side_effect=hang))
    )
    try:
        done, _ = await asyncio.wait({run}, timeout=5)
        assert run in done, "the failed activity waited on the hung save"
        with pytest.raises(ValueError, match="the activity failed"):
            run.result()
    finally:
        run.cancel()
        with contextlib.suppress(BaseException):
            await run
    assert returned is False


async def test_a_cancel_during_the_save_after_a_failure_keeps_the_error():
    """The activity failed: its own error is what Temporal must see, not a
    cancel that landed while the part saved. The cancel is consumed, so the
    task holds no stray cancel request."""

    async def hang(*args, **kwargs):
        await asyncio.sleep(30)

    async def body():
        coverage.missing(CustomSqlParserFailure, asset="a")
        raise ValueError("the activity failed")

    running = asyncio.ensure_future(
        _run_activity(body, _info(), AsyncMock(side_effect=hang))
    )
    await asyncio.sleep(0.1)
    running.cancel()
    with pytest.raises(ValueError, match="the activity failed"):
        await running
    assert running.cancelling() == 0


async def test_a_cancelled_activity_stays_cancelled_through_the_save():
    """The activity's own outcome was a cancel: that still propagates."""

    async def hang(*args, **kwargs):
        await asyncio.sleep(30)

    async def body():
        coverage.missing(CustomSqlParserFailure, asset="a")
        await asyncio.sleep(30)

    running = asyncio.ensure_future(
        _run_activity(body, _info(), AsyncMock(side_effect=hang))
    )
    await asyncio.sleep(0.1)
    running.cancel()  # the activity's own cancel
    await asyncio.sleep(0.1)
    running.cancel()  # a second one, during the save
    with pytest.raises(asyncio.CancelledError):
        await running
    assert running.cancelled()


async def test_a_cancel_during_the_save_after_a_result_keeps_the_result():
    """The activity completed: a late cancel must not turn it into a retry."""

    async def hang(*args, **kwargs):
        await asyncio.sleep(30)

    async def body():
        coverage.missing(CustomSqlParserFailure, asset="a")
        return "kept"

    running = asyncio.ensure_future(
        _run_activity(body, _info(), AsyncMock(side_effect=hang))
    )
    await asyncio.sleep(0.1)
    running.cancel()
    assert await running == "kept"


async def test_no_time_left_before_the_deadline_drops_the_part():
    upload = AsyncMock()
    info = _info(
        started_time=datetime.now(UTC) - timedelta(seconds=60),
        start_to_close_timeout=timedelta(seconds=60),
    )

    async def body():
        coverage.missing(CustomSqlParserFailure, asset="a")
        return "kept"

    assert await _run_activity(body, info, upload) == "kept"
    upload.assert_not_awaited()


async def test_code_run_in_a_thread_records_into_the_activity_s_recorder():
    from application_sdk._runtime.offload import run_in_thread

    upload = AsyncMock()

    def blocking() -> None:
        with coverage.asset("from-thread"):
            coverage.partial(UpstreamIdentityTooSparse)

    async def body():
        await run_in_thread(blocking)

    await _run_activity(body, _info(), upload)
    payload = json.loads(upload.await_args.args[1])
    assert payload["keys"]["from-thread"]["partial"] == ["UPSTREAM_IDENTITY_TOO_SPARSE"]


def test_the_setting_is_off_by_default_and_read_from_the_environment(monkeypatch):
    monkeypatch.delenv("APPLICATION_SDK_ENABLE_LINEAGE_COVERAGE", raising=False)
    assert load_interceptor_settings().enable_lineage_coverage is False
    monkeypatch.setenv("APPLICATION_SDK_ENABLE_LINEAGE_COVERAGE", "true")
    assert load_interceptor_settings().enable_lineage_coverage is True


# -- the call an app makes from run() ---------------------------------------------


async def test_run_lineage_coverage_schedules_nothing_without_a_spec():
    from application_sdk.app.base import App

    class NoSpec:
        lineage_coverage = None

    out = await App.run_lineage_coverage(
        NoSpec(),  # type: ignore[arg-type]
        LineageCoverageInput(output_prefix="x"),
    )
    assert out.coverage_status == "SKIPPED"


@pytest.mark.parametrize("error", [RuntimeError("activity timed out"), ValueError()])
async def test_run_lineage_coverage_never_raises_into_the_workflow(error):
    from application_sdk.app.base import App

    class WithSpec:
        lineage_coverage = _coverage_app.SPEC

        async def lineage_coverage_step(self, input):
            raise error

    out = await App.run_lineage_coverage(
        WithSpec(),  # type: ignore[arg-type]
        LineageCoverageInput(output_prefix="x"),
    )
    assert (out.coverage_status, out.error) == ("FAILED", type(error).__name__)


def test_the_refine_hook_is_declared_on_app():
    """The coverage task reads ``refine_lineage_coverage`` from the app class:
    declared, so a misspelt override is a type error, not a silent no-op."""
    from application_sdk.app.base import App

    assert "refine_lineage_coverage" in App.__annotations__
    assert App.refine_lineage_coverage is None


async def test_the_default_store_hook_stores_nothing():
    from application_sdk.app.base import App

    assert await App.store_lineage_coverage(object(), "dir", {}) == "SKIPPED"  # type: ignore[arg-type]


# -- the test kit and the report --------------------------------------------------


def test_capture_and_check_run(output_dir):
    from application_sdk.observability.lineage.testing import (
        assert_reasons_are_consistent,
        capture_coverage,
        check_run,
    )

    with capture_coverage() as recorded:
        with coverage.asset(f"{CONN}/bare"):
            coverage.missing("APP_ONLY_REASON")
    assert recorded.codes_for(f"{CONN}/bare") == ["APP_ONLY_REASON"]
    assert recorded.codes_for("nothing") == []
    result = check_run(FakeApp, str(output_dir), recorded)
    assert (result.status, result.warnings) == ("OK", [])
    assert result.count("APP_ONLY_REASON") == 1
    assert result.count("UNINSTRUMENTED_PATH") == 1
    assert result.row(f"{CONN}/built")["verdict"] == "VALID"
    assert result.verdicts() == {"MISSING": 2, "VALID": 1}
    # A bare spec works too, with the SDK's reasons only.
    assert (
        check_run(_coverage_app.SPEC, str(output_dir)).count("UNINSTRUMENTED_PATH") == 2
    )
    assert assert_reasons_are_consistent(APP).get("APP_ONLY_REASON") is not None


def test_the_byte_identical_check_passes_and_catches_a_change(tmp_path):
    from application_sdk.observability.lineage.testing import (
        assert_coverage_never_changes_output,
    )

    def lineage(out: str) -> None:
        with coverage.asset("a"):
            coverage.missing(CustomSqlParserFailure)
        Path(out, "processes.json").write_text("{}\n")

    recorded = assert_coverage_never_changes_output(lineage)
    assert recorded.codes_for("a") == ["CUSTOM_SQL_PARSER_FAILURE"]

    def changed_by_coverage(out: str) -> None:
        Path(out, "processes.json").write_text(str(coverage.recording()))

    with pytest.raises(AssertionError, match="differs with coverage on"):
        assert_coverage_never_changes_output(changed_by_coverage)


async def test_the_report_reads_a_run_s_files(local_task, output_dir, tmp_path):
    from application_sdk.observability.lineage.report import format_report, main

    await run_lineage_coverage(
        FakeApp(),  # type: ignore[arg-type]
        LineageCoverageInput(output_prefix=str(output_dir)),
    )
    folder = tmp_path / "report"
    folder.mkdir()
    for name, data in local_task.files.items():
        (folder / name).write_bytes(data)
    text = format_report(str(folder))
    assert "BiDataset   3 assets   VALID 1   MISSING 2" in text
    assert "MISSING by reason   UNINSTRUMENTED_PATH 2" in text
    assert "status OK · warnings none · coverage rate 33.3%" in text
    assert main([str(folder)]) == 0
    assert main([]) == 2
