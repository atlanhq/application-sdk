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

An app class supplies a method name from the first base, in declaration order,
that can: a ``def`` (or assignment) of the name in the class itself, or any
app base on the way, means the app's own method runs, not the SDK's.  A base
that resolves to neither the SDK nor this repo (a third-party class) stops the
walk unmatched, because it may define the name.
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
    """A class defined in the app's own source."""

    node: ast.ClassDef
    scope: FileScope


ClassRef = SdkClassRef | OtherSdkClassRef | AppClassRef


@dataclass(frozen=True)
class Typed:
    """A receiver's proven type: an instance of *cls*, or *cls* itself."""

    cls: ClassRef
    is_class: bool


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
# One file's class references
# ---------------------------------------------------------------------------


def _module_level_bindings(tree: ast.Module) -> dict[str, int]:
    """How many times each name is bound anywhere in *tree*, imports included."""
    counts: dict[str, int] = {}

    def bump(name: str) -> None:
        counts[name] = counts.get(name, 0) + 1

    for node in ast.walk(tree):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            for alias in node.names:
                bump(alias.asname or alias.name.split(".")[0])
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            bump(node.name)
        elif isinstance(node, ast.Name) and not isinstance(node.ctx, ast.Load):
            bump(node.id)
        elif isinstance(node, ast.arg):
            bump(node.arg)
        elif isinstance(node, (ast.ExceptHandler, ast.MatchAs, ast.MatchStar)):
            if node.name:
                bump(node.name)
    return counts


class FileScope:
    """Resolves class references in one app file.

    A name is a class reference only when it is bound exactly once in the
    whole file, by an import or a top-level ``class``: any second binding
    (an assignment, a parameter, a re-import) leaves it unresolved.
    """

    def __init__(
        self,
        tree: ast.Module,
        package: list[str],
        manifest: Manifest,
        index: AppClassIndex,
    ) -> None:
        self.tree = tree
        self.manifest = manifest
        self.index = index
        counts = _module_level_bindings(tree)
        self.classes: dict[str, ast.ClassDef] = {
            n.name: n
            for n in tree.body
            if isinstance(n, ast.ClassDef) and counts.get(n.name) == 1
        }
        self.from_imports: dict[str, tuple[str, str]] = {}
        self.module_aliases: dict[str, str] = {}
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                base = import_from_base(node, package)
                for alias in node.names:
                    local = alias.asname or alias.name
                    if base and counts.get(local) == 1:
                        self.from_imports[local] = (base, alias.name)
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    local = alias.asname or alias.name.split(".")[0]
                    if counts.get(local) == 1:
                        self.module_aliases[local] = (
                            alias.name if alias.asname else local
                        )

    # -- class references --------------------------------------------------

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

    def class_ref(self, expr: ast.expr) -> ClassRef | None:
        """The class *expr* names at module level, or ``None``."""
        if isinstance(expr, ast.Name):
            if expr.id in self.classes:
                return AppClassRef(self.classes[expr.id], self)
            if expr.id in self.from_imports:
                return self._module_class(*self.from_imports[expr.id])
            return None
        if isinstance(expr, ast.Attribute) and isinstance(expr.value, ast.Name):
            alias = expr.value.id
            if alias in self.module_aliases:
                return self._module_class(self.module_aliases[alias], expr.attr)
            if alias in self.from_imports:
                base, attr = self.from_imports[alias]
                module = f"{base}.{attr}"
                if _is_sdk_module(module) or self.index.is_module(module):
                    return self._module_class(module, expr.attr)
        return None

    def annotation_ref(self, annotation: ast.expr | None) -> ClassRef | None:
        target = unwrap_annotation(annotation)
        return None if target is None else self.class_ref(target)

    def sdk_function_return(self, expr: ast.expr) -> ClassRef | None:
        """The return type the manifest records for an SDK function *expr* names."""
        if isinstance(expr, ast.Name) and expr.id in self.from_imports:
            module, name = self.from_imports[expr.id]
        elif (
            isinstance(expr, ast.Attribute)
            and isinstance(expr.value, ast.Name)
            and expr.value.id in self.module_aliases
        ):
            module, name = self.module_aliases[expr.value.id], expr.attr
        else:
            return None
        if not _is_sdk_module(module):
            return None
        hits = {
            ret
            for fn, ret in self.manifest.functions.items()
            if fn.rpartition(".")[2] == name
            and module_matches(module, fn.rpartition(".")[0])
        }
        return SdkClassRef(hits.pop()) if len(hits) == 1 else None

    def is_inert_base(self, expr: ast.expr) -> bool:
        """A base that defines no SDK method name: ``object``, ``ABC``, ``Generic``..."""
        if isinstance(expr, ast.Subscript):
            expr = expr.value
        if isinstance(expr, ast.Name):
            if expr.id in self.from_imports:
                return self.from_imports[expr.id][0] in _INERT_BASE_MODULES
            return expr.id == "object" and expr.id not in self.module_aliases
        if isinstance(expr, ast.Attribute) and isinstance(expr.value, ast.Name):
            return self.module_aliases.get(expr.value.id) in _INERT_BASE_MODULES
        return False


# ---------------------------------------------------------------------------
# Method resolution
# ---------------------------------------------------------------------------


def _defines(cls: ast.ClassDef, name: str) -> bool:
    """Whether *cls*'s own body binds *name* (a def, an assignment, an import)."""
    for stmt in cls.body:
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            if stmt.name == name:
                return True
        elif isinstance(stmt, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
            targets = stmt.targets if isinstance(stmt, ast.Assign) else [stmt.target]
            for target in targets:
                for node in ast.walk(target):
                    if isinstance(node, ast.Name) and node.id == name:
                        return True
        elif isinstance(stmt, (ast.Import, ast.ImportFrom)):
            if any((a.asname or a.name) == name for a in stmt.names):
                return True
    return False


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


class _Stop:
    """The walk hit a class that runs its own method of the name, or might."""


_STOP = _Stop()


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


def _sdk_supplier(
    manifest: Manifest, qualname: str, records: list[DeprecatedSymbol]
) -> DeprecatedSymbol | None:
    """The record whose owner SDK class *qualname* is, or descends from."""
    for record in records:
        owner = record.owner_qualname
        if owner and sdk_reaches(manifest, qualname, owner):
            return record
    return None


def _app_supplier(
    cls: AppClassRef,
    name: str,
    records: list[DeprecatedSymbol],
    seen: set[int],
) -> DeprecatedSymbol | _Stop | None:
    """Which deprecated record supplies *name* to app class *cls*, if any.

    Depth-first, left to right over the bases: an approximation of the MRO
    that is exact for single inheritance and for mixins listed before the SDK
    base.  ``_STOP`` when an app class defines the name itself or a base
    cannot be resolved; ``None`` when nothing on the way supplies it.
    """
    if id(cls.node) in seen or _defines(cls.node, name):
        return _STOP
    seen.add(id(cls.node))
    bases = _resolved_bases(cls)
    if bases is None:
        return _STOP
    for ref in bases:
        found: DeprecatedSymbol | _Stop | None = None
        if isinstance(ref, AppClassRef):
            found = _app_supplier(ref, name, records, seen)
        elif isinstance(ref, SdkClassRef):
            found = _sdk_supplier(cls.scope.manifest, ref.qualname, records)
        if found is not None:
            return found
    return None


def matching_record(
    typed: Typed | None, name: str, records: list[DeprecatedSymbol], manifest: Manifest
) -> DeprecatedSymbol | None:
    """The deprecated record a call ``<typed>.name(...)`` uses, if any."""
    if typed is None:
        return None
    ref = typed.cls
    if isinstance(ref, SdkClassRef):
        return _sdk_supplier(manifest, ref.qualname, records)
    if isinstance(ref, AppClassRef):
        found = _app_supplier(ref, name, records, set())
        return found if isinstance(found, DeprecatedSymbol) else None
    return None


# ---------------------------------------------------------------------------
# Expression typing
# ---------------------------------------------------------------------------

_Scope = ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda | ast.Module

_SCOPE_NODES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)


@dataclass(frozen=True)
class _Binding:
    kind: str
    """``"annotation"`` | ``"value"`` | ``"self"`` | ``"import"`` | ``"global"`` |
    ``"other"``."""
    expr: ast.AST | None = None


def _scope_children(node: ast.AST) -> Iterator[ast.AST]:
    """Nodes of *node*'s own scope: nested defs, lambdas and classes are not entered."""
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


def _statement_bindings(node: ast.AST) -> list[tuple[str, _Binding]]:
    """The names one non-assignment node binds."""
    if isinstance(node, (ast.Import, ast.ImportFrom)):
        return [
            (alias.asname or alias.name.split(".")[0], _Binding("import"))
            for alias in node.names
        ]
    if isinstance(node, (ast.Global, ast.Nonlocal)):
        return [(name, _Binding("global")) for name in node.names]
    if isinstance(node, ast.ClassDef):
        return [(node.name, _Binding("import"))]
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        return [(node.name, _Binding("other"))]
    if isinstance(node, ast.Name) and not isinstance(node.ctx, ast.Load):
        return [(node.id, _Binding("other"))]
    if isinstance(node, (ast.ExceptHandler, ast.MatchAs, ast.MatchStar)) and node.name:
        return [(node.name, _Binding("other"))]
    if isinstance(node, ast.MatchMapping) and node.rest:
        return [(node.rest, _Binding("other"))]
    return []


def _body_bindings(scope: _Scope) -> list[tuple[str, _Binding]]:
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
    out: list[tuple[str, _Binding]] = []
    for node in nodes:
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            out.extend(_assignment_bindings(node))
        elif not (isinstance(node, ast.Name) and id(node) in recorded):
            out.extend(_statement_bindings(node))
    return out


class ReceiverTyper:
    """Types receiver expressions in one file."""

    def __init__(self, tree: ast.Module, scope: FileScope) -> None:
        self.tree = tree
        self.scope = scope
        self._bindings: dict[int, dict[str, list[_Binding]]] = {}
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
        """

        def visit(
            node: ast.AST, chain: list[_Scope]
        ) -> Iterator[tuple[ast.Call, list[_Scope]]]:
            for child in ast.iter_child_nodes(node):
                if (
                    isinstance(child, ast.Call)
                    and isinstance(child.func, ast.Attribute)
                    and child.func.attr in wanted
                ):
                    yield child, chain
                if isinstance(
                    child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)
                ):
                    # Decorators, defaults and annotations evaluate in the
                    # enclosing scope; only the body is the function's.
                    yield from visit(child, [*chain, child])
                else:
                    yield from visit(child, chain)

        yield from visit(self.tree, [self.tree])

    def _scope_bindings(self, scope: _Scope) -> dict[str, list[_Binding]]:
        """Every binding of every name in *scope*'s own body, cached."""
        key = id(scope)
        if key not in self._bindings:
            out: dict[str, list[_Binding]] = {}
            pairs = [] if isinstance(scope, ast.Module) else self._param_bindings(scope)
            pairs.extend(_body_bindings(scope))
            for name, binding in pairs:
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
                out.append((arg.arg, _Binding("annotation", arg.annotation)))
            else:
                out.append((arg.arg, _Binding("other")))
        for star in (args.vararg, args.kwarg):
            if star is not None:
                out.append((star.arg, _Binding("other")))
        return out

    # -- typing ---------------------------------------------------------------

    def type_of(
        self, expr: ast.expr, chain: list[_Scope], depth: int = 0
    ) -> Typed | None:
        if depth > 8:
            return None
        if isinstance(expr, ast.Name):
            return self._type_of_name(expr.id, chain, depth)
        if isinstance(expr, ast.Call):
            if not self._locally_bound(expr.func, chain):
                ret = self.scope.sdk_function_return(expr.func)
                if ret is not None:
                    return Typed(ret, is_class=False)
            callee = self.type_of(expr.func, chain, depth + 1)
            if callee is not None and callee.is_class:
                return Typed(callee.cls, is_class=False)
            return None
        if isinstance(expr, ast.Attribute):
            ref = self.scope.class_ref(expr)
            if ref is not None:
                return Typed(ref, is_class=True)
            base = self.type_of(expr.value, chain, depth + 1)
            if base is None:
                return None
            attr = self._attribute_type(base.cls, expr.attr, set())
            return None if attr is None else Typed(attr, is_class=False)
        return None

    def _locally_bound(self, expr: ast.expr, chain: list[_Scope]) -> bool:
        """Whether *expr*'s leading name is bound in a function on *chain*.

        A function-local binding other than an import shadows the import the
        file scope would otherwise resolve the name through.
        """
        while isinstance(expr, ast.Attribute):
            expr = expr.value
        if not isinstance(expr, ast.Name):
            return True
        for scope in chain[1:]:
            bindings = self._scope_bindings(scope).get(expr.id, ())
            if any(b.kind != "import" for b in bindings):
                return True
        return False

    def _type_of_name(self, name: str, chain: list[_Scope], depth: int) -> Typed | None:
        for i in range(len(chain) - 1, -1, -1):
            scope = chain[i]
            bindings = self._scope_bindings(scope).get(name)
            if not bindings:
                continue
            if any(b.kind == "global" for b in bindings):
                return self._type_of_name(name, chain[:1], depth + 1) if i else None
            if all(b.kind == "import" for b in bindings):
                # Bound only by imports / class statements: a class reference
                # (``SqlApp._x(...)``), if the file scope resolves it to one.
                ref = self.scope.class_ref(ast.Name(id=name, ctx=ast.Load()))
                return None if ref is None else Typed(ref, is_class=True)
            return self._agree(bindings, chain[: i + 1], depth)
        return None

    def _agree(
        self, bindings: list[_Binding], chain: list[_Scope], depth: int
    ) -> Typed | None:
        """The one type every binding proves, or ``None``."""
        result: Typed | None = None
        for binding in bindings:
            typed = self._binding_type(binding, chain, depth)
            if typed is None or (result is not None and typed != result):
                return None
            result = typed
        return result

    def _binding_type(
        self, binding: _Binding, chain: list[_Scope], depth: int
    ) -> Typed | None:
        if binding.kind == "self":
            assert isinstance(binding.expr, ast.ClassDef)
            return Typed(AppClassRef(binding.expr, self.scope), is_class=False)
        if binding.kind == "annotation":
            assert isinstance(binding.expr, ast.expr)
            ref = self.scope.annotation_ref(binding.expr)
            return None if ref is None else Typed(ref, is_class=False)
        if binding.kind == "value":
            assert isinstance(binding.expr, ast.expr)
            return self.type_of(binding.expr, chain, depth + 1)
        return None

    def _attribute_type(
        self, ref: ClassRef, attr: str, seen: set[int]
    ) -> ClassRef | None:
        """The class of ``<instance of ref>.attr``, if declared."""
        if isinstance(ref, SdkClassRef):
            q = _sdk_attribute(self.scope.manifest, ref.qualname, attr)
            return None if q is None else SdkClassRef(q)
        if not isinstance(ref, AppClassRef) or id(ref.node) in seen:
            return None
        seen.add(id(ref.node))
        own = _app_attribute_annotation(ref.node, attr)
        if own is not None:
            return ref.scope.annotation_ref(own)
        bases = None if _defines(ref.node, attr) else _resolved_bases(ref)
        for base in bases or ():
            found = self._attribute_type(base, attr, seen)
            if found is not None:
                return found
        return None


def _sdk_attribute(manifest: Manifest, qualname: str, attr: str) -> str | None:
    """The class the manifest records for *attr* on *qualname* or a base of it."""
    stack, visited = [qualname], set()
    while stack:
        q = stack.pop()
        cls = manifest.classes.get(q)
        if q in visited or cls is None:
            continue
        visited.add(q)
        if attr in cls.attributes:
            return cls.attributes[attr]
        stack.extend(cls.bases)
    return None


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
