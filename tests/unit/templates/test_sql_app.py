"""Unit tests for SqlApp consolidated SQL template (BLDX-968).

Covers the core task surface: task-input building, the extract_* and
transform_* tasks, asset mapper stubs, SQL template preparation, run() output
prefix derivation, deprecated re-exports and the per-entity engine names.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any, ClassVar
from unittest.mock import AsyncMock, MagicMock, patch

import msgspec
import pytest

from application_sdk.contracts.storage import VerifyRefsOutput
from application_sdk.contracts.types import (
    ConnectionAttributes,
    ConnectionRef,
    FileReference,
)
from application_sdk.credentials.errors import CredentialRoutingError
from application_sdk.credentials.ref import CredentialRef
from application_sdk.templates.contracts.sql_metadata import (
    ExtractionInput,
    ExtractionTaskInput,
    ExtractionTaskOutput,
    PrimeAuthOutput,
    TransformOutput,
)
from application_sdk.templates.sql_app import SqlApp
from application_sdk.templates.sql_app_errors import (
    MapColumnUnimplementedError,
    MapDatabaseUnimplementedError,
    MapProcedureUnimplementedError,
    MapSchemaUnimplementedError,
    MapTableUnimplementedError,
)
from tests.unit.templates._sql_app_support import (
    FakeSQLClient,
    TestSqlApp,
    _make_task_input,
    _mock_init_client,
    _seed_raw,
    app_fixture,  # noqa: F401
)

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

    def test_carries_source_tag_prefix(self):
        """The tag prefix reaches the task input; dropping it changes which
        source tags the extract matches (FND-5674)."""
        src = ExtractionInput(workflow_id="wf-3", source_tag_prefix="example_tag_")
        result = SqlApp.build_task_input(ExtractionTaskInput, src)
        assert result.source_tag_prefix == "example_tag_"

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
        assert msgspec.json.decode(lines[0]) == {"database_name": "db1"}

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
        record = msgspec.json.decode(raw_file.read_bytes().splitlines()[0])
        assert record == {
            "database_name": "db1",
            "big": 9007199254740993,
            "nan": "NaN",
            "missing": None,
        }

    async def test_extract_writes_non_finite_floats_as_text_not_null(
        self, app, tmp_path
    ):
        # DOUBLE, FLOAT and REAL columns arrive as native floats, which msgspec
        # writes as null without calling default= — the same bytes as SQL
        # NULL. They must get the text a non-finite Decimal gets.
        rows = [
            {
                "database_name": "db1",
                "nan": float("nan"),
                "neg_inf": float("-inf"),
                "pos_inf": float("inf"),
                "missing": None,
            }
        ]
        input_ = _make_task_input(output_path=str(tmp_path))

        with patch.object(app, "_init_sql_client", side_effect=_mock_init_client(rows)):
            await app.extract_databases(input_)

        raw = (tmp_path / "raw" / "database" / "records.json").read_bytes()
        assert b'"nan":"NaN"' in raw
        assert b'"neg_inf":"-Infinity"' in raw
        assert msgspec.json.decode(raw.splitlines()[0]) == {
            "database_name": "db1",
            "nan": "NaN",
            "neg_inf": "-Infinity",
            "pos_inf": "Infinity",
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


class TestTransformTasks:
    """Each transform_* reads raw/<entity>/records.json and writes mapped JSONL."""

    async def test_transform_databases_uses_mapper(self, app, tmp_path):
        _seed_raw(tmp_path, "database", [{"database_name": "db1"}])
        input_ = _make_task_input(output_path=str(tmp_path))

        result = await app.transform_databases(input_)

        assert result.total_record_count == 1
        assert result.typename == "database"
        out = (tmp_path / "transformed" / "database" / "entities.json").read_text()
        entity = msgspec.json.decode(out.strip())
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
            assert msgspec.json.decode(line)["typeName"] == "Table"

    async def test_transform_views_uses_map_table(self, app, tmp_path):
        """Views go through map_table — Atlan models View as a Table specialisation."""
        _seed_raw(tmp_path, "view", [{"table_name": "v1"}, {"table_name": "v2"}])
        input_ = _make_task_input(output_path=str(tmp_path))

        result = await app.transform_views(input_)

        assert result.total_record_count == 2
        out = (tmp_path / "transformed" / "view" / "entities.json").read_text()
        assert msgspec.json.decode(out.split("\n")[0])["typeName"] == "Table"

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

    async def test_run_returns_the_connection_qualified_name(self):
        """Every downstream asset's qualified name hangs off the connection's,
        so run() must hand it on unchanged rather than empty (FND-5674)."""
        app = self._make_minimal_app()
        input_ = ExtractionInput(
            output_path="./local/tmp/artifacts/apps/test/workflows/wf-1/run-1",
            connection=ConnectionRef(
                type_name="Connection",
                attributes=ConnectionAttributes(
                    qualified_name="default/example/1700000000"
                ),
            ),
        )

        patches = self._patch_extract_tasks()
        for p in patches:
            p.start()
        try:
            out = await app.run(input_)
        finally:
            for p in patches:
                p.stop()

        assert out.connection_qualified_name == "default/example/1700000000"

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

    def test_agent_mode_without_spec_is_refused_not_sent_to_the_vault(self) -> None:
        from types import SimpleNamespace  # noqa: PLC0415

        agent_mode = SimpleNamespace(
            extraction_method="agent",
            credential_guid="",
            agent_json=None,
            credential_ref=None,
            connection=self._input().connection,
        )
        # Refused, as route_credentials refuses it: neither None (a run with no
        # credential) nor the connection's vault GUID (FND-6133).
        with pytest.raises(CredentialRoutingError):
            SqlApp().resolve_credential_ref(agent_mode)  # type: ignore[arg-type]

    def test_agent_spec_without_agent_method_is_refused_not_sent_to_the_vault(
        self,
    ) -> None:
        # A populated agent spec with no extraction_method: the gate skips the
        # connection fallback, so the task path must too.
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
        # A spec on a direct-mode input with no GUID is refused, as
        # route_credentials refuses it (FND-6133).
        with pytest.raises(CredentialRoutingError):
            SqlApp().resolve_credential_ref(inp)  # type: ignore[arg-type]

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
