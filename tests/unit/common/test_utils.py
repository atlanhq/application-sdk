import json
import os
import re
from pathlib import Path
from unittest.mock import mock_open, patch

import pytest
from pydantic import BaseModel

from application_sdk.common.errors import (
    JsonParseError,
    ResponseKeyMissingError,
    ResponseTypeError,
)
from application_sdk.common.sql_filters import (
    extract_database_names_from_regex_common,
    normalize_filters,
    parse_filter_input,
    prepare_filters,
    prepare_query,
    read_sql_files,
)
from application_sdk.common.sql_filters_errors import InvalidSqlFilterError
from application_sdk.common.utils import download_file_from_upload_response
from application_sdk.handler.contracts import FileUploadResponse


class TestPrepareQuery:
    def test_successful_query_preparation(self) -> None:
        """Test successful query preparation with all parameters"""
        query = "SELECT * FROM {normalized_include_regex} WHERE {normalized_exclude_regex} {temp_table_regex_sql}"
        workflow_args: dict[str, dict[str, str | bool]] = {
            "metadata": {
                "include-filter": '{"db1": ["schema1"]}',
                "exclude-filter": '{"db2": ["schema2"]}',
                "temp-table-regex": "temp.*",
                "exclude_empty_tables": True,
                "exclude_views": True,
            }
        }
        temp_table_regex_sql = "AND table_name NOT LIKE '{exclude_table_regex}'"

        result = prepare_query(query, workflow_args, temp_table_regex_sql)

        assert result is not None
        assert "db1\\.schema1" in result
        assert "db2\\.schema2" in result
        assert "temp.*" in result

    def test_query_preparation_without_filters(self) -> None:
        """Test query preparation without any filters"""
        query = "SELECT * FROM {normalized_include_regex}"
        workflow_args: dict[str, dict[str, str]] = {"metadata": {}}

        result = prepare_query(query, workflow_args)

        assert result is not None
        assert ".*" in result  # Default include regex when no filters provided

    def test_query_preparation_with_empty_filters(self) -> None:
        """Test query preparation with empty filter strings"""
        query = (
            "SELECT * FROM {normalized_include_regex} WHERE {normalized_exclude_regex}"
        )
        workflow_args: dict[str, dict[str, str]] = {
            "metadata": {
                "include-filter": "",
                "exclude-filter": "",
            }
        }

        result = prepare_query(query, workflow_args)

        assert result is not None
        assert ".*" in result  # Default include regex
        assert "^$" in result  # Default exclude regex

    def test_query_preparation_with_invalid_json(self) -> None:
        """Test query preparation with invalid JSON in filters"""
        query = "SELECT * FROM {normalized_include_regex}"
        workflow_args: dict[str, dict[str, str]] = {
            "metadata": {
                "include-filter": "invalid json",
            }
        }

        with patch("application_sdk.common.sql_filters.logger") as mock_logger:
            result = prepare_query(query, workflow_args)
            mock_logger.warning.assert_called_once_with(
                "Error preparing query: error_code=%s error_message=%s",
                "INVALID_INPUT_SQL_FILTER_JSON",
                "Invalid filter JSON",
                exc_info=True,
            )
            assert result is None

    def test_query_preparation_with_missing_metadata(self) -> None:
        """Test query preparation with missing metadata"""
        query = "SELECT * FROM {normalized_include_regex}"
        workflow_args: dict[str, dict[str, str]] = {}

        result = prepare_query(query, workflow_args)

        assert result is not None
        assert ".*" in result  # Should use default include regex


class TestPrepareFilters:
    def test_prepare_filters_with_valid_input(self) -> None:
        """Test prepare_filters with valid include and exclude filters"""
        include_filter = '{"db1": ["schema1", "schema2"], "db2": ["schema3"]}'
        exclude_filter = '{"db3": ["schema4"]}'

        include_regex, exclude_regex = prepare_filters(include_filter, exclude_filter)

        assert "^db1\\.schema1$|^db1\\.schema2$|^db2\\.schema3$" == include_regex
        assert "^db3\\.schema4$" == exclude_regex

    def test_prepare_filters_with_empty_filters(self) -> None:
        """Test prepare_filters with empty filters"""
        include_filter = "{}"
        exclude_filter = "{}"

        include_regex, exclude_regex = prepare_filters(include_filter, exclude_filter)

        assert ".*" == include_regex
        assert "^$" == exclude_regex

    def test_prepare_filters_with_wildcard(self) -> None:
        """Test prepare_filters with wildcard schema"""
        include_filter = '{"db1": "*"}'
        exclude_filter = "{}"

        include_regex, exclude_regex = prepare_filters(include_filter, exclude_filter)

        assert "^db1\\..*$" == include_regex
        assert "^$" == exclude_regex

    def test_prepare_filters_with_apitree_object_shape(self) -> None:
        """APITree JSON strings normalize through the SQL helper path too."""
        include_filter = '{"AwsDataCatalog": {"mswtest_2": {}, "mswtest_3": {}}}'
        exclude_filter = "{}"

        include_regex, exclude_regex = prepare_filters(include_filter, exclude_filter)

        assert (
            "^AwsDataCatalog\\.mswtest_2$|^AwsDataCatalog\\.mswtest_3$" == include_regex
        )
        assert "^$" == exclude_regex

    def test_prepare_filters_with_empty_include_and_filled_exclude(self) -> None:
        """Test prepare_filters with empty include filter but filled exclude filter"""
        include_filter = "{}"
        exclude_filter = '{"db1": ["schema1"], "db2": ["schema2"]}'

        include_regex, exclude_regex = prepare_filters(include_filter, exclude_filter)

        assert ".*" == include_regex
        assert "^db1\\.schema1$|^db2\\.schema2$" == exclude_regex


class TestNormalizeFilters:
    def test_normalize_filters_with_specific_schemas(self) -> None:
        """Test normalize_filters with specific schema list"""
        filter_dict: dict[str, list[str] | str] = {
            "db1": ["schema1", "schema2"],
            "db2": ["schema3"],
        }
        result = normalize_filters(filter_dict, True)

        assert sorted(result) == sorted(
            ["^db1\\.schema1$", "^db1\\.schema2$", "^db2\\.schema3$"]
        )

    def test_normalize_filters_with_wildcard(self) -> None:
        """Test normalize_filters with wildcard schema"""
        filter_dict: dict[str, list[str] | str] = {"db1": "*"}
        result = normalize_filters(filter_dict, True)

        assert result == ["^db1\\..*$"]

    def test_normalize_filters_with_empty_list(self) -> None:
        """Test normalize_filters with empty schema list"""
        filter_dict: dict[str, list[str] | str] = {"db1": []}
        result = normalize_filters(filter_dict, True)

        assert result == ["^db1\\..*$"]

    def test_normalize_filters_with_regex_patterns(self) -> None:
        """Test normalize_filters with anchored regex patterns in keys/values."""
        filter_dict: dict[str, list[str] | str] = {"^db1$": ["^schema1$"]}
        result = normalize_filters(filter_dict, True)

        # ``^``/``$`` are stripped from both the db key and each schema entry,
        # then re-anchored on the assembled segment.
        assert result == ["^db1\\.schema1$"]

    def test_normalize_filters_with_apitree_object_shape(self) -> None:
        filter_dict = {"AwsDataCatalog": {"mswtest_2": {}, "mswtest_3": {}}}
        result = normalize_filters(filter_dict, True)

        assert result == [
            "^AwsDataCatalog\\.mswtest_2$",
            "^AwsDataCatalog\\.mswtest_3$",
        ]

    def test_normalize_filters_wildcard_and_empty_list_equivalent(self) -> None:
        """``"*"`` and an empty list both mean "every schema in this db"."""
        wildcard = normalize_filters({"^db$": "*"}, False)
        empty = normalize_filters({"^db$": []}, False)
        assert wildcard == empty == ["^db\\..*$"]


class TestNormalizeFiltersSubstringRegression:
    """Regression tests for the substring-match bug (BLDX/APP-1014).

    Previously ``normalize_filters`` emitted unanchored ``db\\.*`` segments,
    which when applied via PostgreSQL POSIX ``~`` (substring match) would
    match any target string containing ``db`` followed by zero literal dots
    — e.g. excluding ``{"^dev$": []}`` would incorrectly drop a schema named
    ``atlan_dev`` because the substring ``dev`` appears at the end.

    These tests pin the new anchored ``^db\\..*$`` shape so the bug cannot
    silently regress.
    """

    def test_empty_schemas_does_not_substring_match(self) -> None:
        # Mirrors the exact failure from the redshift v3 crawler.
        _, exc = prepare_filters("", '{"^dev$": []}')
        assert exc == "^dev\\..*$"
        # The whole point: must NOT match a string whose schema *ends* with "dev".
        assert re.search(exc, "wide_world_importers.atlan_dev") is None
        # And must still match a target whose database actually IS "dev".
        assert re.search(exc, "dev.public") is not None
        assert re.search(exc, "dev.atlan_test_schema") is not None

    def test_atlan_trial_does_not_substring_match(self) -> None:
        _, exc = prepare_filters("", '{"^atlan_trial$": []}')
        assert exc == "^atlan_trial\\..*$"
        assert re.search(exc, "xyz.atlan_trial_archive") is None
        assert re.search(exc, "wide_world_importers.atlan_trial_old") is None
        # Database literally named atlan_trial — should match.
        assert re.search(exc, "atlan_trial.public") is not None

    def test_explicit_schema_is_exact(self) -> None:
        _, exc = prepare_filters("", '{"^db$": ["^schema$"]}')
        assert exc == "^db\\.schema$"
        assert re.search(exc, "db.schema") is not None
        # Substring siblings must not match.
        assert re.search(exc, "db.schema_extra") is None
        assert re.search(exc, "other_db.schema") is None
        assert re.search(exc, "prefix.db.schema") is None

    def test_wildcard_and_empty_list_produce_same_regex(self) -> None:
        _, exc_wildcard = prepare_filters("", '{"^db$": "*"}')
        _, exc_empty = prepare_filters("", '{"^db$": []}')
        assert exc_wildcard == exc_empty == "^db\\..*$"

    def test_empty_dict_preserves_defaults(self) -> None:
        # Empty dict input → callers fall back to ``.*`` (include) / ``^$`` (exclude).
        inc, exc = prepare_filters("{}", "{}")
        assert inc == ".*"
        assert exc == "^$"
        # And ``normalize_filters`` itself returns an empty list for empty input.
        assert normalize_filters({}, True) == []
        assert normalize_filters({}, False) == []

    def test_customer_shape_redshift_regression(self) -> None:
        """The exact filter shape that broke the redshift v3 crawler in prod.

        Customer config: ``{"^atlan_trial$":[],"^dev$":[]}``. This silently
        dropped schema ``atlan_dev`` (40 tables, 511 cols) because the old
        unanchored regex ``dev\\.*|atlan_trial\\.*`` substring-matched it.
        """
        _, exc = prepare_filters("", '{"^atlan_trial$": [], "^dev$": []}')
        # No substring leakage from either prefix.
        assert re.search(exc, "wide_world_importers.atlan_dev") is None
        assert re.search(exc, "wide_world_importers.atlan_trial_old") is None
        # Real matches still work.
        assert re.search(exc, "dev.public") is not None
        assert re.search(exc, "atlan_trial.foo") is not None


_INCLUDE = {"empty_default": "'.*'", "require_wildcard_schema": False}
_EXCLUDE = {"empty_default": "'^$'", "require_wildcard_schema": True}


class TestExtractDatabaseNamesFromIncludeRegex:
    @pytest.mark.parametrize(
        ("normalized_regex", "expected"),
        [
            pytest.param(
                "dev\\.external_schema$|wide_world_importers\\.bronze_sales$",
                "'^(dev|wide_world_importers)$'",
                id="multiple_databases",
            ),
            pytest.param(
                "dev\\.external_schema$|wide_world_importers\\.bronze_sales$|test-db\\.schema_name$",
                "'^(dev|test-db|wide_world_importers)$'",
                id="multiple_databases_with_special_characters",
            ),
            pytest.param(
                "dev\\.*|wide_world_importers\\.*",
                "'^(dev|wide_world_importers)$'",
                id="wildcard_schemas",
            ),
            pytest.param(
                "test_db\\.schema_name$", "'^(test_db)$'", id="single_database"
            ),
            pytest.param("", "'.*'", id="empty_input"),
            pytest.param(None, "'.*'", id="none_input"),
            pytest.param(123, "'.*'", id="non_string_input"),
            pytest.param("|||", "'.*'", id="empty_patterns"),
            pytest.param(
                "   |  db1\\.schema1  |  ", "'^(db1)$'", id="whitespace_patterns"
            ),
            # 123db is rejected (leading digit); db-2 is accepted.
            pytest.param(
                "123db\\.schema1|db-2\\.schema2|valid_db\\.schema3",
                "'^(db-2|valid_db)$'",
                id="invalid_database_names",
            ),
            pytest.param(
                "db@test\\.schema1|db#test\\.schema2|db_test\\.schema3|db$test\\.schema4",
                "'^(db$test|db_test)$'",
                id="special_characters",
            ),
            # .* and ^$ are excluded.
            pytest.param(
                ".*\\.schema1|^$\\.schema2|db1\\.schema3",
                "'^(db1)$'",
                id="dot_patterns",
            ),
            pytest.param(
                "_test_db\\.schema1|test_db_\\.schema2|_test_db_\\.schema3",
                "'^(_test_db|_test_db_|test_db_)$'",
                id="underscore_names",
            ),
            pytest.param(
                "TestDB\\.schema1|test_db\\.schema2|TEST_DB\\.schema3",
                "'^(TEST_DB|TestDB|test_db)$'",
                id="mixed_case",
            ),
            pytest.param(
                "db1\\.schema1|db_2\\.schema2|db3_test\\.schema3",
                "'^(db1|db3_test|db_2)$'",
                id="numbers_in_names",
            ),
            pytest.param(
                "dev\\.external_schema$|wide_world_importers\\.bronze_sales$|test_db\\.*|prod\\.schema1$",
                "'^(dev|prod|test_db|wide_world_importers)$'",
                id="complex_patterns",
            ),
            pytest.param(
                "db1\\.schema1|db1\\.schema2|db2\\.schema3|db1\\.schema4",
                "'^(db1|db2)$'",
                id="duplicate_names",
            ),
            pytest.param(
                "db1\\.|db2\\.schema2|\\..*|db3",
                "'^(db1|db2|db3)$'",
                id="malformed_patterns",
            ),
            pytest.param("^$", "'.*'", id="caret_dollar_pattern"),
            pytest.param(".*", "'.*'", id="dot_star_pattern"),
        ],
    )
    def test_extract(self, normalized_regex: object, expected: str) -> None:
        result = extract_database_names_from_regex_common(
            normalized_regex=normalized_regex,  # type: ignore[arg-type]
            **_INCLUDE,
        )
        assert result == expected

    @pytest.mark.parametrize(
        ("normalized_regex", "invalid_name", "expected"),
        [
            pytest.param(
                "123db\\.schema1|valid_db\\.schema2",
                "123db",
                "'^(valid_db)$'",
                id="leading_digit",
            ),
            pytest.param(
                "db1\\.schema1|invalid^pattern|db2\\.schema2",
                "invalid^pattern",
                "'^(db1|db2)$'",
                id="caret_in_name",
            ),
        ],
    )
    @patch("application_sdk.common.sql_filters.logger")
    def test_logs_warning_for_invalid_name(
        self, mock_logger, normalized_regex: str, invalid_name: str, expected: str
    ) -> None:
        result = extract_database_names_from_regex_common(
            normalized_regex=normalized_regex, **_INCLUDE
        )
        mock_logger.warning.assert_called_with(
            "Invalid database name format: %s", invalid_name
        )
        assert result == expected

    @patch("application_sdk.common.sql_filters.logger")
    def test_logs_no_error_for_valid_input(self, mock_logger) -> None:
        result = extract_database_names_from_regex_common(
            normalized_regex="db1\\.schema1", **_INCLUDE
        )
        mock_logger.error.assert_not_called()
        assert result == "'^(db1)$'"


class TestExtractDatabaseNamesFromExcludeRegex:
    @pytest.mark.parametrize(
        ("normalized_regex", "expected"),
        [
            # Specific schemas yield no database names: only wildcards do.
            pytest.param(
                "dev\\.external_schema$|wide_world_importers\\.bronze_sales$",
                "'^$'",
                id="specific_schemas",
            ),
            pytest.param(
                "dev\\.*|wide_world_importers\\.*",
                "'^(dev|wide_world_importers)$'",
                id="wildcard_schemas",
            ),
            pytest.param(
                "dev\\.external_schema$|wide_world_importers\\.*|test_db\\.schema1$",
                "'^(wide_world_importers)$'",
                id="mixed_patterns",
            ),
            pytest.param("", "'^$'", id="empty_input"),
            pytest.param(None, "'^$'", id="none_input"),
            pytest.param(123, "'^$'", id="non_string_input"),
            pytest.param("|||", "'^$'", id="empty_patterns"),
            pytest.param("   |  db1\\.*  |  ", "'^(db1)$'", id="whitespace_patterns"),
            pytest.param(
                "123db\\.*|db-2\\.*|valid_db\\.*",
                "'^(db-2|valid_db)$'",
                id="invalid_database_names",
            ),
            pytest.param(
                "db@test\\.*|db#test\\.*|db_test\\.*",
                "'^(db_test)$'",
                id="special_characters",
            ),
            pytest.param(".*\\.*|^$\\.*|db1\\.*", "'^(db1)$'", id="dot_patterns"),
            pytest.param(
                "_test_db\\.*|test_db_\\.*|_test_db_\\.*",
                "'^(_test_db|_test_db_|test_db_)$'",
                id="underscore_names",
            ),
            pytest.param(
                "TestDB\\.*|test_db\\.*|TEST_DB\\.*",
                "'^(TEST_DB|TestDB|test_db)$'",
                id="mixed_case",
            ),
            pytest.param(
                "db1\\.*|db_2\\.*|db3_test\\.*",
                "'^(db1|db3_test|db_2)$'",
                id="numbers_in_names",
            ),
            pytest.param(
                "dev\\.external_schema$|wide_world_importers\\.*|test_db\\.*|prod\\.schema1$",
                "'^(test_db|wide_world_importers)$'",
                id="complex_patterns",
            ),
            pytest.param(
                "db1\\.*|db1\\.*|db2\\.*|db1\\.*", "'^(db1|db2)$'", id="duplicate_names"
            ),
            pytest.param(
                "db1\\.|db2\\.*|\\..*|db3\\.*",
                "'^(db2|db3)$'",
                id="malformed_patterns",
            ),
            pytest.param("^$", "'^$'", id="caret_dollar_pattern"),
            pytest.param(".*", "'.*'", id="dot_star_pattern"),
            pytest.param(
                "db1\\.schema1|db2\\.*|db3", "'^(db2)$'", id="incomplete_patterns"
            ),
        ],
    )
    def test_extract(self, normalized_regex: object, expected: str) -> None:
        result = extract_database_names_from_regex_common(
            normalized_regex=normalized_regex,  # type: ignore[arg-type]
            **_EXCLUDE,
        )
        assert result == expected

    @pytest.mark.parametrize(
        ("normalized_regex", "invalid_name", "expected"),
        [
            pytest.param(
                "123db\\.*|valid_db\\.*", "123db", "'^(valid_db)$'", id="leading_digit"
            ),
            pytest.param(
                "db1\\.*|invalid-pattern|db2\\.*",
                "invalid-pattern",
                "'^(db1|db2)$'",
                id="no_schema_separator",
            ),
        ],
    )
    @patch("application_sdk.common.sql_filters.logger")
    def test_logs_warning_for_invalid_name(
        self, mock_logger, normalized_regex: str, invalid_name: str, expected: str
    ) -> None:
        result = extract_database_names_from_regex_common(
            normalized_regex=normalized_regex, **_EXCLUDE
        )
        mock_logger.warning.assert_called_with(
            "Invalid database name format: %s", invalid_name
        )
        assert result == expected

    @patch("application_sdk.common.sql_filters.logger")
    def test_logs_no_error_for_valid_input(self, mock_logger) -> None:
        result = extract_database_names_from_regex_common(
            normalized_regex="db1\\.*", **_EXCLUDE
        )
        mock_logger.error.assert_not_called()
        assert result == "'^(db1)$'"


def test_read_sql_files_with_multiple_files(tmp_path: Path):
    """Test read_sql_files with multiple SQL files in different directories."""
    mock_files = {
        os.path.join("queries", "extraction", "table.sql"): "SELECT * FROM tables;",
        os.path.join("queries", "schema.sql"): "SELECT * FROM schemas;",
        os.path.join("queries", "views.sql"): "SELECT * FROM views;",
    }

    expected_result = {
        "TABLE": "SELECT * FROM tables;",
        "SCHEMA": "SELECT * FROM schemas;",
        "VIEWS": "SELECT * FROM views;",
    }

    with (
        patch("glob.glob") as mock_glob,
        patch("builtins.open", new_callable=mock_open) as mock_file_open,
    ):
        # Configure glob to return our mock files
        mock_glob.return_value = [
            os.path.join("/mock/path", file_path) for file_path in mock_files
        ]

        # Configure file open to return different content for different files
        mock_file = mock_file_open.return_value
        mock_file.read.side_effect = list(mock_files.values())

        result = read_sql_files("/mock/path")

        # Verify the results
        assert result == expected_result

        # Verify glob was called correctly
        mock_glob.assert_called_once_with(
            os.path.join("/mock/path", "**/*.sql"), recursive=True
        )

        # Verify files were opened
        assert mock_file_open.call_count == len(mock_files)


def test_read_sql_files_with_empty_directory():
    """Test read_sql_files when no SQL files are found."""
    with (
        patch("glob.glob", return_value=[]),
    ):
        result = read_sql_files("/mock/path")
        assert result == {}


def test_read_sql_files_with_whitespace():
    """Test read_sql_files handles whitespace in SQL content correctly."""
    sql_content = """
    SELECT *
    FROM tables
    WHERE id > 0;
    """

    expected_content = "SELECT *\n    FROM tables\n    WHERE id > 0;"

    with (
        patch("glob.glob") as mock_glob,
        patch("builtins.open", mock_open(read_data=sql_content)),
    ):
        mock_glob.return_value = ["/mock/path/queries/test.sql"]

        result = read_sql_files("/mock/path")
        assert result == {"TEST": expected_content.strip()}


def test_read_sql_files_case_sensitivity():
    """Test read_sql_files handles file names with different cases correctly."""
    mock_files = {
        os.path.join("queries", "UPPER.SQL"): "upper case",
        os.path.join("queries", "lower.sql"): "lower case",
        os.path.join("queries", "Mixed.Sql"): "mixed case",
    }

    expected_result = {
        "UPPER": "upper case",
        "LOWER": "lower case",
        "MIXED": "mixed case",
    }

    with (
        patch("glob.glob") as mock_glob,
        patch("builtins.open", new_callable=mock_open) as mock_file_open,
    ):
        mock_glob.return_value = [
            os.path.join("/mock/path", file_path) for file_path in mock_files
        ]

        mock_file = mock_file_open.return_value
        mock_file.read.side_effect = list(mock_files.values())

        result = read_sql_files("/mock/path")
        assert result == expected_result


def test_read_sql_files_strips_only_the_extension(tmp_path: Path) -> None:
    """Only the trailing ``.sql`` is removed, so a ``.sql`` earlier in the name
    neither changes the key nor lets one file overwrite another's query."""
    (tmp_path / "fetch_views.sql").write_text("SELECT generic", encoding="utf-8")
    (tmp_path / "mssql").mkdir()
    (tmp_path / "mssql" / "fetch.sql_views.sql").write_text(
        "SELECT mssql", encoding="utf-8"
    )
    (tmp_path / "extract_table.sqlserver.sql").write_text(
        "SELECT sqlserver", encoding="utf-8"
    )

    assert read_sql_files(str(tmp_path)) == {
        "FETCH_VIEWS": "SELECT generic",
        "FETCH.SQL_VIEWS": "SELECT mssql",
        "EXTRACT_TABLE.SQLSERVER": "SELECT sqlserver",
    }


class TestParseFilterInput:
    """Test the parse_filter_input function with various inputs."""

    def test_empty_inputs(self) -> None:
        """Test empty and None inputs return empty dict."""
        assert parse_filter_input(None) == {}
        assert parse_filter_input("") == {}
        assert parse_filter_input("   ") == {}
        assert parse_filter_input("{}") == {}

    def test_dict_inputs(self) -> None:
        """Test dict inputs are returned as-is."""
        test_dict = {"^db$": ["^schema$"]}
        assert parse_filter_input(test_dict) == test_dict
        assert parse_filter_input({}) == {}

    def test_valid_json_strings(self) -> None:
        """Test valid JSON strings are parsed correctly."""
        assert parse_filter_input('{"^db$": ["^schema$"]}') == {"^db$": ["^schema$"]}
        assert parse_filter_input('{"db1": ["s1", "s2"]}') == {"db1": ["s1", "s2"]}

    def test_invalid_json_strings(self) -> None:
        """Test invalid JSON strings raise InvalidSqlFilterError."""

        with pytest.raises(InvalidSqlFilterError) as exc_info:
            parse_filter_input("invalid json")
        assert exc_info.value.code == "INVALID_INPUT_SQL_FILTER_JSON"

        with pytest.raises(InvalidSqlFilterError):
            parse_filter_input('{"invalid": }')

        with pytest.raises(InvalidSqlFilterError):
            parse_filter_input("not json at all")


_KEY = "workflow_file_upload/abc123.csv"
_DOWNLOAD = "application_sdk.storage.ops.download_file_chunked"


@pytest.fixture
def _private_base(tmp_path, monkeypatch) -> Path:
    """Redirect TEMPORARY_PATH to tmp_path; the private per-call
    directories' base is then ``tmp_path/credential_files``."""
    from application_sdk.testing.fixtures import _redirect_temporary_path

    _redirect_temporary_path(monkeypatch, str(tmp_path))
    return tmp_path / "credential_files"


def _assert_private_upload_path(result: str, base: Path, name: str = "abc123.csv"):
    """*result* is ``<base>/<a new dir of its own>/<name>``."""
    path = Path(result)
    assert path.name == name
    assert path.parent.parent == base
    assert path.parent != base


class TestDownloadFileFromUploadResponse:
    """download_file_from_upload_response accepts every shape the upload route yields."""

    @pytest.fixture(autouse=True)
    def _isolated_private_base(self, _private_base) -> None:
        """No test here writes under the real TEMPORARY_PATH."""

    @patch(_DOWNLOAD)
    async def test_download_with_dict_input(self, mock_download, _private_base) -> None:
        result = await download_file_from_upload_response({"key": _KEY, "id": "abc"})

        mock_download.assert_called_once()
        assert mock_download.call_args[1]["key"] == _KEY
        _assert_private_upload_path(result, _private_base)

    @patch(_DOWNLOAD)
    async def test_download_with_string_input(
        self, mock_download, _private_base
    ) -> None:
        result = await download_file_from_upload_response(json.dumps({"key": _KEY}))

        assert mock_download.call_args[1]["key"] == _KEY
        _assert_private_upload_path(result, _private_base)

    @patch(_DOWNLOAD)
    async def test_download_with_handler_file_upload_response(
        self, mock_download, _private_base
    ) -> None:
        """The handler's own return type was rejected with ResponseTypeError (FND-4692)."""
        response = FileUploadResponse(
            id="abc123", key=_KEY, raw_name="original.csv", is_uploaded=True
        )

        result = await download_file_from_upload_response(response)

        assert mock_download.call_args[1]["key"] == _KEY
        _assert_private_upload_path(result, _private_base)

    @patch(_DOWNLOAD)
    async def test_download_with_handler_response_parsed_from_wire(
        self, mock_download
    ) -> None:
        """A typed caller validating the route's camelCase JSON gets the same key."""
        wire = FileUploadResponse(key=_KEY).model_dump(by_alias=True)
        response = FileUploadResponse.model_validate(wire)

        await download_file_from_upload_response(response)

        assert mock_download.call_args[1]["key"] == _KEY

    @patch(_DOWNLOAD)
    async def test_download_with_deprecated_v2_file_upload_response(
        self, mock_download
    ) -> None:
        from application_sdk.server.fastapi.models import (
            FileUploadResponse as V2FileUploadResponse,
        )

        with pytest.warns(DeprecationWarning, match="FileUploadResponse"):
            response = V2FileUploadResponse(
                id="abc123",
                version="abc12345",
                isActive=True,
                createdAt=1000,
                updatedAt=1000,
                fileName="abc123.csv",
                rawName="original.csv",
                key=_KEY,
                extension=".csv",
                contentType="text/csv",
                fileSize=100,
                isEncrypted=False,
                redirectUrl="",
                isUploaded=True,
                uploadedAt="2024-01-01T00:00:00Z",
                isArchived=False,
            )

        await download_file_from_upload_response(response)

        assert mock_download.call_args[1]["key"] == _KEY

    async def test_model_without_key_field_is_a_type_error(self) -> None:
        class NotAnUpload(BaseModel):
            id: str = "abc"

        with pytest.raises(ResponseTypeError):
            await download_file_from_upload_response(NotAnUpload())

    async def test_handler_response_with_unset_key_is_missing_key(self) -> None:
        """The handler model defaults ``key`` to "" — that is a missing key."""
        with pytest.raises(ResponseKeyMissingError):
            await download_file_from_upload_response(FileUploadResponse(id="abc"))

    @pytest.mark.parametrize(
        "response",
        [
            FileUploadResponse(id="abc").model_dump(by_alias=True),
            json.dumps(FileUploadResponse(id="abc").model_dump(by_alias=True)),
            {"key": None},
        ],
        ids=["dict", "json", "null-key"],
    )
    async def test_serialised_response_with_empty_key_is_missing_key(
        self, response: dict | str
    ) -> None:
        """The dict/JSON form of an unset handler key must not reach the store."""
        with patch(_DOWNLOAD) as mock_download:
            with pytest.raises(ResponseKeyMissingError):
                await download_file_from_upload_response(response)
        mock_download.assert_not_called()

    async def test_download_missing_key_error(self) -> None:
        with pytest.raises(ResponseKeyMissingError):
            await download_file_from_upload_response({"id": "abc123"})

    async def test_download_invalid_json_error(self) -> None:
        with pytest.raises(JsonParseError):
            await download_file_from_upload_response("not valid json")

    async def test_unsupported_type_is_a_type_error(self) -> None:
        with pytest.raises(ResponseTypeError):
            await download_file_from_upload_response(42)  # type: ignore[arg-type]

    @patch(_DOWNLOAD)
    async def test_download_error_propagation(self, mock_download) -> None:
        mock_download.side_effect = Exception("Download failed")

        with pytest.raises(Exception, match="Download failed"):
            await download_file_from_upload_response({"key": _KEY})

    def test_common_utils_file_upload_response_is_a_deprecated_reexport(self) -> None:
        """The v2 class was importable from here; it stays so, with a warning."""
        import application_sdk.common.utils as common_utils
        from application_sdk.server.fastapi import models as v2_models

        with pytest.warns(
            DeprecationWarning, match="handler.contracts.FileUploadResponse"
        ):
            reexported = common_utils.FileUploadResponse
        assert reexported is v2_models.FileUploadResponse


class TestDownloadFileFromUploadResponseRunLifecycle:
    """FND-5624: the file is the run's, not a shared fixed path under TEMPORARY_PATH."""

    @pytest.fixture(autouse=True)
    def _forget_tracked_runs(self):
        """No test's registered directories leak into the next one's run."""
        from application_sdk.execution._temporal import run_scope

        yield
        with run_scope._credential_dirs_lock:
            run_scope._credential_dirs_by_run.clear()
            run_scope._on_removed.clear()

    @patch(_DOWNLOAD)
    async def test_a_failed_download_leaves_nothing_behind(
        self, mock_download, _private_base
    ) -> None:
        mock_download.side_effect = RuntimeError("store unreachable")
        with pytest.raises(RuntimeError, match="store unreachable"):
            await download_file_from_upload_response({"key": _KEY})
        assert os.listdir(_private_base) == []

    @pytest.mark.parametrize(
        ("key", "name"),
        [
            ("workflow_file_upload/../../etc/passwd", "passwd"),
            ("workflow_file_upload/..", "upload"),
            ("workflow_file_upload/", "upload"),
            ("abc123", "abc123"),
        ],
    )
    @patch(_DOWNLOAD)
    async def test_the_file_never_lands_outside_its_private_dir(
        self, mock_download, key, name, _private_base
    ) -> None:
        """Before, the key was joined onto TEMPORARY_PATH as a path."""
        result = await download_file_from_upload_response({"key": key})
        _assert_private_upload_path(result, _private_base, name)

    async def test_two_runs_get_distinct_paths_each_removed_by_its_runs_cleanup(
        self, _private_base
    ) -> None:
        import obstore
        from obstore.store import MemoryStore

        from application_sdk.execution._temporal import run_scope
        from application_sdk.infrastructure.context import (
            InfrastructureContext,
            set_infrastructure,
        )

        store = MemoryStore()
        obstore.put(store, _KEY, b"a,b\n1,2\n")
        set_infrastructure(InfrastructureContext(storage=store))  # type: ignore[arg-type]
        run_a = ("example-workflow", "run-a")
        run_b = ("example-workflow", "run-b")

        with patch.object(run_scope, "_current_run_key", return_value=run_a):
            path_a = await download_file_from_upload_response({"key": _KEY})
        with patch.object(run_scope, "_current_run_key", return_value=run_b):
            path_b = await download_file_from_upload_response({"key": _KEY})

        assert path_a != path_b
        for path in (path_a, path_b):
            _assert_private_upload_path(path, _private_base)
            assert open(path, "rb").read() == b"a,b\n1,2\n"
            if os.name == "posix":
                assert os.stat(path).st_mode & 0o777 == 0o600
                assert os.stat(os.path.dirname(path)).st_mode & 0o777 == 0o700

        assert await run_scope._remove_run_credential_dirs(run_a) == {
            os.path.dirname(path_a): True
        }
        assert not os.path.lexists(path_a)
        assert os.path.exists(path_b)

        assert await run_scope._remove_run_credential_dirs(run_b) == {
            os.path.dirname(path_b): True
        }
        assert not os.path.lexists(path_b)

    async def test_every_attempt_of_a_run_gets_the_same_path_and_resumes(
        self, _private_base
    ) -> None:
        """A failed attempt leaves its part file for the retry to resume."""
        from application_sdk.common._listing import PARTIAL_DIRNAME
        from application_sdk.execution._temporal import run_scope

        seen_parts: list[bool] = []

        async def interrupted_then_complete(*, key: str, local_path: str) -> None:
            part = Path(local_path).parent / PARTIAL_DIRNAME / "abc123.csv.part"
            seen_parts.append(part.exists())
            if not seen_parts[1:]:
                part.parent.mkdir()
                part.write_bytes(b"first chunk")
                raise RuntimeError("connection reset")
            Path(local_path).write_bytes(b"whole file")

        run = ("example-workflow", "run-a")
        with (
            patch.object(run_scope, "_current_run_key", return_value=run),
            patch(_DOWNLOAD, side_effect=interrupted_then_complete) as mock_download,
        ):
            with pytest.raises(RuntimeError, match="connection reset"):
                await download_file_from_upload_response({"key": _KEY})
            path = await download_file_from_upload_response({"key": _KEY})

        assert seen_parts == [False, True]
        first, second = (c.kwargs["local_path"] for c in mock_download.call_args_list)
        assert first == second == path
        _assert_private_upload_path(path, _private_base)
        if os.name == "posix":
            assert os.stat(os.path.dirname(path)).st_mode & 0o777 == 0o700

        assert await run_scope._remove_run_credential_dirs(run) == {
            os.path.dirname(path): True
        }
        assert not os.path.lexists(os.path.dirname(path))

    @pytest.mark.skipif(
        os.name != "posix", reason="symlinks need privileges on Windows"
    )
    async def test_a_planted_symlink_at_the_run_dir_is_refused(
        self, _private_base, tmp_path_factory
    ) -> None:
        from application_sdk.execution._temporal import run_scope

        run = ("example-workflow", "run-a")
        with patch.object(run_scope, "_current_run_key", return_value=run):
            with patch(_DOWNLOAD):
                path = await download_file_from_upload_response({"key": _KEY})
        upload_dir = os.path.dirname(path)
        await run_scope._remove_run_credential_dirs(run)
        os.symlink(tmp_path_factory.mktemp("elsewhere"), upload_dir)

        with patch.object(run_scope, "_current_run_key", return_value=run):
            with patch(_DOWNLOAD) as mock_download:
                with pytest.raises(PermissionError):
                    await download_file_from_upload_response({"key": _KEY})
        mock_download.assert_not_called()

    @pytest.mark.skipif(os.name != "posix", reason="POSIX ownership and modes")
    async def test_a_base_others_can_write_to_is_tightened(self, _private_base) -> None:
        """Another user who could write to the base could swap the
        predictable directory for a symlink (lens F-0d008e)."""
        from application_sdk.execution._temporal import run_scope

        base = _private_base
        base.mkdir()
        os.chmod(base, 0o777)

        run = ("example-workflow", "run-a")
        with patch.object(run_scope, "_current_run_key", return_value=run):
            with patch(_DOWNLOAD):
                await download_file_from_upload_response({"key": _KEY})
        assert os.stat(base).st_mode & 0o777 == 0o755
        await run_scope._remove_run_credential_dirs(run)

    @pytest.mark.skipif(
        os.name != "posix", reason="symlinks need privileges on Windows"
    )
    async def test_a_symlinked_base_is_used_by_its_real_path(
        self, _private_base, tmp_path_factory
    ) -> None:
        """Later operations use the resolved base, so swapping the symlink
        after the check cannot redirect the download."""
        from application_sdk.execution._temporal import run_scope

        target = tmp_path_factory.mktemp("real-base")
        os.symlink(target, _private_base)

        run = ("example-workflow", "run-a")
        with patch.object(run_scope, "_current_run_key", return_value=run):
            with patch(_DOWNLOAD):
                path = await download_file_from_upload_response({"key": _KEY})
        assert Path(path).parent.parent == Path(os.path.realpath(target))

    @pytest.mark.skipif(os.name != "posix", reason="POSIX ownership and modes")
    async def test_an_ancestor_others_can_rename_in_falls_back_to_a_per_call_dir(
        self, _private_base, monkeypatch
    ) -> None:
        """A world-writable, non-sticky ancestor lets another user swap the
        base (lens F-d5db52): warn once, and download into a private per-call
        directory under the system temp dir instead of refusing."""
        import tempfile

        from application_sdk.credentials import utils as credential_utils
        from application_sdk.execution._temporal import run_scope
        from application_sdk.testing.fixtures import _redirect_temporary_path

        shared = _private_base.parent / "shared"
        shared.mkdir()
        os.chmod(shared, 0o777)
        _redirect_temporary_path(monkeypatch, str(shared))
        system_tmp = _private_base.parent / "system-tmp"
        system_tmp.mkdir()
        monkeypatch.setattr(tempfile, "tempdir", str(system_tmp))

        run = ("example-workflow", "run-a")
        with (
            patch.object(run_scope, "_current_run_key", return_value=run),
            patch.object(credential_utils.logger, "warning") as warning,
            patch(_DOWNLOAD),
        ):
            first = await download_file_from_upload_response({"key": _KEY})
            second = await download_file_from_upload_response({"key": _KEY})

        assert first != second
        for path in (first, second):
            _assert_private_upload_path(path, system_tmp)
            assert os.stat(os.path.dirname(path)).st_mode & 0o777 == 0o700
        assert warning.call_count == 1
        assert os.listdir(shared / "credential_files") == []

    async def test_the_dir_is_tracked_before_it_is_made(self, _private_base) -> None:
        """A cancellation while the directory is being made cannot strand it
        outside the run's cleanup (lens F-12df3f)."""
        import asyncio

        from application_sdk.credentials import utils as credential_utils
        from application_sdk.execution._temporal import run_scope

        run = ("example-workflow", "run-a")

        def made_then_cancelled(path: str) -> None:
            os.mkdir(path, 0o700)
            raise asyncio.CancelledError

        with (
            patch.object(run_scope, "_current_run_key", return_value=run),
            patch.object(credential_utils, "_make_run_upload_dir", made_then_cancelled),
            patch(_DOWNLOAD) as mock_download,
        ):
            with pytest.raises(asyncio.CancelledError):
                await download_file_from_upload_response({"key": _KEY})
        mock_download.assert_not_called()
        [upload_dir] = os.listdir(_private_base)

        assert await run_scope._remove_run_credential_dirs(run) == {
            str(_private_base / upload_dir): True
        }
        assert os.listdir(_private_base) == []
