"""Tests for the warn-only asset-validation hook in App.upload() (BLDX-1555).

Exercises the module-level ``_warn_on_invalid_transformed_assets`` helper
directly — it is pure with respect to the object store, so no App context or
Temporal runtime is needed. The helper is async (it offloads the scan to an
isolated child process via ``run_best_effort``, CNCT-85), so tests await it.

The scan function is pickled by reference into a spawn child, so test doubles
for it must be module-level functions in this file — mocks and closures cannot
cross the process boundary.

Since FND-690 the check is reached through the generic artifact wrapper —
``validate_artifact(target, ModelSource(model=Asset))``, the NDJSON x ``ModelSource``
cell — so that is what the offloaded scan doubles below patch. The cell *is*
``validate_transformed_dir``, so every assertion here is about the same walk it
always was.

On every *validated* upload the helper emits a structured
``ASSET_VALIDATION_EVENT`` (INFO) carrying per-axis counts and a compact
``asset_validation_matrix`` JSON attribute — allowlisted so it reaches OTLP /
ClickHouse. Its name and every attribute key are a shipped contract, pinned
byte-for-byte in ``tests/unit/validation/test_asset_event.py``. The human-readable
WARNING (full ``format_report()``) is additionally logged only when the batch is
flagged. Uploads with nothing to validate (flag off / not a ``transformed/``
subtree) — and scans that crash/time out — emit neither.
"""

from __future__ import annotations

import asyncio
import faulthandler
import json
import os
import shutil
import time
import tracemalloc
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from pyatlan_v9.model.assets import Column, Database, Schema, Table

from application_sdk.observability.events import ASSET_VALIDATION_EVENT
from application_sdk.observability.logger_adaptor import (
    ASSET_VALIDATION_MATRIX_KEY,
    ASSET_VALIDATION_SUMMARY_KEY,
)
from application_sdk.storage import _app_tasks as base_module
from application_sdk.storage._app_tasks import (
    _remove_spill_dir,
    _warn_on_invalid_transformed_assets,
)
from application_sdk.validation import AssetCreationRules

APP = "test-app"
CONN = "default/snow/123"
SCHEMA_QN = f"{CONN}/DB/SCHEMA"


def _write_transformed(base: Path, entity: str, assets: list) -> None:
    out_dir = base / "transformed" / entity
    out_dir.mkdir(parents=True, exist_ok=True)
    with open(out_dir / "entities.json", "wb") as handle:
        for asset in assets:
            handle.write(asset.to_nested_bytes())
            handle.write(b"\n")


# Module-level scan doubles: run_best_effort pickles the scan function by
# reference into a spawn child, so a failing double must be an importable
# module-level function (a MagicMock cannot cross the process boundary).
def _raise_runtime_error(path, source, **kwargs):
    raise RuntimeError("boom")


def _segfault(path, source, **kwargs):
    # Not ctypes.string_at(0): on Windows ctypes converts the access violation
    # to OSError instead of dying. faulthandler's test hook faults for real on
    # every platform.
    faulthandler._sigsegv()


def _hang(path, source, **kwargs):
    time.sleep(3600)


def _spill_then_hang(path, source, **kwargs):
    # What a referential scan holds when it times out: two open spill stores.
    # Record where they are next to the batch so the parent can check them after
    # the kill, then hang past the timeout.
    from application_sdk.common.spillable_dict import SpillableDict

    stores = [SpillableDict(), SpillableDict()]
    for store in stores:
        store["k"] = "v"
    ready = Path(path).parent / "spill_dirs.json"
    ready.write_text(json.dumps([store._temp_dir for store in stores]))
    time.sleep(3600)


def _spill_then_finish(path, source, **kwargs):
    # A scan whose caller is cancelled mid-run: it opens and closes its stores
    # as a real referential pass does, after the parent stopped waiting, and
    # returns normally. It holds its stores until the test writes the release
    # file (after the cancel), so the test decides when the scan finishes
    # rather than racing a fixed sleep. The deadline only stops a broken test
    # from leaving the child running for good.
    from application_sdk.common.spillable_dict import SpillableDict
    from application_sdk.validation import ArtifactValidationReport

    stores = [SpillableDict(), SpillableDict()]
    ready = Path(path).parent / "spill_dirs.json"
    ready.write_text(json.dumps([store._temp_dir for store in stores]))
    release = Path(path).parent / "release"
    deadline = time.monotonic() + 60
    while not release.exists() and time.monotonic() < deadline:
        time.sleep(0.01)
    for store in stores:
        store.close()
    return ArtifactValidationReport.absent(reason="test")


def _warm_child(path, source, **kwargs):
    # A throwaway scan that leaves a pool child warm: the spawn, the SDK import
    # and rocksdict's load are paid here, so a timed call after it reaches its
    # body in well under a second.
    from application_sdk.common.spillable_dict import SpillableDict
    from application_sdk.validation import ArtifactValidationReport

    SpillableDict().close()
    return ArtifactValidationReport.absent(reason="warm-up")


async def _warm_isolation_pool(base: Path) -> None:
    """Leave the validation pool with a warm, idle child.

    The next call reuses it: a spawn pool starts a new child only when none is
    idle, and an idle pool is kept for FAULT_ISOLATION_IDLE_SECONDS (30 s).
    """
    with (
        patch.object(base_module, "logger") as logger,
        patch("application_sdk.validation.validate_artifact", _warm_child),
    ):
        await _warn_on_invalid_transformed_assets(str(base), APP)
    assert "produced no counts" in logger.warning.call_args.args[0]


def _absent_report(path, source, **kwargs):
    # What the wrapper returns when a plug-in seam breaks: a report, never a raise.
    from application_sdk.validation import ArtifactValidationReport

    return ArtifactValidationReport.absent(reason="validator raised: RuntimeError")


def _report_whose_projection_raises(path, source, **kwargs):
    # An asset report the event projection cannot encode: a non-string error
    # message makes the matrix's truncation raise inside the child.
    from application_sdk.validation import (
        AssetArtifactReport,
        AssetValidationFailure,
        AssetValidationReport,
    )

    failure = AssetValidationFailure(
        file="f", line=1, type_name="Table", qualified_name="q", errors=[object()]
    )
    return AssetArtifactReport(
        total=1, assets=AssetValidationReport(total=1, failures=[failure])
    )


def _invalid_table() -> Table:
    # Per-asset invalid: qualified_name cleared, caught by pyatlan_v9 .validate().
    table = Table.creator(name="T1", schema_qualified_name=SCHEMA_QN)
    table.qualified_name = None
    return table


def _valid_hierarchy(base: Path) -> None:
    _write_transformed(
        base, "Database", [Database.creator(name="DB", connection_qualified_name=CONN)]
    )
    _write_transformed(
        base,
        "Schema",
        [Schema.creator(name="SCHEMA", database_qualified_name=f"{CONN}/DB")],
    )
    _write_transformed(
        base, "Table", [Table.creator(name="T1", schema_qualified_name=SCHEMA_QN)]
    )


def _valid_hierarchy_wide(base: Path, tables: int = 200) -> None:
    """A valid batch with a real, non-trivial number of assets to decode.

    The single-record ``_valid_hierarchy`` returns from the child almost
    instantly, leaving no window for concurrent submissions to overlap. Writing
    a few hundred real pyatlan_v9 tables makes each child scan take long enough
    that concurrently-submitted validations genuinely pile up on the pool — the
    load shape that mattered in production (see the concurrency regression test).
    """
    _write_transformed(
        base, "Database", [Database.creator(name="DB", connection_qualified_name=CONN)]
    )
    _write_transformed(
        base,
        "Schema",
        [Schema.creator(name="SCHEMA", database_qualified_name=f"{CONN}/DB")],
    )
    _write_transformed(
        base,
        "Table",
        [
            Table.creator(name=f"T{i}", schema_qualified_name=SCHEMA_QN)
            for i in range(tables)
        ],
    )


def _outcome_event(logger: MagicMock) -> dict:
    """Return the kwargs of the single ASSET_VALIDATION_EVENT info emission."""
    calls = [
        c
        for c in logger.info.call_args_list
        if c.args and c.args[0] == ASSET_VALIDATION_EVENT
    ]
    assert len(calls) == 1, f"expected exactly one outcome event, got {len(calls)}"
    return calls[0].kwargs


# Spawns pool children; see addopts in pyproject.toml.
@pytest.mark.xdist_group("procpool")
class TestWarnOnInvalidTransformedAssets:
    @pytest.fixture(autouse=True)
    def _enable_validation(self):
        # Force the flag on so these tests are independent of the env default
        # (this branch defaults it ON; main currently defaults it OFF). The
        # disabled-path test re-patches it False for its own body.
        with patch("application_sdk.constants.VALIDATE_ASSETS_ON_UPLOAD", True):
            yield

    async def test_disabled_flag_is_noop(self, tmp_path: Path) -> None:
        _valid_hierarchy(tmp_path)
        with patch.object(base_module, "logger") as logger:
            with patch("application_sdk.constants.VALIDATE_ASSETS_ON_UPLOAD", False):
                await _warn_on_invalid_transformed_assets(str(tmp_path), APP)
            # Nothing validated -> no event, no denominator noise, no warning.
            logger.warning.assert_not_called()
            logger.info.assert_not_called()

    async def test_non_transformed_dir_is_noop(self, tmp_path: Path) -> None:
        # A directory with no transformed/ subtree — e.g. a raw upload.
        (tmp_path / "raw").mkdir()
        with patch.object(base_module, "logger") as logger:
            await _warn_on_invalid_transformed_assets(str(tmp_path), APP)
            logger.warning.assert_not_called()
            logger.info.assert_not_called()

    async def test_empty_path_is_noop(self) -> None:
        with patch.object(base_module, "logger") as logger:
            await _warn_on_invalid_transformed_assets("", APP)
            logger.warning.assert_not_called()
            logger.info.assert_not_called()

    async def test_non_transformed_file_is_noop(self, tmp_path: Path) -> None:
        # A single file whose path has no ``transformed/`` segment — e.g. a raw
        # upload file. The file branch must return None (no event), mirroring
        # the directory analog above.
        raw_file = tmp_path / "raw" / "data.json"
        raw_file.parent.mkdir(parents=True, exist_ok=True)
        raw_file.write_bytes(_invalid_table().to_nested_bytes() + b"\n")
        with patch.object(base_module, "logger") as logger:
            await _warn_on_invalid_transformed_assets(str(raw_file), APP)
            logger.warning.assert_not_called()
            logger.info.assert_not_called()

    async def test_valid_assets_emit_clean_event_no_warning(
        self, tmp_path: Path
    ) -> None:
        # Emit-always: a clean batch still emits the structured event (the
        # denominator) but logs no human WARNING.
        _valid_hierarchy(tmp_path)
        with patch.object(base_module, "logger") as logger:
            await _warn_on_invalid_transformed_assets(str(tmp_path), APP)
            logger.warning.assert_not_called()
            ev = _outcome_event(logger)
            assert ev["outcome"] == "clean"
            assert ev["app_name"] == APP
            assert ev["assets_total"] == 3
            assert ev["assets_passed"] == 3
            assert ev["assets_invalid"] == 0
            assert ev["assets_orphaned"] == 0
            assert ev["assets_undeserializable"] == 0
            # matrix is present and empty for a clean batch
            assert json.loads(ev[ASSET_VALIDATION_MATRIX_KEY]) == []

    async def test_invalid_asset_emits_flagged_event_and_warns(
        self, tmp_path: Path
    ) -> None:
        _write_transformed(tmp_path, "Table", [_invalid_table()])
        with patch.object(base_module, "logger") as logger:
            await _warn_on_invalid_transformed_assets(str(tmp_path), APP)
            # human WARNING for flagged batches still fires
            logger.warning.assert_called_once()
            ev = _outcome_event(logger)
            assert ev["outcome"] == "flagged"
            assert ev["assets_invalid"] == 1
            matrix = json.loads(ev[ASSET_VALIDATION_MATRIX_KEY])
            # A lone Table also orphans its (absent) parent Schema when the
            # referential pass runs, so filter to the per-asset invalid row.
            invalid_rows = [r for r in matrix if r["kind"] == "invalid"]
            assert len(invalid_rows) == 1
            assert invalid_rows[0]["type_name"] == "Table"
            # _invalid_table() clears qualified_name, so the row must carry the
            # asset's actual .validate() message — pin a stable substring of it
            # rather than a bare truthiness check.
            assert "qualified_name is required" in invalid_rows[0]["error"]

    async def test_creation_rules_flag_a_missing_sql_parent(
        self, tmp_path: Path
    ) -> None:
        # Off by default (pyatlan 11.5.0 no longer checks a Schema's database);
        # the app's asset_validation_rules turn it back on for the upload hook.
        _write_transformed(
            tmp_path,
            "Schema",
            [
                Schema(
                    name="SCHEMA",
                    qualified_name=SCHEMA_QN,
                    connection_qualified_name=CONN,
                )
            ],
        )
        with patch.object(base_module, "logger") as logger:
            await _warn_on_invalid_transformed_assets(str(tmp_path), APP)
            assert _outcome_event(logger)["outcome"] == "clean"
        with patch.object(base_module, "logger") as logger:
            await _warn_on_invalid_transformed_assets(
                str(tmp_path),
                APP,
                creation_rules=frozenset({AssetCreationRules.SQL_PARENTS}),
            )
            ev = _outcome_event(logger)
            assert ev["outcome"] == "flagged"
            details = {
                row["detail"] for row in json.loads(ev[ASSET_VALIDATION_SUMMARY_KEY])
            }
            assert "required_for_creation:database" in details

    async def test_orphan_assets_warn_but_do_not_raise(self, tmp_path: Path) -> None:
        # BLDX-1555 decision: the upload hook runs the full referential pass by
        # default — extracts and transforms are full by design, so the batch is
        # complete and the orphan pass is accurate. A Column whose parent Table is
        # absent from the batch is an orphan -> warns + flagged event, never raises.
        _valid_hierarchy(tmp_path)
        _write_transformed(
            tmp_path,
            "Column",
            [
                Column.creator(
                    name="C1",
                    parent_type=Table,
                    parent_qualified_name=f"{SCHEMA_QN}/T_MISSING",
                    order=1,
                )
            ],
        )
        with patch.object(base_module, "logger") as logger:
            # Must not raise.
            await _warn_on_invalid_transformed_assets(str(tmp_path), APP)
            logger.warning.assert_called_once()
            assert "ORPHAN" in logger.warning.call_args.args[-1]
            ev = _outcome_event(logger)
            assert ev["outcome"] == "flagged"
            assert ev["assets_orphaned"] == 1
            matrix = json.loads(ev[ASSET_VALIDATION_MATRIX_KEY])
            orphan_rows = [r for r in matrix if r["kind"] == "orphan"]
            assert len(orphan_rows) == 1
            assert orphan_rows[0]["reference_count"] == 1

    async def test_declared_parts_are_validated_as_one_batch(
        self, tmp_path: Path
    ) -> None:
        # FND-3414: upload_refs hands the hook every declared part. A Column part
        # whose parent Table sits in the Table part must not orphan, and the
        # hand-off emits exactly one event covering every part.
        _valid_hierarchy(tmp_path)
        _write_transformed(
            tmp_path,
            "Column",
            [
                Column.creator(
                    name="C1",
                    parent_type=Table,
                    parent_qualified_name=f"{SCHEMA_QN}/T1",
                    order=1,
                )
            ],
        )
        parts = [
            str(tmp_path / "transformed" / entity / "entities.json")
            for entity in ("Database", "Schema", "Table", "Column")
        ]
        with patch.object(base_module, "logger") as logger:
            await _warn_on_invalid_transformed_assets(parts, APP)
            logger.warning.assert_not_called()
            ev = _outcome_event(logger)
            assert ev["outcome"] == "clean"
            assert ev["assets_total"] == 4
            assert ev["assets_orphaned"] == 0
            assert ev["assets_upload_kind"] == "upload_refs"
            assert ev["assets_parts_validated"] == 4
            assert ev["assets_parts_not_local"] == 0
            assert ev["assets_referential_check"] == "ran"

    async def test_a_part_not_on_this_pod_skips_only_the_orphan_pass(
        self, tmp_path: Path
    ) -> None:
        # A distributed fan-in: the Schema part was written on another pod, so
        # the lone Table's parent is not here. Reporting it as an orphan would be
        # the false positive; per-asset validation of the local parts still runs.
        _write_transformed(tmp_path, "Table", [_invalid_table()])
        parts = [str(tmp_path / "transformed" / "Table" / "entities.json")]
        with patch.object(base_module, "logger") as logger:
            await _warn_on_invalid_transformed_assets(
                parts, APP, not_local=["run/transformed/Schema/entities.json"]
            )
            messages = [c.args[0] for c in logger.warning.call_args_list]
            assert any("not on this pod" in m for m in messages)
            ev = _outcome_event(logger)
            assert ev["assets_invalid"] == 1
            assert ev["assets_orphaned"] == 0
            assert ev["assets_parts_not_local"] == 1
            assert ev["assets_referential_check"] == "not_requested"

    async def test_a_fully_remote_fan_in_warns_instead_of_going_silent(
        self,
    ) -> None:
        # Every declared part was written on another pod: there is nothing local
        # to scan, and that must be said rather than skipped without a trace.
        with patch.object(base_module, "logger") as logger:
            await _warn_on_invalid_transformed_assets(
                [],
                APP,
                not_local=[
                    "run/transformed/Table/entities.json",
                    "run/transformed/Column/entities.json",
                ],
            )
            logger.warning.assert_called_once()
            assert "not on this pod" in logger.warning.call_args.args[0]
            assert logger.warning.call_args.args[-1] == "skipping validation"
            logger.info.assert_not_called()

    async def test_remote_raw_parts_do_not_warn(self) -> None:
        # Only transformed parts make an asset batch incomplete; a raw part
        # delivered by the same declaration is not an asset file.
        with patch.object(base_module, "logger") as logger:
            await _warn_on_invalid_transformed_assets(
                [], APP, not_local=["run/raw/table/chunk-0.json"]
            )
            logger.warning.assert_not_called()
            logger.info.assert_not_called()

    async def test_transformed_dir_passed_directly_is_scanned(
        self, tmp_path: Path
    ) -> None:
        # local_path IS the transformed/ dir (not its parent). The "transformed"
        # in root.parts branch must still target and scan it.
        _write_transformed(tmp_path, "Table", [_invalid_table()])
        with patch.object(base_module, "logger") as logger:
            await _warn_on_invalid_transformed_assets(
                str(tmp_path / "transformed"), APP
            )
            logger.warning.assert_called_once()
            assert _outcome_event(logger)["outcome"] == "flagged"

    async def test_file_path_under_transformed_is_scanned(self, tmp_path: Path) -> None:
        # local_path is a single file whose path contains a transformed/ segment.
        _write_transformed(tmp_path, "Table", [_invalid_table()])
        entities = tmp_path / "transformed" / "Table" / "entities.json"
        with patch.object(base_module, "logger") as logger:
            await _warn_on_invalid_transformed_assets(str(entities), APP)
            logger.warning.assert_called_once()
            assert _outcome_event(logger)["outcome"] == "flagged"

    async def test_unexpected_scan_error_is_swallowed(self, tmp_path: Path) -> None:
        # A scan error must be swallowed (warn + traceback), the upload continues,
        # and no outcome event is emitted (the scan produced no report). The scan
        # runs in a spawn child, so the failing double is a picklable module-level
        # function, not a MagicMock.
        _valid_hierarchy(tmp_path)
        with patch.object(base_module, "logger") as logger:
            with patch(
                "application_sdk.validation.validate_artifact",
                _raise_runtime_error,
            ):
                # Must not propagate the RuntimeError (raised in the child,
                # re-raised here from the future, swallowed by run_best_effort).
                await _warn_on_invalid_transformed_assets(str(tmp_path), APP)
            logger.warning.assert_called_once()
            assert logger.warning.call_args.kwargs.get("exc_info") is True
            logger.info.assert_not_called()

    async def test_emit_failure_is_swallowed(self, tmp_path: Path) -> None:
        # A defect in the emit path must never break the upload: it is caught and
        # downgraded to a warning, no raise. The attribute map is built in the
        # child (FND-4088), so what can still fail in this process is the log
        # call itself.
        _valid_hierarchy(tmp_path)
        with patch.object(base_module, "logger") as logger:
            logger.info.side_effect = RuntimeError("emit boom")
            await _warn_on_invalid_transformed_assets(str(tmp_path), APP)
            logger.warning.assert_called_once()
            assert "emission failed" in logger.warning.call_args.args[0]
            assert logger.warning.call_args.kwargs.get("exc_info") is True

    async def test_a_projection_failure_in_the_child_is_swallowed(
        self, tmp_path: Path
    ) -> None:
        # The projection runs in the child alongside the scan, so a raise there
        # reaches run_best_effort like any scan error: warn, no event, no raise.
        _valid_hierarchy(tmp_path)
        with patch.object(base_module, "logger") as logger:
            with patch(
                "application_sdk.validation.validate_artifact",
                _report_whose_projection_raises,
            ):
                await _warn_on_invalid_transformed_assets(str(tmp_path), APP)
            logger.warning.assert_called_once()
            assert "unexpected error" in logger.warning.call_args.args[0]
            logger.info.assert_not_called()

    async def test_a_wrapper_outcome_without_counts_emits_no_event(
        self, tmp_path: Path
    ) -> None:
        # The wrapper never raises, so a validator that blows up arrives as a plain
        # `absent` report rather than as an exception — and a plain report carries no
        # asset-vocabulary counts. Emitting zeros there would put a fabricated
        # denominator on the board, so the hook names the skip and emits nothing.
        _valid_hierarchy(tmp_path)
        with patch.object(base_module, "logger") as logger:
            with patch(
                "application_sdk.validation.validate_artifact",
                _absent_report,
            ):
                await _warn_on_invalid_transformed_assets(str(tmp_path), APP)
            logger.info.assert_not_called()
            logger.warning.assert_called_once()
            assert "produced no counts" in logger.warning.call_args.args[0]

    async def test_native_crash_warns_and_continues(self, tmp_path: Path) -> None:
        # CNCT-85: a segfault in the decode path (e.g. a native msgspec bug) is
        # not a Python exception — it must kill only the validation child, never
        # the worker. run_best_effort logs and the handoff proceeds; the scan
        # produced no report, so no outcome event is emitted.
        _valid_hierarchy(tmp_path)
        with patch.object(base_module, "logger") as logger:
            with patch("application_sdk.validation.validate_artifact", _segfault):
                await _warn_on_invalid_transformed_assets(str(tmp_path), APP)
            logger.warning.assert_called_once()
            assert "subprocess died" in logger.warning.call_args.args[0]
            logger.info.assert_not_called()

    async def test_hung_validation_times_out_and_continues(
        self, tmp_path: Path
    ) -> None:
        # Warn-only validation must not be able to stall a handoff: a hung scan
        # is killed at the timeout and the upload proceeds; no report, no event.
        _valid_hierarchy(tmp_path)
        with patch.object(base_module, "logger") as logger:
            with (
                patch("application_sdk.validation.validate_artifact", _hang),
                patch("application_sdk.constants.VALIDATE_ASSETS_TIMEOUT_SECONDS", 1.0),
            ):
                await _warn_on_invalid_transformed_assets(str(tmp_path), APP)
            logger.warning.assert_called_once()
            assert "timed out" in logger.warning.call_args.args[0]
            logger.info.assert_not_called()

    async def test_killed_scan_leaves_no_spill_dirs(self, tmp_path: Path) -> None:
        # FND-5452: a scan killed on timeout runs no close(), finally or
        # finalizer, so its two RocksDB stores used to stay in the system temp
        # dir for the pod's life. They now live in a per-call dir the parent
        # removes after the kill.
        data = tmp_path / "data"
        _valid_hierarchy(data)
        scratch = tmp_path / "sdk-tmp"
        with patch("application_sdk.constants.TEMPORARY_PATH", str(scratch)):
            # The timeout below must outlast the child opening both stores. A
            # cold spawn can take seconds, so a timeout sized for it would be
            # waited out in full on every run; warm the child first instead.
            await _warm_isolation_pool(data)
            with (
                patch.object(base_module, "logger") as logger,
                patch("application_sdk.validation.validate_artifact", _spill_then_hang),
                patch("application_sdk.constants.VALIDATE_ASSETS_TIMEOUT_SECONDS", 1.5),
            ):
                await _warn_on_invalid_transformed_assets(str(data), APP)
            assert "timed out" in logger.warning.call_args.args[0]
        spill_dirs = json.loads((data / "spill_dirs.json").read_text())
        assert len(spill_dirs) == 2
        # The child opened its stores under the per-call dir, not the system tmp.
        for spill_dir in spill_dirs:
            assert Path(spill_dir).resolve().is_relative_to(scratch.resolve())
            assert not os.path.exists(spill_dir)
        assert not list(scratch.glob("**/atlan_spillable_dict_*"))
        assert not list(scratch.glob("atlan_validation_spill_*"))

    async def test_cancelled_scan_leaves_no_spill_dir(self, tmp_path: Path) -> None:
        # FND-5452 review: a cancelled caller skips the parent-side removal on
        # purpose (the child is still running), so the child removes its
        # per-call dir itself when the scan finishes.
        data = tmp_path / "data"
        _valid_hierarchy(data)
        scratch = tmp_path / "sdk-tmp"
        ready = data / "spill_dirs.json"
        with (
            patch("application_sdk.validation.validate_artifact", _spill_then_finish),
            patch("application_sdk.constants.TEMPORARY_PATH", str(scratch)),
            patch("application_sdk.constants.VALIDATE_ASSETS_TIMEOUT_SECONDS", 60.0),
        ):
            task = asyncio.create_task(
                _warn_on_invalid_transformed_assets(str(data), APP)
            )
            deadline = time.monotonic() + 30
            while not ready.exists():
                assert time.monotonic() < deadline, "child never opened its stores"
                await asyncio.sleep(0.05)
            # The per-call dir exists while the child runs.
            assert list(scratch.glob("atlan_validation_spill_*"))
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        # The child is still holding its stores, so the dir is still there:
        # the cancelled parent removed nothing. Now let the scan finish.
        assert list(scratch.glob("atlan_validation_spill_*"))
        (data / "release").write_text("")
        deadline = time.monotonic() + 30
        while list(scratch.glob("atlan_validation_spill_*")):
            assert time.monotonic() < deadline, "cancelled scan left its spill dir"
            await asyncio.sleep(0.1)

    async def test_spill_dir_failure_skips_the_scan(self, tmp_path: Path) -> None:
        # Creating the per-call dir is part of a warn-only hook: a failure
        # (full or read-only scratch volume) skips validation, never the upload.
        _valid_hierarchy(tmp_path)

        def _fail(root: str) -> str:
            raise OSError("read-only file system")

        with patch.object(base_module, "logger") as logger:
            with patch.object(base_module, "_make_validation_spill_dir", _fail):
                await _warn_on_invalid_transformed_assets(str(tmp_path), APP)
            logger.warning.assert_called_once()
            assert "could not create its spill dir" in logger.warning.call_args.args[0]
            logger.info.assert_not_called()

    async def test_concurrent_uploads_both_survive_timeouts(
        self, tmp_path: Path
    ) -> None:
        # Reviewer finding on the first cut of CNCT-85: when one caller's timeout
        # discarded the shared pool, a concurrent caller's future could surface
        # as CancelledError (a BaseException) and escape the warn-only guards
        # into upload(). The pool is now multi-worker, so both run concurrently.
        # Run two validations that both hang past the timeout: each is either
        # killed by its own timeout or by the other's pool-discard — either way
        # it must warn-and-continue (return None), never raise.
        dir_a = tmp_path / "a"
        dir_b = tmp_path / "b"
        for base in (dir_a, dir_b):
            _valid_hierarchy(base)
        with patch.object(base_module, "logger") as logger:
            with (
                patch("application_sdk.validation.validate_artifact", _hang),
                patch("application_sdk.constants.VALIDATE_ASSETS_TIMEOUT_SECONDS", 1.0),
            ):
                results = await asyncio.gather(
                    _warn_on_invalid_transformed_assets(str(dir_a), APP),
                    _warn_on_invalid_transformed_assets(str(dir_b), APP),
                )
            # Both callers warn-and-continue (return None), neither raises.
            # gather() without return_exceptions would already propagate any
            # raise, but naming the contract makes the "survives" property
            # explicit — in particular that no CancelledError leaked out.
            assert results == [None, None]
            messages = [call.args[0] for call in logger.warning.call_args_list]
            # Both hung, so both were killed and warned exactly once; at least
            # the first to fire reports its own timeout.
            assert any("timed out" in message for message in messages)
            assert len(messages) == 2

    @pytest.mark.perf
    async def test_concurrent_real_decodes_all_succeed_and_worker_survives(
        self, tmp_path: Path
    ) -> None:
        # THE regression for the CNCT-85 root cause, and the gap the pre-3.23.0
        # suite never covered. That suite decoded real assets only one call at a
        # time, and its *concurrency* coverage patched the decoder away
        # (_hang / _segfault). So real msgspec was never exercised under
        # concurrent submission — the exact condition that killed the worker in
        # production: msgspec 0.20.0's concurrent-decode segfault on py3.13, when
        # multiple upload validations decoded assets in the same worker process
        # at once.
        #
        # This test closes that gap with NO decoder patch: it fans out many
        # validations of real pyatlan_v9 batches concurrently. The isolation
        # here is purely fault containment — the pool is multi-worker, so these
        # decodes genuinely run in PARALLEL across child processes (no artificial
        # serialisation). That is safe because separate processes don't share the
        # in-process decoder state the 0.20.0 bug needs, and once msgspec 0.21.1
        # lands even same-process concurrent decode is safe. Every scan completes
        # and the parent (the "worker") is still alive afterwards.
        #
        # NOTE: on other interpreters/versions this always passes; as a
        # regression it is most meaningful when CI runs it on the SAME Python as
        # the container image (3.13). That is why the e2e job pins the
        # interpreter to the image's version, not the runner default.
        concurrency = 8
        dirs = []
        for i in range(concurrency):
            batch_dir = tmp_path / f"upload_{i}"
            _valid_hierarchy_wide(batch_dir)
            dirs.append(batch_dir)

        with patch.object(base_module, "logger") as logger:
            results = await asyncio.gather(
                *(_warn_on_invalid_transformed_assets(str(d), APP) for d in dirs)
            )
            # Every real, valid batch validated cleanly: warn-and-continue
            # returns None, and valid assets produce no warning at all (a clean
            # outcome event is emitted, but no WARNING). A native crash in any
            # child would have surfaced here as a "subprocess died" warning
            # (or, pre-fix, taken the process down).
            assert results == [None] * concurrency
            logger.warning.assert_not_called()

        # The parent process survived the concurrent burst: a fresh real
        # validation still works. (Pre-fix, a segfault in a worker thread would
        # have killed the whole worker, and there would be no "after".)
        with patch.object(base_module, "logger") as logger_after:
            await _warn_on_invalid_transformed_assets(str(dirs[0]), APP)
            logger_after.warning.assert_not_called()

    @pytest.mark.perf
    async def test_a_million_failing_records_cost_the_worker_under_50_mib(
        self, tmp_path: Path
    ) -> None:
        # FND-4088: the child used to pickle the whole report back — every failure
        # twice, ~250 B a record, ~0.9 GiB at a million. A systematic mapper bug
        # fails every record, and that is the case the isolation is for. Only the
        # bounded outcome crosses now, so the worker's allocations stay flat.
        # tracemalloc sees this process only (the spawn child does not inherit it),
        # including the pool thread that unpickles the result.
        records = 1_000_000
        out_dir = tmp_path / "transformed" / "Table"
        out_dir.mkdir(parents=True)
        (out_dir / "entities.json").write_bytes(b"{not json\n" * records)

        tracemalloc.start()
        try:
            with patch.object(base_module, "logger") as logger:
                await _warn_on_invalid_transformed_assets(str(tmp_path), APP)
            _, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()

        event = _outcome_event(logger)
        assert event["assets_total"] == records
        assert event["assets_undeserializable"] == records
        assert peak < 50 * 1024 * 1024, f"worker peak {peak / 2**20:.1f} MiB"


class TestRemoveSpillDir:
    """FND-5452: a killed child's files can stay locked briefly (Windows)."""

    def test_retries_until_the_locked_files_are_released(self, tmp_path: Path) -> None:
        spill_dir = tmp_path / "spill"
        spill_dir.mkdir()
        attempts: list[str] = []

        def _locked_twice(path: str, ignore_errors: bool = False) -> None:
            # What Windows does while the killed child is still exiting: the
            # delete fails (silently, under ignore_errors) and the dir remains.
            attempts.append(path)
            if len(attempts) > 2:
                shutil.rmtree(path, ignore_errors=ignore_errors)

        assert _remove_spill_dir(str(spill_dir), rmtree=_locked_twice)
        assert len(attempts) == 3
        assert not spill_dir.exists()

    def test_gives_up_after_the_grace_period(self, tmp_path: Path) -> None:
        spill_dir = tmp_path / "spill"
        spill_dir.mkdir()

        def _always_locked(path: str, ignore_errors: bool = False) -> None:
            return None

        assert not _remove_spill_dir(
            str(spill_dir), grace_seconds=0.2, rmtree=_always_locked
        )
        assert spill_dir.exists()
