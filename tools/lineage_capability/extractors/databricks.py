#!/usr/bin/env python3
"""Script half of the Databricks lineage-capability sheet. Usage: databricks.py <repo-path> [out.yaml]"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _wh_common as C  # noqa: E402

APP = "atlan-databricks-app"
WATCHED = [
    "app/generated/*/manifest.json",
    "app/generated/crawler/databricks-crawler.json",
    "app/generated/miner/databricks-miner.json",
    "contract/*.pkl",
    "atlan.yaml",
    "app/lineage/sql/*.sql",
    "app/extract/sql/queries/lineage/*.sql",
    "app/lineage/config.py",
    "app/lineage/transform/raw_lineage_processor.py",
    "app/lineage/transform/process_builder.py",
    "app/lineage/extractors/sql_builder.py",
    "app/crawler/contracts.py",
    "app/crawler/app.py",
    "app/extract/models/lineage.py",
    "app/transform/duckdb/*lineage*.py",
    "app/transform/duckdb/table_transformer.py",
]
LINEAGE_SQL = ["app/lineage/sql/*.sql", "app/extract/sql/queries/lineage/*.sql"]


def build(repo):
    ctx = C.Ctx(repo, APP)
    ui_props, ui_defaults = C.load_ui(ctx, {
        "crawler": "app/generated/crawler/databricks-crawler.json",
        "miner": "app/generated/miner/databricks-miner.json",
    })
    wfs = C.extract_workflows(ctx, ["crawler", "miner", "tags-reverse-sync"], ui_defaults)
    code_defaults = (C.py_field_defaults(ctx, "app/lineage/config.py")
                     + C.py_field_defaults(ctx, "app/crawler/contracts.py")
                     + C.py_resolve_calls(ctx, "app/lineage/config.py"))
    code_defaults.sort(key=lambda d: (d["name"], d["source"], d["cite"]))
    tmap, s, e = C.py_dict_literal(ctx, "app/lineage/transform/raw_lineage_processor.py", "_LINEAGE_TYPE_TO_ATLAS")
    fb, s2, e2 = C.py_dict_literal(ctx, "app/lineage/transform/raw_lineage_processor.py", "_FALLBACK_TYPES")
    h, files = C.source_hash(ctx, WATCHED)
    return {
        "schema": "lineage-capabilities/v0 (script half)",
        "app": APP,
        "commit": ctx.sha,
        "source_hash": h,
        "watched_paths": WATCHED,
        "watched_files_hashed": len(files),
        "workflows": wfs,
        "switches": C.switches(ctx, wfs, ui_props, code_defaults),
        "ui_props_literal_in_lineage_node": C.not_wired_ui(ctx, wfs, ui_props),
        "lineage_sql": [C.sql_refs(ctx, r) for r in ctx.expand(LINEAGE_SQL)],
        "system_tables_in_python_strings": C.system_table_scan(ctx),
        "uc_type_to_atlas_type": {"map": tmap, "fallbacks": fb, "by": "script",
                                  "cite": ctx.cite("app/lineage/transform/raw_lineage_processor.py", s, e)},
        "points_to_scan": C.foreign_type_scan(ctx),
    }


if __name__ == "__main__":
    C.cli(build, "databricks")
