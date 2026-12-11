"""An Oracle TCP connect timeout (ORA-12170) is a connect timeout, not internal.

python-oracledb raises it as a bare ``DatabaseError`` whose class name and
message matched no timeout phrasing, so it was classified UNCLASSIFIED, typed
as an Atlan-internal error, and the preflight hard gate let the run go on.
"""

from __future__ import annotations

import pytest

from application_sdk.clients._sql_failure_classifier import (
    SqlFailureKind,
    classify_sql_exception,
    classify_sql_failure,
)
from application_sdk.clients.sql import _load_failure
from application_sdk.clients.sql_errors import SqlClientConnectTimeoutError
from application_sdk.errors.categories import FailureCategory

_ORA_12170_MESSAGES = [
    "ORA-12170: Cannot connect. TCP connect timeout of 20s for host 10.0.0.1 "
    "port 1521. (CONNECTION_ID=abc)\n"
    "Help: https://docs.oracle.com/error-help/db/ora-12170/",
    "ORA-12170: TNS:Connect timeout occurred",
]


class DatabaseError(Exception):
    """Stand-in for ``oracledb.exceptions.DatabaseError`` (same class name)."""


@pytest.mark.parametrize("message", _ORA_12170_MESSAGES)
def test_ora_12170_is_timeout(message: str) -> None:
    assert classify_sql_failure("DatabaseError", message) is SqlFailureKind.TIMEOUT


@pytest.mark.parametrize("message", _ORA_12170_MESSAGES)
def test_wrapped_ora_12170_loads_as_connect_timeout(message: str) -> None:
    root = DatabaseError(message)
    try:
        try:
            raise root
        except DatabaseError as inner:
            raise RuntimeError("connect failed") from inner
    except RuntimeError as wrapped:
        assert classify_sql_exception(wrapped) is SqlFailureKind.TIMEOUT
        failure = _load_failure(wrapped)
        assert isinstance(failure, SqlClientConnectTimeoutError)
        assert failure.category is not FailureCategory.INTERNAL
