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
* ``P073`` ConnectionCacheReference — any string naming the connection cache
  (``connection-cache``, ``concache``), read or not.  The cache is being
  retired and no app reads it itself.  ``P073`` and ``P071``'s connection-cache
  arm are temporary and are removed once it is (FND-5996).

``P072`` and ``P073`` are ``BLOCK``: each is an exact match whose fix is always
in the app's hands.  ``P071`` stays ``WARN``: it is a heuristic over what a
query means.  Reads that are not a lookup stay silent: writing a cache,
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
            "``packages/joestar/``).  The app that owns a cache (publish, for the\n"
            "publish cache) suppresses its own reads with a reason.\n"
            "\n"
            "Build the run's catalog once with ``joestar.CatalogBuilder`` and resolve\n"
            "through the returned ``Catalog``; a placeholder for a miss comes from\n"
            "``joestar.partials.create_partial``.  An app that only emits references\n"
            "(BIProcess inputs and outputs) needs neither: publish resolves them.\n"
            "\n"
            "Stays ``WARN``: an accepted exception is recorded with\n"
            "``# conformance: ignore[P071] <reason>`` and stays visible in SARIF.\n"
            "\n"
            "The connection-cache arm (``FROM entities``) is temporary: it is removed\n"
            "once the connection cache is retired (FND-5996).  The ``gold.assets`` and\n"
            "``publish-cache`` arms stay.\n"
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
        tier=EnforcementTier.BLOCK,
        category="catalog-seam",
        autofixable=False,
        orthogonal_gate="tests",
        since="0.65.0",
        rationale=(
            "joestar.__all__ (plus joestar.partials) is the interface JoeStar keeps stable "
            "across releases. An app that imports joestar.snapshot, joestar.profiles or "
            "joestar.resolver reads storage and rules that change without notice, and breaks "
            "on the next tag without a public change to see. "
            "Customer impact: the app's next JoeStar bump fails at import when the worker "
            "starts, or silently reads a changed internal value, so the customer's run either "
            "fails or publishes lineage resolved by rules JoeStar no longer applies."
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
            'proper argument (``joestar.partials.create_partial(..., connector="sybase")``\n'
            "stamps ``connectorName`` ``sap-ase`` itself).  Never copy an internal into\n"
            "the app.\n"
            "\n"
            "JoeStar's own source (any file under ``packages/joestar/``) is not\n"
            "scanned; an app's own folder named ``joestar/`` is scanned.  Attribute access to an internal (``catalog.resolver``) cannot be\n"
            "seen statically and is not flagged.\n"
            "\n"
            "``BLOCK``: a new internal import fails the PR.  The fix is always in the\n"
            "app: import from ``joestar``, or ask JoeStar for a proper public argument.\n"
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
        tier=EnforcementTier.BLOCK,
        category="catalog-seam",
        autofixable=False,
        orthogonal_gate="tests",
        since="0.65.0",
        rationale=(
            "The connection cache is being retired, and no app reads it itself: every "
            "lookup goes through JoeStar, which today may read the cache and tomorrow the "
            "publish cache or the lakehouse. An app that names the cache, even only to list "
            "keys or read connection names or IDs, still depends on it. "
            "Customer impact: an app resolving names from the cache itself drifts from "
            "JoeStar on case folding, Table/View twins and connector aliases, so one source "
            "table maps to different assets in different apps and the customer sees wrong or "
            "missing lineage; once the cache is retired, every lookup in that app misses and "
            "the run publishes placeholders instead of real assets."
        ),
        short_description=(
            "Reference to the connection cache (connection-cache or concache)"
        ),
        full_description=(
            "The app names the connection cache, whether or not it reads the file.\n"
            "Fires on a string or f-string (static parts, joined by ``+``) that:\n"
            "\n"
            "* contains ``connection-cache`` or ``concache`` anywhere, in any case: a\n"
            "  key, a prefix constant, a log message;\n"
            "* is a path f-string (with ``/`` or ``.sqlite``) interpolating a cache name\n"
            "  (``CONNECTION_CACHE_ROOT``, ``self.concache_prefix``), such as\n"
            '  ``f"{CONNECTION_CACHE_ROOT}/{qn}.sqlite"`` with the constant imported.\n'
            "\n"
            "No reader import is needed: listing keys, building keys and checking\n"
            "existence all count.  Reported once per string.  Silent on docstrings and\n"
            'comments, prose that says "connection cache" with a space, a ``.sqlite``\n'
            "path not built from a cache name (scratch files), JoeStar's own source (any\n"
            "file under ``packages/joestar/``) and tests.\n"
            "\n"
            "The cache is being retired: resolve assets through JoeStar\n"
            "(``joestar.CatalogBuilder`` / ``Catalog``), and take connection names or IDs\n"
            "from the app's own configuration or inputs, not from the cache's keys.\n"
            "\n"
            "``BLOCK``: a new reference fails the PR.  The app that owns the cache\n"
            "(publish builds and retires it) records each reference with\n"
            "``# conformance: ignore[P073] <reason>``, which stays visible in SARIF.\n"
            "\n"
            "Temporary: once the connection cache is retired, any app still reading it\n"
            "breaks and must migrate, and this rule has nothing left to catch.  It is\n"
            "removed then (FND-5996).\n"
        ),
        remediation_reference=RemediationReference(
            kind=RemediationKind.GUIDE,
            target="programs/areas/prescriptions.prose.md",
        ),
    ),
)
