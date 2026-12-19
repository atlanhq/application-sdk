"""An Oracle TCP connect timeout is a source connect timeout, not an internal error.

python-oracledb raises a bare ``DatabaseError`` with ORA-12170 when the TCP
connect to the listener does not complete within the transport connect
timeout. Its class name matches no hint, so the message is the only marker.
A production RCA saw it typed as an unclassified Atlan-internal failure,
which the preflight hard gate let through.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from sqlalchemy import exc as sa_exc

from application_sdk.clients._sql_failure_classifier import (
    SqlFailureKind,
    classify_sql_exception,
    classify_sql_failure,
)
from application_sdk.clients.models import DatabaseConfig
from application_sdk.clients.sql import BaseSQLClient, _load_failure
from application_sdk.clients.sql_errors import SqlClientConnectTimeoutError
from application_sdk.errors import AppError
from application_sdk.errors.categories import FailureCategory

_ORA_12170 = (
    "ORA-12170: Cannot connect. TCP connect timeout of 20s for host 10.0.0.1 "
    "port 1521. (CONNECTION_ID=example-connection-id)\n"
    "Help: https://docs.oracle.com/error-help/db/ora-12170/"
)


class DatabaseError(Exception):
    """Stand-in for ``oracledb.exceptions.DatabaseError`` (same class name)."""


def _wrapped_ora_12170() -> Exception:
    root = DatabaseError(_ORA_12170)
    try:
        try:
            raise root
        except DatabaseError as inner:
            raise sa_exc.DatabaseError("connect", {}, inner) from inner
    except sa_exc.DatabaseError as wrapped:
        return wrapped


def test_ora_12170_message_is_timeout() -> None:
    assert classify_sql_failure("DatabaseError", _ORA_12170) is SqlFailureKind.TIMEOUT


def test_wrapped_ora_12170_exception_is_timeout() -> None:
    assert classify_sql_exception(_wrapped_ora_12170()) is SqlFailureKind.TIMEOUT


def test_ora_12170_load_failure_is_connect_timeout_error() -> None:
    err = _load_failure(_wrapped_ora_12170())
    assert isinstance(err, SqlClientConnectTimeoutError)
    assert err.category is not FailureCategory.INTERNAL


async def test_load_types_ora_12170_as_connect_timeout() -> None:
    client = BaseSQLClient()
    client.DB_CONFIG = DatabaseConfig(
        template="test://{username}:{password}@{host}:{port}/{database}",
        required=["username", "password", "host", "port", "database"],
        connect_args={},
    )
    client.get_sqlalchemy_connection_string = lambda: "test_connection_string"  # type: ignore[method-assign]
    with (
        patch("sqlalchemy.create_engine", return_value=MagicMock()),
        patch(
            "application_sdk.clients.sql.run_in_thread",
            AsyncMock(side_effect=_wrapped_ora_12170()),
        ),
        pytest.raises(AppError) as raised,
    ):
        await client.load({"username": "svc", "password": "example-password"})
    assert type(raised.value) is SqlClientConnectTimeoutError
    assert raised.value.category is not FailureCategory.INTERNAL
