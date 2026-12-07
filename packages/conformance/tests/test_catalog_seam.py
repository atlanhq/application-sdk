"""Meta-tests for the P-series catalog-seam check (P071, P072, P073).

P071 blocks a connector's reference to the publish cache or ``gold.assets``
(read or write) and any app's query of a connection cache's ``entities`` table; P072 blocks
imports of JoeStar internals; P073 blocks any string naming the connection
cache.  Each is tested to fire on the real shapes found in apps and to stay
silent on docstrings, comments, writing a connection cache, and JoeStar's own
source.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from conformance.suite.checks.catalog_seam import SERIES, scan_path, scan_text


def _rule(
    src: str, rule_id: str, file: str = "app/x.py", app_type: str | None = "connector"
) -> list:
    """Findings of a single rule from a per-file scan of *src* at path *file* in an app of *app_type*."""
    return [f for f in scan_text(src, file, app_type=app_type) if f.rule_id == rule_id]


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


def test_p071_fires_on_a_publish_cache_path_without_a_reader_import() -> None:
    src = 'await store.download(f"{base}/{qn}/publish-cache-v2/{active}/part.parquet", local)\n'
    assert len(_rule(src, "P071")) == 1


def test_p071_fires_on_publish_cache_in_a_tarball_name_and_a_log() -> None:
    src = (
        'TARBALL = f"persistent-artifacts/apps/atlan-publish-app/state/{cqn}/publish-cache-v2.gz"\n'
        'log.info("Seeded staging from the Publish-Cache")\n'
    )
    assert sorted(f.line for f in _rule(src, "P071")) == [1, 2]


def test_p071_fires_on_gold_assets_scanned_by_type_status_or_guid() -> None:
    src = (
        "from pyiceberg.expressions import And, EqualTo, In\n"
        'table = catalog.load_table("gold.assets")\n'
        'table.scan(row_filter=And(In("asset_type", types), EqualTo("status", "ACTIVE")))\n'
    )
    fs = _rule(src, "P071")
    assert len(fs) == 1 and fs[0].line == 2


def test_p071_fires_on_a_gold_assets_write() -> None:
    src = 'catalog.load_table("gold.assets").append(rows)\n'
    assert len(_rule(src, "P071")) == 1


def test_p071_fires_on_the_identifier_tuple() -> None:
    src = 'table = self._catalog.load_table(("gold", "assets"))\n'
    fs = _rule(src, "P071")
    assert len(fs) == 1 and fs[0].line == 1


def test_p071_fires_on_gold_and_assets_held_in_separate_constants() -> None:
    src = (
        '_ASSETS_NS = "gold"\n'
        '_ASSETS_TABLE = "assets"\n'
        "assets_tbl = cat.load_table((_ASSETS_NS, _ASSETS_TABLE))\n"
    )
    assert [f.line for f in _rule(src, "P071")] == [3]


def test_p071_fires_on_gold_and_assets_joined_from_constants() -> None:
    src = (
        "class Reader:\n"
        '    ns = "gold"\n'
        '    table: str = "assets"\n'
        "    def a(self):\n"
        '        return cat.load_table(f"{self.ns}.{self.table}")\n'
        "    def b(self):\n"
        '        return cat.load_table(self.ns + "." + self.table)\n'
    )
    assert [f.line for f in _rule(src, "P071")] == [5, 7]


def test_p071_fires_on_gold_assets_in_sql() -> None:
    src = "duckdb.sql(\"SELECT guid FROM gold.assets WHERE asset_type = 'Table'\")\n"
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


def test_p071_silent_on_entities_sql_without_a_sql_reader() -> None:
    src = 'import pyarrow\nDOC = "SELECT * FROM entities is what the old checker ran"\n'
    assert _rule(src, "P071") == []


def test_p071_silent_in_joestar_itself() -> None:
    src = 'import sqlite3\nconn.execute("SELECT qual_name, type_name FROM entities")\n'
    assert _rule(src, "P071", file="packages/joestar/src/joestar/sources.py") == []


def test_p071_suppressed_inline() -> None:
    src = (
        "import sqlite3\n"
        "# conformance: ignore[P071] profiler matches its own column statistics\n"
        'conn.execute("SELECT * FROM entities WHERE qual_name = ?", (qn,))\n'
    )
    fs = _rule(src, "P071")
    assert len(fs) == 1 and fs[0].suppressed


def test_p071_fires_on_entities_when_the_file_names_the_cache() -> None:
    """No cache column in the SQL, but the database opened is the connection cache."""
    src = (
        "import sqlite3\n"
        'conn = sqlite3.connect(f"{CONNECTION_CACHE_ROOT}/{qn}.sqlite")\n'
        'conn.execute("SELECT name FROM entities")\n'
    )
    assert [f.line for f in _rule(src, "P071")] == [3]


def test_p071_silent_on_an_apps_own_entities_table() -> None:
    """An app's own SQLite ``entities`` table is not the connection cache."""
    src = (
        "import sqlite3\n"
        'conn = sqlite3.connect("state.db")\n'
        'conn.execute("SELECT id, kind FROM entities WHERE kind = ?", (k,))\n'
    )
    assert _rule(src, "P071", app_type="system") == []


def test_p071_silent_on_deleting_cache_rows() -> None:
    src = (
        "import sqlite3\n"
        'conn.execute("DELETE FROM entities WHERE qual_name LIKE ?", (prefix,))\n'
        'conn.execute("delete\\n  from entities")\n'
    )
    assert _rule(src, "P071") == []


def test_p071_silent_on_docstrings_and_comments() -> None:
    src = (
        '"""Reads gold.assets and the publish-cache-v2 tarball."""\n'
        "def seed():\n"
        '    """Seed the per-run publish-cache/ staging copy from gold.assets."""\n'
        "    # publish-cache and gold.assets are publish's\n"
        "    return 1\n"
    )
    assert _rule(src, "P071") == []


def test_p071_silent_on_gold_or_assets_alone() -> None:
    assert _rule('TIER = "gold"\n', "P071") == []
    assert (
        _rule('assets_dir = os.path.join(out, "transformed", "assets")\n', "P071") == []
    )


def test_p071_silent_on_gold_and_assets_that_never_meet() -> None:
    src = (
        'tier = "gold"\n'
        'output_subdir = "assets"\n'
        'log.info("tier %s", tier)\n'
        "path = os.path.join(out, output_subdir)\n"
    )
    assert _rule(src, "P071") == []


def test_p071_silent_on_other_gold_tables_and_an_apps_own_tables() -> None:
    src = (
        'catalog.load_table("gold.relational_asset_details_x")\n'
        'catalog.load_table("app.usage")\n'
        'catalog.load_table(("gold", "assets_history"))\n'
    )
    assert _rule(src, "P071") == []


@pytest.mark.parametrize("app_type", ["system", "utility", "Utility", None])
def test_p071_lets_system_and_field_apps_read_gold_assets_and_the_publish_cache(
    app_type: str | None,
) -> None:
    src = (
        'table = catalog.load_table("gold.assets")\n'
        'state = f"persistent-artifacts/apps/atlan-publish-app/state/{cqn}/publish-cache-v2"\n'
        '_NS = "gold"\n_TABLE = "assets"\n'
    )
    assert _rule(src, "P071", app_type=app_type) == []


def test_p071_still_flags_a_connection_cache_query_in_a_system_app() -> None:
    src = 'import sqlite3\nconn.execute("SELECT * FROM entities WHERE qual_name = ?", (qn,))\n'
    assert len(_rule(src, "P071", app_type="system")) == 1


def test_scan_path_reads_the_app_type_from_atlan_yaml(tmp_path: Path) -> None:
    src = 'table = catalog.load_table("gold.assets")\n'
    for app_type, expected in (("connector", 1), ("utility", 0)):
        root = tmp_path / app_type
        (root / "app").mkdir(parents=True)
        (root / "atlan.yaml").write_text(f"name: x\ntype: {app_type}\n")
        (root / "app" / "x.py").write_text(src)
        found = [
            f for f in scan_path(root / "app" / "x.py", root) if f.rule_id == "P071"
        ]
        assert len(found) == expected, app_type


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


def test_vendored_packages_joestar_is_scanned() -> None:
    """Only the repo root's ``packages/joestar/`` is exempt, not a nested copy of it."""
    src = "from joestar.snapshot import Snapshot\n"
    assert len(_rule(src, "P072", file="vendor/packages/joestar/internal.py")) == 1
    assert _rule(src, "P072", file="./packages/joestar/internal.py") == []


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


def test_p073_fires_once_on_a_name_split_across_a_plus() -> None:
    fs = _rule('key = "connection-" + f"cache/{qn}.sqlite"\n', "P073")
    assert len(fs) == 1 and fs[0].line == 1


def test_p073_fires_on_the_word_in_any_string() -> None:
    src = (
        'log.warning("connection-cache miss for %s", name)\n'
        'BUCKET_PREFIX = "Connection-Cache"\n'
        'ROOT = "concache"\n'
    )
    assert sorted(f.line for f in _rule(src, "P073")) == [1, 2, 3]


def test_all_three_rules_block() -> None:
    from conformance.suite.rules.catalog_seam import RULES
    from conformance.suite.schema.disposition import EnforcementTier

    tiers = {r.id: r.tier for r in RULES}
    assert tiers == {
        "P071": EnforcementTier.BLOCK,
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
