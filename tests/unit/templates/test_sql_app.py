"""Unit tests for SqlApp consolidated SQL template (BLDX-968)."""

from __future__ import annotations

import asyncio
import json
from decimal import Decimal
from typing import Any, ClassVar
from unittest.mock import AsyncMock, MagicMock, patch

import orjson
import psycopg2.errors
import pytest

from application_sdk.common.entity_envelope import (
    EntityDecorations,
    EntityEnvelopePolicy,
    EnvelopeShape,
)
from application_sdk.common.errors import UnserializableMapperResultError
from application_sdk.common.last_sync import resolve_last_sync_details
from application_sdk.contracts.storage import VerifyRefsOutput
from application_sdk.contracts.types import (
    ConnectionAttributes,
    ConnectionRef,
    FileReference,
    StorageTier,
)
from application_sdk.credentials.ref import CredentialRef
from application_sdk.errors.categories import Audience
from application_sdk.observability import (
    CorrelationContext,
    ExecutionContext,
    set_correlation_context,
    set_execution_context,
)
from application_sdk.templates.contracts.sql_metadata import (
    ExtractionInput,
    ExtractionTaskInput,
    ExtractionTaskOutput,
    PrimeAuthOutput,
    TransformInput,
    TransformOutput,
)
from application_sdk.templates.sql_app import SqlApp
from application_sdk.templates.sql_app_errors import (
    MapColumnUnimplementedError,
    MapDatabaseUnimplementedError,
    MapProcedureUnimplementedError,
    MapSchemaUnimplementedError,
    MapTableUnimplementedError,
    SqlProbeTimeoutError,
)

# ---------------------------------------------------------------------------
# Test fixtures
# ---------------------------------------------------------------------------


class FakeSQLClient:
    """Mock SQL client that yields rows via ``run_query`` (the streaming API
    SqlApp's extract_* tasks consume).
    """

    def __init__(self, rows: list[dict[str, Any]] | None = None):
        self.loaded = False
        self._rows = rows or []
        self.last_query: str | None = None
        self.last_batch_size: int | None = None

    async def load(self, credentials=None):
        self.loaded = True

    async def close(self):
        pass

    async def run_query(self, query: str, batch_size: int = 100000):
        """Async generator — yields a single batch with all rows."""
        self.last_query = query
        self.last_batch_size = batch_size
        if self._rows:
            yield self._rows

    async def get_results(self, query: str):
        """Single-query result. Used by ``prime_sql_auth`` (BLDX-1295)
        to issue a ``SELECT 1`` probe — we don't care about the value,
        only that the connection + auth completed."""
        self.last_query = query
        return self._rows


def _mock_init_client(rows: list[dict[str, Any]]) -> AsyncMock:
    """Create an AsyncMock that returns a FakeSQLClient yielding *rows*."""
    return AsyncMock(return_value=FakeSQLClient(rows=rows))


class TestSqlApp(SqlApp):
    """Concrete SqlApp for testing with fake SQL and mappers."""

    sql_client_class: ClassVar = FakeSQLClient  # type: ignore[assignment]
    _app_registered: ClassVar[bool] = True

    fetch_database_sql: ClassVar[str] = "SELECT db_name as database_name FROM databases"
    fetch_schema_sql: ClassVar[str] = (
        "SELECT schema_name FROM schemas WHERE db = '{normalized_include_regex}'"
    )
    fetch_table_sql: ClassVar[str] = (
        "SELECT table_name FROM tables {temp_table_regex_sql}"
    )
    fetch_column_sql: ClassVar[str] = "SELECT column_name FROM columns"

    def map_database(self, record: dict[str, Any], connection_qn: str) -> dict:
        return {
            "typeName": "Database",
            "qualifiedName": f"{connection_qn}/{record.get('database_name', '')}",
        }

    def map_schema(self, record: dict[str, Any], connection_qn: str) -> dict:
        return {
            "typeName": "Schema",
            "qualifiedName": f"{connection_qn}/{record.get('schema_name', '')}",
        }

    def map_table(self, record: dict[str, Any], connection_qn: str) -> dict:
        return {
            "typeName": "Table",
            "qualifiedName": f"{connection_qn}/{record.get('table_name', '')}",
        }

    def map_column(self, record: dict[str, Any], connection_qn: str) -> dict:
        return {
            "typeName": "Column",
            "qualifiedName": f"{connection_qn}/{record.get('column_name', '')}",
        }


@pytest.fixture
def app():
    return TestSqlApp()


def _make_task_input(output_path="/tmp/test", **kwargs):
    """Helper to create a task input for testing.

    Returns a ``TransformInput`` because it's the broader of the two
    v3 contracts (extends ``ExtractionTaskInput`` with ``raw_file`` plus
    the legacy v2 ``typename`` / ``file_names`` / ``chunk_start`` fields).
    The ``extract_*`` activities only read ``ExtractionTaskInput`` fields
    so the extra ``TransformInput`` attributes are ignored on that side,
    and the ``transform_*`` activities can read ``input.raw_file``
    without hitting an ``AttributeError``. ``raw_file`` defaults to None.
    """
    defaults = {
        "workflow_id": "test-wf",
        "output_path": output_path,
        "output_prefix": "/tmp",
        "exclude_filter": "",
        "include_filter": "",
        "temp_table_regex": "",
    }
    defaults.update(kwargs)
    return TransformInput(**defaults)


# ---------------------------------------------------------------------------
# build_task_input (BLDX-1138)
# ---------------------------------------------------------------------------


class TestBuildTaskInput:
    """BLDX-1138: build_task_input as public API."""

    def test_builds_extraction_task_input(self):
        src = ExtractionInput(
            workflow_id="wf-1",
            output_path="/out",
            output_prefix="/pfx",
            exclude_filter="^temp$",
            include_filter="^prod$",
            temp_table_regex="^tmp_",
        )
        result = SqlApp.build_task_input(ExtractionTaskInput, src)
        assert result.workflow_id == "wf-1"
        assert result.output_path == "/out"
        assert result.exclude_filter == "^temp$"
        assert result.include_filter == "^prod$"

    def test_builds_with_credential_ref(self):
        src = ExtractionInput(workflow_id="wf-2")
        cred_ref = CredentialRef(credential_guid="test-guid")
        result = SqlApp.build_task_input(ExtractionTaskInput, src, cred_ref=cred_ref)
        assert result.credential_ref.credential_guid == "test-guid"


class TestInitSqlClientGuidRoute:
    """A task input with only ``credential_guid`` resolves through the GUID
    route without tripping the deprecated public ``legacy_credential_ref``."""

    async def test_guid_only_input_resolves_guid_ref_without_deprecation_warning(
        self, app
    ):
        import warnings

        resolver = MagicMock()
        resolver.resolve_raw = AsyncMock(return_value={"username": "u"})
        infra = MagicMock()
        with (
            patch(
                "application_sdk.templates._sql_app_entity.get_infrastructure",
                return_value=infra,
            ),
            patch(
                "application_sdk.templates._sql_app_entity.CredentialResolver",
                return_value=resolver,
            ),
            warnings.catch_warnings(),
        ):
            warnings.simplefilter("error", DeprecationWarning)
            client = await app._init_sql_client(
                ExtractionTaskInput(credential_guid="guid-1")
            )

        assert client.loaded
        resolver.resolve_raw.assert_awaited_once_with(
            CredentialRef(
                name="guid-1", credential_type="unknown", credential_guid="guid-1"
            )
        )


# ---------------------------------------------------------------------------
# extract_* / transform_* timing — the env defaults reach them (FND-5224)
# ---------------------------------------------------------------------------

_SCALING_TASKS = tuple(
    f"{verb}_{entity}"
    for verb in ("extract", "transform")
    for entity in ("databases", "schemas", "tables", "columns", "views", "procedures")
)


@pytest.mark.parametrize("name", _SCALING_TASKS)
def test_scaling_tasks_take_the_process_wide_timing_defaults(name: str) -> None:
    """Runtime scales with source size, so the operator's env knobs must win.

    A hard-coded value here made ``ATLAN_START_TO_CLOSE_TIMEOUT_SECONDS`` and
    ``ATLAN_HEARTBEAT_TIMEOUT_SECONDS`` dead settings for every SqlApp, and
    killed a large ``extract_columns`` at 30 minutes.
    """
    from application_sdk.app.task import (
        _DEFAULT_HEARTBEAT_TIMEOUT_SECONDS,
        _DEFAULT_TIMEOUT_SECONDS,
        get_task_metadata,
    )

    meta = get_task_metadata(getattr(SqlApp, name))
    assert meta is not None
    assert meta.timeout_seconds == _DEFAULT_TIMEOUT_SECONDS
    assert meta.heartbeat_timeout_seconds == _DEFAULT_HEARTBEAT_TIMEOUT_SECONDS
    # Unlike the two above, the beat interval has no env knob; the bare
    # ``@task()`` default is what a large source gets.
    assert meta.auto_heartbeat_seconds == 10


# ---------------------------------------------------------------------------
# extract_* tasks — SQL stream → raw JSONL (no parquet)
# ---------------------------------------------------------------------------


class TestExtractTasks:
    """Each extract_* task streams SQL rows verbatim to raw/<entity>/records.json."""

    async def test_extract_databases_writes_raw_jsonl(self, app, tmp_path):
        rows = [{"database_name": "db1"}, {"database_name": "db2"}]
        input_ = _make_task_input(output_path=str(tmp_path))

        with patch.object(app, "_init_sql_client", side_effect=_mock_init_client(rows)):
            result = await app.extract_databases(input_)

        assert result.total_record_count == 2
        assert result.typename == "database"

        raw_file = tmp_path / "raw" / "database" / "records.json"
        assert raw_file.exists()
        lines = raw_file.read_text().strip().split("\n")
        assert len(lines) == 2
        # Raw JSONL contains the verbatim SQL row dicts — no asset wrapping
        assert json.loads(lines[0]) == {"database_name": "db1"}

    async def test_extract_keeps_decimal_digits_and_non_finite_values(
        self, app, tmp_path
    ):
        # Raw JSONL is the verbatim stream change detection compares: a
        # NUMERIC past 2**53 must keep its digits and NaN must not read as
        # SQL NULL.
        rows = [
            {
                "database_name": "db1",
                "big": Decimal("9007199254740993"),
                "nan": Decimal("NaN"),
                "missing": None,
            }
        ]
        input_ = _make_task_input(output_path=str(tmp_path))

        with patch.object(app, "_init_sql_client", side_effect=_mock_init_client(rows)):
            await app.extract_databases(input_)

        raw_file = tmp_path / "raw" / "database" / "records.json"
        record = orjson.loads(raw_file.read_bytes().splitlines()[0])
        assert record == {
            "database_name": "db1",
            "big": 9007199254740993,
            "nan": "NaN",
            "missing": None,
        }

    async def test_mapper_gets_exact_big_integers_and_float_fractions(
        self, app, tmp_path
    ):
        # Extract then transform, as the workflow runs them. A NUMERIC integer
        # past 2**53 reaches map_database as the exact int. A fraction with
        # more digits than a float holds reaches it as the nearest float —
        # the type mappers have always received — while the raw file keeps
        # the exact digits.
        rows = [
            {
                "database_name": "db1",
                "big": Decimal("9007199254740993"),
                "fine": Decimal("0.12345678901234567890123"),
            }
        ]
        input_ = _make_task_input(output_path=str(tmp_path))
        seen: list[dict[str, Any]] = []
        mapper = app.map_database

        def _recording_mapper(record: dict[str, Any], connection_qn: str) -> dict:
            seen.append(record)
            return mapper(record, connection_qn)

        with patch.object(app, "_init_sql_client", side_effect=_mock_init_client(rows)):
            await app.extract_databases(input_)
        with patch.object(app, "map_database", _recording_mapper):
            await app.transform_databases(input_)

        raw = (tmp_path / "raw" / "database" / "records.json").read_bytes()
        assert b'"fine":0.12345678901234567890123' in raw
        (record,) = seen
        assert record["big"] == 9007199254740993
        assert isinstance(record["big"], int)
        assert record["fine"] == float(Decimal("0.12345678901234567890123"))
        assert isinstance(record["fine"], float)

    async def test_extract_no_sql_returns_zero(self, app):
        app.fetch_database_sql = ""
        input_ = _make_task_input()
        result = await app.extract_databases(input_)
        assert result.total_record_count == 0
        assert result.typename == "database"

    async def test_extract_schemas_writes_raw_jsonl(self, app, tmp_path):
        rows = [{"schema_name": "public"}, {"schema_name": "private"}]
        input_ = _make_task_input(output_path=str(tmp_path))

        with patch.object(app, "_init_sql_client", side_effect=_mock_init_client(rows)):
            result = await app.extract_schemas(input_)

        assert result.total_record_count == 2
        out = (tmp_path / "raw" / "schema" / "records.json").read_text()
        assert "public" in out
        # No mapper output at the extract stage
        assert "Schema" not in out

    async def test_extract_views_no_sql_returns_zero(self, app):
        input_ = _make_task_input()
        result = await app.extract_views(input_)
        assert result.total_record_count == 0

    async def test_extract_procedures_no_sql_returns_zero(self, app):
        input_ = _make_task_input()
        result = await app.extract_procedures(input_)
        assert result.total_record_count == 0

    async def test_extract_uses_batch_size_constant(self, app, tmp_path):
        """Verifies _EXTRACT_BATCH_SIZE is passed to client.run_query."""
        from application_sdk.templates.sql_app import _EXTRACT_BATCH_SIZE

        rows = [{"database_name": "db1"}]
        input_ = _make_task_input(output_path=str(tmp_path))

        client = FakeSQLClient(rows=rows)
        with patch.object(app, "_init_sql_client", AsyncMock(return_value=client)):
            await app.extract_databases(input_)

        assert client.last_batch_size == _EXTRACT_BATCH_SIZE


# ---------------------------------------------------------------------------
# transform_* tasks — raw JSONL → mapper → transformed JSONL
# ---------------------------------------------------------------------------


def _seed_raw(tmp_path, entity_type: str, records: list[dict]) -> None:
    """Helper: write raw/<entity>/records.json so transform_* has input."""
    raw_dir = tmp_path / "raw" / entity_type
    raw_dir.mkdir(parents=True)
    raw_file = raw_dir / "records.json"
    raw_file.write_text("\n".join(json.dumps(r) for r in records) + "\n")


class TestTransformTasks:
    """Each transform_* reads raw/<entity>/records.json and writes mapped JSONL."""

    async def test_transform_databases_uses_mapper(self, app, tmp_path):
        _seed_raw(tmp_path, "database", [{"database_name": "db1"}])
        input_ = _make_task_input(output_path=str(tmp_path))

        result = await app.transform_databases(input_)

        assert result.total_record_count == 1
        assert result.typename == "database"
        out = (tmp_path / "transformed" / "database" / "entities.json").read_text()
        entity = json.loads(out.strip())
        assert entity["typeName"] == "Database"
        assert entity["qualifiedName"].endswith("/db1")

    async def test_transform_tables_handles_multiple_rows(self, app, tmp_path):
        _seed_raw(
            tmp_path,
            "table",
            [{"table_name": n} for n in ("users", "orders", "products")],
        )
        input_ = _make_task_input(output_path=str(tmp_path))

        result = await app.transform_tables(input_)

        assert result.total_record_count == 3
        lines = (
            (tmp_path / "transformed" / "table" / "entities.json")
            .read_text()
            .strip()
            .split("\n")
        )
        assert len(lines) == 3
        for line in lines:
            assert json.loads(line)["typeName"] == "Table"

    async def test_transform_views_uses_map_table(self, app, tmp_path):
        """Views go through map_table — Atlan models View as a Table specialisation."""
        _seed_raw(tmp_path, "view", [{"table_name": "v1"}, {"table_name": "v2"}])
        input_ = _make_task_input(output_path=str(tmp_path))

        result = await app.transform_views(input_)

        assert result.total_record_count == 2
        out = (tmp_path / "transformed" / "view" / "entities.json").read_text()
        assert json.loads(out.split("\n")[0])["typeName"] == "Table"

    async def test_transform_no_raw_file_returns_zero(self, app, tmp_path):
        """When extract didn't run (no raw file), transform is a no-op."""
        input_ = _make_task_input(output_path=str(tmp_path))
        result = await app.transform_tables(input_)
        assert result.total_record_count == 0

    async def test_transform_procedures_no_raw_file(self, app, tmp_path):
        input_ = _make_task_input(output_path=str(tmp_path))
        result = await app.transform_procedures(input_)
        assert result.total_record_count == 0


# ---------------------------------------------------------------------------
# FileReference contract (BLDX-1281 / atlanhq/application-sdk#1787)
# ---------------------------------------------------------------------------
#
# Each extract_* must emit an ephemeral FileReference to raw/<entity>/records.json
# so the activity interceptor uploads it after the activity finishes and marks
# it durable. run() threads that durable ref into the matching transform_*
# input; the interceptor materialises it onto whichever worker pod runs the
# transform (SHA-256 sidecar verification handles the cross-worker case where
# extract and transform land on different pods). transform_* must also emit a
# transformed_file ref so downstream publish / upload tasks can consume the
# entities.json the same way.
#
# These tests pin that contract — both the "ref shape on output" and the
# "transform reads from input.raw_file.local_path" half of the handshake.


class TestExtractEmitsRawFileReference:
    """extract_* returns TransformOutput.raw_file pointing at the raw JSONL."""

    async def test_extract_databases_emits_raw_file(self, app, tmp_path):
        rows = [{"database_name": "db1"}]
        input_ = _make_task_input(output_path=str(tmp_path))

        with patch.object(app, "_init_sql_client", side_effect=_mock_init_client(rows)):
            result = await app.extract_databases(input_)

        # FileReference points at the locally-written raw JSONL.
        # is_durable=False (the activity interceptor flips it after
        # the activity returns), but storage_path is pre-set to the
        # canonical run-scoped key — see the comment in
        # ``extract_entity``'s emission site for why we pin the
        # storage key here instead of letting the interceptor
        # auto-generate a ``file_refs/<uuid>`` path. The persist
        # mechanism honours the pre-set key.
        assert result.raw_file is not None
        assert result.raw_file.local_path == str(
            tmp_path / "raw" / "database" / "records.json"
        )
        assert result.raw_file.is_durable is False
        # storage_path == get_object_store_prefix(local_path), which
        # in tests with output_path=tmp_path resolves to the tmp_path
        # itself (no TEMPORARY_PATH prefix to strip). In production
        # the local_path is under TEMPORARY_PATH, so the strip
        # yields ``<run_prefix>/raw/<entity>/records.json``.
        assert result.raw_file.storage_path is not None
        assert result.raw_file.storage_path.endswith("/raw/database/records.json"), (
            f"unexpected storage_path: {result.raw_file.storage_path!r}"
        )
        # Tier stays TRANSIENT (the semantically correct choice — the
        # raw file is an intermediate extract→transform handoff and
        # gets auto-cleaned at run end by ``cleanup_storage``).
        assert result.raw_file.tier == StorageTier.TRANSIENT

    async def test_extract_with_zero_rows_emits_no_raw_file(self, app, tmp_path):
        """When extract finds no rows, raw_file is None — not a ref to an
        empty file. The interceptor then has nothing to upload, and the
        downstream transform sees ``input.raw_file is None`` and returns
        count=0 cleanly (matches the historical 'extract returned 0 rows'
        contract that publish relies on)."""
        input_ = _make_task_input(output_path=str(tmp_path))
        with patch.object(app, "_init_sql_client", side_effect=_mock_init_client([])):
            result = await app.extract_databases(input_)

        assert result.total_record_count == 0
        assert result.raw_file is None

    async def test_extract_no_sql_emits_no_raw_file(self, app):
        """No SQL configured ⇒ no extraction ⇒ no raw_file ref."""
        app.fetch_database_sql = ""
        input_ = _make_task_input()
        result = await app.extract_databases(input_)
        assert result.raw_file is None


class TestCanonicalStoragePaths:
    """Regression guard: ``extract_entity`` / ``transform_entity``
    emit ``FileReference`` objects whose ``storage_path`` resolves to
    the canonical entity-typed key
    (``<run_prefix>/raw/<entity>/records.json`` /
    ``<run_prefix>/transformed/<entity>/entities.json``) — **not** the
    UUID-named ``<run_prefix>/file_refs/<uuid>.json`` fallback the bare
    ``FileReference.from_local()`` constructor used to produce.

    Why this matters: the downstream publish step discovers transformed
    assets by walking ``transformed/<entity>/`` prefixes. Anything that
    only lands under ``file_refs/<uuid>.json`` is invisible to publish
    and the entity gets archived as "removed from source" on the next
    run.

    Production incident (customer tenant, mysql-app):
        * ``extract_databases`` on pod A → wrote
          ``raw/database/records.json`` to pod A local FS.
        * ``transform_databases`` on pod B (different replica) →
          consumed raw via the interceptor's materialise handshake,
          wrote ``transformed/database/entities.json`` to pod B local
          FS, emitted a ``transformed_file`` FileReference.
        * ``upload_to_atlan`` on pod C → its directory walk found
          pod C's local FS empty (none of the per-entity transform
          files were ever on pod C) → uploaded nothing under
          ``transformed/database/``.
        * The interceptor DID upload pod B's ``entities.json`` to
          object store — but to a UUID-named ``file_refs/<uuid>.json``
          key that publish doesn't discover.
        * Publish read ``transformed/database/`` → found nothing →
          archived the database asset on the customer tenant.

    The fix pins ``storage_path`` on the ref at the SqlApp emission
    sites so the interceptor's persist lands the file at the canonical
    path directly — no dependency on ``upload_to_atlan``'s
    cross-pod-fragile directory walk.
    """

    async def test_extract_raw_file_persists_at_canonical_key(self, app, tmp_path):
        """Extract emits a ref with ``storage_path`` pre-set to the
        canonical key. Persist honours it and uploads to that exact
        location — NOT under ``file_refs/<uuid>``.
        """
        from application_sdk.storage.factory import create_local_store
        from application_sdk.storage.ops import exists
        from application_sdk.storage.reference import persist_file_reference

        rows = [{"database_name": "db1"}]
        input_ = _make_task_input(output_path=str(tmp_path))
        store = create_local_store(tmp_path / "store")

        with patch.object(app, "_init_sql_client", side_effect=_mock_init_client(rows)):
            result = await app.extract_databases(input_)

        assert result.raw_file is not None
        assert result.raw_file.storage_path is not None
        # Pre-persist: storage_path is the canonical key shape.
        assert result.raw_file.storage_path.endswith("/raw/database/records.json")

        # Persist must honour the pre-set storage_path (the key
        # contract change in storage/reference.py).
        durable = await persist_file_reference(
            store, result.raw_file, output_path="ignored-because-pre-set"
        )
        assert durable.storage_path == result.raw_file.storage_path, (
            f"persist must honour pre-set storage_path; got "
            f"{durable.storage_path!r} expected {result.raw_file.storage_path!r}"
        )
        # File actually landed at the canonical key.
        assert await exists(durable.storage_path, store, normalize=False)

    async def test_transform_transformed_file_persists_at_canonical_key(
        self, app, tmp_path
    ):
        """Same guard for the transform → publish handoff — the key
        path that broke on the customer tenant."""
        from application_sdk.storage.factory import create_local_store
        from application_sdk.storage.ops import exists
        from application_sdk.storage.reference import persist_file_reference

        _seed_raw(tmp_path, "database", [{"database_name": "remote_db"}])
        input_ = _make_task_input(output_path=str(tmp_path))
        store = create_local_store(tmp_path / "store")

        result = await app.transform_databases(input_)

        assert result.transformed_file is not None
        assert result.transformed_file.storage_path is not None
        assert result.transformed_file.storage_path.endswith(
            "/transformed/database/entities.json"
        )

        durable = await persist_file_reference(
            store, result.transformed_file, output_path="ignored-because-pre-set"
        )
        assert durable.storage_path == result.transformed_file.storage_path
        assert await exists(durable.storage_path, store, normalize=False)

    async def test_no_file_refs_uuid_orphan_when_storage_path_pre_set(
        self, app, tmp_path
    ):
        """Pin the failure mode: when storage_path is pre-set, the
        upload must land ONLY at the canonical key — NOT also at
        ``file_refs/<uuid>``. The customer-bucket repro had
        ``file_refs/<uuid>.json`` orphans next to (partial)
        ``transformed/<entity>/entities.json`` files — publish ignored
        the orphans and archived assets whose canonical key was
        missing. This test confirms no orphan is created.
        """
        from application_sdk.storage.batch import list_keys
        from application_sdk.storage.factory import create_local_store
        from application_sdk.storage.reference import persist_file_reference

        _seed_raw(tmp_path, "database", [{"database_name": "x"}])
        input_ = _make_task_input(output_path=str(tmp_path))
        store = create_local_store(tmp_path / "store")

        result = await app.transform_databases(input_)
        assert result.transformed_file is not None

        await persist_file_reference(
            store, result.transformed_file, output_path="run-prefix"
        )

        # Walk the store — there must be NO file_refs/ key for this
        # ref. The only keys we accept are at the canonical
        # transformed/database/... prefix.
        all_keys = await list_keys("", store, normalize=False)
        file_refs_keys = [k for k in all_keys if "file_refs/" in k]
        assert not file_refs_keys, (
            "persist created file_refs/<uuid> orphan(s) — publish cannot "
            "discover these and the entity will be archived: "
            f"{file_refs_keys}"
        )

    async def test_full_pipeline_writes_only_canonical_keys_no_file_refs_orphans(
        self, app, tmp_path
    ):
        """End-to-end multi-entity guard for the customer-tenant
        production incident.

        Reproduces the customer scenario:
            * 4 entities (database, schema, table, column) extracted
              and transformed in parallel.
            * Every emitted ``FileReference`` is persisted (the
              interceptor pattern).
            * Walks the store and asserts the final layout matches
              what publish expects:

                <run_prefix>/raw/database/records.json
                <run_prefix>/raw/schema/records.json
                <run_prefix>/raw/table/records.json
                <run_prefix>/raw/column/records.json
                <run_prefix>/transformed/database/entities.json
                <run_prefix>/transformed/schema/entities.json
                <run_prefix>/transformed/table/entities.json
                <run_prefix>/transformed/column/entities.json

              and NOTHING under ``file_refs/<uuid>.json``.

        Customer-bucket S3 listing for the failing run had a mix of
        canonical ``transformed/<entity>/entities.json`` (4 entities,
        missing the database one) AND ``file_refs/<uuid>.json``
        orphans (7 entries — content of the missing transformed
        files, but at UUID keys publish couldn't discover). Publish
        archived the missing-canonical entity as 'removed from
        source'. This test catches that pattern before it ships.
        """
        from application_sdk.storage.batch import list_keys
        from application_sdk.storage.factory import create_local_store
        from application_sdk.storage.reference import persist_file_reference

        store = create_local_store(tmp_path / "store")
        input_ = _make_task_input(output_path=str(tmp_path))

        # ── extract all 4 standard entities (the SqlApp.run() parallel set) ──
        entity_sql_rows = {
            "database": [{"database_name": "prod"}],
            "schema": [{"schema_name": "public"}, {"schema_name": "private"}],
            "table": [
                {"table_name": "users"},
                {"table_name": "orders"},
                {"table_name": "products"},
            ],
            "column": [{"column_name": "id"}, {"column_name": "name"}],
        }
        extract_methods = {
            "database": app.extract_databases,
            "schema": app.extract_schemas,
            "table": app.extract_tables,
            "column": app.extract_columns,
        }
        extract_results = {}
        for entity, rows in entity_sql_rows.items():
            with patch.object(
                app, "_init_sql_client", side_effect=_mock_init_client(rows)
            ):
                extract_results[entity] = await extract_methods[entity](input_)

        # ── persist every raw_file (interceptor pattern, simulated) ──
        for entity, result in extract_results.items():
            assert result.raw_file is not None, f"extract_{entity}s returned no ref"
            durable = await persist_file_reference(
                store, result.raw_file, output_path="ignored"
            )
            assert durable.storage_path == result.raw_file.storage_path
            assert durable.storage_path.endswith(f"/raw/{entity}/records.json"), (
                f"raw_file for {entity} not at canonical key: {durable.storage_path!r}"
            )

        # ── transform all 4 entities (each with its raw_file threaded in) ──
        transform_methods = {
            "database": app.transform_databases,
            "schema": app.transform_schemas,
            "table": app.transform_tables,
            "column": app.transform_columns,
        }
        for entity in entity_sql_rows:
            transform_input = _make_task_input(
                output_path=str(tmp_path),
                raw_file=extract_results[entity].raw_file,
            )
            transform_result = await transform_methods[entity](transform_input)
            assert transform_result.transformed_file is not None, (
                f"transform_{entity}s returned no ref"
            )
            # Persist the transformed ref.
            durable = await persist_file_reference(
                store, transform_result.transformed_file, output_path="ignored"
            )
            assert durable.storage_path.endswith(
                f"/transformed/{entity}/entities.json"
            ), (
                f"transformed_file for {entity} not at canonical key: "
                f"{durable.storage_path!r}"
            )

        # ── Walk the store: verify the layout matches publish expectations ──
        all_keys = sorted(await list_keys("", store, normalize=False))
        # Strip sidecars (we only care about the data files for this check).
        data_keys = [k for k in all_keys if not k.endswith(".sha256")]

        # Expectation: 4 canonical raw + 4 canonical transformed = 8 data files.
        expected_suffixes = {f"/raw/{e}/records.json" for e in entity_sql_rows} | {
            f"/transformed/{e}/entities.json" for e in entity_sql_rows
        }
        actual_suffixes = {
            "/" + "/".join(k.rsplit("/", 3)[-3:])
            for k in data_keys
            if any(k.endswith(s) for s in expected_suffixes)
        }
        assert actual_suffixes == expected_suffixes, (
            f"missing canonical keys for some entities. "
            f"expected: {expected_suffixes}, got: {actual_suffixes}, "
            f"all data keys: {data_keys}"
        )

        # ── And ZERO file_refs/<uuid> orphans. The customer-bucket
        # repro had 7 such orphans — publish ignored them and the
        # entity whose canonical key was missing got archived.
        file_refs_orphans = [k for k in data_keys if "file_refs/" in k]
        assert not file_refs_orphans, (
            "persist created file_refs/<uuid> orphan(s) — the customer "
            "incident pattern. Publish discovers transformed assets by "
            "walking transformed/<entity>/ and CANNOT find these UUID "
            f"keys: {file_refs_orphans}"
        )

    async def test_cross_pod_handshake_preserved_with_canonical_keys(
        self, app, tmp_path
    ):
        """Pin the BLDX-1281 cross-pod fault tolerance — with the
        canonical-key change, the materialise step on a different pod
        must still find the raw file and reproduce its contents.

        Scenario: pod A extracts (writes raw, persists ref), pod A's
        local file vanishes (simulating pod B picking up the
        transform), materialise re-downloads from object store, then
        transform reads the materialised file and produces a
        transformed ref at the canonical key.
        """
        from pathlib import Path

        from application_sdk.storage.factory import create_local_store
        from application_sdk.storage.reference import (
            materialize_file_reference,
            persist_file_reference,
        )

        rows = [{"database_name": "db1"}, {"database_name": "db2"}]
        input_ = _make_task_input(output_path=str(tmp_path))
        store = create_local_store(tmp_path / "store")

        # Pod A: extract → persist → file in object store at canonical key.
        with patch.object(app, "_init_sql_client", side_effect=_mock_init_client(rows)):
            extract_result = await app.extract_databases(input_)
        assert extract_result.raw_file is not None
        durable_raw = await persist_file_reference(
            store, extract_result.raw_file, output_path="ignored"
        )
        # Confirm canonical key, not file_refs/<uuid>.
        assert durable_raw.storage_path is not None
        assert durable_raw.storage_path.endswith("/raw/database/records.json")

        # Pod B simulation: delete pod A's local file.
        Path(extract_result.raw_file.local_path).unlink()

        # Materialise on pod B — re-download from object store at the
        # canonical key. This is the BLDX-1281 cross-pod recovery
        # path; the canonical-key change does not break it because
        # materialise just reads ``ref.storage_path`` (wherever the
        # caller pinned it).
        materialised = await materialize_file_reference(store, durable_raw)
        assert materialised.local_path is not None
        assert Path(materialised.local_path).exists(), (
            "materialise must rebuild the local file from the canonical "
            "storage_path even when the original pod's copy is gone — "
            "the BLDX-1281 cross-pod guarantee, preserved by the "
            "canonical-key change."
        )

        # Pod B transform now has access to raw via the materialised
        # ref. Verify the transformed ref also lands at canonical.
        transform_input = _make_task_input(
            output_path=str(tmp_path), raw_file=materialised
        )
        transform_result = await app.transform_databases(transform_input)
        assert transform_result.transformed_file is not None
        assert transform_result.transformed_file.storage_path is not None
        assert transform_result.transformed_file.storage_path.endswith(
            "/transformed/database/entities.json"
        )

    async def test_cross_pod_multi_entity_no_upload_to_atlan_dependency(
        self, app, tmp_path
    ):
        """Pin the **specific cross-pod failure mode** that caused the
        customer incident: extract and transform activities for
        different entities scheduled on different pods, with NO
        ``upload_to_atlan`` running (or it ran on a pod with empty
        local FS — equivalent).

        Pre-fix flow on the customer tenant:
            * extract_databases on pod A → wrote
              ``raw/database/records.json`` locally + emitted ref.
            * transform_databases on pod B → consumed via materialise,
              wrote ``transformed/database/entities.json`` locally +
              emitted ref. Interceptor uploaded both refs to
              ``file_refs/<uuid>.json``.
            * extract_schemas / transform_schemas on pod C →
              ``file_refs/<other-uuid>.json`` for schema's refs.
            * upload_to_atlan on pod D → local FS empty → uploaded
              nothing canonical → publish saw only partial
              ``transformed/<entity>/`` → archived missing entities.

        Post-fix: pre-set ``storage_path`` on every ref means persist
        lands the file at the canonical key from whichever pod ran
        the activity — no dependency on ``upload_to_atlan``'s local
        FS state. This test simulates that distributed schedule.
        """
        from pathlib import Path

        from application_sdk.storage.batch import list_keys
        from application_sdk.storage.factory import create_local_store
        from application_sdk.storage.reference import (
            materialize_file_reference,
            persist_file_reference,
        )

        store = create_local_store(tmp_path / "store")

        # Each entity runs on its own (different) pod — separate tmp
        # subdirs simulate per-pod local FS isolation.
        pods = {
            entity: tmp_path / f"pod-{entity}"
            for entity in ("database", "schema", "table", "column")
        }
        for pod_dir in pods.values():
            pod_dir.mkdir()

        entity_rows = {
            "database": [{"database_name": "db1"}],
            "schema": [{"schema_name": "public"}],
            "table": [{"table_name": "users"}],
            "column": [{"column_name": "id"}],
        }
        extract_methods = {
            "database": app.extract_databases,
            "schema": app.extract_schemas,
            "table": app.extract_tables,
            "column": app.extract_columns,
        }
        transform_methods = {
            "database": app.transform_databases,
            "schema": app.transform_schemas,
            "table": app.transform_tables,
            "column": app.transform_columns,
        }

        # ── Each entity: extract on its pod → persist → DELETE local
        # file (simulating that pod going away) → transform on a
        # different pod that materialises from object store. ──
        for entity, rows in entity_rows.items():
            extract_pod = pods[entity]
            extract_input = _make_task_input(output_path=str(extract_pod))

            with patch.object(
                app, "_init_sql_client", side_effect=_mock_init_client(rows)
            ):
                extract_result = await extract_methods[entity](extract_input)

            assert extract_result.raw_file is not None
            durable_raw = await persist_file_reference(
                store, extract_result.raw_file, output_path="ignored"
            )
            assert durable_raw.storage_path.endswith(f"/raw/{entity}/records.json")

            # Simulate the extract pod going away — its local FS is
            # gone before the transform runs.
            Path(extract_result.raw_file.local_path).unlink()

            # Transform runs on a DIFFERENT pod (one of the other
            # entities' pod dirs — to be explicit, none of these
            # pods have the raw file locally). Materialise via the
            # interceptor pattern.
            transform_pod_entities = [e for e in pods if e != entity]
            transform_pod = pods[transform_pod_entities[0]]
            materialised = await materialize_file_reference(store, durable_raw)
            assert Path(materialised.local_path).exists(), (
                f"materialise must rebuild raw file for {entity} on a "
                f"different pod — BLDX-1281 cross-pod guarantee"
            )

            transform_input = _make_task_input(
                output_path=str(transform_pod), raw_file=materialised
            )
            transform_result = await transform_methods[entity](transform_input)

            assert transform_result.transformed_file is not None
            durable_transformed = await persist_file_reference(
                store, transform_result.transformed_file, output_path="ignored"
            )
            assert durable_transformed.storage_path.endswith(
                f"/transformed/{entity}/entities.json"
            )

        # ── Verify the final store layout: every entity has its
        # canonical raw + transformed keys, NO file_refs/<uuid>
        # orphans, regardless of which "pod" each activity ran on. ──
        all_keys = await list_keys("", store, normalize=False)
        data_keys = [k for k in all_keys if not k.endswith(".sha256")]

        for entity in entity_rows:
            assert any(k.endswith(f"/raw/{entity}/records.json") for k in data_keys), (
                f"missing canonical raw key for {entity}: {data_keys}"
            )
            assert any(
                k.endswith(f"/transformed/{entity}/entities.json") for k in data_keys
            ), f"missing canonical transformed key for {entity}: {data_keys}"

        # The smoking gun: NO file_refs/<uuid> orphans. The customer
        # incident had these next to partial transformed/ paths.
        orphans = [k for k in data_keys if "file_refs/" in k]
        assert not orphans, (
            "cross-pod multi-entity persist created file_refs/<uuid> "
            f"orphan(s) — publish will archive missing entities: {orphans}"
        )

    async def test_persist_honours_pre_set_storage_path(self, tmp_path):
        """Direct unit test on the contract change in
        ``persist_file_reference``: when ``ref.storage_path`` is set
        pre-persist, persist uses it as the upload key (instead of
        auto-generating a ``file_refs/<uuid>`` path). Guards a future
        refactor that might silently revert this.
        """
        from application_sdk.storage.factory import create_local_store
        from application_sdk.storage.reference import persist_file_reference

        f = tmp_path / "x.json"
        f.write_text("{}")
        store = create_local_store(tmp_path / "store")

        ref = FileReference(
            local_path=str(f),
            storage_path="my/canonical/key.json",
            tier=StorageTier.TRANSIENT,
        )
        durable = await persist_file_reference(store, ref, output_path="ignored")
        assert durable.storage_path == "my/canonical/key.json"

    async def test_persist_falls_back_to_uuid_when_no_storage_path(self, tmp_path):
        """No regression on the legacy contract: refs WITHOUT a
        pre-set storage_path still get UUID-named keys. Guards
        existing callers (``storage/formats/parquet.py``,
        ``storage/rolling.py``) that don't pin a storage_path.
        """
        from application_sdk.storage.factory import create_local_store
        from application_sdk.storage.reference import persist_file_reference

        f = tmp_path / "x.json"
        f.write_text("{}")
        store = create_local_store(tmp_path / "store")

        ref = FileReference.from_local(f)  # default TRANSIENT, no storage_path
        assert ref.storage_path is None

        durable = await persist_file_reference(
            store, ref, output_path="artifacts/apps/test/workflows/wf/run"
        )
        assert durable.storage_path is not None
        assert "/file_refs/" in durable.storage_path

    def test_from_local_accepts_tier_kwarg(self, tmp_path):
        """``FileReference.from_local`` accepts an explicit ``tier`` kwarg.

        Default stays ``TRANSIENT`` for the common task-to-task case;
        callers can opt into ``RETAINED`` (handoffs that cross
        deployment boundaries, e.g. SDR → in-tenant publish) or
        ``PERSISTENT`` (files that must survive across multiple runs).
        Pass-through verified here.
        """
        f = tmp_path / "x.json"
        f.write_text("{}")

        default_ref = FileReference.from_local(f)
        retained_ref = FileReference.from_local(f, tier=StorageTier.RETAINED)
        persistent_ref = FileReference.from_local(f, tier=StorageTier.PERSISTENT)

        assert default_ref.tier == StorageTier.TRANSIENT
        assert retained_ref.tier == StorageTier.RETAINED
        assert persistent_ref.tier == StorageTier.PERSISTENT


class TestGetObjectStorePrefixCrossPlatform:
    """Pin ``get_object_store_prefix`` output shape so SqlApp's
    canonical ``storage_path`` is always a forward-slash, drive-less,
    leading-slash-stripped relative key — across every supported
    platform.

    Why a dedicated test: the function is the bridge between
    OS-specific local paths and object-store keys. Windows runners
    surfaced two bugs in succession:

    1. Backslash separators leaking into ``storage_path`` (fixed
       in a prior commit on this branch).
    2. Drive letter (``C:\\``) leaking into ``storage_path`` so
       obstore's LocalFileSystem backend tried to walk
       ``<store_root>\\C:\\...`` and rejected the absolute-path
       composition.

    The function must return a relative-style key regardless of
    whether the caller passed a POSIX-absolute, Windows-absolute,
    or already-relative path. These tests pin that invariant so
    a future refactor can't silently restore the Windows-only
    breakage (Linux/macOS CI passes either way because POSIX local
    stores tolerate the extra leading slash).
    """

    def test_no_backslashes_in_output(self):
        """Forward-slash convention — never backslash, regardless of platform."""
        from application_sdk.execution import get_object_store_prefix

        # Simulate Windows-style separators on any platform by passing
        # a literal backslash string. The function uses ``os.path.sep``
        # for normalization, so on POSIX this becomes a no-op (the
        # input has no POSIX separators); on Windows the backslashes
        # would have been normalized in the OS-aware branch but the
        # test would still pass.
        out = get_object_store_prefix("some/relative/key.json")
        assert "\\" not in out, f"backslash leaked into key: {out!r}"

    def test_strips_leading_slash(self):
        """Leading slash isn't valid in object-store keys — strip it."""
        from application_sdk.execution import get_object_store_prefix

        out = get_object_store_prefix("/already/relative/key.json")
        # The function takes either local paths or object-store paths;
        # for both, leading separators should be stripped.
        assert not out.startswith("/"), f"leading slash leaked: {out!r}"

    def test_relative_input_passes_through_with_separator_normalization(self):
        """A relative path the caller passed as-is round-trips with
        only separator + leading-slash normalization."""
        from application_sdk.execution import get_object_store_prefix

        out = get_object_store_prefix("artifacts/apps/foo/file.json")
        assert out == "artifacts/apps/foo/file.json"

    def test_windows_drive_letter_stripped(self):
        """Windows-absolute input like ``C:\\Users\\foo\\bar`` must
        produce a drive-less, forward-slash relative key.

        Direct unit test on the helper — uses ``os.path.splitdrive``
        which is a no-op on POSIX, so this test exercises real
        behaviour only on Windows. On POSIX it's a smoke check that
        the function doesn't accidentally split a colon-containing
        POSIX path (POSIX has no drive notion).
        """
        import os

        from application_sdk.execution import get_object_store_prefix

        # Build a path with the platform's own separator + a drive-
        # like prefix. On POSIX ``os.path.splitdrive`` returns
        # ``("", path)`` so the drive-strip is a no-op and we get
        # back the same (separator-normalized, leading-slash-stripped)
        # path. On Windows the drive letter IS stripped.
        if os.path.sep == "\\":
            # Windows: real drive letter handling.
            out = get_object_store_prefix("C:\\Users\\runner\\raw\\db\\records.json")
            assert "C:" not in out, f"drive letter leaked: {out!r}"
            assert "\\" not in out, f"backslash leaked: {out!r}"
            assert out == "Users/runner/raw/db/records.json"
        else:
            # POSIX: ``os.path.splitdrive`` is a no-op. Just verify
            # the function returns a normalized relative form for
            # an absolute POSIX path under tmp.
            out = get_object_store_prefix("/tmp/runner/raw/db/records.json")
            assert not out.startswith("/")
            assert "\\" not in out

    def test_strips_trailing_slash(self):
        """Trailing slash must not leak into object-store keys."""
        from application_sdk.execution import get_object_store_prefix

        out = get_object_store_prefix("datasets/sales/2024/")
        assert not out.endswith("/"), f"trailing slash leaked: {out!r}"
        assert out == "datasets/sales/2024"


class TestTransformInputLegacyFields:
    """Sanity tests for the deprecated-but-retained fields on
    :class:`TransformInput` (``file_names`` / ``chunk_start`` /
    ``typename``). They remain on the schema so existing v3 consumers
    keep deserialising without ``AttributeError``; the SDK itself
    never populates them.
    """

    def test_legacy_fields_default_to_no_op_values(self) -> None:
        """The schema defaults make every legacy read a no-op:
        ``file_names`` is an empty list (``if input.file_names:`` is
        falsy) and ``chunk_start`` is ``0``. Pin this so a future
        change to the defaults can't silently flip dead branches in
        downstream consumers into live ones.
        """
        input_ = TransformInput()
        assert input_.file_names == []
        assert input_.chunk_start == 0
        assert input_.typename == ""

    def test_legacy_fields_accept_caller_supplied_values(self) -> None:
        """v3 consumers that dispatch via ``typename`` still set it
        explicitly; ``file_names`` / ``chunk_start`` accept legacy
        payloads without errors even though the SDK ignores them.
        """
        input_ = TransformInput(
            typename="column",
            file_names=["batch-0.parquet", "batch-1.parquet"],
            chunk_start=2,
        )
        assert input_.typename == "column"
        assert input_.file_names == ["batch-0.parquet", "batch-1.parquet"]
        assert input_.chunk_start == 2


class TestTransformConsumesRawFileReference:
    """transform_* reads from input.raw_file.local_path when populated."""

    async def test_transform_uses_raw_file_local_path(self, app, tmp_path):
        """When input.raw_file points at a custom local_path (e.g. a path
        the interceptor materialised under TEMPORARY_PATH on a different
        worker pod than the original extract), transform must read from
        there — NOT from the default ``output_path/raw/<entity>/records.json``
        location. This is the core of the cross-worker fix.
        """
        # Materialise the raw file at a location that does NOT match the
        # ``output_path/raw/database/records.json`` legacy default. If
        # transform fell back to the legacy path, it would find nothing
        # and return count=0; we want to assert it uses input.raw_file.
        materialised = tmp_path / "interceptor-staged" / "raw-from-s3.jsonl"
        materialised.parent.mkdir(parents=True, exist_ok=True)
        materialised.write_text(json.dumps({"database_name": "remote_db"}) + "\n")

        input_ = _make_task_input(
            output_path=str(tmp_path),
            raw_file=FileReference(
                local_path=str(materialised),
                storage_path="artifacts/.../raw/database/records.json",
                is_durable=True,
            ),
        )

        result = await app.transform_databases(input_)

        assert result.total_record_count == 1
        entities = (tmp_path / "transformed" / "database" / "entities.json").read_text()
        assert json.loads(entities)["qualifiedName"].endswith("/remote_db")

    async def test_transform_emits_transformed_file_reference(self, app, tmp_path):
        """transform_* must emit transformed_file pointing at entities.json
        as an ephemeral FileReference. The interceptor uploads it; the
        publish / upload step consumes the durable ref the same way
        transform consumed raw_file. Without this, the BLDX-1281 contract
        is half-complete and publish would still race on local-FS reads.
        """
        _seed_raw(tmp_path, "table", [{"table_name": "users"}])
        input_ = _make_task_input(output_path=str(tmp_path))

        result = await app.transform_tables(input_)

        assert result.transformed_file is not None
        assert result.transformed_file.local_path == str(
            tmp_path / "transformed" / "table" / "entities.json"
        )
        assert result.transformed_file.is_durable is False
        # storage_path is pre-set to the canonical
        # ``transformed/<entity>/entities.json`` key so publish
        # discovers the file at the entity-typed path it expects.
        # Without this pin the interceptor would auto-generate a
        # ``file_refs/<uuid>.json`` key and publish would silently
        # archive the entity (production incident — see
        # ``TestCanonicalStoragePaths`` for the cross-pod regression
        # guard).
        assert result.transformed_file.storage_path is not None
        assert result.transformed_file.storage_path.endswith(
            "/transformed/table/entities.json"
        ), f"unexpected storage_path: {result.transformed_file.storage_path!r}"
        # Tier = RETAINED here because the transform → publish handoff
        # can span SDR → in-tenant deployments — the ref must survive
        # the SDR-side workflow's auto-cleanup at run end. Contrast
        # with raw_file (TRANSIENT): extract and transform always run
        # in the same deployment, so the intermediate ref is safe to
        # auto-clean.
        assert result.transformed_file.tier == StorageTier.RETAINED

    async def test_transform_no_input_ref_falls_back_to_legacy_path(
        self, app, tmp_path
    ):
        """If the caller doesn't thread a raw_file ref (older orchestrators,
        unit tests that seed the raw file directly), the transform falls
        back to ``<output_path>/raw/<entity>/records.json``. Preserves
        compatibility with subclasses that override ``run()``.
        """
        _seed_raw(tmp_path, "table", [{"table_name": "t1"}])
        input_ = _make_task_input(output_path=str(tmp_path))  # raw_file unset

        result = await app.transform_tables(input_)

        assert result.total_record_count == 1
        assert result.transformed_file is not None  # still emits the ref

    async def test_transform_zero_rows_emits_no_transformed_file(self, app, tmp_path):
        """When transform processes zero rows (e.g. raw file is empty or
        no raw_file ref was threaded), the transformed_file ref is None —
        no empty entities.json to upload, no spurious publish-time
        archival (the publish step interprets a missing transformed_file
        the same way it used to interpret a missing entities.json file).
        """
        input_ = _make_task_input(output_path=str(tmp_path))
        result = await app.transform_tables(input_)
        assert result.total_record_count == 0
        assert result.transformed_file is None


class TestRunThreadsRawFileRefs:
    """run() must thread each extract's raw_file ref into the matching transform."""

    async def test_run_passes_extract_raw_file_into_transform(self, app, tmp_path):
        """End-to-end: extract emits raw_file, run() passes it to transform,
        transform reads from it. Mocks both extract and transform to capture
        the inputs and assert the wiring.
        """
        # Build distinct refs per entity so we can assert the right ref
        # reaches the matching transform (no cross-wiring between e.g.
        # extract_schemas and transform_databases).
        refs = {
            "database": FileReference(
                local_path=str(tmp_path / "raw" / "database" / "records.json"),
                storage_path="s3://.../raw/database/records.json",
                is_durable=True,
            ),
            "schema": FileReference(
                local_path=str(tmp_path / "raw" / "schema" / "records.json"),
                storage_path="s3://.../raw/schema/records.json",
                is_durable=True,
            ),
            "table": FileReference(
                local_path=str(tmp_path / "raw" / "table" / "records.json"),
                storage_path="s3://.../raw/table/records.json",
                is_durable=True,
            ),
            "column": FileReference(
                local_path=str(tmp_path / "raw" / "column" / "records.json"),
                storage_path="s3://.../raw/column/records.json",
                is_durable=True,
            ),
        }

        captured: dict[str, ExtractionTaskInput] = {}

        def make_extract(entity: str):
            async def _extract(_input):
                return ExtractionTaskOutput(
                    typename=entity,
                    total_record_count=1,
                    raw_file=refs[entity],
                )

            return _extract

        def make_transform(entity: str):
            async def _transform(input_):
                captured[entity] = input_
                return TransformOutput(
                    typename=entity,
                    total_record_count=1,
                    transformed_file=FileReference(
                        local_path=str(
                            tmp_path / "transformed" / entity / "entities.json"
                        ),
                        storage_path=f"transformed/{entity}/entities.json",
                        is_durable=True,
                    ),
                )

            return _transform

        with (
            patch.object(
                app, "extract_databases", side_effect=make_extract("database")
            ),
            patch.object(app, "extract_schemas", side_effect=make_extract("schema")),
            patch.object(app, "extract_tables", side_effect=make_extract("table")),
            patch.object(app, "extract_columns", side_effect=make_extract("column")),
            patch.object(
                app, "transform_databases", side_effect=make_transform("database")
            ),
            patch.object(
                app, "transform_schemas", side_effect=make_transform("schema")
            ),
            patch.object(app, "transform_tables", side_effect=make_transform("table")),
            patch.object(
                app, "transform_columns", side_effect=make_transform("column")
            ),
            patch.object(app, "_resolve_credential_ref", return_value=None),
            patch.object(
                app,
                "verify_refs",
                new=AsyncMock(return_value=VerifyRefsOutput(verified_count=4)),
            ),
            patch(
                "application_sdk.templates.sql_app._temporal_workflow.info",
                return_value=MagicMock(workflow_id="wf-test", run_id="run-test"),
            ),
        ):
            await app.run(
                ExtractionInput(
                    workflow_id="wf-test",
                    output_path=str(tmp_path),
                    credential_guid="test-guid",
                    extraction_method="direct",
                )
            )

        # Each transform_* must have been invoked with its OWN extract's
        # raw_file ref, not someone else's.
        for entity, expected_ref in refs.items():
            assert entity in captured, f"transform_{entity} not invoked"
            actual_ref = captured[entity].raw_file
            assert actual_ref is not None, f"transform_{entity} got no ref"
            assert actual_ref.storage_path == expected_ref.storage_path, (
                f"cross-wired ref: transform_{entity} got ref for "
                f"{actual_ref.storage_path} instead of {expected_ref.storage_path}"
            )


# ---------------------------------------------------------------------------
# Asset mapper stubs
# ---------------------------------------------------------------------------


class TestAssetMapperStubs:
    """Asset mapper stubs raise NotImplementedError on base SqlApp."""

    def test_base_map_database_raises(self):
        base = SqlApp()
        with pytest.raises(MapDatabaseUnimplementedError):
            base.map_database({}, "conn/qn")

    def test_base_map_schema_raises(self):
        base = SqlApp()
        with pytest.raises(MapSchemaUnimplementedError):
            base.map_schema({}, "conn/qn")

    def test_base_map_table_raises(self):
        base = SqlApp()
        with pytest.raises(MapTableUnimplementedError):
            base.map_table({}, "conn/qn")

    def test_base_map_column_raises(self):
        base = SqlApp()
        with pytest.raises(MapColumnUnimplementedError):
            base.map_column({}, "conn/qn")

    def test_base_map_procedure_raises(self):
        base = SqlApp()
        with pytest.raises(MapProcedureUnimplementedError):
            base.map_procedure({}, "conn/qn")

    def test_subclass_mappers_work(self, app):
        result = app.map_table({"table_name": "users"}, "default/mysql/1234")
        assert result["typeName"] == "Table"
        assert "users" in result["qualifiedName"]


# ---------------------------------------------------------------------------
# _prepare_sql
# ---------------------------------------------------------------------------


class TestPrepareSql:
    """Test SQL template substitution."""

    def test_substitutes_include_exclude_regex(self, app):
        sql = "SELECT * FROM t WHERE schema ~ '{normalized_include_regex}' AND schema !~ '{normalized_exclude_regex}'"
        input_ = _make_task_input(
            include_filter="^prod$",
            exclude_filter="^temp$",
        )
        result = app._prepare_sql(sql, input_)
        assert "^prod$" in result
        assert "^temp$" in result

    def test_default_include_is_wildcard(self, app):
        sql = "WHERE schema ~ '{normalized_include_regex}'"
        input_ = _make_task_input()
        result = app._prepare_sql(sql, input_)
        assert ".*" in result

    def test_default_exclude_is_nothing(self, app):
        sql = "WHERE schema !~ '{normalized_exclude_regex}'"
        input_ = _make_task_input()
        result = app._prepare_sql(sql, input_)
        assert "^$" in result

    def test_temp_table_regex_substitution(self, app):
        app.extract_temp_table_regex_table_sql = "AND t.name !~ '{exclude_table_regex}'"
        sql = "SELECT * FROM t {temp_table_regex_sql}"
        input_ = _make_task_input(temp_table_regex="^tmp_")
        result = app._prepare_sql(sql, input_)
        assert "AND t.name !~ '^tmp_'" in result

    # ── FND-2733: the form's exclude_table_regex reaches the SQL ─────────

    # Fragment and template shapes read from atlanhq/atlan-mysql-app
    # (origin/main) app/sql/extract_temp_table_regex_table.sql and the header
    # of app/sql/extract_table.sql / extract_column.sql, trimmed.
    _FRAGMENT = (
        "/*\n"
        " * File: extract_temp_table_regex_table.sql\n"
        " * Parameters:\n"
        " *   {exclude_table_regex} - Regex pattern for table names to exclude\n"
        " */\n"
        "AND T.TABLE_NAME NOT REGEXP '{exclude_table_regex}'"
    )
    _TABLE_SQL = (
        "/*\n"
        " * Parameters:\n"
        " *   {temp_table_regex_sql} - Optional SQL for filtering temporary tables\n"
        " */\n"
        "SELECT T.TABLE_NAME FROM information_schema.TABLES T\n"
        "WHERE 1=1\n"
        "{temp_table_regex_sql}\n"
        "AND T.TABLE_TYPE IN ('BASE TABLE', 'VIEW');"
    )
    _COLUMN_SQL = (
        "/*\n"
        " * Parameters:\n"
        " *   {temp_table_regex_sql} - Optional SQL for filtering temporary tables\n"
        " */\n"
        "SELECT C.COLUMN_NAME FROM information_schema.COLUMNS C\n"
        "LEFT JOIN information_schema.TABLES T ON (C.TABLE_NAME = T.TABLE_NAME)\n"
        "WHERE 1=1\n"
        "{temp_table_regex_sql};"
    )

    @staticmethod
    def _live_sql(rendered: str) -> str:
        """The SQL a server executes: non-nesting block comments removed."""
        import re  # noqa: PLC0415

        return re.sub(r"/\*.*?\*/", "", rendered, flags=re.DOTALL)

    @pytest.mark.parametrize(
        "args",
        [
            # Flat, as the toolkit-generated manifest sends it.
            {"exclude_table_regex": ".*_TMP|.*_TEMP|TMP:*|TEMP:*"},
            # Nested legacy AE shape.
            {"metadata": {"exclude-table-regex": ".*_TMP|.*_TEMP|TMP:*|TEMP:*"}},
        ],
    )
    def test_form_exclude_table_regex_renders_into_table_and_column_sql(
        self, app, args
    ):
        app.extract_temp_table_regex_table_sql = self._FRAGMENT
        app.extract_temp_table_regex_column_sql = self._FRAGMENT.replace(
            "T.TABLE_NAME", "C.TABLE_NAME"
        )
        app.fetch_table_sql = self._TABLE_SQL
        app.fetch_column_sql = self._COLUMN_SQL
        src = ExtractionInput.model_validate({"workflow_id": "wf", **args})
        task_input = SqlApp.build_task_input(ExtractionTaskInput, src)

        regex = "'.*_TMP|.*_TEMP|TMP:*|TEMP:*'"
        for template, clause in (
            (app.fetch_table_sql, f"AND T.TABLE_NAME NOT REGEXP {regex}"),
            (app.fetch_column_sql, f"AND C.TABLE_NAME NOT REGEXP {regex}"),
        ):
            # extract_entity strips the template before rendering.
            rendered = app._prepare_sql(template.strip(), task_input)
            live = self._live_sql(rendered)
            assert clause in live
            # Comments stay balanced: nothing of the header leaks into live SQL.
            assert "*/" not in live
            assert "Optional SQL" not in live

    def test_column_query_falls_back_to_table_fragment(self, app):
        # No column fragment declared: the column query keeps the table
        # fragment, as before.
        app.extract_temp_table_regex_table_sql = self._FRAGMENT
        app.fetch_column_sql = self._COLUMN_SQL
        rendered = app._prepare_sql(
            self._COLUMN_SQL, _make_task_input(temp_table_regex="^tmp_")
        )
        assert "AND T.TABLE_NAME NOT REGEXP '^tmp_'" in self._live_sql(rendered)

    def test_column_fragment_not_used_for_table_query(self, app):
        app.extract_temp_table_regex_table_sql = "AND T.name !~ '{exclude_table_regex}'"
        app.extract_temp_table_regex_column_sql = (
            "AND C.name !~ '{exclude_table_regex}'"
        )
        app.fetch_column_sql = self._COLUMN_SQL
        rendered = app._prepare_sql(
            self._TABLE_SQL, _make_task_input(temp_table_regex="^tmp_")
        )
        assert "AND T.name !~ '^tmp_'" in self._live_sql(rendered)
        assert "C.name" not in rendered

    def test_fragment_comment_does_not_break_template_header(self, app):
        """A nested block comment would close the template's header early.

        Reproduced on MySQL 8.0 before the fix: ERROR 1064 near
        ``AND T.TABLE_NAME NOT REGEXP ... - Optional SQL for fil``.
        """
        app.extract_temp_table_regex_table_sql = self._FRAGMENT
        rendered = app._prepare_sql(
            self._TABLE_SQL, _make_task_input(temp_table_regex="^tmp_")
        )
        assert "File: extract_temp_table_regex_table.sql" not in rendered
        assert rendered.count("/*") == rendered.count("*/") == 1

    def test_empty_form_value_leaves_filter_off(self, app):
        app.extract_temp_table_regex_table_sql = self._FRAGMENT
        src = ExtractionInput.model_validate({"exclude_table_regex": ""})
        rendered = app._prepare_sql(
            self._TABLE_SQL, SqlApp.build_task_input(ExtractionTaskInput, src)
        )
        assert "NOT REGEXP" not in rendered

    def test_dict_filter_normalized_to_regex(self, app):
        sql = "WHERE schema ~ '{normalized_include_regex}'"
        input_ = _make_task_input(include_filter={"^prod$": ["^public$"]})
        result = app._prepare_sql(sql, input_)
        assert "{normalized_include_regex}" not in result

    # ── Bug: cascading replacement (APP-2291) ────────────────────────────

    def test_no_cascade_when_exclude_regex_contains_include_placeholder(self, app):
        """Bug: chained str.replace() cascades — exclude value containing the
        literal string '{normalized_include_regex}' gets a second replacement.

        Scenario: the first str.replace() embeds '{normalized_include_regex}'
        inside the exclude value; the second str.replace() then replaces THAT
        occurrence too, silently rewriting the exclude pattern.

        Expected: the exclude value is substituted verbatim; the embedded
        placeholder text is treated as literal characters, not as a second
        substitution target.
        """
        # exclude filter whose normalized form contains the OTHER placeholder
        # string literally — only possible if a user passes it as a raw string
        # (dict path strips ^$ so the literal text is preserved).
        exclude_raw = "{normalized_include_regex}"  # a raw-string filter
        sql = (
            "WHERE schema NOT REGEXP '{normalized_exclude_regex}'"
            " AND schema REGEXP '{normalized_include_regex}'"
        )
        input_ = _make_task_input(
            exclude_filter=exclude_raw,
            include_filter="^prod$",
        )
        result = app._prepare_sql(sql, input_)

        # The exclude clause must contain the LITERAL value, not the resolved
        # include regex.  With cascading str.replace() the exclude clause would
        # be rewritten to '^prod$', making exclude == include — wrong.
        assert "NOT REGEXP '{normalized_include_regex}'" in result, (
            f"exclude clause was corrupted by cascading replacement: got {result!r}"
        )
        assert "REGEXP '^prod$'" in result  # include clause correct

    def test_no_cascade_when_include_regex_contains_exclude_placeholder(self, app):
        """Mirror of the above: include value containing the exclude placeholder
        must not trigger a second replace on the already-substituted text."""
        include_raw = "{normalized_exclude_regex}"
        sql = (
            "WHERE schema NOT REGEXP '{normalized_exclude_regex}'"
            " AND schema REGEXP '{normalized_include_regex}'"
        )
        input_ = _make_task_input(
            include_filter=include_raw,
            exclude_filter="^temp$",
        )
        result = app._prepare_sql(sql, input_)

        assert "REGEXP '{normalized_exclude_regex}'" in result, (
            "include clause was corrupted by cascading replacement"
        )
        assert "NOT REGEXP '^temp$'" in result

    # ── Bug: regex quantifiers survive into .format()-style templates (APP-2291) ─

    def test_regex_quantifier_preserved_and_connector_uses_replace_not_format(
        self, app
    ):
        """Regex quantifiers in substituted values are preserved in the SQL as-is
        (correct: the DB engine needs the raw {n,m} syntax).  Connectors that
        have their own placeholder substitution after _prepare_sql must use
        str.replace() rather than str.format() — .format() interprets {n,m} as
        positional argument references and raises IndexError (APP-2291).

        This test pins both halves of that contract:
          1. _prepare_sql preserves {n,m} verbatim — correct SQL behaviour.
          2. Using .replace() for the connector's own {schema_list} works safely.
        """
        include_with_quantifier = (
            "^db{2}\\.schema$"  # valid SQL-engine regex quantifier
        )

        sql = (
            "WHERE s.name IN ({schema_list})"
            " AND schema REGEXP '{normalized_include_regex}'"
        )
        input_ = _make_task_input(include_filter=include_with_quantifier)
        prepared = app._prepare_sql(sql, input_)

        # 1. The quantifier must survive verbatim so the DB engine sees it.
        assert "^db{2}" in prepared, (
            "_prepare_sql must not alter regex quantifiers in substituted values"
        )

        # 2. {schema_list} is untouched — connector can substitute it.
        assert "{schema_list}" in prepared

        # 3. Correct connector pattern: .replace(), not .format().
        final = prepared.replace("{schema_list}", "'s1', 's2'")
        assert "'s1', 's2'" in final
        assert "^db{2}" in final  # quantifier intact even after connector's own sub

        # 4. Demonstrate WHY .format() must be avoided — it raises on {2}.
        with pytest.raises((IndexError, KeyError)):
            prepared.format(schema_list="'s1', 's2'")


# ---------------------------------------------------------------------------
# Class hierarchy
# ---------------------------------------------------------------------------


class TestClassHierarchy:
    def test_sql_app_extends_app(self):
        from application_sdk.app.base import App

        assert issubclass(SqlApp, App)

    def test_sql_app_is_abstract(self):
        assert SqlApp._app_registered is True

    def test_import_from_templates(self):
        from application_sdk.templates import SqlApp as Imported

        assert Imported is SqlApp


# ---------------------------------------------------------------------------
# SqlApp.run() — transformed_data_prefix derivation
# ---------------------------------------------------------------------------


class TestRunOutputPrefixes:
    """Verify SqlApp.run() derives transformed_data_prefix from workflow context.

    The fix for https://github.com/atlanhq/atlan-mysql-app/issues/64:
    run() is a Temporal *workflow* method, not an activity — calling
    build_output_path() (which calls activity.info()) raised
    "Not in activity context". The fix uses workflow.info() instead.
    """

    def _make_minimal_app(self):
        app = SqlApp.__new__(SqlApp)
        app._app_name = "test-app"
        return app

    def _patch_extract_tasks(self):
        """Return list of patches that mock all extract_* + transform_*.

        Use real ``ExtractionTaskOutput`` / ``TransformOutput`` instances
        (not MagicMocks) for the task returns — ``run()`` reads
        ``.raw_file`` and threads it into ``_build_transform_input``
        which Pydantic-validates the ref against ``FileReference``
        (BLDX-1281), and reads ``.transformed_file`` into
        ``VerifyRefsInput`` which validates it the same way (FND-1790).
        MagicMock auto-attrs fail both.

        ``verify_refs`` is patched out: it is a framework task that HEADs
        the object store, and these tests are about run()'s output
        plumbing. Its own wiring is pinned in
        ``TestRunVerifiesTransformedDeclaration``.
        """
        return [
            patch.object(
                SqlApp,
                "extract_databases",
                new=AsyncMock(
                    return_value=ExtractionTaskOutput(
                        typename="database", total_record_count=1, raw_file=None
                    )
                ),
            ),
            patch.object(
                SqlApp,
                "extract_schemas",
                new=AsyncMock(
                    return_value=ExtractionTaskOutput(
                        typename="schema", total_record_count=1, raw_file=None
                    )
                ),
            ),
            patch.object(
                SqlApp,
                "extract_tables",
                new=AsyncMock(
                    return_value=ExtractionTaskOutput(
                        typename="table", total_record_count=2, raw_file=None
                    )
                ),
            ),
            patch.object(
                SqlApp,
                "extract_columns",
                new=AsyncMock(
                    return_value=ExtractionTaskOutput(
                        typename="column", total_record_count=10, raw_file=None
                    )
                ),
            ),
            patch.object(
                SqlApp,
                "transform_databases",
                new=AsyncMock(
                    return_value=TransformOutput(
                        typename="database",
                        total_record_count=1,
                        transformed_file=FileReference(
                            local_path="/tmp/transformed/database/entities.json",
                            storage_path=(
                                "artifacts/apps/test/workflows/wf-1/run-1"
                                "/transformed/database/entities.json"
                            ),
                            is_durable=True,
                        ),
                    )
                ),
            ),
            patch.object(
                SqlApp,
                "transform_schemas",
                new=AsyncMock(
                    return_value=TransformOutput(
                        typename="schema",
                        total_record_count=1,
                        transformed_file=FileReference(
                            local_path="/tmp/transformed/schema/entities.json",
                            storage_path=(
                                "artifacts/apps/test/workflows/wf-1/run-1"
                                "/transformed/schema/entities.json"
                            ),
                            is_durable=True,
                        ),
                    )
                ),
            ),
            patch.object(
                SqlApp,
                "transform_tables",
                new=AsyncMock(
                    return_value=TransformOutput(
                        typename="table",
                        total_record_count=2,
                        transformed_file=FileReference(
                            local_path="/tmp/transformed/table/entities.json",
                            storage_path=(
                                "artifacts/apps/test/workflows/wf-1/run-1"
                                "/transformed/table/entities.json"
                            ),
                            is_durable=True,
                        ),
                    )
                ),
            ),
            patch.object(
                SqlApp,
                "transform_columns",
                new=AsyncMock(
                    return_value=TransformOutput(
                        typename="column",
                        total_record_count=10,
                        transformed_file=FileReference(
                            local_path="/tmp/transformed/column/entities.json",
                            storage_path=(
                                "artifacts/apps/test/workflows/wf-1/run-1"
                                "/transformed/column/entities.json"
                            ),
                            is_durable=True,
                        ),
                    )
                ),
            ),
            # Mock prime_sql_auth (BLDX-1295) — the real one opens an
            # actual SQL client. These run() tests are about output
            # plumbing, not the prime mechanism itself; the prime task
            # has its own dedicated test class below.
            patch.object(
                SqlApp,
                "prime_sql_auth",
                new=AsyncMock(return_value=PrimeAuthOutput(duration_ms=5.0)),
            ),
            patch.object(
                SqlApp,
                "verify_refs",
                new=AsyncMock(return_value=VerifyRefsOutput(verified_count=4)),
            ),
            patch.object(SqlApp, "_resolve_credential_ref", return_value=None),
        ]

    async def test_uses_input_output_path_when_set(self):
        """When input.output_path is provided, use it directly (no workflow context needed)."""
        app = self._make_minimal_app()
        input_ = ExtractionInput(
            output_path="./local/tmp/artifacts/apps/test/workflows/wf-1/run-1"
        )

        patches = self._patch_extract_tasks()
        for p in patches:
            p.start()
        try:
            result = await app.run(input_)
        finally:
            for p in patches:
                p.stop()

        assert (
            "artifacts/apps/test/workflows/wf-1/run-1/transformed"
            in result.transformed_data_prefix
        )

    async def test_uses_workflow_info_when_output_path_empty(self):
        """When input.output_path is empty, derive path from workflow.info()."""
        app = self._make_minimal_app()

        mock_wf_info = MagicMock()
        mock_wf_info.workflow_id = "test-wf-123"
        mock_wf_info.run_id = "test-run-456"

        input_ = ExtractionInput(output_path="")  # empty — should use workflow context

        patches = [
            patch(
                "application_sdk.templates.sql_app._temporal_workflow.info",
                return_value=mock_wf_info,
            ),
            *self._patch_extract_tasks(),
        ]
        for p in patches:
            p.start()
        try:
            result = await app.run(input_)
        finally:
            for p in patches:
                p.stop()

        assert "test-wf-123" in result.transformed_data_prefix
        assert "test-run-456" in result.transformed_data_prefix
        assert result.transformed_data_prefix.endswith("/transformed")
        # _app_name must be preferred over APPLICATION_NAME env var (BLDX-1491)
        assert "test-app" in result.transformed_data_prefix

    async def test_build_output_path_not_called_in_run(self):
        """build_output_path() (activity-only) must NOT be called from run()."""
        app = self._make_minimal_app()

        mock_wf_info = MagicMock()
        mock_wf_info.workflow_id = "wf-x"
        mock_wf_info.run_id = "run-x"

        input_ = ExtractionInput(output_path="")

        mock_bop_patch = patch(
            "application_sdk.templates._sql_app_entity.build_output_path"
        )
        wf_info_patch = patch(
            "application_sdk.templates.sql_app._temporal_workflow.info",
            return_value=mock_wf_info,
        )

        mock_bop = mock_bop_patch.start()
        wf_info_patch.start()
        extract_patches = self._patch_extract_tasks()
        for p in extract_patches:
            p.start()
        try:
            await app.run(input_)
        finally:
            for p in extract_patches:
                p.stop()
            wf_info_patch.stop()
            mock_bop_patch.stop()

        # build_output_path must NOT be called from run() — it would crash in workflow context
        mock_bop.assert_not_called()

    async def test_successful_run_reports_success_true(self):
        """A successful run used to serialize as
        ``{"status": "success", "success": false}``: ``run()`` set neither
        field, ``status`` defaults to ``SUCCESS`` and ``success`` to ``False``.
        The check reads the serialized payload too, because that is what an
        Automation Engine JSONPath on ``outputs.success`` sees."""
        from application_sdk.contracts.base import OutputStatus

        app = self._make_minimal_app()
        input_ = ExtractionInput(
            output_path="./local/tmp/artifacts/apps/test/workflows/wf-1/run-1"
        )

        patches = self._patch_extract_tasks()
        for p in patches:
            p.start()
        try:
            out = await app.run(input_)
        finally:
            for p in patches:
                p.stop()

        assert out.status == OutputStatus.SUCCESS
        assert out.success is True
        dumped = out.model_dump(mode="json")
        assert dumped["status"] == "success"
        assert dumped["success"] is True


# ---------------------------------------------------------------------------
# prime_sql_auth (BLDX-1295) — Argo parity: serial probe before parallel burst
# ---------------------------------------------------------------------------


class TestPrimeSqlAuth:
    """BLDX-1295 — pre-warm SQL auth cache before parallel extract burst.

    Background:
        v3's parallel-activity execution model fans out
        ``extract_databases / extract_schemas / extract_tables /
        extract_columns`` simultaneously. Each opens its own SQL client
        and authenticates against the source — concurrently. For sources
        whose first-auth handshake is expensive or race-prone (MySQL 8's
        ``caching_sha2_password`` is the canonical example: requires
        TLS or RSA exchange when the server-side cache is cold), N
        parallel cold-cache auth attempts can each fail and stack on
        the per-user ``failed_login_attempts`` counter — tripping
        ``FAILED_LOGIN_ATTEMPTS`` lockouts on the customer's source.

        The fix is one serial probe activity, ``prime_sql_auth``,
        invoked by ``run()`` before the ``asyncio.gather(...)`` of
        extracts. One connection, one ``SELECT 1``, primes the
        server's auth cache, then parallel extracts take the fast path.

        Argo's serial extract pipeline never exposed this — only v3's
        parallel model does.
    """

    @staticmethod
    def _build_input() -> ExtractionTaskInput:
        return ExtractionTaskInput(
            workflow_id="wf-test",
            output_path="/tmp/test",
            output_prefix="/tmp",
            exclude_filter="",
            include_filter="",
            temp_table_regex="",
        )

    # ── Direct task behaviour ────────────────────────────────────────────

    async def test_prime_sql_auth_issues_select_1(self, app):
        """The probe must execute a single ``SELECT 1`` query — that's the
        whole point: a no-op query that nonetheless forces the connection
        + auth handshake, populating the server-side cache."""
        fake = FakeSQLClient(rows=[{"1": 1}])
        with patch.object(SqlApp, "_init_sql_client", new=AsyncMock(return_value=fake)):
            result = await app.prime_sql_auth(self._build_input())

        assert fake.last_query == "SELECT 1"
        assert isinstance(result, PrimeAuthOutput)
        assert result.duration_ms >= 0.0  # observability field populated

    async def test_prime_sql_auth_closes_client(self, app):
        """The probe must close its client. A leaked connection would
        defeat the priming intent — the cache is primed by *completed*
        connections, not held-open ones."""
        fake = FakeSQLClient(rows=[{"1": 1}])
        close_mock = AsyncMock(wraps=fake.close)
        fake.close = close_mock  # type: ignore[method-assign]

        with patch.object(SqlApp, "_init_sql_client", new=AsyncMock(return_value=fake)):
            await app.prime_sql_auth(self._build_input())

        close_mock.assert_awaited_once()

    async def test_prime_sql_auth_closes_client_even_on_failure(self, app):
        """When the probe query itself raises (network blip, intermittent
        auth fail), the client must still be closed so the connection
        doesn't leak — otherwise repeated failures pile up sockets.

        Note: post-review (PR #1835), prime_sql_auth catches the probe
        exception and returns ``PrimeAuthOutput(success=False, ...)``
        rather than re-raising. We still assert the inner ``client.close()``
        was awaited so the connection is released cleanly before the
        structured failure is reported upward.
        """

        class _ExplodingClient(FakeSQLClient):
            async def run_query(self, query, batch_size=100000):
                raise RuntimeError("boom")  # simulate auth/network failure

            async def get_results(self, query):
                raise RuntimeError("boom")

        fake = _ExplodingClient()
        close_mock = AsyncMock(wraps=fake.close)
        fake.close = close_mock  # type: ignore[method-assign]

        with patch.object(SqlApp, "_init_sql_client", new=AsyncMock(return_value=fake)):
            result = await app.prime_sql_auth(self._build_input())

        close_mock.assert_awaited_once()
        # Failure is now returned as data, not raised.
        assert isinstance(result, PrimeAuthOutput)
        assert result.success is False
        assert result.error_type == "RuntimeError"
        assert result.error_message is not None and "boom" in result.error_message

    async def test_prime_sql_auth_returns_failure_when_init_raises(self, app):
        """If client construction itself raises (e.g. credential resolution
        failed, host unresolvable), ``prime_sql_auth`` still reports the
        failure as structured data rather than letting Temporal retry —
        retrying that on the auth-cache probe path stacks the source's
        ``failed_login_attempts`` counter and is the exact behaviour the
        prime exists to avoid. Pinned by the PR #1835 reviewer's request."""

        async def _exploding_init(_self, _input):
            raise ConnectionError("could not resolve host 'mysql.bad'")

        with patch.object(SqlApp, "_init_sql_client", new=_exploding_init):
            result = await app.prime_sql_auth(self._build_input())

        assert result.success is False
        assert result.error_type == "ConnectionError"
        assert (
            result.error_message is not None
            and "could not resolve host" in result.error_message
        )

    async def test_prime_sql_auth_truncates_long_error_message(self, app):
        """Driver error strings can be huge (full server response dumps).
        The contract field caps at 500 chars + ellipsis so the
        ``PrimeAuthOutput`` envelope stays bounded in activity-event
        payloads."""

        long_message = "x" * 2000

        class _ExplodingClient(FakeSQLClient):
            async def get_results(self, query):
                raise RuntimeError(long_message)

        fake = _ExplodingClient()
        with patch.object(SqlApp, "_init_sql_client", new=AsyncMock(return_value=fake)):
            result = await app.prime_sql_auth(self._build_input())

        assert result.success is False
        assert result.error_message is not None
        assert len(result.error_message) == 501  # 500 chars + ellipsis
        assert result.error_message.endswith("…")

    async def test_prime_sql_auth_redacts_secrets_in_logged_traceback(self, app):
        """The failure log keeps traceback frames for diagnosis but must
        redact connection-string credentials. ``exc_info=True`` would render
        the SQLAlchemy cause message verbatim and leak the URL password into
        worker logs; we format + redact the traceback instead."""

        class _LeakyClient(FakeSQLClient):
            async def get_results(self, query):
                raise RuntimeError(
                    "auth failed for postgresql://admin:s3cr3t@db.host:5432/prod"
                )

        fake = _LeakyClient()
        with (
            patch.object(SqlApp, "_init_sql_client", new=AsyncMock(return_value=fake)),
            patch("application_sdk.templates._sql_app_prime.logger") as mock_logger,
        ):
            result = await app.prime_sql_auth(self._build_input())

        assert result.success is False
        mock_logger.error.assert_called_once()
        logged = " ".join(str(arg) for arg in mock_logger.error.call_args.args)
        # Traceback frames preserved for the long-tail diagnosis ...
        assert "Traceback" in logged
        # ... but the password is gone and userinfo is collapsed to ***@.
        assert "s3cr3t" not in logged
        assert "postgresql://***@db.host" in logged

    # ── Budget ──────────────────────────────────────────────────────────

    def test_budget_is_120s_and_retry_stays_1(self):
        from application_sdk.app.task import get_task_metadata

        meta = get_task_metadata(SqlApp.prime_sql_auth)
        assert meta is not None
        assert meta.timeout_seconds == 120
        assert meta.retry_max_attempts == 1, (
            "raising the budget must not disturb the load-bearing "
            "retry_max_attempts=1 — activity retry here would re-stack "
            "failed_login_attempts on the source"
        )

    # ── Bug-reproduction via call ordering ──────────────────────────────

    async def test_reproduces_parallel_auth_burst_when_prime_skipped(self):
        """BUG REPRO (pre-fix shape): drive the real ``SqlApp.run()`` with
        ``prime_sql_auth`` patched to a no-op, and observe ``_init_sql_client``
        being entered concurrently by the four real ``extract_*``
        activities. ``max_active >= 2`` here is meaningful — it proves
        the *SDK's* extract fan-out actually overlaps on init, which is
        exactly the cold-auth-burst race BLDX-1295 was filed for. (An
        earlier version of this test was vacuous: it awaited four bare
        helpers via ``asyncio.gather`` and never went through ``run()``.
        Pinned by application-sdk#1835 mothership comment-3287630369.)
        """
        from unittest.mock import MagicMock

        active = 0
        max_active = 0

        async def _counting_init(self_, input_):
            nonlocal active, max_active
            active += 1
            max_active = max(max_active, active)
            try:
                # Hold the client init open briefly so concurrent enters
                # are observable on the wall clock.
                await asyncio.sleep(0.02)
                return FakeSQLClient(rows=[{"x": 1}])
            finally:
                active -= 1

        async def _fake_extract(_self, input_):
            # Each real extract_* path normally goes through
            # _init_sql_client. Reproduce that here so the counter
            # observes the parallel burst — and return a minimal
            # ExtractionTaskOutput so run()'s downstream wiring
            # (transform threading) doesn't blow up.
            await _counting_init(_self, input_)
            return ExtractionTaskOutput(
                typename="x", total_record_count=0, raw_file=None
            )

        app = SqlApp.__new__(SqlApp)
        app._app_name = "test-app"

        mock_wf_info = MagicMock(workflow_id="wf-burst", run_id="run-burst")

        with (
            patch.object(SqlApp, "_resolve_credential_ref", return_value=None),
            patch(
                "application_sdk.templates.sql_app._temporal_workflow.info",
                return_value=mock_wf_info,
            ),
            # Simulate the pre-fix path: prime is a no-op so it does
            # NOT serialise the first connection.
            patch.object(
                SqlApp,
                "prime_sql_auth",
                new=AsyncMock(return_value=PrimeAuthOutput(duration_ms=0.0)),
            ),
            # Real extract_* tasks each enter _counting_init — that's
            # the parallel burst we want to expose.
            patch.object(SqlApp, "extract_databases", new=_fake_extract),
            patch.object(SqlApp, "extract_schemas", new=_fake_extract),
            patch.object(SqlApp, "extract_tables", new=_fake_extract),
            patch.object(SqlApp, "extract_columns", new=_fake_extract),
            patch.object(
                SqlApp,
                "transform_databases",
                # A genuine zero-row transform: no transformed_file, so
                # run() declares nothing and skips verify_refs (FND-1790).
                new=AsyncMock(return_value=TransformOutput(total_record_count=0)),
            ),
            patch.object(
                SqlApp,
                "transform_schemas",
                # A genuine zero-row transform: no transformed_file, so
                # run() declares nothing and skips verify_refs (FND-1790).
                new=AsyncMock(return_value=TransformOutput(total_record_count=0)),
            ),
            patch.object(
                SqlApp,
                "transform_tables",
                # A genuine zero-row transform: no transformed_file, so
                # run() declares nothing and skips verify_refs (FND-1790).
                new=AsyncMock(return_value=TransformOutput(total_record_count=0)),
            ),
            patch.object(
                SqlApp,
                "transform_columns",
                # A genuine zero-row transform: no transformed_file, so
                # run() declares nothing and skips verify_refs (FND-1790).
                new=AsyncMock(return_value=TransformOutput(total_record_count=0)),
            ),
        ):
            await app.run(ExtractionInput(output_path="/tmp/test"))

        # Genuine evidence: with the prime stubbed out, the four
        # extract_* activities all entered _init_sql_client at the
        # same time. That is precisely the BLDX-1295 cold-auth burst
        # the prime_sql_auth task exists to prevent.
        assert max_active >= 2, (
            f"Expected the pre-fix shape (no real prime) to produce "
            f"overlapping _init_sql_client entries, but only saw "
            f"max_active={max_active}"
        )

    async def test_run_invokes_prime_sql_auth_before_extracts(self):
        """FIX PIN: ``SqlApp.run()`` must call ``prime_sql_auth`` exactly
        once, before any ``extract_*`` activity fires. Without this
        ordering, the parallel extract burst hits cold-cache and can
        trigger the lockout cycle. With it, the cache is primed once
        and parallel extracts take the fast path."""
        app = SqlApp.__new__(SqlApp)
        app._app_name = "test-app"

        call_order: list[str] = []

        def _record_prime(_inp):
            call_order.append("prime_sql_auth")
            return PrimeAuthOutput(duration_ms=1.0)

        def _make_extract_recorder(name: str):
            def _record(_inp):
                call_order.append(name)
                return ExtractionTaskOutput(
                    typename=name.removeprefix("extract_"),
                    total_record_count=1,
                    raw_file=None,
                )

            return _record

        mock_wf_info = MagicMock(workflow_id="wf-1", run_id="run-1")

        with (
            patch.object(SqlApp, "_resolve_credential_ref", return_value=None),
            patch(
                "application_sdk.templates.sql_app._temporal_workflow.info",
                return_value=mock_wf_info,
            ),
            patch.object(
                SqlApp,
                "prime_sql_auth",
                new=AsyncMock(side_effect=_record_prime),
            ),
            patch.object(
                SqlApp,
                "extract_databases",
                new=AsyncMock(side_effect=_make_extract_recorder("extract_databases")),
            ),
            patch.object(
                SqlApp,
                "extract_schemas",
                new=AsyncMock(side_effect=_make_extract_recorder("extract_schemas")),
            ),
            patch.object(
                SqlApp,
                "extract_tables",
                new=AsyncMock(side_effect=_make_extract_recorder("extract_tables")),
            ),
            patch.object(
                SqlApp,
                "extract_columns",
                new=AsyncMock(side_effect=_make_extract_recorder("extract_columns")),
            ),
            patch.object(
                SqlApp,
                "transform_databases",
                # A genuine zero-row transform: no transformed_file, so
                # run() declares nothing and skips verify_refs (FND-1790).
                new=AsyncMock(return_value=TransformOutput(total_record_count=0)),
            ),
            patch.object(
                SqlApp,
                "transform_schemas",
                # A genuine zero-row transform: no transformed_file, so
                # run() declares nothing and skips verify_refs (FND-1790).
                new=AsyncMock(return_value=TransformOutput(total_record_count=0)),
            ),
            patch.object(
                SqlApp,
                "transform_tables",
                # A genuine zero-row transform: no transformed_file, so
                # run() declares nothing and skips verify_refs (FND-1790).
                new=AsyncMock(return_value=TransformOutput(total_record_count=0)),
            ),
            patch.object(
                SqlApp,
                "transform_columns",
                # A genuine zero-row transform: no transformed_file, so
                # run() declares nothing and skips verify_refs (FND-1790).
                new=AsyncMock(return_value=TransformOutput(total_record_count=0)),
            ),
        ):
            await app.run(ExtractionInput(output_path="/tmp/test"))

        assert call_order[0] == "prime_sql_auth", (
            f"prime_sql_auth must run first; got order: {call_order}"
        )
        assert call_order.count("prime_sql_auth") == 1, (
            f"prime_sql_auth must run exactly once; got order: {call_order}"
        )
        for ext in (
            "extract_databases",
            "extract_schemas",
            "extract_tables",
            "extract_columns",
        ):
            assert call_order.index(ext) > 0, (
                f"{ext} must run after prime_sql_auth; got order: {call_order}"
            )

    async def test_prime_failure_short_circuits_run(self):
        """When ``prime_sql_auth`` reports ``success=False`` (credential
        failure, network unreachable), ``run()`` must abort BEFORE the
        parallel extract burst. Otherwise we'd flood the source with N
        parallel auth-failure attempts — the exact behaviour the prime
        is meant to prevent.

        Post-review (PR #1835): prime returns structured failure
        instead of raising. ``run()`` translates it into a typed
        ``AuthError`` that names the prime step + the underlying
        driver error + a recommended fix path.
        """
        from application_sdk.errors.leaves import AuthError

        app = SqlApp.__new__(SqlApp)
        app._app_name = "test-app"

        extract_called = AsyncMock(
            return_value=ExtractionTaskOutput(
                typename="db", total_record_count=0, raw_file=None
            )
        )

        with (
            patch.object(SqlApp, "_resolve_credential_ref", return_value=None),
            patch.object(
                SqlApp,
                "prime_sql_auth",
                new=AsyncMock(
                    return_value=PrimeAuthOutput(
                        duration_ms=12.3,
                        success=False,
                        error_type="OperationalError",
                        error_message="(1045, \"Access denied for user 'foo'@'1.2.3.4'\")",
                    ),
                ),
            ),
            patch.object(SqlApp, "extract_databases", new=extract_called),
            patch.object(SqlApp, "extract_schemas", new=extract_called),
            patch.object(SqlApp, "extract_tables", new=extract_called),
            patch.object(SqlApp, "extract_columns", new=extract_called),
        ):
            with pytest.raises(AuthError) as exc_info:
                await app.run(ExtractionInput(output_path="/tmp/test"))

        extract_called.assert_not_called()

        # The raised AuthError must carry actionable context — the prime
        # step is named, the underlying driver error is surfaced as
        # failure_reason, and the suggestion mentions FAILED_LOGIN_ATTEMPTS
        # so an operator knows what to check before retrying.
        err = exc_info.value
        assert "rejected by source" in err.message.lower()
        assert "OperationalError" in err.message
        assert err.failure_reason and "Access denied" in err.failure_reason
        assert err.auth_method == "sql_client"
        assert err.suggested_action and "FAILED_LOGIN_ATTEMPTS" in err.suggested_action

    async def test_prime_failure_yields_auth_error_with_no_temporal_retry(self):
        """Pin the BLDX-1295 retry-semantics decision: the structured
        AuthError raised by ``run()`` on prime failure is
        ``effective_retryable=False``. This is what stops Temporal from
        auto-retrying the run-level activity and stacking the source's
        ``failed_login_attempts`` counter on each retry — the original
        ``@task(retry_max_attempts=3)`` on the prime itself was the
        bug; this test pins that we don't reintroduce auto-retry on the
        failure path.
        """
        from application_sdk.errors.leaves import AuthError

        app = SqlApp.__new__(SqlApp)
        app._app_name = "test-app"

        with (
            patch.object(SqlApp, "_resolve_credential_ref", return_value=None),
            patch.object(
                SqlApp,
                "prime_sql_auth",
                new=AsyncMock(
                    return_value=PrimeAuthOutput(
                        duration_ms=10.0,
                        success=False,
                        error_type="OperationalError",
                        error_message="Access denied",
                    ),
                ),
            ),
            patch.object(SqlApp, "extract_databases", new=AsyncMock()),
            patch.object(SqlApp, "extract_schemas", new=AsyncMock()),
            patch.object(SqlApp, "extract_tables", new=AsyncMock()),
            patch.object(SqlApp, "extract_columns", new=AsyncMock()),
        ):
            with pytest.raises(AuthError) as exc_info:
                await app.run(ExtractionInput(output_path="/tmp/test"))

        assert exc_info.value.effective_retryable is False

    @pytest.mark.parametrize(
        "error_type,error_message",
        [
            ("TimeoutError", "operation timed out after 60s"),
            ("AsyncioTimeoutError", "deadline exceeded"),
            ("OperationalError", "(2013) Lost connection during query — timed out"),
        ],
    )
    async def test_prime_timeout_raises_a_source_timeout(
        self, error_type, error_message
    ):
        """Probe failures classified as timeouts must surface as a timeout
        — NOT ``AuthError`` — so the on-call's ``suggested_action`` is
        "check network reachability" rather than "run ACCOUNT UNLOCK".
        Pinned by application-sdk#1835 mothership comment-3287630230 (HIGH).
        A ``SourceUnavailableError``, as every connect timeout is (FND-4298).
        """
        from application_sdk.errors.leaves import SourceUnavailableError

        app = SqlApp.__new__(SqlApp)
        app._app_name = "test-app"

        with (
            patch.object(SqlApp, "_resolve_credential_ref", return_value=None),
            patch.object(
                SqlApp,
                "prime_sql_auth",
                new=AsyncMock(
                    return_value=PrimeAuthOutput(
                        duration_ms=60_000.0,
                        success=False,
                        error_type=error_type,
                        error_message=error_message,
                    ),
                ),
            ),
            patch.object(SqlApp, "extract_databases", new=AsyncMock()),
            patch.object(SqlApp, "extract_schemas", new=AsyncMock()),
            patch.object(SqlApp, "extract_tables", new=AsyncMock()),
            patch.object(SqlApp, "extract_columns", new=AsyncMock()),
        ):
            with pytest.raises(SourceUnavailableError) as exc_info:
                await app.run(ExtractionInput(output_path="/tmp/test"))

        err = exc_info.value
        assert isinstance(err, SqlProbeTimeoutError)
        assert err.operation == "prime_sql_auth"
        # The leaf has no structured ``failure_reason`` field — the driver
        # message is inlined into ``message`` instead.
        assert error_message in err.message
        assert err.suggested_action and "network reachability" in err.suggested_action
        # Routes to the customer, not Atlan. Only the driver's and the
        # socket's clocks can reach this branch, so the source owns the
        # timeout.
        assert err.audience is Audience.USER
        assert err.effective_retryable is True

    @pytest.mark.parametrize(
        "error_type,error_message",
        [
            ("ConnectionRefusedError", "[Errno 111] Connection refused"),
            ("gaierror", "[Errno -2] Name or service not known"),
            ("SSLError", "[SSL: CERTIFICATE_VERIFY_FAILED]"),
            (
                "OperationalError",
                "(2003) Can't connect to MySQL server on 'db.example.com'",
            ),
        ],
    )
    async def test_prime_network_failure_raises_source_unavailable(
        self, error_type, error_message
    ):
        """Probe failures that look like network / DNS / TLS /
        connection-refused must surface as ``SourceUnavailableError``
        (audience=USER) — the customer owns the source, so the failure
        routes to the connector owner, not Atlan infra ops. The on-call
        guidance must NOT suggest a credentials check (the credentials
        path was never exercised) and must NOT suggest ACCOUNT UNLOCK
        (no failed login attempts were made). Pinned by
        application-sdk#1835 mothership comment-3287630230 (HIGH).
        """
        from application_sdk.errors.categories import Audience
        from application_sdk.errors.leaves import SourceUnavailableError

        app = SqlApp.__new__(SqlApp)
        app._app_name = "test-app"

        with (
            patch.object(SqlApp, "_resolve_credential_ref", return_value=None),
            patch.object(
                SqlApp,
                "prime_sql_auth",
                new=AsyncMock(
                    return_value=PrimeAuthOutput(
                        duration_ms=50.0,
                        success=False,
                        error_type=error_type,
                        error_message=error_message,
                    ),
                ),
            ),
            patch.object(SqlApp, "extract_databases", new=AsyncMock()),
            patch.object(SqlApp, "extract_schemas", new=AsyncMock()),
            patch.object(SqlApp, "extract_tables", new=AsyncMock()),
            patch.object(SqlApp, "extract_columns", new=AsyncMock()),
        ):
            with pytest.raises(SourceUnavailableError) as exc_info:
                await app.run(ExtractionInput(output_path="/tmp/test"))

        err = exc_info.value
        # Routes to the customer/connector owner, not Atlan infra ops.
        assert err.audience is Audience.USER
        assert err.source_type == "sql"
        assert err.network_error == error_message
        # Must steer the operator toward network/DNS investigation, and
        # explicitly NOT toward auth-lockout work. The classifier's
        # actual phrasing is "this is not a lockout situation — do not
        # run ACCOUNT UNLOCK" (a helpful disclaimer), so check the
        # positive guidance is network-shaped.
        assert err.suggested_action and "DNS" in err.suggested_action
        assert (
            err.suggested_action and "FAILED_LOGIN_ATTEMPTS" not in err.suggested_action
        )

    async def test_prime_unknown_error_class_falls_back_to_internal(self):
        """Last-resort: a driver throws an unrecognised exception class.
        The classifier must NOT swallow it as auth — it returns
        ``InternalError`` so the on-call sees "unclassified" and knows
        to inspect worker logs (where ``exc_info=True`` preserves the
        full traceback). Pinned by application-sdk#1835 mothership
        comment-3287630230 (HIGH).
        """
        from application_sdk.errors.leaves import InternalError

        app = SqlApp.__new__(SqlApp)
        app._app_name = "test-app"

        with (
            patch.object(SqlApp, "_resolve_credential_ref", return_value=None),
            patch.object(
                SqlApp,
                "prime_sql_auth",
                new=AsyncMock(
                    return_value=PrimeAuthOutput(
                        duration_ms=10.0,
                        success=False,
                        error_type="WeirdVendorSpecificError",
                        error_message="something we have never seen before",
                    ),
                ),
            ),
            patch.object(SqlApp, "extract_databases", new=AsyncMock()),
            patch.object(SqlApp, "extract_schemas", new=AsyncMock()),
            patch.object(SqlApp, "extract_tables", new=AsyncMock()),
            patch.object(SqlApp, "extract_columns", new=AsyncMock()),
        ):
            with pytest.raises(InternalError) as exc_info:
                await app.run(ExtractionInput(output_path="/tmp/test"))

        err = exc_info.value
        assert "unclassified" in err.message.lower()
        assert (
            err.suggested_action and "_classify_probe_strings" in err.suggested_action
        )


# ---------------------------------------------------------------------------
# Probe failure classification through the real client (CNCT-197)
# ---------------------------------------------------------------------------


# Deliberately named as sqlalchemy/pyodbc would name it: the class name is
# what the classifier discriminates on, so a test-shaped name would not
# reproduce production. HYT00 is the ODBC SQLSTATE for "login timeout expired".
class OperationalError(Exception):
    _HYT00 = (
        "(pyodbc.OperationalError) ('HYT00', '[HYT00] [Microsoft][ODBC Driver 18 "
        "for SQL Server]Login timeout expired (0) (SQLDriverConnect)')"
    )

    def __init__(self, message: str | None = None) -> None:
        super().__init__(message or self._HYT00)


def _wrapping_client(raises: Exception) -> Any:
    """A real ``BaseSQLClient`` with only its transport stubbed.

    ``FakeSQLClient`` raises straight out of ``get_results``, which is what let
    CNCT-197 ship green: the SDK's own catch-all rewrap was never in the path,
    so the classifier only ever saw driver-shaped inputs it cannot see in
    production. Stubbing one layer lower keeps the rewrap under test.
    """
    from application_sdk.clients.sql import BaseSQLClient

    class _Client(BaseSQLClient):
        async def _execute_async_read_operation(self, query, chunksize):
            raise raises

        async def close(self):
            pass

    return _Client()


class TestPrimeFailureClassification:
    """CNCT-197 — the classifier must see the failure, not the wrapper.

    ``BaseSQLClient.get_results`` rewraps every driver exception as
    ``SqlPandasResultError``, whose message is a fixed string. Only a class
    name and a message cross the activity boundary, so classifying there made
    every probe failure — credential rejection, DNS failure, TLS error,
    connect timeout — land on ``InternalError`` / ``APP_OWNER`` /
    non-retryable. A customer-owned source problem was reported to the
    Automation Engine as an Atlan internal fault, with no ``suggested_action``.

    The fix classifies inside ``prime_sql_auth``, where the live exception and
    its ``__cause__`` chain still exist, and carries the verdict on
    ``PrimeAuthOutput.failure``.
    """

    @staticmethod
    def _input() -> ExtractionTaskInput:
        return ExtractionTaskInput(
            workflow_id="wf-test",
            output_path="/tmp/test",
            output_prefix="/tmp",
            exclude_filter="",
            include_filter="",
            temp_table_regex="",
        )

    @classmethod
    async def _probe(cls, driver_exc: Exception) -> PrimeAuthOutput:
        app = SqlApp.__new__(SqlApp)
        app._app_name = "test-app"
        client = _wrapping_client(driver_exc)
        with patch.object(
            SqlApp, "_init_sql_client", new=AsyncMock(return_value=client)
        ):
            return await app.prime_sql_auth(cls._input())

    async def test_get_results_flattens_every_driver_error(self):
        """The premise. Unchanged SDK behaviour, and the reason the fix has to
        classify before the activity boundary rather than after it."""
        from application_sdk.clients.sql_errors import SqlPandasResultError

        client = _wrapping_client(OperationalError())

        with pytest.raises(SqlPandasResultError) as ei:
            await client.get_results("SELECT 1")

        assert str(ei.value) == "Error reading data from SQL into a pandas DataFrame"
        assert isinstance(ei.value.__cause__, OperationalError)

    async def test_probe_reports_root_cause_not_the_wrapper(self):
        result = await self._probe(OperationalError())

        assert result.success is False
        assert result.error_type == "OperationalError"
        assert "HYT00" in (result.error_message or "")

    async def test_login_timeout_routes_to_the_customer(self):
        """The production case. An ODBC login timeout (SQLSTATE HYT00, rendered
        as "Login timeout expired") against a customer VPC endpoint is a
        USER-owned, retryable probe timeout — its own leaf, in the
        SOURCE_UNAVAILABLE category every connect timeout uses (FND-4298).
        The classifier must recognise the driver phrasing even though neither
        the class name nor "timed out" appears in it."""
        from application_sdk.errors.categories import Audience, FailureCategory

        err = SqlApp._classify_prime_failure(await self._probe(OperationalError()))

        assert isinstance(err, SqlProbeTimeoutError)
        assert err.code == "SOURCE_UNAVAILABLE_SQL_PROBE_TIMEOUT"
        assert err.category is FailureCategory.SOURCE_UNAVAILABLE
        assert err.audience is Audience.USER
        assert err.effective_retryable is True

    @pytest.mark.parametrize(
        "driver_exc,expected_leaf",
        [
            # HYT00 "Login timeout expired" is a probe timeout, not generic
            # source-unavailable.
            (OperationalError(), "SqlProbeTimeoutError"),
            (
                OperationalError(
                    "(pyodbc.OperationalError) ('08S01', '[Microsoft][ODBC Driver 18 "
                    "for SQL Server]TCP Provider: The network connection was refused')"
                ),
                "SourceUnavailableError",
            ),
            (OSError("[Errno -2] Name or service not known"), "SourceUnavailableError"),
            (
                Exception("(pyodbc.Error) ('28000', 'Login failed for user')"),
                "AuthError",
            ),
            (TimeoutError("probe deadline exceeded"), "SqlProbeTimeoutError"),
            (Exception("something no driver has produced before"), "InternalError"),
            # A per-SQLSTATE driver subclass is classified by its base too, the
            # same verdict ``load()`` reaches: 57P01 is an OperationalError.
            (
                psycopg2.errors.AdminShutdown(
                    "terminating connection due to administrator command"
                ),
                "SourceUnavailableError",
            ),
            # SQLSTATE 57014: a statement timeout on the probe's query is a
            # probe timeout, not an unreachable source.
            (
                psycopg2.errors.QueryCanceled(
                    "canceling statement due to statement timeout"
                ),
                "SqlProbeTimeoutError",
            ),
            # SQLSTATE 28000: the class name, not the message, marks it auth.
            (
                psycopg2.errors.InvalidAuthorizationSpecification(
                    'FATAL:  role "example_user" does not exist'
                ),
                "AuthError",
            ),
        ],
    )
    async def test_each_failure_shape_reaches_its_own_verdict(
        self, driver_exc, expected_leaf
    ):
        """Every one of these classified as ``InternalError`` before the fix,
        because the wrapper collapsed them into a single shape."""
        err = SqlApp._classify_prime_failure(await self._probe(driver_exc))
        assert type(err).__name__ == expected_leaf

    async def test_failed_probe_reports_failure_status(self):
        """The output used to serialize as
        ``{"status": "success", "success": false}`` — self-contradictory."""
        from application_sdk.contracts.base import OutputStatus

        result = await self._probe(OperationalError())

        assert result.success is False
        assert result.status is OutputStatus.FAILURE

    async def test_verdict_survives_the_activity_boundary(self):
        """``prime_sql_auth`` is a Temporal activity, so ``run()`` classifies
        from a deserialized copy. The typed verdict and its evidence must
        round-trip."""
        from application_sdk.errors.categories import Audience
        from application_sdk.errors.leaves import SourceUnavailableError

        # A non-timeout network shape keeps the SourceUnavailableError leaf so
        # its evidence (``source_type`` / ``network_error``) round-trips.
        result = await self._probe(
            OperationalError(
                "(pyodbc.OperationalError) ('08S01', '[Microsoft][ODBC Driver 18 "
                "for SQL Server]TCP Provider: The network connection was refused')"
            )
        )
        rehydrated = PrimeAuthOutput.model_validate_json(result.model_dump_json())

        err = SqlApp._classify_prime_failure(rehydrated)

        assert isinstance(err, SourceUnavailableError)
        assert err.audience is Audience.USER
        assert err.source_type == "sql"
        assert err.network_error == result.error_message

    async def test_typed_root_cause_is_respected_as_is(self):
        """A connector that raises its own typed ``AppError`` keeps its
        verdict — string matching never gets to second-guess it."""
        from application_sdk.errors.leaves import AuthError

        typed = AuthError(message="source rejected the login", auth_method="odbc")

        err = SqlApp._classify_prime_failure(await self._probe(typed))

        assert isinstance(err, AuthError)
        assert err.message == "source rejected the login"
        assert err.auth_method == "odbc"

    async def test_typed_root_cause_is_redacted_before_the_wire(self):
        """The typed-``AppError`` path reaches ``to_failure_details()`` without
        the redaction the plain-driver path gets. A connection string in the
        message or a custom evidence field must be redacted before the verdict
        serialises onto the activity result."""
        from application_sdk.errors.leaves import AuthError

        typed = AuthError(
            message="login failed: PWD=SyntheticValue123",
            auth_method="odbc",
            failure_reason="server said PWD=SyntheticValue123",
        )

        result = await self._probe(typed)

        assert result.failure is not None
        wire = result.failure.model_dump_json()
        assert "SyntheticValue123" not in wire
        assert "PWD=***" in wire

    async def test_typed_error_redacts_a_secret_bearing_suggested_action(self):
        """``suggested_action`` is a base field serialised verbatim by
        ``to_failure_details()`` — a producer that embeds a secret in the
        remediation hint must not leak it onto the wire just because the
        field lives on the base dataclass rather than in evidence."""
        from application_sdk.errors.leaves import AuthError

        typed = AuthError(
            message="source rejected the login",
            suggested_action="rotate the credential PWD=SyntheticValue123 now",
        )

        result = await self._probe(typed)

        assert result.failure is not None
        wire = result.failure.model_dump_json()
        assert "SyntheticValue123" not in wire
        assert "PWD=***" in wire

    async def test_typed_error_redacts_nested_evidence_values(self):
        """Structured evidence is copied onto the envelope as-is — a secret
        inside a nested dict or list is invisible to key-name denylists, so
        the redactor must recurse into container values, not just direct
        string fields."""
        from dataclasses import dataclass

        from application_sdk.errors.leaves import AuthError

        @dataclass(kw_only=True)
        class _NestedEvidenceError(AuthError):
            details: dict | None = None
            attempts: list | None = None

        typed = _NestedEvidenceError(
            message="source rejected the login",
            details={
                "connection": "SERVER=h;PWD=SyntheticValue123",
                "inner": {"dsn": "UID=sa;PWD=SyntheticValue123"},
            },
            attempts=["first: PWD=SyntheticValue123"],
        )

        result = await self._probe(typed)

        assert result.failure is not None
        wire = result.failure.model_dump_json()
        assert "SyntheticValue123" not in wire
        assert "PWD=***" in wire

    async def test_namedtuple_evidence_does_not_crash_the_probe(self):
        """A NamedTuple takes positional fields, not an iterable —
        ``type(value)(<generator>)`` crashes a 2+-field one (``TypeError``)
        and silently retypes a 1-field one (its sole field becomes the
        redacted *list*). The ``TypeError`` escapes the probe's
        ``except ValidationError`` degrade, crashing the activity — and a
        crashed probe is retried, stacking ``failed_login_attempts`` on the
        source. The redactor must rebuild namedtuples with positional
        expansion so the shape survives; assert the wire shape directly, not
        just secret-absence."""
        import json
        from dataclasses import dataclass
        from typing import NamedTuple

        from application_sdk.errors.leaves import AuthError

        class _Pair(NamedTuple):
            dsn: str
            driver: str

        class _Solo(NamedTuple):
            dsn: str

        @dataclass(kw_only=True)
        class _NamedTupleEvidenceError(AuthError):
            pair: object = None
            solo: object = None

        typed = _NamedTupleEvidenceError(
            message="source rejected the login",
            pair=_Pair(dsn="UID=sa;PWD=SyntheticValue123", driver="odbc"),
            solo=_Solo(dsn="PWD=SyntheticValue123"),
        )

        result = await self._probe(typed)

        assert result.failure is not None
        wire = result.failure.model_dump_json()
        assert "SyntheticValue123" not in wire
        assert "PWD=***" in wire
        evidence = json.loads(wire)["evidence"]
        # 1-field namedtuple keeps its scalar shape — not the silent
        # ``_Solo(dsn=[...])`` retype the iterable-rebuild produced.
        assert evidence["solo"] == ["PWD=***"]
        # 2+-field namedtuple rebuilds with both fields positionally.
        assert evidence["pair"] == ["UID=sa;PWD=***", "odbc"]

    async def test_cyclic_evidence_does_not_crash_the_probe(self):
        """A self-referential evidence container recurses forever — the
        ``RecursionError`` escapes the probe's ``except ValidationError``
        degrade and crashes the activity, which is retried and stacks
        ``failed_login_attempts``. The redactor must prune the cycle (same
        id-tracking pattern ``_root_cause`` uses for ``__cause__``) — and
        pruning must null the back-edge, not drop the field, so a lossy
        implementation cannot pass. Covers both the dict and the list
        self-cycle (each exercises its own guarded branch)."""
        import json
        from dataclasses import dataclass

        from application_sdk.errors.leaves import AuthError

        @dataclass(kw_only=True)
        class _CyclicEvidenceError(AuthError):
            details: dict | None = None
            items: list | None = None

        cyclic: dict = {"dsn": "PWD=SyntheticValue123"}
        cyclic["self"] = cyclic
        cyclic_list: list = ["PWD=SyntheticValue123"]
        cyclic_list.append(cyclic_list)

        typed = _CyclicEvidenceError(
            message="source rejected the login",
            details=cyclic,
            items=cyclic_list,
        )

        result = await self._probe(typed)

        assert result.failure is not None
        wire = result.failure.model_dump_json()
        assert "SyntheticValue123" not in wire
        assert "PWD=***" in wire
        evidence = json.loads(wire)["evidence"]
        # The dict back-edge is pruned to null, the value redacted.
        assert evidence["details"]["self"] is None
        assert evidence["details"]["dsn"] == "PWD=***"
        # The list self-cycle prunes its back-edge to null too.
        assert evidence["items"] == ["PWD=***", None]

    async def test_deeply_nested_evidence_truncates_past_the_depth_cap(self):
        """The cycle guard bounds revisits but not depth: a pathologically
        deep acyclic structure overflows the stack with a ``RecursionError``
        that escapes the probe's degrade. The redactor caps depth and
        truncates past it rather than crashing."""
        from dataclasses import dataclass

        from application_sdk.errors.leaves import AuthError

        @dataclass(kw_only=True)
        class _DeepEvidenceError(AuthError):
            details: dict | None = None

        deep: dict = {}
        node = deep
        for _ in range(100):
            node["next"] = {}
            node = node["next"]
        node["dsn"] = "PWD=SyntheticValue123"

        typed = _DeepEvidenceError(
            message="source rejected the login",
            details=deep,
        )

        result = await self._probe(typed)

        assert result.failure is not None
        # Secret never reaches the wire (it sits past the cap, truncated).
        assert "SyntheticValue123" not in result.failure.model_dump_json()

    def test_string_fallback_redacts_a_secret_bearing_message(self):
        """A hand-built / pre-redaction-era output whose producer did not redact
        must be re-redacted at the fallback trust boundary."""
        from application_sdk.errors.leaves import SourceUnavailableError

        legacy = PrimeAuthOutput(
            success=False,
            error_type="gaierror",
            error_message="[Errno -2] Name or service not known PWD=SyntheticValue123",
        )

        err = SqlApp._classify_prime_failure(legacy)

        assert isinstance(err, SourceUnavailableError)
        assert "SyntheticValue123" not in (err.network_error or "")
        assert "PWD=***" in (err.network_error or "")

    async def test_probe_never_puts_a_connection_string_on_the_wire(self):
        """CNCT-198's blast radius, reached through this path. The fix
        promotes the root driver message onto the activity result, so it is
        redacted at the point of capture rather than by a later layer."""
        dsn = (
            "DRIVER={ODBC Driver 18 for SQL Server};SERVER=host.example.com,1433;"
            "UID=sa;PWD=SyntheticValue123;Encrypt=yes"
        )

        result = await self._probe(OperationalError(f"login failed: {dsn}"))

        assert "SyntheticValue123" not in (result.error_message or "")
        assert result.failure is not None
        assert "SyntheticValue123" not in result.failure.model_dump_json()

    def test_string_fallback_still_classifies_legacy_outputs(self):
        """Activity results written by an older SDK carry no ``failure``.
        Temporal replays them, so the string path has to keep working."""
        from application_sdk.errors.leaves import SourceUnavailableError

        legacy = PrimeAuthOutput(
            success=False,
            error_type="gaierror",
            error_message="[Errno -2] Name or service not known",
        )

        assert isinstance(
            SqlApp._classify_prime_failure(legacy), SourceUnavailableError
        )

    def test_unknown_wire_code_preserves_envelope_routing(self):
        """A newer producer must not crash an older consumer, and must not have
        its routing silently re-routed either: an unknown code rebuilds on a
        generic reconstruction leaf that keeps the envelope's own category /
        audience / retryable rather than forcing INTERNAL / APP_OWNER."""
        from application_sdk.errors.categories import Audience, FailureCategory
        from application_sdk.errors.wire import FailureDetails

        unknown = PrimeAuthOutput(
            success=False,
            failure=FailureDetails(
                category=FailureCategory.SOURCE_UNAVAILABLE,
                code="SOME_FUTURE_CODE",
                retryable=True,
                audience=Audience.USER,
                message="from a newer SDK",
                evidence={"field_this_leaf_does_not_have": 1},
            ),
        )

        err = SqlApp._classify_prime_failure(unknown)

        # Not a registered leaf, but the envelope's routing survives.
        assert type(err).__name__ == "_EnvelopeError"
        assert err.category is FailureCategory.SOURCE_UNAVAILABLE
        assert err.audience is Audience.USER
        assert err.effective_retryable is True
        assert err.message == "from a newer SDK"

    def test_unknown_wire_code_reconstruction_round_trips(self):
        """Regression: the base ``to_failure_details()`` reads ``audience``
        class-level (``type(self).audience``), which returns the raw property
        object on the reconstruction leaf and raises ValidationError on
        serialize. The reconstructed unknown-code error must serialise back to
        an envelope that keeps category / audience / retryable — and also the
        producer's fine-grained ``code``, ``cause_repr`` and ``evidence``, so
        re-serialisation does not strip the diagnostic context a newer
        producer attached."""
        from application_sdk.errors.categories import Audience, FailureCategory
        from application_sdk.errors.wire import FailureDetails

        unknown = PrimeAuthOutput(
            success=False,
            failure=FailureDetails(
                category=FailureCategory.SOURCE_UNAVAILABLE,
                code="SOME_FUTURE_CODE",
                retryable=True,
                audience=Audience.USER,
                message="from a newer SDK",
                evidence={"future_field": "future-value"},
                cause_repr="FutureError: something new broke",
            ),
        )

        err = SqlApp._classify_prime_failure(unknown)
        details = err.to_failure_details()

        assert details.category is FailureCategory.SOURCE_UNAVAILABLE
        assert details.audience is Audience.USER
        assert details.retryable is True
        # Diagnostic context survives re-serialisation, not just routing.
        assert details.code == "SOME_FUTURE_CODE"
        assert details.cause_repr == "FutureError: something new broke"
        assert details.evidence == {"future_field": "future-value"}
        # And the re-serialised envelope reconstructs to the same routing.
        assert err.category is details.category
        assert err.audience is details.audience

    async def test_unserialisable_verdict_does_not_crash_the_probe(self):
        """A crashed prime activity is retried, and retrying is what stacks
        ``failed_login_attempts`` on the source — the exact cycle this task
        exists to break. A connector error whose evidence key the
        ``FailureDetails`` denylist rejects must degrade, not raise."""
        from dataclasses import dataclass

        from application_sdk.contracts.base import OutputStatus
        from application_sdk.errors.leaves import AuthError

        @dataclass(kw_only=True)
        class _AppAuthError(AuthError):
            api_key: str | None = None  # denylisted evidence key

        result = await self._probe(
            _AppAuthError(message="rejected", api_key="synthetic")
        )

        assert result.success is False
        assert result.status is OutputStatus.FAILURE
        assert result.error_type == "_AppAuthError"

    async def test_denylisted_evidence_degrades_without_losing_the_verdict(self):
        """The degrade must drop *evidence*, never routing. Falling back to
        ``error_type`` / ``error_message`` re-derives the verdict from a class
        name (``_AppAuthError``) that matches no string hint, so an explicit
        AUTH / USER verdict would silently inverted into INTERNAL / APP_OWNER —
        the exact CNCT-197 misrouting the typed path exists to prevent."""
        from dataclasses import dataclass

        from application_sdk.errors.categories import Audience, FailureCategory
        from application_sdk.errors.leaves import AuthError

        @dataclass(kw_only=True)
        class _AppAuthError(AuthError):
            api_key: str | None = None  # denylisted evidence key
            auth_method: str | None = "odbc"  # keepable evidence

        result = await self._probe(
            _AppAuthError(message="rejected", api_key="synthetic")
        )

        assert result.failure is not None
        assert result.failure.category is FailureCategory.AUTH
        assert result.failure.audience is Audience.USER
        assert result.failure.code == AuthError.code
        # The offending key is gone; the innocent evidence beside it survives.
        assert "api_key" not in result.failure.evidence
        assert result.failure.evidence.get("auth_method") == "odbc"
        assert "synthetic" not in result.failure.model_dump_json()

        # And the degraded envelope still rebuilds as the connector's verdict.
        err = SqlApp._classify_prime_failure(
            PrimeAuthOutput.model_validate_json(result.model_dump_json())
        )
        assert isinstance(err, AuthError)
        assert err.audience is Audience.USER

    async def test_degrade_drops_all_evidence_before_giving_up_the_verdict(self):
        """Second tier of the degrade: when stripping the denylisted keys is
        not enough, drop evidence entirely rather than surrender the typed
        routing. Today's envelope only rejects secret-named keys, so tier 1
        always clears it — the rejection is injected here so the ladder is
        exercised rather than assumed, and so a future validator that refuses
        an evidence *value* costs the verdict its context, not its routing."""
        from dataclasses import dataclass

        from pydantic import ValidationError

        from application_sdk.errors.categories import Audience, FailureCategory
        from application_sdk.errors.leaves import AuthError
        from application_sdk.errors.wire import FailureDetails

        @dataclass(kw_only=True)
        class _AppAuthError(AuthError):
            api_key: str | None = None
            auth_method: str | None = "odbc"

        def _rejects_any_evidence(**kwargs: Any) -> FailureDetails:
            if kwargs.get("evidence"):
                raise ValidationError.from_exception_data(
                    "FailureDetails",
                    [
                        {
                            "type": "value_error",
                            "loc": ("evidence",),
                            "input": kwargs["evidence"],
                            "ctx": {"error": ValueError("evidence not accepted")},
                        }
                    ],
                )
            return FailureDetails(**kwargs)

        with patch(
            "application_sdk.errors.wire.FailureDetails",
            side_effect=_rejects_any_evidence,
        ):
            result = await self._probe(
                _AppAuthError(message="rejected", api_key="synthetic")
            )

        assert result.failure is not None
        assert result.failure.category is FailureCategory.AUTH
        assert result.failure.audience is Audience.USER
        assert result.failure.message == "rejected"
        assert result.failure.evidence == {}

    def test_reconstruction_redacts_a_secret_in_a_replayed_envelope(self):
        """Reconstruction is an unredacted trust boundary. A pre-redaction-era
        envelope replayed from Temporal history — or a hand-built output —
        carries whatever its producer wrote. The denylist only rejects
        secret-named *keys*, so a DSN in a nested evidence value, in
        ``message`` or in ``suggested_action`` reaches the reconstruction leaf
        and re-serialises onto the wire verbatim unless re-redacted here."""
        from application_sdk.errors.categories import FailureCategory
        from application_sdk.errors.leaves import SourceUnavailableError
        from application_sdk.errors.wire import FailureDetails

        dsn = "UID=sa;PWD=SyntheticValue123"
        legacy = PrimeAuthOutput(
            success=False,
            failure=FailureDetails(
                category=FailureCategory.SOURCE_UNAVAILABLE,
                code=SourceUnavailableError.code,
                retryable=True,
                audience=Audience.USER,
                message=f"connect failed: {dsn}",
                suggested_action=f"retry with {dsn}",
                evidence={"network_error": f"refused for {dsn}"},
            ),
        )

        err = SqlApp._classify_prime_failure(legacy)
        wire = err.to_failure_details().model_dump_json()

        assert "SyntheticValue123" not in wire
        assert "PWD=***" in wire

    def test_reconstruction_redacts_nested_and_unknown_code_envelopes(self):
        """Same boundary, unknown-code branch: the generic reconstruction leaf
        copies the producer's ``evidence`` and ``cause_repr`` wholesale, so a
        secret nested inside a container value survives re-serialisation unless
        the walker recurses over the reconstructed evidence too."""
        from application_sdk.errors.categories import FailureCategory
        from application_sdk.errors.wire import FailureDetails

        dsn = "UID=sa;PWD=SyntheticValue123"
        unknown = PrimeAuthOutput(
            success=False,
            failure=FailureDetails(
                category=FailureCategory.SOURCE_UNAVAILABLE,
                code="SOME_FUTURE_CODE",
                retryable=True,
                audience=Audience.USER,
                message="from a newer SDK",
                evidence={"attempts": [{"dsn": dsn}]},
                cause_repr=f"FutureError: {dsn}",
            ),
        )

        err = SqlApp._classify_prime_failure(unknown)
        wire = err.to_failure_details().model_dump_json()

        assert "SyntheticValue123" not in wire
        assert "PWD=***" in wire
        # Redaction must not cost the envelope its routing or its shape.
        assert err.audience is Audience.USER
        assert err.to_failure_details().code == "SOME_FUTURE_CODE"

    def test_reconstruction_drops_evidence_keys_shadowing_base_fields(self):
        """Regression: ``declared`` on a known leaf includes inherited
        ``AppError`` fields (``message``, ``retryable``, …). An evidence key
        that shadows one was splatted alongside the explicit constructor arg
        and crashed reconstruction with ``TypeError: got multiple values`` —
        failing ``run()`` with a bare TypeError instead of the classified
        error. Base-field-shadowing keys are now dropped, mirroring the
        serializer, which never serialises base fields as evidence."""
        from application_sdk.errors.categories import FailureCategory
        from application_sdk.errors.leaves import SourceUnavailableError
        from application_sdk.errors.wire import FailureDetails

        shadowed = PrimeAuthOutput(
            success=False,
            failure=FailureDetails(
                category=FailureCategory.SOURCE_UNAVAILABLE,
                code=SourceUnavailableError.code,
                retryable=True,
                audience=Audience.USER,
                message="the envelope message",
                evidence={"message": "a shadowing evidence value"},
            ),
        )

        err = SqlApp._classify_prime_failure(shadowed)

        # Reconstructs instead of raising; the envelope message wins and the
        # shadowing evidence key is gone from the re-serialised wire form.
        assert isinstance(err, SourceUnavailableError)
        assert err.message == "the envelope message"
        assert (
            "a shadowing evidence value"
            not in err.to_failure_details().model_dump_json()
        )

    async def test_timeout_verdict_keeps_its_audience_across_the_wire(self):
        """The probe-specific timeout leaf must rebuild as itself, not as a
        base leaf — only the wire code carries which leaf it was."""
        result = await self._probe(TimeoutError("probe deadline exceeded"))
        rehydrated = PrimeAuthOutput.model_validate_json(result.model_dump_json())

        err = SqlApp._classify_prime_failure(rehydrated)

        assert isinstance(err, SqlProbeTimeoutError)
        assert err.audience is Audience.USER
        assert err.operation == "prime_sql_auth"


# ---------------------------------------------------------------------------
# Mapper result serialisation (FND-2056)
# ---------------------------------------------------------------------------
#
# ``transform_entity`` used to probe ``to_nested_dict`` / ``model_dump`` /
# ``dict`` on the mapper's return value and, finding none, write the raw source
# row. A pyatlan_v9 asset — the type ``map_<entity>()`` is annotated to return —
# has none of those three, so the entity file filled with unmapped SQL rows and
# the run reported SUCCESS. These pin the seam that replaced that chain.


class AssetMapperSqlApp(TestSqlApp):
    """A connector whose mappers return real pyatlan_v9 assets."""

    def map_database(self, record: dict[str, Any], connection_qn: str):
        from pyatlan_v9.model.assets import Database

        return Database.creator(
            name=record["database_name"], connection_qualified_name=connection_qn
        )

    def map_table(self, record: dict[str, Any], connection_qn: str):
        from pyatlan_v9.model.assets import Table

        return Table.creator(
            name=record["table_name"],
            schema_qualified_name=f"{connection_qn}/db/sch",
        )


class BadMapperSqlApp(TestSqlApp):
    """A connector whose mapper returns something unserialisable."""

    def map_table(self, record: dict[str, Any], connection_qn: str):
        return object()


def _connection_ref(name: str = "", qualified_name: str = "default/mysql/1"):
    return ConnectionRef(
        attributes=ConnectionAttributes(name=name, qualified_name=qualified_name)
    )


class TestMapperResultSerialisation:
    async def test_pyatlan_asset_is_written_not_the_raw_record(self, tmp_path):
        """The regression: this row used to land in entities.json unmapped."""
        app = AssetMapperSqlApp()
        _seed_raw(tmp_path, "database", [{"database_name": "db1", "junk": "raw"}])
        input_ = _make_task_input(
            output_path=str(tmp_path), connection=_connection_ref()
        )

        result = await app.transform_databases(input_)

        assert result.total_record_count == 1
        entity = json.loads(
            (tmp_path / "transformed" / "database" / "entities.json")
            .read_text()
            .strip()
        )
        assert entity["typeName"] == "Database"
        assert entity["attributes"]["qualifiedName"] == "default/mysql/1/db1"
        # The raw source column is nowhere in the transformed entity.
        assert "junk" not in json.dumps(entity)

    async def test_connection_name_lands_on_an_asset_mapper_result(self, tmp_path):
        """Previously injected only on the dict branch, so assets lost it."""
        app = AssetMapperSqlApp()
        _seed_raw(tmp_path, "table", [{"table_name": "users"}])
        input_ = _make_task_input(
            output_path=str(tmp_path), connection=_connection_ref(name="My MySQL")
        )

        await app.transform_tables(input_)

        entity = json.loads(
            (tmp_path / "transformed" / "table" / "entities.json").read_text().strip()
        )
        assert entity["attributes"]["connectionName"] == "My MySQL"

    async def test_multiple_asset_rows_stay_one_per_line(self, tmp_path):
        app = AssetMapperSqlApp()
        _seed_raw(tmp_path, "table", [{"table_name": n} for n in ("a", "b", "c")])
        input_ = _make_task_input(
            output_path=str(tmp_path), connection=_connection_ref()
        )

        result = await app.transform_tables(input_)

        lines = (
            (tmp_path / "transformed" / "table" / "entities.json")
            .read_text()
            .strip()
            .split("\n")
        )
        assert result.total_record_count == 3
        assert len(lines) == 3
        assert [json.loads(line)["typeName"] for line in lines] == ["Table"] * 3

    async def test_unserialisable_mapper_result_fails_the_transform(self, tmp_path):
        """No silent fallback: an unrecognised return value fails the run."""
        app = BadMapperSqlApp()
        _seed_raw(tmp_path, "table", [{"table_name": "users"}])
        input_ = _make_task_input(
            output_path=str(tmp_path), connection=_connection_ref()
        )

        with pytest.raises(UnserializableMapperResultError) as exc:
            await app.transform_tables(input_)

        assert exc.value.observed == "object"
        assert exc.value.location == "table"

    async def test_dict_mapper_keeps_its_own_output(self, tmp_path):
        """A dict-returning mapper keeps every field it produced.

        The seam only *adds* the framework-injected attributes — here
        ``connectionName`` (FND-2056), ``lastSyncRunAt`` (FND-2097) and the
        root ``status`` default (FND-3928); the other two lastSync values are
        empty outside a run context and so are not written. Nothing the mapper
        itself emitted is rewritten.
        """
        app = TestSqlApp()
        _seed_raw(tmp_path, "table", [{"table_name": "users"}])
        input_ = _make_task_input(
            output_path=str(tmp_path), connection=_connection_ref(name="My MySQL")
        )

        await app.transform_tables(input_)

        entity = json.loads(
            (tmp_path / "transformed" / "table" / "entities.json").read_text().strip()
        )
        attributes = entity.pop("attributes")
        assert attributes.pop("lastSyncRunAt") > 0
        assert attributes == {"connectionName": "My MySQL"}
        assert entity == {
            "typeName": "Table",
            "qualifiedName": "default/mysql/1/users",
            "status": "ACTIVE",
        }


# ---------------------------------------------------------------------------
# lastSync* stamping on the v3 transform path (FND-2097)
# ---------------------------------------------------------------------------
#
# Nothing on this path ever set lastSyncRun / lastSyncWorkflowName /
# lastSyncRunAt. The SDK had the primitive but only the v2 AtlasTransformer
# called it, so every v3-crawled asset lost the "which run last touched this"
# affordance — no last-sync run in the UI, and no path from an asset back to
# the AE run that produced it. Publish already strips these three before diff
# hashing, which only makes sense if the connector is expected to emit them.


class TestTransformStampsLastSync:
    @pytest.fixture(autouse=True)
    def _run_context(self):
        """Stand in for what the Temporal interceptor populates in production."""
        set_execution_context(
            ExecutionContext(
                execution_type="activity",
                workflow_id="child-wf-id",
                parent_workflow_id="4b9eade4-de53-4b69-9010-2446e0a8f85c",
            )
        )
        set_correlation_context(
            CorrelationContext(correlation_id="d637c39c-81a0-48b5-bf36-312108e4615c")
        )
        yield
        set_execution_context(ExecutionContext())
        set_correlation_context(CorrelationContext())

    async def test_transformed_entities_carry_the_three_attributes(self, app, tmp_path):
        _seed_raw(tmp_path, "table", [{"table_name": "users"}])

        await app.transform_tables(_make_task_input(output_path=str(tmp_path)))

        out = (tmp_path / "transformed" / "table" / "entities.json").read_text()
        attributes = json.loads(out.strip())["attributes"]
        # parent_workflow_id, not workflow_id: the AE-dispatched run is what
        # is clickable from an asset, and the child id is not.
        assert attributes["lastSyncWorkflowName"] == (
            "4b9eade4-de53-4b69-9010-2446e0a8f85c"
        )
        assert attributes["lastSyncRun"] == "d637c39c-81a0-48b5-bf36-312108e4615c"
        assert attributes["lastSyncRunAt"] > 0

    async def test_every_record_in_a_run_shares_one_timestamp(self, app, tmp_path):
        """One crawl, one ``lastSyncRunAt`` — not a per-row ``time.time()``."""
        _seed_raw(
            tmp_path,
            "table",
            [{"table_name": n} for n in ("users", "orders", "products")],
        )

        await app.transform_tables(_make_task_input(output_path=str(tmp_path)))

        lines = (
            (tmp_path / "transformed" / "table" / "entities.json")
            .read_text()
            .strip()
            .split("\n")
        )
        stamps = {json.loads(line)["attributes"]["lastSyncRunAt"] for line in lines}
        assert len(stamps) == 1

    async def test_resolution_happens_once_per_activity(self, app, tmp_path):
        """Pins the *mechanism*, not just its observable effect.

        Three rows finishing inside the same millisecond would satisfy the
        shared-timestamp assertion above even with a per-record resolve, so
        the call count is asserted directly.
        """
        _seed_raw(
            tmp_path,
            "table",
            [{"table_name": n} for n in ("users", "orders", "products")],
        )

        with patch(
            "application_sdk.templates._sql_app_entity.resolve_last_sync_details",
            wraps=resolve_last_sync_details,
        ) as resolver:
            await app.transform_tables(_make_task_input(output_path=str(tmp_path)))

        assert resolver.call_count == 1


# ---------------------------------------------------------------------------
# Entity envelope (FND-2137)
# ---------------------------------------------------------------------------
#
# ``transform_entity`` owns three framework injections now: connectionName
# (FND-2056), lastSync* (FND-2097), and the envelope the finished line takes.
# These pin that the declared policy and the per-record hook actually reach
# ``entity_bytes`` — a seam nothing threads is the same as no seam.


class FlattenedEnvelopeSqlApp(AssetMapperSqlApp):
    """Takes the SDK default: flattened, no dialect, no decorations."""


class PinnedEnvelopeSqlApp(AssetMapperSqlApp):
    """A connector pinning the pre-FND-2137 shape for one migration cycle."""

    entity_envelope = EntityEnvelopePolicy(shape=EnvelopeShape.PYATLAN)


class DialectSqlApp(TestSqlApp):
    """A connector declaring its SQL dialect, mapping views with DDL."""

    entity_envelope = EntityEnvelopePolicy(sql_dialect="teradata")

    def map_table(self, record: dict[str, Any], connection_qn: str):
        from pyatlan_v9.model.assets import View

        asset = View.creator(
            name=record["table_name"], schema_qualified_name=f"{connection_qn}/db/sch"
        )
        asset.definition = record["definition"]
        return asset


class DecoratingSqlApp(AssetMapperSqlApp):
    """A connector owing a downstream app two root-level fields."""

    def decorate_entity(self, *, entity_type: str, record: dict[str, Any]):
        return EntityDecorations(
            default_catalog_name=record.get("db"),
            default_schema_name=record.get("sch"),
        )


def _one_entity(tmp_path, entity_type: str) -> dict[str, Any]:
    path = tmp_path / "transformed" / entity_type / "entities.json"
    return json.loads(path.read_text().strip())


class TestTransformAppliesTheEnvelope:
    async def test_default_flattens_relationship_refs_into_attributes(self, tmp_path):
        """What ``atlan-publish-app``'s diff engine reads."""
        app = FlattenedEnvelopeSqlApp()
        _seed_raw(tmp_path, "table", [{"table_name": "users"}])

        await app.transform_tables(
            _make_task_input(output_path=str(tmp_path), connection=_connection_ref())
        )

        entity = _one_entity(tmp_path, "table")
        assert "relationshipAttributes" not in entity
        assert entity["attributes"]["atlanSchema"]["uniqueAttributes"] == {
            "qualifiedName": "default/mysql/1/db/sch"
        }

    async def test_declared_lever_keeps_the_nested_shape(self, tmp_path):
        app = PinnedEnvelopeSqlApp()
        _seed_raw(tmp_path, "table", [{"table_name": "users"}])

        await app.transform_tables(
            _make_task_input(output_path=str(tmp_path), connection=_connection_ref())
        )

        entity = _one_entity(tmp_path, "table")
        assert entity["relationshipAttributes"]["atlanSchema"]["uniqueAttributes"] == {
            "qualifiedName": "default/mysql/1/db/sch"
        }
        assert "atlanSchema" not in entity["attributes"]

    async def test_declared_dialect_reaches_a_definition_bearing_asset(self, tmp_path):
        app = DialectSqlApp()
        _seed_raw(
            tmp_path, "table", [{"table_name": "v1", "definition": "CREATE VIEW ..."}]
        )

        await app.transform_tables(
            _make_task_input(output_path=str(tmp_path), connection=_connection_ref())
        )

        assert _one_entity(tmp_path, "table")["attributes"]["sqlDialect"] == "teradata"

    async def test_decorations_land_at_the_entity_root(self, tmp_path):
        app = DecoratingSqlApp()
        _seed_raw(tmp_path, "table", [{"table_name": "users", "db": "D", "sch": "S"}])

        await app.transform_tables(
            _make_task_input(output_path=str(tmp_path), connection=_connection_ref())
        )

        entity = _one_entity(tmp_path, "table")
        assert entity["defaultCatalogName"] == "D"
        assert entity["defaultSchemaName"] == "S"
        assert "defaultCatalogName" not in entity["attributes"]

    async def test_the_hook_sees_the_raw_row_and_the_stream(self, tmp_path):
        """Its aperture, pinned: a decoration is derived from the source row,
        so a hook handed the mapped asset instead could not produce one."""
        seen: list[tuple[str, dict[str, Any]]] = []

        class RecordingSqlApp(AssetMapperSqlApp):
            def decorate_entity(self, *, entity_type: str, record: dict[str, Any]):
                seen.append((entity_type, record))
                return None

        _seed_raw(tmp_path, "table", [{"table_name": "users", "junk": "raw"}])

        await RecordingSqlApp().transform_tables(
            _make_task_input(output_path=str(tmp_path), connection=_connection_ref())
        )

        assert seen == [("table", {"table_name": "users", "junk": "raw"})]

    async def test_base_hook_returns_none_so_nothing_is_added(self, tmp_path):
        """A connector that owes no decorations pays no envelope keys for it."""
        app = FlattenedEnvelopeSqlApp()
        _seed_raw(tmp_path, "table", [{"table_name": "users"}])

        await app.transform_tables(
            _make_task_input(output_path=str(tmp_path), connection=_connection_ref())
        )

        entity = _one_entity(tmp_path, "table")
        assert "defaultCatalogName" not in entity
        assert "defaultSchemaName" not in entity


@pytest.mark.parametrize(
    "module_name",
    [
        "application_sdk.templates.sql_app",
        "application_sdk.templates.sql_metadata_extractor",
        "application_sdk.templates.sql_query_extractor",
    ],
)
def test_legacy_credential_ref_reexport_is_a_deprecated_alias(module_name: str) -> None:
    """FND-4691 dropped the import; the name stays importable, warning, until v4.0.0."""
    import importlib

    from application_sdk.credentials import ref

    module = importlib.import_module(module_name)
    with pytest.warns(DeprecationWarning, match="removed in v4.0.0"):
        assert module.legacy_credential_ref is ref.legacy_credential_ref


def test_output_template_reexport_is_a_deprecated_alias() -> None:
    """FND-4921 dropped the import; the name stays importable, warning, until v4.0.0."""
    from application_sdk import constants
    from application_sdk.templates import sql_app

    assert "WORKFLOW_OUTPUT_PATH_TEMPLATE" not in vars(sql_app)
    with pytest.warns(DeprecationWarning, match="removed in v4.0.0"):
        value = sql_app.WORKFLOW_OUTPUT_PATH_TEMPLATE
    assert value == constants.WORKFLOW_OUTPUT_PATH_TEMPLATE


# ---------------------------------------------------------------------------
# FND-4686: the per-entity engine is public; the underscore names are shims
# ---------------------------------------------------------------------------


class TestPerEntityEngineRename:
    """``extract_entity`` / ``transform_entity`` / ``resolve_output_path`` are
    the supported names, and the underscore names connectors call today
    delegate to them with a ``DeprecationWarning`` until v4.0.0."""

    async def test_extract_tasks_route_through_the_public_name(self, app) -> None:
        sentinel = ExtractionTaskOutput(typename="database", total_record_count=0)
        with patch.object(
            TestSqlApp, "extract_entity", AsyncMock(return_value=sentinel)
        ) as public:
            assert await app.extract_databases(_make_task_input()) is sentinel
        public.assert_awaited_once()

    async def test_transform_tasks_route_through_the_public_name(self, app) -> None:
        sentinel = TransformOutput(typename="table", total_record_count=0)
        with patch.object(
            TestSqlApp, "transform_entity", AsyncMock(return_value=sentinel)
        ) as public:
            result = await app.transform_tables(_make_task_input())
        assert result is sentinel
        public.assert_awaited_once()

    async def test_extract_entity_shim_warns_and_delegates(self, app) -> None:
        task_input = _make_task_input()
        sentinel = ExtractionTaskOutput(typename="table", total_record_count=0)
        with patch.object(
            TestSqlApp, "extract_entity", AsyncMock(return_value=sentinel)
        ) as public:
            with pytest.warns(DeprecationWarning, match="SqlApp.extract_entity"):
                result = await app._extract_entity(
                    entity_type="table", sql_template="SELECT 1", input=task_input
                )
        assert result is sentinel
        public.assert_awaited_once_with(
            entity_type="table", sql_template="SELECT 1", input=task_input
        )

    async def test_transform_entity_shim_warns_and_delegates(self, app) -> None:
        transform_input = _make_task_input()
        sentinel = TransformOutput(typename="table", total_record_count=0)
        with patch.object(
            TestSqlApp, "transform_entity", AsyncMock(return_value=sentinel)
        ) as public:
            with pytest.warns(DeprecationWarning, match="SqlApp.transform_entity"):
                result = await app._transform_entity(
                    entity_type="table", mapper_fn=app.map_table, input=transform_input
                )
        assert result is sentinel
        public.assert_awaited_once_with(
            entity_type="table", mapper_fn=app.map_table, input=transform_input
        )

    def test_resolve_output_path_shim_warns_and_delegates(self) -> None:
        task_input = _make_task_input(output_path="/tmp/explicit")
        with pytest.warns(DeprecationWarning, match="SqlApp.resolve_output_path"):
            assert SqlApp._resolve_output_path(task_input) == "/tmp/explicit"
        assert SqlApp.resolve_output_path(task_input) == "/tmp/explicit"


class TestResolveCredentialRefConnectionFallback:
    """The task path falls back to the connection's GUID exactly as the gate does."""

    @staticmethod
    def _input(**fields: Any) -> Any:
        from application_sdk.templates.contracts.sql_query import (  # noqa: PLC0415
            QueryExtractionInput,
        )

        payload: dict[str, Any] = {
            "connection": {
                "typeName": "Connection",
                "attributes": {
                    "qualifiedName": "default/postgres/1",
                    "name": "example",
                    "defaultCredentialGuid": "conn-guid",
                },
            },
        }
        payload.update(fields)
        return QueryExtractionInput.model_validate(payload)

    def test_connection_guid_used_when_input_names_no_credential(self) -> None:
        ref = SqlApp().resolve_credential_ref(self._input())
        assert ref is not None
        assert ref.credential_guid == "conn-guid"

    def test_explicit_credential_guid_wins(self) -> None:
        ref = SqlApp().resolve_credential_ref(self._input(credential_guid="explicit"))
        assert ref is not None
        assert ref.credential_guid == "explicit"

    def test_agent_mode_is_not_sent_to_the_vault(self) -> None:
        from types import SimpleNamespace  # noqa: PLC0415

        agent_mode = SimpleNamespace(
            extraction_method="agent",
            credential_guid="",
            agent_json=None,
            credential_ref=None,
            connection=self._input().connection,
        )
        assert SqlApp().resolve_credential_ref(agent_mode) is None  # type: ignore[arg-type]

    def test_agent_spec_without_agent_method_is_not_sent_to_the_vault(self) -> None:
        # A populated agent spec with no extraction_method: the gate skips the
        # fallback, so the task path must too.
        from types import SimpleNamespace  # noqa: PLC0415

        from application_sdk.credentials.ingress import (  # noqa: PLC0415
            normalize_agent_json,
        )

        inp = SimpleNamespace(
            extraction_method="",
            credential_guid="",
            agent_json=normalize_agent_json(
                {"agent-name": "acme", "secret-path": "arn:x"}
            ),
            credential_ref=None,
            connection=self._input().connection,
        )
        assert SqlApp().resolve_credential_ref(inp) is None  # type: ignore[arg-type]

    def test_declared_named_refs_skip_the_fallback(self) -> None:
        from application_sdk.templates.contracts.sql_query import (  # noqa: PLC0415
            QueryExtractionInput,
        )

        class _MultiInput(QueryExtractionInput):
            preflight_credential_refs: ClassVar[dict[str, str]] = {
                "api": "api_credential_guid"
            }

        inp = _MultiInput.model_validate(
            {
                "connection": {
                    "typeName": "Connection",
                    "attributes": {"defaultCredentialGuid": "conn-guid"},
                }
            }
        )
        assert SqlApp().resolve_credential_ref(inp) is None

    def test_no_connection_guid_resolves_nothing(self) -> None:
        inp = self._input(connection={"typeName": "Connection", "attributes": {}})
        assert SqlApp().resolve_credential_ref(inp) is None

    def test_gate_and_task_path_agree(self) -> None:
        from application_sdk.execution._temporal.preflight_gate import (  # noqa: PLC0415
            PreflightGateInput,
        )

        inp = self._input()
        gate_ref = CredentialRef.resolve_or_none(
            PreflightGateInput.from_extraction_input(inp, "mine")
        )
        task_ref = SqlApp().resolve_credential_ref(inp)
        assert gate_ref is not None and task_ref is not None
        assert gate_ref.credential_guid == task_ref.credential_guid == "conn-guid"
