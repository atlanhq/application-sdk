#!/usr/bin/env python3
"""Script half of the Fivetran lineage-capability sheet. usage: fivetran.py <repo> [out]"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _etl_common import Repo, dump, fact, source_hash, usage

WATCHED = ["app/etl_records.py", "app/duckdb_pipeline.py", "app/lineage_finalize.py", "app/handler.py",
           "app/utils.py", "app/fivetran_app.py", "app/clients/__init__.py", "app/resources", "contract"]
CFG = "app/resources/connectors_config.json"
DST = "app/resources/destinations_config.json"
CAT = "app/resources/fivetran_connectors.json"
NODES = "contract/manifest-lineage-nodes.json"


def main(repo_path, out):
    r = Repo(repo_path, "atlan-fivetran-app")
    load = lambda rel: json.load(open(os.path.join(r.path, rel)))
    src_cfg, dst_cfg, cat = load(CFG), load(DST), load(CAT)
    nodes = load(NODES)

    points_to = {}

    def add(side, rel, cfg):
        for t in sorted(cfg):
            e = cfg[t]
            pkg = e["atlan_package_id"]
            slot = points_to.setdefault(pkg, {"as_source": [], "as_destination": []})
            slot[side].append(fact("script", r.cite(rel, r.json_key_line(rel, t)), fivetran_type=t,
                                   column_lineage_flag=bool(e.get("enable_column_level_lineage", False)),
                                   package_type=e.get("package_type"),
                                   name_only_match=bool(((e.get("table") or e.get("catalog") or {}).get("connector_match_config") or {}).get("qn_template"))))
    add("as_source", CFG, src_cfg)
    add("as_destination", DST, dst_cfg)
    for pkg, s in points_to.items():
        s["via"] = fact("script", r.cite(NODES, r.json_key_line(NODES, "keifu")), value="keifu" if "keifu" in nodes else "own")
        s["level"] = fact("script", r.cite(CFG, 1), value=(
            "column" if any(x["column_lineage_flag"] for x in s["as_source"] + s["as_destination"]) else "table"))

    cat_ids = sorted(i["id"] for i in cat["data"]["items"])
    mapped = set(src_cfg)
    summary = {
        "source_types_mapped": fact("script", r.cite(CFG, 1), value=len(src_cfg)),
        "source_types_column_flag": fact("script", r.cite(CFG, 1), value=sum(1 for v in src_cfg.values() if v.get("enable_column_level_lineage"))),
        "destination_types_mapped": fact("script", r.cite(DST, 1), value=len(dst_cfg)),
        "destination_types_column_flag": fact("script", r.cite(DST, 1), value=sum(1 for v in dst_cfg.values() if v.get("enable_column_level_lineage"))),
        "atlan_packages_reachable": fact("script", r.cite(CFG, 1), value=len(points_to)),
        "fivetran_catalog_connectors": fact("script", r.cite(CAT, 1), value=len(cat_ids)),
        "catalog_connectors_without_mapping": fact("script", r.cite(CAT, 1), value=len([i for i in cat_ids if i not in mapped]),
                                                  note="no mapping => typed Catalog placeholder (see unmapped rule in AI sheet)"),
        "mapped_types_missing_from_catalog": fact("script", r.cite(CFG, 1), value=sorted(t for t in mapped if t not in set(cat_ids))),
    }

    et, a, b = r.const("app/utils.py", "_CONNECTOR_TYPE_TO_ENTITY_TYPES")
    at, a2, b2 = r.const("app/etl_records.py", "ASSET_TYPES")
    va, a3, b3 = r.const("app/etl_records.py", "_VENDOR_ALIASES")
    sl, a4, b4 = r.const("app/etl_records.py", "SCOPE_LIMIT")
    vp, a5, b5 = r.class_const("app/duckdb_pipeline.py", "_FivetranDuckDBProcessor", "_VALID_PARENT_TYPES")
    sap, a6, b6 = r.class_const("app/duckdb_pipeline.py", "_FivetranDuckDBProcessor", "_SAP_ERP_PACKAGES")
    req, ra, rb = r.const("app/handler.py", "REQUIRED_FIVETRAN_TABLES")
    opt, oa, ob = r.const("app/handler.py", "OPTIONAL_FIVETRAN_TABLES")
    act, aa, ab = r.const("app/utils.py", "ACTIVE_TABLES")
    dial, da, db = r.dict_keys("app/clients/__init__.py", "_DIALECT_CONFIGS")
    auth, ua, ub = r.const("app/handler.py", "_FIVETRAN_API_AUTH_TYPES")

    constants = {
        "typing_overrides": fact("script", r.cite("app/utils.py", a, b), value={k: list(v) for k, v in sorted(et.items())}),
        "keifu_asset_types": fact("script", r.cite("app/etl_records.py", a2, b2), value=at),
        "keifu_vendor_aliases": fact("script", r.cite("app/etl_records.py", a3, b3), value={k: list(v) for k, v in va.items()}),
        "keifu_connection_scope_limit": fact("script", r.cite("app/etl_records.py", a4, b4), value=sl),
        "col_partial_valid_parent_types": fact("script", r.cite("app/duckdb_pipeline.py", a5, b5), value=sorted(vp)),
        "sap_erp_packages": fact("script", r.cite("app/duckdb_pipeline.py", a6, b6), value=sorted(sap)),
        "log_reader_dialects": fact("script", r.cite("app/clients/__init__.py", da, db), value=sorted(dial)),
        "api_auth_types": fact("script", r.cite("app/handler.py", ua, ub), value=sorted(auth)),
    }
    raw_material = [{
        "kind": "native",
        "what": "Fivetran Platform Connector log tables in the customer's warehouse destination (ACTIVE_TABLES)",
        "tables_required": fact("script", r.cite("app/handler.py", ra, rb), value=list(req)),
        "tables_optional": fact("script", r.cite("app/handler.py", oa, ob), value=list(opt)),
        "tables_loaded": fact("script", r.cite("app/utils.py", aa, ab), value=act),
        "by": "script", "cite": r.cite("app/utils.py", aa, ab)}]

    switches = []
    for rel in ["app/fivetran_app.py", "app/duckdb_pipeline.py", "app/utils.py", "app/handler.py", "app/lineage_finalize.py", "app/etl_records.py"]:
        for name, default, line in sorted(set(r.env_reads(rel)), key=lambda t: (t[0], t[2])):
            switches.append(fact("script", r.cite(rel, line), name=name, default=default, kind="env"))
    kargs = nodes["keifu"]["inputs"]["args"]
    for k in ("use_cache", "create_partial_assets", "enable_cll", "qn_strategy"):
        switches.append(fact("script", r.cite(NODES, r.json_key_line(NODES, k)),
                             name=f"keifu.{k}", default=kargs[k], kind="dag-arg"))
    cll_line = r.find_line("app/duckdb_pipeline.py", "cll_enabled = src_cll_enabled and dst_cll_enabled")
    switches.append(fact("script", r.cite("app/duckdb_pipeline.py", cll_line), name="column-lineage-per-record",
                         default="src.enable_column_level_lineage AND dst.enable_column_level_lineage", kind="rule"))

    dag = [{"node": k, "workflow_type": v["inputs"]["workflow_type"], "app": v["app_name"],
            "depends_on": v.get("depends_on", {}).get("node_id")} for k, v in nodes.items()]
    dag = [fact("script", r.cite(NODES, 1), **d) for d in dag]

    sheet = {"schema": "lineage-capabilities/v0", "app": "atlan-fivetran-app", "generated_by": "script",
             "commit": r.sha[:7], "source_hash": source_hash(r.path, WATCHED), "watched_paths": WATCHED,
             "raw_material": raw_material, "points_to": points_to, "summary": summary, "constants": constants,
             "switches": switches, "dag": dag}
    dump(sheet, out)


if __name__ == "__main__":
    if len(sys.argv) < 2:
        usage()
    here = os.path.dirname(os.path.abspath(__file__))
    main(sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else os.path.join(here, "..", "sheets", "fivetran.script.yaml"))
