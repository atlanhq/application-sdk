"""Oracle connect failures that never reach the database are an unreachable source.

python-oracledb raises a bare ``DatabaseError`` for listener and address
failures (ORA-12541 and its neighbours), so no network class hint marks them.
Without a message hint they were classified UNCLASSIFIED, typed as an
Atlan-internal error, and the preflight hard gate let the run go on.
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

_ORACLE_NETWORK_MESSAGES = [
    "ORA-12541: Cannot connect. No listener at host 10.0.0.1 port 1521.",
    "ORA-12541: TNS:no listener",
    "ORA-12514: Cannot connect to database. Service X is not registered with the listener",
    "ORA-12505: Cannot connect to database. SID X is not registered with the listener",
    "ORA-12543: TNS:destination host unreachable",
    "ORA-12545: Connect failed because target host or object does not exist",
    "ORA-12537: TNS:connection closed",
    "DPY-6005: cannot connect to database (CONNECTION_ID=abc).",
]


class DatabaseError(Exception):
    """Stand-in for ``oracledb.exceptions.DatabaseError`` (same class name)."""


@pytest.mark.parametrize("message", _ORACLE_NETWORK_MESSAGES)
def test_oracle_network_message_is_source_unavailable(message: str) -> None:
    assert (
        classify_sql_failure("DatabaseError Error", message)
        is SqlFailureKind.SOURCE_UNAVAILABLE
    )


def test_wrapped_ora_12541_is_source_unavailable() -> None:
    root = DatabaseError(
        "ORA-12541: Cannot connect. No listener at host 10.0.0.1 port 1521."
    )
    try:
        try:
            raise root
        except DatabaseError as inner:
            raise RuntimeError("connect failed") from inner
    except RuntimeError as wrapped:
        assert classify_sql_exception(wrapped) is SqlFailureKind.SOURCE_UNAVAILABLE
        assert isinstance(_load_failure(wrapped), SqlClientSourceUnavailableError)
