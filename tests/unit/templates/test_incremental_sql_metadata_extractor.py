"""Unit tests for IncrementalSqlMetadataExtractor template."""

from __future__ import annotations

import asyncio
import dataclasses
import errno
import os
import warnings
from typing import ClassVar
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from application_sdk.app.context import AppContext
from application_sdk.app.task import is_task, task
from application_sdk.common.incremental.column_extraction import (
    ColumnExtractionAnalysis,
)
from application_sdk.common.incremental.marker import MarkerPair, MarkerPersistResult
from application_sdk.common.incremental.state.store import CurrentStateSnapshot
from application_sdk.contracts.base import Input, Output
from application_sdk.contracts.types import ConnectionAttributes, ConnectionRef
from application_sdk.errors import DiskFullError, SdrDiskFullError
from application_sdk.errors.leaves import UnimplementedError
from application_sdk.templates._template_errors import SqlOutputPathMissingError
from application_sdk.templates.contracts.incremental_sql import (
    ExecuteColumnBatchInput,
    ExecuteColumnBatchOutput,
    FetchColumnsIncrementalInput,
    FetchIncrementalMarkerInput,
    FetchIncrementalMarkerOutput,
    FetchTablesIncrementalInput,
    IncrementalExtractionInput,
    IncrementalExtractionOutput,
    IncrementalRunContext,
    IncrementalTaskInput,
    PrepareColumnQueriesInput,
    PrepareColumnQueriesOutput,
    ReadCurrentStateInput,
    ReadCurrentStateOutput,
    UpdateMarkerInput,
    UpdateMarkerOutput,
    WriteCurrentStateInput,
    WriteCurrentStateOutput,
)
from application_sdk.templates.contracts.sql_metadata import (
    ExtractionInput,
    ExtractionTaskInput,
    FetchColumnsOutput,
    FetchDatabasesInput,
    FetchDatabasesOutput,
    FetchSchemasInput,
    FetchSchemasOutput,
    FetchTablesOutput,
)
from application_sdk.templates.incremental_sql_metadata_extractor import (
    IncrementalSqlMetadataExtractor,
)
from application_sdk.templates.sql_metadata_extractor import SqlMetadataExtractor

# ---------------------------------------------------------------------------
# Minimal concrete subclass for structural tests
# ---------------------------------------------------------------------------


class _MinimalIncremental(IncrementalSqlMetadataExtractor):
    @task(timeout_seconds=60)
    async def fetch_databases(self, input: FetchDatabasesInput) -> FetchDatabasesOutput:
        return FetchDatabasesOutput()

    @task(timeout_seconds=60)
    async def fetch_schemas(self, input: FetchSchemasInput) -> FetchSchemasOutput:
        return FetchSchemasOutput()

    @task(timeout_seconds=60)
    async def fetch_tables(
        self, input: FetchTablesIncrementalInput
    ) -> FetchTablesOutput:
        return FetchTablesOutput()

    async def run(
        self, input: IncrementalExtractionInput
    ) -> IncrementalExtractionOutput:
        return IncrementalExtractionOutput()

    def build_incremental_column_sql(
        self, table_ids: list[str], ctx: IncrementalRunContext
    ) -> str:
        return "SELECT 1"


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


class TestIncrementalRunContext:
    """Tests for IncrementalRunContext.is_incremental_ready()."""

    def test_false_when_incremental_extraction_disabled(self) -> None:
        ctx = IncrementalRunContext(
            incremental_extraction=False,
            marker_timestamp="2025-01-01T00:00:00Z",
            current_state_available=True,
        )
        assert ctx.is_incremental_ready() is False

    def test_false_when_no_marker(self) -> None:
        ctx = IncrementalRunContext(
            incremental_extraction=True,
            marker_timestamp=None,
            current_state_available=True,
        )
        assert ctx.is_incremental_ready() is False

    def test_false_when_current_state_unavailable(self) -> None:
        ctx = IncrementalRunContext(
            incremental_extraction=True,
            marker_timestamp="2025-01-01T00:00:00Z",
            current_state_available=False,
        )
        assert ctx.is_incremental_ready() is False

    def test_true_when_all_conditions_met(self) -> None:
        ctx = IncrementalRunContext(
            incremental_extraction=True,
            marker_timestamp="2025-01-01T00:00:00Z",
            current_state_available=True,
        )
        assert ctx.is_incremental_ready() is True

    def test_false_with_empty_string_marker(self) -> None:
        """Empty string marker should be treated as no marker."""
        ctx = IncrementalRunContext(
            incremental_extraction=True,
            marker_timestamp="",
            current_state_available=True,
        )
        assert ctx.is_incremental_ready() is False

    def test_is_plain_dataclass_not_input_output(self) -> None:
        assert dataclasses.is_dataclass(IncrementalRunContext)
        assert not issubclass(IncrementalRunContext, Input)
        assert not issubclass(IncrementalRunContext, Output)


class TestIncrementalSqlMetadataExtractorStructure:
    """Tests for IncrementalSqlMetadataExtractor class structure."""

    def test_is_subclass_of_sql_metadata_extractor(self) -> None:
        assert issubclass(IncrementalSqlMetadataExtractor, SqlMetadataExtractor)

    def test_has_fetch_incremental_marker_task(self) -> None:
        assert is_task(IncrementalSqlMetadataExtractor.fetch_incremental_marker)

    def test_has_read_current_state_task(self) -> None:
        assert is_task(IncrementalSqlMetadataExtractor.read_current_state)

    def test_has_prepare_column_extraction_queries_task(self) -> None:
        assert is_task(
            IncrementalSqlMetadataExtractor.prepare_column_extraction_queries
        )

    def test_has_execute_single_column_batch_task(self) -> None:
        assert is_task(IncrementalSqlMetadataExtractor.execute_single_column_batch)

    def test_has_write_current_state_task(self) -> None:
        assert is_task(IncrementalSqlMetadataExtractor.write_current_state)

    def test_has_update_incremental_marker_task(self) -> None:
        assert is_task(IncrementalSqlMetadataExtractor.update_incremental_marker)

    def test_has_fetch_columns_task(self) -> None:
        assert is_task(IncrementalSqlMetadataExtractor.fetch_columns)

    def test_has_fetch_tables_task(self) -> None:
        assert is_task(IncrementalSqlMetadataExtractor.fetch_tables)

    def test_run_accepts_incremental_extraction_input(self) -> None:
        from typing import get_type_hints

        # The class's own __dict__, so the hints are IncrementalSqlMetadataExtractor.run's, not an inherited run's
        cls_dict = IncrementalSqlMetadataExtractor.__dict__
        run_fn = cls_dict["run"]
        hints = get_type_hints(run_fn)
        assert hints.get("input") is IncrementalExtractionInput

    def test_run_returns_incremental_extraction_output(self) -> None:
        from typing import get_type_hints

        cls_dict = IncrementalSqlMetadataExtractor.__dict__
        run_fn = cls_dict["run"]
        hints = get_type_hints(run_fn)
        assert hints.get("return") is IncrementalExtractionOutput


class TestFetchColumnsSkip:
    """Tests for the incremental skip logic in fetch_columns."""

    def _make_extractor(self) -> _MinimalIncremental:
        """Create a minimal concrete subclass instance for testing."""
        return _MinimalIncremental.__new__(_MinimalIncremental)

    def test_returns_zero_counts_when_incremental_ready(self) -> None:
        """fetch_columns must return FetchColumnsOutput() when incremental mode active."""
        extractor = self._make_extractor()
        inp = FetchColumnsIncrementalInput(
            marker_timestamp="2025-01-01T00:00:00Z",
            current_state_available=True,
        )
        result = asyncio.run(extractor.fetch_columns(inp))
        assert isinstance(result, FetchColumnsOutput)
        assert result.total_record_count == 0
        assert result.chunk_count == 0

    def test_raises_not_implemented_when_full_extraction(self) -> None:
        """fetch_columns must raise UnimplementedError on full extraction."""
        extractor = self._make_extractor()
        inp = FetchColumnsIncrementalInput(
            marker_timestamp="",
            current_state_available=False,
        )
        with pytest.raises(UnimplementedError):
            asyncio.run(extractor.fetch_columns(inp))

    def test_raises_not_implemented_when_marker_but_no_state(self) -> None:
        """fetch_columns must raise UnimplementedError if state not available."""
        extractor = self._make_extractor()
        inp = FetchColumnsIncrementalInput(
            marker_timestamp="2025-01-01T00:00:00Z",
            current_state_available=False,
        )
        with pytest.raises(UnimplementedError):
            asyncio.run(extractor.fetch_columns(inp))


class TestIncrementalExtractionInput:
    """Tests for IncrementalExtractionInput contract."""

    def test_default_incremental_extraction_false(self) -> None:
        inp = IncrementalExtractionInput()
        assert inp.incremental_extraction is False

    def test_default_column_batch_size(self) -> None:
        inp = IncrementalExtractionInput()
        assert inp.column_batch_size == 25000

    def test_inherits_workflow_id_from_extraction_input(self) -> None:
        inp = IncrementalExtractionInput(workflow_id="wf-123")
        assert inp.workflow_id == "wf-123"

    def test_no_workflow_args_field(self) -> None:
        assert "workflow_args" not in IncrementalExtractionInput.model_fields

    def test_is_subclass_of_extraction_input(self) -> None:
        assert issubclass(IncrementalExtractionInput, ExtractionInput)


class TestContractTypes:
    """Tests that all new contract types conform to the Input/Output hierarchy."""

    _input_types: ClassVar[list[type[Input]]] = [
        FetchIncrementalMarkerInput,
        ReadCurrentStateInput,
        PrepareColumnQueriesInput,
        ExecuteColumnBatchInput,
        WriteCurrentStateInput,
        UpdateMarkerInput,
        IncrementalExtractionInput,
        IncrementalTaskInput,
        FetchTablesIncrementalInput,
        FetchColumnsIncrementalInput,
    ]

    _output_types: ClassVar[list[type[Output]]] = [
        FetchIncrementalMarkerOutput,
        ReadCurrentStateOutput,
        PrepareColumnQueriesOutput,
        ExecuteColumnBatchOutput,
        WriteCurrentStateOutput,
        UpdateMarkerOutput,
        IncrementalExtractionOutput,
    ]

    def test_all_input_types_are_pydantic_models(self) -> None:
        from pydantic import BaseModel

        for cls in self._input_types:
            assert issubclass(cls, BaseModel), f"{cls.__name__} is not a BaseModel"

    def test_all_output_types_are_pydantic_models(self) -> None:
        from pydantic import BaseModel

        for cls in self._output_types:
            assert issubclass(cls, BaseModel), f"{cls.__name__} is not a BaseModel"

    def test_all_input_types_extend_input(self) -> None:
        for cls in self._input_types:
            assert issubclass(cls, Input), f"{cls.__name__} does not extend Input"

    def test_all_output_types_extend_output(self) -> None:
        for cls in self._output_types:
            assert issubclass(cls, Output), f"{cls.__name__} does not extend Output"

    def test_incremental_run_context_is_dataclass(self) -> None:
        assert dataclasses.is_dataclass(IncrementalRunContext)

    def test_incremental_run_context_not_input_or_output(self) -> None:
        assert not issubclass(IncrementalRunContext, Input)
        assert not issubclass(IncrementalRunContext, Output)

    def test_incremental_task_input_extends_extraction_task_input(self) -> None:
        assert issubclass(IncrementalTaskInput, ExtractionTaskInput)

    def test_fetch_tables_incremental_extends_incremental_task_input(self) -> None:
        assert issubclass(FetchTablesIncrementalInput, IncrementalTaskInput)

    def test_fetch_columns_incremental_extends_incremental_task_input(self) -> None:
        assert issubclass(FetchColumnsIncrementalInput, IncrementalTaskInput)

    def test_incremental_extraction_input_extends_extraction_input(self) -> None:
        assert issubclass(IncrementalExtractionInput, ExtractionInput)

    def test_incremental_extraction_output_extends_extraction_output(self) -> None:
        from application_sdk.templates.contracts.sql_metadata import ExtractionOutput

        assert issubclass(IncrementalExtractionOutput, ExtractionOutput)

    def test_no_workflow_args_in_task_inputs(self) -> None:
        for cls in self._input_types:
            assert "workflow_args" not in cls.model_fields, (
                f"{cls.__name__} still has workflow_args field"
            )


# ---------------------------------------------------------------------------
# BLDX-1129 anchor tests — exercise every inline import in the module.
# Each test below executes a code path that contains a function-local
# `import ...` statement; if the import is broken or renamed at runtime,
# the test fails. Patch at the *source* module so the inline import resolves
# the patched object.
# ---------------------------------------------------------------------------


def _make_extractor() -> _MinimalIncremental:
    """Build a _MinimalIncremental without invoking App registration."""
    return _MinimalIncremental.__new__(_MinimalIncremental)


class TestFetchIncrementalMarkerInlineImport:
    """Exercises the inline import in fetch_incremental_marker (line 358)."""

    async def test_calls_fetch_marker_and_maps_output(self) -> None:
        extractor = _make_extractor()
        with patch(
            "application_sdk.common.incremental.marker.fetch_marker",
            new=AsyncMock(
                return_value=MarkerPair(
                    marker="2025-01-01T00:00:00Z",
                    next_marker="2025-02-01T00:00:00Z",
                )
            ),
        ) as mock_fn:
            out = await extractor.fetch_incremental_marker(
                FetchIncrementalMarkerInput(
                    connection_qualified_name="default/test/c",
                    application_name="app",
                    existing_marker="",
                    prepone_enabled=True,
                    prepone_hours=3.0,
                )
            )
        assert isinstance(out, FetchIncrementalMarkerOutput)
        assert out.marker_timestamp == "2025-01-01T00:00:00Z"
        assert out.next_marker_timestamp == "2025-02-01T00:00:00Z"
        mock_fn.assert_awaited_once()

    async def test_first_run_returns_empty_marker_when_storage_returns_none(
        self,
    ) -> None:
        extractor = _make_extractor()
        with patch(
            "application_sdk.common.incremental.marker.fetch_marker",
            new=AsyncMock(
                return_value=MarkerPair(marker=None, next_marker="2025-02-01T00:00:00Z")
            ),
        ):
            out = await extractor.fetch_incremental_marker(
                FetchIncrementalMarkerInput(
                    connection_qualified_name="c",
                    application_name="app",
                )
            )
        assert out.marker_timestamp == ""
        assert out.next_marker_timestamp == "2025-02-01T00:00:00Z"


def _snapshot(
    *, exists: bool = True, json_count: int = 7, run: str | None = "run-0"
) -> CurrentStateSnapshot:
    return CurrentStateSnapshot(
        s3_prefix="persistent-artifacts/apps/app/connection/c/current-state",
        exists=exists,
        json_count=json_count,
        total_bytes=json_count * 10,
        committed_run_id=run,
        keys=(),
    )


_PROBE = "application_sdk.common.incremental.state.store.CurrentStateStore.probe"
_MATERIALIZE = (
    "application_sdk.common.incremental.state.state_writer.materialize_previous_state"
)


class TestReadCurrentState:
    """read_current_state probes; it materializes only for an override."""

    def _input(self, output_path: str = "") -> ReadCurrentStateInput:
        return ReadCurrentStateInput(
            connection_qualified_name="default/test/123",
            application_name="app",
            output_path=output_path,
        )

    async def test_maps_probe_result_without_downloading(self) -> None:
        extractor = _make_extractor()
        with (
            patch(_PROBE, new=AsyncMock(return_value=_snapshot())) as probe,
            patch(_MATERIALIZE, new=AsyncMock()) as materialize,
        ):
            out = await extractor.read_current_state(self._input())
        assert isinstance(out, ReadCurrentStateOutput)
        assert out.current_state_path == ""
        assert out.current_state_s3_prefix == (
            "persistent-artifacts/apps/app/connection/123/current-state"
        )
        assert out.current_state_available is True
        assert out.current_state_json_count == 7
        probe.assert_awaited_once()
        materialize.assert_not_awaited()

    async def test_first_run_state_unavailable(self) -> None:
        extractor = _make_extractor()
        with patch(
            _PROBE, new=AsyncMock(return_value=_snapshot(exists=False, json_count=0))
        ):
            out = await extractor.read_current_state(self._input())
        assert out.current_state_available is False
        assert out.current_state_json_count == 0

    async def test_hook_override_materializes_into_run_scoped_dir(
        self, tmp_path
    ) -> None:
        seen: list[tuple[CurrentStateSnapshot, object]] = []

        class _Hooked(_MinimalIncremental):
            async def after_current_state_read(self, snapshot, local_dir) -> None:
                seen.append((snapshot, local_dir))

        extractor = _Hooked.__new__(_Hooked)
        snap = _snapshot()
        dest = tmp_path / "incremental" / "previous-state"
        with (
            patch(_PROBE, new=AsyncMock(return_value=snap)),
            patch(_MATERIALIZE, new=AsyncMock(return_value=dest)) as materialize,
        ):
            out = await extractor.read_current_state(self._input(str(tmp_path)))
        assert materialize.await_args.args[1] == dest
        assert out.current_state_path == str(dest)
        assert seen == [(snap, dest)]

    async def test_legacy_task_override_still_gets_a_materialized_path(
        self, tmp_path, clean_app_registry, clean_task_registry
    ) -> None:
        """A connector overriding the task (and reading ``current_state_path``
        from ``super()``) keeps a populated path, now run-scoped, and is told
        once to move to the hook."""
        with pytest.warns(DeprecationWarning, match="after_current_state_read"):

            class _LegacyOverride(_MinimalIncremental):
                @task(timeout_seconds=300)
                async def read_current_state(
                    self, input: ReadCurrentStateInput
                ) -> ReadCurrentStateOutput:
                    out = await super().read_current_state(input)
                    assert out.current_state_path, "override lost its local state"
                    return out

        extractor = _LegacyOverride.__new__(_LegacyOverride)
        dest = tmp_path / "incremental" / "previous-state"
        with (
            patch(_PROBE, new=AsyncMock(return_value=_snapshot())),
            patch(_MATERIALIZE, new=AsyncMock(return_value=dest)),
        ):
            out = await extractor.read_current_state(self._input(str(tmp_path)))
        assert out.current_state_path == str(dest)

    def test_compat_flag_is_not_a_classvar_on_the_base(self) -> None:
        """Apps re-annotate inherited ClassVars and fail pyright; the flag must
        be a private attribute set on the overriding subclass only."""
        assert "_sdk_materialize_on_read" not in vars(IncrementalSqlMetadataExtractor)
        assert "_sdk_materialize_on_read" not in getattr(
            IncrementalSqlMetadataExtractor, "__annotations__", {}
        )
        assert not getattr(_MinimalIncremental, "_sdk_materialize_on_read", False)


class TestUpdateIncrementalMarkerInlineImport:
    """Exercises the inline import in update_incremental_marker (line 775)."""

    async def test_empty_next_marker_returns_early_no_import(self) -> None:
        """When next_marker is empty, no inline import should be reached."""
        extractor = _make_extractor()
        out = await extractor.update_incremental_marker(
            UpdateMarkerInput(
                connection_qualified_name="c",
                next_marker_timestamp="",
                application_name="app",
            )
        )
        assert out.marker_written is False

    async def test_persists_marker_via_inline_import(self) -> None:
        extractor = _make_extractor()
        with patch(
            "application_sdk.common.incremental.marker.persist_marker",
            new=AsyncMock(
                return_value=MarkerPersistResult(
                    marker_timestamp="2025-03-01T00:00:00Z",
                    s3_key="s3://bucket/markers/m.json",
                )
            ),
        ) as mock_fn:
            out = await extractor.update_incremental_marker(
                UpdateMarkerInput(
                    connection_qualified_name="c",
                    next_marker_timestamp="2025-03-01T00:00:00Z",
                    application_name="app",
                )
            )
        assert out.marker_written is True
        assert out.marker_timestamp == "2025-03-01T00:00:00Z"
        assert out.s3_key == "s3://bucket/markers/m.json"
        mock_fn.assert_awaited_once()

    async def test_marker_tasks_do_not_call_the_deprecated_shims(self) -> None:
        """The template uses the typed API, so it emits no DeprecationWarning."""
        extractor = _make_extractor()
        with (
            patch(
                "application_sdk.common.incremental.marker.download_marker_from_s3",
                new=AsyncMock(return_value="2025-01-01T00:00:00Z"),
            ),
            patch(
                "application_sdk.common.incremental.marker.upload_bytes",
                new=AsyncMock(),
            ),
            warnings.catch_warnings(),
        ):
            warnings.simplefilter("error", DeprecationWarning)
            fetched = await extractor.fetch_incremental_marker(
                FetchIncrementalMarkerInput(
                    connection_qualified_name="default/test/1",
                    application_name="app",
                    prepone_enabled=False,
                )
            )
            persisted = await extractor.update_incremental_marker(
                UpdateMarkerInput(
                    connection_qualified_name="default/test/1",
                    next_marker_timestamp=fetched.next_marker_timestamp,
                    application_name="app",
                )
            )
        assert fetched.marker_timestamp == "2025-01-01T00:00:00Z"
        assert persisted.marker_written is True
        assert persisted.s3_key.endswith("/connection/1/marker.txt")


class TestExecuteSingleColumnBatchInlineImports:
    """Exercises inline imports in execute_single_column_batch (lines 578-584)."""

    async def test_raises_when_output_path_missing(self) -> None:
        extractor = _make_extractor()
        with pytest.raises(SqlOutputPathMissingError):
            await extractor.execute_single_column_batch(
                ExecuteColumnBatchInput(output_path="", batch_index=0, total_batches=1)
            )

    async def test_executes_batch_happy_path(self, tmp_path) -> None:
        extractor = _make_extractor()
        # Pre-write a batch file the helper would download
        batches_dir = tmp_path / "batches" / "column-table-ids"
        batches_dir.mkdir(parents=True)
        batch_file = batches_dir / "batch-0.json"
        batch_file.write_text('["t1", "t2", "t3"]', encoding="utf-8")

        async def fake_execute_column_sql(self, sql, inp, ctx):
            return 42

        # bind execute_column_sql at instance level
        extractor.execute_column_sql = AsyncMock(return_value=42)

        with (
            patch(
                "application_sdk.execution.get_object_store_prefix",
                return_value="s3://prefix/batches",
            ),
            patch(
                "application_sdk.storage.ops.download_file",
                new=AsyncMock(return_value=None),
            ) as mock_download,
        ):
            out = await extractor.execute_single_column_batch(
                ExecuteColumnBatchInput(
                    output_path=str(tmp_path),
                    batch_index=0,
                    total_batches=1,
                    batches_s3_prefix="s3://explicit/batches",
                    application_name="app",
                )
            )
        assert isinstance(out, ExecuteColumnBatchOutput)
        assert out.batch_index == 0
        assert out.records == 42
        assert out.status == "success"
        # Build sql received the table_ids list
        extractor.execute_column_sql.assert_awaited_once()
        mock_download.assert_awaited_once()

    async def test_batch_file_missing_returns_not_found(self, tmp_path) -> None:
        """If download succeeds but file doesn't exist on disk, status==not_found."""
        extractor = _make_extractor()
        # download_file returns but does NOT create the file
        with (
            patch(
                "application_sdk.execution.get_object_store_prefix",
                return_value="s3://prefix/batches",
            ),
            patch(
                "application_sdk.storage.ops.download_file",
                new=AsyncMock(return_value=None),
            ),
        ):
            out = await extractor.execute_single_column_batch(
                ExecuteColumnBatchInput(
                    output_path=str(tmp_path),
                    batch_index=5,
                    total_batches=10,
                    application_name="app",
                )
            )
        assert out.status == "not_found"
        assert out.batch_index == 5
        assert out.records == 0

    async def test_default_execute_column_sql_raises_not_implemented(
        self, tmp_path
    ) -> None:
        """Default execute_column_sql raises UnimplementedError; batch propagates."""
        extractor = _make_extractor()
        # Don't override execute_column_sql — use default
        batches_dir = tmp_path / "batches" / "column-table-ids"
        batches_dir.mkdir(parents=True)
        (batches_dir / "batch-0.json").write_text('["t1"]', encoding="utf-8")

        with (
            patch(
                "application_sdk.execution.get_object_store_prefix",
                return_value="s3://prefix/batches",
            ),
            patch(
                "application_sdk.storage.ops.download_file",
                new=AsyncMock(return_value=None),
            ),
            pytest.raises(UnimplementedError, match="execute_column_sql"),
        ):
            await extractor.execute_single_column_batch(
                ExecuteColumnBatchInput(
                    output_path=str(tmp_path),
                    batch_index=0,
                    total_batches=1,
                )
            )


class TestPrepareColumnExtractionQueriesInlineImports:
    """Exercises inline imports in prepare_column_extraction_queries
    (lines 413-429)."""

    async def test_raises_when_output_path_missing(self) -> None:
        extractor = _make_extractor()
        with pytest.raises(FileNotFoundError, match="output_path"):
            await extractor.prepare_column_extraction_queries(
                PrepareColumnQueriesInput(
                    output_path="",
                    connection_qualified_name="c",
                    application_name="app",
                )
            )

    async def test_zero_tables_returns_empty_output(self, tmp_path) -> None:
        """When no tables need extraction, returns total_batches=0 and skips upload."""
        extractor = _make_extractor()
        with (
            patch(
                "application_sdk.execution.get_object_store_prefix",
                return_value="s3://prefix/transformed",
            ),
            patch(
                "application_sdk.storage.batch.download_prefix",
                new=AsyncMock(return_value=None),
            ),
            patch(
                "application_sdk.storage.batch.upload_prefix",
                new=AsyncMock(return_value=None),
            ) as mock_upload,
            patch(
                "application_sdk.common.incremental.column_extraction.get_backfill_tables",
                return_value=set(),
            ),
            patch(
                "application_sdk.common.incremental.column_extraction.get_tables_needing_column_extraction",
                return_value=ColumnExtractionAnalysis([], 0, 0, 0),
            ),
        ):
            out = await extractor.prepare_column_extraction_queries(
                PrepareColumnQueriesInput(
                    output_path=str(tmp_path),
                    column_batch_size=10,
                    connection_qualified_name="c",
                    application_name="app",
                    current_state_available=False,
                )
            )
        assert out.total_batches == 0
        assert out.changed_tables == 0
        assert out.backfill_tables == 0
        assert out.total_tables == 0
        # No upload happened because there were no batches
        mock_upload.assert_not_awaited()

    @pytest.mark.parametrize("plain_tuple", [False, True], ids=["named", "plain"])
    async def test_batches_tables_and_uploads(self, tmp_path, plain_tuple) -> None:
        """Happy path: tables exist → batched → JSON files written → uploaded.

        Also with the analysis mocked as the plain 4-tuple it used to return,
        as a consumer's test may still do.
        """
        extractor = _make_extractor()

        fake_rows: list[dict[str, object]] = [{"table_id": f"t{i}"} for i in range(5)]
        analysis = ColumnExtractionAnalysis(fake_rows, 4, 1, 0)

        with (
            patch(
                "application_sdk.execution.get_object_store_prefix",
                side_effect=["s3://prefix/transformed", "s3://prefix/batches"],
            ),
            patch(
                "application_sdk.storage.batch.download_prefix",
                new=AsyncMock(return_value=None),
            ),
            patch(
                "application_sdk.storage.batch.upload_prefix",
                new=AsyncMock(return_value=None),
            ) as mock_upload,
            patch(
                "application_sdk.common.incremental.column_extraction.get_backfill_tables",
                return_value={"t1"},
            ),
            patch(
                "application_sdk.common.incremental.column_extraction.get_tables_needing_column_extraction",
                return_value=tuple(analysis) if plain_tuple else analysis,
            ),
        ):
            out = await extractor.prepare_column_extraction_queries(
                PrepareColumnQueriesInput(
                    output_path=str(tmp_path),
                    column_batch_size=2,  # 5 rows / 2 per batch -> 3 batches
                    connection_qualified_name="c",
                    application_name="app",
                    current_state_available=False,
                )
            )
        assert out.total_batches == 3
        assert out.changed_tables == 4
        assert out.backfill_tables == 1
        assert out.total_tables == 5
        mock_upload.assert_awaited_once()

        # Verify batch files were written
        batches_dir = tmp_path / "batches" / "column-table-ids"
        assert batches_dir.exists()
        files = sorted(batches_dir.glob("batch-*.json"))
        assert len(files) == 3

    async def test_download_state_failure_raises_state_download_error(
        self, tmp_path
    ) -> None:
        """If state download for backfill comparison fails, the task fails with
        StateDownloadError rather than skipping backfill — a skipped backfill
        means tables newly entering the filter never get columns."""
        from application_sdk.common.incremental.incremental_errors import (
            StateDownloadError,
        )

        extractor = _make_extractor()
        with (
            patch(
                "application_sdk.execution.get_object_store_prefix",
                return_value="s3://prefix",
            ),
            patch(
                "application_sdk.storage.batch.download_prefix",
                new=AsyncMock(return_value=None),
            ),
            patch(_PROBE, new=AsyncMock(side_effect=RuntimeError("S3 failure"))),
            patch(
                "application_sdk.common.incremental.column_extraction.get_backfill_tables",
                return_value=set(),
            ) as mock_backfill,
            pytest.raises(StateDownloadError) as excinfo,
        ):
            await extractor.prepare_column_extraction_queries(
                PrepareColumnQueriesInput(
                    output_path=str(tmp_path),
                    column_batch_size=10,
                    connection_qualified_name="c",
                    application_name="app",
                    current_state_available=True,
                    current_state_s3_prefix="s3://state",
                )
            )
        assert isinstance(excinfo.value.__cause__, RuntimeError)
        # Backfill detection never ran against a missing previous state.
        mock_backfill.assert_not_called()


class TestWriteCurrentStateInlineImports:
    """Exercises inline imports in write_current_state (lines 694-703)."""

    def test_upload_concurrency_rejects_zero_and_negative(self) -> None:
        """WriteCurrentStateInput.upload_concurrency is Field(gt=0): 0/-1 would
        build asyncio.Semaphore(0)/Semaphore(-1) in upload_prefix, hanging or
        crashing the upload step — so they must fail at validation."""
        from pydantic import ValidationError

        base = dict(
            workflow_id="wf",
            connection=ConnectionRef(
                attributes=ConnectionAttributes(
                    qualified_name="default/test/c", name="c"
                )
            ),
            output_path="/tmp/out",
        )
        with pytest.raises(ValidationError):
            WriteCurrentStateInput(**base, upload_concurrency=0)
        with pytest.raises(ValidationError):
            WriteCurrentStateInput(**base, upload_concurrency=-1)

    def test_input_level_upload_concurrency_rejects_zero_and_negative(self) -> None:
        """IncrementalExtractionInput.upload_concurrency carries the same
        gt=0 bound so a bad operator value fails before any task runs."""
        from pydantic import ValidationError

        base = dict(
            workflow_id="wf",
            connection=ConnectionRef(
                attributes=ConnectionAttributes(
                    qualified_name="default/test/c", name="c"
                )
            ),
            output_path="/tmp/out",
        )
        with pytest.raises(ValidationError):
            IncrementalExtractionInput(**base, upload_concurrency=0)
        with pytest.raises(ValidationError):
            IncrementalExtractionInput(**base, upload_concurrency=-3)

    @staticmethod
    def _extractor(run_id: str = "run") -> _MinimalIncremental:
        """An extractor whose Temporal context carries *run_id*."""
        extractor = _make_extractor()
        extractor._context = AppContext(
            app_name="app", app_version="0.1.0", run_id=run_id, workflow_id="wf"
        )
        return extractor

    def _make_input(self, **overrides) -> WriteCurrentStateInput:
        defaults = dict(
            workflow_id="wf",
            connection=ConnectionRef(
                attributes=ConnectionAttributes(
                    qualified_name="default/test/123", name="c"
                )
            ),
            output_path="/tmp/out",
            current_state_available=True,
            current_state_s3_prefix="s3://state",
            copy_workers=2,
            application_name="app",
        )
        defaults.update(overrides)
        return WriteCurrentStateInput(**defaults)

    def _snap_result(self, tmp_path, *, diff: bool = True) -> MagicMock:
        snap_result = MagicMock()
        snap_result.current_state_dir = tmp_path / "incremental" / "current-state"
        snap_result.current_state_s3_prefix = "s3://current"
        snap_result.total_files = 5
        snap_result.incremental_diff_dir = (
            tmp_path / "incremental" / "diff" if diff else None
        )
        snap_result.incremental_diff_s3_prefix = "s3://diff" if diff else None
        snap_result.incremental_diff_files = 2 if diff else 0
        return snap_result

    async def test_happy_path_uses_run_scoped_directories(self, tmp_path) -> None:
        extractor = self._extractor()
        snap = _snapshot()
        with (
            patch(_PROBE, new=AsyncMock(return_value=snap)),
            patch(
                _MATERIALIZE,
                new=AsyncMock(side_effect=lambda store, dest, snapshot=None: dest),
            ) as materialize,
            patch(
                "application_sdk.common.incremental.state.state_writer.create_current_state_snapshot",
                new=AsyncMock(return_value=self._snap_result(tmp_path)),
            ) as create,
            patch(
                "application_sdk.common.incremental.state.state_writer.download_transformed_data",
                new=AsyncMock(return_value=tmp_path / "transformed"),
            ),
        ):
            out = await extractor.write_current_state(
                self._make_input(output_path=str(tmp_path))
            )
        assert isinstance(out, WriteCurrentStateOutput)
        assert out.current_state_files == 5
        assert out.incremental_diff_files == 2
        run_dirs = tmp_path / "incremental"
        assert materialize.await_args.args[1] == run_dirs / "previous-state"
        # The probe's snapshot is reused, not probed a second time.
        assert materialize.await_args.args[2] is snap
        kwargs = create.await_args.kwargs
        assert kwargs["previous_state_dir"] == run_dirs / "previous-state"
        assert kwargs["current_state_dir"] == run_dirs / "current-state"
        assert kwargs["incremental_diff_dir"] == run_dirs / "diff"

    async def test_first_run_skips_materialize(self, tmp_path) -> None:
        extractor = self._extractor()
        with (
            patch(
                _PROBE,
                new=AsyncMock(return_value=_snapshot(exists=False, json_count=0)),
            ),
            patch(_MATERIALIZE, new=AsyncMock()) as materialize,
            patch(
                "application_sdk.common.incremental.state.state_writer.create_current_state_snapshot",
                new=AsyncMock(return_value=self._snap_result(tmp_path, diff=False)),
            ) as create,
            patch(
                "application_sdk.common.incremental.state.state_writer.download_transformed_data",
                new=AsyncMock(return_value=tmp_path / "transformed"),
            ),
        ):
            out = await extractor.write_current_state(
                self._make_input(
                    output_path=str(tmp_path), current_state_available=False
                )
            )
        materialize.assert_not_awaited()
        assert create.await_args.kwargs["previous_state_dir"] is None
        assert out.incremental_diff_path == ""
        assert out.incremental_diff_s3_prefix == ""

    async def test_retry_after_commit_reports_the_commit_without_rebuilding(
        self, tmp_path
    ) -> None:
        """An attempt that died after its manifest landed has already replaced
        the previous snapshot; rebuilding would diff the run against itself."""
        extractor = self._extractor()
        with (
            patch(_PROBE, new=AsyncMock(return_value=_snapshot(run="run"))),
            patch(
                "application_sdk.storage.batch.list_data_keys",
                new=AsyncMock(return_value=["d/metadata.json", "d/table/a.json"]),
            ),
            patch(
                "application_sdk.common.incremental.state.state_writer.create_current_state_snapshot",
                new=AsyncMock(),
            ) as create,
        ):
            out = await extractor.write_current_state(
                self._make_input(output_path=str(tmp_path))
            )
        create.assert_not_awaited()
        assert out.current_state_files == 7
        assert out.incremental_diff_files == 2
        assert out.incremental_diff_s3_prefix.endswith("runs/run/incremental-diff")

    async def _write(self, tmp_path, inp: WriteCurrentStateInput) -> AsyncMock:
        """Run write_current_state under Temporal run ID ``temporal-run``."""
        with (
            patch(_PROBE, new=AsyncMock(return_value=_snapshot())),
            patch(
                _MATERIALIZE,
                new=AsyncMock(side_effect=lambda store, dest, snapshot=None: dest),
            ),
            patch(
                "application_sdk.common.incremental.state.state_writer.create_current_state_snapshot",
                new=AsyncMock(return_value=self._snap_result(tmp_path)),
            ) as create,
            patch(
                "application_sdk.common.incremental.state.state_writer.download_transformed_data",
                new=AsyncMock(return_value=tmp_path / "transformed"),
            ),
        ):
            await self._extractor("temporal-run").write_current_state(inp)
        return create

    async def test_omitted_run_id_stamps_with_temporal_run_id(self, tmp_path) -> None:
        """No caller run ID no longer falls back to workflow_id, which repeats
        across runs and would overwrite the live snapshot in place."""
        create = await self._write(
            tmp_path, self._make_input(output_path=str(tmp_path))
        )
        assert create.await_args.kwargs["run_id"] == "temporal-run"

    async def test_disagreeing_run_id_is_ignored_and_logged(
        self, tmp_path, loguru_capture
    ) -> None:
        inp = self._make_input(output_path=str(tmp_path), workflow_run_id="caller-run")
        create = await self._write(tmp_path, inp)
        assert create.await_args.kwargs["run_id"] == "temporal-run"
        warned = [
            r
            for r in loguru_capture
            if r["level"].name == "WARNING" and "caller-run" in r["message"]
        ]
        assert len(warned) == 1
        assert "temporal-run" in warned[0]["message"]

    async def test_matching_run_id_is_not_logged(
        self, tmp_path, loguru_capture
    ) -> None:
        inp = self._make_input(
            output_path=str(tmp_path), workflow_run_id="temporal-run"
        )
        await self._write(tmp_path, inp)
        assert not [r for r in loguru_capture if r["level"].name == "WARNING"]

    async def test_disagreeing_run_id_does_not_steer_the_committed_retry(
        self, tmp_path
    ) -> None:
        """The committed-retry shortcut compares against Temporal's run ID, so a
        caller value that happens to match the committed run cannot skip a
        real rebuild."""
        inp = self._make_input(output_path=str(tmp_path), workflow_run_id="run-0")
        create = await self._write(tmp_path, inp)
        create.assert_awaited_once()

    def test_workflow_run_id_field_is_deprecated(self) -> None:
        from application_sdk.contracts.compat import field_lifecycle

        assert (
            field_lifecycle(WriteCurrentStateInput, "workflow_run_id") == "deprecated"
        )
        inp = self._make_input(workflow_run_id="x")
        with pytest.warns(DeprecationWarning, match="removed in v4.0.0"):
            _ = inp.workflow_run_id

    async def test_exception_raises_typed_error(self, tmp_path) -> None:
        from application_sdk.templates._template_errors import (
            IncrementalStateWriteError,
        )

        extractor = self._extractor()
        with (
            patch(_PROBE, new=AsyncMock(return_value=_snapshot())),
            patch(
                _MATERIALIZE,
                new=AsyncMock(side_effect=lambda store, dest, snapshot=None: dest),
            ),
            patch(
                "application_sdk.common.incremental.state.state_writer.create_current_state_snapshot",
                new=AsyncMock(side_effect=RuntimeError("boom")),
            ),
            patch(
                "application_sdk.common.incremental.state.state_writer.download_transformed_data",
                new=AsyncMock(return_value=tmp_path / "transformed"),
            ),
        ):
            with pytest.raises(IncrementalStateWriteError) as excinfo:
                await extractor.write_current_state(
                    self._make_input(output_path=str(tmp_path))
                )
            assert excinfo.value.code == "INTERNAL_INCREMENTAL_STATE_WRITE"

    async def _raised_when_snapshot_fails(
        self, tmp_path, exc: Exception
    ) -> DiskFullError:
        with (
            patch(_PROBE, new=AsyncMock(return_value=_snapshot())),
            patch(
                _MATERIALIZE,
                new=AsyncMock(side_effect=lambda store, dest, snapshot=None: dest),
            ),
            patch(
                "application_sdk.common.incremental.state.state_writer.create_current_state_snapshot",
                new=AsyncMock(side_effect=exc),
            ),
            patch(
                "application_sdk.common.incremental.state.state_writer.download_transformed_data",
                new=AsyncMock(return_value=tmp_path / "transformed"),
            ),
        ):
            with pytest.raises(DiskFullError) as excinfo:
                await self._extractor().write_current_state(
                    self._make_input(output_path=str(tmp_path))
                )
        return excinfo.value

    @pytest.mark.parametrize("sdr", [False, True])
    async def test_bare_enospc_raises_disk_full(self, tmp_path, sdr) -> None:
        """A step with no disk-full guard (a plain mkdir) is still typed."""
        from application_sdk.common import atomic

        enospc = OSError(
            errno.ENOSPC,
            "No space left on device",
            os.path.join(atomic.TEMPORARY_PATH, "artifacts/current-state"),
        )
        with patch.object(atomic, "is_sdr_worker", return_value=sdr):
            raised = await self._raised_when_snapshot_fails(tmp_path, enospc)

        assert type(raised) is (SdrDiskFullError if sdr else DiskFullError)
        assert raised.__cause__ is enospc

    async def test_typed_disk_full_is_raised_unchanged(self, tmp_path) -> None:
        disk_full = DiskFullError(message="no space left on device")

        assert await self._raised_when_snapshot_fails(tmp_path, disk_full) is disk_full


class TestResolveDatabasePlaceholdersDefault:
    """resolve_database_placeholders is a no-op by default."""

    def test_returns_sql_unchanged(self) -> None:
        extractor = _make_extractor()
        sql = "SELECT * FROM {system_schema}.tables"
        out = extractor.resolve_database_placeholders(
            sql,
            FetchTablesIncrementalInput(),
        )
        assert out == sql


class TestRunOrchestration:
    """End-to-end run() orchestration with all tasks stubbed.

    Patches temporalio.workflow.info() (defensive inline import on line 803)
    and stubs every @task method on the instance.
    """

    def _build_extractor(self):
        """Construct a _MinimalIncremental, stubbing every task with AsyncMock."""
        ext = _make_extractor()
        ext.fetch_incremental_marker = AsyncMock(
            return_value=FetchIncrementalMarkerOutput(
                marker_timestamp="", next_marker_timestamp="2025-04-01T00:00:00Z"
            )
        )
        ext.read_current_state = AsyncMock(
            return_value=ReadCurrentStateOutput(
                current_state_path="/tmp/state",
                current_state_s3_prefix="s3://state",
                current_state_available=False,
                current_state_json_count=0,
            )
        )
        ext.fetch_databases = AsyncMock(
            return_value=FetchDatabasesOutput(total_record_count=2)
        )
        ext.fetch_schemas = AsyncMock(
            return_value=FetchSchemasOutput(total_record_count=3)
        )
        ext.fetch_tables = AsyncMock(
            return_value=FetchTablesOutput(total_record_count=10)
        )
        ext.fetch_columns = AsyncMock(
            return_value=FetchColumnsOutput(total_record_count=100)
        )
        ext.prepare_column_extraction_queries = AsyncMock(
            return_value=PrepareColumnQueriesOutput(
                total_batches=0, changed_tables=0, backfill_tables=0, total_tables=0
            )
        )
        ext.execute_single_column_batch = AsyncMock(
            return_value=ExecuteColumnBatchOutput(
                batch_index=0, records=0, status="success"
            )
        )
        ext.write_current_state = AsyncMock(
            return_value=WriteCurrentStateOutput(
                current_state_path="/tmp/cs",
                current_state_s3_prefix="s3://cs",
                current_state_files=5,
                incremental_diff_path="",
                incremental_diff_s3_prefix="",
                incremental_diff_files=0,
            )
        )
        ext.update_incremental_marker = AsyncMock(
            return_value=UpdateMarkerOutput(marker_written=True)
        )
        return ext

    def _input(self, **overrides) -> IncrementalExtractionInput:
        defaults = dict(
            workflow_id="wf-1",
            connection=ConnectionRef(
                attributes=ConnectionAttributes(
                    qualified_name="default/test/c", name="c"
                )
            ),
            output_path="/tmp/out",
            output_prefix="/tmp",
            incremental_extraction=False,
        )
        defaults.update(overrides)
        return IncrementalExtractionInput(**defaults)

    @staticmethod
    def _patch_workflow_info():
        info = MagicMock()
        info.run_id = "run-xyz"
        return patch("temporalio.workflow.info", return_value=info)

    async def test_full_run_first_run_no_incremental(self) -> None:
        """First run: no incremental-ready, no batches, no marker update."""
        # Use base class so we exercise the real run() (not _MinimalIncremental.run override)
        # We re-implement by calling real run() via super-bypass
        ext = self._build_extractor()
        with self._patch_workflow_info():
            out = await IncrementalSqlMetadataExtractor.run(ext, self._input())
        assert isinstance(out, IncrementalExtractionOutput)
        assert out.success is True
        assert out.databases_extracted == 2
        assert out.schemas_extracted == 3
        assert out.tables_extracted == 10
        # incremental_extraction=False so update_marker not called
        assert out.marker_updated is False
        ext.update_incremental_marker.assert_not_awaited()
        # Not incremental_ready so no batch prep
        ext.prepare_column_extraction_queries.assert_not_awaited()

    async def test_run_with_incremental_ready_executes_batches(self) -> None:
        ext = self._build_extractor()
        # Marker exists + state available -> incremental_ready
        ext.fetch_incremental_marker = AsyncMock(
            return_value=FetchIncrementalMarkerOutput(
                marker_timestamp="2025-01-01T00:00:00Z",
                next_marker_timestamp="2025-02-01T00:00:00Z",
            )
        )
        ext.read_current_state = AsyncMock(
            return_value=ReadCurrentStateOutput(
                current_state_path="/tmp/state",
                current_state_s3_prefix="s3://state",
                current_state_available=True,
                current_state_json_count=10,
            )
        )
        ext.prepare_column_extraction_queries = AsyncMock(
            return_value=PrepareColumnQueriesOutput(
                total_batches=3,
                changed_tables=15,
                backfill_tables=2,
                total_tables=17,
                batches_s3_prefix="s3://batches",
            )
        )
        ext.execute_single_column_batch = AsyncMock(
            side_effect=[
                ExecuteColumnBatchOutput(batch_index=i, records=10, status="success")
                for i in range(3)
            ]
        )

        with self._patch_workflow_info():
            out = await IncrementalSqlMetadataExtractor.run(
                ext, self._input(incremental_extraction=True)
            )
        assert out.column_batches_executed == 3
        assert out.columns_extracted == 30
        assert out.changed_tables == 15
        assert out.backfill_tables == 2
        assert out.marker_updated is True
        ext.update_incremental_marker.assert_awaited_once()

    async def test_run_chunks_batches_above_max_concurrent(self) -> None:
        """When total_batches > MAX_CONCURRENT_COLUMN_BATCHES (10), run in chunks."""
        from application_sdk.templates.incremental_sql_metadata_extractor import (
            MAX_CONCURRENT_COLUMN_BATCHES,
        )

        assert MAX_CONCURRENT_COLUMN_BATCHES == 10
        ext = self._build_extractor()
        ext.fetch_incremental_marker = AsyncMock(
            return_value=FetchIncrementalMarkerOutput(
                marker_timestamp="2025-01-01T00:00:00Z",
                next_marker_timestamp="2025-02-01T00:00:00Z",
            )
        )
        ext.read_current_state = AsyncMock(
            return_value=ReadCurrentStateOutput(
                current_state_path="/tmp/state",
                current_state_s3_prefix="s3://state",
                current_state_available=True,
                current_state_json_count=10,
            )
        )
        ext.prepare_column_extraction_queries = AsyncMock(
            return_value=PrepareColumnQueriesOutput(
                total_batches=12, changed_tables=12, backfill_tables=0, total_tables=12
            )
        )
        ext.execute_single_column_batch = AsyncMock(
            side_effect=[
                ExecuteColumnBatchOutput(batch_index=i, records=1, status="success")
                for i in range(12)
            ]
        )

        with self._patch_workflow_info():
            out = await IncrementalSqlMetadataExtractor.run(
                ext, self._input(incremental_extraction=True)
            )
        # 12 batches in chunks of 10 -> 2 chunks, 12 total awaits
        assert ext.execute_single_column_batch.await_count == 12
        assert out.column_batches_executed == 12
        assert out.columns_extracted == 12

    async def test_run_builds_guid_ref_from_credential_guid(self) -> None:
        """When credential_ref is None but credential_guid is set, run() builds the
        GUID ref through the private helper, not the deprecated public one."""
        from application_sdk.credentials.ref import CredentialRef

        ext = self._build_extractor()
        fake_ref = CredentialRef(credential_guid="some-guid")
        with (
            patch(
                "application_sdk.templates.incremental_sql_metadata_extractor._guid_credential_ref",
                return_value=fake_ref,
            ) as mock_guid_ref,
            self._patch_workflow_info(),
        ):
            await IncrementalSqlMetadataExtractor.run(
                ext,
                self._input(credential_guid="some-guid"),
            )
        mock_guid_ref.assert_called_once_with("some-guid")

    async def test_run_does_not_update_marker_when_no_next_marker(self) -> None:
        ext = self._build_extractor()
        ext.fetch_incremental_marker = AsyncMock(
            return_value=FetchIncrementalMarkerOutput(
                marker_timestamp="", next_marker_timestamp=""
            )
        )
        with self._patch_workflow_info():
            out = await IncrementalSqlMetadataExtractor.run(
                ext, self._input(incremental_extraction=True)
            )
        ext.update_incremental_marker.assert_not_awaited()
        assert out.marker_updated is False

    async def test_run_skips_batches_when_total_batches_zero(self) -> None:
        """is_incremental_ready True but prepare returns 0 batches → no execute calls."""
        ext = self._build_extractor()
        ext.fetch_incremental_marker = AsyncMock(
            return_value=FetchIncrementalMarkerOutput(
                marker_timestamp="2025-01-01T00:00:00Z",
                next_marker_timestamp="2025-02-01T00:00:00Z",
            )
        )
        ext.read_current_state = AsyncMock(
            return_value=ReadCurrentStateOutput(
                current_state_path="/tmp/state",
                current_state_s3_prefix="s3://state",
                current_state_available=True,
                current_state_json_count=10,
            )
        )
        # prep returns 0 batches
        ext.prepare_column_extraction_queries = AsyncMock(
            return_value=PrepareColumnQueriesOutput(
                total_batches=0, changed_tables=0, backfill_tables=0, total_tables=0
            )
        )
        ext.fetch_columns = AsyncMock(
            return_value=FetchColumnsOutput(total_record_count=42)
        )
        with self._patch_workflow_info():
            out = await IncrementalSqlMetadataExtractor.run(
                ext, self._input(incremental_extraction=True)
            )
        ext.execute_single_column_batch.assert_not_awaited()
        assert out.column_batches_executed == 0
        # Falls back to fetch_columns total
        assert out.columns_extracted == 42

    async def test_run_propagates_upload_concurrency_to_write_current_state(
        self,
    ) -> None:
        """A non-default upload_concurrency on the top-level input must reach
        the WriteCurrentStateInput built inside run() — the operator-facing
        knob is only real if it survives the run() hop."""
        ext = self._build_extractor()
        with self._patch_workflow_info():
            await IncrementalSqlMetadataExtractor.run(
                ext, self._input(upload_concurrency=16)
            )
        ext.write_current_state.assert_awaited_once()
        ws_input = ext.write_current_state.await_args.args[0]
        assert ws_input.upload_concurrency == 16

    async def test_run_defaults_upload_concurrency_to_four(self) -> None:
        """No override on the input → write_current_state receives the
        backward-compatible default of 4."""
        ext = self._build_extractor()
        with self._patch_workflow_info():
            await IncrementalSqlMetadataExtractor.run(ext, self._input())
        ext.write_current_state.assert_awaited_once()
        ws_input = ext.write_current_state.await_args.args[0]
        assert ws_input.upload_concurrency == 4
