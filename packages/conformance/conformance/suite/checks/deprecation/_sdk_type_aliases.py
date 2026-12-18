"""The SDK's public type aliases, baked into the wheel for B005.

B005 expands type aliases before it compares a live contract field against the
ledger, so ``field: Filter`` with ``Filter = dict[str, str]`` is judged as the
``dict`` it stands for.  Aliases an app defines in its own module are read off
the app's own AST.  Aliases it *imports from the SDK* — ``FilterMap``, which the
P001 prescription tells apps to use — cannot be: the suite runs inside consumer
app repos from an isolated environment where the SDK source is not installed, so
an imported alias used to stay a bare name and a correct retype off ``Any`` read
as a type change.

So the SDK's aliases ship as committed data, the same mechanism as the
deprecation manifest, the public-error allowlist and the toolkit baseline:

    uv run atlan-application-sdk-conformance gen-sdk-type-aliases

reads ``application_sdk/`` at SDK-dev time; ``--check`` and a drift test keep
the committed JSON equal to the source.

Resolution is limited to **directly bound names** — ``from application_sdk.X
import Y [as Z]`` at module level — the same scope as the error-seam rules.  The
table only ever *expands* a name B005 would otherwise leave opaque, so a missing
or stale file makes B005 fire as it did before, never go quiet.
"""

from __future__ import annotations

import ast
import copy
import importlib.resources as _ir
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import msgspec

SDK_PACKAGE = "application_sdk"

_DATA_RELPATH: tuple[str, ...] = ("data", "sdk_type_aliases.json")

_REEXPORT_PASSES = 8


@dataclass(frozen=True)
class TypeAliasDef:
    """A type alias's target and its type parameters, in subscript order.

    ``params`` is empty for a non-generic alias.  A generic alias used with a
    subscript (``BoundedDict[str, int]``) has each parameter replaced by the
    matching argument; used bare, each parameter becomes ``Any``.
    """

    value: ast.expr
    params: tuple[str, ...] = ()


def _data_path() -> Path:
    return Path(str(_ir.files("conformance"))).joinpath(*_DATA_RELPATH)


DATA_PATH = _data_path()


def _module_name(sdk_root: Path, py: Path) -> str:
    parts = list(py.relative_to(sdk_root).with_suffix("").parts)
    if parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


def _absolute_source(module: str, is_package: bool, stmt: ast.ImportFrom) -> str | None:
    if stmt.level == 0:
        return stmt.module
    package = module if is_package else module.rpartition(".")[0]
    for _ in range(stmt.level - 1):
        package = package.rpartition(".")[0]
    if not package:
        return None
    return f"{package}.{stmt.module}" if stmt.module else package


def _is_type_checking_guard(test: ast.expr) -> bool:
    """``if TYPE_CHECKING:`` or ``if typing.TYPE_CHECKING:``."""
    if isinstance(test, ast.Name):
        return test.id == "TYPE_CHECKING"
    return isinstance(test, ast.Attribute) and test.attr == "TYPE_CHECKING"


def _module_level_imports(
    tree: ast.Module, *, is_package: bool
) -> list[ast.ImportFrom]:
    """Module-level ``from ... import ...`` statements; in a package ``__init__``,
    also the re-exports under ``if TYPE_CHECKING:``.

    A package that exports names lazily — a module ``__getattr__`` to break an
    import cycle — declares them for type checkers inside that guard. The names
    are importable from the package at runtime all the same, so an app that
    imports an alias from there must get it expanded like any static re-export.
    In a plain module the same guard only holds imports for its own annotations,
    which are not an import path the SDK offers.
    """
    imports: list[ast.ImportFrom] = []
    for stmt in tree.body:
        if isinstance(stmt, ast.ImportFrom):
            imports.append(stmt)
        elif (
            is_package
            and isinstance(stmt, ast.If)
            and _is_type_checking_guard(stmt.test)
        ):
            imports.extend(s for s in stmt.body if isinstance(s, ast.ImportFrom))
    return imports


def build_sdk_type_aliases(sdk_root: Path) -> dict[str, TypeAliasDef]:
    """Map ``module.Name`` to the source of every public SDK type alias.

    Each alias is expanded through its own module's aliases first, so the stored
    expression never names another SDK alias.  Public re-exports
    (``from .sql_metadata import FilterMap`` in a package ``__init__``, including
    one under ``if TYPE_CHECKING:`` for a lazily exported name) are added under
    the re-exporting module's path too, since that is the path apps import.
    A generic alias keeps its type parameters so a subscripted use
    (``BoundedDict[str, int]``) can substitute its arguments.
    """
    from conformance.suite.checks.deprecation._contract_compat import (  # noqa: PLC0415 — circular: _contract_compat imports this module
        _AliasBudgetExceeded,
        _AliasExpander,
        collect_type_aliases,
    )

    package_dir = sdk_root / SDK_PACKAGE
    modules: dict[str, tuple[ast.Module, bool]] = {}
    for py in sorted(package_dir.rglob("*.py")):
        module = _module_name(sdk_root, py)
        if any(part.startswith("_") for part in module.split(".")[1:]):
            continue
        try:
            tree = ast.parse(py.read_text(encoding="utf-8"), filename=str(py))
        except (OSError, SyntaxError, UnicodeDecodeError):
            continue
        modules[module] = (tree, py.name == "__init__.py")

    table: dict[str, TypeAliasDef] = {}
    for module, (tree, _) in modules.items():
        local = collect_type_aliases(tree)
        for name, alias in local.items():
            if name.startswith("_"):
                continue
            try:
                expanded = _AliasExpander(local, frozenset({name})).visit(
                    copy.deepcopy(alias.value)
                )
            except _AliasBudgetExceeded:
                expanded = alias.value
            table[f"{module}.{name}"] = TypeAliasDef(expanded, alias.params)

    for _ in range(_REEXPORT_PASSES):
        added = False
        for module, (tree, is_package) in modules.items():
            for stmt in _module_level_imports(tree, is_package=is_package):
                source = _absolute_source(module, is_package, stmt)
                if not source or not source.startswith(SDK_PACKAGE):
                    continue
                for alias in stmt.names:
                    bound = alias.asname or alias.name
                    if bound.startswith("_"):
                        continue
                    origin = table.get(f"{source}.{alias.name}")
                    target = f"{module}.{bound}"
                    if origin is not None and target not in table:
                        table[target] = origin
                        added = True
        if not added:
            break
    return dict(sorted(table.items()))


def serialize(table: dict[str, TypeAliasDef]) -> str:
    """Deterministic JSON so ``--check`` is a stable staleness gate."""
    data = {
        "type_aliases": {q: ast.unparse(a.value) for q, a in table.items()},
        "type_params": {q: list(a.params) for q, a in table.items() if a.params},
    }
    return (
        msgspec.json.format(
            msgspec.json.encode(data, order="sorted"), indent=2
        ).decode()
        + "\n"
    )


@lru_cache(maxsize=1)
def load_sdk_type_aliases() -> dict[str, TypeAliasDef]:
    """The committed table, parsed; empty when absent or unparseable."""
    try:
        data = msgspec.json.decode(DATA_PATH.read_text(encoding="utf-8"))
    except (OSError, msgspec.DecodeError, ValueError):
        return {}
    raw = data.get("type_aliases") if isinstance(data, dict) else None
    if not isinstance(raw, dict):
        return {}
    raw_params = data.get("type_params")
    params_by_name = raw_params if isinstance(raw_params, dict) else {}
    parsed: dict[str, TypeAliasDef] = {}
    for qualname, source in raw.items():
        if not isinstance(qualname, str) or not isinstance(source, str):
            continue
        params = params_by_name.get(qualname, [])
        if not isinstance(params, list) or not all(isinstance(p, str) for p in params):
            continue
        try:
            parsed[qualname] = TypeAliasDef(
                ast.parse(source, mode="eval").body, tuple(params)
            )
        except SyntaxError:
            continue
    return parsed


def collect_sdk_imported_aliases(tree: ast.AST) -> dict[str, TypeAliasDef]:
    """SDK type aliases this module binds by ``from application_sdk… import``."""
    if not isinstance(tree, ast.Module):
        return {}
    table = load_sdk_type_aliases()
    if not table:
        return {}
    bound: dict[str, TypeAliasDef] = {}
    for stmt in tree.body:
        if not isinstance(stmt, ast.ImportFrom) or stmt.level != 0 or not stmt.module:
            continue
        if stmt.module != SDK_PACKAGE and not stmt.module.startswith(f"{SDK_PACKAGE}."):
            continue
        for alias in stmt.names:
            sdk_alias = table.get(f"{stmt.module}.{alias.name}")
            if sdk_alias is not None:
                bound[alias.asname or alias.name] = sdk_alias
    return bound
