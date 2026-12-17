"""Which connector types the asset lookup can resolve a ref on.

Whether a ref can resolve depends on the platform, not on the app that emitted
it, so the lists live here and an app passes them to its
:class:`~application_sdk.observability.lineage.reader.CoverageSpec`::

    CoverageSpec(
        ...,
        sql_connectors=RESOLVABLE_CONNECTORS,
        generic_connectors=GENERIC_CONNECTORS,
    )

An app whose refs use a connector type the lookup resolves and this list lacks
adds it (``RESOLVABLE_CONNECTORS | {"mine"}``) until the list catches up.

Provisional (ADR-0024): the lists are seeded from the one app that has adopted
coverage, in the vocabulary its refs use. They are not yet checked against the
lookup's own resolver, which is the source of truth; that check is a
cross-repo contract (``docs/standards/cross-repo-contracts.md``).

A ref's ``connectorType`` may name several connectors to try in turn
(``synapse|mssql``); the spec splits it, so each is listed here on its own.
"""

from __future__ import annotations

__all__ = ["GENERIC_CONNECTORS", "RESOLVABLE_CONNECTORS"]

#: Connector types whose refs the asset lookup can resolve. Lower case.
RESOLVABLE_CONNECTORS: frozenset[str] = frozenset(
    {
        "athena",
        "aurora",
        "azure_sql_dw",
        "azure_sqldb",
        "bigquery",
        "databricks",
        "db2",
        "googlebigquery",
        "greenplum",
        "hive",
        "mssql",
        "mysql",
        "netezza",
        "oracle",
        "postgres",
        "presto",
        "redshift",
        "saphana",
        "snowflake",
        "spark",
        "sqlserver",
        "synapse",
        "teradata",
        "trino",
        "trino_jdbc",
        "vertica",
    }
)

#: Connector types too generic to resolve: the dialect behind them is unknown.
GENERIC_CONNECTORS: frozenset[str] = frozenset({"genericjdbc", "genericodbc", "odbc"})
