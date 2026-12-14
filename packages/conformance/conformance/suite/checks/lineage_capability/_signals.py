"""Heuristic "this app emits lineage" signals (the trigger for P074).

Static and deliberately narrow: a signal is the app *building* a lineage entity, not
mentioning one.  Importing ``Process``, comparing ``type_name == "Process"`` or reading
``arsIdentity`` fires nothing.

* **python** -- a call that constructs or creates ``Process`` / ``ColumnProcess`` /
  ``BIProcess`` (``Process(...)``, ``mod.Process(...)``, ``Process.creator(...)``), a dict
  or keyword that sets ``typeName`` / ``type_name`` to one of them, or a dict key, keyword
  argument or store-target named ``arsIdentity`` / ``ars_identity``.
* **manifest** -- ``app/generated/**/manifest.json`` whose DAG names a miner or lineage
  workflow (``app_name``, ``workflow_type`` or ``activity_display_name``).
"""

from __future__ import annotations

import ast
import json
import re
from dataclasses import dataclass
from pathlib import Path

from conformance.suite.checks._ast_common import discover, safe_read_text

LINEAGE_ENTITY_TYPES = frozenset({"Process", "ColumnProcess", "BIProcess"})
_TYPE_KEYS = frozenset({"typeName", "type_name"})
_ARS_NAMES = frozenset({"arsIdentity", "ars_identity"})
_MANIFEST_WORKFLOW = re.compile(r"(?<![a-z])(miner|mining|lineage)(?![a-z])", re.I)
# ``psutil.Process`` / ``multiprocessing.Process`` are OS processes, not lineage.
_OS_PROCESS_MODULES = frozenset({"psutil", "multiprocessing", "mp", "billiard"})
_DAG_FIELDS = ("app_name", "workflow_type", "activity_display_name")


@dataclass(frozen=True)
class Signal:
    """One heuristic hit: which kind, where, and what matched."""

    kind: str  # "python" | "manifest"
    file: str
    line: int
    detail: str

    def render(self) -> str:
        return f"{self.file}:{self.line} ({self.detail})"


def _class_name(node: ast.expr) -> str | None:
    """``Process`` from ``Process`` or ``mod.Process``; else None."""
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return None


def _entity_constant(node: ast.expr | None) -> str | None:
    if (
        isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and node.value in LINEAGE_ENTITY_TYPES
    ):
        return node.value
    return None


def _call_signals(
    node: ast.Call, file: str, os_process_names: frozenset[str]
) -> list[Signal]:
    out: list[Signal] = []
    func = node.func
    name = _class_name(func)
    owner = _class_name(func.value) if isinstance(func, ast.Attribute) else None
    if owner in _OS_PROCESS_MODULES or (
        isinstance(func, ast.Name) and func.id in os_process_names
    ):
        return []
    if name in LINEAGE_ENTITY_TYPES:
        out.append(Signal("python", file, node.lineno, f"{name}(...)"))
    elif owner in LINEAGE_ENTITY_TYPES and isinstance(func, ast.Attribute):
        out.append(Signal("python", file, node.lineno, f"{owner}.{func.attr}(...)"))
    for kw in node.keywords:
        if kw.arg in _TYPE_KEYS and (t := _entity_constant(kw.value)):
            out.append(Signal("python", file, kw.value.lineno, f"{kw.arg}={t!r}"))
        if kw.arg in _ARS_NAMES:
            out.append(Signal("python", file, node.lineno, f"{kw.arg}=..."))
    return out


def _dict_signals(node: ast.Dict, file: str) -> list[Signal]:
    out: list[Signal] = []
    for key, value in zip(node.keys, node.values, strict=True):
        if not (isinstance(key, ast.Constant) and isinstance(key.value, str)):
            continue
        if key.value in _TYPE_KEYS and (t := _entity_constant(value)):
            out.append(Signal("python", file, key.lineno, f"{key.value}: {t!r}"))
        if key.value in _ARS_NAMES:
            out.append(Signal("python", file, key.lineno, f"{key.value} key"))
    return out


def _store_signals(node: ast.AST, file: str) -> list[Signal]:
    """``d["arsIdentity"] = ...`` and ``obj.arsIdentity = ...``."""
    if isinstance(node, ast.Subscript) and isinstance(node.ctx, ast.Store):
        s = node.slice
        if isinstance(s, ast.Constant) and s.value in _ARS_NAMES:
            return [Signal("python", file, node.lineno, f"[{s.value!r}] = ...")]
    if (
        isinstance(node, ast.Attribute)
        and isinstance(node.ctx, ast.Store)
        and node.attr in _ARS_NAMES
    ):
        return [Signal("python", file, node.lineno, f".{node.attr} = ...")]
    return []


def _os_process_names(tree: ast.AST) -> frozenset[str]:
    """Names bound by ``from psutil|multiprocessing import Process``."""
    return frozenset(
        alias.asname or alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom)
        and (node.module or "").split(".")[0] in _OS_PROCESS_MODULES
        for alias in node.names
    )


def _python_signals(tree: ast.AST, file: str) -> list[Signal]:
    out: list[Signal] = []
    os_process_names = _os_process_names(tree)
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            out.extend(_call_signals(node, file, os_process_names))
        elif isinstance(node, ast.Dict):
            out.extend(_dict_signals(node, file))
        else:
            out.extend(_store_signals(node, file))
    return out


def _manifest_signals(root: Path) -> list[Signal]:
    out: list[Signal] = []
    generated = root / "app" / "generated"
    if not generated.is_dir():
        return out
    for path in sorted(generated.rglob("manifest.json")):
        text = safe_read_text(path)
        if text is None:
            continue
        try:
            data = json.loads(text)
        except ValueError:
            continue
        dag = data.get("dag") if isinstance(data, dict) else None
        if not isinstance(dag, dict):
            continue
        rel = path.relative_to(root).as_posix()
        for task, spec in dag.items():
            if not isinstance(spec, dict):
                continue
            inputs = spec.get("inputs") if isinstance(spec.get("inputs"), dict) else {}
            for field in _DAG_FIELDS:
                value = spec.get(field) or inputs.get(field)
                if isinstance(value, str) and _MANIFEST_WORKFLOW.search(value):
                    out.append(
                        Signal("manifest", rel, 1, f"dag.{task}.{field}={value!r}")
                    )
                    break
    return out


def find_lineage_signals(root: Path) -> list[Signal]:
    """Every lineage-emission signal in the repo at *root* (sorted, stable)."""
    signals: list[Signal] = []
    for path in discover(root):
        text = safe_read_text(path)
        if text is None:
            continue
        try:
            tree = ast.parse(text)
        except (SyntaxError, ValueError):
            continue
        signals.extend(_python_signals(tree, path.relative_to(root).as_posix()))
    signals.extend(_manifest_signals(root))
    return sorted(signals, key=lambda s: (s.kind, s.file, s.line, s.detail))
