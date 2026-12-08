#!/usr/bin/env python3
"""Script half of the Snowflake lineage-capability sheet. Usage: snowflake.py <repo-path> [out.yaml]"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _wh_common as C  # noqa: E402

APP = "atlan-snowflake-app"
WATCHED = [
    "app/generated/*/manifest.json",
    "app/generated/crawler/snowflake-crawler.json",
    "app/generated/miner/snowflake-miner.json",
    "contract/*.pkl",
    "contract/manifest-extract-args*.json",
    "atlan.yaml",
    "app/sql/miner/*.sql",
    "app/sql/*/extraction/*stage*.sql",
    "app/sql/*/extraction/*pipe*.sql",
    "app/sql/*/extraction/*stream*.sql",
    "app/sql/*/extraction/*share*.sql",
    "app/sql/*/extraction/*listing*.sql",
    "app/sql/*/extraction/*semantic*.sql",
    "app/extract/models.py",
    "app/extract/semantic_views.py",
    "app/extract/shares_contract.py",
    "app/extract/dbt_artifacts.py",
    "app/transform/templates/*.yaml",
    "app/pipeline/crawler/shared_tasks.py",
    "app/pipeline/crawler/is_/orchestration.py",
    "app/pipeline/crawler/au/orchestration.py",
    "app/pipeline/miner/tasks.py",
    "app/handler/preflight/registry.py",
]
LINEAGE_SQL = ["app/sql/miner/extract_miner_query_history.sql",
               "app/sql/*/extraction/*stage*.sql", "app/sql/*/extraction/*pipe*.sql",
               "app/sql/*/extraction/*stream*.sql", "app/sql/*/extraction/*share*.sql",
               "app/sql/*/extraction/*listing*.sql", "app/sql/*/extraction/*semantic*.sql"]


def build(repo):
    ctx = C.Ctx(repo, APP)
    ui_props, ui_defaults = C.load_ui(ctx, {
        "crawler": "app/generated/crawler/snowflake-crawler.json",
        "miner": "app/generated/miner/snowflake-miner.json",
    })
    wfs = C.extract_workflows(ctx, ["crawler", "miner"], ui_defaults)
    code_defaults = C.py_field_defaults(ctx, "app/extract/models.py")
    code_defaults.sort(key=lambda d: (d["name"], d["source"], d["cite"]))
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
        "definition_bearing_templates": C.definition_templates(ctx, "app/transform/templates/*.yaml"),
        "points_to_scan": C.foreign_type_scan(ctx),
    }


if __name__ == "__main__":
    C.cli(build, "snowflake")
