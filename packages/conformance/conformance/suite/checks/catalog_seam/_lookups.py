"""P071 CatalogStoreOutsideJoeStar, P072 JoeStarInternalImport and P073 ConnectionCacheReference.

P071 blocks a connector app (``atlan.yaml`` ``type: connector``) reading or
writing the publish cache or ``gold.assets``, and any app querying a connection
cache.  No reader import is needed: naming the store is enough.  Three markers:

* publish cache (connectors only) — any string containing ``publish-cache`` (a path, a prefix, a
  ``.gz`` tarball name, a log message).
* ``gold.assets`` (connectors only) — the string ``gold.assets``, the identifier tuple
  ``("gold", "assets")``, or the two parts held apart as the bare constants
  ``"gold"`` and ``"assets"`` in one file (``load_table((ns, table))``).
* connection cache (temporary, removed with the cache) — SQL text reading the
  cache's ``entities`` table in a file importing ``sqlite3`` or ``duckdb``.
  Writing a cache has no ``FROM entities`` and stays silent.

Docstrings and comments are not markers.  A name built entirely at runtime is
an accepted false negative.

P073 needs no reader import: any string naming the connection cache's object-store
location counts, whether the app reads it, lists its keys or only builds one —
``connection-cache/…`` or ``concache/…`` in a string or f-string, the bare
``"connection-cache"`` / ``"concache"`` constant, or a ``.sqlite`` string in a
file that also names ``connection-cache``.
"""

from __future__ import annotations

import ast
import re

from conformance.suite.checks._ast_common import _IgnoreDirective, make_finding
from conformance.suite.schema.findings import Finding

_SQL_READERS: frozenset[str] = frozenset({"sqlite3", "duckdb"})

_ENTITIES_READ = re.compile(r"\bFROM\s+entities\b", re.IGNORECASE)
_PUBLISH_CACHE = re.compile(r"publish-cache", re.IGNORECASE)
_CACHE_WORD = re.compile(r"connection-cache|concache", re.IGNORECASE)
# A variable or attribute naming the cache, e.g. `CONNECTION_CACHE_ROOT`, `self.concache_prefix`.
_CACHE_IDENTIFIER = re.compile(r"conn(?:ection)?_?cache|concache", re.IGNORECASE)
_GOLD_ASSETS = re.compile(r"\bgold\.assets\b", re.IGNORECASE)

# JoeStar's public modules, and the names ``joestar.__all__`` exports.  ``from joestar
# import snapshot`` imports a submodule, so a name outside ``__all__`` is an internal too.
_JOESTAR_PUBLIC: frozenset[str] = frozenset({"joestar", "joestar.partials"})
_JOESTAR_EXPORTS: frozenset[str] = frozenset(
    {
        "Catalog",
        "CatalogBuilder",
        "CatalogScope",
        "fetch_snapshot",
        "Hit",
        "Miss",
        "MissReason",
        "Outcome",
        "LookupCounts",
        "ROUTINE_TYPES",
        "fold",
        "partials",
    }
)


def _static_str(expr: ast.expr) -> str:
    """The static text of a string constant, an f-string's literal parts, or a ``+`` of them."""
    if isinstance(expr, ast.Constant):
        return expr.value if isinstance(expr.value, str) else ""
    if isinstance(expr, ast.JoinedStr):
        return "".join(
            part.value
            for part in expr.values
            if isinstance(part, ast.Constant) and isinstance(part.value, str)
        )
    if isinstance(expr, ast.BinOp) and isinstance(expr.op, ast.Add):
        return _static_str(expr.left) + _static_str(expr.right)
    return ""


def _imported_roots(tree: ast.AST) -> set[str]:
    """Top-level names of every module the file imports (``pyarrow.parquet`` → ``pyarrow``)."""
    roots: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            roots.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            roots.add(node.module.split(".")[0])
    return roots


def _strings(tree: ast.AST) -> list[tuple[ast.expr, str]]:
    """Each outermost string expression and its static text (an f-string once, not per part).

    A string standing alone as a statement — a docstring — is prose, not a marker.
    """
    inner: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.JoinedStr):
            inner.update(id(part) for part in node.values)
        elif isinstance(node, ast.Expr) and isinstance(
            node.value, (ast.Constant, ast.JoinedStr)
        ):
            inner.add(id(node.value))
    found = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.Constant, ast.JoinedStr)) and id(node) not in inner:
            text = _static_str(node)
            if text:
                found.append((node, text))
    return found


def _gold_assets_nodes(
    tree: ast.AST, strings: list[tuple[ast.expr, str]]
) -> list[ast.AST]:
    """Nodes naming ``gold.assets``: the string, the ``("gold", "assets")`` tuple, or a split ``"gold"`` constant."""
    nodes: list[ast.AST] = [node for node, text in strings if _GOLD_ASSETS.search(text)]
    in_tuple: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Tuple, ast.List)) and len(node.elts) == 2:
            if [_static_str(e).lower() for e in node.elts] == ["gold", "assets"]:
                nodes.append(node)
                in_tuple.update(id(e) for e in node.elts)
    bare = {
        id(node): text.lower() for node, text in strings if id(node) not in in_tuple
    }
    if "assets" in bare.values():
        nodes.extend(node for node, _ in strings if bare.get(id(node)) == "gold")
    return nodes


_P071_FIX = (
    "No app reads or writes the publish cache or gold.assets: resolve assets through JoeStar "
    "(joestar.CatalogBuilder, then Catalog.resolve / exact / suffix / find). The app that owns a "
    "store records each reference with '# conformance: ignore[P071] <reason>'."
)


def _p071(
    filename: str, node: ast.AST, what: str, directives: dict[int, _IgnoreDirective]
) -> Finding:
    """One P071 finding for *node*, naming the store it touches."""
    return make_finding(
        filename=filename,
        rule_id="P071",
        node=node,
        message=f"{what} outside JoeStar. {_P071_FIX}",
        directives=directives,
    )


def check_p071(
    tree: ast.AST,
    filename: str,
    directives: dict[int, _IgnoreDirective],
    *,
    connector: bool,
) -> list[Finding]:
    """Emit P071 for connection-cache queries in any app, and, in a connector, any reference to the publish cache or ``gold.assets``.

    System and field apps (analytics, exports) may read the lakehouse and publish state; connectors may not.
    """
    sql_reader = bool(_imported_roots(tree) & _SQL_READERS)
    strings = _strings(tree)
    findings: list[Finding] = []
    for node, text in strings:
        if connector and _PUBLISH_CACHE.search(text):
            findings.append(
                _p071(filename, node, "Reference to the publish cache", directives)
            )
        elif sql_reader and _ENTITIES_READ.search(text):
            findings.append(
                _p071(
                    filename,
                    node,
                    "Query of a connection cache's entities table",
                    directives,
                )
            )
    if connector:
        findings.extend(
            _p071(filename, node, "Reference to gold.assets", directives)
            for node in _gold_assets_nodes(tree, strings)
        )
    return findings


def check_p072(
    tree: ast.AST, filename: str, directives: dict[int, _IgnoreDirective]
) -> list[Finding]:
    """Emit P072 for each import of a JoeStar internal: a module other than ``joestar.partials``, or a name outside ``joestar.__all__``."""
    findings: list[Finding] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            internals = [
                alias.name
                for alias in node.names
                if alias.name.split(".")[0] == "joestar"
                and alias.name not in _JOESTAR_PUBLIC
            ]
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            if node.module == "joestar":
                internals = [
                    f"joestar.{alias.name}"
                    for alias in node.names
                    if alias.name != "*" and alias.name not in _JOESTAR_EXPORTS
                ]
            elif (
                node.module.split(".")[0] == "joestar"
                and node.module not in _JOESTAR_PUBLIC
            ):
                internals = [node.module]
            else:
                continue
        else:
            continue
        for internal in internals:
            message = (
                f"Import of {internal}, a JoeStar internal. The public interface is joestar.__all__ "
                "(from joestar import Catalog, Hit, ...) and joestar.partials; ask for anything "
                "missing there. If unavoidable, justify it with '# conformance: ignore[P072] <reason>'."
            )
            findings.append(
                make_finding(
                    filename=filename,
                    rule_id="P072",
                    node=node,
                    message=message,
                    directives=directives,
                )
            )
    return findings


_P073_MESSAGE = (
    "Reference to the connection cache (`connection-cache`). No app reads the connection cache "
    "itself; it is being retired: resolve assets through JoeStar (`joestar.CatalogBuilder` / `Catalog`), "
    "and take connection names or IDs from the app's own configuration, not from the cache's keys. "
    "If unavoidable, justify it with '# conformance: ignore[P073] <reason>'."
)


def _interpolates_cache(node: ast.expr) -> bool:
    """Whether an f-string interpolates a name for the cache: `f"{CONNECTION_CACHE_ROOT}/{qn}.sqlite"`."""
    if not isinstance(node, ast.JoinedStr):
        return False
    static = "".join(
        part.value
        for part in node.values
        if isinstance(part, ast.Constant) and isinstance(part.value, str)
    )
    if "/" not in static and ".sqlite" not in static:
        return False
    for part in node.values:
        if isinstance(part, ast.FormattedValue):
            for inner in ast.walk(part.value):
                name = (
                    inner.id
                    if isinstance(inner, ast.Name)
                    else inner.attr
                    if isinstance(inner, ast.Attribute)
                    else ""
                )
                if _CACHE_IDENTIFIER.search(name):
                    return True
    return False


def check_p073(
    tree: ast.AST, filename: str, directives: dict[int, _IgnoreDirective]
) -> list[Finding]:
    """Emit P073 once per string that names the connection cache (`connection-cache`, `concache`), read or not."""
    findings: list[Finding] = []
    for node, text in _strings(tree):
        if _CACHE_WORD.search(text) or _interpolates_cache(node):
            findings.append(
                make_finding(
                    filename=filename,
                    rule_id="P073",
                    node=node,
                    message=_P073_MESSAGE,
                    directives=directives,
                )
            )
    return findings
