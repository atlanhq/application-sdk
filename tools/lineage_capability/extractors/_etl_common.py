"""Shared deterministic helpers for the ETL (fivetran/dbt) lineage-capability extractors (stdlib + pyyaml)."""
import ast
import hashlib
import os
import subprocess
import sys

import yaml


def git_sha(repo):
    return subprocess.check_output(["git", "-C", repo, "rev-parse", "HEAD"], text=True).strip()


def source_hash(repo, watched):
    """sha256 over (relpath, bytes) of every file matched by watched (dirs recursed, sorted)."""
    files = []
    for w in watched:
        p = os.path.join(repo, w)
        if os.path.isdir(p):
            for r, _, fs in os.walk(p):
                files += [os.path.join(r, f) for f in fs if f.endswith((".py", ".json", ".pkl"))]
        elif os.path.exists(p):
            files.append(p)
    h = hashlib.sha256()
    for f in sorted(files):
        h.update(os.path.relpath(f, repo).encode() + b"\0")
        h.update(open(f, "rb").read() + b"\0")
    return h.hexdigest()


class Repo:
    def __init__(self, path, name):
        self.path, self.name = os.path.abspath(path), name
        self.sha = git_sha(self.path)
        self._trees = {}

    def cite(self, rel, a, b=None):
        return f"{self.name}@{self.sha[:7]} {rel}:{a}" + (f"-{b}" if b and b != a else "")

    def tree(self, rel):
        if rel not in self._trees:
            self._trees[rel] = ast.parse(open(os.path.join(self.path, rel)).read())
        return self._trees[rel]

    def const(self, rel, name):
        """(value, start, end) of a module-level (Ann)Assign literal; handles frozenset/set/tuple/list wrappers."""
        for n in self.tree(rel).body:
            tgt = None
            if isinstance(n, ast.Assign) and len(n.targets) == 1:
                tgt = n.targets[0]
            elif isinstance(n, ast.AnnAssign):
                tgt = n.target
            if isinstance(tgt, ast.Name) and tgt.id == name:
                v = n.value
                if isinstance(v, ast.Call) and getattr(v.func, "id", "") in ("frozenset", "set", "tuple", "list") and v.args:
                    v = v.args[0]
                return ast.literal_eval(v), n.lineno, n.end_lineno
        raise KeyError(f"{rel}:{name}")

    def class_const(self, rel, cls, name):
        for c in self.tree(rel).body:
            if isinstance(c, ast.ClassDef) and c.name == cls:
                for n in c.body:
                    if isinstance(n, ast.Assign) and isinstance(n.targets[0], ast.Name) and n.targets[0].id == name:
                        v = n.value
                        if isinstance(v, ast.Call) and v.args:
                            v = v.args[0]
                        return ast.literal_eval(v), n.lineno, n.end_lineno
        raise KeyError(name)

    def dict_keys(self, rel, name):
        for n in self.tree(rel).body:
            tgt = n.target if isinstance(n, ast.AnnAssign) else (n.targets[0] if isinstance(n, ast.Assign) else None)
            if isinstance(tgt, ast.Name) and tgt.id == name and isinstance(n.value, ast.Dict):
                return [ast.literal_eval(k) for k in n.value.keys], n.lineno, n.end_lineno
        raise KeyError(name)

    def env_reads(self, rel):
        """[(name, default, line)] for os.environ.get / os.getenv with a literal first arg."""
        out = []
        for n in ast.walk(self.tree(rel)):
            if isinstance(n, ast.Call) and n.args and isinstance(n.args[0], ast.Constant) and isinstance(n.args[0].value, str):
                f = n.func
                is_env = (isinstance(f, ast.Attribute) and f.attr in ("get", "getenv") and
                          ("environ" in ast.unparse(f.value) or ast.unparse(f.value) == "os"))
                if is_env:
                    d = None
                    if len(n.args) > 1:
                        try:
                            d = ast.literal_eval(n.args[1])
                        except Exception:
                            d = ast.unparse(n.args[1])
                    out.append((n.args[0].value, d, n.lineno))
        return out

    def str_compares(self, rel, func):
        """[(unparsed_left, op, string, line)] for ==/!= string compares inside function/method `func`."""
        out = []
        for f in ast.walk(self.tree(rel)):
            if isinstance(f, (ast.FunctionDef, ast.AsyncFunctionDef)) and f.name == func:
                for n in ast.walk(f):
                    if isinstance(n, ast.Compare) and len(n.ops) == 1 and isinstance(n.ops[0], (ast.Eq, ast.NotEq)):
                        c = n.comparators[0]
                        if isinstance(c, ast.Constant) and isinstance(c.value, str):
                            out.append((ast.unparse(n.left), type(n.ops[0]).__name__, c.value, n.lineno))
        return sorted(out, key=lambda t: t[3])

    def in_tuple(self, rel, func):
        """[(tuple_values, line)] for `x in (<str consts>)` compares inside `func`."""
        out = []
        for f in ast.walk(self.tree(rel)):
            if isinstance(f, (ast.FunctionDef, ast.AsyncFunctionDef)) and f.name == func:
                for n in ast.walk(f):
                    if isinstance(n, ast.Compare) and isinstance(n.ops[0], ast.In) and isinstance(n.comparators[0], (ast.Tuple, ast.List, ast.Set)):
                        try:
                            out.append((list(ast.literal_eval(n.comparators[0])), n.lineno))
                        except Exception:
                            pass
        return out

    def find_line(self, rel, needle, nth=0):
        hits = [i for i, l in enumerate(open(os.path.join(self.path, rel)).read().split("\n"), 1) if needle in l]
        return hits[nth]

    def json_key_line(self, rel, key):
        """first line whose stripped text starts with "<key>": ."""
        for i, l in enumerate(open(os.path.join(self.path, rel)).read().split("\n"), 1):
            if l.lstrip().startswith(f'"{key}":'):
                return i
        raise KeyError(key)


def fact(by, cite, **kw):
    d = dict(kw)
    d["by"], d["cite"] = by, cite
    return d


def dump(sheet, path):
    with open(path, "w") as f:
        yaml.safe_dump(sheet, f, sort_keys=True, default_flow_style=False, allow_unicode=True, width=200)


def usage():
    sys.exit("usage: <extractor> <repo-path> [out-path]")
