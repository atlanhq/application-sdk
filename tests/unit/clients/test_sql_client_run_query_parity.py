"""``BaseSQLClient.run_query`` and ``AsyncBaseSQLClient.run_query`` agree.

An app picks one through ``sql_client_class``. Swapping it must not change the
row keys the SQL templates read (``row.get("database_name")``) or the type a
driver failure reaches the activity's error mapping as. Each test runs the same
fake DBAPI cursor through both clients, on both cursor modes, and compares.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Sequence
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from application_sdk.clients.sql import AsyncBaseSQLClient, BaseSQLClient
from application_sdk.clients.sql_errors import (
    SqlDuplicateColumnError,
    SqlPandasResultError,
)


class _FakeCursor:
    """A DBAPI cursor: PEP 249 7-tuple descriptions and one batch of rows.

    ``fetch_error`` makes the first fetch raise it, as a driver would on a
    connection dropped mid-read.
    """

    def __init__(
        self,
        columns: Sequence[str],
        rows: list[tuple[Any, ...]],
        fetch_error: Exception | None = None,
    ) -> None:
        self.description = [
            (name, None, None, None, None, None, None) for name in columns
        ]
        self._batches = [rows, []]
        self._fetch_error = fetch_error

    def fetchmany(self, size: int) -> list[tuple[Any, ...]]:
        if self._fetch_error is not None:
            raise self._fetch_error
        return self._batches.pop(0)


def _sync_client(
    cursor: _FakeCursor, server_side: bool, connect_error: Exception | None
) -> BaseSQLClient:
    """A sync client whose engine executes into ``cursor``.

    The engine is a plain double, not a SQLAlchemy ``Engine``, so no cancel
    listener is attached; connect, execute and fetch still run on the SDK's
    worker threads as in production.
    """
    result = MagicMock()
    result.cursor = cursor
    result.fetchmany = cursor.fetchmany
    connection = MagicMock()
    connection.execute.return_value = result
    connection.execution_options.return_value = connection
    engine = MagicMock()
    if connect_error is not None:
        engine.connect.side_effect = connect_error
    else:
        engine.connect.return_value = connection
    client = BaseSQLClient()
    client.engine = engine
    client.use_server_side_cursor = server_side
    return client


def _async_client(
    cursor: _FakeCursor, server_side: bool, connect_error: Exception | None
) -> AsyncBaseSQLClient:
    """An async client whose engine executes into ``cursor``.

    ``keys()`` reports the description's names in source case, as
    SQLAlchemy's ``Result.keys()`` does.
    """
    result = MagicMock()
    result.keys.side_effect = lambda: [entry[0] for entry in cursor.description]
    result.cursor = cursor

    async def _fetchmany(size: int) -> list[tuple[Any, ...]]:
        return cursor.fetchmany(size)

    result.fetchmany = _fetchmany
    connection = MagicMock()
    connection.execute = AsyncMock(return_value=result)
    connection.stream = AsyncMock(return_value=result)
    connection.execution_options = AsyncMock(return_value=connection)

    class _Connect:
        async def __aenter__(self) -> MagicMock:
            if connect_error is not None:
                raise connect_error
            return connection

        async def __aexit__(self, *exc: object) -> None:
            return None

    engine = MagicMock()
    engine.connect = MagicMock(side_effect=lambda: _Connect())
    client = AsyncBaseSQLClient()
    client.engine = engine
    client.use_server_side_cursor = server_side
    return client


_Factory = Callable[[_FakeCursor, bool, "Exception | None"], BaseSQLClient]

CLIENTS = pytest.mark.parametrize(
    "make_client",
    [
        pytest.param(_sync_client, id="sync"),
        pytest.param(_async_client, id="async"),
    ],
)
CURSOR_MODES = pytest.mark.parametrize(
    "server_side", [False, True], ids=["client-cursor", "server-cursor"]
)


async def _rows(
    make_client: _Factory,
    cursor: _FakeCursor,
    server_side: bool,
    connect_error: Exception | None = None,
) -> list[dict[str, Any]]:
    client = make_client(cursor, server_side, connect_error)
    return [row async for batch in client.run_query("SELECT 1") for row in batch]


@CLIENTS
@CURSOR_MODES
async def test_rows_are_keyed_by_lower_cased_column_names(
    make_client: _Factory, server_side: bool
) -> None:
    """A source that reports upper- or mixed-case identifiers still yields
    the lower-case keys the SQL templates read rows by."""
    cursor = _FakeCursor(
        ["DATABASE_NAME", "Schema_Name", "table_name"], [("db", "sch", "tbl")]
    )

    rows = await _rows(make_client, cursor, server_side)

    assert rows == [{"database_name": "db", "schema_name": "sch", "table_name": "tbl"}]


@CLIENTS
@CURSOR_MODES
async def test_names_equal_once_lower_cased_are_duplicates(
    make_client: _Factory, server_side: bool
) -> None:
    """``Id`` and ``ID`` key the same dict entry in both clients, so both
    refuse the result instead of dropping one value."""
    cursor = _FakeCursor(["Id", "ID"], [(1, 2)])

    with pytest.raises(SqlDuplicateColumnError) as exc_info:
        await _rows(make_client, cursor, server_side)

    assert exc_info.value.duplicate_columns == ("id",)
    assert exc_info.value.effective_retryable is False


@CLIENTS
@CURSOR_MODES
@pytest.mark.parametrize("stage", ["connect", "fetch"])
async def test_a_driver_error_is_wrapped_identically(
    make_client: _Factory, server_side: bool, stage: str
) -> None:
    """The same driver failure reaches the activity's error mapping as the
    same type: a retryable SqlPandasResultError carrying the driver error as
    its cause, whichever client and wherever in the query it happened."""
    driver_error = sqlite3.OperationalError("database is locked")
    cursor = _FakeCursor(
        ["name"], [("x",)], fetch_error=driver_error if stage == "fetch" else None
    )

    with pytest.raises(SqlPandasResultError) as exc_info:
        await _rows(
            make_client,
            cursor,
            server_side,
            connect_error=driver_error if stage == "connect" else None,
        )

    assert type(exc_info.value) is SqlPandasResultError
    assert exc_info.value.__cause__ is driver_error
    assert exc_info.value.effective_retryable is True


@CLIENTS
@CURSOR_MODES
async def test_a_row_shorter_than_its_columns_is_refused(
    make_client: _Factory, server_side: bool
) -> None:
    """A row with fewer values than the cursor has columns raises instead of
    yielding a dict that silently lacks the trailing columns."""
    cursor = _FakeCursor(["a", "b", "c"], [("x", "y")])

    with pytest.raises(SqlPandasResultError) as exc_info:
        await _rows(make_client, cursor, server_side)

    assert type(exc_info.value) is SqlPandasResultError
    assert isinstance(exc_info.value.__cause__, ValueError)
