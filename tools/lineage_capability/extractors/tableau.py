#!/usr/bin/env python3
"""Script half of the Tableau lineage capability sheet. Usage: tableau.py <repo-path> [out.yaml]
Deterministic: parses with ast/json only, no imports of app code, no timestamps."""
import ast
import json
import pathlib
import re
import sys

sys.path.insert(0, str(pathlib.Path(__file__).parent))
from _common import Repo, config_defaults, dag_of, dump  # noqa: E402

APP = "atlan-tableau-app"
SQL = "app/lineage/bi_sql.py"
BIBI = "app/lineage/bi_bi.py"
GEN = "app/lineage/_helpers/generic_connection.py"
DBS = "app/extracts/database_server.py"
MANIFEST = "app/generated/manifest.json"
CONFIGMAP = "app/generated/tableau.json"
WATCHED = ["app/lineage/**/*.py", DBS, MANIFEST, CONFIGMAP, "contract/app.pkl", "app/contracts.py"]
PLUMBING = {"connection", "credential-guid"}


def special_connection_types(repo: Repo):
    """String constants that `connection_type` is compared against in bi_sql.py (== / in), with line numbers."""
    out: dict[str, list[int]] = {}
    for n in ast.walk(repo.tree(SQL)):
        if isinstance(n, ast.Compare) and isinstance(n.left, ast.Name) and n.left.id == "connection_type":
            for op, c in zip(n.ops, n.comparators):
                if isinstance(op, (ast.Eq, ast.In)):
                    vals = []
                    if isinstance(c, ast.Constant) and isinstance(c.value, str):
                        vals = [c.value]
                    elif isinstance(c, (ast.List, ast.Tuple, ast.Set)):
                        vals = [e.value for e in c.elts if isinstance(e, ast.Constant) and isinstance(e.value, str)]
                    elif isinstance(c, ast.Name):  # e.g. HIVE_CONNECTION_TYPES
                        lit, _, _ = repo.literal(SQL, c.id)
                        vals = sorted(lit) if lit else []
                    for v in vals:
                        out.setdefault(v, []).append(n.lineno)
    return {k: sorted(set(v)) for k, v in sorted(out.items())}


def ars_gates(repo: Repo):
    """Minimum populated components in _ars_filter: {'table': N, 'column': M} from `populated < N` under an is_column test."""
    f = repo.functions(SQL)["_ars_filter"]
    gates = {}
    for n in ast.walk(f):
        if isinstance(n, ast.If) and isinstance(n.test, ast.BoolOp) or isinstance(n, ast.If):
            t = ast.unparse(n.test)
            m = re.search(r"populated < (\d+)", t)
            if m:
                gates["table" if "not is_column" in t else "column"] = (int(m.group(1)), n.lineno)
    return gates, f.lineno


def within_bi_bi(repo: Repo):
    tree = repo.tree(BIBI)
    consts = {}
    for n in ast.walk(tree):
        if isinstance(n, ast.ClassDef) and n.name == "TableauAtlasTypes":
            for b in n.body:
                if isinstance(b, ast.Assign):
                    consts[b.targets[0].id] = b.value.value
    fns = repo.functions(BIBI)

    def specs(fn):
        out = []
        for c in ast.walk(fn):
            if isinstance(c, ast.Call) and getattr(c.func, "id", "") == "ProcessNodeSpec":
                kw = {k.arg: k.value for k in c.keywords}
                r = lambda v: consts.get(v.attr) if isinstance(v, ast.Attribute) else None  # noqa: E731
                out.append({"from": r(kw["input_type"]), "to": r(kw["output_type"]), "kind": kw["kind"].value, "lineno": c.lineno, "end": c.end_lineno,
                            "from_card": kw["input_cardinality"].attr, "to_card": kw["output_cardinality"].attr})
        return out

    base = specs(fns["_bi_bi_specs"])
    gated = specs(fns["_workbook_specs"])
    gate = None
    for n in ast.walk(fns["_bi_bi_specs"]):
        if isinstance(n, ast.If) and "_workbook_specs" in ast.unparse(n):
            gate = ast.unparse(n.test)
    return base, gated, gate


def build(repo: Repo) -> dict:
    S = lambda **kw: {"by": "script", **kw}  # noqa: E731
    repl, ra, rb = repo.literal(SQL, "dialect_replacement_mapping")
    dtn, da, db_ = repo.literal(SQL, "dialect_to_type_names")
    dflt, fa, fb = repo.literal(SQL, "default_type_names")
    generic, ga, gb = repo.literal(GEN, "GENERIC_CONNECTION_TYPES")
    db2ct, ca, cb = repo.literal(GEN, "DATABASE_NAME_TO_CONNECTION_TYPE")
    host2eng, ha, hb = repo.literal(DBS, "HOST_SUFFIX_TO_ENGINE")
    special = special_connection_types(repo)
    gates, gl = ars_gates(repo)

    # _ars_search dict constants
    ars = {}
    srch = repo.functions(SQL)["_ars_search"]
    for n in ast.walk(srch):
        if isinstance(n, ast.Dict):
            for k, v in zip(n.keys, n.values):
                if isinstance(k, ast.Constant) and k.value in ("noMatchAction", "lookupResultHandling") and isinstance(v, ast.Constant):
                    ars[k.value] = (v.value, n.lineno)
    envs, seen = [], set()
    for n, d, r, a, b, _ in repo.env_reads(["app/lineage/*.py"]):
        if n not in seen:
            seen.add(n)
            envs.append({"name": n, "default": d, "by": "script", "cite": repo.cite(r, a, b)})

    # connectors Tableau is explicitly steered to: renames + generic-detection targets
    targets: dict[str, dict] = {}

    def add(conn, key, val):
        targets.setdefault(conn, {}).setdefault(key, []).append(val)

    for ct, conn in repl.items():
        add(conn, "renamed_from_connection_type", ct)
    for dbn, ct in db2ct.items():
        add(repl.get(ct, ct), "generic_jdbc_detect_by_database_name", dbn)
    for suf, eng in host2eng.items():
        add(eng, "generic_jdbc_detect_by_host_suffix", suf)
    points_to = {}
    for conn in sorted(targets):
        e = {k: S(value=sorted(v), cite=repo.cite(SQL, ra, rb) if k.startswith("renamed") else (repo.cite(GEN, ca, cb) if "database_name" in k else repo.cite(DBS, ha, hb))) for k, v in sorted(targets[conn].items())}
        e["via"] = S(value="ARS", cite=repo.cite(SQL, srch.lineno, srch.end_lineno))
        e["match_types"] = S(value=[*dflt, *dtn.get(conn, [])], cite=repo.cite(SQL, fa, fb))
        e["needs_crawled"] = S(value=True, why="noMatchAction is drop", cite=repo.cite(SQL, ars["noMatchAction"][1]))
        points_to[conn] = e

    base, gated, gate = within_bi_bi(repo)
    within = []
    for s in base:
        within.append({"from": [s["from"]], "to": [s["to"]], "level": None, "via": "crawler", "gate": None, "kind": s["kind"], "by": "script", "cite": repo.cite(BIBI, s["lineno"], s["end"])})
    for s in gated:
        within.append({"from": [s["from"]], "to": [s["to"]], "level": None, "via": "crawler", "gate": gate, "kind": s["kind"], "by": "script", "cite": repo.cite(BIBI, s["lineno"], s["end"])})

    dag = dag_of(repo, MANIFEST)
    cm = config_defaults(repo, CONFIGMAP)
    switches = []
    for p, nodes in dag["wired"].items():
        if p not in cm or p in PLUMBING:
            continue
        py = p.replace("-", "_")
        e = {"name": p, "default": cm[p].get("default"), "wired_to_lineage_nodes": nodes,
             "referenced_in": repo.identifier_refs(["app/lineage/**/*.py"], py), "by": "script",
             "cite": repo.cite(CONFIGMAP, repo.line_of(CONFIGMAP, f'"{p}": {{'))}
        pd, pl = repo.pydantic_default("app/contracts.py", py)
        if pl:
            e["input_contract_default"] = pd
            e["input_contract_cite"] = repo.cite("app/contracts.py", pl)
            e["default_drift"] = pd != cm[p].get("default")
        switches.append(e)

    return {
        "schema": "lineage-capabilities/v0",
        "app": APP,
        "commit": repo.sha,
        "source_hash": repo.source_hash(WATCHED),
        "watched_paths": WATCHED,
        "workflow": {"crawler": {"nodes": dag["nodes"]}, "miner": S(value=None, why="no miner entrypoint in atlan.yaml/manifest", cite=repo.cite(MANIFEST, 1))},
        "ars": {
            "no_match_action": S(value=ars["noMatchAction"][0], cite=repo.cite(SQL, ars["noMatchAction"][1])),
            "lookup_result_handling": S(value=ars["lookupResultHandling"][0], cite=repo.cite(SQL, ars["lookupResultHandling"][1])),
            "min_populated_components": S(value={k: v[0] for k, v in sorted(gates.items())}, cite=repo.cite(SQL, gl)),
            "default_match_types": S(value=dflt, cite=repo.cite(SQL, fa, fb)),
            "connector_subtype_match_types": S(value=dtn, cite=repo.cite(SQL, da, db_)),
        },
        "connection_type_handling": {
            "renames": S(value=repl, cite=repo.cite(SQL, ra, rb)),
            "special_cased_in_bi_sql": S(value={k: v for k, v in special.items()}, cite=repo.cite(SQL, min(min(v) for v in special.values()), max(max(v) for v in special.values()))),
            "generic_connection_types": S(value=sorted(generic), cite=repo.cite(GEN, ga, gb)),
            "generic_detect_by_database_name": S(value=db2ct, cite=repo.cite(GEN, ca, cb)),
            "generic_detect_by_host_suffix": S(value=host2eng, cite=repo.cite(DBS, ha, hb)),
        },
        "points_to_explicit": points_to,
        "within_system": within,
        "switches": switches,
        "env_switches": envs,
    }


if __name__ == "__main__":
    repo = Repo(sys.argv[1], APP)
    out = sys.argv[2] if len(sys.argv) > 2 else str(pathlib.Path(__file__).parent.parent / "sheets" / "tableau.script.yaml")
    dump(out, build(repo))
