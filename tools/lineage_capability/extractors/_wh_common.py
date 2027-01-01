"""Shared deterministic helpers for the warehouse-connector (databricks, snowflake) extractors.

stdlib + pyyaml only. No timestamps, no set iteration order, no absolute paths in output.
JSON "line numbers" are found by scanning raw text for `"key": {` (text-based, deterministic);
Python facts use `ast` (lineno/end_lineno); SQL FROM/JOIN refs use a small regex (flagged `via: regex`).
"""
from __future__ import annotations

import ast
import glob
import hashlib
import json
import os
import re
import subprocess
import sys

import yaml

# UI property / field names that plausibly gate lineage or its raw material.
KEYWORDS = (
    "lineage", "stage", "semantic", "dashboard", "genie", "model", "skill", "share", "listing",
    "path-level", "temp-path", "lookback", "latency", "indirect", "sharded", "native", "fallback",
    "routine", "parent-job", "orphan", "extract-strategy", "extraction-method", "popularity",
    "sql-warehouse", "query-history", "etl-context", "first-run",
)
LINEAGE_WORKFLOW_TYPES = ("QueryIntelligenceWorkflow", "LineageWorkflow", "KeifuWorkflow")

# Atlas type names of OTHER systems; zero hits in app code is itself a (negative) fact.
FOREIGN_TYPES = (
    "S3Object", "S3Bucket", "ADLSObject", "ADLSContainer", "GCSObject", "KafkaTopic", "TableauDatasource",
    "PowerBITable", "PowerBIDataset", "LookerExplore", "DbtModel", "AirflowTask", "FivetranConnector",
    "SparkJob", "FabricSemanticModelTable", "SigmaDataElement", "BigqueryTable", "RedshiftTable",
    "PostgresTable", "MongoDBCollection",
)


class Ctx:
    def __init__(self, repo: str, app: str):
        self.repo = os.path.abspath(repo)
        self.app = app
        self.sha = git_short(self.repo)

    def cite(self, rel: str, s: int | None = None, e: int | None = None) -> str:
        c = f"{self.app}@{self.sha} {rel}"
        if s is not None:
            c += f":{s}" + (f"-{e}" if e and e != s else "")
        return c

    def path(self, rel: str) -> str:
        return os.path.join(self.repo, rel)

    def read(self, rel: str) -> str:
        with open(self.path(rel), "r", encoding="utf-8") as f:
            return f.read()

    def expand(self, patterns) -> list[str]:
        out = set()
        for p in patterns:
            for m in glob.glob(self.path(p), recursive=True):
                if os.path.isfile(m):
                    out.add(os.path.relpath(m, self.repo))
        return sorted(out)


def git_short(repo: str) -> str:
    r = subprocess.run(["git", "-C", repo, "rev-parse", "--short=7", "HEAD"], capture_output=True, text=True)
    return r.stdout.strip() or "unknown"


def source_hash(ctx: Ctx, patterns) -> tuple[str, list[str]]:
    files = ctx.expand(patterns)
    h = hashlib.sha256()
    for rel in files:
        h.update(rel.encode() + b"\0")
        with open(ctx.path(rel), "rb") as f:
            h.update(f.read())
        h.update(b"\0")
    return h.hexdigest(), files


# ---------------------------------------------------------------- JSON helpers
def json_key_line(text: str, key: str, after: int = 0) -> int | None:
    pat = re.compile(r'^\s*"' + re.escape(key) + r'"\s*:\s*[\{\[]')
    for i, line in enumerate(text.splitlines(), 1):
        if i > after and pat.match(line):
            return i
    return None


def json_block_end(text: str, start: int) -> int:
    """End line of the JSON object that opens on `start` (brace counting, string-aware)."""
    depth, in_str, esc = 0, False, False
    lines = text.splitlines()
    for i in range(start - 1, len(lines)):
        for ch in lines[i]:
            if in_str:
                if esc:
                    esc = False
                elif ch == "\\":
                    esc = True
                elif ch == '"':
                    in_str = False
                continue
            if ch == '"':
                in_str = True
            elif ch in "{[":
                depth += 1
            elif ch in "}]":
                depth -= 1
                if depth == 0:
                    return i + 1
    return start


PARAM = re.compile(r"\{\{([a-zA-Z0-9_\-]+)\}\}")
OUTREF = re.compile(r"\$\.([\w\-]+)\.outputs\.([\w]+)")


def walk_strings(x, path=""):
    if isinstance(x, dict):
        for k in sorted(x):
            yield from walk_strings(x[k], f"{path}.{k}" if path else k)
    elif isinstance(x, list):
        for i, v in enumerate(x):
            yield from walk_strings(v, f"{path}[{i}]")
    else:
        yield path, x


# ---------------------------------------------------------------- DAGs
def extract_workflows(ctx: Ctx, wf_names, ui_defaults: dict) -> dict:
    """One entry per workflow (crawler/miner/...): nodes, depends_on (with tags), literals, components."""
    out = {}
    for wf in wf_names:
        rel = f"app/generated/{wf}/manifest.json"
        if not os.path.exists(ctx.path(rel)):
            continue
        text = ctx.read(rel)
        m = json.loads(text)
        dag_line = json_key_line(text, "dag") or 1
        nodes, edges = [], []
        consumers: dict[tuple, list] = {}
        for nid in sorted(m["dag"]):
            n = m["dag"][nid]
            inp = n.get("inputs", {}) or {}
            args = inp.get("args", {}) or {}
            for p, v in walk_strings(args if args else inp):
                if isinstance(v, str):
                    for node, var in OUTREF.findall(v):
                        consumers.setdefault((node, var), []).append(nid)
        for nid in sorted(m["dag"]):
            n = m["dag"][nid]
            inp = n.get("inputs", {}) or {}
            args = inp.get("args", {}) or {}
            wt = inp.get("workflow_type")
            dep = n.get("depends_on")
            deps = []
            if isinstance(dep, dict):
                if "and_conditions" in dep:
                    deps = [{"node": c["node_id"], "tag": c["tag"]} for c in dep["and_conditions"]]
                elif dep:
                    deps = [{"node": dep["node_id"], "tag": dep["tag"]}]
            for d in deps:
                edges.append((d["node"], nid))
            ln = json_key_line(text, nid, dag_line) or dag_line
            en = json_block_end(text, ln)
            params = sorted({p for _, v in walk_strings(args) if isinstance(v, str) for p in PARAM.findall(v)})
            entry = {
                "id": nid,
                "activity": n.get("activity_name"),
                "display": n.get("activity_display_name"),
                "workflow_type": wt,
                "app": n.get("app_name"),
                "depends_on": deps,
                "ui_params": [{"param": p, "ui_default": ui_defaults.get(wf, {}).get(p, "<not-a-UI-property>")} for p in params],
                "by": "script",
                "cite": ctx.cite(rel, ln, en),
            }
            if n.get("activity_name") == "sql_condition_activity":
                entry["gate_routes"] = [{"name": r["name"], "where": r["where_clause"]} for r in inp.get("routes", [])]
                entry["gate_input"] = inp.get("input_path")
            if wt in LINEAGE_WORKFLOW_TYPES or (wt or "").endswith("lineage-transform"):
                lits = {}
                for p, v in walk_strings(args):
                    if isinstance(v, (bool, int, float)) or (isinstance(v, str) and "{{" not in v and not v.startswith("$.")):
                        lits[p] = v
                entry["literal_args"] = lits
            nodes.append(entry)
        # connected components of the dependency graph (failure-isolated branches)
        parent = {n["id"]: n["id"] for n in nodes}

        def find(a):
            while parent[a] != a:
                parent[a] = parent[parent[a]]
                a = parent[a]
            return a

        for a, b in edges:
            parent[find(a)] = find(b)
        comps: dict[str, list] = {}
        for nid in parent:
            comps.setdefault(find(nid), []).append(nid)
        components = sorted(sorted(v) for v in comps.values())
        # output-prefix consumers of every QueryIntelligence node
        qi_cons = []
        for n in nodes:
            if n["workflow_type"] == "QueryIntelligenceWorkflow":
                args = m["dag"][n["id"]]["inputs"]["args"]
                var = OUTREF.findall(args.get("output_prefix", ""))
                var_name = var[0][1] if var else None
                src = var[0][0] if var else None
                cons = sorted(set(consumers.get((src, var_name), [])) - {n["id"]}) if var else []
                qi_cons.append({"node": n["id"], "output_var": var_name, "consumed_by": cons})
        out[wf] = {
            "execution_mode": m.get("execution_mode"),
            "nodes": nodes,
            "components": components,
            "qi_output_consumers": qi_cons,
            "by": "script",
            "cite": ctx.cite(rel, dag_line),
        }
    return out


# ---------------------------------------------------------------- UI schema (switches)
def load_ui(ctx: Ctx, wf_to_file: dict):
    props, defaults = {}, {}
    for wf, rel in wf_to_file.items():
        if not os.path.exists(ctx.path(rel)):
            continue
        text = ctx.read(rel)
        d = json.loads(text)
        p = d["config"]["properties"]
        cfg_line = json_key_line(text, "properties") or 1
        props[wf], defaults[wf] = {}, {}
        for k in sorted(p):
            v = p[k]
            ln = json_key_line(text, k, cfg_line) or cfg_line
            en = json_block_end(text, ln)
            props[wf][k] = {
                "default": v.get("default", "<none>"),
                "rel": rel, "line": ln, "end": en,
                "widget": (v.get("ui") or {}).get("widget"),
                "hidden": (v.get("ui") or {}).get("hidden"),
                "conditions": [str(c.get("property")) + "=" + str(c.get("value")) for c in v.get("conditions", [])
                               if isinstance(c, dict) and "property" in c and (c.get("ui") or {}).get("hidden")],
            }
            defaults[wf][k] = v.get("default", "<none>")
    return props, defaults


TUNING = re.compile(r"chunk|timeout|concurrency|windows|override|wave|marker-temp|-pattern")


def kw_match(name: str) -> bool:
    return any(k in name for k in KEYWORDS) and not TUNING.search(name)


# ---------------------------------------------------------------- Python (ast)
def _const(n):
    if isinstance(n, ast.Constant):
        return n.value
    if isinstance(n, ast.UnaryOp) and isinstance(n.op, ast.USub) and isinstance(n.operand, ast.Constant):
        return -n.operand.value
    if isinstance(n, ast.Call) and getattr(n.func, "id", "") == "timedelta":
        return "timedelta(" + ",".join(f"{k.arg}={_const(k.value)}" for k in n.keywords) + ")"
    return "<expr>"


def py_field_defaults(ctx: Ctx, rel: str) -> list[dict]:
    """Annotated class attributes (plain or pydantic Field) whose name/alias matches KEYWORDS."""
    tree = ast.parse(ctx.read(rel))
    out = []
    for cls in [n for n in ast.walk(tree) if isinstance(n, ast.ClassDef)]:
        for st in cls.body:
            if not (isinstance(st, ast.AnnAssign) and isinstance(st.target, ast.Name) and st.value is not None):
                continue
            name, alias, default = st.target.id, None, None
            v = st.value
            field_call = None
            if isinstance(v, ast.Call) and getattr(v.func, "id", "") == "Field":
                field_call = v
            elif isinstance(v, ast.Call) and v.args and isinstance(v.args[0], ast.Call) and getattr(v.args[0].func, "id", "") == "Field":
                field_call = v.args[0]
            if field_call is not None:
                for kw in field_call.keywords:
                    if kw.arg == "alias":
                        alias = _const(kw.value)
                    elif kw.arg == "default":
                        default = _const(kw.value)
                if default is None and field_call.args:
                    default = _const(field_call.args[0])
            else:
                default = _const(v)
            key = alias or name.replace("_", "-")
            if not name.startswith("_") and (kw_match(key) or kw_match(name.replace("_", "-"))):
                out.append({"name": key, "default": default, "source": f"{cls.name}.{name}",
                            "by": "script", "cite": ctx.cite(rel, st.lineno, st.end_lineno)})
    return out


def py_resolve_calls(ctx: Ctx, rel: str) -> list[dict]:
    """`_resolve_int/_resolve_bool(ma, m, "kebab-key", [ENV], default, ...)` calls."""
    tree = ast.parse(ctx.read(rel))
    out = []
    for n in ast.walk(tree):
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id.startswith("_resolve_"):
            consts = [(i, _const(a)) for i, a in enumerate(n.args) if isinstance(a, (ast.Constant, ast.UnaryOp))]
            key = next((c for _, c in consts if isinstance(c, str) and "-" in c and c.islower()), None)
            if not key or not kw_match(key):
                continue
            kidx = next(i for i, c in consts if c == key)
            default = next((c for i, c in consts if i > kidx and not isinstance(c, str)), "<none>")
            out.append({"name": key, "default": default, "source": n.func.id, "by": "script",
                        "cite": ctx.cite(rel, n.lineno, n.end_lineno)})
    out.sort(key=lambda d: (d["name"], d["cite"]))
    return out


def py_string_constants(ctx: Ctx, rel: str):
    tree = ast.parse(ctx.read(rel))
    for n in ast.walk(tree):
        if isinstance(n, ast.Constant) and isinstance(n.value, str):
            yield n.lineno, n.value


def py_dict_literal(ctx: Ctx, rel: str, name: str):
    tree = ast.parse(ctx.read(rel))
    for st in tree.body:
        tgt = None
        if isinstance(st, ast.Assign) and isinstance(st.targets[0], ast.Name):
            tgt = st.targets[0].id
        elif isinstance(st, ast.AnnAssign) and isinstance(st.target, ast.Name):
            tgt = st.target.id
        if tgt == name:
            return ast.literal_eval(st.value), st.lineno, st.end_lineno
    return None, None, None


# ---------------------------------------------------------------- SQL (regex)
SQL_REF = re.compile(r"\b(?:FROM|JOIN)\s+([A-Za-z_\{][\w\.\{\}\$\"]*)", re.I)
SQL_CTE = re.compile(r"(?:\bWITH|,)\s*(\w+)\s+AS\s*\(", re.I)


def sql_refs(ctx: Ctx, rel: str) -> dict:
    text = ctx.read(rel)
    no_comments = re.sub(r"--[^\n]*", "", text)
    ctes = {c.lower() for c in SQL_CTE.findall(no_comments)}
    refs = sorted({r.rstrip(".") for r in SQL_REF.findall(no_comments) if r.lower() not in ctes and r.upper() != "SELECT"})
    return {"file": rel, "reads": refs, "via": "regex", "by": "script",
            "cite": ctx.cite(rel, 1, len(text.splitlines()))}


# ---------------------------------------------------------------- misc scans
def foreign_type_scan(ctx: Ctx, roots=("app",), skip=("generated", "__pycache__")) -> dict:
    hits = {t: [] for t in FOREIGN_TYPES}
    n_files = 0
    for root in roots:
        for dp, dn, fn in os.walk(ctx.path(root)):
            dn[:] = sorted(d for d in dn if d not in skip)
            for f in sorted(fn):
                if not f.endswith((".py", ".yaml", ".yml", ".json", ".sql")):
                    continue
                rel = os.path.relpath(os.path.join(dp, f), ctx.repo)
                n_files += 1
                try:
                    t = open(ctx.path(rel), encoding="utf-8").read()
                except Exception:
                    continue
                for tok in FOREIGN_TYPES:
                    if re.search(r"\b" + tok + r"\b", t):
                        hits[tok].append(rel)
    return {"scanned_files": n_files, "scanned_roots": list(roots), "tokens": list(FOREIGN_TYPES),
            "hits": {k: sorted(v) for k, v in hits.items() if v}, "by": "script",
            "cite": ctx.cite(roots[0] + "/")}  # directory scan (negative fact): cite is the scanned root, no line numbers


def system_table_scan(ctx: Ctx, root="app") -> list[dict]:
    pat = re.compile(r"\bsystem\.[a-z_]+\.[a-z_]+\b")
    agg: dict[str, dict] = {}
    for dp, dn, fn in os.walk(ctx.path(root)):
        dn[:] = sorted(d for d in dn if d not in ("generated", "__pycache__"))
        for f in sorted(fn):
            if not f.endswith(".py"):
                continue
            rel = os.path.relpath(os.path.join(dp, f), ctx.repo)
            for ln, s in py_string_constants(ctx, rel):
                for name in pat.findall(s):
                    a = agg.setdefault(name, {"name": name, "files": {}})
                    a["files"][rel] = min(ln, a["files"].get(rel, ln))
    out = []
    for name in sorted(agg):
        files = agg[name]["files"]
        first = sorted(files)[0]
        out.append({"name": name, "files": sorted(files), "by": "script", "cite": ctx.cite(first, files[first])})
    return out


def definition_templates(ctx: Ctx, tmpl_glob: str, attr_names=("definition", "functionDefinition", "snowflakeDefinition")) -> list[dict]:
    out = []
    for rel in ctx.expand([tmpl_glob]):
        text = ctx.read(rel)
        d = yaml.safe_load(text)
        attrs = ((d or {}).get("columns") or {}).get("attributes") or {}
        hit = sorted(a for a in attrs if a in attr_names)
        if hit:
            ln = next((i for i, l in enumerate(text.splitlines(), 1) if re.match(r"\s+(%s):" % "|".join(hit), l)), 1)
            out.append({"asset_type": d.get("table"), "definition_attrs": hit, "template": rel,
                        "by": "script", "cite": ctx.cite(rel, ln)})
    return out


def not_wired_ui(ctx: Ctx, workflows: dict, ui_props: dict) -> list[dict]:
    """UI props whose snake_case twin is a *literal* arg of a lineage node (the form value is ignored there)."""
    out = []
    for wf, w in sorted(workflows.items()):
        for n in w["nodes"]:
            for path, val in sorted((n.get("literal_args") or {}).items()):
                key = path.split(".")[-1].replace("_", "-")
                p = ui_props.get(wf, {}).get(key)
                if p is not None:
                    out.append({"workflow": wf, "node": n["id"], "ui_prop": key, "ui_default": p["default"],
                                "node_literal": val, "by": "script", "cite": n["cite"]})
    return out


def switches(ctx: Ctx, workflows: dict, ui_props: dict, extra: list[dict]) -> list[dict]:
    """UI props (lineage-keyword or consumed by a lineage node) + code defaults, with consuming nodes."""
    out = []
    for wf in sorted(ui_props):
        consumers: dict[str, list] = {}
        for n in workflows.get(wf, {}).get("nodes", []):
            for p in n["ui_params"]:
                consumers.setdefault(p["param"], []).append(n["id"])
        lineage_nodes = {n["id"] for n in workflows.get(wf, {}).get("nodes", []) if n["workflow_type"] in LINEAGE_WORKFLOW_TYPES}
        for name in sorted(ui_props[wf]):
            p = ui_props[wf][name]
            cons = sorted(consumers.get(name, []))
            if kw_match(name) or (set(cons) & lineage_nodes):
                out.append({
                    "name": name, "workflow": wf, "source": "ui", "default": p["default"],
                    "widget": p["widget"], "ui_hidden": p["hidden"],
                    "hidden_when": sorted(p["conditions"]),
                    "consumed_by_nodes": cons,
                    "by": "script", "cite": ctx.cite(p["rel"], p["line"], p["end"]),
                })
    out.extend(extra)
    return out


def dump(obj, path: str):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        yaml.safe_dump(obj, f, sort_keys=False, default_flow_style=False, width=200, allow_unicode=True)


def default_out(app_short: str) -> str:
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "sheets", f"{app_short}.script.yaml")


def cli(main_fn, app_short: str):
    args = sys.argv[1:]
    if not args:
        print(f"usage: {app_short}.py <repo-path> [out.yaml]", file=sys.stderr)
        sys.exit(2)
    out = os.path.abspath(args[1]) if len(args) > 1 else os.path.abspath(default_out(app_short))
    obj = main_fn(args[0])
    dump(obj, out)
    print(out)
