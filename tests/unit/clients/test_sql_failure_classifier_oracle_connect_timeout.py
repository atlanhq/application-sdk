"""ORA-12170, an Oracle TCP connect timeout, is an unreachable source.

python-oracledb raises a bare ``DatabaseError`` when the TCP connect to the
listener does not complete in time. Its wording ("TCP connect timeout of 20s")
matches none of the timeout phrasings, so it was classified UNCLASSIFIED, typed
as an Atlan-internal error, and the hard preflight gate let the run go on.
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

_ORA_12170 = (
    "ORA-12170: Cannot connect. TCP connect timeout of 20s for host 10.0.0.1 "
    "port 1521. (CONNECTION_ID=x)\n"
    "Help: https://docs.oracle.com/error-help/db/ora-12170/"
)


class DatabaseError(Exception):
    """Stand-in for ``oracledb.exceptions.DatabaseError`` (same class name)."""


@pytest.mark.parametrize("error_type", ["DatabaseError", "DatabaseError Error"])
def test_ora_12170_is_source_unavailable(error_type: str) -> None:
    assert (
        classify_sql_failure(error_type, _ORA_12170)
        is SqlFailureKind.SOURCE_UNAVAILABLE
    )


def test_wrapped_ora_12170_raises_source_unavailable() -> None:
    try:
        try:
            raise DatabaseError(_ORA_12170)
        except DatabaseError as inner:
            raise RuntimeError("connect failed") from inner
    except RuntimeError as wrapped:
        assert classify_sql_exception(wrapped) is SqlFailureKind.SOURCE_UNAVAILABLE
        assert isinstance(_load_failure(wrapped), SqlClientSourceUnavailableError)
