"""Type the receiver of a method call, so B001 matches only the owner's calls.

A deprecated SDK method is identified by its owner class as well as its name
(``StateStore.list_keys``, not ``list_keys``).  A call ``r.list_keys()`` is a
use of it only when ``r`` is provably that class, an SDK subclass of it, or an
app class whose bases reach it.  This module proves that statically, from the
app's own source and the manifest's ``types`` section, and answers "unknown"
whenever the proof is not there: an unknown receiver is never matched.

What types a receiver (and nothing else does):

* a class reference: a name imported from the SDK (``CredentialRef``), an
  ``import``-ed SDK module's attribute (``ref.CredentialRef``), or an app
  class of this repo;
* a call of a class (``StateStore`` / ``Storage(...)``) or of an SDK function
  whose return annotation the manifest records (``get_logger(...)``);
* ``self`` / ``cls``: the first parameter of a method in a class body;
* a parameter or variable annotated with a class (``store: StateStore``);
* a name whose every binding in its scope types the same way, so a local
  ``x = Foo()`` assigned once types as ``Foo`` and one rebound to anything
  else does not;
* an attribute of a typed value: from the manifest for an SDK class
  (``get_infrastructure().state_store`` is ``StateStore``) or from the class
  body's annotations for an app class.

A name resolves lexically: a function's own binding (a parameter, an
assignment, a function-local import) shadows the module's, and a decorator,
default or parameter annotation is read in the scope enclosing the function.

An app class supplies a method name from the first class in its C3 method
resolution order that defines it: an app class there that binds the name
(anywhere in its body, conditionally too) means the app's own method runs, not
the SDK's.  A base that resolves to neither the SDK nor this repo (a
third-party class) leaves the order unknown, so the call is not matched.
"""

from __future__ import annotations

import ast
import os
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path

from ._manifest import SDK_IMPORT_ROOT, DeprecatedSymbol, Manifest
from ._sdk_types import import_from_base, module_matches, unwrap_annotation

#: Modules whose classes never define an SDK method name, so a base from one of
#: them does not stop the method-resolution walk.
_INERT_BASE_MODULES = frozenset(
    {"abc", "typing", "typing_extensions", "collections.abc", "enum"}
)

_SKIP_DIRS = frozenset(
    {
        "venv",
        "env",
        "node_modules",
        "__pycache__",
        "build",
        "dist",
        "site-packages",
        "dist-packages",
    }
)


def _is_sdk_module(name: str) -> bool:
    return name == SDK_IMPORT_ROOT or name.startswith(SDK_IMPORT_ROOT + ".")


def repo_python_files(root: Path) -> Iterator[tuple[Path, tuple[str, ...]]]:
    """Yield ``(path, parts relative to root)`` for every repo ``.py`` file.

    Skipped directories are pruned during the walk, so an in-tree virtualenv
    or ``site-packages`` is never enumerated.
    """
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [
            d for d in dirnames if d not in _SKIP_DIRS and not d.startswith(".")
        ]
        base = Path(dirpath)
        prefix = base.relative_to(root).parts
        for filename in filenames:
            if filename.endswith(".py"):
                yield base / filename, (*prefix, filename)


# ---------------------------------------------------------------------------
# Types
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class SdkClassRef:
    """An SDK class (qualified name) the manifest's ``types`` section knows."""

    qualname: str


@dataclass(frozen=True)
class OtherSdkClassRef:
    """An SDK class the ``types`` section does not list.

    It reaches no deprecated method's owner, so as a base it supplies none, and
    as a receiver it matches none.
    """

    name: str


@dataclass(frozen=True, eq=False)
class AppClassRef:
    """A class defined in the app's own source.

    Two references to the same ``class`` statement are equal, so two bindings
    that each prove ``MyApp`` agree.
    """

    node: ast.ClassDef
    scope: FileScope

    def __eq__(self, other: object) -> bool:
        return isinstance(other, AppClassRef) and other.node is self.node

    def __hash__(self) -> int:
        return id(self.node)


ClassRef = SdkClassRef | OtherSdkClassRef | AppClassRef


@dataclass(frozen=True)
class Typed:
    """A receiver's proven type: an instance of *cls*, or *cls* itself."""

    cls: ClassRef
    is_class: bool


@dataclass(frozen=True)
class _Import:
    """What an import bound a name to.

    ``from m import a`` is ``_Import("m", "a")``; ``import m.n as x`` is
    ``_Import("m.n", None)``, and a bare ``import m.n`` binds ``m``:
    ``_Import("m", None)``.
    """

    module: str
    attr: str | None


# ---------------------------------------------------------------------------
# Repo-wide app class index
# ---------------------------------------------------------------------------


class AppClassIndex:
    """Maps a dotted module of the app's own tree to its source file.

    Built once per run.  Every suffix of a file's dotted path is a key
    (``app/miner.py`` answers ``app.miner`` and ``miner``), so a ``src/``
    layout resolves the same as a repo-root one; a key two files share is
    ambiguous and resolves to nothing.  Files are parsed on first use.
    """

    def __init__(self, files: Mapping[str, Path | None], manifest: Manifest) -> None:
        self._files = files
        self._manifest = manifest
        self._scopes: dict[Path, FileScope | None] = {}

    @classmethod
    def from_root(cls, root: Path, manifest: Manifest) -> AppClassIndex:
        files: dict[str, Path | None] = {}
        for path, parts in repo_python_files(root):
            stem = parts[-1][: -len(".py")]
            dotted = [*parts[:-1]] if stem == "__init__" else [*parts[:-1], stem]
            for start in range(len(dotted)):
                key = ".".join(dotted[start:])
                files[key] = path if key not in files else None
        return cls(files, manifest)

    @classmethod
    def empty(cls, manifest: Manifest) -> AppClassIndex:
        return cls({}, manifest)

    def is_module(self, dotted: str) -> bool:
        return dotted in self._files

    def scope_of(self, dotted: str) -> FileScope | None:
        path = self._files.get(dotted)
        if path is None:
            return None
        if path not in self._scopes:
            try:
                tree = ast.parse(path.read_text(encoding="utf-8"))
            except (OSError, SyntaxError, UnicodeDecodeError):
                self._scopes[path] = None
            else:
                self._scopes[path] = FileScope(
                    tree, dotted.split(".")[:-1], self._manifest, self
                )
        return self._scopes[path]


# ---------------------------------------------------------------------------
# Bindings
# ---------------------------------------------------------------------------

_Scope = ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda | ast.Module

_FUNCTION_NODES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)

#: Nodes whose body is a scope of its own; comprehensions included.
_SCOPE_NODES = (
    *_FUNCTION_NODES,
    ast.ClassDef,
    ast.ListComp,
    ast.SetComp,
    ast.DictComp,
    ast.GeneratorExp,
)


@dataclass(frozen=True)
class _Binding:
    kind: str
    """``"annotation"`` | ``"param"`` (an annotated parameter) | ``"value"`` |
    ``"self"`` | ``"import"`` | ``"class"`` | ``"global"`` | ``"other"``."""
    expr: ast.AST | None = None
    target: _Import | None = None


def _scope_children(node: ast.AST) -> Iterator[ast.AST]:
    """Nodes of *node*'s own scope.

    A nested def, lambda, class or comprehension is yielded (its name, if any,
    binds here) but not entered.
    """
    stack = list(ast.iter_child_nodes(node))
    while stack:
        child = stack.pop()
        yield child
        if not isinstance(child, _SCOPE_NODES):
            stack.extend(ast.iter_child_nodes(child))


def _assignment_bindings(
    node: ast.Assign | ast.AnnAssign,
) -> list[tuple[str, _Binding]]:
    """``x: T = ...`` and a lone ``x = value`` record what they bind; anything
    else (a tuple target, ``a = b = c``) is an opaque rebinding."""
    if isinstance(node, ast.AnnAssign):
        if isinstance(node.target, ast.Name):
            return [(node.target.id, _Binding("annotation", node.annotation))]
        return []
    if len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
        return [(node.targets[0].id, _Binding("value", node.value))]
    return [
        (sub.id, _Binding("other"))
        for target in node.targets
        for sub in ast.walk(target)
        if isinstance(sub, ast.Name) and isinstance(sub.ctx, ast.Store)
    ]


def _import_bindings(
    node: ast.Import | ast.ImportFrom, package: list[str]
) -> list[tuple[str, _Binding]]:
    if isinstance(node, ast.Import):
        return [
            (
                alias.asname or alias.name.split(".")[0],
                _Binding(
                    "import",
                    target=_Import(
                        alias.name if alias.asname else alias.name.split(".")[0], None
                    ),
                ),
            )
            for alias in node.names
        ]
    base = import_from_base(node, package)
    return [
        (
            alias.asname or alias.name,
            _Binding("import", target=_Import(base, alias.name))
            if base
            else _Binding("other"),
        )
        for alias in node.names
    ]


def _statement_bindings(
    node: ast.AST, package: list[str]
) -> list[tuple[str, _Binding]]:
    """The names one non-assignment node binds."""
    if isinstance(node, (ast.Import, ast.ImportFrom)):
        return _import_bindings(node, package)
    if isinstance(node, (ast.Global, ast.Nonlocal)):
        return [(name, _Binding("global")) for name in node.names]
    if isinstance(node, ast.ClassDef):
        return [(node.name, _Binding("class", node))]
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        return [(node.name, _Binding("other"))]
    if isinstance(node, ast.Name) and not isinstance(node.ctx, ast.Load):
        return [(node.id, _Binding("other"))]
    if isinstance(node, (ast.ExceptHandler, ast.MatchAs, ast.MatchStar)) and node.name:
        return [(node.name, _Binding("other"))]
    if isinstance(node, ast.MatchMapping) and node.rest:
        return [(node.rest, _Binding("other"))]
    return []


def _body_bindings(scope: ast.AST, package: list[str]) -> dict[str, list[_Binding]]:
    """Bindings made in *scope*'s own body (not its parameters)."""
    nodes = [n for n in _scope_children(scope) if not isinstance(n, ast.arguments)]
    # A Name an Assign / AnnAssign records with its value or annotation is not
    # also an opaque Store.
    recorded = {
        id(sub)
        for node in nodes
        if isinstance(node, (ast.Assign, ast.AnnAssign))
        for target in (node.targets if isinstance(node, ast.Assign) else [node.target])
        for sub in ast.walk(target)
    }
    out: dict[str, list[_Binding]] = {}
    for node in nodes:
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            pairs = _assignment_bindings(node)
        elif isinstance(node, ast.Name) and id(node) in recorded:
            continue
        else:
            pairs = _statement_bindings(node, package)
        for name, binding in pairs:
            out.setdefault(name, []).append(binding)
    return out


def _global_names(tree: ast.Module) -> set[str]:
    """Names some function declares ``global``: it may rebind them at module level."""
    return {
        name
        for node in ast.walk(tree)
        if isinstance(node, ast.Global)
        for name in node.names
    }


# ---------------------------------------------------------------------------
# One file's module-level class references
# ---------------------------------------------------------------------------


class FileScope:
    """Resolves module-level names of one app file.

    A module-level name resolves only when the module binds it exactly once,
    by an import or a ``class`` statement, and no function declares it
    ``global``.  Function-local imports are not here: they are visible only in
    their own function, which :class:`ReceiverTyper` resolves lexically.
    """

    def __init__(
        self,
        tree: ast.Module,
        package: list[str],
        manifest: Manifest,
        index: AppClassIndex,
    ) -> None:
        self.tree = tree
        self.package = package
        self.manifest = manifest
        self.index = index
        self.bindings = _body_bindings(tree, package)
        rebound = _global_names(tree)
        single = {
            name: bindings[0]
            for name, bindings in self.bindings.items()
            if len(bindings) == 1 and name not in rebound
        }
        self.classes: dict[str, ast.ClassDef] = {
            name: b.expr
            for name, b in single.items()
            if b.kind == "class" and isinstance(b.expr, ast.ClassDef)
        }
        self.imports: dict[str, _Import] = {
            name: b.target
            for name, b in single.items()
            if b.kind == "import" and b.target is not None
        }

    # -- resolution from an import target ------------------------------------

    def _sdk_class(self, import_mod: str, name: str) -> ClassRef:
        hits = [
            q
            for q in self.manifest.classes
            if q.rpartition(".")[2] == name
            and module_matches(import_mod, q.rpartition(".")[0])
        ]
        if len(hits) == 1:
            return SdkClassRef(hits[0])
        return OtherSdkClassRef(f"{import_mod}.{name}")

    def _module_class(self, module: str, name: str) -> ClassRef | None:
        if _is_sdk_module(module):
            return self._sdk_class(module, name)
        scope = self.index.scope_of(module)
        if scope is not None and name in scope.classes:
            return AppClassRef(scope.classes[name], scope)
        return None

    def _qualified(self, target: _Import, attr: str | None) -> tuple[str, str] | None:
        """``(module, name)`` for ``<target>`` (*attr* ``None``) or ``<target>.attr``."""
        if attr is None:
            return None if target.attr is None else (target.module, target.attr)
        if target.attr is None:
            return target.module, attr
        module = f"{target.module}.{target.attr}"
        if _is_sdk_module(module) or self.index.is_module(module):
            return module, attr
        return None

    def class_from(self, target: _Import, attr: str | None = None) -> ClassRef | None:
        """The class ``<target>`` or ``<target>.attr`` names, if any."""
        qualified = self._qualified(target, attr)
        return None if qualified is None else self._module_class(*qualified)

    def function_return_from(
        self, target: _Import, attr: str | None = None
    ) -> ClassRef | None:
        """The class an SDK function ``<target>`` / ``<target>.attr`` returns."""
        qualified = self._qualified(target, attr)
        if qualified is None or not _is_sdk_module(qualified[0]):
            return None
        module, name = qualified
        hits = {
            ret
            for fn, ret in self.manifest.functions.items()
            if fn.rpartition(".")[2] == name
            and module_matches(module, fn.rpartition(".")[0])
        }
        return SdkClassRef(hits.pop()) if len(hits) == 1 else None

    # -- module-level expressions --------------------------------------------

    def class_ref(self, expr: ast.expr) -> ClassRef | None:
        """The class *expr* names at module level, or ``None``."""
        if isinstance(expr, ast.Name):
            if expr.id in self.classes:
                return AppClassRef(self.classes[expr.id], self)
            target = self.imports.get(expr.id)
            return None if target is None else self.class_from(target)
        if isinstance(expr, ast.Attribute) and isinstance(expr.value, ast.Name):
            target = self.imports.get(expr.value.id)
            return None if target is None else self.class_from(target, expr.attr)
        return None

    def annotation_ref(self, annotation: ast.expr | None) -> ClassRef | None:
        target = unwrap_annotation(annotation)
        return None if target is None else self.class_ref(target)

    def is_inert_base(self, expr: ast.expr) -> bool:
        """A base that defines no SDK method name: ``object``, ``ABC``, ``Generic``..."""
        if isinstance(expr, ast.Subscript):
            expr = expr.value
        if isinstance(expr, ast.Name):
            target = self.imports.get(expr.id)
            if target is not None:
                return target.attr is not None and target.module in _INERT_BASE_MODULES
            return expr.id == "object" and expr.id not in self.bindings
        if isinstance(expr, ast.Attribute) and isinstance(expr.value, ast.Name):
            target = self.imports.get(expr.value.id)
            return (
                target is not None
                and target.attr is None
                and target.module in _INERT_BASE_MODULES
            )
        return False


# ---------------------------------------------------------------------------
# Method resolution
# ---------------------------------------------------------------------------


def _defines(cls: ast.ClassDef, name: str) -> bool:
    """Whether *cls*'s body binds *name* anywhere in its own scope.

    A ``def`` under a class-body ``if`` / ``try`` counts: it may well run.
    """
    return name in _body_bindings(cls, [])


def sdk_reaches(manifest: Manifest, qualname: str, owner: str) -> bool:
    """Whether SDK class *qualname* is *owner* or has it among its bases."""
    seen: set[str] = set()
    stack = [qualname]
    while stack:
        q = stack.pop()
        if q == owner:
            return True
        if q in seen:
            continue
        seen.add(q)
        cls = manifest.classes.get(q)
        if cls is not None:
            stack.extend(cls.bases)
    return False


def _resolved_bases(cls: AppClassRef) -> list[ClassRef] | None:
    """*cls*'s bases in declaration order, or ``None`` if one cannot be resolved.

    A ``Generic[T]`` / ``Base[T]`` subscript resolves through its class.
    ``object`` and ``typing`` / ``abc`` bases are dropped: they define no SDK
    method name.  Any other base the file cannot resolve (a third-party
    class) might, so it makes the whole answer unknown.
    """
    out: list[ClassRef] = []
    for base in cls.node.bases:
        target = base.value if isinstance(base, ast.Subscript) else base
        ref = cls.scope.class_ref(target)
        if ref is not None:
            out.append(ref)
        elif not cls.scope.is_inert_base(base):
            return None
    return out


def _bases(ref: ClassRef, manifest: Manifest) -> list[ClassRef] | None:
    if isinstance(ref, AppClassRef):
        return _resolved_bases(ref)
    if isinstance(ref, SdkClassRef):
        cls = manifest.classes.get(ref.qualname)
        return [SdkClassRef(b) for b in cls.bases] if cls is not None else []
    return []


def _c3_merge(seqs: list[list[ClassRef]]) -> list[ClassRef] | None:
    """The C3 merge of *seqs*, or ``None`` when no consistent order exists."""
    seqs = [list(s) for s in seqs if s]
    out: list[ClassRef] = []
    while seqs:
        head = next((s[0] for s in seqs if not any(s[0] in t[1:] for t in seqs)), None)
        if head is None:
            return None
        out.append(head)
        seqs = [rest for s in seqs if (rest := s[1:] if s[0] == head else s)]
    return out


def class_mro(
    ref: ClassRef, manifest: Manifest, depth: int = 0
) -> list[ClassRef] | None:
    """*ref*'s C3 method resolution order, or ``None`` if a base is unknown."""
    bases = _bases(ref, manifest)
    if bases is None or depth > 32:
        return None
    parents = [class_mro(b, manifest, depth + 1) for b in bases]
    if any(p is None for p in parents):
        return None
    merged = _c3_merge([p for p in parents if p is not None] + [bases])
    return None if merged is None else [ref, *merged]


def _owner_record(
    qualname: str, records: list[DeprecatedSymbol]
) -> DeprecatedSymbol | None:
    return next((r for r in records if r.owner_qualname == qualname), None)


def matching_record(
    typed: Typed | None, name: str, records: list[DeprecatedSymbol], manifest: Manifest
) -> DeprecatedSymbol | None:
    """The deprecated record a call ``<typed>.name(...)`` uses, if any.

    Walks the receiver's MRO: the first app class that binds *name* means the
    app's own method runs; the first SDK class that owns a deprecated *name*
    is the match.
    """
    if typed is None:
        return None
    mro = class_mro(typed.cls, manifest)
    for cls in mro or ():
        if isinstance(cls, AppClassRef) and _defines(cls.node, name):
            return None
        if isinstance(cls, SdkClassRef):
            record = _owner_record(cls.qualname, records)
            if record is not None:
                return record
    return None


# ---------------------------------------------------------------------------
# Expression typing
# ---------------------------------------------------------------------------


class ReceiverTyper:
    """Types receiver expressions in one file."""

    def __init__(self, tree: ast.Module, scope: FileScope) -> None:
        self.tree = tree
        self.scope = scope
        self._bindings: dict[int, dict[str, list[_Binding]]] = {
            id(tree): scope.bindings
        }
        self._class_of: dict[int, ast.ClassDef] = {}
        self._static: set[int] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.ClassDef):
                for stmt in node.body:
                    if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        self._class_of[id(stmt)] = node
                        if any(
                            isinstance(d, ast.Name) and d.id == "staticmethod"
                            for d in stmt.decorator_list
                        ):
                            self._static.add(id(stmt))

    # -- scope chains --------------------------------------------------------

    def calls_with_chains(
        self, wanted: frozenset[str]
    ) -> Iterator[tuple[ast.Call, list[_Scope]]]:
        """Each ``x.<name>(...)`` call with *name* in *wanted*, with its scope chain.

        The chain runs from the module to the innermost function enclosing the
        call; class bodies are skipped, as Python name resolution skips them.
        A function's decorators, defaults and annotations are visited in the
        enclosing chain: that is where they run.
        """

        def visit(
            node: ast.AST, chain: list[_Scope]
        ) -> Iterator[tuple[ast.Call, list[_Scope]]]:
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr in wanted
            ):
                yield node, chain
            if isinstance(node, _FUNCTION_NODES):
                inner = [*chain, node]
                outer_parts, body = _function_parts(node)
                for part in outer_parts:
                    yield from visit(part, chain)
                for part in body:
                    yield from visit(part, inner)
                return
            for child in ast.iter_child_nodes(node):
                yield from visit(child, chain)

        yield from visit(self.tree, [self.tree])

    def _scope_bindings(self, scope: _Scope) -> dict[str, list[_Binding]]:
        """Every binding of every name in *scope*, parameters included, cached."""
        key = id(scope)
        if key not in self._bindings:
            out = _body_bindings(scope, self.scope.package)
            if not isinstance(scope, ast.Module):
                for name, binding in self._param_bindings(scope):
                    out.setdefault(name, []).append(binding)
            self._bindings[key] = out
        return self._bindings[key]

    def _param_bindings(
        self, scope: ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda
    ) -> list[tuple[str, _Binding]]:
        """Parameters: ``self``/``cls`` of a method, annotated, or opaque."""
        args = scope.args
        positional = [*args.posonlyargs, *args.args]
        owner = self._class_of.get(id(scope))
        receiver = (
            positional[0]
            if owner is not None and id(scope) not in self._static and positional
            else None
        )
        out: list[tuple[str, _Binding]] = []
        for arg in [*positional, *args.kwonlyargs]:
            if arg is receiver and arg.annotation is None:
                out.append((arg.arg, _Binding("self", owner)))
            elif arg.annotation is not None:
                out.append((arg.arg, _Binding("param", arg.annotation)))
            else:
                out.append((arg.arg, _Binding("other")))
        for star in (args.vararg, args.kwarg):
            if star is not None:
                out.append((star.arg, _Binding("other")))
        return out

    # -- name resolution -------------------------------------------------------

    def _lookup(
        self, name: str, chain: list[_Scope]
    ) -> tuple[list[_Binding], list[_Scope]] | None:
        """The bindings *name* resolves to from *chain*, and the chain they live in."""
        for i in range(len(chain) - 1, 0, -1):
            bindings = self._scope_bindings(chain[i]).get(name)
            if not bindings:
                continue
            if any(b.kind == "global" for b in bindings):
                break
            return bindings, chain[: i + 1]
        bindings = self.scope.bindings.get(name)
        if not bindings or name in _global_names(self.tree):
            return None
        return bindings, chain[:1]

    def _import_target(self, name: str, chain: list[_Scope]) -> _Import | None:
        """The one import *name* is bound by, as seen from *chain*."""
        found = self._lookup(name, chain)
        if found is None:
            return None
        targets = {b.target for b in found[0]}
        if len(targets) != 1 or any(b.kind != "import" for b in found[0]):
            return None
        return targets.pop()

    def _class_ref(self, expr: ast.expr, chain: list[_Scope]) -> ClassRef | None:
        """The class *expr* names, resolved lexically from *chain*."""
        if isinstance(expr, ast.Name):
            typed = self._type_of_name(expr.id, chain, 0)
            return typed.cls if typed is not None and typed.is_class else None
        if isinstance(expr, ast.Attribute) and isinstance(expr.value, ast.Name):
            target = self._import_target(expr.value.id, chain)
            return None if target is None else self.scope.class_from(target, expr.attr)
        return None

    def _function_return(self, expr: ast.expr, chain: list[_Scope]) -> ClassRef | None:
        if isinstance(expr, ast.Name):
            target = self._import_target(expr.id, chain)
            return None if target is None else self.scope.function_return_from(target)
        if isinstance(expr, ast.Attribute) and isinstance(expr.value, ast.Name):
            target = self._import_target(expr.value.id, chain)
            return (
                None
                if target is None
                else self.scope.function_return_from(target, expr.attr)
            )
        return None

    # -- typing ---------------------------------------------------------------

    def type_of(
        self, expr: ast.expr, chain: list[_Scope], depth: int = 0
    ) -> Typed | None:
        if depth > 8:
            return None
        if isinstance(expr, ast.Name):
            return self._type_of_name(expr.id, chain, depth)
        if isinstance(expr, ast.Call):
            ret = self._function_return(expr.func, chain)
            if ret is not None:
                return Typed(ret, is_class=False)
            callee = self.type_of(expr.func, chain, depth + 1)
            if callee is not None and callee.is_class:
                return Typed(callee.cls, is_class=False)
            return None
        if isinstance(expr, ast.Attribute):
            ref = self._class_ref(expr, chain)
            if ref is not None:
                return Typed(ref, is_class=True)
            base = self.type_of(expr.value, chain, depth + 1)
            if base is None:
                return None
            attr = self._attribute_type(base.cls, expr.attr)
            return None if attr is None else Typed(attr, is_class=False)
        return None

    def _type_of_name(self, name: str, chain: list[_Scope], depth: int) -> Typed | None:
        found = self._lookup(name, chain)
        if found is None:
            return None
        bindings, scope_chain = found
        result: Typed | None = None
        for binding in bindings:
            typed = self._binding_type(binding, scope_chain, depth)
            if typed is None or (result is not None and typed != result):
                return None
            result = typed
        return result

    def _binding_type(
        self, binding: _Binding, chain: list[_Scope], depth: int
    ) -> Typed | None:
        """The type one binding proves; *chain* ends at the scope it lives in."""
        if binding.kind == "self":
            assert isinstance(binding.expr, ast.ClassDef)
            return Typed(AppClassRef(binding.expr, self.scope), is_class=False)
        if binding.kind == "class":
            assert isinstance(binding.expr, ast.ClassDef)
            return Typed(AppClassRef(binding.expr, self.scope), is_class=True)
        if binding.kind == "import" and binding.target is not None:
            ref = self.scope.class_from(binding.target)
            return None if ref is None else Typed(ref, is_class=True)
        if binding.kind in ("annotation", "param"):
            assert isinstance(binding.expr, ast.expr)
            # A parameter's annotation is read where the def runs.
            where = chain[:-1] if binding.kind == "param" else chain
            target = unwrap_annotation(binding.expr)
            ref = None if target is None else self._class_ref(target, where)
            return None if ref is None else Typed(ref, is_class=False)
        if binding.kind == "value":
            assert isinstance(binding.expr, ast.expr)
            return self.type_of(binding.expr, chain, depth + 1)
        return None

    def _attribute_type(self, ref: ClassRef, attr: str) -> ClassRef | None:
        """The class of ``<instance of ref>.attr``, if declared."""
        manifest = self.scope.manifest
        for cls in class_mro(ref, manifest) or ():
            if isinstance(cls, SdkClassRef):
                sdk = manifest.classes.get(cls.qualname)
                if sdk is not None and attr in sdk.attributes:
                    return SdkClassRef(sdk.attributes[attr])
            elif isinstance(cls, AppClassRef):
                own = _app_attribute_annotation(cls.node, attr)
                if own is not None:
                    return cls.scope.annotation_ref(own)
                if _defines(cls.node, attr):
                    return None
        return None


def _function_parts(
    node: ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda,
) -> tuple[list[ast.AST], list[ast.AST]]:
    """``(parts run in the enclosing scope, parts run in the function's own)``."""
    if isinstance(node, ast.Lambda):
        return [node.args], [node.body]
    outer: list[ast.AST] = [*node.decorator_list, node.args]
    if node.returns is not None:
        outer.append(node.returns)
    return outer, list(node.body)


def _app_attribute_annotation(cls: ast.ClassDef, attr: str) -> ast.expr | None:
    """The annotation *cls* gives *attr*: in its body, as a property, or ``self.attr: T``."""
    found: list[ast.expr] = []
    for stmt in cls.body:
        if (
            isinstance(stmt, ast.AnnAssign)
            and isinstance(stmt.target, ast.Name)
            and stmt.target.id == attr
        ):
            found.append(stmt.annotation)
        elif isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if (
                stmt.name == attr
                and stmt.returns is not None
                and any(
                    isinstance(d, ast.Name) and d.id in ("property", "cached_property")
                    for d in stmt.decorator_list
                )
            ):
                found.append(stmt.returns)
            for node in ast.walk(stmt):
                if (
                    isinstance(node, ast.AnnAssign)
                    and isinstance(node.target, ast.Attribute)
                    and node.target.attr == attr
                    and isinstance(node.target.value, ast.Name)
                    and node.target.value.id == "self"
                ):
                    found.append(node.annotation)
    return found[0] if len(found) == 1 else None
