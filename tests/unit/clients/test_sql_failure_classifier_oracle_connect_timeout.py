"""An Oracle connect timeout (ORA-12170) is an unreachable source, not an internal error.

python-oracledb raises a bare ``DatabaseError`` when the TCP connect to the
listener does not complete within its timeout, with a message such as
"ORA-12170: Cannot connect. TCP connect timeout of 20s for host ... port 1521."
None of the timeout phrasings matched it, so it was classified UNCLASSIFIED,
typed as an Atlan-internal error, and a hard preflight gate let the run go on
to fail later with no actionable message.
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
from application_sdk.errors import FailureCategory
from application_sdk.execution._temporal.preflight_gate import gate_blocks
from application_sdk.handler.contracts import PreflightGateMode

_ORACLE_CONNECT_TIMEOUT_MESSAGES = [
    "ORA-12170: Cannot connect. TCP connect timeout of 20s for host 10.0.0.1 "
    "port 1521. (CONNECTION_ID=abc)",
    "ORA-12170: TNS:Connect timeout occurred",
]


class DatabaseError(Exception):
    """Stand-in for ``oracledb.exceptions.DatabaseError`` (same class name)."""


def _wrapped(message: str) -> RuntimeError:
    try:
        try:
            raise DatabaseError(message)
        except DatabaseError as inner:
            raise RuntimeError("connect failed") from inner
    except RuntimeError as wrapped:
        return wrapped


@pytest.mark.parametrize("message", _ORACLE_CONNECT_TIMEOUT_MESSAGES)
def test_ora_12170_is_a_connect_timeout(message: str) -> None:
    assert classify_sql_failure("DatabaseError", message) is SqlFailureKind.TIMEOUT


@pytest.mark.parametrize("message", _ORACLE_CONNECT_TIMEOUT_MESSAGES)
def test_wrapped_ora_12170_loads_as_a_typed_connect_timeout(message: str) -> None:
    wrapped = _wrapped(message)
    assert classify_sql_exception(wrapped) is SqlFailureKind.TIMEOUT
    error = _load_failure(wrapped)
    assert isinstance(error, SqlClientConnectTimeoutError)
    assert error.category is FailureCategory.SOURCE_UNAVAILABLE


def test_ora_12170_blocks_a_hard_preflight_gate() -> None:
    error = _load_failure(_wrapped(_ORACLE_CONNECT_TIMEOUT_MESSAGES[0]))
    assert gate_blocks(PreflightGateMode.HARD, error.category) is True
