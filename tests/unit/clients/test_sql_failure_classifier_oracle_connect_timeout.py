"""ORA-12170 (TCP connect timeout to an unreachable host) is an unreachable source.

python-oracledb raises a bare ``DatabaseError`` when the TCP connect to a
resolved host times out. Its wording matches no timeout phrasing, so it was
classified UNCLASSIFIED, typed as an Atlan-internal error, and a hard
preflight gate let the run go on until extraction failed on the same timeout.
"""

from __future__ import annotations

import pytest

from application_sdk.clients._sql_failure_classifier import (
    SqlFailureKind,
    classify_sql_exception,
    classify_sql_failure,
)
from application_sdk.clients.sql import _load_failure
from application_sdk.clients.sql_errors import SqlClientSourceUnavailableError
from application_sdk.errors.categories import FailureCategory

_ORA_12170_MESSAGES = [
    "ORA-12170: Cannot connect. TCP connect timeout of 20s for host 10.0.0.1 "
    "port 1521. (CONNECTION_ID=abc)\n"
    "Help: https://docs.oracle.com/error-help/db/ora-12170/",
    "ORA-12170: TNS:Connect timeout occurred",
]


class DatabaseError(Exception):
    """Stand-in for ``oracledb.exceptions.DatabaseError`` (same class name)."""


@pytest.mark.parametrize("message", _ORA_12170_MESSAGES, ids=["thin", "thick"])
def test_ora_12170_is_source_unavailable(message: str) -> None:
    assert (
        classify_sql_failure("DatabaseError Error", message)
        is SqlFailureKind.SOURCE_UNAVAILABLE
    )


def test_wrapped_ora_12170_loads_as_source_unavailable() -> None:
    root = DatabaseError(_ORA_12170_MESSAGES[0])
    try:
        try:
            raise root
        except DatabaseError as inner:
            raise RuntimeError("connect failed") from inner
    except RuntimeError as wrapped:
        assert classify_sql_exception(wrapped) is SqlFailureKind.SOURCE_UNAVAILABLE
        err = _load_failure(wrapped)
        assert isinstance(err, SqlClientSourceUnavailableError)
        assert err.category is FailureCategory.SOURCE_UNAVAILABLE
