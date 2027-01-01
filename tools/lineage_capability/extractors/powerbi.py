#!/usr/bin/env python3
"""Script half of the Power BI lineage capability sheet. Usage: powerbi.py <repo-path> [out.yaml]
Deterministic: parses with ast/json only, no imports of app code, no timestamps."""
import ast
import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).parent))
from _common import Repo, config_defaults, dag_of, dump  # noqa: E402

APP = "atlan-powerbi-app"
MAIN = "app/lineage/main.py"
PU = "app/lineage/process_utils.py"
WF = "app/lineage_workflow.py"
CRAWLER_MANIFEST = "contract/generated/crawler/manifest.json"
MINER_MANIFEST = "contract/generated/miner/manifest.json"
CONFIGMAP = "contract/generated/crawler/powerbi-crawler.json"
PLUMBING = {"connection", "credential-guid"}  # identity/credential params, not lineage switches
WATCHED = ["app/lineage/**/*.py", WF, CRAWLER_MANIFEST, MINER_MANIFEST, CONFIGMAP, "contract/app.pkl"]


def build(repo: Repo) -> dict:
    S = lambda **kw: {"by": "script", **kw}  # noqa: E731
    mfn, a1, b1 = repo.literal(MAIN, "_M_FUNCTION_TO_CONNECTOR")
    src, a2, b2 = repo.literal(MAIN, "_POWERBI_SOURCE_TO_CONNECTOR")
    sql_srcs, a3, b3 = repo.literal(MAIN, "_ATLAN_SUPPORTED_SQL_SOURCES")
    no_db, a4, b4 = repo.literal(MAIN, "_NO_DB_LEVEL_SOURCES")
    cs_unsafe, a5, b5 = repo.literal(MAIN, "_CONNSTRING_DB_UNSAFE_SOURCES")
    shaped, a6, b6 = repo.literal(PU, "_TABLE_SHAPED_TYPE_NAMES")
    cascades, a7, b7 = repo.literal(PU, "_CONNECTOR_CASCADES")

    # ARS blocks + noMatchAction / lookup constants straight from dict literals in process_utils
    fns = repo.functions(PU)
    blocks = sorted(n[len("_build_ars_"):-len("_input_block")] for n in fns if n.startswith("_build_ars_") and n.endswith("_input_block"))
    no_match = sorted({ast.literal_eval(v) for n in ast.walk(repo.tree(PU)) if isinstance(n, ast.Dict)
                       for k, v in zip(n.keys, n.values)
                       if isinstance(k, ast.Constant) and k.value == "noMatchAction" and isinstance(v, ast.Constant)})
    nm_line = min(n.lineno for n in ast.walk(repo.tree(PU)) if isinstance(n, ast.Dict)
                  and any(isinstance(k, ast.Constant) and k.value == "noMatchAction" for k in n.keys))

    # parent/column type names the identity builder can choose
    bi = repo.functions(MAIN)["_build_ars_identity"]
    ptypes = sorted({kw.value.value for c in ast.walk(bi) if isinstance(c, ast.Call) for kw in c.keywords
                     if kw.arg in ("parent_type_name", "column_type_name") and isinstance(kw.value, ast.Constant)})
    ptypes_lines = (bi.lineno, bi.end_lineno)

    # connector -> M functions
    by_conn: dict[str, list[str]] = {}
    for fn, c in mfn.items():
        by_conn.setdefault(c, []).append(fn)
    ds_by_conn: dict[str, list[str]] = {}
    for k, c in src.items():
        ds_by_conn.setdefault(c, []).append(k)
    all_conns = sorted(set(by_conn) | set(ds_by_conn) | set(sql_srcs))

    points_to = {}
    for c in all_conns:
        e = {}
        e["m_functions"] = S(value=sorted(by_conn.get(c, [])), cite=repo.cite(MAIN, a1, b1))
        e["datasource_types"] = S(value=sorted(ds_by_conn.get(c, [])), cite=repo.cite(MAIN, a2, b2))
        e["in_supported_sql_sources"] = S(value=c in sql_srcs, cite=repo.cite(MAIN, a3, b3))
        if c in by_conn:
            e["via"] = S(value="ARS", cite=repo.cite(PU, nm_line))
            e["levels_emitted"] = S(value=[b for b in blocks if b in ("table", "column")], cite=repo.cite(PU, fns["_build_ars_table_input_block"].lineno, fns["_build_ars_column_input_block"].end_lineno))
            e["needs_crawled"] = S(value=True, why="noMatchAction is drop: unresolved refs are discarded", cite=repo.cite(PU, nm_line))
        else:
            e["m_function_allowlist"] = S(value=False, why="no M function maps to this connector in _M_FUNCTION_TO_CONNECTOR", cite=repo.cite(MAIN, a1, b1))
        if c in no_db:
            e["no_database_level"] = S(value=True, cite=repo.cite(MAIN, a4, b4))
        if c in cs_unsafe:
            e["connstring_db_unsafe"] = S(value=True, cite=repo.cite(MAIN, a5, b5))
        if c in cascades:
            e["resolver_connector_cascade"] = S(value=cascades[c], cite=repo.cite(PU, a7, b7))
        points_to[c] = e

    # workflow DAG
    crawler = dag_of(repo, CRAWLER_MANIFEST)
    miner = dag_of(repo, MINER_MANIFEST)
    cm = config_defaults(repo, CONFIGMAP)

    # switches: configmap params wired into a lineage DAG node + pydantic default drift
    switches = []
    for p, nodes in crawler["wired"].items():
        if p not in cm or p in PLUMBING:
            continue
        py = p.replace("-", "_")
        pdef, pline = repo.pydantic_default(WF, py)
        cdef = cm[p].get("default")
        e = {"name": p, "default": cdef, "referenced_in": repo.identifier_refs(["app/lineage/*.py", WF], py), "wired_to_lineage_nodes": nodes, "by": "script",
             "cite": repo.cite(CONFIGMAP, repo.line_of(CONFIGMAP, f'"{p}": {{'))}
        if pline:
            e["lineage_input_default"] = pdef
            e["lineage_input_cite"] = repo.cite(WF, pline)
            if isinstance(cdef, str) and isinstance(pdef, (dict, list)):
                cdef = json.loads(cdef)
            e["default_drift"] = (pdef != cdef) and not (pdef in ("", None) and cdef in ("", None))
        switches.append(e)
    envs, seen = [], set()
    for n, d, r, a, b, _ in repo.env_reads(["app/lineage/*.py", WF]):
        if n not in seen:
            seen.add(n)
            envs.append({"name": n, "default": d, "by": "script", "cite": repo.cite(r, a, b)})

    return {
        "schema": "lineage-capabilities/v0",
        "app": APP,
        "commit": repo.sha,
        "source_hash": repo.source_hash(WATCHED),
        "watched_paths": WATCHED,
        "workflow": {
            "crawler": {"nodes": crawler["nodes"]},
            "miner": {"nodes": miner["nodes"],
                      "has_lineage_node": S(value=any(n["is_lineage_node"] for n in miner["nodes"].values()), cite=repo.cite(MINER_MANIFEST, 1))},
        },
        "ars": {
            "builders": S(value=blocks, cite=repo.cite(PU, min(f.lineno for f in fns.values() if f.name.startswith("_build_ars_")))),
            "no_match_action": S(value=no_match, cite=repo.cite(PU, nm_line)),
            "table_shaped_match_types": S(value=shaped, cite=repo.cite(PU, a6, b6)),
            "identity_type_names_chosen_by_builder": S(value=ptypes, cite=repo.cite(MAIN, *ptypes_lines)),
        },
        "points_to": points_to,
        "switches": switches,
        "env_switches": envs,
    }


if __name__ == "__main__":
    repo = Repo(sys.argv[1], APP)
    out = sys.argv[2] if len(sys.argv) > 2 else str(pathlib.Path(__file__).parent.parent / "sheets" / "powerbi.script.yaml")
    dump(out, build(repo))
