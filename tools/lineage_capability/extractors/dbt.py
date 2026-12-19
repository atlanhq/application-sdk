#!/usr/bin/env python3
"""Script half of the dbt lineage-capability sheet. usage: dbt.py <repo> [out]"""
import ast
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _etl_common import Repo, dump, fact, source_hash, usage

WATCHED = ["app/etl_records", "app/dbt_logic/lineage", "app/dbt_logic/constants.py", "app/dbt_logic/models.py",
           "app/dbt_logic/dbt_asset_processors/dbt_utils.py", "app/dbt_logic/extraction/cloud.py", "app/dbt.py",
           "app/resolver_snapshot.py", "contract/app.pkl"]
REC, RECS = "app/etl_records/records.py", "app/etl_records/adapter.py"
PKL = "contract/app.pkl"


def pkl_value(v):
    v = v.strip().rstrip(",")
    if v in ("true", "false"):
        return v == "true"
    m = re.fullmatch(r'"(.*)"', v)
    if m:
        return m.group(1)
    m = re.fullmatch(r"List\((.*)\)", v)
    if m:
        return [x.strip().strip('"') for x in m.group(1).split(",")]
    return v


def pkl_block(lines, header, start=0):
    """(start, end) 1-based inclusive of the brace block opened on the first line >= start containing `header`."""
    for i in range(start, len(lines)):
        if header in lines[i]:
            depth = 0
            for j in range(i, len(lines)):
                depth += lines[j].count("{") - lines[j].count("}")
                if depth == 0:
                    return i + 1, j + 1
    raise KeyError(header)


def pkl_assigns(lines, a, b):
    out = []
    for i in range(a, b):
        m = re.match(r'\s*\["([^"]+)"\]\s*=\s*(?!new )(.+)$', lines[i])
        if m and not m.group(2).startswith("#"):
            out.append((m.group(1), pkl_value(m.group(2)), i + 1))
    return out


def class_strs(r, rel, cls):
    for c in r.tree(rel).body:
        if isinstance(c, ast.ClassDef) and c.name == cls:
            return {n.targets[0].id: ast.literal_eval(n.value) for n in c.body
                    if isinstance(n, ast.Assign) and isinstance(n.targets[0], ast.Name) and isinstance(n.value, ast.Constant)}
    raise KeyError(cls)


def main(repo_path, out):
    r = Repo(repo_path, "atlan-dbt-app")
    lines = open(os.path.join(r.path, PKL)).read().split("\n")
    C = lambda rel, a, b=None: r.cite(rel, a, b)

    exact, a, b = r.const(REC, "MATERIALIZED_TYPE_TO_ASSET_TYPE")
    tol, ta, tb = r.const(REC, "WAREHOUSE_TOLERANT_TYPES")
    blk, ba, bb = r.const(REC, "ETL_PROCESS_BLOCK")
    pt, pa, pb = r.const(REC, "DBT_PASS_THROUGH_KEYS")
    rf, fa, fb = r.const(RECS, "RECORD_FIELDS")
    mp, ma, mb = r.const("app/dbt_logic/models.py", "CUSTOM_ADAPTER_MAPPING")
    eph = [c for c in r.str_compares(REC, "has_physical_form")]
    lang = [c for c in r.str_compares(RECS, "load_kind") if c[0].endswith(".get('language')")]
    adapters = r.in_tuple("app/dbt_logic/extraction/cloud.py", "get_adapter_from_project")
    mpat = class_strs(r, "app/dbt_logic/constants.py", "MetadataPatterns")
    dep = class_strs(r, "app/dbt_logic/constants.py", "DependencyPrefixes")
    envs = r.env_reads("app/dbt_logic/constants.py") + r.env_reads("app/constants.py")
    joestar_line = r.find_line("app/dbt.py", "from joestar import")

    materialisation = {
        "exact_type_map": fact("script", C(REC, a, b), value=exact),
        "tolerant_candidate_types": fact("script", C(REC, ta, tb), value=tol),
        "excluded_materialisations": [fact("script", C(REC, ln), value=v, op=op, rule="no warehouse record emitted (has_physical_form)")
                                      for _, op, v, ln in eph if op == "NotEq"],
        "excluded_languages_for_column_lineage": [fact("script", C(RECS, ln), value=v, op=op, rule="compiled SQL not indexed => no sql sent => no column lineage")
                                                  for _, op, v, ln in lang],
        "seed_warehouse_hint": fact("script", C(RECS, r.find_line(RECS, "dep_type == DBT_SEED_TYPE"), r.find_line(RECS, "dep_type == DBT_SEED_TYPE") + 1), value=["Table"]),
        "snowflake_dynamic_table_hinted": fact("script", C(REC, ta, tb), value="SnowflakeDynamicTable" in tol or "SnowflakeDynamicTable" in exact.values(),
                                               note="False => dynamic_table models fall in neither the exact map nor the tolerant set"),
    }
    adapter_sec = {
        "typed_warehouse_adapters": fact("script", C("app/dbt_logic/extraction/cloud.py", adapters[0][1]), value=adapters[0][0]) if adapters else None,
        "custom_adapter_mapping": fact("script", C("app/dbt_logic/models.py", ma, mb), value=mp),
        "resolver": fact("script", C("app/dbt.py", joestar_line), value="joestar", note="from joestar import CatalogScope (resolver_snapshot activity)"),
    }
    records = {
        "etl_process_block": fact("script", C(REC, ba, bb), value=blk),
        "pass_through_keys": fact("script", C(REC, pa, pb), value=[list(x) for x in pt]),
        "record_fields": fact("script", C(RECS, fa, fb), value=list(rf)),
        "asset_match_rule": fact("script", C(REC, r.find_line(REC, "ASSET_MATCH_RULE_FULL_QN =")), value=r.const(REC, "ASSET_MATCH_RULE_FULL_QN")[0]),
        "published_dbt_types": [fact("script", C(RECS, r.find_line(RECS, f"{n} = ")), name=n, value=r.const(RECS, n)[0]) for n in ("DBT_MODEL_TYPE", "DBT_SEED_TYPE", "DBT_SOURCE_TYPE")],
        "metadata_patterns": fact("script", C("app/dbt_logic/constants.py", r.find_line("app/dbt_logic/constants.py", "class MetadataPatterns")), value=mpat),
        "dependency_prefixes": fact("script", C("app/dbt_logic/constants.py", r.find_line("app/dbt_logic/constants.py", "class DependencyPrefixes")), value=dep),
    }

    # --- contract/app.pkl (line-based; no pkl parser available) ---
    ks, ke = pkl_block(lines, '["keifu"] = new DAGNode')
    ps, pe = pkl_block(lines, '["publish"] = new PublishNode')
    ls, le = pkl_block(lines, '["publish-lineage"] = new LineagePublishNode')
    keifu_args = {k: fact("script", C(PKL, ln), value=v) for k, v, ln in pkl_assigns(lines, ks, ke)
                  if k in ("use-cache", "parsing-mode", "qn-strategy", "coverage-scope-target-asset-types")}
    dag = [fact("script", C(PKL, ks, ke), node="keifu", app="query-intelligence", workflow="KeifuWorkflow"),
           fact("script", C(PKL, ps, pe), node="publish", note="publishes dbt entities + builds connection cache for keifu"),
           fact("script", C(PKL, ls, le), node="publish-lineage", note="publishes DbtProcess/DbtColumnProcess from keifu")]
    switches = []
    for i, l in enumerate(lines):
        m = re.match(r'\s*\["([^"]+)"\]\s*=\s*new BooleanInput', l)
        if m:
            _, e = pkl_block(lines, l.strip(), i)
            d = [pkl_value(x.split("=", 1)[1]) for x in lines[i:e] if re.match(r"\s*defaultSelection\s*=", x)]
            switches.append(fact("script", C(PKL, i + 1, e), name=m.group(1), default=d[0] if d else None, kind="ui-boolean"))
        m = re.match(r'\s*\["([^"]+)"\]\s*=\s*new Radio', l)
        if m:
            _, e = pkl_block(lines, l.strip(), i)
            body = lines[i:e]
            d = [pkl_value(x.split("=", 1)[1]) for x in body if re.match(r"\s*default\s*=", x)]
            pv = [re.match(r'\s*\["([^"]+)"\]', x).group(1) for x in body if re.match(r'\s*\["[^"]+"\]\s*=\s*"', x) and "possibleValues" not in x]
            switches.append(fact("script", C(PKL, i + 1, e), name=m.group(1), default=d[0] if d else None, kind="ui-radio", values=pv))
    for n, d, ln in envs:
        switches.append(fact("script", C("app/dbt_logic/constants.py", ln), name=n, default=d, kind="env"))

    sheet = {"schema": "lineage-capabilities/v0", "app": "atlan-dbt-app", "generated_by": "script",
             "commit": r.sha[:7], "source_hash": source_hash(r.path, WATCHED), "watched_paths": WATCHED,
             "materialisation": materialisation, "adapters": adapter_sec, "etl_records": records,
             "keifu_args": keifu_args, "dag": dag, "switches": sorted(switches, key=lambda s: (s["kind"], s["name"]))}
    dump(sheet, out)


if __name__ == "__main__":
    if len(sys.argv) < 2:
        usage()
    here = os.path.dirname(os.path.abspath(__file__))
    main(sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else os.path.join(here, "..", "sheets", "dbt.script.yaml"))
