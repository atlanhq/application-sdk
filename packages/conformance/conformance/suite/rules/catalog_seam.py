"""Catalog-seam rule definitions (P071, P072, P073).

Finding the Atlan asset a source name stands for — given a database, schema and
table, or a partial qualified name, which asset is it — is owned by JoeStar, the
memory-mapped catalog resolver in ``atlanhq/atlan-query-intelligence-app``
(``packages/joestar``).  It builds one snapshot per run from the lakehouse
(``gold.assets``) or the connection caches, and decides once what every app
otherwise re-derives: case folding, a Table and a View at one path, connector
aliases, routine containers, and the lakehouse-then-cache fallback.  Apps that
read the caches themselves drift from it, and from each other.

* ``P071`` CatalogLookupOutsideJoeStar — an app looks an asset up itself: a
  query of a connection cache's ``entities`` table, a read of the publish
  cache, or a ``gold.assets`` read filtered by an asset's name.
* ``P072`` JoeStarInternalImport — an app imports a JoeStar module other than
  ``joestar`` itself and ``joestar.partials``, the package's public interface.

* ``P073`` ConnectionCacheReference — any reference to the connection cache's
  object-store location (``connection-cache/…``, ``concache/…``), read or not.
  The cache is being retired; this finds which apps still name it.

All stay ``WARN``: they guide new connectors toward JoeStar and are never
promoted to block.  Reads that are not a lookup stay silent: writing a cache,
a ``gold.assets`` scan filtered by type, status, GUID or connection, an app's
own lakehouse tables, and JoeStar's own source.
"""

from __future__ import annotations

from conformance.suite.schema.catalog import (
    RemediationKind,
    RemediationReference,
    RuleDefinition,
)
from conformance.suite.schema.disposition import (
    EnforcementTier,
    RuleScope,
)

RULES: tuple[RuleDefinition, ...] = (
    RuleDefinition(
        id="P071",
        canonical_reference=(
            "atlan-metabase-app app/asset_mapper.py `map_bi_process` — emits each "
            "BIProcess's inputs and outputs as references and never reads a connection "
            "cache, the publish cache or gold.assets to find them; the publish app's ARS "
            "resolver resolves them through JoeStar."
        ),
        scope=RuleScope.APP,
        name="CatalogLookupOutsideJoeStar",
        tier=EnforcementTier.WARN,
        category="catalog-seam",
        autofixable=False,
        orthogonal_gate="tests",
        since="0.65.0",
        rationale=(
            "JoeStar is the one resolver from a source name to an Atlan asset. An app that "
            "queries a connection cache, reads the publish cache or filters gold.assets by "
            "name re-derives case folding, twin (Table/View) ordering, connector aliases and "
            "the lakehouse-then-cache fallback, and its answers drift from every other app's."
        ),
        short_description=(
            "Asset lookup in a connection cache, the publish cache or gold.assets "
            "instead of through JoeStar"
        ),
        full_description=(
            "The app finds an Atlan asset itself instead of asking JoeStar\n"
            "(``joestar.Catalog.resolve`` / ``exact`` / ``suffix`` / ``find``).  Fires on:\n"
            "\n"
            "* a SQL string reading a connection cache's ``entities`` table\n"
            "  (``... FROM entities ...``) in a file that imports ``sqlite3`` or ``duckdb``;\n"
            "* a ``publish-cache`` path (``.../publish-cache-v2/...``) in a file that\n"
            "  imports a reader (``pyarrow``, ``duckdb``, ``pandas``, ``polars``,\n"
            "  ``sqlite3``, ``pyiceberg``);\n"
            '* a read of ``gold.assets`` (or ``("gold", "assets")``) filtered by an\n'
            "  asset's name — a ``pyiceberg`` ``EqualTo`` / ``In`` / ``StartsWith`` on\n"
            "  ``asset_qualified_name`` or ``asset_name`` (bare or as\n"
            "  ``term=Reference(...)``), or SQL comparing\n"
            "  ``asset_qualified_name`` / ``asset_name`` with ``=``, ``IN`` or ``LIKE``.\n"
            "\n"
            "Silent on reads that are not a lookup: writing a cache (``CREATE`` /\n"
            "``INSERT INTO entities``), a ``gold.assets`` scan filtered by type, status,\n"
            "GUID or connection, an app's own lakehouse tables, docstrings and log\n"
            "prose that only mention a cache, and JoeStar's own source (any file under\n"
            "a ``joestar`` directory).  The app that owns a cache (publish, for the\n"
            "publish cache) suppresses its own reads with a reason.\n"
            "\n"
            "Build the run's catalog once with ``joestar.CatalogBuilder`` and resolve\n"
            "through the returned ``Catalog``; a placeholder for a miss comes from\n"
            "``joestar.partials.create_partial``.  An app that only emits references\n"
            "(BIProcess inputs and outputs) needs neither: publish resolves them.\n"
            "\n"
            "Stays ``WARN``: an accepted exception is recorded with\n"
            "``# conformance: ignore[P071] <reason>`` and stays visible in SARIF.\n"
        ),
        remediation_reference=RemediationReference(
            kind=RemediationKind.GUIDE,
            target="programs/areas/prescriptions.prose.md",
        ),
    ),
    RuleDefinition(
        id="P072",
        canonical_reference=(
            "atlan-mysql-app app/mysql.py — imports only the public modules of each "
            "package it depends on, never a package's internals. A JoeStar consumer does "
            "the same: from joestar import Catalog, CatalogBuilder, CatalogScope, Hit or "
            "Miss, and joestar.partials for placeholders."
        ),
        scope=RuleScope.APP,
        name="JoeStarInternalImport",
        tier=EnforcementTier.WARN,
        category="catalog-seam",
        autofixable=False,
        orthogonal_gate="tests",
        since="0.65.0",
        rationale=(
            "joestar.__all__ (plus joestar.partials) is the interface JoeStar keeps stable "
            "across releases. An app that imports joestar.snapshot, joestar.profiles or "
            "joestar.resolver reads storage and rules that change without notice, and breaks "
            "on the next tag without a public change to see."
        ),
        short_description=(
            "Import of a JoeStar module other than joestar and joestar.partials"
        ),
        full_description=(
            "The app imports a JoeStar internal: any ``joestar.<module>`` other than\n"
            "``joestar.partials``, or a name outside ``joestar.__all__``\n"
            "(``from joestar.snapshot import SEQ_NULL``, ``from joestar import snapshot``,\n"
            "``from joestar.profiles import CONNECTOR_ALIASES``, ``import\n"
            "joestar.resolver``).  The public interface is ``joestar.__all__`` —\n"
            "``Catalog``, ``CatalogBuilder``, ``CatalogScope``, ``fetch_snapshot``,\n"
            "``Hit``, ``Miss``, ``MissReason``, ``Outcome``, ``LookupCounts``,\n"
            "``ROUTINE_TYPES``, ``fold`` — imported from ``joestar``, and the\n"
            "``joestar.partials`` module.  Do not duplicate JoeStar's rules in a caller.\n"
            "Prefer the existing public interface: the lookups an internal offers are\n"
            "public on ``Catalog`` (``exact``, ``children``, ``Hit.name``); the\n"
            "connections a catalog covers are the ones the app scoped it to; a column's\n"
            "order comes from the app's own source metadata, or its position in\n"
            "``children``.  When a caller would otherwise copy JoeStar logic (the\n"
            "connector alias table), the logic belongs behind the public interface as a\n"
            "proper argument (``joestar.partials.create_partial(..., connector=\"sybase\")``\n"
            "stamps ``connectorName`` ``sap-ase`` itself).  Never copy an internal into\n"
            "the app.\n"
            "\n"
            "JoeStar's own source (any file under a ``joestar`` directory) is not\n"
            "scanned.  Attribute access to an internal (``catalog.resolver``) cannot be\n"
            "seen statically and is not flagged.\n"
            "\n"
            "Stays ``WARN``.\n"
        ),
        remediation_reference=RemediationReference(
            kind=RemediationKind.GUIDE,
            target="programs/areas/prescriptions.prose.md",
        ),
    ),
    RuleDefinition(
        id="P073",
        canonical_reference=(
            "atlan-metabase-app app/credentials.py — takes the connection's identity "
            "from the credential and workflow input it is given and never names the "
            "connection cache or its object-store keys."
        ),
        scope=RuleScope.APP,
        name="ConnectionCacheReference",
        tier=EnforcementTier.WARN,
        category="catalog-seam",
        autofixable=False,
        orthogonal_gate="tests",
        since="0.65.0",
        rationale=(
            "The connection cache is being retired. An app that names its object-store "
            "location, even only to list keys or read connection names or IDs, still depends "
            "on it; the reference finds every such app so each can move to JoeStar and to "
            "its own configuration."
        ),
        short_description=(
            "Reference to the connection cache's object-store location "
            "(connection-cache/ or concache/)"
        ),
        full_description=(
            "The app names the connection cache in object storage, whether or not it reads\n"
            "the file.  Fires on a string or f-string (static parts, joined by ``+``) that:\n"
            "\n"
            "* contains ``connection-cache/`` or ``concache/``;\n"
            '* is exactly ``"connection-cache"`` or ``"concache"`` (a key or prefix\n'
            "  constant such as ``CONNECTION_CACHE_ROOT``);\n"
            "* is a path f-string (with ``/`` or ``.sqlite``) interpolating a cache name (``CONNECTION_CACHE_ROOT``,\n"
            '  ``self.concache_prefix``), such as ``f"{CONNECTION_CACHE_ROOT}/{qn}.sqlite"``.\n'
            "\n"
            "No reader import is needed: listing keys, building keys and checking\n"
            "existence all count.  Reported once per string.  Silent on docstrings, prose\n"
            'that says "connection cache" without a path, a ``.sqlite`` path not built from\n'
            "a cache name (scratch files), JoeStar's own source (any file under a ``joestar``\n"
            "directory) and tests.\n"
            "\n"
            "The cache is being retired: resolve assets through JoeStar\n"
            "(``joestar.CatalogBuilder`` / ``Catalog``), and take connection names or IDs\n"
            "from the app's own configuration or inputs, not from the cache's keys.\n"
            "\n"
            "Stays ``WARN``: an accepted exception is recorded with\n"
            "``# conformance: ignore[P073] <reason>`` and stays visible in SARIF.\n"
        ),
        remediation_reference=RemediationReference(
            kind=RemediationKind.GUIDE,
            target="programs/areas/prescriptions.prose.md",
        ),
    ),
)
