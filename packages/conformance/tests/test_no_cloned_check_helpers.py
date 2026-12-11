"""No two functions under ``suite/checks/`` share a body (FND-6177).

Rule checks kept private copies of shared logic: K006's class-registry pass in
two other rules, ``_dotted`` three times, ``_classify_import`` twice.  Copies
agree on the day they are made; a fix applied to one later gives the rules a
different answer on the same repo.  FND-4946 folded a set of them and they grew
back, so this guard fails on the next one.

Two functions are clones when their bodies are equal after normalisation:

* the docstring is dropped and annotations are ignored;
* every identifier (parameter, local, global) is renamed by first appearance,
  so ``node``/``expr`` or ``_TARGETS``/``_TRANSPORT_CTORS`` do not tell copies
  apart;
* every literal is replaced by its type, so ``"httpx"``/``"tempfile"`` do not
  either.  Attribute names (``.value``, ``.attr``) and the shape are kept.

Only bodies of :data:`MIN_STATEMENTS` statements or more count (nested
statements included): a short body equal to another is usually a coincidence,
not a copy.  A clone is fixed by moving the function to ``_ast_common`` (or
another shared module) and calling it from both places; for an
``ast.NodeVisitor`` pair, alias one method to the other.
"""

from __future__ import annotations

import ast
import copy
from collections import defaultdict
from pathlib import Path

import pytest

_CHECKS_ROOT = Path(__file__).resolve().parents[1] / "conformance" / "suite" / "checks"

#: Smallest body, in statements, that counts as a copy.
MIN_STATEMENTS = 8

_Function = ast.FunctionDef | ast.AsyncFunctionDef


class _Normalise(ast.NodeTransformer):
    """Rename identifiers by first appearance and replace literals by their type."""

    def __init__(self) -> None:
        self._names: dict[str, str] = {}

    def _rename(self, name: str) -> str:
        return self._names.setdefault(name, f"_{len(self._names)}")

    def visit_Name(self, node: ast.Name) -> ast.Name:
        node.id = self._rename(node.id)
        return node

    def visit_arg(self, node: ast.arg) -> ast.arg:
        node.arg = self._rename(node.arg)
        node.annotation = None
        return node

    # Bindings stored as plain strings, not ``ast.Name`` nodes.

    def visit_ExceptHandler(self, node: ast.ExceptHandler) -> ast.ExceptHandler:
        if node.name is not None:
            node.name = self._rename(node.name)
        self.generic_visit(node)
        return node

    def visit_Global(self, node: ast.Global) -> ast.Global:
        node.names = [self._rename(name) for name in node.names]
        return node

    def visit_Nonlocal(self, node: ast.Nonlocal) -> ast.Nonlocal:
        node.names = [self._rename(name) for name in node.names]
        return node

    def visit_MatchAs(self, node: ast.MatchAs) -> ast.MatchAs:
        if node.name is not None:
            node.name = self._rename(node.name)
        self.generic_visit(node)
        return node

    def visit_MatchStar(self, node: ast.MatchStar) -> ast.MatchStar:
        if node.name is not None:
            node.name = self._rename(node.name)
        return node

    def visit_Constant(self, node: ast.Constant) -> ast.Constant:
        node.value = type(node.value).__name__
        return node


def _body(func: _Function) -> list[ast.stmt]:
    body = func.body
    first = body[0]
    if (
        isinstance(first, ast.Expr)
        and isinstance(first.value, ast.Constant)
        and isinstance(first.value.value, str)
    ):
        return body[1:]
    return body


def _statement_count(body: list[ast.stmt]) -> int:
    return sum(
        1 for stmt in body for node in ast.walk(stmt) if isinstance(node, ast.stmt)
    )


def fingerprint(func: _Function) -> str | None:
    """The normalised body of *func*, or ``None`` when it is too short to count."""
    body = _body(func)
    if _statement_count(body) < MIN_STATEMENTS:
        return None
    normalise = _Normalise()
    args = normalise.visit(copy.deepcopy(func.args))
    stmts = [normalise.visit(copy.deepcopy(stmt)) for stmt in body]
    return ast.dump(args) + "".join(ast.dump(stmt) for stmt in stmts)


def find_clones(sources: dict[str, str]) -> list[list[str]]:
    """Groups of ``"<file>:<line> <name>"`` whose functions share a fingerprint."""
    groups: dict[str, list[str]] = defaultdict(list)
    for file, text in sorted(sources.items()):
        for node in ast.walk(ast.parse(text)):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            key = fingerprint(node)
            if key is not None:
                groups[key].append(f"{file}:{node.lineno} {node.name}")
    return [sites for sites in groups.values() if len(sites) > 1]


def _check_sources() -> dict[str, str]:
    return {
        str(path.relative_to(_CHECKS_ROOT)): path.read_text(encoding="utf-8")
        for path in sorted(_CHECKS_ROOT.rglob("*.py"))
    }


def test_no_function_body_is_cloned_under_suite_checks() -> None:
    clones = find_clones(_check_sources())
    assert clones == [], (
        "these functions have the same normalised body; move it to "
        "_ast_common and call it from each site:\n"
        + "\n".join("  " + " == ".join(sites) for sites in clones)
    )


# ── the detector itself ──────────────────────────────────────────────────────

_DOTTED = '''
def {name}({arg}):
    """Doc that differs."""
    parts = []
    while isinstance({arg}, ast.Attribute):
        parts.append({arg}.attr)
        {arg} = {arg}.value
    if not isinstance({arg}, ast.Name):
        return None
    parts.append({arg}.id)
    return ".".join(reversed(parts))
'''


def test_renamed_copy_with_another_docstring_is_a_clone() -> None:
    clones = find_clones(
        {
            "a.py": _DOTTED.format(name="_dotted", arg="node"),
            "b.py": _DOTTED.format(name="_ref_chain", arg="expr"),
        }
    )
    assert clones == [["a.py:2 _dotted", "b.py:2 _ref_chain"]]


def test_copy_with_other_constants_is_a_clone() -> None:
    a = _DOTTED.format(name="f", arg="n")
    b = a.replace('".".join', '"/".join')
    assert len(find_clones({"a.py": a, "b.py": b})) == 1


_HANDLER = """
def {name}(path):
    try:
        text = path.read_text()
    except OSError as {exc}:
        log({exc})
        return None
    lines = text.splitlines()
    first = lines[0]
    rest = lines[1:]
    count = len(rest)
    total = count + 1
    return first, total
"""


def test_copy_with_a_renamed_exception_alias_is_a_clone() -> None:
    clones = find_clones(
        {
            "a.py": _HANDLER.format(name="f", exc="exc"),
            "b.py": _HANDLER.format(name="g", exc="err"),
        }
    )
    assert clones == [["a.py:2 f", "b.py:2 g"]]


def test_different_shape_is_not_a_clone() -> None:
    a = _DOTTED.format(name="f", arg="n")
    b = a.replace("parts.append(n.id)", "parts.append(n.ctx)")
    assert find_clones({"a.py": a, "b.py": b}) == []


@pytest.mark.parametrize("statements", [MIN_STATEMENTS - 1, MIN_STATEMENTS])
def test_threshold(statements: int) -> None:
    body = "".join(f"    x{i} = {i}\n" for i in range(statements))
    clones = find_clones({"a.py": f"def f():\n{body}", "b.py": f"def g():\n{body}"})
    assert len(clones) == (statements >= MIN_STATEMENTS)
