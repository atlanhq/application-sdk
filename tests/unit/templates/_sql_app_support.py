"""Shared fake client, concrete SqlApp and task-input factories for the SqlApp tests.

The ``test_sql_app*.py`` modules (core, storage paths, prime auth, prime
failures, mapper output) all build on these; keeping them here lets each area
live in its own file.
"""

from __future__ import annotations

from typing import Any, ClassVar
from unittest.mock import AsyncMock

import msgspec
import pytest

from application_sdk.templates.contracts.sql_metadata import (
    TransformInput,
)
from application_sdk.templates.sql_app import SqlApp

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


@pytest.fixture(name="app")
def app_fixture():
    """The ``app`` fixture: a fresh ``TestSqlApp``. Import ``app_fixture`` to use it."""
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


def _seed_raw(tmp_path, entity_type: str, records: list[dict]) -> None:
    """Helper: write raw/<entity>/records.json so transform_* has input."""
    raw_dir = tmp_path / "raw" / entity_type
    raw_dir.mkdir(parents=True)
    raw_file = raw_dir / "records.json"
    raw_file.write_text(
        "\n".join(msgspec.json.encode(r).decode() for r in records) + "\n"
    )
