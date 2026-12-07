"""Meta-tests for the P-series catalog-seam check (P071, P072, P073).

P073 flags any string naming the connection cache; P071 flags an app that looks an Atlan asset up itself — a connection cache's
``entities`` table, the publish cache, or ``gold.assets`` filtered by name —
instead of through JoeStar; P072 flags imports of JoeStar internals.  Both are
heuristics, so they are tested to stay silent on what is not a lookup: writing a
cache, a ``gold.assets`` scan by type, status or GUID, an app's own tables, and
JoeStar's own source.
"""

from __future__ import annotations

from conformance.suite.checks.catalog_seam import SERIES, scan_text


def _rule(src: str, rule_id: str, file: str = "app/x.py") -> list:
    """Findings of a single rule from a per-file scan of *src* at path *file*."""
    return [f for f in scan_text(src, file) if f.rule_id == rule_id]


def test_series_letter() -> None:
    assert SERIES == "P"


# ── P071 — fires ─────────────────────────────────────────────────────────────


def test_p071_fires_on_a_connection_cache_entities_query() -> None:
    src = (
        "import sqlite3\n"
        "conn = sqlite3.connect(path)\n"
        "conn.execute(\"SELECT * FROM entities WHERE qual_name LIKE ? escape '\\\\'\", (qn,))\n"
    )
    fs = _rule(src, "P071")
    assert len(fs) == 1 and fs[0].line == 3


def test_p071_fires_on_an_entities_query_held_in_a_variable_fstring() -> None:
    src = 'import sqlite3\nsql = f"SELECT * FROM entities WHERE {filters} AND qual_name LIKE ?"\n'
    assert len(_rule(src, "P071")) == 1


def test_p071_fires_on_a_duckdb_entities_query() -> None:
    src = "import duckdb\nduckdb.sql(\"select qual_name from entities where name = 'T'\")\n"
    assert len(_rule(src, "P071")) == 1


def test_p071_fires_on_a_publish_cache_read() -> None:
    src = 'import pyarrow.parquet as pq\npq.read_table(f"{base}/{qn}/publish-cache-v2/{active}/part.parquet")\n'
    assert len(_rule(src, "P071")) == 1


def test_p071_fires_on_gold_assets_filtered_by_qualified_name() -> None:
    src = (
        "from pyiceberg.expressions import EqualTo\n"
        'table = catalog.load_table("gold.assets")\n'
        'table.scan(row_filter=EqualTo("asset_qualified_name", qn))\n'
    )
    fs = _rule(src, "P071")
    assert len(fs) == 1 and fs[0].line == 3


def test_p071_fires_on_gold_assets_filtered_by_name_list() -> None:
    src = (
        "import pyiceberg.expressions as ex\n"
        'GOLD = "gold.assets"\n'
        'scan = catalog.load_table(GOLD).scan(row_filter=ex.In("asset_name", names))\n'
    )
    assert len(_rule(src, "P071")) == 1


def test_p071_fires_on_gold_assets_sql_filtered_by_name() -> None:
    src = "import duckdb\nduckdb.sql(\"SELECT guid FROM gold.assets WHERE asset_qualified_name LIKE '%/ORDERS'\")\n"
    assert len(_rule(src, "P071")) == 1


def test_p071_fires_on_a_keyword_reference_filter_over_a_gold_assets_tuple() -> None:
    src = (
        "from pyiceberg.expressions import Reference, StartsWith\n"
        'table = catalog.load_table(("gold", "assets"))\n'
        'table.scan(row_filter=StartsWith(term=Reference("asset_qualified_name"), value=literal(p)))\n'
    )
    fs = _rule(src, "P071")
    assert len(fs) == 1 and fs[0].line == 3


def test_p071_fires_on_a_bare_publish_cache_path_segment() -> None:
    src = 'import os\nimport pyarrow\npointer = os.path.join(unpacked, "publish-cache-v2", "_pointer.json")\n'
    assert len(_rule(src, "P071")) == 1


# ── P071 — silent ────────────────────────────────────────────────────────────


def test_p071_silent_on_writing_a_cache() -> None:
    src = (
        "import sqlite3\n"
        'conn.execute("CREATE TABLE entities (qual_name TEXT, type_name TEXT, name TEXT, order_seq INTEGER)")\n'
        "conn.execute(\"INSERT INTO entities VALUES (?, 'Connection', ?, 0)\", row)\n"
        "conn.execute(\"SELECT 1 FROM sqlite_master WHERE type = 'table'\")\n"
    )
    assert _rule(src, "P071") == []


def test_p071_silent_on_docstrings_and_log_prose() -> None:
    src = (
        '"""Read Kotlin\'s connection-cache rows from Iceberg gold.assets; SELECT * FROM entities."""\n'
        "import sqlite3\n"
        "from pyiceberg.expressions import EqualTo\n"
        "def seed():\n"
        '    """Seed the per-run publish-cache/ staging copy."""\n'
        '    log.info("Skipping legacy v1 publish-cache migration for %s", ns)\n'
        '    scan(EqualTo("asset_qualified_name", qn))\n'
    )
    assert _rule(src, "P071") == []


def test_p071_silent_on_a_cache_path_without_a_reader() -> None:
    src = 'KEY = "connection-cache/{qn}.sqlite"\nawait store.download(KEY.format(qn=qn), local)\n'
    assert _rule(src, "P071") == []


def test_p071_silent_on_entities_sql_without_a_sql_reader() -> None:
    src = 'import pyarrow\nDOC = "SELECT * FROM entities is what the old checker ran"\n'
    assert _rule(src, "P071") == []


def test_p071_silent_on_gold_assets_scanned_by_type_status_and_guid() -> None:
    src = (
        "from pyiceberg.expressions import And, EqualTo, In\n"
        'table = catalog.load_table("gold.assets")\n'
        'table.scan(row_filter=And(In("asset_type", types), EqualTo("status", "ACTIVE")))\n'
        'duckdb.sql("SELECT a.guid, a.asset_qualified_name FROM gold_assets a SEMI JOIN needed n ON a.guid = n.guid")\n'
    )
    assert _rule(src, "P071") == []


def test_p071_silent_on_gold_assets_by_connector_qualified_name() -> None:
    src = (
        "from pyiceberg.expressions import EqualTo\n"
        'table = catalog.load_table("gold.assets")\n'
        'table.scan(row_filter=EqualTo("connector_qualified_name", conn))\n'
    )
    assert _rule(src, "P071") == []


def test_p071_silent_on_a_generic_name_column_beside_gold_assets() -> None:
    src = (
        "from pyiceberg.expressions import EqualTo\n"
        'GOLD = "gold.assets"\n'
        'catalog.load_table("app.jobs").scan(row_filter=EqualTo("name", job))\n'
    )
    assert _rule(src, "P071") == []


def test_p071_silent_on_a_name_filter_without_gold_assets() -> None:
    src = 'from pyiceberg.expressions import EqualTo\ncatalog.load_table("app.usage").scan(row_filter=EqualTo("name", n))\n'
    assert _rule(src, "P071") == []


def test_p071_silent_in_joestar_itself() -> None:
    src = 'import sqlite3\nconn.execute("SELECT qual_name, type_name FROM entities")\n'
    assert _rule(src, "P071", file="packages/joestar/src/joestar/sources.py") == []


def test_p071_suppressed_inline() -> None:
    src = (
        "import sqlite3\n"
        "# conformance: ignore[P071] profiler matches its own column statistics\n"
        'conn.execute("SELECT * FROM entities")\n'
    )
    fs = _rule(src, "P071")
    assert len(fs) == 1 and fs[0].suppressed


# ── P072 — fires / silent ────────────────────────────────────────────────────


def test_p072_fires_on_from_import_of_an_internal() -> None:
    fs = _rule("from joestar.snapshot import SEQ_NULL\n", "P072")
    assert len(fs) == 1 and fs[0].line == 1


def test_p072_fires_on_import_of_an_internal() -> None:
    assert len(_rule("import joestar.profiles\n", "P072")) == 1


def test_p072_fires_on_a_submodule_imported_from_the_package() -> None:
    fs = _rule("from joestar import Catalog, snapshot, resolver\n", "P072")
    assert [f.message.split(",")[0] for f in fs] == [
        "Import of joestar.snapshot",
        "Import of joestar.resolver",
    ]


def test_p072_silent_on_the_public_interface() -> None:
    src = (
        "import joestar\n"
        "from joestar import Catalog, CatalogBuilder, CatalogScope, Hit, fold, fetch_snapshot\n"
        "from joestar import partials\n"
        "from joestar.partials import create_partial\n"
        "import joestar.partials\n"
    )
    assert _rule(src, "P072") == []


def test_p072_silent_on_other_packages_and_relative_imports() -> None:
    src = "from joestarish import x\nfrom .joestar import y\nimport json\n"
    assert _rule(src, "P072") == []


def test_p072_silent_in_joestar_itself() -> None:
    assert (
        _rule(
            "from joestar.snapshot import Snapshot\n",
            "P072",
            file="packages/joestar/src/joestar/interface.py",
        )
        == []
    )


def test_p072_fires_in_an_app_folder_named_joestar() -> None:
    """Only JoeStar's own ``packages/joestar/`` tree is exempt; a vendored copy in an app is scanned."""
    src = "from joestar.snapshot import Snapshot\n"
    assert len(_rule(src, "P072", file="app/joestar/interface.py")) == 1
    assert len(_rule(src, "P072", file="src/joestar/interface.py")) == 1


def test_p073_fires_in_an_app_folder_named_joestar() -> None:
    src = 'KEY = "connection-cache/x.sqlite"\n'
    assert len(_rule(src, "P073", file="app/joestar/cache.py")) == 1


def test_p072_suppressed_inline() -> None:
    src = "from joestar.snapshot import SEQ_NULL  # conformance: ignore[P072] pinned before Hit.order\n"
    fs = _rule(src, "P072")
    assert len(fs) == 1 and fs[0].suppressed


# ── P073 — fires / silent ────────────────────────────────────────────────────


def test_p073_fires_on_the_root_constant() -> None:
    fs = _rule('CONNECTION_CACHE_ROOT = "connection-cache"\n', "P073")
    assert len(fs) == 1 and fs[0].line == 1


def test_p073_fires_on_an_fstring_key_prefix() -> None:
    src = 'prefix = f"connection-cache/default/{vendor}/"\n'
    assert len(_rule(src, "P073")) == 1


def test_p073_fires_on_a_concache_sqlite_key() -> None:
    assert len(_rule('KEY = "concache/default/snowflake/1.sqlite"\n', "P073")) == 1


def test_p073_fires_on_listing_without_a_reader_import() -> None:
    src = (
        'CONNECTION_CACHE_ROOT = "connection-cache"\n'
        'keys = store.list_keys(f"{CONNECTION_CACHE_ROOT}/default/{c}/")\n'
        'cached = [k for k in keys if k.endswith(".sqlite")]\n'
        'key = f"{self.concache_prefix}/{qn}.sqlite"\n'
    )
    assert sorted(f.line for f in _rule(src, "P073")) == [1, 2, 4]


def test_p073_silent_on_scratch_sqlite_beside_the_cache() -> None:
    src = (
        'ROOT = "connection-cache"\n'
        'scratch = f"{workdir}/path-output-input-counts.sqlite"\n'
        'name = prefix + "latest.sqlite"\n'
        'log.info(f"Connection Cache : {conn_cache_checker.adapters()}")\n'
    )
    assert [f.line for f in _rule(src, "P073")] == [1]


def test_p073_fires_on_a_concatenated_prefix() -> None:
    assert len(_rule('p = "connection-cache/" + c\n', "P073")) == 1


def test_p073_fires_on_the_word_in_any_string() -> None:
    src = (
        'log.warning("connection-cache miss for %s", name)\n'
        'BUCKET_PREFIX = "Connection-Cache"\n'
        'ROOT = "concache"\n'
    )
    assert sorted(f.line for f in _rule(src, "P073")) == [1, 2, 3]


def test_tiers_block_the_exact_rules_and_warn_the_heuristic() -> None:
    from conformance.suite.rules.catalog_seam import RULES
    from conformance.suite.schema.disposition import EnforcementTier

    tiers = {r.id: r.tier for r in RULES}
    assert tiers == {
        "P071": EnforcementTier.WARN,
        "P072": EnforcementTier.BLOCK,
        "P073": EnforcementTier.BLOCK,
    }


def test_p073_silent_on_a_docstring() -> None:
    src = 'def f():\n    """Reads connection-cache/default/x/1.sqlite."""\n'
    assert _rule(src, "P073") == []


def test_p073_silent_in_joestar_itself() -> None:
    src = 'ROOT = "connection-cache"\n'
    assert _rule(src, "P073", file="packages/joestar/src/joestar/sources.py") == []


def test_p073_silent_on_prose_with_a_space() -> None:
    src = 'logger.info("connection cache miss for %s", name)\n'
    assert _rule(src, "P073") == []


def test_p073_silent_on_sqlite_alone() -> None:
    src = 'path = tmp / "scratch.sqlite"\nOTHER = "cache/default/x.sqlite"\n'
    assert _rule(src, "P073") == []


def test_p073_suppressed_inline() -> None:
    src = (
        "# conformance: ignore[P073] publish owns the cache and deletes it on retire\n"
        'ROOT = "connection-cache"\n'
    )
    fs = _rule(src, "P073")
    assert len(fs) == 1 and fs[0].suppressed
