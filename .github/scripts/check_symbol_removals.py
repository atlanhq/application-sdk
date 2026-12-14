#!/usr/bin/env python3
"""Importable-surface removal gate (FND-2388).

Answers the one question no other check in this repo asks: **what did this
change take away?**

Every existing surface guard compares the tree against itself.
``capability-manifest-check`` regenerates ``docs/agents/sdk-capabilities.md``
and diffs it against the committed copy, so it proves the manifest is fresh —
not that the surface is intact.  The deprecated-symbol manifest
(``gen-deprecations``) scans for *live* markers, so a symbol deleted outright
leaves nothing behind for it to record.  Neither can see a deletion, and that
is exactly how 3.36.0 shipped nine removed ``preflight_gate`` names and walled
off fifteen connector repos at test collection.

This gate compares the surface at ``HEAD`` against the surface at the **last
released tag** — the thing consumers actually pinned — and fails when a name
that shipped has simply stopped existing.

The policy, in one line
-----------------------

**You may not remove a name that was not already marked deprecated in the
previous release.**

Converting a name into a deprecated alias keeps it *present*, so a properly
deprecated removal produces no finding at all: there is nothing to except, no
second registry to keep in sync, and no way for the excuse to drift away from
the code.  ``@deprecated`` on a def or class, or a PEP 562 ``__getattr__``
alias entry, both keep the name in the snapshot.  When the deprecation horizon
finally arrives, the name is deleted from a base that already marked it
deprecated, and the gate stays quiet.

A **parameter** follows the same rule one level down (FND-5542). It cannot
carry ``@deprecated``; ``docs/standards/symbols.md`` deprecates it with a
``DeprecationWarning`` (``_deprecation.warn_deprecated``) raised when a caller
passes it. A parameter the base release warned about that way may be deleted:
see :func:`_deprecated_params` for exactly what counts.

Two severities, and why the split is where it is
------------------------------------------------

``blocking`` — the name is public, or it is a public name living in a private
module (``application_sdk.execution._temporal.preflight_gate.resolve_gate_attempts``).
This is five of the nine names FND-2388 lost.  A public name in a private
module reads as callable API to everybody who finds it, and the SDK has no
mechanism that stops an app importing it.

``advisory`` — the name itself is underscore-prefixed
(``_GATE_BROKEN_CATEGORIES``, ``_is_gate_broken``).  Reported, never fails.
Renaming a private helper is ordinary refactoring and making it cost a
deprecation cycle would be a tax on every internal change.  The fleet's use of
these four names is a *consumer-side* defect, and conformance rule B008
``PrivateSdkModuleImport`` is the fix for it — not a permanent freeze on the
SDK's internals.

Also ``advisory`` — the name was an import of a module with no ``__all__``
(so the gate counted it), and HEAD gives that module an ``__all__`` that
leaves the name out while still importing it.  The name still imports; it
just stops being surface from the next release on.  Narrowing an ``__all__``
the base already declared gets no such pass (FND-4259).

A blocking removal has exactly two ways through: deprecate it first (the
supported path, see ``docs/standards/symbols.md``), or declare the break
in the commit subject (``feat!:`` / ``fix!:`` / a ``BREAKING CHANGE:`` trailer),
which routes it to a major bump in ``release-version-bump.yaml`` instead of
riding out on a patch the way #3685 did.

What this gate does not cover
-----------------------------

It guards the **shape** of the surface, not its semantics. Specifically, it does
not compare default *values*: changing ``mode: PreflightGateMode =
PreflightGateMode.SOFT`` to ``mode: PreflightGateMode | None = None`` produces no
finding, because the parameter still exists and still has a default.

That is deliberate. The SDK changes defaults often and on purpose, and a gate
that argued about every one would be noise nobody reads. But it is a genuine
blind spot rather than covered ground: a default-value change can alter
behaviour for every caller who never passed the argument, and nothing here will
say so. Do not read a green run as "the behaviour is unchanged" — it means no
name vanished and no signature narrowed.

Also not covered: a changed return type, a narrowed exception contract, and any
behavioural change behind an unchanged signature.

The one exception is the **override check** (FND-6011). For the methods of the
classes listed in ``override_surface.json`` (classes connector apps subclass),
callers are not the only consumers: overrides are too, and an override must
match the base ``def``. There, a changed default, a new optional parameter and
a provably narrowed return type are all findings (:func:`_shape_changes`). The
trigger was 3.63.0: a keyword-only ``follow_redirects=False`` on
``BaseClient.execute_http_get_request`` broke no caller and every app that
overrode the method. A deliberate override break passes only when the PR title
declares it and the PR body's ``Migration`` section names the method (with its
class) and what changed in it.

The class list is read from the PR's **base revision** (``--override-base-sha``,
FND-6154), not from the tree under review: a PR that dropped ``BaseClient``
from the list alongside the 3.63.0 change used to pass. The check covers the
base's classes plus any the PR adds; a class the PR drops from the list is a
finding, blocking unless the PR title declares a break; and a config missing at
either end stops the gate (exit 2).

Why AST and not import
----------------------

The base side is a checkout of a *previous release*, whose dependency set no
longer matches the current lock.  Importing it would mean resolving an old
environment in CI, and an import failure would silently degrade the gate to
"no removals found" — the fail-open shape that makes a gate worthless.  Parsing
is hermetic: a file that will not parse is reported, never skipped silently.

Exit codes:
  * 0 — no blocking removals (advisory findings may still be reported).
  * 1 — at least one blocking removal with no deprecation and no declared break.
  * 2 — the gate could not run (bad arguments, unreadable tree, unparseable
        module).  Never confused with "clean": a gate that cannot see must not
        report success.
"""

from __future__ import annotations

import argparse
import ast
import json
import re
import subprocess
import sys
import tarfile
import tempfile
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import asdict, dataclass, field, replace
from enum import StrEnum
from pathlib import Path
from typing import cast

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _baseline_gate import (  # noqa: E402 — sibling script, path set above
    GIT_TIMEOUT_S,
    BaseRevisionError,
    Runner,
    read_base_baseline,
)
from conventional_breaking import (  # noqa: E402 — sibling script, path set above
    declares_breaking_change,
    squashed_subject,
)

#: The distribution package whose surface this gate guards.
DEFAULT_PACKAGE = "application_sdk"

#: Module-level dict literal that maps a PEP 562 alias name to its replacement.
#: Prescribed by ``docs/standards/symbols.md`` so this gate can read the alias
#: set statically; ``application_sdk/execution/_temporal/preflight_gate.py`` is
#: the reference implementation.
ALIAS_MAPPING_NAME = "_DEPRECATED_CONSTANTS"
#: A package ``__init__``'s PEP 562 map of names it serves lazily (not
#: deprecated): ``{"Name": ("defining.module", "attr")}``.
LAZY_MAPPING_NAME = "_LAZY"

#: Decorator names that mark a def/class as deprecated (``typing_extensions``
#: and ``warnings`` both export ``deprecated``; either import style is matched
#: on the attribute name alone).
_DEPRECATED_DECORATORS = frozenset({"deprecated"})

# The breaking-change predicate is NOT defined here. It lives in
# conventional_breaking so this gate and release.py cannot drift: relaxing a
# blocking removal is only sound if the release automation actually cuts a
# major for the same text. See that module for the two divergences this
# arrangement replaced.

#: Dunder names that are module plumbing rather than surface. ``__getattr__``
#: and ``__all__`` describe the surface; they are not themselves part of it.
_PLUMBING = frozenset(
    {
        "__all__",
        "__getattr__",
        "__dir__",
        "__doc__",
        "__future__",
        "__name__",
        "__path__",
        "__version__",
        "annotations",
    }
)


# ---------------------------------------------------------------------------
# Snapshot model
# ---------------------------------------------------------------------------


class SymbolKind(StrEnum):
    """What binds an importable name. The value is what a snapshot's JSON stores."""

    FUNCTION = "function"
    """A top-level ``def`` / ``async def``."""
    CLASS = "class"
    """A top-level ``class``."""
    METHOD = "method"
    """A public method (or ``__init__``) of a top-level class, as ``Cls.name``."""
    CONSTANT = "constant"
    """A top-level assignment or annotated assignment."""
    REEXPORT = "reexport"
    """A name a module deliberately re-publishes from elsewhere (eager or lazy)."""
    ALIAS = "alias"
    """A deprecated name served only by the PEP 562 alias shim."""


@dataclass(frozen=True)
class ParamShape:
    """One parameter as an overriding subclass must repeat it (FND-6011)."""

    name: str
    kind: str
    """One of the ``POSITIONAL_ONLY`` … ``VAR_KEYWORD`` constants."""
    annotation: str | None = None
    """The annotation as source text, ``None`` when unannotated."""
    default: str | None = None
    """The default as source text, ``None`` when the parameter has none."""


@dataclass(frozen=True)
class CallShape:
    """Everything about one ``def`` that an override has to agree with.

    :class:`Symbol`'s ``params`` / ``required_params`` / ``param_kinds`` answer
    the caller's question (can my call still bind?). An override asks a
    stricter one: is my ``def`` still compatible with the base's? A new
    keyword-only parameter with a default breaks no caller but breaks every
    override, so the override check needs annotations, defaults, the return
    type and how the method binds as well.
    """

    params: tuple[ParamShape, ...] = ()
    returns: str | None = None
    is_async: bool = False
    binding: str = "instance"
    """``instance`` | ``static`` | ``class`` | ``property``."""

    @classmethod
    def from_json(cls, raw: Mapping[str, object]) -> CallShape:
        params = raw["params"] if "params" in raw else ()
        return cls(
            params=tuple(
                ParamShape(
                    name=str(p["name"]),
                    kind=str(p["kind"]),
                    annotation=_opt_str(p["annotation"] if "annotation" in p else None),
                    default=_opt_str(p["default"] if "default" in p else None),
                )
                for p in _json_objects(params)
            ),
            returns=_opt_str(raw["returns"] if "returns" in raw else None),
            is_async=raw["is_async"] is True if "is_async" in raw else False,
            binding=str(raw["binding"]) if "binding" in raw else "instance",
        )


def _opt_str(value: object) -> str | None:
    return value if isinstance(value, str) else None


def _json_objects(value: object) -> list[Mapping[str, object]]:
    """The JSON objects in a decoded JSON array; anything else reads as empty."""
    if not isinstance(value, list):
        return []
    return [
        cast("Mapping[str, object]", item)
        for item in cast("list[object]", value)
        if isinstance(item, dict)
    ]


@dataclass(frozen=True)
class Symbol:
    """One importable name, keyed in a snapshot by ``module:qualname``."""

    module: str
    qualname: str
    kind: SymbolKind
    deprecated: bool
    """True when the name carries ``@deprecated`` or is served by a PEP 562 alias."""
    params: tuple[str, ...] = ()
    """Parameter names for a callable, in declaration order."""
    required_params: tuple[str, ...] = ()
    """The subset of *params* with no default — narrowing these is a break."""
    param_kinds: tuple[str, ...] = ()
    """How each of *params* may be passed, positionally aligned with it."""
    deprecated_params: tuple[str, ...] = ()
    """The subset of *params* the body warns about when a caller passes them.

    Deleting one of these is the removal the deprecation bought, so it is not
    narrowing. See :func:`_deprecated_params`."""
    shape: CallShape | None = None
    """The full shape of a method's implementation, for the override check."""
    overloads: tuple[CallShape, ...] = ()
    """The shape of each ``@overload`` of a method, in declaration order."""
    origin: str = ""
    """``module:Class.method`` of the ``def`` a method symbol came from.

    Inheritance and re-exports copy a method onto other keys; the origin stays
    the definition's, so the override check can tell one inherited change
    reaching several classes from unrelated same-named methods."""

    @property
    def key(self) -> str:
        return f"{self.module}:{self.qualname}"

    @property
    def is_private_name(self) -> bool:
        """True when any part of the qualname is underscore-prefixed (advisory tier).

        Every component counts, so a public method on a private class
        (``_Helper.run``) is as advisory as the class itself — the owner is
        private, so nothing hanging off it was ever offered.

        Dunders are not private in this sense: ``__init__`` narrowing is a real
        break for anyone subclassing, and that subclass may be an app's.
        """
        return any(
            part.startswith("_") and not part.startswith("__")
            for part in self.qualname.split(".")
        )


@dataclass
class Snapshot:
    """The importable surface of one tree."""

    package: str
    symbols: dict[str, Symbol] = field(default_factory=dict)
    declared_modules: set[str] | None = field(default_factory=set)
    """Modules that declare ``__all__``; their surface is what it lists.

    ``None`` when unknown: a snapshot written before this field existed did not
    record it, and an empty set there would read as "no module declared
    ``__all__``", waiving the narrowing of one that did."""
    undeclared: set[str] = field(default_factory=set)
    """``module:name`` keys for intra-package imports a module still binds at
    module scope but leaves out of its ``__all__``. Importable, but not surface."""

    def to_json(self) -> str:
        payload = {
            "package": self.package,
            "symbols": {k: asdict(v) for k, v in sorted(self.symbols.items())},
            "declared_modules": (
                None if self.declared_modules is None else sorted(self.declared_modules)
            ),
            "undeclared": sorted(self.undeclared),
        }
        return json.dumps(payload, indent=2, sort_keys=True)

    @classmethod
    def from_json(cls, text: str) -> Snapshot:
        raw = json.loads(text)
        symbols = {
            key: Symbol(
                module=rec["module"],
                qualname=rec["qualname"],
                kind=SymbolKind(rec["kind"]),
                deprecated=rec["deprecated"],
                params=tuple(rec.get("params", ())),
                required_params=tuple(rec.get("required_params", ())),
                param_kinds=tuple(rec.get("param_kinds", ())),
                deprecated_params=tuple(rec.get("deprecated_params", ())),
                shape=(
                    CallShape.from_json(rec["shape"])
                    if "shape" in rec and isinstance(rec["shape"], dict)
                    else None
                ),
                origin=str(rec["origin"]) if "origin" in rec else "",
                overloads=tuple(
                    CallShape.from_json(o)
                    for o in _json_objects(
                        rec["overloads"] if "overloads" in rec else ()
                    )
                ),
            )
            for key, rec in raw["symbols"].items()
        }
        return cls(
            package=raw["package"],
            symbols=symbols,
            declared_modules=(
                None
                if raw.get("declared_modules") is None
                else set(raw["declared_modules"])
            ),
            undeclared=set(raw.get("undeclared", ())),
        )


# ---------------------------------------------------------------------------
# Extraction
# ---------------------------------------------------------------------------


def module_path(file: Path, package_root: Path, package: str) -> str:
    """Dotted module path for *file* beneath *package_root*.

    ``application_sdk/app/__init__.py`` → ``application_sdk.app``;
    ``application_sdk/discovery.py``    → ``application_sdk.discovery``.
    """
    rel = file.relative_to(package_root).with_suffix("")
    parts = [package, *rel.parts]
    if parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


def iter_modules(package_root: Path) -> Iterator[Path]:
    """Every ``.py`` file under *package_root*, in stable order."""
    yield from sorted(p for p in package_root.rglob("*.py") if p.is_file())


def _is_deprecated_decorator(node: ast.expr) -> bool:
    """True for ``@deprecated(...)`` / ``@typing_extensions.deprecated(...)``."""
    target = node.func if isinstance(node, ast.Call) else node
    if isinstance(target, ast.Name):
        return target.id in _DEPRECATED_DECORATORS
    if isinstance(target, ast.Attribute):
        return target.attr in _DEPRECATED_DECORATORS
    return False


#: How a parameter may be passed.
POSITIONAL_ONLY = "positional-only"
POSITIONAL_OR_KEYWORD = "positional-or-keyword"
KEYWORD_ONLY = "keyword-only"
VAR_POSITIONAL = "var-positional"
VAR_KEYWORD = "var-keyword"

#: The call styles each kind accepts. A kind change narrows when it takes a
#: style away: ``positional-or-keyword`` → ``keyword-only`` drops "positional"
#: and breaks ``f(1)``; → ``positional-only`` drops "keyword" and breaks
#: ``f(x=1)``. The reverse adds a style and breaks nobody, so *loosening* a
#: parameter is never a finding.
_ACCEPTS: dict[str, frozenset[str]] = {
    POSITIONAL_ONLY: frozenset({"positional"}),
    POSITIONAL_OR_KEYWORD: frozenset({"positional", "keyword"}),
    KEYWORD_ONLY: frozenset({"keyword"}),
    VAR_POSITIONAL: frozenset({"positional"}),
    VAR_KEYWORD: frozenset({"keyword"}),
}


def _signature(
    node: ast.FunctionDef | ast.AsyncFunctionDef,
) -> tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...]]:
    """Return ``(all param names, required param names, param kinds)`` for *node*.

    ``self``/``cls`` are dropped so a method reads the same as the call an app
    actually writes.  ``*args``/``**kwargs`` are recorded by name because their
    disappearance narrows the surface too.

    Kinds ride in a parallel tuple rather than encoded into the names.
    Encoding them (``/x``, ``*x``) collides — a var-positional and a
    keyword-only render identically — and turns every *widening* into a
    spurious dropped-name finding, since ``def f(*, x)`` → ``def f(x)`` breaks
    nobody but would read as ``*x`` having been removed.
    """
    args = node.args
    posonly = [a.arg for a in args.posonlyargs]
    plain = [a.arg for a in args.args]

    # ``self``/``cls`` is dropped so a method reads as the call an app writes.
    # It can only ever be the first parameter, positional-only or not.
    if posonly and posonly[0] in ("self", "cls"):
        posonly.pop(0)
    elif plain and plain[0] in ("self", "cls"):
        plain.pop(0)

    names: list[str] = [*posonly, *plain]
    kinds: list[str] = [
        *([POSITIONAL_ONLY] * len(posonly)),
        *([POSITIONAL_OR_KEYWORD] * len(plain)),
    ]

    # Defaults right-align across posonly + args together.
    n_defaulted = len(args.defaults)
    required = names[: len(names) - n_defaulted] if n_defaulted else list(names)

    if args.vararg:
        names.append(f"*{args.vararg.arg}")
        kinds.append(VAR_POSITIONAL)
    for kwarg, default in zip(args.kwonlyargs, args.kw_defaults, strict=True):
        names.append(kwarg.arg)
        kinds.append(KEYWORD_ONLY)
        if default is None:
            required.append(kwarg.arg)
    if args.kwarg:
        names.append(f"**{args.kwarg.arg}")
        kinds.append(VAR_KEYWORD)
    return tuple(names), tuple(required), tuple(kinds)


def _source(node: ast.expr | None) -> str | None:
    """*node* as normalised source text; a string annotation is unquoted first."""
    if node is None:
        return None
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        try:
            return ast.unparse(ast.parse(node.value, mode="eval").body)
        except SyntaxError:
            return node.value
    return ast.unparse(node)


def _decorator_name(node: ast.expr) -> str | None:
    """``x`` for ``@x``, ``@x(...)``, ``@mod.x`` and ``@prop.x``."""
    target = node.func if isinstance(node, ast.Call) else node
    if isinstance(target, ast.Name):
        return target.id
    if isinstance(target, ast.Attribute):
        return target.attr
    return None


def _is_overload(node: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    return any(_decorator_name(d) == "overload" for d in node.decorator_list)


_BINDINGS = {
    "staticmethod": "static",
    "classmethod": "class",
    "property": "property",
    "cached_property": "property",
}


def _call_shape(node: ast.FunctionDef | ast.AsyncFunctionDef) -> CallShape:
    """The :class:`CallShape` of *node*, ``self``/``cls`` dropped as in :func:`_signature`."""
    args = node.args
    binding = "instance"
    for decorator in node.decorator_list:
        binding = _BINDINGS.get(_decorator_name(decorator) or "", binding)
    positional = [*args.posonlyargs, *args.args]
    pos_defaults: list[ast.expr | None] = [None] * (
        len(positional) - len(args.defaults)
    ) + list(args.defaults)
    params: list[ParamShape] = []
    for index, (arg, default) in enumerate(zip(positional, pos_defaults, strict=True)):
        if index == 0 and binding != "static" and arg.arg in ("self", "cls"):
            continue
        params.append(
            ParamShape(
                name=arg.arg,
                kind=(
                    POSITIONAL_ONLY
                    if index < len(args.posonlyargs)
                    else POSITIONAL_OR_KEYWORD
                ),
                annotation=_source(arg.annotation),
                default=_source(default),
            )
        )
    if args.vararg:
        params.append(
            ParamShape(
                name=f"*{args.vararg.arg}",
                kind=VAR_POSITIONAL,
                annotation=_source(args.vararg.annotation),
            )
        )
    for arg, default in zip(args.kwonlyargs, args.kw_defaults, strict=True):
        params.append(
            ParamShape(
                name=arg.arg,
                kind=KEYWORD_ONLY,
                annotation=_source(arg.annotation),
                default=_source(default),
            )
        )
    if args.kwarg:
        params.append(
            ParamShape(
                name=f"**{args.kwarg.arg}",
                kind=VAR_KEYWORD,
                annotation=_source(args.kwarg.annotation),
            )
        )
    return CallShape(
        params=tuple(params),
        returns=_source(node.returns),
        is_async=isinstance(node, ast.AsyncFunctionDef),
        binding=binding,
    )


def _call_name(node: ast.Call) -> str | None:
    """``f`` for ``f(...)`` and ``mod.f(...)``; ``None`` for anything else."""
    func = node.func
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        return func.attr
    return None


def _is_deprecation_category(node: ast.expr) -> bool:
    """``DeprecationWarning`` or ``builtins.DeprecationWarning``."""
    return (isinstance(node, ast.Name) and node.id == "DeprecationWarning") or (
        isinstance(node, ast.Attribute) and node.attr == "DeprecationWarning"
    )


def _deprecation_notice(node: ast.Call) -> ast.expr | None:
    """The argument of *node* that names what is deprecated, if *node* is a notice.

    * ``warnings.warn(msg, DeprecationWarning)`` (category positional or as
      ``category=``) → ``msg``.
    * ``warn_deprecated(name, replacement, remove_in)`` → ``name``. Only
      ``name``: the replacement and note routinely name *other* parameters
      ("use raise_on_error=True"), which are not the deprecated ones.
    """

    def arg(position: int, keyword: str) -> ast.expr | None:
        if len(node.args) > position:
            return node.args[position]
        return next((k.value for k in node.keywords if k.arg == keyword), None)

    name = _call_name(node)
    if name == "warn_deprecated":
        return arg(0, "name")
    if name == "warn":
        category = arg(1, "category")
        if category is not None and _is_deprecation_category(category):
            return arg(0, "message")
    return None


def _param_defaults(
    node: ast.FunctionDef | ast.AsyncFunctionDef,
) -> dict[str, ast.expr]:
    """``{name: default expression}`` for every parameter of *node* that has one."""
    args = node.args
    positional = [*args.posonlyargs, *args.args]
    defaults: dict[str, ast.expr] = {
        a.arg: d
        for a, d in zip(
            positional[len(positional) - len(args.defaults) :],
            args.defaults,
            strict=True,
        )
    }
    defaults.update(
        (a.arg, d)
        for a, d in zip(args.kwonlyargs, args.kw_defaults, strict=True)
        if d is not None
    )
    return defaults


def _is_falsy_literal(node: ast.expr) -> bool:
    """``None``, ``False``, ``0``, ``""`` and the like: a literal that tests false."""
    return isinstance(node, ast.Constant) and not node.value


def _presence_checks(test: ast.expr, defaults: dict[str, ast.expr]) -> set[str]:
    """The parameter *test* proves was passed, when that is all it checks.

    Proof means the test is false at the parameter's own default, so omitting
    the parameter can never reach the notice:

    * ``p is not <default>`` — the right-hand side is the same expression as
      ``p``'s default (``p=None`` / ``p is not None``, ``p=_UNSET`` /
      ``p is not _UNSET``). ``p is not _UNSET`` with ``p=None`` proves
      nothing: omitting ``p`` passes it.
    * a bare ``p`` whose default is a falsy literal. A truthy or non-literal
      default (``p=_UNSET``) makes the bare test true when ``p`` is omitted.

    A parameter with no default is always passed, so no test proves anything
    about it. The check must be the whole test: ``p is None`` deprecates
    *omitting* ``p`` (a default), and ``p is not None and not isinstance(p,
    X)`` deprecates one *form* of the value
    (``resolve_credential_file(dest_dir=<str>)``); in both, ``p`` stays.
    """
    if isinstance(test, ast.Name):
        default = defaults.get(test.id)
        return (
            {test.id} if default is not None and _is_falsy_literal(default) else set()
        )
    if (
        isinstance(test, ast.Compare)
        and isinstance(test.left, ast.Name)
        and len(test.ops) == 1
        and isinstance(test.ops[0], ast.IsNot)
    ):
        default = defaults.get(test.left.id)
        if default is not None and ast.dump(default) == ast.dump(test.comparators[0]):
            return {test.left.id}
    return set()


def _immediate_calls(node: ast.AST) -> Iterator[ast.Call]:
    """Every call in *node* that runs when *node* does.

    A ``lambda`` or generator expression body runs only if something later
    calls or iterates it, so a notice inside one is not emitted on the
    caller's path and does not count.
    """
    if isinstance(node, (ast.Lambda, ast.GeneratorExp)):
        return
    if isinstance(node, ast.Call):
        yield node
    for child in ast.iter_child_nodes(node):
        yield from _immediate_calls(child)


def _deprecated_params(node: ast.FunctionDef | ast.AsyncFunctionDef) -> tuple[str, ...]:
    """The parameters *node*'s body deprecates, in declaration order.

    A parameter counts only when **both** hold for one notice
    (``warnings.warn(..., DeprecationWarning)`` or ``warn_deprecated(...)``):

    1. the notice sits under an ``if`` that is true only when the caller
       passed the parameter (:func:`_presence_checks`), and
    2. the notice names the parameter as a whole word (the message, or
       ``warn_deprecated``'s ``name``).

    Both, because either alone over-matches. A notice under ``if p is None:``
    names ``p`` but deprecates leaving it out; a notice under ``if p:`` that
    names only ``q`` says nothing about ``p``. Nested defs and classes are not
    entered: their notices belong to them. A notice inside a ``lambda`` or a
    generator expression is not counted either (:func:`_immediate_calls`).
    """
    args = node.args
    params = {a.arg for a in (*args.posonlyargs, *args.args, *args.kwonlyargs)} - {
        "self",
        "cls",
    }
    defaults = _param_defaults(node)
    found: set[str] = set()

    def notices(stmt: ast.stmt) -> Iterator[ast.expr]:
        for call in _immediate_calls(stmt):
            notice = _deprecation_notice(call)
            if notice is not None:
                yield notice

    def visit(body: Sequence[ast.stmt], guarded: frozenset[str]) -> None:
        for stmt in body:
            if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                continue
            if isinstance(stmt, ast.If):
                visit(
                    stmt.body,
                    guarded | (_presence_checks(stmt.test, defaults) & params),
                )
                visit(stmt.orelse, guarded)
                continue
            children = [
                getattr(stmt, attr)
                for attr in ("body", "orelse", "finalbody")
                if isinstance(getattr(stmt, attr, None), list)
            ]
            children += [h.body for h in getattr(stmt, "handlers", ())]
            children += [c.body for c in getattr(stmt, "cases", ())]
            if children:
                for child in children:
                    visit(child, guarded)
                continue
            if not guarded:
                continue
            for notice in notices(stmt):
                text = " ".join(
                    n.value
                    for n in ast.walk(notice)
                    if isinstance(n, ast.Constant) and isinstance(n.value, str)
                )
                found.update(
                    p
                    for p in guarded
                    if re.search(rf"(?<![\w]){re.escape(p)}(?![\w])", text)
                )

    visit(node.body, frozenset())
    ordered = [a.arg for a in (*args.posonlyargs, *args.args, *args.kwonlyargs)]
    return tuple(p for p in ordered if p in found)


def _module_getattr(tree: ast.Module) -> ast.AST | None:
    """The module's PEP 562 ``__getattr__``, or ``None`` without one.

    Either a ``def __getattr__`` or ``__getattr__ = deprecated_module_getattr(...)``
    (``application_sdk._deprecation``'s factory). For the factory the call is
    returned, so a walk over it sees the tables it was handed.
    """
    for node in tree.body:
        if (
            isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            and node.name == "__getattr__"
        ):
            return node
        if (
            isinstance(node, ast.Assign)
            and any(
                isinstance(t, ast.Name) and t.id == "__getattr__" for t in node.targets
            )
            and _is_getattr_factory(node.value)
        ):
            return node.value
    return None


def _is_getattr_factory(node: ast.expr) -> bool:
    """``deprecated_module_getattr(...)`` or ``_deprecation.deprecated_module_getattr(...)``.

    Only the shared factory is known to serve the table it is handed; any other
    callable assigned to ``__getattr__`` might raise for every name.
    """
    if not isinstance(node, ast.Call):
        return False
    func = node.func
    name = (
        func.id
        if isinstance(func, ast.Name)
        else func.attr
        if isinstance(func, ast.Attribute)
        else None
    )
    return name == "deprecated_module_getattr"


def _alias_names(tree: ast.Module) -> set[str]:
    """Names served by the module's PEP 562 deprecation shim.

    Reads the keys of the module-level ``_DEPRECATED_CONSTANTS`` dict literal,
    and only when the module also defines ``__getattr__`` — the dict alone
    serves nothing, and a module that has the shim without the mapping is
    serving names this gate cannot enumerate (reported by the caller).
    """
    if _module_getattr(tree) is None:
        return set()
    names: set[str] = set()
    for node in tree.body:
        targets: Sequence[ast.expr]
        if isinstance(node, ast.Assign):
            targets = node.targets
        elif isinstance(node, ast.AnnAssign):
            targets = [node.target]
        else:
            continue
        if not any(
            isinstance(t, ast.Name) and t.id == ALIAS_MAPPING_NAME for t in targets
        ):
            continue
        if isinstance(node.value, ast.Dict):
            names.update(
                k.value
                for k in node.value.keys
                if isinstance(k, ast.Constant) and isinstance(k.value, str)
            )
    return names


def _lazy_names(tree: ast.Module) -> dict[str, tuple[str, str]]:
    """Names served lazily by the module's ``__getattr__``, mapped to their source.

    Reads the module-level ``_LAZY`` dict literal of ``"Name": ("module", "attr")``
    entries, and only when the module also defines ``__getattr__``. A package
    ``__init__`` uses it to keep a name importable without importing its module
    at package-import time, so the name is surface exactly like an eager
    re-export.
    """
    if _module_getattr(tree) is None:
        return {}
    served: dict[str, tuple[str, str]] = {}
    for node in tree.body:
        targets: Sequence[ast.expr]
        if isinstance(node, ast.Assign):
            targets = node.targets
        elif isinstance(node, ast.AnnAssign):
            targets = [node.target]
        else:
            continue
        if not any(
            isinstance(t, ast.Name) and t.id == LAZY_MAPPING_NAME for t in targets
        ):
            continue
        if not isinstance(node.value, ast.Dict):
            continue
        for k, v in zip(node.value.keys, node.value.values, strict=True):
            if (
                isinstance(k, ast.Constant)
                and isinstance(k.value, str)
                and isinstance(v, ast.Tuple)
                and len(v.elts) == 2
                and all(
                    isinstance(e, ast.Constant) and isinstance(e.value, str)
                    for e in v.elts
                )
            ):
                served[k.value] = (v.elts[0].value, v.elts[1].value)  # pyright: ignore[reportAttributeAccessIssue, reportUnknownMemberType]
    return served


def _alias_targets(tree: ast.Module, package: str) -> dict[str, tuple[str, str]]:
    """``{alias: (module, name)}`` for shim entries whose replacement is in *package*.

    Reads the dotted replacement path of each ``_DEPRECATED_CONSTANTS`` entry
    (``"Name": ("application_sdk.home.Name", "why")``). Following it gives the
    alias the members of the object it serves, so a deprecated alias of a
    class keeps exactly the methods its target has, no more.
    """
    if _module_getattr(tree) is None:
        return {}
    targets: dict[str, tuple[str, str]] = {}
    for node in tree.body:
        if isinstance(node, ast.Assign):
            names = [t.id for t in node.targets if isinstance(t, ast.Name)]
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            names = [node.target.id]
        else:
            continue
        if ALIAS_MAPPING_NAME not in names or not isinstance(node.value, ast.Dict):
            continue
        for k, v in zip(node.value.keys, node.value.values, strict=True):
            if not (isinstance(k, ast.Constant) and isinstance(k.value, str)):
                continue
            if not (
                isinstance(v, ast.Tuple)
                and v.elts
                and isinstance(v.elts[0], ast.Constant)
                and isinstance(v.elts[0].value, str)
            ):
                continue
            src_module, _, src_name = v.elts[0].value.rpartition(".")
            if src_module == package or src_module.startswith(package + "."):
                targets[k.value] = (src_module, src_name)
    return targets


def reexport_sources(
    tree: ast.Module, module: str, package: str = DEFAULT_PACKAGE
) -> dict[str, tuple[str, str]]:
    """``{bound name: (source module, source name)}`` for intra-package re-exports.

    Covers ``from <package>... import X`` at module level (relative or absolute)
    and the ``_LAZY`` map. Used to follow a re-export to the definition it
    names, so a class that moves to another module keeps its methods on the
    surface of every module that re-exports it.
    """
    is_package = module.split(".")[-1] == "__init__"
    here = module.removesuffix(".__init__") if is_package else module
    parent = here if is_package else here.rpartition(".")[0]
    sources: dict[str, tuple[str, str]] = dict(_lazy_names(tree))
    for node in tree.body:
        if not isinstance(node, ast.ImportFrom):
            continue
        src = node.module or ""
        if node.level:
            parts = parent.split(".")
            parts = parts[: len(parts) - (node.level - 1)]
            src = ".".join([*parts, src] if src else parts)
        if not (src == package or src.startswith(package + ".")):
            continue
        for alias in node.names:
            if alias.name != "*":
                sources.setdefault(alias.asname or alias.name, (src, alias.name))
    for name, target in _alias_targets(tree, package).items():
        sources.setdefault(name, target)
    return sources


def _declared_all(tree: ast.Module) -> frozenset[str] | None:
    """The module's ``__all__`` as a set, or ``None`` when it declares none."""
    for node in tree.body:
        targets: Sequence[ast.expr]
        if isinstance(node, ast.Assign):
            targets = node.targets
        elif isinstance(node, ast.AnnAssign):
            targets = [node.target]
        else:
            continue
        if not any(isinstance(t, ast.Name) and t.id == "__all__" for t in targets):
            continue
        if isinstance(node.value, (ast.List, ast.Tuple, ast.Set)):
            return frozenset(
                e.value
                for e in node.value.elts
                if isinstance(e, ast.Constant) and isinstance(e.value, str)
            )
    return None


def _reexported_names(
    node: ast.Import | ast.ImportFrom,
    declared_all: frozenset[str] | None,
    package: str,
) -> list[str]:
    """Names *node* re-exports as part of this module's surface.

    A top-level import always *binds* a name, but binding is not publishing.
    Two signals separate the two, and a module needs only one:

    * ``__all__`` lists the name — an explicit declaration, and the strongest
      signal there is;
    * the import is intra-package (a relative import, or an absolute one rooted
      at *package*) — the shape of a deliberate re-export, and the one every
      package ``__init__`` in this repo uses.

    Everything else — ``from decimal import Decimal`` in a leaf module — is an
    implementation detail. Counting those would fail the gate on any tidy-up of
    an unused import, which is the fastest way to teach people to ignore it.
    """
    intra_package = False
    if isinstance(node, ast.ImportFrom):
        intra_package = bool(node.level) or (
            node.module is not None
            and (node.module == package or node.module.startswith(package + "."))
        )
    else:
        intra_package = any(
            alias.name == package or alias.name.startswith(package + ".")
            for alias in node.names
        )

    names: list[str] = []
    for alias in node.names:
        if alias.name == "*":
            continue
        bound = alias.asname or alias.name.split(".")[0]
        if declared_all is not None:
            if bound in declared_all:
                names.append(bound)
            continue
        if intra_package:
            names.append(bound)
    return names


def _module_scope(body: Sequence[ast.stmt]) -> Iterator[ast.stmt]:
    """The statements of *body* that bind names at module scope.

    A ``with`` block opens no scope: a name bound inside a top-level
    ``with workflow.unsafe.imports_passed_through():`` is as importable as one
    bound beside it, and modules imported into the Temporal sandbox re-export
    through exactly that block. ``if`` and ``try`` are not unwrapped: an
    ``if TYPE_CHECKING:`` binding does not exist at runtime, and a ``try``
    branch may not run.
    """
    for node in body:
        if isinstance(node, (ast.With, ast.AsyncWith)):
            yield from _module_scope(node.body)
        else:
            yield node


def _is_type_checking_guard(node: ast.stmt) -> bool:
    return isinstance(node, ast.If) and (
        (isinstance(node.test, ast.Name) and node.test.id == "TYPE_CHECKING")
        or (isinstance(node.test, ast.Attribute) and node.test.attr == "TYPE_CHECKING")
    )


def _getattr_served(tree: ast.Module) -> frozenset[str] | None:
    """Names in the allowlists a module ``__getattr__`` reads, or ``None`` without one.

    Only a module-level collection the getter reads counts, such as the
    ``_SERVICE_NAMES = frozenset({...})`` allowlist ``handler/__init__``
    keeps. String literals in the getter's own body do not: there they are as
    likely to reject a name (``raise AttributeError("x was removed")``) as to
    serve it, and telling the two apart means modelling the getter. A declared
    allowlist is checkable; a static scan cannot run the getter. The runtime
    backstop is a test that every ``__all__`` name of such a module resolves.
    """
    getter = _module_getattr(tree)
    if getter is None:
        return None
    read = {n.id for n in ast.walk(getter) if isinstance(n, ast.Name)}
    # A factory-built getter is handed its helpers by name
    # (``fallback=_lazy_export``); the allowlists they read are the getter's.
    for node in tree.body:
        if (
            isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            and node.name in read
        ):
            read |= {n.id for n in ast.walk(node) if isinstance(n, ast.Name)}
    served: set[str] = set()
    for node in tree.body:
        targets: Sequence[ast.expr]
        if isinstance(node, ast.Assign):
            targets = node.targets
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            targets = [node.target]
        else:
            continue
        if node.value is None or not any(
            isinstance(t, ast.Name) and t.id in read for t in targets
        ):
            continue
        served.update(
            n.value
            for n in ast.walk(node.value)
            if isinstance(n, ast.Constant) and isinstance(n.value, str)
        )
    return frozenset(served)


def _lazy_reexports(
    tree: ast.Module, declared_all: frozenset[str] | None, package: str
) -> list[str]:
    """Names a package serves lazily through PEP 562 ``__getattr__``.

    The shape is ``if TYPE_CHECKING: from .impl import name`` for type
    checkers, the name in an allowlist the module ``__getattr__`` reads (see
    :func:`_getattr_served`), and the name listed in ``__all__``. All three
    must hold: the ``TYPE_CHECKING`` import alone binds nothing at runtime, and
    a getter's allowlist is the only static evidence that it serves a name. A name
    that passes all three was declared as surface, so removing it is a removal
    like any other.
    """
    served = _getattr_served(tree)
    if declared_all is None or served is None:
        return []
    names: list[str] = []
    for guard in tree.body:
        if not _is_type_checking_guard(guard):
            continue
        for node in guard.body:
            if not isinstance(node, (ast.Import, ast.ImportFrom)):
                continue
            names.extend(
                name
                for name in _reexported_names(node, None, package)
                if name in declared_all and name in served
            )
    return names


def extract_module(
    tree: ast.Module, module: str, package: str = DEFAULT_PACKAGE
) -> list[Symbol]:
    """Every importable name bound at the top level of *tree*."""
    aliases = _alias_names(tree)
    declared_all = _declared_all(tree)
    symbols: list[Symbol] = []

    def add(
        qualname: str,
        kind: SymbolKind,
        *,
        deprecated: bool = False,
        sig=((), (), ()),
        deprecated_params: tuple[str, ...] = (),
        shape: CallShape | None = None,
        overloads: tuple[CallShape, ...] = (),
        origin: str = "",
    ) -> None:
        if qualname in _PLUMBING:
            return
        symbols.append(
            Symbol(
                module=module,
                qualname=qualname,
                kind=kind,
                deprecated=deprecated or qualname in aliases,
                params=sig[0],
                required_params=sig[1],
                param_kinds=sig[2],
                deprecated_params=deprecated_params,
                shape=shape,
                overloads=overloads,
                origin=origin,
            )
        )

    for node in _module_scope(tree.body):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            add(
                node.name,
                SymbolKind.FUNCTION,
                deprecated=any(
                    _is_deprecated_decorator(d) for d in node.decorator_list
                ),
                sig=_signature(node),
                deprecated_params=_deprecated_params(node),
            )
        elif isinstance(node, ast.ClassDef):
            cls_deprecated = any(
                _is_deprecated_decorator(d) for d in node.decorator_list
            )
            add(node.name, SymbolKind.CLASS, deprecated=cls_deprecated)
            # Every ``@overload`` stub of a method, by name, so the
            # implementation's symbol carries them: an override must match
            # each one (FND-6011).
            overloads: dict[str, list[CallShape]] = {}
            for child in node.body:
                if isinstance(
                    child, (ast.FunctionDef, ast.AsyncFunctionDef)
                ) and _is_overload(child):
                    overloads.setdefault(child.name, []).append(_call_shape(child))
            for child in node.body:
                if not isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    continue
                if child.name.startswith("_") and child.name != "__init__":
                    continue
                add(
                    f"{node.name}.{child.name}",
                    SymbolKind.METHOD,
                    deprecated=cls_deprecated
                    or any(_is_deprecated_decorator(d) for d in child.decorator_list),
                    sig=_signature(child),
                    deprecated_params=_deprecated_params(child),
                    shape=_call_shape(child),
                    overloads=(
                        ()
                        if _is_overload(child)
                        else tuple(overloads.get(child.name, ()))
                    ),
                    origin=f"{module}:{node.name}.{child.name}",
                )
        elif isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    add(target.id, SymbolKind.CONSTANT)
        elif isinstance(node, ast.AnnAssign):
            if isinstance(node.target, ast.Name):
                add(node.target.id, SymbolKind.CONSTANT)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            # A top-level import binds a name on this module, which is how every
            # package ``__init__`` publishes its surface. Removing the re-export
            # breaks ``from application_sdk.app import X`` even when X still
            # exists at its defining module.
            #
            # Only *deliberate* re-exports count. A leaf module's ``from decimal
            # import Decimal`` is an implementation detail that happens to bind a
            # name; treating it as surface would fail the gate every time an
            # unused stdlib import is tidied away. Deliberate means: listed in
            # ``__all__``, or re-exported from inside this package (relative
            # import, or an ``application_sdk.*`` absolute one).
            for bound in _reexported_names(node, declared_all, package):
                add(bound, SymbolKind.REEXPORT)

    bound = {s.qualname for s in symbols}
    for name in _lazy_reexports(tree, declared_all, package):
        if name not in bound:
            add(name, SymbolKind.REEXPORT)
            bound.add(name)
    # A name a package ``__init__`` serves through a ``_LAZY`` map is surface
    # like an eager re-export; record it so moving it behind ``__getattr__`` is
    # not a removal.
    for name in sorted(set(_lazy_names(tree)) - bound - aliases):
        add(name, SymbolKind.REEXPORT)
        bound.add(name)

    # A name served by the shim need not exist as a real binding; record the
    # remainder so the alias keeps the old name present in the snapshot.
    for name in sorted(aliases - bound):
        symbols.append(
            Symbol(
                module=module,
                qualname=name,
                kind=SymbolKind.ALIAS,
                deprecated=True,
            )
        )
    return symbols


def _undeclared_imports(
    tree: ast.Module, declared_all: frozenset[str] | None, package: str
) -> set[str]:
    """Intra-package imports bound at module scope but left out of ``__all__``.

    Empty for a module without ``__all__``: there every such import is
    surface (see :func:`_reexported_names`), so none is undeclared.
    """
    if declared_all is None:
        return set()
    return {
        name
        for node in _module_scope(tree.body)
        if isinstance(node, (ast.Import, ast.ImportFrom))
        for name in _reexported_names(node, None, package)
        if name not in declared_all
    }


def record_module(
    snapshot: Snapshot, tree: ast.Module, module: str, package: str = DEFAULT_PACKAGE
) -> None:
    """Add *module*'s symbols and its ``__all__`` facts to *snapshot*."""
    for symbol in extract_module(tree, module, package):
        snapshot.symbols[symbol.key] = symbol
    declared_all = _declared_all(tree)
    if declared_all is not None:
        if snapshot.declared_modules is None:
            snapshot.declared_modules = set()
        snapshot.declared_modules.add(module)
    snapshot.undeclared.update(
        f"{module}:{name}" for name in _undeclared_imports(tree, declared_all, package)
    )


def build_snapshot(root: Path, package: str = DEFAULT_PACKAGE) -> Snapshot:
    """Parse every module of *package* under *root* into a :class:`Snapshot`.

    Raises :class:`ValueError` on an unreadable or unparseable module — a
    surface gate that skips files it cannot read reports a removal for every
    symbol in them, or worse, silently passes.
    """
    package_root = root / package
    if not package_root.is_dir():
        raise ValueError(f"no package {package!r} under {root}")
    snapshot = Snapshot(package=package)
    sources: dict[str, tuple[str, str]] = {}
    class_bases: dict[str, list[tuple[str, str]]] = {}
    for file in iter_modules(package_root):
        try:
            text = file.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:  # pragma: no cover - IO edge
            raise ValueError(f"cannot read {file}: {exc}") from exc
        try:
            tree = ast.parse(text, filename=str(file))
        except SyntaxError as exc:
            raise ValueError(f"cannot parse {file}: {exc}") from exc
        module = module_path(file, package_root, package)
        record_module(snapshot, tree, module, package)
        is_init = file.name == "__init__.py"
        module_sources = reexport_sources(
            tree, f"{module}.__init__" if is_init else module, package
        )
        for bound, source in module_sources.items():
            sources[f"{module}:{bound}"] = source
        class_bases.update(_class_bases(tree, module, module_sources))
    _add_inherited_methods(snapshot, class_bases, sources)
    _resolve_reexports(snapshot, sources)
    return snapshot


def _class_bases(
    tree: ast.Module, module: str, module_sources: dict[str, tuple[str, str]]
) -> dict[str, list[tuple[str, str]]]:
    """``{"module:Class": [(base module, base name), ...]}`` for top-level classes.

    Only bases that name a class in this package resolve: one defined in the
    same module, or one imported from inside the package. A base the AST cannot
    place (``Exception``, ``pydantic.BaseModel``, ``mod.Cls``) is dropped, so
    it contributes no members.
    """
    local = {
        node.name for node in _module_scope(tree.body) if isinstance(node, ast.ClassDef)
    }
    result: dict[str, list[tuple[str, str]]] = {}
    for node in _module_scope(tree.body):
        if not isinstance(node, ast.ClassDef):
            continue
        bases: list[tuple[str, str]] = []
        for base in node.bases:
            if not isinstance(base, ast.Name):
                continue
            if base.id in local:
                bases.append((module, base.id))
            elif base.id in module_sources:
                bases.append(module_sources[base.id])
        result[f"{module}:{node.name}"] = bases
    return result


def _linearize(
    key: str,
    parents: dict[str, list[str]],
    memo: dict[str, list[str]],
    active: frozenset[str] = frozenset(),
) -> list[str]:
    """C3 linearization of *key* over the bases the AST could resolve.

    Falls back to a left-to-right depth-first order when C3 has no solution
    (a hierarchy Python itself would reject) or a cycle appears, so a bad
    hierarchy still yields an order rather than an exception.
    """
    if key in memo:
        return memo[key]
    if key in active:
        return [key]
    active = active | {key}
    seqs = [list(_linearize(p, parents, memo, active)) for p in parents.get(key, [])]
    seqs.append(list(parents.get(key, [])))
    order = [key]
    while any(seqs):
        for seq in seqs:
            if not seq:
                continue
            head = seq[0]
            if not any(head in other[1:] for other in seqs):
                break
        else:
            seen = set(order)
            for seq in seqs:
                for item in seq:
                    if item not in seen:
                        order.append(item)
                        seen.add(item)
            memo[key] = order
            return order
        order.append(head)
        seqs = [s[1:] if s and s[0] == head else s for s in seqs]
    memo[key] = order
    return order


def _add_inherited_methods(
    snapshot: Snapshot,
    class_bases: dict[str, list[tuple[str, str]]],
    sources: dict[str, tuple[str, str]],
) -> None:
    """Record on each class the public methods it inherits from a package base.

    Moving a method from several subclasses to a shared base (or mixin) keeps
    ``Cls.method`` working on every one of them, so it must not read as a
    removal. Each class gets a symbol for every method an ancestor defines and
    it does not, carrying the first definer's signature in MRO order.

    ``__init__`` is never inherited here. Which ``__init__`` runs depends on
    things the AST cannot see: a ``@dataclass`` or a library base earlier in
    the MRO generates its own, and that is what a caller gets. An ``__init__``
    dropped from a class body therefore stays a finding; restore it on the
    class to keep its signature on the surface.
    """

    def definition(ref: tuple[str, str]) -> str:
        key = f"{ref[0]}:{ref[1]}"
        seen: set[str] = set()
        while key not in class_bases and key in sources and key not in seen:
            seen.add(key)
            nxt = sources[key]
            key = f"{nxt[0]}:{nxt[1]}"
        return key

    parents = {
        cls: [k for k in (definition(b) for b in bases) if k in class_bases]
        for cls, bases in class_bases.items()
    }
    own: dict[str, dict[str, Symbol]] = {cls: {} for cls in class_bases}
    for symbol in snapshot.symbols.values():
        if symbol.kind != SymbolKind.METHOD:
            continue
        cls_name, _, member = symbol.qualname.partition(".")
        cls = f"{symbol.module}:{cls_name}"
        if cls in own:
            own[cls][member] = symbol
    memo: dict[str, list[str]] = {}
    for cls in sorted(class_bases):
        module, _, cls_name = cls.partition(":")
        present = set(own[cls])
        class_symbol = snapshot.symbols.get(cls)
        for ancestor in _linearize(cls, parents, memo)[1:]:
            for member, symbol in sorted(own[ancestor].items()):
                if member in present or member == "__init__":
                    continue
                present.add(member)
                inherited = replace(
                    symbol,
                    module=module,
                    qualname=f"{cls_name}.{member}",
                    deprecated=symbol.deprecated
                    or (class_symbol is not None and class_symbol.deprecated),
                )
                snapshot.symbols.setdefault(inherited.key, inherited)


def _resolve_reexports(snapshot: Snapshot, sources: dict[str, tuple[str, str]]) -> None:
    """Give each re-export the kind, signature and methods of what it names.

    A re-export recorded only as a name hides a class's methods: moving the
    class to another module and re-exporting it would drop them from the old
    module's surface, and narrowing a re-exported function's signature would go
    unseen. Following each re-export (through chains) to its definition makes
    the old path carry exactly what the definition carries, in both snapshots.
    A deprecated alias is followed the same way, to the replacement its
    ``_DEPRECATED_CONSTANTS`` entry names, and stays deprecated.
    """
    for key, (src_module, src_name) in sorted(sources.items()):
        symbol = snapshot.symbols.get(key)
        if symbol is None or symbol.kind not in (SymbolKind.REEXPORT, SymbolKind.ALIAS):
            continue
        target_module, target_name, seen = src_module, src_name, set()
        target = snapshot.symbols.get(f"{target_module}:{target_name}")
        while (
            target is not None
            and target.kind == SymbolKind.REEXPORT
            and target.key not in seen
        ):
            seen.add(target.key)
            nxt = sources.get(target.key)
            if nxt is None:
                break
            target_module, target_name = nxt
            target = snapshot.symbols.get(f"{target_module}:{target_name}")
        if target is None or target.kind in (SymbolKind.REEXPORT, SymbolKind.ALIAS):
            continue
        snapshot.symbols[key] = replace(
            target,
            module=symbol.module,
            qualname=symbol.qualname,
            deprecated=symbol.deprecated or target.deprecated,
        )
        if target.kind != SymbolKind.CLASS:
            continue
        prefix = f"{target_module}:{target_name}."
        for member_key, member in list(snapshot.symbols.items()):
            if member_key.startswith(prefix):
                qual = f"{symbol.qualname}.{member.qualname[len(target_name) + 1 :]}"
                moved = replace(
                    member,
                    module=symbol.module,
                    qualname=qual,
                    deprecated=symbol.deprecated or member.deprecated,
                )
                snapshot.symbols.setdefault(moved.key, moved)


# ---------------------------------------------------------------------------
# Comparison
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Finding:
    """One surface regression between two snapshots."""

    key: str
    kind: str
    """``removed`` | ``narrowed`` | ``undeclared`` | ``override`` | ``unlisted``."""
    blocking: bool
    detail: str

    def render(self) -> str:
        tier = "BLOCKING" if self.blocking else "advisory"
        return f"  [{tier}] {self.key} — {self.detail}"


def declares_break(commit_subject: str | None) -> bool:
    """True when *commit_subject* routes this change to a **major** bump.

    Reads the FIRST LINE only, and asks ``conventional_breaking`` — the same
    predicate ``release.py`` uses — rather than a lookalike regex.

    First line only because this repo squash-merges with the PR title as the
    commit subject and a blank body: the body never reaches the commit
    ``release.py`` parses. A ``BREAKING CHANGE:`` footer is spec-valid
    Conventional Commits and reads like a declaration, but it is discarded at
    merge, so honouring it here would relax the gate for a change that then
    ships in a non-major release — the exact outcome this gate exists to stop.
    """
    if not commit_subject:
        return False
    return declares_breaking_change(squashed_subject(commit_subject))


def _narrowing(base: Symbol, head: Symbol) -> str | None:
    """Describe how *head* narrows *base*, or ``None`` if it does not.

    Narrowing is any change an existing correct call site can trip over:

    * a parameter disappears or is renamed — unless *base* deprecated it
      (:attr:`Symbol.deprecated_params`): that deletion is the one the
      deprecation bought, exactly as for a ``@deprecated`` def;
    * one stops accepting a call style it used to accept — making it
      positional-only breaks ``f(x=1)``, keyword-only breaks ``f(1)``. Both
      are ordinary API-hardening refactors, and both break every caller using
      the style that was taken away;
    * one that had a default stops having one.

    Adding an optional parameter, or *loosening* a kind, is not narrowing.
    """
    if base.kind != head.kind or head.kind not in (
        SymbolKind.FUNCTION,
        SymbolKind.METHOD,
    ):
        return None
    dropped = [
        p
        for p in base.params
        if p not in head.params and p not in base.deprecated_params
    ]
    if dropped:
        return f"parameter(s) {', '.join(dropped)} removed from {base.qualname}()"

    # Not strict: a snapshot recorded before param_kinds existed has none, and
    # an empty param_kinds skips this check instead of failing it.
    head_kinds = dict(zip(head.params, head.param_kinds, strict=False))
    tightened = []
    for name, base_kind in zip(base.params, base.param_kinds, strict=False):
        head_kind = head_kinds.get(name)
        if head_kind is None or head_kind == base_kind:
            continue
        lost = _ACCEPTS.get(base_kind, frozenset()) - _ACCEPTS.get(
            head_kind, frozenset()
        )
        if lost:
            tightened.append(
                f"{name} ({base_kind} → {head_kind}, no longer callable by "
                f"{'/'.join(sorted(lost))})"
            )
    if tightened:
        return f"parameter(s) hardened on {base.qualname}(): {', '.join(tightened)}"

    newly_required = [
        p
        for p in head.required_params
        if p in base.params and p not in base.required_params
    ]
    if newly_required:
        return (
            f"parameter(s) {', '.join(newly_required)} lost their default on "
            f"{base.qualname}()"
        )
    return None


def _union_members(text: str) -> frozenset[str]:
    """The members of an annotation read as a union: ``X | None`` → ``{X, None}``.

    ``Optional[X]`` and ``Union[X, Y]`` flatten the same way, so the two
    spellings of one type compare equal. Anything else is one member.
    """
    try:
        root = ast.parse(text, mode="eval").body
    except SyntaxError:
        return frozenset({text})
    members: set[str] = set()

    def walk(node: ast.expr) -> None:
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr):
            walk(node.left)
            walk(node.right)
            return
        if isinstance(node, ast.Subscript):
            name = _decorator_name(node.value)
            if name == "Optional":
                walk(node.slice)
                members.add("None")
                return
            if name == "Union":
                elts = (
                    node.slice.elts
                    if isinstance(node.slice, ast.Tuple)
                    else [node.slice]
                )
                for elt in elts:
                    walk(elt)
                return
        members.add(ast.unparse(node))

    walk(root)
    return frozenset(members)


def _describe_param(param: ParamShape) -> str:
    """``follow_redirects: bool = False (keyword-only)``."""
    text = param.name
    if param.annotation is not None:
        text += f": {param.annotation}"
    if param.default is not None:
        text += f" = {param.default}"
    return f"{text} ({param.kind})"


_POSITIONAL = (POSITIONAL_ONLY, POSITIONAL_OR_KEYWORD)


def _shape_changes(
    base: CallShape, head: CallShape
) -> list[tuple[str, tuple[str, ...]]]:
    """Every change from *base* to *head* that an identical override trips over.

    Each change comes with the words a migration note for it must contain
    (:func:`_undocumented`): the parameter it is about, or for a change with
    no parameter the new return type, ``async`` or the new binding. A note
    that names only the method tells an app nothing it can act on.

    A subclass that copied *base*'s ``def`` exactly is the reference point.
    Each item below makes that copy incompatible with *head*, so pyright's
    ``reportIncompatibleMethodOverride`` fails the app, or the override
    silently diverges from what callers of the base now expect:

    * a parameter is added, of any kind and with or without a default — the
      override does not accept it (the FND-6011 case: ``follow_redirects``);
    * a parameter is removed or renamed;
    * a parameter changes kind, or the positional parameters change order;
    * a default appears, disappears or changes value;
    * a parameter's type widens (the override still accepts only the old type);
    * the return type narrows (the override may still return the old type);
    * the method changes between sync and async, or instance/static/class/property.

    Types are compared only where the AST can prove the direction: as union
    members, ``str`` → ``str | None`` widens and ``X | None`` → ``X`` narrows.
    Any other rewrite (``Any`` → ``object``, a concrete type → a ``TypeVar``)
    is not reported: telling compatible from incompatible there needs a type
    checker, and guessing would flag every such annotation clean-up (v3.58.1
    and v3.61.0 each carried several). Narrowing a parameter
    type or widening a return type is compatible with the old override and is
    not reported either, nor is a change where one side is unannotated.
    """
    changes: list[tuple[str, tuple[str, ...]]] = []

    def add(text: str, *needs: str) -> None:
        changes.append((text, needs))

    def plain(name: str) -> str:
        return name.lstrip("*")

    if base.is_async != head.is_async:
        add(f"became {'async' if head.is_async else 'sync'}", "async")
    if base.binding != head.binding:
        add(f"changed from a {base.binding} to a {head.binding} method", head.binding)
    base_params = {p.name: p for p in base.params}
    head_params = {p.name: p for p in head.params}
    for p in head.params:
        if p.name not in base_params:
            add(f"new parameter {_describe_param(p)}", plain(p.name))
    for p in base.params:
        if p.name not in head_params:
            add(f"parameter {p.name} removed", plain(p.name))
    for old in base.params:
        new = head_params.get(old.name)
        if new is None:
            continue
        name = plain(old.name)
        if new.kind != old.kind:
            add(f"parameter {old.name} changed kind: {old.kind} → {new.kind}", name)
        if new.default != old.default:
            if old.default is None:
                add(f"parameter {old.name} gained a default ({new.default})", name)
            elif new.default is None:
                add(f"parameter {old.name} lost its default ({old.default})", name)
            else:
                add(
                    f"parameter {old.name} default changed: {old.default} → {new.default}",
                    name,
                )
        if (
            old.annotation is not None
            and new.annotation is not None
            and _union_members(old.annotation) < _union_members(new.annotation)
        ):
            add(
                f"parameter {old.name} type widened: {old.annotation} → {new.annotation}",
                name,
            )
    old_order = [
        p.name
        for p in base.params
        if p.kind in _POSITIONAL
        and p.name in head_params
        and head_params[p.name].kind in _POSITIONAL
    ]
    new_order = [
        p.name
        for p in head.params
        if p.kind in _POSITIONAL
        and p.name in base_params
        and base_params[p.name].kind in _POSITIONAL
    ]
    if old_order != new_order:
        moved = [a for a, b in zip(old_order, new_order, strict=True) if a != b]
        add(
            f"positional parameters reordered: ({', '.join(old_order)}) → "
            f"({', '.join(new_order)})",
            *moved,
        )
    if (
        base.returns is not None
        and head.returns is not None
        and _union_members(head.returns) < _union_members(base.returns)
    ):
        add(f"return type narrowed: {base.returns} → {head.returns}", head.returns)
    return changes


def override_changes(base: Symbol, head: Symbol) -> list[tuple[str, tuple[str, ...]]]:
    """How *head* breaks an override written against *base*, one line per change.

    Each line comes with the words its migration note must contain (see
    :func:`_shape_changes`). The implementation and every ``@overload`` are
    compared; with overloads present each line says which of them it applies
    to, so #5379's change reads as one line naming the implementation and
    both overloads.

    Raises :class:`ValueError` when either method symbol has no shape: a
    snapshot written before this check (FND-6011) carries none, and reading
    that as "no change" would pass the #5379 break (F-47d0a4). The base is
    checked first, whatever *head* now is (F-a6fecb).

    A *head* that is no longer a method (the name now binds a constant, a
    class, ...) is itself a break: no override of it can still be one. The
    caller-side check does not see it (it compares only like kinds), so it
    is reported here.
    """

    def stale(symbol: Symbol) -> ValueError:
        return ValueError(
            f"{symbol.key} has no signature shape in the snapshot; it was written "
            "before the override check (FND-6011). Rebuild both snapshots "
            "with this script, or drop --override-config"
        )

    if base.shape is None:
        raise stale(base)
    if head.kind != SymbolKind.METHOD:
        return [(f"is no longer a method (now a {head.kind})", (str(head.kind),))]
    if head.shape is None:
        raise stale(head)
    where: dict[str, list[str]] = {}
    needs: dict[str, tuple[str, ...]] = {}

    def record(found: list[tuple[str, tuple[str, ...]]], label: str) -> None:
        for change, words in found:
            where.setdefault(change, []).append(label)
            needs[change] = words

    record(_shape_changes(base.shape, head.shape), "implementation")
    lines: list[tuple[str, tuple[str, ...]]] = []
    if len(base.overloads) != len(head.overloads):
        lines.append(
            (
                f"number of @overload signatures changed: {len(base.overloads)} → "
                f"{len(head.overloads)}",
                ("overload",),
            )
        )
    else:
        for index, (old, new) in enumerate(
            zip(base.overloads, head.overloads, strict=True), 1
        ):
            record(_shape_changes(old, new), f"@overload {index}")
    if not base.overloads and not head.overloads:
        return [*lines, *((c, needs[c]) for c in where)]
    return [
        *lines,
        *((f"{c} [{', '.join(w)}]", needs[c]) for c, w in where.items()),
    ]


#: A Markdown heading that opens the PR body's migration notes: ``## Migration``,
#: ``### Migration for overriding apps`` and the like.
_MIGRATION_HEADING = re.compile(r"^(#{1,6})\s+migration\b", re.IGNORECASE)
_ANY_HEADING = re.compile(r"^(#{1,6})\s")


def migration_notes(commit_text: str | None) -> str:
    """The text under every ``Migration`` heading in the PR body of *commit_text*.

    *commit_text* is what the workflow writes: the PR title, a blank line, then
    the body. The title is skipped. A section runs to the next heading of the
    same or a higher level.
    """
    if not commit_text:
        return ""
    collected: list[str] = []
    level: int | None = None
    for line in commit_text.splitlines()[1:]:
        heading = _ANY_HEADING.match(line)
        if heading and (level is None or len(heading.group(1)) <= level):
            opened = _MIGRATION_HEADING.match(line)
            level = len(opened.group(1)) if opened else None
            continue
        if level is not None:
            collected.append(line)
    return "\n".join(collected)


def _mentions(text: str, name: str) -> bool:
    """True when *text* contains *name* not as part of a longer identifier."""
    return re.search(rf"(?<![\w]){re.escape(name)}(?![\w])", text) is not None


def _undocumented(
    notes: str, qualnames: Sequence[str], needs: Iterable[str]
) -> list[str]:
    """What the migration notes still have to name for one override break.

    The notes must name the method **with its class** (``BaseClient.close``,
    not ``close``: ``BaseSQLClient.close`` is a different method, and a note
    for one must not waive the other), plus each word in *needs*, so they say
    what an overriding app changes and not only that something changed. For
    an inherited method any of the classes it reaches will do.
    """
    missing: list[str] = []
    if not any(_mentions(notes, q) for q in qualnames):
        missing.append(qualnames[0])
    missing.extend(w for w in dict.fromkeys(needs) if not _mentions(notes, w))
    return missing


def _owner_key(symbol: Symbol) -> str:
    """``module:Name`` for the top-level name *symbol* hangs off (itself if top-level)."""
    return f"{symbol.module}:{symbol.qualname.split('.')[0]}"


def _newly_undeclared(base_symbol: Symbol, base: Snapshot, head: Snapshot) -> bool:
    """True when HEAD's new ``__all__`` leaves out a name the module still binds.

    Only for a module that had **no** ``__all__`` at the base, where the name
    was surface solely because the gate counts every intra-package import of
    such a module. Declaring ``__all__`` there is how a module says what it
    offers; the name still imports, so nothing breaks, and it stops being
    surface from the next release on. A module that already declared
    ``__all__`` gets no such pass: narrowing a declared ``__all__`` is a
    removal like any other, or the two-step "unlist, then delete" would skip
    the deprecation cycle.
    """
    if base.declared_modules is None or head.declared_modules is None:
        return False  # no record of which base modules declared __all__: stay strict
    return (
        base_symbol.module not in base.declared_modules
        and base_symbol.module in head.declared_modules
        and _owner_key(base_symbol) in head.undeclared
    )


def compare(
    base: Snapshot,
    head: Snapshot,
    *,
    commit_subject: str | None = None,
    override_classes: Iterable[str] = (),
    migration_required: bool = True,
) -> list[Finding]:
    """Findings for every name *head* removed or narrowed relative to *base*.

    A removal is excused when the base already marked the name deprecated —
    that is the whole policy: what you deprecated, you may later delete.
    Everything else is a finding, blocking unless the leaf name is private, or
    unless a newly declared ``__all__`` left out a name the module still binds
    (advisory: it still imports).

    For a public method of a class in *override_classes* (``module:Class``),
    any change that breaks an override (:func:`override_changes`) is an
    ``override`` finding as well. It is blocking unless the break is declared
    **and** the PR body's migration notes (:func:`migration_notes`) name the
    method. *migration_required* is ``False`` in the merge queue, where the
    body is gone and the PR run already checked the notes.
    """
    break_declared = declares_break(commit_subject)
    covered = frozenset(override_classes)
    notes = migration_notes(commit_subject)
    override_groups: dict[tuple[str, tuple[str, ...]], list[str]] = {}
    override_needs: dict[tuple[str, tuple[str, ...]], tuple[str, ...]] = {}
    findings: list[Finding] = []
    for key, base_symbol in sorted(base.symbols.items()):
        head_symbol = head.symbols.get(key)
        if head_symbol is None:
            if base_symbol.deprecated:
                continue  # shipped deprecated in the base release — deletion is earned
            if _newly_undeclared(base_symbol, base, head):
                findings.append(
                    Finding(
                        key=key,
                        kind="undeclared",
                        blocking=False,
                        detail=(
                            "still importable at HEAD, but the module's new "
                            "__all__ leaves it out; it is not surface from the "
                            "next release on"
                        ),
                    )
                )
                continue
            blocking = not base_symbol.is_private_name and not break_declared
            findings.append(
                Finding(
                    key=key,
                    kind="removed",
                    blocking=blocking,
                    detail=(
                        f"{base_symbol.kind} was importable at the base ref and is "
                        "gone at HEAD, with no deprecated alias left behind"
                    ),
                )
            )
            continue
        if base_symbol.deprecated:
            continue
        narrowed = _narrowing(base_symbol, head_symbol)
        if narrowed:
            findings.append(
                Finding(
                    key=key,
                    kind="narrowed",
                    blocking=not base_symbol.is_private_name and not break_declared,
                    detail=narrowed,
                )
            )
        member = base_symbol.qualname.partition(".")[2]
        if (
            base_symbol.kind == SymbolKind.METHOD
            and _owner_key(base_symbol) in covered
            and member != "__init__"
            and not base_symbol.is_private_name
        ):
            changes = override_changes(base_symbol, head_symbol)
            if changes:
                texts = tuple(c for c, _ in changes)
                group_key = (base_symbol.origin or key, texts)
                override_groups.setdefault(group_key, []).append(key)
                override_needs[group_key] = tuple(
                    w for _, words in changes for w in words
                )

    # A change to an inherited method shows up on every covered subclass that
    # inherits it. Report it once, naming the classes it reaches.
    for (origin, changes), group in sorted(
        override_groups.items(), key=lambda item: item[1][0]
    ):
        missing = (
            _undocumented(
                notes,
                [k.partition(":")[2] for k in group],
                override_needs[(origin, changes)],
            )
            if migration_required
            else []
        )
        documented = not missing
        detail = "; ".join(changes)
        if len(group) > 1:
            also = ", ".join(k.partition(":")[2] for k in group[1:])
            detail += f" (also inherited by {also})"
        if break_declared and not documented:
            detail += (
                " — the break is declared, but the PR body's Migration section "
                f"does not name {', '.join(missing)}"
            )
        findings.append(
            Finding(
                key=group[0],
                kind="override",
                blocking=not (break_declared and documented),
                detail=detail,
            )
        )
    return findings


#: The classes whose methods the override check covers (FND-6011), relative
#: to the repo root.
OVERRIDE_CONFIG_PATH = Path(".github/scripts/override_surface.json")
DEFAULT_OVERRIDE_CONFIG = Path(__file__).resolve().parent / OVERRIDE_CONFIG_PATH.name


def load_override_classes(path: Path) -> dict[str, str]:
    """``{"module:Class": evidence}`` from the override config at *path*.

    Raises :class:`ValueError` on a malformed file: a config the gate cannot
    read must stop it, not shrink what it covers to nothing.
    """
    return parse_override_classes(path.read_text(encoding="utf-8"), str(path))


def parse_override_classes(text: str, path: str) -> dict[str, str]:
    """:func:`load_override_classes` for config text already read (*path* names it)."""
    try:
        raw: object = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"{path}: not JSON: {exc}") from exc
    classes: object = (
        cast("dict[str, object]", raw).get("classes") if isinstance(raw, dict) else None
    )
    if not isinstance(classes, dict) or not classes:
        raise ValueError(f"{path}: expected a non-empty 'classes' object")
    typed = cast("dict[object, object]", classes)
    result: dict[str, str] = {}
    for name, evidence in typed.items():
        if not isinstance(name, str):
            raise ValueError(f"{path}: class key {name!r} is not a string")
        module, sep, cls = name.partition(":")
        if not (module and sep and cls and "." not in cls):
            raise ValueError(f"{path}: {name!r} is not 'module:Class'")
        if not isinstance(evidence, str) or not evidence.strip():
            raise ValueError(f"{path}: {name!r} needs a non-empty evidence string")
        result[name] = evidence
    return result


def verify_override_classes(classes: Iterable[str], head: Snapshot) -> None:
    """Raise :class:`ValueError` for a listed class that HEAD does not define.

    A renamed or moved class would otherwise drop out of the check silently.
    """
    missing = sorted(
        name
        for name in classes
        if (symbol := head.symbols.get(name)) is None or symbol.kind != SymbolKind.CLASS
    )
    if missing:
        raise ValueError(
            "override_surface.json lists classes that are not classes at HEAD: "
            + ", ".join(missing)
            + " — update the file to the class's new path"
        )


# ---------------------------------------------------------------------------
# Reporting
# ---------------------------------------------------------------------------


def render_report(
    findings: Iterable[Finding], *, base_label: str, head_label: str
) -> str:
    """A human report for the job log and the step summary."""
    findings = list(findings)
    overrides = [f for f in findings if f.kind in ("override", "unlisted")]
    findings = [f for f in findings if f.kind not in ("override", "unlisted")]
    blocking = [f for f in findings if f.blocking]
    undeclared = [f for f in findings if not f.blocking and f.kind == "undeclared"]
    advisory = [f for f in findings if not f.blocking and f.kind != "undeclared"]
    lines = [f"## Importable-surface check: {base_label} → {head_label}", ""]
    if not findings and not overrides:
        lines.append(
            "No names were removed or narrowed, and no overridable method changed "
            "signature. :white_check_mark:"
        )
        return "\n".join(lines) + "\n"
    if overrides:
        lines += _render_overrides(overrides)
        if not findings:
            return "\n".join(lines) + "\n"
        lines.append("")
    if blocking:
        lines.append(f"### {len(blocking)} blocking removal(s)")
        lines.append("")
        lines.extend(f.render() for f in blocking)
        lines += [
            "",
            "Each of these was importable in the last release and is gone now.",
            "Two supported ways forward, per `docs/standards/symbols.md`:",
            "",
            "1. Keep the name as a deprecated alias (`@deprecated` on a def or",
            "   class, a `_DEPRECATED_CONSTANTS` entry for a module constant),",
            "   naming a replacement and a removal version. The name stays",
            "   importable, `gen-deprecations` records it, and B001 nudges the",
            "   fleet off it with no per-app work.",
            "2. If the break is deliberate and cannot be aliased, declare it in",
            "   the commit subject (`feat!:` / `BREAKING CHANGE:`) so the release",
            "   automation cuts a major rather than a patch.",
        ]
    if advisory:
        lines += ["", f"### {len(advisory)} advisory removal(s) — private names"]
        lines.append("")
        lines.extend(f.render() for f in advisory)
        lines += [
            "",
            "These are underscore-prefixed and are not a supported surface, so",
            "they do not fail the gate. They are listed because the fleet has",
            "imported SDK privates from its test suites before (FND-2388);",
            "conformance rule B008 is the consumer-side fix.",
        ]
    if undeclared:
        lines += [
            "",
            f"### {len(undeclared)} advisory removal(s) — left out of a new `__all__`",
        ]
        lines.append("")
        lines.extend(f.render() for f in undeclared)
        lines += [
            "",
            "These modules declared `__all__` for the first time and left these",
            "imports out. Each still imports, so nothing breaks; from the next",
            "release on they are not surface (`docs/standards/symbols.md`).",
        ]
    return "\n".join(lines) + "\n"


def _render_overrides(findings: list[Finding]) -> list[str]:
    """The report sections for override-breaking signature changes and for
    classes dropped from the override list."""
    unlisted = [f for f in findings if f.kind == "unlisted"]
    overrides = [f for f in findings if f.kind == "override"]
    lines = _render_unlisted(unlisted) if unlisted else []
    if unlisted and overrides:
        lines.append("")
    if overrides:
        lines += _render_override_breaks(overrides)
    return lines


def _render_unlisted(unlisted: list[Finding]) -> list[str]:
    """The report section for classes HEAD dropped from the override list."""
    blocking = [f for f in unlisted if f.blocking]
    title = (
        f"### {len(blocking)} blocking override-list removal(s)"
        if blocking
        else f"### {len(unlisted)} declared override-list removal(s)"
    )
    lines = [title, ""]
    lines.extend(f.render() for f in unlisted)
    lines += [
        "",
        "The override check reads its class list from the PR's base revision,",
        "so dropping an entry here does not stop this PR's overrides being",
        "checked. Dropping it at all needs a declared break in the PR title",
        "(`feat!:` / `fix!:`): apps that subclass the class lose the guard from",
        "the next PR on (`docs/standards/symbols.md`).",
    ]
    return lines


def _render_override_breaks(overrides: list[Finding]) -> list[str]:
    """The report section for override-breaking signature changes."""
    open_ = [f for f in overrides if f.blocking]
    title = (
        f"### {len(open_)} blocking override break(s)"
        if open_
        else f"### {len(overrides)} declared override break(s)"
    )
    lines = [title, ""]
    lines.extend(f.render() for f in overrides)
    lines += [
        "",
        "Connector apps subclass these classes and override these methods",
        "(`.github/scripts/override_surface.json`). An app whose override copied",
        "the last release's signature fails pyright",
        "(`reportIncompatibleMethodOverride`) on its next SDK bump, or diverges",
        "at runtime under `# type: ignore[override]`. Adding an optional",
        "keyword-only parameter counts: it breaks no caller, but every override.",
        "",
        "Ways forward, per `docs/standards/symbols.md`:",
        "",
        "1. Leave the signature alone: add a new method, or a setting on the",
        "   class, instead of a parameter.",
        "2. If the break is deliberate, declare it in the PR title (`feat!:` /",
        "   `fix!:`), which cuts a major and puts a **BREAKING:** line in the",
        "   generated CHANGELOG, AND add a `## Migration` section to the PR body",
        "   that names each method above with its class (`BaseClient.close`, not",
        "   `close`) and what changed (the parameter, or the new return type)",
        "   and says how an overriding app updates its signature.",
    ]
    return lines


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _cmd_snapshot(args: argparse.Namespace) -> int:
    snapshot = build_snapshot(Path(args.root), args.package)
    text = snapshot.to_json()
    if args.output:
        Path(args.output).write_text(text + "\n", encoding="utf-8")
    else:
        sys.stdout.write(text + "\n")
    print(
        f"snapshot: {len(snapshot.symbols)} symbols across {args.package}",
        file=sys.stderr,
    )
    return 0


def _git(repo: Path, *args: str) -> str:
    """Run git in *repo* and return stdout, raising ValueError on failure."""
    result = subprocess.run(
        ["git", *args], cwd=repo, capture_output=True, text=True, check=False
    )
    if result.returncode != 0:
        raise ValueError(
            f"git {' '.join(args)} failed ({result.returncode}): {result.stderr.strip()}"
        )
    return result.stdout


def latest_release_tag(repo: Path) -> str:
    """The newest stable ``vX.Y.Z`` tag — the surface consumers actually pinned.

    Pre-release tags (anything with a ``-`` suffix: ``v3.36.0-rc1``) are skipped:
    an rc is not what a connector's lockfile resolves to, so diffing against one
    would excuse a removal no released version ever carried.

    Raises :class:`ValueError` when no tag is reachable. That is deliberate: a
    shallow checkout with no tags would otherwise make every comparison trivially
    clean, which is the fail-open shape this gate exists to avoid. The workflow
    checks out with ``fetch-depth: 0``.
    """
    out = _git(repo, "tag", "--list", "v*", "--sort=-v:refname")
    for line in out.splitlines():
        tag = line.strip()
        if tag and "-" not in tag.removeprefix("v"):
            return tag
    raise ValueError(
        "no stable v*.*.* tag is reachable — check out with fetch-depth: 0 so the "
        "released surface can be compared against"
    )


def _resolve_commit_subject(args: argparse.Namespace) -> str | None:
    """The commit text to read a declared break from, inline or from a file.

    The file form exists for CI: a PR title and body are attacker-supplied on a
    fork PR, so the workflow writes them to a file and passes the path rather
    than interpolating either into a shell command line.
    """
    if getattr(args, "commit_subject_file", None):
        return Path(args.commit_subject_file).read_text(encoding="utf-8")
    return args.commit_subject


def snapshot_at_ref(repo: Path, ref: str, package: str = DEFAULT_PACKAGE) -> Snapshot:
    """The surface of *package* as committed at *ref*, read without a checkout.

    Raises :class:`ValueError` when git cannot produce the tree (unknown ref,
    package absent at that ref) or a module in it does not parse.
    """
    with tempfile.TemporaryDirectory(prefix="surface-base-") as tmp:
        base_root = Path(tmp)
        # --output to a file rather than piping: the archive is binary, and a
        # text-mode pipe would mangle any non-UTF-8 byte in the tree.
        bundle = base_root / "base.tar"
        _git(repo, "archive", "--format=tar", f"--output={bundle}", ref, package)
        with tarfile.open(bundle) as tar:
            tar.extractall(base_root, filter="data")
        bundle.unlink()
        return build_snapshot(base_root, package)


def _repo_git(repo: Path) -> Runner:
    """A ``_baseline_gate`` git runner bound to *repo* rather than this checkout."""

    def run(cmd: Sequence[str]) -> subprocess.CompletedProcess[str]:
        try:
            return subprocess.run(
                ["git", *cmd],
                cwd=repo,
                capture_output=True,
                text=True,
                timeout=GIT_TIMEOUT_S,
                check=False,
            )
        except subprocess.TimeoutExpired:
            return subprocess.CompletedProcess(["git", *cmd], 124, "", "timed out")

    return run


def base_override_classes(repo: Path, base_sha: str) -> dict[str, str]:
    """The override config as committed at *base_sha* (the PR's base revision).

    FND-6154: the class list is the gate's input, so it is read from the base,
    not from the tree under review. A PR that edits the list to fit its own
    change would otherwise grade itself, the reason FND-5740 moved the ANN401,
    complexity and pyright baselines to the base SHA. Fails closed: a base the
    gate cannot read, or one with no config, raises :class:`ValueError` (exit 2).
    """
    rel = OVERRIDE_CONFIG_PATH.as_posix()
    try:
        classes = read_base_baseline(
            base_sha,
            rel,
            lambda text: parse_override_classes(text, f"{rel} at {base_sha}"),
            _repo_git(repo),
        )
    except BaseRevisionError as exc:
        raise ValueError(str(exc)) from exc
    if classes is None:
        raise ValueError(
            f"the base revision {base_sha} has no {rel}: the override check cannot "
            "tell what it covers"
        )
    return classes


def unlisted_override_classes(
    base_classes: Iterable[str], head_classes: Iterable[str], commit_text: str | None
) -> list[Finding]:
    """A finding for each class the base lists and HEAD's config dropped.

    Blocking unless the PR title declares a break. Dropping an entry does not
    take the class out of the check either way: :func:`_compare_with_overrides`
    still covers every base class that is a class at HEAD.
    """
    declared = declares_break(commit_text)
    return [
        Finding(
            key=name,
            kind="unlisted",
            blocking=not declared,
            detail=(
                f"listed in {OVERRIDE_CONFIG_PATH.name} at the base revision and "
                "dropped at HEAD"
            ),
        )
        for name in sorted(set(base_classes) - set(head_classes))
    ]


def _compare_with_overrides(
    base: Snapshot, head: Snapshot, args: argparse.Namespace, commit_text: str | None
) -> list[Finding]:
    """:func:`compare` with the override config and the event's migration rule.

    ``check`` reads the config from the repo it checks. Given
    ``--override-base-sha`` (CI always passes it) the base revision's list is
    authoritative: the check covers the base's classes plus any HEAD adds, a
    class HEAD's list dropped is a finding, and a missing config at either end
    stops the gate (exit 2). Without it, on a local run, a tree with no config
    (a test fixture) has no override check; the SDK repo's own copy is guarded
    by ``test_the_shipped_config_names_classes_that_exist_at_head``.
    ``compare`` uses a config only when given one.
    """
    path = args.override_config
    repo = getattr(args, "repo", None)
    base_sha: str | None = getattr(args, "override_base_sha", None)
    if repo is not None and base_sha is None and path is None:
        if args.event_name in ("pull_request", "merge_group"):
            raise ValueError(
                f"--event-name {args.event_name} needs --override-base-sha: in CI "
                f"the override list is read from the base revision, never from "
                f"the PR's own {OVERRIDE_CONFIG_PATH}"
            )
    if path is None and repo is not None:
        in_repo = Path(repo) / OVERRIDE_CONFIG_PATH
        if in_repo.is_file():
            path = in_repo
        elif base_sha is not None:
            raise ValueError(
                f"{OVERRIDE_CONFIG_PATH} is missing at HEAD: to stop covering a "
                "class, drop its entry, not the file"
            )
    classes: dict[str, str] = {}
    if path is not None:
        classes = load_override_classes(Path(path))
        verify_override_classes(classes, head)
    unlisted: list[Finding] = []
    if base_sha is not None and repo is not None:
        base_classes = base_override_classes(Path(repo), base_sha)
        unlisted = unlisted_override_classes(base_classes, classes, commit_text)
        for name in base_classes:
            symbol = head.symbols.get(name)
            # A base class that is gone at HEAD is a removal the surface check
            # already reports; there is nothing left to check overrides of.
            if symbol is not None and symbol.kind == SymbolKind.CLASS:
                classes.setdefault(name, base_classes[name])
    return unlisted + compare(
        base,
        head,
        commit_subject=commit_text,
        override_classes=classes,
        migration_required=args.event_name != "merge_group",
    )


def _cmd_check(args: argparse.Namespace) -> int:
    repo = Path(args.repo).resolve()
    base_ref = args.base_ref or latest_release_tag(repo)
    base = snapshot_at_ref(repo, base_ref, args.package)
    head = build_snapshot(repo, args.package)
    findings = _compare_with_overrides(base, head, args, _resolve_commit_subject(args))
    report = render_report(findings, base_label=base_ref, head_label=args.head_label)
    sys.stdout.write(report)
    if args.summary_file:
        Path(args.summary_file).write_text(report, encoding="utf-8")
    return 1 if any(f.blocking for f in findings) else 0


def _cmd_compare(args: argparse.Namespace) -> int:
    base = Snapshot.from_json(Path(args.base).read_text(encoding="utf-8"))
    head = Snapshot.from_json(Path(args.head).read_text(encoding="utf-8"))
    findings = _compare_with_overrides(base, head, args, args.commit_subject)
    report = render_report(
        findings, base_label=args.base_label, head_label=args.head_label
    )
    sys.stdout.write(report)
    if args.summary_file:
        Path(args.summary_file).write_text(report, encoding="utf-8")
    return 1 if any(f.blocking for f in findings) else 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)

    snap = sub.add_parser(
        "snapshot", help="Write the importable surface of a tree as JSON."
    )
    snap.add_argument("--root", required=True, help="Repo root containing the package.")
    snap.add_argument("--package", default=DEFAULT_PACKAGE)
    snap.add_argument("-o", "--output", help="Write here instead of stdout.")
    snap.set_defaults(func=_cmd_snapshot)

    cmp_ = sub.add_parser("compare", help="Compare two snapshots and report removals.")
    cmp_.add_argument(
        "--base", required=True, help="Snapshot JSON for the released ref."
    )
    cmp_.add_argument(
        "--head", required=True, help="Snapshot JSON for the proposed tree."
    )
    cmp_.add_argument("--base-label", default="base")
    cmp_.add_argument("--head-label", default="HEAD")
    cmp_.add_argument(
        "--commit-subject",
        default=None,
        help="PR title or commit message; a declared break relaxes blocking findings.",
    )
    cmp_.add_argument(
        "--summary-file", help="Also write the report here (job summary)."
    )
    cmp_.set_defaults(func=_cmd_compare)

    chk = sub.add_parser(
        "check",
        help="Compare the working tree against the last release tag (the CI entry point).",
    )
    chk.add_argument("--repo", default=".", help="Repo root (default: cwd).")
    chk.add_argument("--package", default=DEFAULT_PACKAGE)
    chk.add_argument(
        "--base-ref",
        default=None,
        help="Ref to compare against (default: the newest stable v* tag).",
    )
    chk.add_argument("--head-label", default="HEAD")
    chk.add_argument(
        "--commit-subject",
        default=None,
        help="PR title + body; a declared break relaxes blocking findings.",
    )
    chk.add_argument(
        "--commit-subject-file",
        default=None,
        help="Read the commit text from this file instead (CI passes it this way).",
    )
    chk.add_argument("--summary-file", help="Also write the report here (job summary).")
    chk.add_argument(
        "--override-base-sha",
        default=None,
        help=(
            "The PR's base revision. The override class list is read from it, "
            "not from the tree under review (FND-6154). Required with "
            "--event-name pull_request or merge_group unless --override-config "
            "is given."
        ),
    )
    chk.set_defaults(func=_cmd_check)

    for command in (cmp_, chk):
        command.add_argument(
            "--override-config",
            default=None,
            help=(
                "JSON listing the classes whose overridable methods are checked "
                f"(check: default <repo>/{OVERRIDE_CONFIG_PATH}; compare: none)."
            ),
        )
        command.add_argument(
            "--event-name",
            choices=("pull_request", "merge_group", "local"),
            default="local",
            help=(
                "The triggering event. In merge_group the PR body is gone, so a "
                "declared override break needs no Migration section there."
            ),
        )

    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except (
        ValueError,
        OSError,
        json.JSONDecodeError,
        subprocess.SubprocessError,
    ) as exc:
        print(f"check_symbol_removals: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
