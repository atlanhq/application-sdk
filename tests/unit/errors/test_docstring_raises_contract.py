"""A builtin named under ``Raises:`` must be a base of something the body raises.

The typed-failure migration (ADR-0013) swapped many ``raise ValueError`` and
``raise RuntimeError`` sites for ``AppError`` leaves, most of which do not
subclass the builtin they replaced. Where the docstring was not updated, it
still promises the builtin. An author who writes ``except RuntimeError:`` from
that docstring lets the leaf through, and the capability manifest republishes
the stale docstring to agents.

The scan covers the public callables the capability manifest indexes: every
function, and every public method of every class, named in the ``__all__`` of
a public module (``discover_public_modules`` in the manifest extractor), minus
deprecated symbols. For each builtin exception named under ``Raises:``:

- when the body raises something, the builtin must be a base of at least one
  raised class;
- when the body is a one-statement delegation to a function or method of the
  same module, the builtin must be a base of a class that callee raises or
  names in its own ``Raises:`` section;
- otherwise (the builtin comes from a call the scan cannot follow) the entry is
  not checked.

Name the ``AppError`` leaf (or its category base) instead. If the leaf also
subclasses the builtin for compatibility, the builtin may stay.
"""

from __future__ import annotations

import ast
import builtins
import importlib
import importlib.util
import inspect
import re
import sys
import textwrap
from collections.abc import Callable, Iterator
from pathlib import Path
from types import FunctionType, ModuleType

import pytest

_REPO = Path(__file__).resolve().parents[3]
_EXTRACTOR = (
    _REPO / ".claude" / "skills" / "capability-manifest" / "references" / "extractor.py"
)

# Loaded by path, as tests/unit/tools/test_capability_manifest_extractor.py does:
# extractor.py is a standalone stdlib-only script, not a package member.
_spec = importlib.util.spec_from_file_location("_raises_scan_extractor", _EXTRACTOR)
assert _spec and _spec.loader
_extractor = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_extractor)

_BUILTIN_EXCEPTIONS: dict[str, type[BaseException]] = {
    name: obj
    for name, obj in vars(builtins).items()
    if isinstance(obj, type) and issubclass(obj, BaseException)
}

_ENTRY = re.compile(r"([A-Za-z_][\w.]*)\s*:")


def _raises_entries(doc: str | None) -> list[str]:
    """Exception names listed in a Google-style ``Raises:`` section."""
    if not doc:
        return []
    lines = inspect.cleandoc(doc).splitlines()
    names: list[str] = []
    for i, line in enumerate(lines):
        if line.strip() != "Raises:":
            continue
        header_indent = len(line) - len(line.lstrip())
        body = []
        for nxt in lines[i + 1 :]:
            if not nxt.strip():
                continue
            if len(nxt) - len(nxt.lstrip()) <= header_indent:
                break
            body.append(nxt)
        if not body:
            continue
        entry_indent = min(len(b) - len(b.lstrip()) for b in body)
        for b in body:
            if len(b) - len(b.lstrip()) == entry_indent and (
                m := _ENTRY.match(b.strip())
            ):
                names.append(m.group(1))
    return names


def _function_node(func: FunctionType) -> ast.FunctionDef | ast.AsyncFunctionDef | None:
    try:
        source = textwrap.dedent(inspect.getsource(func))
    except (OSError, TypeError):
        return None
    node = ast.parse(source).body[0]
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        return node
    return None


def _resolve(expr: ast.expr, func: FunctionType) -> object:
    if isinstance(expr, ast.Name):
        return func.__globals__.get(expr.id, getattr(builtins, expr.id, None))
    if isinstance(expr, ast.Attribute):
        base = _resolve(expr.value, func)
        return getattr(base, expr.attr, None) if base is not None else None
    return None


def _own_nodes(node: ast.AST) -> Iterator[ast.AST]:
    """Nodes of *node*'s body, not descending into nested scopes."""
    for child in ast.iter_child_nodes(node):
        if isinstance(
            child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)
        ):
            continue
        yield child
        yield from _own_nodes(child)


def _raised_classes(func: FunctionType) -> list[type]:
    node = _function_node(func)
    if node is None:
        return []
    found: list[type] = []
    for n in _own_nodes(node):
        if isinstance(n, ast.Raise) and n.exc is not None:
            exc = n.exc.func if isinstance(n.exc, ast.Call) else n.exc
            cls = _resolve(exc, func)
            if isinstance(cls, type):
                found.append(cls)
    return found


def _documented_classes(func: FunctionType) -> list[type]:
    found: list[type] = []
    for name in _raises_entries(func.__doc__):
        cls = _resolve(ast.parse(name, mode="eval").body, func)
        if isinstance(cls, type):
            found.append(cls)
    return found


def _unwrap(attr: object) -> object:
    if isinstance(attr, (staticmethod, classmethod)):
        return attr.__func__
    if isinstance(attr, property):
        return attr.fget
    return attr


def _delegate_callees(func: FunctionType) -> list[FunctionType]:
    """Same-module functions a one-statement delegator may be calling."""
    node = _function_node(func)
    if node is None:
        return []
    body = list(node.body)
    if (
        body
        and isinstance(body[0], ast.Expr)
        and isinstance(body[0].value, ast.Constant)
    ):
        body = body[1:]
    if len(body) != 1 or not isinstance(body[0], (ast.Return, ast.Expr)):
        return []
    call = body[0].value
    if isinstance(call, ast.Await):
        call = call.value
    if not isinstance(call, ast.Call):
        return []
    target = call.func
    name = (
        target.attr
        if isinstance(target, ast.Attribute)
        else getattr(target, "id", None)
    )
    if not name:
        return []
    module = sys.modules[func.__module__]
    callees: list[FunctionType] = []
    candidate = _unwrap(vars(module).get(name))
    if inspect.isfunction(candidate) and candidate.__module__ == module.__name__:
        callees.append(candidate)
    for obj in vars(module).values():
        if (
            inspect.isclass(obj)
            and obj.__module__ == module.__name__
            and name in vars(obj)
        ):
            method = _unwrap(vars(obj)[name])
            if inspect.isfunction(method):
                callees.append(method)
    return [c for c in callees if c is not func]


def _public_callables() -> list[tuple[str, FunctionType]]:
    deprecations = _extractor.load_deprecations()
    seen: set[FunctionType] = set()
    found: list[tuple[str, FunctionType]] = []

    def add(qualname: str, obj: object) -> None:
        if (
            inspect.isfunction(obj)
            and obj not in seen
            and obj.__module__.startswith("application_sdk.")
        ):
            seen.add(obj)
            found.append((qualname, obj))

    for _subpkg, dotted, names in _extractor.discover_public_modules():
        try:
            module: ModuleType = importlib.import_module(dotted)
        except ModuleNotFoundError:
            continue  # a missing optional dependency; test_imports owns import health
        for name in names:
            try:
                obj = getattr(module, name)
            except (AttributeError, ModuleNotFoundError):
                continue
            defining = getattr(
                sys.modules.get(getattr(obj, "__module__", "")), "__file__", ""
            )
            rel = ""
            if defining and "application_sdk" in Path(defining).parts:
                parts = Path(defining).parts
                rel = "/".join(parts[parts.index("application_sdk") :])
            if _extractor.deprecation_for(name, [dotted], rel, deprecations):
                continue
            if inspect.isclass(obj):
                for attr_name, attr in vars(obj).items():
                    if not attr_name.startswith("_"):
                        add(
                            f"{obj.__module__}.{obj.__qualname__}.{attr_name}",
                            _unwrap(attr),
                        )
            elif inspect.isfunction(obj):
                add(f"{obj.__module__}.{obj.__qualname__}", obj)
    return sorted(found, key=lambda pair: pair[0])


def _violations(qualname: str, func: FunctionType) -> list[str]:
    builtins_named = [
        n for n in _raises_entries(func.__doc__) if n in _BUILTIN_EXCEPTIONS
    ]
    if not builtins_named:
        return []
    raised = _raised_classes(func)
    via = "raises"
    if not raised:
        for callee in _delegate_callees(func):
            raised += _raised_classes(callee) + _documented_classes(callee)
        via = "delegates to code that raises or documents"
    if not raised:
        return []
    out = []
    for name in builtins_named:
        builtin = _BUILTIN_EXCEPTIONS[name]
        if not any(issubclass(cls, builtin) for cls in raised):
            names = sorted({cls.__name__ for cls in raised})
            out.append(f"{qualname}: documents {name}, {via} {', '.join(names)}")
    return out


_CALLABLES = _public_callables()


def test_the_scan_sees_the_public_surface() -> None:
    """Anchor: an import failure must not shrink the scan to nothing."""
    names = {q for q, _ in _CALLABLES}
    assert "application_sdk.app.base.AppStateAccessor.get" in names
    assert (
        "application_sdk.execution._temporal.auth.TemporalAuthManager.acquire_initial_token"
        in names
    )
    assert (
        "application_sdk.observability.logger_adaptor.AtlanLoggerAdapter.process_record"
        in names
    )
    assert len(_CALLABLES) > 500


def test_documented_builtin_raises_match_the_body() -> None:
    bad = [v for q, f in _CALLABLES for v in _violations(q, f)]
    assert not bad, (
        "These docstrings name a builtin exception under Raises: that the "
        "code no longer raises. Name the AppError leaf (or its category base) "
        "instead:\n  " + "\n  ".join(bad)
    )


def _sample(doc: str) -> Callable[..., None]:
    def f() -> None:
        pass

    f.__doc__ = doc
    return f


@pytest.mark.parametrize(
    ("doc", "expected"),
    [
        (
            "X.\n\nRaises:\n    ValueError: bad.\n    KeyError: missing.\n",
            ["ValueError", "KeyError"],
        ),
        (
            "X.\n\nRaises:\n    ValueError: bad, and a long reason\n        that wraps: here.\n",
            ["ValueError"],
        ),
        (
            "X.\n\nArgs:\n    a: thing.\n\nRaises:\n    errors.Foo: bad.\n\nReturns:\n    Y.\n",
            ["errors.Foo"],
        ),
        ("X.\n\nReturns:\n    Y.\n", []),
    ],
)
def test_raises_section_parser(doc: str, expected: list[str]) -> None:
    assert _raises_entries(_sample(doc).__doc__) == expected
