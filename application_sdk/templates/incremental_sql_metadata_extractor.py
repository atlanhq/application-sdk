"""Incremental SQL metadata extraction App.

Provides ``IncrementalSqlMetadataExtractor``, a concrete orchestrator for
incremental metadata extraction built on top of ``SqlMetadataExtractor``.

The class provides the full incremental orchestration in ``run()`` and defines
the typed contracts for all tasks. Connector implementers subclass this and
implement the abstract tasks (``fetch_databases``, ``fetch_schemas``,
``fetch_tables``, ``transform_data``, ``build_incremental_column_sql``).

Example subclass::

    from application_sdk.templates import IncrementalSqlMetadataExtractor
    from application_sdk.app import task
    from application_sdk.templates.contracts.sql_metadata import (
        FetchDatabasesInput, FetchDatabasesOutput,
        FetchSchemasInput, FetchSchemasOutput,
        TransformInput, TransformOutput,
    )
    from application_sdk.templates.contracts.incremental_sql import (
        FetchTablesIncrementalInput, FetchTablesOutput,
    )

    class MyConnectorExtractor(IncrementalSqlMetadataExtractor):
        incremental_table_sql = "SELECT ... WHERE last_modified > '{marker_timestamp}'"
        incremental_column_sql = "SELECT ... WHERE table_id IN ({table_ids})"

        @task(timeout_seconds=1800)
        async def fetch_databases(self, input: FetchDatabasesInput) -> FetchDatabasesOutput:
            ...

        @task(timeout_seconds=1800)
        async def fetch_schemas(self, input: FetchSchemasInput) -> FetchSchemasOutput:
            ...

        @task(timeout_seconds=1800)
        async def fetch_tables(self, input: FetchTablesIncrementalInput) -> FetchTablesOutput:
            is_incremental = bool(input.marker_timestamp) and input.current_state_available
            sql = self.incremental_table_sql if is_incremental else self.fetch_table_sql
            ...

        @task(timeout_seconds=1800)
        async def transform_data(self, input: TransformInput) -> TransformOutput:
            ...

        def build_incremental_column_sql(self, table_ids, ctx):
            return f"SELECT * FROM columns WHERE table_id IN ({', '.join(table_ids)})"
"""

from __future__ import annotations

import asyncio
import os
import warnings
from abc import abstractmethod
from pathlib import Path
from typing import TYPE_CHECKING, Any, ClassVar, NamedTuple

from temporalio import workflow

from application_sdk._runtime.offload import run_in_thread
from application_sdk.app.task import task
from application_sdk.constants import (
    COLUMN_BATCHES_SUBPATH,
    CURRENT_STATE_SUBPATH,
    TRANSFORMED_SUBDIR,
)
from application_sdk.credentials.ref import _guid_credential_ref
from application_sdk.observability.logger_adaptor import get_logger
from application_sdk.templates._template_errors import (
    IncrementalSqlMetadataExtractorNotImplementedError,
    SqlOutputPathMissingError,
)
from application_sdk.templates.contracts.incremental_sql import (
    ColumnBatchStatus,
    ExecuteColumnBatchInput,
    ExecuteColumnBatchOutput,
    FetchColumnsIncrementalInput,
    FetchIncrementalMarkerInput,
    FetchIncrementalMarkerOutput,
    FetchTablesIncrementalInput,
    IncrementalExtractionInput,
    IncrementalExtractionOutput,
    IncrementalRunContext,
    PrepareColumnQueriesInput,
    PrepareColumnQueriesOutput,
    ReadCurrentStateInput,
    ReadCurrentStateOutput,
    UpdateMarkerInput,
    UpdateMarkerOutput,
    WriteCurrentStateInput,
    WriteCurrentStateOutput,
    marker_from_wire,
    marker_to_wire,
)
from application_sdk.templates.contracts.sql_metadata import (
    FetchColumnsOutput,
    FetchDatabasesInput,
    FetchDatabasesOutput,
    FetchSchemasInput,
    FetchSchemasOutput,
    FetchTablesOutput,
    TransformInput,
    TransformOutput,
)
from application_sdk.templates.sql_metadata_extractor import SqlMetadataExtractor

if TYPE_CHECKING:
    from application_sdk.common.incremental.state.store import CurrentStateSnapshot

__all__ = [
    "IncrementalSqlMetadataExtractor",
    "MAX_CONCURRENT_COLUMN_BATCHES",
]


logger = get_logger(__name__)

# Read at import, not in run(): run() is workflow code, where the sandbox
# refuses os.environ at runtime. Import-time reads are allowed, and the value
# is fixed for the life of the process.
_ATLAN_APPLICATION_NAME: str = os.getenv("ATLAN_APPLICATION_NAME", "")

# Maximum number of column batch tasks to fan-out in parallel.
# Matches v2 behaviour exactly (default Temporal fan-out limit).
MAX_CONCURRENT_COLUMN_BATCHES: int = 10


class _BatchWriteCounts(NamedTuple):
    """What ``prepare_column_extraction_queries`` wrote: batch files and tables."""

    batches: int
    tables: int


class IncrementalSqlMetadataExtractor(SqlMetadataExtractor):
    """Base class for incremental SQL metadata extraction apps.

    .. deprecated::
        Will be removed in v4.0.0. Use
        :class:`application_sdk.templates.SqlApp` instead (custom ``run()``
        for incremental orchestration).

    Subclass this and override the abstract ``@task`` methods to implement
    connector-specific extraction logic.  The ``run()`` method is fully
    concrete and orchestrates the end-to-end incremental flow:

    1. **Phase 1 – Prerequisites**: fetch marker + current-state (sequential).
    2. **Phase 2 – Base extraction**: databases, schemas (parallel), then tables.
    3. **Phase 3 – Incremental columns**: batch preparation + parallel execution
       (only when ``ctx.is_incremental_ready()`` is True).
    4. **Phase 4 – Write state**: create and upload the current-state snapshot.
    5. **Phase 5 – Update marker**: persist the new marker after successful state write.

    Concrete infrastructure tasks (``fetch_incremental_marker``,
    ``read_current_state``, ``prepare_column_extraction_queries``,
    ``execute_single_column_batch``, ``write_current_state``,
    ``update_incremental_marker``) are implemented in this class and call the
    helpers from ``application_sdk.common.incremental``.

    Abstract tasks (``fetch_databases``, ``fetch_schemas``, ``fetch_tables``,
    ``transform_data``) must be implemented by subclasses.  ``fetch_columns``
    has a partial default implementation that skips SQL when incremental mode
    is active.

    Class variables:
        incremental_table_sql: SQL template for incremental table extraction;
            ``None`` means fall back to full SQL.
        incremental_column_sql: SQL template for incremental column extraction;
            ``None`` means fall back to full SQL.
    """

    incremental_table_sql: ClassVar[str | None] = None
    incremental_column_sql: ClassVar[str | None] = None

    def __init_subclass__(cls, **kwargs: Any) -> None:
        super().__init_subclass__(**kwargs)
        # Whether read_current_state must also put the snapshot on disk.
        # Plain private attributes, not ClassVar declarations on the base: an
        # app re-annotating an inherited ClassVar fails pyright.
        if "after_current_state_read" in cls.__dict__:
            cls._sdk_materialize_on_read = True
        if "read_current_state" in cls.__dict__:
            # A connector that overrides the task and reads
            # current_state_path from super()'s output was written against
            # the old contract, where the read downloaded the whole snapshot.
            # Keep that working: the base read still materializes for it.
            cls._sdk_materialize_on_read = True
            warnings.warn(
                f"{cls.__name__} overrides read_current_state, which no longer "
                "downloads the current state by default; override "
                "after_current_state_read(snapshot, local_dir) instead. The "
                "override keeps working — the base task materializes the "
                "snapshot for it — until v4.0.0.",
                DeprecationWarning,
                stacklevel=2,
            )
        if cls.__module__.startswith("application_sdk."):
            return
        if IncrementalSqlMetadataExtractor not in cls.__bases__:
            return
        warnings.warn(
            f"{cls.__name__} subclasses IncrementalSqlMetadataExtractor which is "
            "deprecated. Use application_sdk.templates.SqlApp with a custom "
            "run() for incremental orchestration. Will be removed in v4.0.0.",
            DeprecationWarning,
            stacklevel=2,
        )

    # ------------------------------------------------------------------
    # Abstract tasks — must be implemented by connector subclasses
    # ------------------------------------------------------------------

    @task(timeout_seconds=1800)
    async def fetch_databases(self, input: FetchDatabasesInput) -> FetchDatabasesOutput:
        """Fetch all databases from the source system.

        Override this method in your connector subclass to execute the
        database-listing SQL and return the results.

        The ``input`` carries all standard extraction fields (credentials,
        filters, paths). Use ``input.connection``, ``input.credential_ref``,
        ``input.exclude_filter``, and ``input.include_filter`` as appropriate.
        """
        raise IncrementalSqlMetadataExtractorNotImplementedError(
            message=f"{type(self).__name__} must implement fetch_databases().",
            operation="fetch_databases",
        )

    @task(timeout_seconds=1800)
    async def fetch_schemas(self, input: FetchSchemasInput) -> FetchSchemasOutput:
        """Fetch all schemas from the source system.

        Override this method in your connector subclass to execute the
        schema-listing SQL and return the results.
        """
        raise IncrementalSqlMetadataExtractorNotImplementedError(
            message=f"{type(self).__name__} must implement fetch_schemas().",
            operation="fetch_schemas",
        )

    @task(timeout_seconds=1800)
    async def fetch_tables(  # pyright: ignore[reportIncompatibleMethodOverride]
        self, input: FetchTablesIncrementalInput
    ) -> FetchTablesOutput:
        """Fetch tables, switching between full and incremental SQL based on run context.

        This method is abstract — connectors must implement it. The inputs carry
        everything needed to choose the correct SQL:

        **Full extraction** — when ``input.marker_timestamp`` is empty or
        ``input.current_state_available`` is False:
        use the standard full-extraction SQL (``self.fetch_table_sql``).

        **Incremental extraction** — when both ``input.marker_timestamp`` and
        ``input.current_state_available`` are truthy:
        use ``self.incremental_table_sql`` with the marker timestamp injected
        (filter to tables modified since the marker).

        Recommended implementation pattern::

            @task(timeout_seconds=1800)
            async def fetch_tables(self, input: FetchTablesIncrementalInput) -> FetchTablesOutput:
                is_incremental = (
                    bool(input.marker_timestamp) and input.current_state_available
                )
                if is_incremental and self.incremental_table_sql:
                    sql = self.incremental_table_sql.replace(
                        "{marker_timestamp}", input.marker_timestamp
                    )
                    sql = self.resolve_database_placeholders(sql, input)
                else:
                    sql = prepare_query(self.fetch_table_sql, input)
                results = await self._sql_client.execute(sql, ...)
                return FetchTablesOutput(
                    tables=[r["table_qn"] for r in results],
                    total_record_count=len(results),
                )

        Note: Do NOT mutate ``self.incremental_table_sql`` or ``self.fetch_table_sql``
        — Temporal workers reuse activity instances across runs, so class-attribute
        mutation would bleed between concurrent executions. Always resolve SQL into
        a local variable.
        """
        raise IncrementalSqlMetadataExtractorNotImplementedError(
            message=(
                f"{type(self).__name__} must implement fetch_tables(). "
                "See the docstring for the incremental SQL switching pattern."
            ),
            operation="fetch_tables",
        )

    @task(timeout_seconds=1800)
    async def transform_data(self, input: TransformInput) -> TransformOutput:
        """Transform raw extracted data into the target format.

        This method is abstract — connectors must implement it.

        **Standard extraction** (``input.file_names`` is empty):
            Raw data is read from ``{input.output_path}/raw/{input.typename}/``.

        **Incremental column batch extraction** (``input.file_names`` is non-empty):
            Raw column data from batch execution lives in
            ``{input.output_path}/raw/`` (no typename subdirectory). Use
            ``input.file_names`` to read only those specific parquet files.

        Recommended implementation pattern::

            @task(timeout_seconds=1800)
            async def transform_data(self, input: TransformInput) -> TransformOutput:
                if input.file_names:
                    raw_path = os.path.join(input.output_path, "raw")
                else:
                    raw_path = os.path.join(input.output_path, "raw", input.typename)
                # ... read from raw_path and write to transformed/ ...
        """
        raise IncrementalSqlMetadataExtractorNotImplementedError(
            message=f"{type(self).__name__} must implement transform_data().",
            operation="transform_data",
        )

    # ------------------------------------------------------------------
    # Abstract helper — must be implemented by connector subclasses
    # ------------------------------------------------------------------

    @abstractmethod
    def build_incremental_column_sql(
        self,
        table_ids: list[str],
        ctx: IncrementalRunContext,
    ) -> str:
        """Build the SQL query string for extracting columns for a batch of tables.

        This is the connector-specific method that constructs the column SQL for
        a batch of table IDs. The SDK handles all orchestration — the connector
        only needs to produce the SQL string.

        Examples by database:
        - Oracle: CTE with ``FROM dual UNION ALL`` syntax
        - ClickHouse: ``WHERE table_id IN (...)``
        - PostgreSQL: ``WHERE table_id = ANY(ARRAY[...])``

        Args:
            table_ids: List of table identifiers (catalog.schema.table format).
            ctx: Current :class:`IncrementalRunContext` (for marker, connection info,
                chunk size, etc.).

        Returns:
            Fully rendered SQL query string ready for execution.
        """
        raise IncrementalSqlMetadataExtractorNotImplementedError(
            message=f"{type(self).__name__} must implement build_incremental_column_sql().",
            operation="build_incremental_column_sql",
        )

    # ------------------------------------------------------------------
    # Optional hook — override for database-specific SQL placeholder resolution
    # ------------------------------------------------------------------

    def resolve_database_placeholders(
        self,
        sql: str,
        input: FetchTablesIncrementalInput,
    ) -> str:
        """Replace database-specific placeholders in SQL templates.

        Override this method to handle placeholders like ``{system_schema}``
        (e.g., ``SYS`` for Oracle).

        The default implementation is a no-op — only override when needed.

        Args:
            sql: SQL template with placeholders.
            input: The task input (carries connection, credential, filter info).

        Returns:
            SQL string with database-specific placeholders replaced.
        """
        return sql

    # ------------------------------------------------------------------
    # Concrete tasks — fetch_columns with incremental skip logic
    # ------------------------------------------------------------------

    @task(timeout_seconds=1800)
    async def fetch_columns(  # pyright: ignore[reportIncompatibleMethodOverride]
        self, input: FetchColumnsIncrementalInput
    ) -> FetchColumnsOutput:
        """Fetch columns for a full (non-incremental) extraction run.

        This method is called from run() in two scenarios:

        1. **Full extraction** (first run or incremental_extraction=False): both
           ``input.marker_timestamp`` and ``input.current_state_available`` will be
           falsy. Implement this method to execute the full column SQL and write
           chunk files to ``input.output_path``.

        2. **Incremental run** (``input.marker_timestamp`` and
           ``input.current_state_available`` are both truthy): this method is still
           called but returns immediately with zero counts — column extraction is
           handled by ``execute_single_column_batch()`` instead.

        Implementers: check ``input.marker_timestamp`` and
        ``input.current_state_available`` at the top of your override::

            @task(timeout_seconds=1800)
            async def fetch_columns(self, input: FetchColumnsIncrementalInput) -> FetchColumnsOutput:
                if input.marker_timestamp and input.current_state_available:
                    # Incremental mode — columns handled by batch extraction
                    return FetchColumnsOutput()
                # Full extraction path
                results = await self._sql_client.execute(self.fetch_column_sql, ...)
                return FetchColumnsOutput(total_record_count=results.count)
        """
        if input.marker_timestamp and input.current_state_available:
            logger.info(
                "Skipping generic column fetch — incremental mode active, "
                "columns will be extracted per-batch by execute_single_column_batch()"
            )
            return FetchColumnsOutput()
        raise IncrementalSqlMetadataExtractorNotImplementedError(
            message=(
                f"{type(self).__name__} must implement fetch_columns() for full extraction. "
                "See the docstring for the expected implementation pattern."
            ),
            operation="fetch_columns",
        )

    # ------------------------------------------------------------------
    # Concrete infrastructure tasks — call common/incremental/ helpers
    # ------------------------------------------------------------------

    @task(timeout_seconds=300)
    async def fetch_incremental_marker(
        self, input: FetchIncrementalMarkerInput
    ) -> FetchIncrementalMarkerOutput:
        """Download and process the incremental marker from persistent S3 storage.

        Retrieves the marker written by the previous successful run and generates
        the ``next_marker`` timestamp that will be written after this run succeeds.

        On the first run (no previous marker) returns an empty ``marker_timestamp``
        and a freshly generated ``next_marker_timestamp``.
        """
        from application_sdk.common.incremental.marker import (  # noqa: PLC0415 — circular: package __init__ loads sibling modules
            fetch_marker,
        )

        markers = await fetch_marker(
            connection_qualified_name=input.connection_qualified_name,
            application_name=input.application_name,
            existing_marker=input.existing_marker,
            prepone_enabled=input.prepone_enabled,
            prepone_hours=input.prepone_hours,
        )
        return FetchIncrementalMarkerOutput(
            marker_timestamp=marker_to_wire(markers.marker),
            next_marker_timestamp=markers.next_marker,
        )

    @task(timeout_seconds=300)
    async def read_current_state(
        self, input: ReadCurrentStateInput
    ) -> ReadCurrentStateOutput:
        """Probe the committed current-state snapshot in persistent S3 storage.

        One listing (plus the manifest read): reports whether a snapshot
        exists and how many JSON files it holds, and downloads nothing. The
        tasks that need the files materialize them later, into the run's own
        ``{output_path}/incremental/previous-state``.

        When a subclass overrides :meth:`after_current_state_read` — or, for
        compatibility, overrides this task itself — the snapshot is also
        materialized here, ``current_state_path`` names the directory, and the
        hook runs with it. On the first run the state does not exist and the
        task returns with ``current_state_available=False``.
        """
        from application_sdk.common.incremental.helpers import (  # noqa: PLC0415 — circular: package __init__ loads sibling modules
            get_persistent_artifacts_path,
        )
        from application_sdk.common.incremental.state.state_writer import (  # noqa: PLC0415 — circular: package __init__ loads sibling modules
            materialize_previous_state,
        )
        from application_sdk.common.incremental.state.store import (  # noqa: PLC0415 — circular: package __init__ loads sibling modules
            CurrentStateStore,
            DamagedManifestPolicy,
            RunStateDirs,
        )

        store = CurrentStateStore.for_connection(
            input.connection_qualified_name, input.application_name
        )
        # A damaged manifest blocks every run until it is fixed by hand, so
        # start over: no snapshot means a full extraction, and its commit
        # writes a fresh manifest.
        snapshot = await store.probe(
            on_damaged_manifest=DamagedManifestPolicy.TREAT_AS_ABSENT
        )
        logger.info(
            "Current-state probe: exists=%s json_files=%d committed_run=%s",
            snapshot.exists,
            snapshot.json_count,
            snapshot.committed_run_id,
        )

        local_dir = ""
        if getattr(type(self), "_sdk_materialize_on_read", False):
            dest = (
                RunStateDirs.for_output_path(input.output_path).previous_state
                if input.output_path
                # No output path from an old run(): the per-connection
                # directory the read used before run-scoped state.
                else get_persistent_artifacts_path(
                    input.connection_qualified_name,
                    CURRENT_STATE_SUBPATH,
                    input.application_name,
                )
            )
            materialized = await materialize_previous_state(store, dest, snapshot)
            await self.after_current_state_read(snapshot, materialized)
            local_dir = str(materialized)

        return ReadCurrentStateOutput(
            current_state_path=local_dir,
            current_state_s3_prefix=store.s3_prefix,
            current_state_available=snapshot.exists,
            current_state_json_count=snapshot.json_count,
        )

    async def after_current_state_read(
        self, snapshot: CurrentStateSnapshot, local_dir: Path
    ) -> None:
        """Hook: run connector logic over the committed snapshot on disk.

        Called by :meth:`read_current_state` after it materializes the
        snapshot into *local_dir* (``{output_path}/incremental/previous-state``).
        Overriding this is what makes the read materialize at all; the default
        does nothing and is never reached unless a subclass overrides this or
        ``read_current_state``.

        Args:
            snapshot: The committed snapshot the probe found.
            local_dir: The directory it was materialized into.
        """

    @task(timeout_seconds=3600)
    async def prepare_column_extraction_queries(
        self, input: PrepareColumnQueriesInput
    ) -> PrepareColumnQueriesOutput:
        """Identify tables needing column extraction and write batched table-ID JSON files.

        Downloads transformed data from S3, identifies changed/backfill tables,
        batches their IDs into JSON files, and uploads the batch files to S3 so
        that parallel ``execute_single_column_batch`` tasks can download only
        their specific batch file.

        Returns counts of batches, changed tables, and backfill tables.
        Zero batches means no incremental column extraction is needed.
        """
        import msgspec  # noqa: PLC0415 — msgspec; lazy use only

        from application_sdk.common.incremental.column_extraction import (  # noqa: PLC0415 — circular: package __init__ loads sibling modules
            get_backfill_tables,
            get_tables_needing_column_extraction,
        )
        from application_sdk.common.incremental.state.state_writer import (  # noqa: PLC0415 — circular: package __init__ loads sibling modules
            materialize_previous_state,
        )
        from application_sdk.common.incremental.state.store import (  # noqa: PLC0415 — circular: package __init__ loads sibling modules
            CurrentStateStore,
            RunStateDirs,
        )
        from application_sdk.execution import (  # noqa: PLC0415 — circular: package __init__ loads sibling modules
            get_object_store_prefix,
        )
        from application_sdk.storage.batch import (  # noqa: PLC0415 — circular: package __init__ loads sibling modules
            download_prefix,
            upload_prefix,
        )

        if not input.output_path:
            raise FileNotFoundError(
                "No output_path provided in PrepareColumnQueriesInput"
            )

        # Step 1: Download transformed files from S3
        transformed_local_path = os.path.join(input.output_path, TRANSFORMED_SUBDIR)
        transformed_s3_prefix = get_object_store_prefix(transformed_local_path)
        import pathlib  # noqa: PLC0415 — stdlib pathlib; lazy use only

        transformed_dir = pathlib.Path(transformed_local_path)
        transformed_dir.mkdir(parents=True, exist_ok=True)  # noqa: ASYNC240 — one mkdir of the transformed dir before an async download

        logger.info("Downloading transformed files from S3: %s", transformed_s3_prefix)
        # strip_prefix: transformed_dir already *is* the run's transformed
        # directory; without stripping the store prefix reappears inside it and
        # the <transformed_dir>/table lookup below finds nothing (FND-340).
        await download_prefix(
            prefix=transformed_s3_prefix,
            local_dir=str(transformed_dir),
            strip_prefix=True,
        )

        batch_size = input.column_batch_size
        logger.info("Preparing column extraction batches: batch_size=%d", batch_size)

        # Step 2: Materialize the committed current-state for backfill
        # comparison, into this run's own directory. A same-run retry (or a
        # killed attempt's partial tree) is synced, never trusted as-is, and
        # no other run of the connection shares the directory.
        previous_current_state_dir = None
        if input.current_state_available and input.current_state_s3_prefix:
            # A failure here must fail the task rather than skip backfill:
            # without the previous state, tables newly entering the filter
            # are never detected and never get columns.
            previous_current_state_dir = await materialize_previous_state(
                CurrentStateStore(input.current_state_s3_prefix),
                RunStateDirs.for_output_path(input.output_path).previous_state,
            )

        # Step 3: Find backfill tables using DuckDB
        #
        # Offloaded: both DuckDB steps scan every transformed table JSON for
        # the connection and run SQL over it — seconds to minutes on a large
        # source, with no await inside. Inline they hold the event loop for
        # that whole span, which stops this activity's auto-heartbeat and gets
        # it killed on heartbeat_timeout while it is making progress
        # (ADR-0010).
        logger.info("Analyzing table state to identify backfill candidates...")
        backfill_qns = await run_in_thread(
            get_backfill_tables, transformed_dir, previous_current_state_dir
        )
        backfill_count_for_log = len(backfill_qns) if backfill_qns else 0
        logger.info("Found %d tables needing backfill", backfill_count_for_log)

        # Step 4: Get tables needing column extraction using DuckDB
        # Unpacked by position, not read by field name: the result is a
        # ColumnExtractionAnalysis NamedTuple, but a caller's test may still
        # mock it with the plain 4-tuple it used to be.
        (
            filtered_rows,
            changed_count,
            backfill_count,
            _no_change_count,
        ) = await run_in_thread(
            get_tables_needing_column_extraction, transformed_dir, backfill_qns
        )

        total_tables = changed_count + backfill_count
        if total_tables == 0:
            logger.info("No tables need column extraction")
            return PrepareColumnQueriesOutput(
                total_batches=0,
                changed_tables=0,
                backfill_tables=0,
                total_tables=0,
            )

        logger.info("Batching %d tables into groups of %d", total_tables, batch_size)

        # Step 5: Batch table_ids into JSON files
        batches_dir = pathlib.Path(input.output_path).joinpath(COLUMN_BATCHES_SUBPATH)
        batches_dir.mkdir(parents=True, exist_ok=True)

        def _write_batches() -> _BatchWriteCounts:
            written_batches = 0
            batched = 0
            current_batch: list[str] = []

            for row in filtered_rows:
                current_batch.append(row["table_id"])

                if len(current_batch) >= batch_size:
                    batch_file = batches_dir / f"batch-{written_batches}.json"
                    batch_file.write_bytes(msgspec.json.encode(current_batch))
                    written_batches += 1
                    batched += len(current_batch)
                    current_batch = []

            if current_batch:
                batch_file = batches_dir / f"batch-{written_batches}.json"
                batch_file.write_bytes(msgspec.json.encode(current_batch))
                written_batches += 1
                batched += len(current_batch)
            return _BatchWriteCounts(batches=written_batches, tables=batched)

        # Offloaded: one pass over every table needing extraction, writing a
        # file per batch, with no await in the loop (ADR-0010).
        written = await run_in_thread(_write_batches)

        logger.info(
            "Created %d batch files for %d tables at %s",
            written.batches,
            written.tables,
            batches_dir,
        )

        # Step 6: Upload batch files to S3
        batches_s3_prefix = get_object_store_prefix(str(batches_dir))
        logger.info("Uploading batch files to S3: %s", batches_s3_prefix)
        await upload_prefix(
            local_dir=str(batches_dir),
            prefix=batches_s3_prefix,
            retain_local_copy=True,
        )

        return PrepareColumnQueriesOutput(
            total_batches=written.batches,
            changed_tables=changed_count,
            backfill_tables=backfill_count,
            total_tables=total_tables,
            batches_s3_prefix=batches_s3_prefix,
            batches_local_dir=str(batches_dir),
        )

    @task(timeout_seconds=3600)
    async def execute_single_column_batch(
        self, input: ExecuteColumnBatchInput
    ) -> ExecuteColumnBatchOutput:
        """Execute a single incremental column extraction batch.

        Downloads the batch-specific JSON file of table IDs from S3, calls
        ``build_incremental_column_sql()`` to construct the SQL, then executes
        the query and writes results to the output path.

        The SDK handles all orchestration; the connector only needs to implement
        ``build_incremental_column_sql()``.
        """
        import pathlib  # noqa: PLC0415 — stdlib pathlib; lazy use only

        import msgspec  # noqa: PLC0415 — msgspec; lazy use only

        from application_sdk.execution import (  # noqa: PLC0415 — circular: package __init__ loads sibling modules
            get_object_store_prefix,
        )
        from application_sdk.storage.ops import (  # noqa: PLC0415 — circular: package __init__ loads sibling modules
            download_file,
        )

        if not input.output_path:
            raise SqlOutputPathMissingError()

        # Reconstruct IncrementalRunContext from input fields for SQL building
        ctx = IncrementalRunContext(
            workflow_id=input.workflow_id,
            output_prefix=input.output_prefix,
            output_path=input.output_path,
            marker_timestamp=marker_from_wire(input.marker_timestamp),
            current_state_available=input.current_state_available,
            column_chunk_size=input.column_chunk_size,
            application_name=input.application_name,
        )

        batches_dir = pathlib.Path(input.output_path).joinpath(COLUMN_BATCHES_SUBPATH)
        batches_dir.mkdir(parents=True, exist_ok=True)

        batch_filename = f"batch-{input.batch_index}.json"
        batch_file = batches_dir / batch_filename

        # Download only the specific batch file
        if input.batches_s3_prefix:
            batches_s3_prefix = input.batches_s3_prefix
        else:
            batches_s3_prefix = get_object_store_prefix(str(batches_dir))

        await download_file(
            key=f"{batches_s3_prefix}/{batch_filename}",
            local_path=str(batch_file),
        )

        if not batch_file.exists():
            logger.warning("Batch file not found: %s", batch_file)
            return ExecuteColumnBatchOutput(
                batch_index=input.batch_index,
                records=0,
                status=ColumnBatchStatus.NOT_FOUND,
            )

        table_ids = msgspec.json.decode(batch_file.read_bytes())

        logger.info(
            "Executing column batch %d/%d: %d tables",
            input.batch_index + 1,
            input.total_batches,
            len(table_ids),
        )

        sql = self.build_incremental_column_sql(table_ids, ctx)
        batch_records = await self.execute_column_sql(sql, input, ctx)

        logger.info(
            "Column batch %d/%d complete: %d records",
            input.batch_index + 1,
            input.total_batches,
            batch_records,
        )

        return ExecuteColumnBatchOutput(
            batch_index=input.batch_index,
            records=batch_records,
            status=ColumnBatchStatus.SUCCESS,
        )

    async def execute_column_sql(
        self,
        sql: str,
        input: ExecuteColumnBatchInput,
        ctx: IncrementalRunContext,
    ) -> int:
        """Execute a column SQL query and return the record count.

        This is a helper for ``execute_single_column_batch``. Override in
        subclasses to hook into the query execution layer.

        The default implementation raises ``UnimplementedError`` — subclasses
        that use a SQL client should override this.

        Args:
            sql: Fully rendered SQL query to execute.
            input: The batch task input (paths, credentials, etc.).
            ctx: IncrementalRunContext for this run.

        Returns:
            Number of column records extracted.
        """
        raise IncrementalSqlMetadataExtractorNotImplementedError(
            message=(
                f"{type(self).__name__} must implement execute_column_sql() "
                "to execute the SQL built by build_incremental_column_sql()."
            ),
            operation="execute_column_sql",
        )

    @task(timeout_seconds=3600)
    async def write_current_state(
        self, input: WriteCurrentStateInput
    ) -> WriteCurrentStateOutput:
        """Create lightweight current-state snapshot with deletion detection and commit it.

        Steps:
        1. Build ``transformed_dir`` from ``input.output_path``.
        2. Probe the committed snapshot. If this run already committed it (a
           retry after the commit point), report that commit and stop — the
           previous snapshot it would diff against is gone.
        3. Materialize the previous snapshot into
           ``{output_path}/incremental/previous-state``.
        4. Call ``create_current_state_snapshot()`` into
           ``{output_path}/incremental/current-state`` (copy + diff + delete
           detection + diff upload + manifest commit).

        Every local directory is run-scoped, so nothing is cleaned up here: a
        retry of this run resumes in the same directories, and no other run
        can collide with them.
        """
        from application_sdk.common.incremental.column_extraction import (  # noqa: PLC0415 — circular: package __init__ loads sibling modules
            get_backfill_tables,
        )
        from application_sdk.common.incremental.helpers import (  # noqa: PLC0415 — circular: package __init__ loads sibling modules
            get_persistent_s3_prefix,
        )
        from application_sdk.common.incremental.state.state_writer import (  # noqa: PLC0415 — circular: package __init__ loads sibling modules
            _raise_if_disk_full,
            create_current_state_snapshot,
            download_transformed_data,
            materialize_previous_state,
        )
        from application_sdk.common.incremental.state.store import (  # noqa: PLC0415 — circular: package __init__ loads sibling modules
            CurrentStateStore,
            DamagedManifestPolicy,
            RunStateDirs,
        )
        from application_sdk.constants import (  # noqa: PLC0415 — circular: package __init__ loads sibling modules
            INCREMENTAL_DIFF_SUBPATH_TEMPLATE,
        )
        from application_sdk.storage.batch import (  # noqa: PLC0415 — circular: package __init__ loads sibling modules
            list_data_keys,
        )

        # The run ID stamps the current-state files and keys the published diff,
        # so it must be unique across runs and stable across retries: Temporal's
        # run ID, never a caller-supplied value that may be empty or repeat.
        run_id = self.run_id
        # Read past the deprecated attribute so the SDK's own check does not
        # emit the caller's DeprecationWarning.
        caller_run_id = input.model_dump(include={"workflow_run_id"})["workflow_run_id"]
        if caller_run_id and caller_run_id != run_id:
            logger.warning(
                "Ignoring WriteCurrentStateInput.workflow_run_id=%s; it disagrees "
                "with this run's Temporal run ID %s, which keys the current-state "
                "snapshot and incremental diff instead",
                caller_run_id,
                run_id,
            )
        conn_qn = input.connection.attributes.qualified_name
        app_name = input.application_name

        logger.info(
            "Starting write_current_state: workflow_id=%s run_id=%s",
            input.workflow_id,
            run_id,
        )

        try:
            dirs = RunStateDirs.for_output_path(input.output_path)
            s3_prefix = get_persistent_s3_prefix(conn_qn, app_name)
            store = CurrentStateStore(f"{s3_prefix}/{CURRENT_STATE_SUBPATH}")
            diff_s3_prefix = (
                f"{s3_prefix}/{INCREMENTAL_DIFF_SUBPATH_TEMPLATE.format(run_id=run_id)}"
            )

            snapshot = await store.probe(
                on_damaged_manifest=DamagedManifestPolicy.TREAT_AS_ABSENT
            )
            if snapshot.committed_run_id == run_id:
                # An earlier attempt of this run reached the commit point and
                # then failed (the prune, or the activity result). Its diff was
                # uploaded before the commit; rebuilding now would diff this
                # run's snapshot against itself and publish no changes.
                diff_keys = [
                    k
                    for k in await list_data_keys(diff_s3_prefix)
                    if k.endswith(".json")
                ]
                logger.info(
                    "Current-state already committed by this run (%s); "
                    "reporting that commit",
                    run_id,
                )
                return WriteCurrentStateOutput(
                    current_state_path="",
                    current_state_s3_prefix=store.s3_prefix,
                    current_state_files=snapshot.json_count,
                    incremental_diff_path="",
                    incremental_diff_s3_prefix=diff_s3_prefix if diff_keys else "",
                    incremental_diff_files=len(diff_keys),
                )

            transformed_dir = await download_transformed_data(input.output_path)

            previous_state_dir = None
            # A manifest damaged since read_current_state: diff against no
            # previous state rather than an empty one, as a full extraction.
            if input.current_state_available and not snapshot.manifest_discarded:
                previous_state_dir = await materialize_previous_state(
                    store, dirs.previous_state, snapshot
                )

            result = await create_current_state_snapshot(
                connection_qualified_name=conn_qn,
                transformed_dir=transformed_dir,
                previous_state_dir=previous_state_dir,
                current_state_dir=dirs.current_state,
                s3_prefix=s3_prefix,
                run_id=run_id,
                application_name=app_name,
                copy_workers=input.copy_workers,
                upload_concurrency=input.upload_concurrency,
                # Without it the diff has no backfill tables: tables newly
                # entering the filter get columns extracted but never reach
                # publish through the diff.
                get_backfill_tables_fn=get_backfill_tables,
                incremental_diff_dir=dirs.diff,
                state_store=store,
            )

            return WriteCurrentStateOutput(
                current_state_path=str(result.current_state_dir),
                current_state_s3_prefix=result.current_state_s3_prefix,
                current_state_files=result.total_files,
                incremental_diff_path=(
                    str(result.incremental_diff_dir)
                    if result.incremental_diff_dir
                    else ""
                ),
                incremental_diff_s3_prefix=result.incremental_diff_s3_prefix or "",
                incremental_diff_files=result.incremental_diff_files,
            )

        # conformance: ignore[E004] top-level task handler; re-raises as typed DiskFullError or IncrementalStateWriteError after wrapping cause
        except Exception as e:
            # A full local volume is the volume owner's to fix: raise it with
            # its typed code and audience, not as an internal error. Several
            # steps above write without a disk-full guard, so a bare OSError
            # is typed here too.
            _raise_if_disk_full(e)

            from application_sdk.templates._template_errors import (  # noqa: PLC0415
                IncrementalStateWriteError,
            )

            raise IncrementalStateWriteError(cause=e) from e

    @task(timeout_seconds=120)
    async def update_incremental_marker(
        self, input: UpdateMarkerInput
    ) -> UpdateMarkerOutput:
        """Persist the next marker timestamp to persistent S3 storage.

        Called at the very end of a successful run to record the new
        high-watermark for the next incremental run.

        If ``input.next_marker_timestamp`` is empty, returns immediately
        without writing anything.
        """
        if not input.next_marker_timestamp:
            return UpdateMarkerOutput(marker_written=False)

        from application_sdk.common.incremental.marker import (  # noqa: PLC0415 — circular: package __init__ loads sibling modules
            persist_marker,
        )

        result = await persist_marker(
            connection_qualified_name=input.connection_qualified_name,
            marker_value=input.next_marker_timestamp,
            application_name=input.application_name,
        )
        return UpdateMarkerOutput(
            marker_written=True,
            marker_timestamp=result.marker_timestamp,
            s3_key=result.s3_key,
        )

    # ------------------------------------------------------------------
    # Orchestration — run()
    # ------------------------------------------------------------------

    async def run(  # pyright: ignore[reportIncompatibleMethodOverride]
        self, input: IncrementalExtractionInput
    ) -> IncrementalExtractionOutput:
        """Orchestrate the full incremental metadata extraction pipeline.

        See the class docstring for a description of the five phases.
        Override individual tasks to customise connector behaviour; override
        this method only if you need to change the orchestration structure.
        """
        workflow_id = input.workflow_id
        run_id = workflow.info().run_id
        conn_qn = input.connection.attributes.qualified_name
        application_name = _ATLAN_APPLICATION_NAME

        # Prefer a prebuilt credential_ref; otherwise build the GUID ref from
        # credential_guid (the direct-mode route).
        cred_ref = input.credential_ref
        if cred_ref is None and input.credential_guid:
            cred_ref = _guid_credential_ref(input.credential_guid)

        ctx = IncrementalRunContext(
            workflow_id=workflow_id,
            workflow_run_id=run_id,
            output_prefix=input.output_prefix,
            output_path=input.output_path,
            connection_qualified_name=conn_qn,
            connection_name=input.connection.attributes.name,
            application_name=application_name,
            incremental_extraction=input.incremental_extraction,
            column_batch_size=input.column_batch_size,
            column_chunk_size=input.column_chunk_size,
            copy_workers=input.copy_workers,
            upload_concurrency=input.upload_concurrency,
            prepone_marker_timestamp=input.prepone_marker_timestamp,
            prepone_marker_hours=input.prepone_marker_hours,
        )

        # ================================================================
        # PHASE 1: Incremental prerequisites (sequential)
        # ================================================================
        marker_result = await self.fetch_incremental_marker(
            FetchIncrementalMarkerInput(
                connection_qualified_name=ctx.connection_qualified_name,
                application_name=ctx.application_name,
                prepone_enabled=ctx.prepone_marker_timestamp,
                prepone_hours=float(ctx.prepone_marker_hours),
            )
        )
        ctx.marker_timestamp = marker_from_wire(marker_result.marker_timestamp)
        ctx.next_marker_timestamp = marker_result.next_marker_timestamp

        state_result = await self.read_current_state(
            ReadCurrentStateInput(
                connection_qualified_name=ctx.connection_qualified_name,
                application_name=ctx.application_name,
                output_path=ctx.output_path,
            )
        )
        ctx.current_state_available = state_result.current_state_available
        ctx.current_state_path = state_result.current_state_path
        ctx.current_state_s3_prefix = state_result.current_state_s3_prefix
        ctx.current_state_json_count = state_result.current_state_json_count

        # ================================================================
        # PHASE 2: Base metadata extraction
        # ================================================================
        # Databases and schemas can run in parallel
        db_result, schema_result = await asyncio.gather(
            self.fetch_databases(
                FetchDatabasesInput(
                    workflow_id=workflow_id,
                    connection=input.connection,
                    credential_guid=input.credential_guid,
                    credential_ref=cred_ref,
                    output_prefix=input.output_prefix,
                    output_path=input.output_path,
                    exclude_filter=input.exclude_filter,
                    include_filter=input.include_filter,
                    temp_table_regex=input.temp_table_regex,
                    source_tag_prefix=input.source_tag_prefix,
                )
            ),
            self.fetch_schemas(
                FetchSchemasInput(
                    workflow_id=workflow_id,
                    connection=input.connection,
                    credential_guid=input.credential_guid,
                    credential_ref=cred_ref,
                    output_prefix=input.output_prefix,
                    output_path=input.output_path,
                    exclude_filter=input.exclude_filter,
                    include_filter=input.include_filter,
                    temp_table_regex=input.temp_table_regex,
                    source_tag_prefix=input.source_tag_prefix,
                )
            ),
        )

        # Tables run after databases/schemas
        table_result = await self.fetch_tables(
            FetchTablesIncrementalInput(
                workflow_id=workflow_id,
                connection=input.connection,
                credential_guid=input.credential_guid,
                credential_ref=cred_ref,
                output_prefix=input.output_prefix,
                output_path=input.output_path,
                exclude_filter=input.exclude_filter,
                include_filter=input.include_filter,
                temp_table_regex=input.temp_table_regex,
                source_tag_prefix=input.source_tag_prefix,
                incremental_extraction=ctx.incremental_extraction,
                marker_timestamp=marker_to_wire(ctx.marker_timestamp),
                current_state_available=ctx.current_state_available,
                column_chunk_size=ctx.column_chunk_size,
            )
        )

        # Columns: skip SQL if incremental_ready (handled by batch extraction)
        column_result = await self.fetch_columns(
            FetchColumnsIncrementalInput(
                workflow_id=workflow_id,
                connection=input.connection,
                credential_guid=input.credential_guid,
                credential_ref=cred_ref,
                output_prefix=input.output_prefix,
                output_path=input.output_path,
                exclude_filter=input.exclude_filter,
                include_filter=input.include_filter,
                temp_table_regex=input.temp_table_regex,
                source_tag_prefix=input.source_tag_prefix,
                incremental_extraction=ctx.incremental_extraction,
                marker_timestamp=marker_to_wire(ctx.marker_timestamp),
                current_state_available=ctx.current_state_available,
                column_chunk_size=ctx.column_chunk_size,
            )
        )

        # ================================================================
        # PHASE 3: Incremental column batch extraction (if incremental_ready)
        # ================================================================
        total_columns = column_result.total_record_count
        column_batches_executed = 0

        if ctx.is_incremental_ready():
            prep_result = await self.prepare_column_extraction_queries(
                PrepareColumnQueriesInput(
                    workflow_id=workflow_id,
                    connection=input.connection,
                    credential_guid=input.credential_guid,
                    credential_ref=cred_ref,
                    output_prefix=input.output_prefix,
                    output_path=input.output_path,
                    exclude_filter=input.exclude_filter,
                    include_filter=input.include_filter,
                    temp_table_regex=input.temp_table_regex,
                    source_tag_prefix=input.source_tag_prefix,
                    incremental_extraction=ctx.incremental_extraction,
                    marker_timestamp=marker_to_wire(ctx.marker_timestamp),
                    current_state_available=ctx.current_state_available,
                    column_chunk_size=ctx.column_chunk_size,
                    connection_qualified_name=ctx.connection_qualified_name,
                    current_state_s3_prefix=ctx.current_state_s3_prefix,
                    column_batch_size=ctx.column_batch_size,
                    application_name=ctx.application_name,
                )
            )
            ctx.total_column_batches = prep_result.total_batches
            ctx.changed_tables = prep_result.changed_tables
            ctx.backfill_tables = prep_result.backfill_tables

            if prep_result.total_batches > 0:
                all_batch_results = []
                # Execute in chunks of MAX_CONCURRENT_COLUMN_BATCHES
                for chunk_start in range(
                    0, prep_result.total_batches, MAX_CONCURRENT_COLUMN_BATCHES
                ):
                    chunk_end = min(
                        chunk_start + MAX_CONCURRENT_COLUMN_BATCHES,
                        prep_result.total_batches,
                    )
                    chunk_results = await asyncio.gather(
                        *[
                            self.execute_single_column_batch(
                                ExecuteColumnBatchInput(
                                    workflow_id=workflow_id,
                                    connection=input.connection,
                                    credential_guid=input.credential_guid,
                                    credential_ref=cred_ref,
                                    output_prefix=input.output_prefix,
                                    output_path=input.output_path,
                                    exclude_filter=input.exclude_filter,
                                    include_filter=input.include_filter,
                                    temp_table_regex=input.temp_table_regex,
                                    source_tag_prefix=input.source_tag_prefix,
                                    incremental_extraction=ctx.incremental_extraction,
                                    marker_timestamp=marker_to_wire(
                                        ctx.marker_timestamp
                                    ),
                                    current_state_available=ctx.current_state_available,
                                    column_chunk_size=ctx.column_chunk_size,
                                    batch_index=i,
                                    total_batches=prep_result.total_batches,
                                    batches_s3_prefix=prep_result.batches_s3_prefix,
                                    application_name=ctx.application_name,
                                )
                            )
                            for i in range(chunk_start, chunk_end)
                        ]
                    )
                    all_batch_results.extend(chunk_results)
                total_columns = sum(r.records for r in all_batch_results)
                column_batches_executed = len(all_batch_results)

        # ================================================================
        # PHASE 4: Write current state
        # ================================================================
        ws_result = await self.write_current_state(
            WriteCurrentStateInput(
                workflow_id=workflow_id,
                connection=input.connection,
                credential_guid=input.credential_guid,
                credential_ref=cred_ref,
                output_prefix=input.output_prefix,
                output_path=input.output_path,
                exclude_filter=input.exclude_filter,
                include_filter=input.include_filter,
                temp_table_regex=input.temp_table_regex,
                source_tag_prefix=input.source_tag_prefix,
                incremental_extraction=ctx.incremental_extraction,
                marker_timestamp=marker_to_wire(ctx.marker_timestamp),
                current_state_available=ctx.current_state_available,
                column_chunk_size=ctx.column_chunk_size,
                current_state_s3_prefix=ctx.current_state_s3_prefix,
                copy_workers=ctx.copy_workers,
                upload_concurrency=ctx.upload_concurrency,
                application_name=ctx.application_name,
            )
        )
        ctx.current_state_files = ws_result.current_state_files
        ctx.incremental_diff_path = ws_result.incremental_diff_path
        ctx.incremental_diff_s3_prefix = ws_result.incremental_diff_s3_prefix
        ctx.incremental_diff_files = ws_result.incremental_diff_files

        # ================================================================
        # PHASE 5: Update marker (only after successful state write)
        # ================================================================
        marker_updated = False
        if input.incremental_extraction and ctx.next_marker_timestamp:
            um_result = await self.update_incremental_marker(
                UpdateMarkerInput(
                    connection_qualified_name=ctx.connection_qualified_name,
                    next_marker_timestamp=ctx.next_marker_timestamp,
                    application_name=ctx.application_name,
                )
            )
            marker_updated = um_result.marker_written

        return IncrementalExtractionOutput(
            workflow_id=workflow_id,
            success=True,
            databases_extracted=db_result.total_record_count,
            schemas_extracted=schema_result.total_record_count,
            tables_extracted=table_result.total_record_count,
            columns_extracted=total_columns,
            current_state_files=ctx.current_state_files,
            incremental_diff_files=ctx.incremental_diff_files,
            column_batches_executed=column_batches_executed,
            changed_tables=ctx.changed_tables,
            backfill_tables=ctx.backfill_tables,
            marker_updated=marker_updated,
        )
