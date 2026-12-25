"""An Oracle TCP connect timeout (ORA-12170) is the source's clock, not Atlan's.

python-oracledb raises it as a bare ``DatabaseError`` whose message matches no
generic timeout phrasing, so it was classified UNCLASSIFIED, typed as an
Atlan-internal error, and the preflight hard gate let the run go on.
"""

from __future__ import annotations

import pytest

from application_sdk.clients._sql_failure_classifier import (
    SqlFailureKind,
    classify_sql_failure,
)
from application_sdk.clients.sql import _load_failure
from application_sdk.clients.sql_errors import SqlClientConnectTimeoutError
from application_sdk.errors.categories import FailureCategory
from application_sdk.handler._preflight_outcome import GATE_BLOCKING_CATEGORIES

_ORA_12170_MESSAGES = [
    "ORA-12170: Cannot connect. TCP connect timeout of 20s for host 10.0.0.1 "
    "port 1521. (CONNECTION_ID=abc==)\nHelp: https://docs.oracle.com/error-help/db/ora-12170/",
    "ORA-12170: TNS:Connect timeout occurred",
]


class DatabaseError(Exception):
    """Stand-in for ``oracledb.exceptions.DatabaseError`` (same class name)."""


@pytest.mark.parametrize("message", _ORA_12170_MESSAGES)
def test_ora_12170_is_a_connect_timeout(message: str) -> None:
    assert classify_sql_failure("DatabaseError", message) is SqlFailureKind.TIMEOUT


@pytest.mark.parametrize("message", _ORA_12170_MESSAGES)
def test_ora_12170_load_failure_is_source_unavailable(message: str) -> None:
    wrapped = RuntimeError("connect failed")
    wrapped.__cause__ = DatabaseError(message)
    err = _load_failure(wrapped)
    assert isinstance(err, SqlClientConnectTimeoutError)
    assert err.category is FailureCategory.SOURCE_UNAVAILABLE
    assert err.category in GATE_BLOCKING_CATEGORIES
