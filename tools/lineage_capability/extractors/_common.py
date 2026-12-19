"""Shared helpers for lineage-capability extractors. Parse-only: never imports app code."""
from __future__ import annotations

import ast
import hashlib
import json
import pathlib
import subprocess
from typing import Any

import yaml


class Repo:
    def __init__(self, path: str, app: str):
        self.root = pathlib.Path(path).resolve()
        self.app = app
        self.sha = subprocess.run(
            ["git", "-C", str(self.root), "rev-parse", "--short=7", "HEAD"],
            capture_output=True, text=True, check=True,
        ).stdout.strip()
        self._ast: dict[str, ast.Module] = {}

    def cite(self, rel: str, start: int, end: int | None = None) -> str:
        end = end or start
        return f"{self.app}@{self.sha} {rel}:{start}-{end}" if end != start else f"{self.app}@{self.sha} {rel}:{start}"

    def text(self, rel: str) -> str:
        return (self.root / rel).read_text()

    def tree(self, rel: str) -> ast.Module:
        if rel not in self._ast:
            self._ast[rel] = ast.parse(self.text(rel))
        return self._ast[rel]

    def json(self, rel: str) -> Any:
        return json.loads(self.text(rel))

    def line_of(self, rel: str, needle: str) -> int:
        for i, ln in enumerate(self.text(rel).splitlines(), 1):
            if needle in ln:
                return i
        return 1

    def source_hash(self, globs: list[str]) -> str:
        files = sorted({p for g in globs for p in self.root.glob(g) if p.is_file() and "__pycache__" not in p.parts})
        h = hashlib.sha256()
        for p in files:
            h.update(str(p.relative_to(self.root)).encode() + b"\0" + p.read_bytes() + b"\0")
        return h.hexdigest()

    # ---- ast helpers -------------------------------------------------
    def find_assign(self, rel: str, name: str):
        """Return (value_node, lineno, end_lineno) of the first `name = ...` / `name: T = ...` ANYWHERE in the file."""
        for n in ast.walk(self.tree(rel)):
            if isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id == name for t in n.targets):
                return n.value, n.lineno, n.end_lineno
            if isinstance(n, ast.AnnAssign) and isinstance(n.target, ast.Name) and n.target.id == name and n.value is not None:
                return n.value, n.lineno, n.end_lineno
        return None, 0, 0

    def literal(self, rel: str, name: str):
        node, a, b = self.find_assign(rel, name)
        if node is None:
            return None, 0, 0
        if isinstance(node, ast.Call) and getattr(node.func, "id", "") in ("frozenset", "set", "list", "tuple") and node.args:
            node = node.args[0]
        return ast.literal_eval(node), a, b

    def functions(self, rel: str) -> dict[str, ast.FunctionDef]:
        return {n.name: n for n in ast.walk(self.tree(rel)) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}

    def env_reads(self, globs: list[str]):
        out = []
        for g in globs:
            for p in sorted(self.root.glob(g)):
                rel = str(p.relative_to(self.root))
                for n in ast.walk(self.tree(rel)):
                    if (isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr in ("get", "getenv")
                            and ast.unparse(n.func.value) in ("os.environ", "os") and n.args
                            and isinstance(n.args[0], ast.Constant) and isinstance(n.args[0].value, str)):
                        default = ast.literal_eval(n.args[1]) if len(n.args) > 1 and isinstance(n.args[1], ast.Constant) else None
                        out.append((n.args[0].value, default, rel, n.lineno, n.end_lineno, ast.unparse(n)))
        return sorted(set(out))

    def identifier_refs(self, globs: list[str], name: str) -> list[str]:
        """Files (relative, sorted) where `name` appears as an identifier/attribute/kwarg - ast, not regex."""
        hit = []
        for g in globs:
            for p in sorted(self.root.glob(g)):
                rel = str(p.relative_to(self.root))
                for n in ast.walk(self.tree(rel)):
                    if ((isinstance(n, ast.Name) and n.id == name) or (isinstance(n, ast.Attribute) and n.attr == name)
                            or (isinstance(n, ast.keyword) and n.arg == name) or (isinstance(n, ast.arg) and n.arg == name)):
                        hit.append(rel)
                        break
        return sorted(set(hit))

    def pydantic_default(self, rel: str, field: str):
        """Default of an annotated class field `field: T = <literal>` (first match)."""
        for n in ast.walk(self.tree(rel)):
            if isinstance(n, ast.AnnAssign) and isinstance(n.target, ast.Name) and n.target.id == field and n.value is not None:
                try:
                    return ast.literal_eval(n.value), n.lineno
                except Exception:
                    return None, n.lineno
        return None, 0


def dag_of(repo: Repo, rel: str) -> dict[str, Any]:
    """Manifest DAG -> nodes, deps, lineage nodes, params wired into lineage nodes."""
    m = repo.json(rel)["dag"]
    nodes = {}
    wired: dict[str, list[str]] = {}
    for k in sorted(m):
        v = m[k]
        inp = v.get("inputs", {})
        dep = v.get("depends_on")
        deps = sorted([c["node_id"] for c in dep["and_conditions"]]) if dep and "and_conditions" in dep else ([dep["node_id"]] if dep else [])
        is_lin = "lineage" in k.lower() or "lineage" in str(inp.get("workflow_type", "")).lower()
        nodes[k] = {
            "workflow_type": inp.get("workflow_type"), "app_name": inp.get("app_name"), "depends_on": deps,
            "is_lineage_node": is_lin,
            "cache_namespace": inp.get("args", {}).get("cache_namespace"),
            "notable_args": {k: inp["args"][k] for k in ("parsing_mode", "vendor_name", "vendor_key", "enable_ars") if k in inp.get("args", {})},
            "by": "script", "cite": repo.cite(rel, repo.line_of(rel, f'"{k}": {{')),
        }
        if is_lin:
            for p in sorted(_params(inp.get("args", {}))):
                wired.setdefault(p, []).append(k)
    return {"nodes": nodes, "wired": {p: sorted(v) for p, v in sorted(wired.items())}}


def _params(o) -> set[str]:
    import re
    s = set()
    if isinstance(o, dict):
        for v in o.values():
            s |= _params(v)
    elif isinstance(o, list):
        for v in o:
            s |= _params(v)
    elif isinstance(o, str):
        s |= set(re.findall(r"\{\{([a-z0-9-]+)\}\}", o))
    return s


def config_defaults(repo: Repo, rel: str) -> dict[str, Any]:
    props = repo.json(rel)["config"]["properties"]
    return {k: v for k, v in props.items()}


def dump(path: str, data: dict):
    class D(yaml.SafeDumper):
        def ignore_aliases(self, data):
            return True
    with open(path, "w") as f:
        yaml.dump(data, f, Dumper=D, sort_keys=False, default_flow_style=False, width=200, allow_unicode=True)
