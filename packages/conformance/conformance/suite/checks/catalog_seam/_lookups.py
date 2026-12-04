"""P071 CatalogLookupOutsideJoeStar and P072 JoeStarInternalImport.

P071 is a heuristic in the shape of P019: a file-level gate (the file imports a
reader) plus a static marker of a lookup.  Three markers:

* connection cache — SQL text reading the cache's ``entities`` table
  (``SELECT ... FROM entities``) in a file importing ``sqlite3`` or ``duckdb``.
  Writing a cache (``CREATE TABLE entities``, ``INSERT INTO entities``) has no
  ``FROM entities`` and stays silent.
* publish cache — a path naming ``publish-cache`` (``.../publish-cache-v2/...``,
  or the bare ``"publish-cache-v2"`` segment) in a file importing a reader.  Prose
  that mentions the cache (a log message) has no path and stays silent.
* ``gold.assets`` — named as ``"gold.assets"`` or ``("gold", "assets")``, and
  only when the file also filters by an asset's name: a ``pyiceberg``
  ``EqualTo`` / ``In`` / ``StartsWith`` whose column (first argument or
  ``term=``, bare or wrapped in ``Reference``) is a name column, or SQL
  comparing ``asset_qualified_name`` / ``asset_name`` with ``=``, ``IN`` or
  ``LIKE``.  A scan filtered by type, status, GUID or connection is not a lookup
  by partial information and stays silent.

Docstrings are not markers.  A marker built entirely at runtime is an accepted
false negative.
"""

from __future__ import annotations

import ast
import re

from conformance.suite.checks._ast_common import _IgnoreDirective, make_finding
from conformance.suite.schema.findings import Finding

# Modules whose import lets a file read a cache or a lakehouse table.
_READERS: frozenset[str] = frozenset(
    {"sqlite3", "duckdb", "pyarrow", "pandas", "polars", "pyiceberg"}
)
_SQL_READERS: frozenset[str] = frozenset({"sqlite3", "duckdb"})

_ENTITIES_READ = re.compile(r"\bFROM\s+entities\b", re.IGNORECASE)
_PUBLISH_CACHE = re.compile(
    r"publish-cache[\w.-]*/|^/?publish-cache(?:-v\d+)?(?:\.gz)?/?$"
)
_GOLD_ASSETS = re.compile(r"\bgold\.assets\b", re.IGNORECASE)

# pyiceberg row filters that look an asset up by a value, and the columns that name an asset.
_ICEBERG_FILTERS: frozenset[str] = frozenset({"EqualTo", "In", "StartsWith"})
_NAME_COLUMNS: frozenset[str] = frozenset(
    {"asset_qualified_name", "asset_name", "qualified_name", "name"}
)
_SQL_NAME_FILTER = re.compile(
    r"\b(?:asset_qualified_name|asset_name)\s*(?:=|\bIN\b|\bI?LIKE\b)", re.IGNORECASE
)

# JoeStar's public modules; ``joestar`` itself exports the rest (``joestar.__all__``).
_JOESTAR_PUBLIC: frozenset[str] = frozenset({"joestar", "joestar.partials"})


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


def _call_name(node: ast.Call) -> str:
    """The called name: ``EqualTo`` for ``EqualTo(...)`` and ``expressions.EqualTo(...)``."""
    func = node.func
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        return func.attr
    return ""


def _filter_column(node: ast.Call) -> str:
    """The column a ``pyiceberg`` filter call tests: its first argument or ``term=``, unwrapping ``Reference``."""
    term = (
        node.args[0]
        if node.args
        else next((kw.value for kw in node.keywords if kw.arg == "term"), None)
    )
    if isinstance(term, ast.Call) and _call_name(term) == "Reference" and term.args:
        term = term.args[0]
    return _static_str(term) if term is not None else ""


def _names_gold_assets(tree: ast.AST, strings: list[tuple[ast.expr, str]]) -> bool:
    """Whether the file names ``gold.assets``: as a string, or as the tuple ``("gold", "assets")``."""
    if any(_GOLD_ASSETS.search(text) for _, text in strings):
        return True
    for node in ast.walk(tree):
        if isinstance(node, (ast.Tuple, ast.List)) and len(node.elts) == 2:
            if [_static_str(e).lower() for e in node.elts] == ["gold", "assets"]:
                return True
    return False


def _name_filters(tree: ast.AST, strings: list[tuple[ast.expr, str]]) -> list[ast.AST]:
    """Row filters on an asset's name: ``pyiceberg`` filter calls and SQL comparisons."""
    filters: list[ast.AST] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and _call_name(node) in _ICEBERG_FILTERS:
            if _filter_column(node) in _NAME_COLUMNS:
                filters.append(node)
    filters.extend(node for node, text in strings if _SQL_NAME_FILTER.search(text))
    return filters


def _finding(
    filename: str, rule_id: str, node: ast.AST, message: str, directives
) -> Finding:
    return make_finding(
        filename=filename,
        rule_id=rule_id,
        node=node,
        message=message,
        directives=directives,
    )


_P071_FIX = (
    "Resolve through JoeStar instead: build the run's catalog once with joestar.CatalogBuilder and "
    "look up with Catalog.resolve / exact / suffix / find. If this read is not a lookup, or is an "
    "accepted exception, justify it with '# conformance: ignore[P071] <reason>'."
)


def check_p071(
    tree: ast.AST, filename: str, directives: dict[int, _IgnoreDirective]
) -> list[Finding]:
    """Emit P071 for asset lookups in a connection cache, the publish cache or ``gold.assets``."""
    roots = _imported_roots(tree)
    if not roots & _READERS:
        return []
    strings = _strings(tree)
    findings: list[Finding] = []
    for node, text in strings:
        if roots & _SQL_READERS and _ENTITIES_READ.search(text):
            message = "Query of a connection cache's entities table — an asset lookup outside JoeStar. "
            findings.append(
                _finding(filename, "P071", node, message + _P071_FIX, directives)
            )
        elif _PUBLISH_CACHE.search(text):
            message = "Read of the publish cache — an asset lookup outside JoeStar. "
            findings.append(
                _finding(filename, "P071", node, message + _P071_FIX, directives)
            )
    if _names_gold_assets(tree, strings):
        for node in _name_filters(tree, strings):
            message = "gold.assets read filtered by an asset's name — an asset lookup outside JoeStar. "
            findings.append(
                _finding(filename, "P071", node, message + _P071_FIX, directives)
            )
    return findings


def check_p072(
    tree: ast.AST, filename: str, directives: dict[int, _IgnoreDirective]
) -> list[Finding]:
    """Emit P072 for imports of a JoeStar module other than ``joestar`` and ``joestar.partials``."""
    findings: list[Finding] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            modules = [node.module]
        else:
            continue
        for module in modules:
            if module.split(".")[0] == "joestar" and module not in _JOESTAR_PUBLIC:
                message = (
                    f"Import of {module}, a JoeStar internal. The public interface is joestar.__all__ "
                    "(from joestar import Catalog, Hit, ...) and joestar.partials; ask for anything "
                    "missing there. If unavoidable, justify it with '# conformance: ignore[P072] <reason>'."
                )
                findings.append(_finding(filename, "P072", node, message, directives))
    return findings
