"""No code under ``application_sdk/`` reads an attribute ``App`` or ``Input``
declares through ``getattr``/``hasattr`` with a string literal.

pyright cannot check a string. ``getattr(app_cls, "preflight_gate_mode", None)``
keeps passing after ``App.preflight_gate_mode`` is renamed or retyped: it just
returns the ``None`` default, so an app that declared a HARD gate runs SOFT and
nothing fails. Attribute access (``app_cls.preflight_gate_mode``) is checked.

This scan flags ``getattr(<recv>, "<name>", ...)`` and ``hasattr(<recv>,
"<name>")`` where:

* ``<name>`` is bound to a value on ``App`` or ``Input`` themselves (a
  ``ClassVar`` default, a method, a pydantic field). Attributes ``App`` only
  *annotates* (``_app_name``, ``_input_type``, ...) are written by registration
  and can be absent on an unregistered class, so a defaulted probe of one is
  meaningful and is left alone.
* ``<recv>`` holds an App class or an Input: it is named ``app_cls`` /
  ``app_class`` (or is ``<x>.app_cls``), or it is a parameter or annotated local
  (``x: Input = ...``) whose annotation names ``App`` or ``Input``. A local the
  scan cannot see the type of is out of reach, so annotate a local that holds
  an App class or an Input.

A function decorated ``@deprecated`` is exempt: a compatibility shim keeps its
old signature, which may accept any class, and a typed read there would break
the callers it exists to protect.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

from application_sdk.app.base import App
from application_sdk.contracts.base import Input

_SDK_ROOT = Path(__file__).resolve().parents[2] / "application_sdk"

_APP_RECEIVER_NAMES = frozenset({"app_cls", "app_class"})
_TYPED_ANNOTATION = re.compile(r"(?<![\w.])(App|Input)(?!\w)")


def _declared_names() -> frozenset[str]:
    names: set[str] = set(Input.model_fields)
    for cls in (App, Input):
        names.update(n for n in vars(cls) if not n.startswith("__"))
    return frozenset(names)


def _is_deprecated(fn: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    for dec in fn.decorator_list:
        target = dec.func if isinstance(dec, ast.Call) else dec
        name = target.attr if isinstance(target, ast.Attribute) else None
        if isinstance(target, ast.Name):
            name = target.id
        if name == "deprecated":
            return True
    return False


def _typed_names(fn: ast.FunctionDef | ast.AsyncFunctionDef) -> frozenset[str]:
    """Parameters and annotated locals of ``fn`` typed as an App or Input."""
    args = fn.args
    every = [*args.posonlyargs, *args.args, *args.kwonlyargs]
    names = {
        a.arg
        for a in every
        if a.annotation is not None
        and _TYPED_ANNOTATION.search(ast.unparse(a.annotation))
    }
    names.update(
        node.target.id
        for node in ast.walk(fn)
        if isinstance(node, ast.AnnAssign)
        and isinstance(node.target, ast.Name)
        and _TYPED_ANNOTATION.search(ast.unparse(node.annotation))
    )
    return frozenset(names)


def _holds_app_or_input(recv: ast.expr, typed: frozenset[str]) -> bool:
    if isinstance(recv, ast.Name):
        return recv.id in _APP_RECEIVER_NAMES or recv.id in typed
    return isinstance(recv, ast.Attribute) and recv.attr == "app_cls"


def find_literal_reads(source: str, declared: frozenset[str]) -> list[str]:
    """``"<line>: <call>"`` for each flagged read in ``source``."""
    tree = ast.parse(source)
    exempt: set[int] = set()
    typed_at: dict[int, frozenset[str]] = {}
    for fn in ast.walk(tree):
        if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        params = _typed_names(fn)
        deprecated = _is_deprecated(fn)
        for node in ast.walk(fn):
            if deprecated:
                exempt.add(id(node))
            typed_at[id(node)] = typed_at.get(id(node), frozenset()) | params

    hits: list[str] = []
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id in ("getattr", "hasattr")
            and len(node.args) >= 2
            and isinstance(node.args[1], ast.Constant)
            and node.args[1].value in declared
            and id(node) not in exempt
            and _holds_app_or_input(node.args[0], typed_at.get(id(node), frozenset()))
        ):
            hits.append(f"{node.lineno}: {ast.unparse(node)}")
    return hits


def test_no_literal_getattr_of_an_app_or_input_attribute() -> None:
    declared = _declared_names()
    offenders = [
        f"{path.relative_to(_SDK_ROOT.parent)}:{hit}"
        for path in sorted(_SDK_ROOT.rglob("*.py"))
        for hit in find_literal_reads(path.read_text(encoding="utf-8"), declared)
    ]
    assert offenders == [], (
        "Read these with attribute access, not a string literal pyright cannot "
        "check (type the receiver as type[App] / Input if it is bare `type`):\n"
        + "\n".join(offenders)
    )


_DECLARED = frozenset({"preflight_gate_mode", "summary"})


@pytest.mark.parametrize(
    "source",
    [
        'def f(app_cls):\n    return getattr(app_cls, "preflight_gate_mode", None)\n',
        'def f(m):\n    return getattr(m.app_cls, "preflight_gate_mode", None)\n',
        'def f(x: type[App] | None):\n    return getattr(x, "preflight_gate_mode")\n',
        'def f(x: "Input"):\n    return hasattr(x, "summary")\n',
        # An annotated local, as in the event route's ``input_data: Input = ...``.
        'def f(t):\n    d: Input = t()\n    return getattr(d, "summary", "")\n',
    ],
)
def test_the_scan_flags_a_literal_read(source: str) -> None:
    assert len(find_literal_reads(source, _DECLARED)) == 1


@pytest.mark.parametrize(
    "source",
    [
        # Attribute access: what the scan asks for.
        "def f(app_cls):\n    return app_cls.preflight_gate_mode\n",
        # Not a declared name.
        'def f(app_cls):\n    return getattr(app_cls, "_app_name", "")\n',
        # Receiver not known to hold an App or Input.
        'def f(x: object):\n    return getattr(x, "summary", None)\n',
        'def f(x: SqlApp):\n    return getattr(x, "summary", None)\n',
        # A variable name, not a literal.
        "def f(app_cls, n):\n    return getattr(app_cls, n)\n",
        # A deprecated shim keeps its old, untyped tolerance.
        '@deprecated("x")\ndef f(app_cls):\n'
        '    return getattr(app_cls, "preflight_gate_mode", None)\n',
    ],
)
def test_the_scan_leaves_other_reads_alone(source: str) -> None:
    assert find_literal_reads(source, _DECLARED) == []


def test_the_declared_set_covers_the_gate_settings() -> None:
    """The scan is only as good as its name set: it must hold the ClassVars the
    gate reads and the Input fields, and leave registration-only names out."""
    declared = _declared_names()
    assert {
        "preflight_gate_mode",
        "preflight_gate_timeout_seconds",
        "artifact_validation_mode",
        "correlation_id",
        "summary",
    } <= declared
    assert "_app_name" not in declared
