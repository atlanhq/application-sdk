"""An Oracle TCP connect timeout is a source-reachability failure.

python-oracledb raises a bare ``DatabaseError`` carrying ORA-12170 when the
TCP connect to the listener never gets an answer (a filtered port or a
missing route from the worker to the database). That says nothing about the
app: the customer's network path is what failed. A production RCA saw this
reported as an INTERNAL "unclassified" connect failure, which a hard
preflight gate does not block on.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from sqlalchemy import exc as sa_exc

from application_sdk.clients._sql_failure_classifier import (
    SqlFailureKind,
    classify_sql_failure,
)
from application_sdk.clients.models import DatabaseConfig
from application_sdk.clients.sql import AsyncBaseSQLClient, BaseSQLClient
from application_sdk.errors import AppError
from application_sdk.errors.categories import Audience, FailureCategory

_ORA_12170_MESSAGES = [
    # python-oracledb thin mode
    "ORA-12170: Cannot connect. TCP connect timeout of 20s for host "
    "10.0.0.1 port 1521. (CONNECTION_ID=example-connection-id)\n"
    "Help: https://docs.oracle.com/error-help/db/ora-12170/",
    # thick mode / older client libraries
    "ORA-12170: TNS:Connect timeout occurred",
]


class DatabaseError(Exception):
    """Stand-in for ``oracledb.DatabaseError``: same class name, no driver."""


def _wrapped(orig: Exception) -> sa_exc.DatabaseError:
    try:
        raise sa_exc.DatabaseError(
            "oracle+oracledb://svc:***@db.example.com:1521", None, orig
        ) from orig
    except sa_exc.DatabaseError as e:
        return e


def _config() -> DatabaseConfig:
    return DatabaseConfig(
        template="test://{username}:{password}@{host}:{port}/{database}",
        required=["username", "password", "host", "port", "database"],
        connect_args={},
    )


@pytest.mark.parametrize("message", _ORA_12170_MESSAGES, ids=["thin", "thick"])
def test_classifier_reads_ora_12170_as_reachability_failure(message: str) -> None:
    kind = classify_sql_failure("DatabaseError", message)
    assert kind in (SqlFailureKind.TIMEOUT, SqlFailureKind.SOURCE_UNAVAILABLE)


def _assert_source_unavailable(raised: AppError) -> None:
    assert raised.category is FailureCategory.SOURCE_UNAVAILABLE
    assert raised.audience is Audience.USER


@pytest.mark.parametrize("message", _ORA_12170_MESSAGES, ids=["thin", "thick"])
async def test_sync_load_reports_ora_12170_as_source_unavailable(
    message: str,
) -> None:
    client = BaseSQLClient()
    client.DB_CONFIG = _config()
    client.get_sqlalchemy_connection_string = lambda: "test_connection_string"  # type: ignore[method-assign]
    error = _wrapped(DatabaseError(message))
    with (
        patch("sqlalchemy.create_engine", return_value=MagicMock()),
        patch(
            "application_sdk.clients.sql.run_in_thread",
            AsyncMock(side_effect=error),
        ),
        pytest.raises(AppError) as exc_info,
    ):
        await client.load({"username": "svc", "password": "not-a-secret"})
    _assert_source_unavailable(exc_info.value)


@pytest.mark.parametrize("message", _ORA_12170_MESSAGES, ids=["thin", "thick"])
async def test_async_load_reports_ora_12170_as_source_unavailable(
    message: str,
) -> None:
    client = AsyncBaseSQLClient()
    client.DB_CONFIG = _config()
    client.get_sqlalchemy_connection_string = lambda: "test_connection_string"  # type: ignore[method-assign]
    error = _wrapped(DatabaseError(message))

    class _FailingConnect:
        async def __aenter__(self) -> Any:
            raise error

        async def __aexit__(self, *exc_info: object) -> None:
            return None

    engine = AsyncMock()
    engine.connect = MagicMock(return_value=_FailingConnect())
    with (
        patch("sqlalchemy.ext.asyncio.create_async_engine", return_value=engine),
        pytest.raises(AppError) as exc_info,
    ):
        await client.load({"username": "svc", "password": "not-a-secret"})
    _assert_source_unavailable(exc_info.value)
