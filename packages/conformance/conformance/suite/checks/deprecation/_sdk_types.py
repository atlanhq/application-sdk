"""The slice of the SDK's type graph that B001 needs to type a method receiver.

B001 flags a call of a deprecated SDK method only when the call's receiver is
provably an instance (or the class) of the method's owner.  Consumer apps do not
have SDK source, so what the check needs to know about SDK classes is captured
here, at manifest-generation time, from the annotations the SDK already writes:

* **bases** — ``IncrementalSqlMetadataExtractor`` → ``SqlMetadataExtractor`` →
  ``BaseMetadataExtractor``, so a subclass of an SDK subclass of the owner is
  still the owner;
* **attributes** — a class-body annotation (``state_store: StateStore | None``),
  an annotated ``self.x: T`` in a method, or a ``@property``'s return
  annotation;
* **function returns** — ``get_infrastructure() -> InfrastructureContext | None``.

Only what leads to an owner is kept: the owners, every SDK class whose bases
reach one, and every class whose attribute reaches one of those (to a fixpoint),
plus the public functions returning any of them.  Private (``_``-prefixed)
attributes and functions are left out: they are not an app's to call.  ``get_infrastructure().state_store``
then types as ``StateStore`` with no hand-written accessor table.

``X | None``, ``Optional[X]``, ``Annotated[X, ...]``, ``ClassVar[X]`` and a
string annotation all unwrap to ``X``; any other union, and any annotation that
does not resolve to an SDK class, records nothing.
"""

from __future__ import annotations

import ast
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field

#: Subscript wrappers whose first argument is the annotated type itself.
_TRANSPARENT_WRAPPERS = frozenset({"Optional", "Annotated", "ClassVar", "Final"})


@dataclass(frozen=True)
class SdkClass:
    """One SDK class in the manifest's ``types`` section."""

    bases: tuple[str, ...] = ()
    """Qualified names of its bases that are themselves in the section."""

    attributes: Mapping[str, str] = field(default_factory=dict)
    """Attribute name -> qualified class, for attributes typed as a class in the
    section."""


def module_matches(import_mod: str, entry_module: str) -> bool:
    """Whether a symbol defined in *entry_module* is reachable via *import_mod*.

    The same rule B001 uses for imports: the exact module, or a submodule of it
    (a parent package re-exporting it).
    """
    return entry_module == import_mod or entry_module.startswith(import_mod + ".")


def unwrap_annotation(expr: ast.expr | None) -> ast.expr | None:
    """The class expression an annotation names, or ``None`` if it names none.

    Strips ``X | None``, ``Optional[X]``, ``Union[X, None]``,
    ``Annotated[X, ...]``, ``ClassVar[X]`` / ``Final[X]`` and string quoting.
    A generic subscript ``Foo[T]`` unwraps to ``Foo``; an ``X | Y`` union of
    two real types names no single class.
    """
    if expr is None:
        return None
    if isinstance(expr, ast.Constant) and isinstance(expr.value, str):
        try:
            parsed = ast.parse(expr.value, mode="eval").body
        except SyntaxError:
            return None
        return unwrap_annotation(parsed)
    if isinstance(expr, ast.BinOp) and isinstance(expr.op, ast.BitOr):
        return _single_non_none([expr.left, expr.right])
    if isinstance(expr, ast.Subscript):
        head = _tail_name(expr.value)
        args = (
            list(expr.slice.elts) if isinstance(expr.slice, ast.Tuple) else [expr.slice]
        )
        if head in _TRANSPARENT_WRAPPERS:
            return unwrap_annotation(args[0]) if args else None
        if head == "Union":
            return _single_non_none(args)
        return unwrap_annotation(expr.value)
    if isinstance(expr, (ast.Name, ast.Attribute)):
        return expr
    return None


def _single_non_none(parts: list[ast.expr]) -> ast.expr | None:
    """The one union member that is not ``None``, or ``None`` if not exactly one."""
    flat: list[ast.expr] = []
    for part in parts:
        if isinstance(part, ast.BinOp) and isinstance(part.op, ast.BitOr):
            flat.extend([part.left, part.right])
        else:
            flat.append(part)
    real = [p for p in flat if not (isinstance(p, ast.Constant) and p.value is None)]
    return unwrap_annotation(real[0]) if len(real) == 1 else None


def _tail_name(expr: ast.expr) -> str | None:
    if isinstance(expr, ast.Name):
        return expr.id
    if isinstance(expr, ast.Attribute):
        return expr.attr
    return None


def import_from_base(node: ast.ImportFrom, package: list[str]) -> str:
    """The absolute dotted module a ``from ... import`` reads from.

    A relative import resolves against *package*, the importing module's
    package parts; one that climbs above it resolves to ``""``, which matches
    nothing.
    """
    base = node.module or ""
    if not node.level:
        return base
    up = node.level - 1
    if up > len(package):
        return ""
    return ".".join([*package[: len(package) - up], *([base] if base else [])])


@dataclass
class _Module:
    name: str
    package: list[str]
    tree: ast.Module
    classes: dict[str, ast.ClassDef] = field(default_factory=dict)
    functions: dict[str, ast.FunctionDef | ast.AsyncFunctionDef] = field(
        default_factory=dict
    )
    from_imports: dict[str, tuple[str, str]] = field(default_factory=dict)
    module_aliases: dict[str, str] = field(default_factory=dict)


def _index(name: str, tree: ast.Module, is_package: bool) -> _Module:
    parts = name.split(".")
    mod = _Module(name=name, package=parts if is_package else parts[:-1], tree=tree)
    for node in tree.body:
        if isinstance(node, ast.ClassDef):
            mod.classes[node.name] = node
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            mod.functions[node.name] = node
    # ast.walk: imports under ``if TYPE_CHECKING:`` are how annotations name
    # their classes, so they count.
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            base = import_from_base(node, mod.package)
            for alias in node.names:
                mod.from_imports[alias.asname or alias.name] = (base, alias.name)
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.asname:
                    mod.module_aliases[alias.asname] = alias.name
    return mod


class _Resolver:
    def __init__(self, modules: dict[str, _Module]) -> None:
        self.modules = modules
        self.by_name: dict[str, list[str]] = {}
        for mod in modules.values():
            for cls in mod.classes:
                self.by_name.setdefault(cls, []).append(f"{mod.name}.{cls}")

    def _lookup(self, import_mod: str, name: str) -> str | None:
        hits = [
            q
            for q in self.by_name.get(name, ())
            if module_matches(import_mod, q.rpartition(".")[0])
        ]
        return hits[0] if len(hits) == 1 else None

    def resolve(self, mod: _Module, expr: ast.expr | None) -> str | None:
        """Qualified SDK class *expr* names inside *mod*, or ``None``."""
        expr = unwrap_annotation(expr)
        if isinstance(expr, ast.Name):
            if expr.id in mod.classes:
                return f"{mod.name}.{expr.id}"
            if expr.id in mod.from_imports:
                base, attr = mod.from_imports[expr.id]
                return self._lookup(base, attr) if base else None
            return None
        if isinstance(expr, ast.Attribute) and isinstance(expr.value, ast.Name):
            alias = expr.value.id
            if alias in mod.module_aliases:
                return self._lookup(mod.module_aliases[alias], expr.attr)
            if alias in mod.from_imports:
                base, attr = mod.from_imports[alias]
                return self._lookup(f"{base}.{attr}" if base else attr, expr.attr)
        return None


def _is_property(node: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    return any(
        _tail_name(d) in ("property", "cached_property") for d in node.decorator_list
    )


def _attribute_annotations(cls: ast.ClassDef) -> Iterable[tuple[str, ast.expr]]:
    """``(name, annotation)`` for each typed attribute *cls* declares."""
    for stmt in cls.body:
        if isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
            yield stmt.target.id, stmt.annotation
        elif isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if _is_property(stmt) and stmt.returns is not None:
                yield stmt.name, stmt.returns
            for node in ast.walk(stmt):
                if (
                    isinstance(node, ast.AnnAssign)
                    and isinstance(node.target, ast.Attribute)
                    and isinstance(node.target.value, ast.Name)
                    and node.target.value.id == "self"
                ):
                    yield node.target.attr, node.annotation


def _class_types(
    indexed: Mapping[str, _Module], resolver: _Resolver
) -> tuple[dict[str, set[str]], dict[str, dict[str, str]]]:
    """Every SDK class's resolved bases and public typed attributes."""
    bases: dict[str, set[str]] = {}
    attrs: dict[str, dict[str, str]] = {}
    for mod in indexed.values():
        for cls_name, cls in mod.classes.items():
            q = f"{mod.name}.{cls_name}"
            bases[q] = {
                r for b in cls.bases if (r := resolver.resolve(mod, b)) is not None
            }
            typed: dict[str, str] = {}
            for attr, annotation in _attribute_annotations(cls):
                r = None if attr.startswith("_") else resolver.resolve(mod, annotation)
                if r is not None:
                    typed.setdefault(attr, r)
            attrs[q] = typed
    return bases, attrs


def _leads_to_owner(
    bases: Mapping[str, set[str]],
    attrs: Mapping[str, dict[str, str]],
    owners: Iterable[str],
) -> set[str]:
    """The owners, plus every class whose base or attribute is kept, to a fixpoint."""
    kept = {o for o in owners if o in bases}
    changed = True
    while changed:
        grown = {
            q
            for q in bases
            if q not in kept
            and (bases[q] & kept or kept.intersection(attrs[q].values()))
        }
        kept |= grown
        changed = bool(grown)
    return kept


def build_sdk_types(
    modules: Mapping[str, tuple[ast.Module, bool]], owners: Iterable[str]
) -> tuple[dict[str, SdkClass], dict[str, str]]:
    """Build the manifest's ``types`` section from parsed SDK *modules*.

    *modules* maps a dotted module name to ``(tree, is_package)``; *owners* are
    the qualified classes that own a deprecated method.  Returns
    ``(classes, functions)``, both sorted by key.
    """
    indexed = {name: _index(name, tree, pkg) for name, (tree, pkg) in modules.items()}
    resolver = _Resolver(indexed)
    bases, attrs = _class_types(indexed, resolver)
    kept = _leads_to_owner(bases, attrs, owners)
    classes = {
        q: SdkClass(
            bases=tuple(sorted(bases[q] & kept)),
            attributes={a: t for a, t in sorted(attrs[q].items()) if t in kept},
        )
        for q in sorted(kept)
    }
    functions = {
        f"{mod.name}.{fn_name}": r
        for mod in indexed.values()
        for fn_name, fn in mod.functions.items()
        if not fn_name.startswith("_")
        and (r := resolver.resolve(mod, fn.returns)) in kept
    }
    return classes, dict(sorted(functions.items()))
