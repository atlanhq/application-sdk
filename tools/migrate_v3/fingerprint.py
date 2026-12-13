"""F3: Connector type classification by scanning for v2 / v3 class hierarchy patterns.

Scans Python files (excluding tests) in a directory for characteristic import
and inheritance patterns to determine the connector type without executing code.

Usage::

    from tools.migrate_v3.fingerprint import fingerprint_connector
    result = fingerprint_connector(Path("../my-connector/src"))
    print(result.connector_type)  # "sql_metadata" | "incremental_sql" | "sql_query" | "custom"
    print(result.confidence)      # 0.0–1.0
    print(result.evidence)        # list of human-readable evidence strings
"""

from __future__ import annotations

import ast
import io
import re
import tokenize
from dataclasses import dataclass, field
from pathlib import Path

from application_sdk.observability import get_logger
from tools.migrate_v3 import iter_py_files
from tools.migrate_v3.check_migration import _is_test_path
from tools.migrate_v3.contract_mapping import V2_CLASS_TO_CONNECTOR_TYPE

logger = get_logger(__name__)


def _blank_tokens(text: str, token_types: frozenset[int]) -> tuple[str, bool]:
    """Blank out tokens of the given type(s) so regexes only match real code.

    Uses the tokenizer (not naive character splitting) so e.g. a ``#`` inside
    a string literal, or a class name mentioned inside a string, is handled
    precisely rather than by guesswork. Returns ``(text, True)`` on success.
    On a file that doesn't tokenize cleanly (e.g. a syntax error introduced
    mid-migration), returns ``(text, False)`` with the ORIGINAL, unblanked
    text — callers of the higher-risk "already migrated" check must treat
    that as "could not verify" and skip the file rather than scan raw text,
    or an untokenizable file with a stray TODO comment / docstring mentioning
    a v3 class name would silently reproduce the false positive this exists
    to prevent.
    """
    try:
        tokens = list(tokenize.generate_tokens(io.StringIO(text).readline))
    except (tokenize.TokenError, SyntaxError, IndentationError) as e:
        logger.debug("Token-blanking fell back to raw text: %s", e, exc_info=True)
        return text, False

    # Map (row, col) -> absolute string index via each line's starting
    # offset, then blank by absolute character range. This handles a
    # single-line or multiline token identically, with no special-casing:
    # a newline character inside a blanked span is left untouched either
    # way, so line count (and re.MULTILINE's ``^`` anchors) never shifts.
    lines = text.splitlines(keepends=True)
    line_start = [0] * (len(lines) + 1)
    for i, line in enumerate(lines):
        line_start[i + 1] = line_start[i] + len(line)

    out = list(text)
    for tok in tokens:
        if tok.type not in token_types:
            continue
        (srow, scol), (erow, ecol) = tok.start, tok.end
        start = line_start[srow - 1] + scol
        end = line_start[erow - 1] + ecol
        for i in range(start, end):
            if out[i] not in ("\n", "\r"):
                out[i] = " "
    return "".join(out), True


def _strip_comments(text: str) -> tuple[str, bool]:
    """Blank ``#`` comments only. Used for the priority 1-4 checks, where a
    false match on stray v2-pattern prose is safe-by-default (it only makes
    the tool treat an already-migrated file as needing more work, never the
    reverse)."""
    return _blank_tokens(text, frozenset({tokenize.COMMENT}))


def _strip_comments_and_strings(text: str) -> tuple[str, bool]:
    """Blank ``#`` comments AND string/docstring literals. Used only for the
    priority 5 "already migrated" check: a real base class in
    ``class X(Base):`` can never legitimately be a string literal, so
    blanking string content cannot hide a genuine v3 subclass declaration —
    but it does close the case a bare comment-strip misses, where a
    docstring quotes an actual code example (e.g. ``class X(SqlMetadataExtractor):
    pass``) as documentation. That is exactly the shape this toolchain's own
    upgrade-guide-style snippets take, so it is not a hypothetical input."""
    return _blank_tokens(text, frozenset({tokenize.COMMENT, tokenize.STRING}))


# ---------------------------------------------------------------------------
# Detection patterns (priority order matches the detection rules)
# ---------------------------------------------------------------------------

# Priorities 1-4 are built from ``V2_CLASS_TO_CONNECTOR_TYPE`` so a v2 base
# added there is detected here too. The application-level class is split out
# into its own, lower-confidence priority.
_V2_APP_CLASS = "BaseSQLMetadataExtractionApplication"


def _v2_pattern(connector_type: str) -> re.Pattern[str]:
    names = sorted(
        name
        for name, kind in V2_CLASS_TO_CONNECTOR_TYPE.items()
        if kind == connector_type and name != _V2_APP_CLASS
    )
    return re.compile(r"\b(?:" + "|".join(map(re.escape, names)) + r")\b")


# Priority 1 — must test before sql_metadata patterns because incremental
# connectors ALSO inherit from SQL metadata classes.
_RE_INCREMENTAL = _v2_pattern("incremental_sql")

# Priority 2
_RE_SQL_METADATA_V2 = _v2_pattern("sql_metadata")

# Priority 3
_RE_SQL_QUERY_V2 = _v2_pattern("sql_query")

# Priority 4 — application-level class (lower confidence)
_RE_SQL_METADATA_APP = re.compile(r"\b" + _V2_APP_CLASS + r"\b")


# Priority 5 — already-migrated v3 patterns.
#
# Unlike priorities 1-4 (which only ever appear in real import/inheritance
# code in practice), a bare v3 class name is exactly the vocabulary this
# toolchain's own generated prose uses — rewrite_imports.py's TODO comments
# name v3 classes as suggestions, and MIGRATION_PROMPT.md-derived docstrings
# can too. Comment-stripping (see _strip_comments) closes the `#`-comment
# form of that, but a plain string literal or docstring tokenizes as STRING,
# not COMMENT, so a bare substring search is still foolable by prose living
# in a docstring. Requiring the class name to appear either (a) in a real
# class-inheritance clause or (b) in a real import statement — the same
# convention check_migration.py's _RE_APP_SUBCLASS already uses for its own
# subclass check — means the match can only fire on code a human or codemod
# actually wrote to use the class, not on documentation that merely mentions
# it. re.DOTALL lets \s*/.*  span a multiline class signature or import.
# Two separately-flagged patterns per class, checked via _has_real_reference
# below — NOT one combined pattern. A single regex spanning both forms under
# re.DOTALL lets the import alternative's ".+" swallow newlines too, so a
# harmless "import os" earlier in the file plus an unrelated docstring
# mentioning the class name much later would satisfy the whole alternation
# in one greedy-then-backtrack match (verified empirically). Splitting keeps
# DOTALL scoped to the multiline class-signature case only; the import-line
# case stays single-line by omitting DOTALL there.
def _subclass_pattern(class_name: str) -> re.Pattern[str]:
    return re.compile(r"class\s+\w+\s*\([^)]*\b" + class_name + r"\b[^)]*\)", re.DOTALL)


def _import_pattern(class_name: str) -> re.Pattern[str]:
    return re.compile(
        r"^\s*(?:from\s+\S+\s+import\s+.*|import\s+.*)\b" + class_name + r"\b",
        re.MULTILINE,
    )


def _has_real_reference(
    text: str, subclass_re: re.Pattern[str], import_re: re.Pattern[str]
) -> bool:
    """True if *class_name* appears in actual inheritance or import syntax.

    Deliberately NOT a bare substring/word-boundary search — see the module
    note above priority 5 for why prose (a TODO comment or a docstring) must
    not count as evidence a connector already extends a v3 base class.
    """
    return bool(subclass_re.search(text) or import_re.search(text))


# v3 base → the connector type a connector extending it already is, checked
# in this order (the first hit wins). Every base is one of the SDK App-family
# bases (``tools.migrate_v3.SDK_APP_BASE_NAMES``, held by a test). ``SqlApp``
# is where §2a and §2c of MIGRATION_PROMPT.md land, so it reads as SQL
# metadata; the deprecated templates still count, for apps migrated before
# SqlApp existed. ``App`` and ``BaseMetadataExtractor`` carry no connector
# type, so they stay "custom".
_V3_BASE_CONNECTOR_TYPES: tuple[tuple[str, str], ...] = (
    ("IncrementalSqlMetadataExtractor", "incremental_sql"),
    ("SqlMetadataExtractor", "sql_metadata"),
    ("SqlQueryExtractor", "sql_query"),
    ("SqlApp", "sql_metadata"),
)
_V3_BASE_PATTERNS: tuple[tuple[str, str, re.Pattern[str], re.Pattern[str]], ...] = (
    tuple(
        (base, kind, _subclass_pattern(base), _import_pattern(base))
        for base, kind in _V3_BASE_CONNECTOR_TYPES
    )
)


# ---------------------------------------------------------------------------
# Result type
# ---------------------------------------------------------------------------


@dataclass
class FingerprintResult:
    connector_type: str  # "sql_metadata" | "incremental_sql" | "sql_query" | "custom"
    confidence: float  # 0.0–1.0
    evidence: list[str] = field(default_factory=list)
    already_migrated: bool = False
    # Every v2 connector type seen anywhere in the tree, in priority order.
    # ``connector_type`` is only the first of these; a metadata+query app has
    # ``["sql_metadata", "sql_query"]``.
    connector_types: list[str] = field(default_factory=list)
    # File path (POSIX, relative to the scanned root) → the connector types of
    # the classes that file defines, resolved from each class's v2 base
    # (directly or through a local subclass chain). Files that define no such
    # class are absent.
    file_connector_types: dict[str, list[str]] = field(default_factory=dict)


# ---------------------------------------------------------------------------
# Per-class resolution
# ---------------------------------------------------------------------------

# Order a file's types the same way the app-level priority rules do.
_TYPE_PRIORITY: tuple[str, ...] = ("incremental_sql", "sql_metadata", "sql_query")


def _base_name(expr: ast.expr) -> str | None:
    """``Foo`` for ``class X(Foo)``, ``Foo`` for ``class X(mod.Foo)``."""
    if isinstance(expr, ast.Name):
        return expr.id
    if isinstance(expr, ast.Attribute):
        return expr.attr
    if isinstance(expr, ast.Subscript):  # Generic[T]-style base
        return _base_name(expr.value)
    return None


# A class is identified by the file that defines it and its name, so two
# files that each define e.g. ``Activities`` on different v2 bases stay apart.
_ClassKey = tuple[str, str]


@dataclass
class _ParsedFile:
    # class name → names of its bases (a name defined twice is merged)
    classes: dict[str, set[str]] = field(default_factory=dict)
    # local name → (module candidate paths, name in that module)
    imports: dict[str, tuple[tuple[str, ...], str]] = field(default_factory=dict)


def _module_paths(rel: str, module: str | None, level: int) -> tuple[str, ...]:
    """Relative paths that ``from <level dots><module> import ...`` in *rel*
    could name: ``pkg/mod.py`` or ``pkg/mod/__init__.py``."""
    parts = module.split(".") if module else []
    if level:
        package = rel.split("/")[:-1]
        if level > 1:
            package = package[: -(level - 1)] if level - 1 <= len(package) else []
        parts = package + parts
    if not parts:
        return ()
    stem = "/".join(parts)
    return (f"{stem}.py", f"{stem}/__init__.py")


def _parse_file(rel: str, tree: ast.Module) -> _ParsedFile:
    parsed = _ParsedFile()
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef):
            bases = parsed.classes.setdefault(node.name, set())
            for base in node.bases:
                base_name = _base_name(base)
                if base_name is not None:
                    bases.add(base_name)
        elif isinstance(node, ast.ImportFrom):
            paths = _module_paths(rel, node.module, node.level)
            for alias in node.names:
                parsed.imports[alias.asname or alias.name] = (paths, alias.name)
    return parsed


def _find_module_file(
    paths: tuple[str, ...], files: dict[str, _ParsedFile]
) -> str | None:
    """The scanned file a module path names. An absolute import is matched as
    a path suffix, since the scan root may sit above or below the package
    root (``src/`` layouts)."""
    for rel in files:
        for path in paths:
            if rel == path or rel.endswith("/" + path):
                return rel
    return None


def _resolve_base(
    rel: str,
    name: str,
    base: str,
    files: dict[str, _ParsedFile],
    definers: dict[str, list[str]],
) -> _ClassKey | None:
    """The local class that *base*, written in class *name* of file *rel*,
    refers to: a class of the same file, then the class an import names,
    then the only class of that name anywhere in the tree."""
    parsed = files[rel]
    if base != name and base in parsed.classes:
        return (rel, base)
    imported = parsed.imports.get(base)
    if imported is not None:
        paths, original = imported
        target = _find_module_file(paths, files)
        if target is not None and original in files[target].classes:
            return (target, original)
    candidates = [f for f in definers.get(base, []) if (f, base) != (rel, name)]
    if len(candidates) == 1:
        return (candidates[0], base)
    return None


def _resolve_class_types(
    files: dict[str, _ParsedFile],
) -> dict[_ClassKey, frozenset[str]]:
    """Resolve each locally defined class to the v2 connector types it extends.

    A class whose base is a v2 template class takes that template's type; a
    class whose base is another local class takes that class's types.
    """
    definers: dict[str, list[str]] = {}
    for rel, parsed in files.items():
        for name in parsed.classes:
            definers.setdefault(name, []).append(rel)

    resolved: dict[_ClassKey, frozenset[str]] = {}

    def visit(key: _ClassKey, seen: frozenset[_ClassKey]) -> frozenset[str]:
        if key in resolved:
            return resolved[key]
        rel, name = key
        types: set[str] = set()
        for base in files[rel].classes[name]:
            v2_type = V2_CLASS_TO_CONNECTOR_TYPE.get(base)
            if v2_type is not None:
                types.add(v2_type)
                continue
            target = _resolve_base(rel, name, base, files, definers)
            if target is not None and target not in seen:
                types |= visit(target, seen | {target})
        resolved[key] = frozenset(types)
        return resolved[key]

    for rel, parsed in files.items():
        for name in parsed.classes:
            visit((rel, name), frozenset({(rel, name)}))
    return resolved


def _file_connector_types(sources: dict[str, str]) -> dict[str, list[str]]:
    """Map each file to the connector types of the classes it defines.

    *sources* maps a relative path to the file's source text. A file that
    does not parse is left out: the codemods cannot rewrite it either.
    """
    files: dict[str, _ParsedFile] = {}
    for rel, text in sources.items():
        try:
            tree = ast.parse(text)
        except (SyntaxError, ValueError) as e:
            logger.debug("Skipping unparseable file %s: %s", rel, e, exc_info=True)
            continue
        files[rel] = _parse_file(rel, tree)

    class_types = _resolve_class_types(files)
    result: dict[str, list[str]] = {}
    for rel, parsed in files.items():
        found: set[str] = set()
        for name in parsed.classes:
            found |= class_types[(rel, name)]
        if found:
            result[rel] = [t for t in _TYPE_PRIORITY if t in found]
    return result


# ---------------------------------------------------------------------------
# Scanner
# ---------------------------------------------------------------------------


def fingerprint_connector(root: Path) -> FingerprintResult:
    """Scan Python files under *root* to detect connector type.

    Test files are excluded.  Returns a :class:`FingerprintResult` indicating
    the most likely connector type.
    """
    py_files = iter_py_files(root)
    scan_root = root if root.is_dir() else root.parent

    evidence: list[str] = []
    has_incremental = False
    has_sql_metadata_v2 = False
    has_sql_query_v2 = False
    has_sql_metadata_app = False

    already_migrated_type: str | None = None
    already_migrated_evidence: list[str] = []
    sources: dict[str, str] = {}

    for path in py_files:
        if _is_test_path(path, root=scan_root):
            continue

        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as e:
            logger.warning("Skipping unreadable file %s: %s", path, e, exc_info=True)
            continue

        raw_text = text

        # Comments (including TODOs this same toolchain's rewrite_imports.py
        # inserts, e.g. "# TODO(upgrade-v3): ... SqlMetadataExtractor ...")
        # must not feed the priority 1-4 regexes below. A false match on
        # stray v2-pattern prose here is safe-by-default (see _strip_comments
        # docstring), so priorities 1-4 use this comment-only strip even if
        # it fails to tokenize (falls back to raw_text).
        text, _ = _strip_comments(raw_text)

        # Priority 5 ("already migrated") is the dangerous direction — a
        # false positive here silently skips a connector that still needs
        # migrating. It gets the stricter strip (comments AND strings, so a
        # docstring code example can't pass as a real subclass either) and,
        # per _blank_tokens' contract, is skipped entirely (stripped5_ok
        # gate below) rather than falling back to unblanked raw_text on a
        # tokenize failure.
        text5, stripped5_ok = _strip_comments_and_strings(raw_text)

        try:
            rel_path = path.relative_to(scan_root)
        except ValueError as e:
            logger.debug(
                "Path %s not under scan root %s; using basename: %s",
                path,
                scan_root,
                e,
                exc_info=True,
            )
            rel_path = Path(path.name)
        # Evidence keeps the native separator; per-file keys are POSIX, to
        # match the relative paths run_codemods reports.
        rel = str(rel_path)
        sources[rel_path.as_posix()] = raw_text

        # Priority 1
        if _RE_INCREMENTAL.search(text):
            has_incremental = True
            evidence.append(
                f"{rel}: references IncrementalSQLMetadataExtractionWorkflow/Activities"
            )

        # Priority 2
        if _RE_SQL_METADATA_V2.search(text):
            has_sql_metadata_v2 = True
            evidence.append(
                f"{rel}: references BaseSQLMetadataExtractionWorkflow/Activities"
            )

        # Priority 3
        if _RE_SQL_QUERY_V2.search(text):
            has_sql_query_v2 = True
            evidence.append(f"{rel}: references SQLQueryExtractionWorkflow/Activities")

        # Priority 4
        if _RE_SQL_METADATA_APP.search(text):
            has_sql_metadata_app = True
            evidence.append(f"{rel}: references BaseSQLMetadataExtractionApplication")

        # Priority 5 — already migrated. Skipped entirely for a file that
        # could not be safely blanked (see stripped5_ok note above).
        if not stripped5_ok or already_migrated_type is not None:
            continue
        for base, kind, subclass_re, import_re in _V3_BASE_PATTERNS:
            if _has_real_reference(text5, subclass_re, import_re):
                already_migrated_type = kind
                already_migrated_evidence.append(f"{rel}: already uses {base} (v3)")
                break

    file_types = _file_connector_types(sources)
    seen_types = [
        kind
        for kind, seen in (
            ("incremental_sql", has_incremental),
            ("sql_metadata", has_sql_metadata_v2 or has_sql_metadata_app),
            ("sql_query", has_sql_query_v2),
        )
        if seen
    ]

    # Apply priority rules (highest-confidence first).
    if has_incremental:
        return FingerprintResult(
            connector_type="incremental_sql",
            confidence=1.0,
            evidence=evidence,
            connector_types=seen_types,
            file_connector_types=file_types,
        )
    if has_sql_metadata_v2:
        return FingerprintResult(
            connector_type="sql_metadata",
            confidence=1.0,
            evidence=evidence,
            connector_types=seen_types,
            file_connector_types=file_types,
        )
    if has_sql_query_v2:
        return FingerprintResult(
            connector_type="sql_query",
            confidence=1.0,
            evidence=evidence,
            connector_types=seen_types,
            file_connector_types=file_types,
        )
    if has_sql_metadata_app:
        return FingerprintResult(
            connector_type="sql_metadata",
            confidence=0.9,
            evidence=evidence,
            connector_types=seen_types,
            file_connector_types=file_types,
        )
    if already_migrated_type is not None:
        return FingerprintResult(
            connector_type=already_migrated_type,
            confidence=1.0,
            evidence=already_migrated_evidence,
            already_migrated=True,
        )

    return FingerprintResult(
        connector_type="custom",
        confidence=0.5,
        evidence=["No recognizable v2 or v3 base class found"],
    )
