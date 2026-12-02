"""Shared helper for the QueryBasedTransformer SQL tests.

``test_sql_transformer.py`` and ``test_sql_transformer_quoting.py`` both run the
generated SQL through ``_execute``.
"""

import pytest


def _execute(sql, table):
    """Run *sql* against *table* registered as ``dataframe``, returning the rows."""
    duckdb = pytest.importorskip("duckdb")
    connection = duckdb.connect()
    try:
        connection.register("dataframe", table)
        return connection.sql(sql).fetchall()
    finally:
        connection.close()
