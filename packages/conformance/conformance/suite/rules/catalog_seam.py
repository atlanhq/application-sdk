"""Catalog-seam rule definitions (P071, P072, P073).

Finding the Atlan asset a source name stands for — given a database, schema and
table, or a partial qualified name, which asset is it — is owned by JoeStar, the
memory-mapped catalog resolver in ``atlanhq/atlan-query-intelligence-app``
(``packages/joestar``).  It builds one snapshot per run from the lakehouse
(``gold.assets``) or the connection caches, and decides once what every app
otherwise re-derives: case folding, a Table and a View at one path, connector
aliases, routine containers, and the lakehouse-then-cache fallback.  Apps that
read the caches themselves drift from it, and from each other.

* ``P071`` CatalogStoreOutsideJoeStar — a connector app reads or writes the
  publish cache or ``gold.assets`` (any reference to either), or any app
  queries a connection cache's ``entities`` table.  System and field apps
  (analytics, exports, lineage walks) may read the lakehouse.
* ``P072`` JoeStarInternalImport — an app imports a JoeStar module other than
  ``joestar`` itself and ``joestar.partials``, the package's public interface.
* ``P073`` ConnectionCacheReference — any string naming the connection cache
  (``connection-cache``, ``concache``), read or not.  The cache is being
  retired and no app reads it itself.  ``P073`` and ``P071``'s connection-cache
  arm are temporary and are removed once it is (FND-5996).

All three are ``BLOCK``: each names a store or a module, and the fix is always
in the app's hands.  The app that owns a store (publish, for the publish cache)
records each reference with a reason.  JoeStar's own source is not scanned.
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
        name="CatalogStoreOutsideJoeStar",
        tier=EnforcementTier.BLOCK,
        category="catalog-seam",
        autofixable=False,
        orthogonal_gate="tests",
        since="0.65.0",
        rationale=(
            "JoeStar is the one way a connector reaches Atlan's catalog. The publish cache is "
            "publish's private state and gold.assets is the catalog's lakehouse mirror; a "
            "connector that reads either re-derives case folding, twin (Table/View) ordering, connector "
            "aliases and the lakehouse-then-cache fallback, and one that writes either corrupts "
            "state other apps rely on. "
            "Customer impact: a connector reading these stores resolves a source table to a "
            "different asset than every other app, or breaks when publish changes its cache "
            "layout or the lakehouse changes its schema, so the customer sees wrong or missing "
            "lineage; a connector writing them changes what publish diffs against, which can delete "
            "or duplicate the customer's assets."
        ),
        short_description=(
            "Connector reference to the publish cache or gold.assets, or any "
            "connection-cache query, outside JoeStar"
        ),
        full_description=(
            "No connector app reads or writes the publish cache or ``gold.assets``; it goes\n"
            "through JoeStar (``joestar.Catalog.resolve`` / ``exact`` / ``suffix`` /\n"
            "``find``).  A connector is a repo whose ``atlan.yaml`` declares\n"
            "``type: connector``.  System and field apps (``system``, ``utility``, or no\n"
            "``atlan.yaml``) may read both: they run bulk SQL (counts, exports, lineage\n"
            "walks) that JoeStar's API does not cover.  No reader import is needed.\n"
            "Fires, in a connector, on:\n"
            "\n"
            "* any string containing ``publish-cache``, in any case: a path, a prefix, a\n"
            "  ``.gz`` tarball name, a log message;\n"
            '* ``gold.assets`` as a string, as the identifier ``("gold", "assets")``, or\n'
            '  held in constants (``NS = "gold"``, ``TABLE = "assets"``) and combined\n'
            '  where used: ``load_table((NS, TABLE))``, ``f"{NS}.{TABLE}"``,\n'
            '  ``NS + "." + TABLE``.  The two constants alone, never combined, do not fire.\n'
            "\n"
            "And, in any app, on a SQL string reading a connection cache's ``entities``\n"
            "table (``... FROM entities ...``) in a file that imports ``sqlite3`` or\n"
            "``duckdb``, when the table is the cache's: the SQL names a cache column\n"
            "(``qual_name``, ``order_seq``) or the file names the cache\n"
            "(``connection-cache``, ``concache``, ``CONNECTION_CACHE_ROOT``).\n"
            "\n"
            "Reads and writes count alike, and so does a scan by type, status or GUID.\n"
            "Silent on docstrings and comments, an app's own ``entities`` table, writing\n"
            "a connection cache (``CREATE`` / ``INSERT INTO`` / ``DELETE FROM entities``),\n"
            "and JoeStar's own source (any file under the repo root's\n"
            "``packages/joestar/``).\n"
            "\n"
            "Build the run's catalog once with ``joestar.CatalogBuilder`` and resolve\n"
            "through the returned ``Catalog``; a placeholder for a miss comes from\n"
            "``joestar.partials.create_partial``.  An app that only emits references\n"
            "(BIProcess inputs and outputs) needs neither: publish resolves them.\n"
            "\n"
            "``BLOCK``: a new reference fails the PR.  The app that owns a store (publish,\n"
            "for the publish cache) records each reference with\n"
            "``# conformance: ignore[P071] <reason>``, which stays visible in SARIF.\n"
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
            "JoeStar's own source (any file under the repo root's ``packages/joestar/``)\n"
            "is not scanned; an app's own folder named ``joestar/``, or a vendored\n"
            "``vendor/packages/joestar/``, is scanned.  Attribute access to an internal (``catalog.resolver``) cannot be\n"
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
            "file under the repo root's ``packages/joestar/``) and tests.\n"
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
