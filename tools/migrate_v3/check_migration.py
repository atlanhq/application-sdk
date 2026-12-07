# conformance: ignore[L002] stdlib logging on purpose: certify runs this checker against an app checkout without the SDK installed (FND-4675), so get_logger is not importable here.
"""
Validates that a connector has been fully migrated to v3.

Performs static analysis with ``re`` / ``pathlib`` — no imports, no runtime
execution. Each check is either FAIL (blocks the migration) or WARN (advisory).

Exit codes
----------
0   All FAIL checks pass (WARNs may still be present).
1   One or more FAIL checks found.
2   Usage / argument error.

Usage
-----
::

    python -m tools.migrate_v3.check_migration src/my_connector/
    python -m tools.migrate_v3.check_migration --no-color src/
    python -m tools.migrate_v3.check_migration --classify src/
"""

from __future__ import annotations

import argparse
import ast
import logging
import re
import sys
from dataclasses import dataclass
from pathlib import Path

from tools.migrate_v3 import SDK_APP_BASE_NAMES, iter_py_files
from tools.migrate_v3.import_mapping import DEPRECATED_MODULE_ROOTS, RENAMED_V2_SYMBOLS

# Stdlib logging, not the SDK logger: this checker runs without the SDK
# installed (certify runs it against an app checkout; FND-4675).
logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Check definitions
# ---------------------------------------------------------------------------

FAIL = "FAIL"
WARN = "WARN"
PASS = "PASS"


@dataclass
class CheckResult:
    level: str  # FAIL | WARN
    rule: str
    message: str
    file: Path
    line: int = 0
    excerpt: str = ""


# Fallback for a file that does not parse (``_deprecated_import_lines`` reads
# the AST otherwise). Each deprecated root matches itself AND any sub-module
# path (e.g. ``application_sdk.activities.metadata_extraction.sql``): the regex
# appends ``(?:\.\w+)*``. The ``from`` form then requires ``\s+import`` and the
# ``import`` form a word end (``\b(?!\.)``), so ``application_sdk.clients.atlan``
# does not match the v3 ``application_sdk.clients.atlan_client``. The
# ``from <parent> import <removed>`` form needs the AST. ``_find_pattern``
# searches one physical line at a time, so the statement may start the line or
# follow a ``;`` (``x = 1; import application_sdk.workflows``).
_DEPRECATED_ROOTS_ALT = "|".join(re.escape(root) for root in DEPRECATED_MODULE_ROOTS)
_RE_DEPRECATED_IMPORT = re.compile(
    r"(?:^|;)[ \t]*(?:from\s+(?:"
    + _DEPRECATED_ROOTS_ALT
    + r")(?:\.\w+)*\s+import\b|import\s+(?:"
    + _DEPRECATED_ROOTS_ALT
    + r")(?:\.\w+)*\b(?!\.))",
    re.MULTILINE,
)

# v2 Temporal decorators that must not appear in migrated code.
_RE_V2_DECORATORS = re.compile(r"@(?:workflow\.defn|activity\.defn|auto_heartbeater)\b")

# Direct workflow.execute_activity_method calls.
_RE_EXECUTE_ACTIVITY = re.compile(r"\bworkflow\.execute_activity_method\s*\(")

# Sync get_client() call (async get_async_client is fine).
# Negative lookbehind for "async" and "get_async_" to avoid false positives.
_RE_SYNC_GET_CLIENT = re.compile(r"(?<!\bget_async_)(?<!\basync\s)\bget_client\s*\(")

# App subclass existence — class inheriting from a v3 base, in any position
# of the base list (mixins usually come first: ``class X(Mixin, SqlApp)``).
# ``[^)]*?`` stays inside the parentheses and the ``(?<!\w)`` guard keeps
# it to whole names (``MyApp`` does not match ``App``; ``templates.SqlApp``
# does match).
# re.DOTALL ensures \s* matches newlines in multiline class signatures.
_RE_APP_SUBCLASS = re.compile(
    r"class\s+\w+\s*\([^)]*?(?<!\w)(?:"
    + "|".join(sorted(SDK_APP_BASE_NAMES))
    + r")\s*[,)]",
    re.DOTALL,
)

# Dict[str, Any] or dict[str, Any] near a @task decorator (warn only).
_RE_DICT_ANY = re.compile(
    r"\bDict\s*\[\s*str\s*,\s*Any\s*\]|\bdict\s*\[\s*str\s*,\s*Any\s*\]"
)

# Handler using new base.
_RE_HANDLER_BASE = re.compile(r"class\s+\w+\s*\(\s*Handler\s*[,)]")

# Handler methods that still use *args / **kwargs instead of typed contracts.
_RE_HANDLER_KWARGS = re.compile(
    r"async\s+def\s+(?:test_auth|preflight_check|fetch_metadata)"
    r"\s*\([^)]*(?:\*args|\*\*kwargs)[^)]*\)"
)

# allow_unbounded_fields=True — escape hatch forbidden in connector contracts.
_RE_UNBOUNDED_ESCAPE = re.compile(r"allow_unbounded_fields\s*=\s*True")

# Entry point: run_dev_combined or application-sdk CLI reference.
# Handles both shell-style (`application-sdk --mode`) and Dockerfile JSON-array
# style (`"application-sdk", "--mode"`) by allowing arbitrary non-newline chars
# between the SDK name and the --mode flag.
_RE_ENTRY_POINT = re.compile(r"run_dev_combined\s*\(|application[-_]sdk[^\n]*--mode\b")

# Handler method definitions that carry a changed response format in v3.
_RE_FETCH_METADATA_DEF = re.compile(r"async\s+def\s+fetch_metadata\s*\(")
_RE_PREFLIGHT_CHECK_DEF = re.compile(r"async\s+def\s+preflight_check\s*\(")

# ── E5: new checks ────────────────────────────────────────────────────────────

# BaseApplication(  — v2 entry-point class; must be replaced by run_dev_combined.
_RE_BASE_APPLICATION = re.compile(r"\bBaseApplication\s*\(")

# DaprClient()  — direct Dapr SDK usage; prod code should use self.context.*.
# Only fires on non-test files (framework test utilities may legitimately use it).
_RE_DAPR_CLIENT = re.compile(r"\bDaprClient\s*\(")

# from temporalio import workflow / activity  — direct Temporal imports forbidden
# in migrated connectors; the SDK wraps all Temporal primitives.
_RE_TEMPORALIO_DIRECT = re.compile(
    r"from\s+temporalio\s+import\s+(?:workflow|activity)\b"
)

# self._state  — direct state access; migrated code uses self.context.state_store.
_RE_SELF_STATE = re.compile(r"\bself\._state\b")

# Direct loguru import — must not appear in connector code; use get_logger() instead.
_RE_DIRECT_LOGURU = re.compile(
    r"^\s*(?:from\s+loguru\b|import\s+loguru\b)", re.MULTILINE
)

# Direct stdlib logging.getLogger() setup — bypasses the SDK's AtlanLoggerAdapter.
# Only flag when the file also doesn't import get_logger (i.e. it's not the adaptor itself).
_RE_LOGGING_GETLOGGER = re.compile(r"\blogging\.getLogger\s*\(")


# ---------------------------------------------------------------------------
# Core checker
# ---------------------------------------------------------------------------


def _iter_lines(path: Path) -> list[str]:
    try:
        return path.read_text(encoding="utf-8").splitlines()
    except OSError as e:
        logger.warning("Could not read %s: %s", path, e, exc_info=True)
        return []


def _find_pattern(
    lines: list[str],
    pattern: re.Pattern[str],
    *,
    path: Path,
    level: str,
    rule: str,
    message_template: str,
) -> list[CheckResult]:
    results: list[CheckResult] = []
    for lineno, line in enumerate(lines, start=1):
        if pattern.search(line):
            results.append(
                CheckResult(
                    level=level,
                    rule=rule,
                    message=message_template,
                    file=path,
                    line=lineno,
                    excerpt=line.strip(),
                )
            )
    return results


def _is_deprecated_module(dotted: str) -> bool:
    """True when *dotted* is a deprecated root or a module under one."""
    return any(
        dotted == root or dotted.startswith(root + ".")
        for root in DEPRECATED_MODULE_ROOTS
    )


def _deprecated_import_lines(source: str) -> list[int] | None:
    """Line of every import that names a removed SDK module, or ``None`` when
    *source* does not parse.

    Matches the forms conformance B009 does: ``import <removed>``,
    ``from <removed> import ...`` and ``from <parent> import <removed>``
    (``from application_sdk import workflows``). One line per statement.
    Relative imports are the app's own and are skipped.
    """
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return None
    found: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            if any(_is_deprecated_module(alias.name) for alias in node.names):
                found.add(node.lineno)
        elif isinstance(node, ast.ImportFrom) and not node.level and node.module:
            if _is_deprecated_module(node.module) or any(
                _is_deprecated_module(f"{node.module}.{alias.name}")
                for alias in node.names
            ):
                found.add(node.lineno)
    return sorted(found)


_ScopeNode = (
    ast.Module,
    ast.FunctionDef,
    ast.AsyncFunctionDef,
    ast.Lambda,
    ast.ClassDef,
    ast.ListComp,
    ast.SetComp,
    ast.DictComp,
    ast.GeneratorExp,
)


def _bindings_by_scope(tree: ast.Module) -> dict[ast.AST, set[str]]:
    """Every name each scope binds (assignment, import, def, class, argument,
    ``except ... as``, ``global``-declared store, match capture).

    A ``global`` declaration in a function moves its binding to the module.
    """
    bindings: dict[ast.AST, set[str]] = {}

    def walk(node: ast.AST, scope: ast.AST, module: ast.AST) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                bindings[scope].add(child.name)
            if isinstance(child, ast.Name) and isinstance(
                child.ctx, (ast.Store, ast.Del)
            ):
                bindings[scope].add(child.id)
            elif isinstance(child, ast.arg):
                bindings[scope].add(child.arg)
            elif isinstance(child, ast.alias):
                bound = child.asname or child.name.split(".")[0]
                bindings[scope].add(bound)
            elif isinstance(child, ast.ExceptHandler) and child.name:
                bindings[scope].add(child.name)
            elif isinstance(child, (ast.Global, ast.Nonlocal)):
                bindings[module if isinstance(child, ast.Global) else scope].update(
                    child.names
                )
            elif isinstance(child, (ast.MatchAs, ast.MatchStar)) and child.name:
                bindings[scope].add(child.name)
            elif isinstance(child, ast.MatchMapping) and child.rest:
                bindings[scope].add(child.rest)

            if isinstance(child, _ScopeNode):
                bindings[child] = set()
                walk(child, child, module)
            else:
                walk(child, scope, module)

    bindings[tree] = set()
    walk(tree, tree, tree)
    return bindings


def _evaluated_outside(
    node: ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda | ast.ClassDef,
) -> list[ast.AST]:
    """The parts of a def, lambda or class that Python evaluates in the
    enclosing scope: decorators, argument defaults and annotations, the return
    annotation, class bases and keywords."""
    if isinstance(node, ast.ClassDef):
        return [*node.decorator_list, *node.bases, *(k.value for k in node.keywords)]
    args = node.args
    outside: list[ast.AST] = [*args.defaults, *(d for d in args.kw_defaults if d)]
    if isinstance(node, ast.Lambda):
        return outside
    every_arg = [*args.posonlyargs, *args.args, *args.kwonlyargs]
    every_arg += [a for a in (args.vararg, args.kwarg) if a is not None]
    outside += [a.annotation for a in every_arg if a.annotation is not None]
    if node.returns is not None:
        outside.append(node.returns)
    return [*node.decorator_list, *outside]


def _unbound_renamed_names(tree: ast.Module) -> list[tuple[int, str]]:
    """``(line, name)`` for every load of a v2 renamed symbol that no visible
    scope binds.

    Follows Python's resolution: a def's decorators, defaults and annotations
    and a class's bases are evaluated in the enclosing scope, and a class
    body's names are not visible to the functions and comprehensions nested
    in it (a comprehension's first iterable is evaluated outside it).
    A ``from X import *`` anywhere could bind any name, so it disables the check.
    """
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and any(
            alias.name == "*" for alias in node.names
        ):
            return []
    bindings = _bindings_by_scope(tree)
    found: set[tuple[int, str]] = set()

    # ``visible``: names a load here resolves to. ``nested``: names a function
    # or comprehension nested here can see (``visible`` minus class locals).
    def visit(node: ast.AST, visible: set[str], nested: set[str]) -> None:
        if (
            isinstance(node, ast.Name)
            and isinstance(node.ctx, ast.Load)
            and node.id in RENAMED_V2_SYMBOLS
            and node.id not in visible
        ):
            found.add((node.lineno, node.id))

        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            for part in _evaluated_outside(node):
                visit(part, visible, nested)
            inner = nested | bindings[node]
            body = node.body if isinstance(node.body, list) else [node.body]
            for stmt in body:
                visit(stmt, inner, inner)
        elif isinstance(node, ast.ClassDef):
            for part in _evaluated_outside(node):
                visit(part, visible, nested)
            inner = nested | bindings[node]
            for stmt in node.body:
                visit(stmt, inner, nested)
        elif isinstance(
            node, (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)
        ):
            visit(node.generators[0].iter, visible, nested)
            inner = nested | bindings[node]
            for index, generator in enumerate(node.generators):
                visit(generator.target, inner, inner)
                if index:
                    visit(generator.iter, inner, inner)
                for condition in generator.ifs:
                    visit(condition, inner, inner)
            results = (
                [node.key, node.value] if isinstance(node, ast.DictComp) else [node.elt]
            )
            for result in results:
                visit(result, inner, inner)
        else:
            for child in ast.iter_child_nodes(node):
                visit(child, visible, nested)

    visit(tree, bindings[tree], bindings[tree])
    return sorted(found)


def check_file(path: Path, *, is_test: bool = False) -> list[CheckResult]:
    """Run all checks on a single Python file. Returns a list of findings."""
    lines = _iter_lines(path)
    if not lines:
        return []

    results: list[CheckResult] = []

    # ── FAIL: deprecated imports ──────────────────────────────────────────
    deprecated_message = "Deprecated v2 import — run the import rewriter first."
    import_lines = _deprecated_import_lines("\n".join(lines))
    if import_lines is None:
        results += _find_pattern(
            lines,
            _RE_DEPRECATED_IMPORT,
            path=path,
            level=FAIL,
            rule="no-deprecated-imports",
            message_template=deprecated_message,
        )
    else:
        results += [
            CheckResult(
                level=FAIL,
                rule="no-deprecated-imports",
                message=deprecated_message,
                file=path,
                line=lineno,
                excerpt=lines[lineno - 1].strip(),
            )
            for lineno in import_lines
        ]

    # ── FAIL: a v2 renamed symbol used but no longer bound ───────────────
    # The import rewriter renames the import of e.g. Worker → create_worker
    # but leaves a structural rename's uses for a human; a use left behind
    # fails at runtime with NameError.
    try:
        tree = ast.parse("\n".join(lines))
    except SyntaxError:
        tree = None
    if tree is not None:
        results += [
            CheckResult(
                level=FAIL,
                rule="no-unbound-renamed-name",
                message=(
                    f"'{name}' is used but nothing binds it: the import rewriter "
                    f"renamed its v2 import to '{RENAMED_V2_SYMBOLS[name]}'. "
                    "Rewrite this use onto the v3 symbol."
                ),
                file=path,
                line=lineno,
                excerpt=lines[lineno - 1].strip(),
            )
            for lineno, name in _unbound_renamed_names(tree)
        ]

    # ── FAIL: v2 decorators ───────────────────────────────────────────────
    results += _find_pattern(
        lines,
        _RE_V2_DECORATORS,
        path=path,
        level=FAIL,
        rule="no-v2-decorators",
        message_template=(
            "@workflow.defn / @activity.defn / @auto_heartbeater removed. "
            "Use @task and merge into an App subclass."
        ),
    )

    # ── FAIL: execute_activity_method ────────────────────────────────────
    results += _find_pattern(
        lines,
        _RE_EXECUTE_ACTIVITY,
        path=path,
        level=FAIL,
        rule="no-execute-activity-method",
        message_template=(
            "workflow.execute_activity_method() removed. "
            "Define @task methods directly on the App subclass."
        ),
    )

    # ── FAIL: sync get_client ─────────────────────────────────────────────
    results += _find_pattern(
        lines,
        _RE_SYNC_GET_CLIENT,
        path=path,
        level=FAIL,
        rule="no-sync-get-client",
        message_template=(
            "Sync get_client() removed. "
            "Use async create_async_atlan_client() with AtlanApiToken credential."
        ),
    )

    full_text = "\n".join(lines)

    # ── FAIL: handler methods with *args / **kwargs ───────────────────────
    # Only fires when this file defines a Handler subclass.
    if _RE_HANDLER_BASE.search(full_text):
        results += _find_pattern(
            lines,
            _RE_HANDLER_KWARGS,
            path=path,
            level=FAIL,
            rule="handler-typed-signatures",
            message_template=(
                "Handler method uses *args / **kwargs — replace with typed contracts: "
                "test_auth(self, input: AuthInput), "
                "preflight_check(self, input: PreflightInput), "
                "fetch_metadata(self, input: MetadataInput). "
                "See §4 of MIGRATION_PROMPT.md."
            ),
        )

    # ── FAIL: allow_unbounded_fields=True in connector code ──────────────
    results += _find_pattern(
        lines,
        _RE_UNBOUNDED_ESCAPE,
        path=path,
        level=FAIL,
        rule="no-unbounded-escape-hatch",
        message_template=(
            "allow_unbounded_fields=True is forbidden in connector contracts. "
            "Use Annotated[list[T], MaxItems(N)] or FileReference for large data. "
            "See §8 of MIGRATION_PROMPT.md."
        ),
    )

    # ── WARN: Dict[str, Any] near @task ──────────────────────────────────
    # Only warn if the file also contains @task (avoids noise in unrelated files).
    if re.search(r"@task\b", full_text):
        results += _find_pattern(
            lines,
            _RE_DICT_ANY,
            path=path,
            level=WARN,
            rule="typed-task-signatures",
            message_template=(
                "Dict[str, Any] found near @task — use typed Input/Output models. "
                "See migration guide Step 7."
            ),
        )

    # ── FAIL: BaseApplication(  ───────────────────────────────────────────
    results += _find_pattern(
        lines,
        _RE_BASE_APPLICATION,
        path=path,
        level=FAIL,
        rule="no-base-application",
        message_template=(
            "BaseApplication() instantiation found. "
            "Replace with run_dev_combined() or the 'application-sdk --mode combined' CLI."
        ),
    )

    # ── FAIL: DaprClient() in production code ─────────────────────────────
    if not is_test:
        results += _find_pattern(
            lines,
            _RE_DAPR_CLIENT,
            path=path,
            level=FAIL,
            rule="no-dapr-client",
            message_template=(
                "Direct DaprClient() usage found in production code. "
                "Use self.context.state_store / self.context.pub_sub instead."
            ),
        )

    # ── FAIL: from temporalio import workflow/activity ────────────────────
    results += _find_pattern(
        lines,
        _RE_TEMPORALIO_DIRECT,
        path=path,
        level=FAIL,
        rule="no-temporalio-direct-import",
        message_template=(
            "Direct 'from temporalio import workflow/activity' found. "
            "v3 wraps all Temporal primitives — remove this import."
        ),
    )

    # ── WARN: self._state direct access ──────────────────────────────────
    results += _find_pattern(
        lines,
        _RE_SELF_STATE,
        path=path,
        level=WARN,
        rule="use-app-state",
        message_template=(
            "self._state direct access found. "
            "Use self.context.state_store (or self.app_state) instead."
        ),
    )

    # ── WARN: direct loguru import ────────────────────────────────────────
    results += _find_pattern(
        lines,
        _RE_DIRECT_LOGURU,
        path=path,
        level=WARN,
        rule="no-direct-loguru",
        message_template=(
            "Direct loguru import bypasses the SDK's AtlanLoggerAdapter. "
            "Replace with: from application_sdk.observability.logger_adaptor import get_logger  "
            "then logger = get_logger(__name__). See §7 of MIGRATION_PROMPT.md."
        ),
    )

    # ── WARN: logging.getLogger() direct setup ────────────────────────────
    # Skip files that import get_logger — those are the adaptor implementation itself.
    if not re.search(
        r"from application_sdk\.observability\.logger_adaptor import", full_text
    ):
        results += _find_pattern(
            lines,
            _RE_LOGGING_GETLOGGER,
            path=path,
            level=WARN,
            rule="no-direct-logging-getlogger",
            message_template=(
                "logging.getLogger() bypasses the SDK's AtlanLoggerAdapter. "
                "Replace with: from application_sdk.observability.logger_adaptor import get_logger  "
                "then logger = get_logger(__name__). See §7 of MIGRATION_PROMPT.md."
            ),
        )

    # ── WARN: response format changed in v3 ──────────────────────────────
    # Only fires for Handler subclasses that haven't migrated to v3 typed
    # contracts yet. If the signature already uses MetadataInput/PreflightInput,
    # the handler is properly migrated and no warning is needed.
    if _RE_HANDLER_BASE.search(full_text):
        _re_metadata_v3 = re.compile(
            r"async\s+def\s+fetch_metadata\s*\([^)]*MetadataInput"
        )
        _re_preflight_v3 = re.compile(
            r"async\s+def\s+preflight_check\s*\([^)]*PreflightInput"
        )
        if _RE_FETCH_METADATA_DEF.search(full_text) and not _re_metadata_v3.search(
            full_text
        ):
            results.append(
                CheckResult(
                    level=WARN,
                    rule="response-format-change",
                    message=(
                        "fetch_metadata now returns MetadataOutput (flat list) instead of "
                        "hierarchical [{value, title, children}]. Update frontend consumers."
                    ),
                    file=path,
                )
            )
        if _RE_PREFLIGHT_CHECK_DEF.search(full_text) and not _re_preflight_v3.search(
            full_text
        ):
            results.append(
                CheckResult(
                    level=WARN,
                    rule="response-format-change",
                    message=(
                        "preflight_check now returns PreflightOutput instead of "
                        "{authenticationCheck, hostCheck, permissionsCheck}. "
                        "Update e2e tests and frontend consumers."
                    ),
                    file=path,
                )
            )

    return results


def _is_test_path(path: Path, root: Path | None = None) -> bool:
    """
    Return True if *path* is under a test directory.

    When *root* is provided, only the path parts relative to *root* are
    examined — this avoids false positives from pytest's tmp_path directory
    names which start with the test function name.
    """
    if root is not None:
        try:
            parts = path.relative_to(root).parts
        except ValueError as e:
            logger.debug("%s not under root %s: %s", path, root, e, exc_info=True)
            parts = path.parts
    else:
        parts = path.parts
    return any(part in ("test", "tests") or part.startswith("test_") for part in parts)


def check_directory(
    root: Path,
    *,
    app_subclass_required: bool = True,
    entry_point_required: bool = True,
) -> tuple[list[CheckResult], list[str]]:
    """
    Check all Python files under *root*.

    Returns (per-file findings, directory-level advisory messages).
    """
    py_files = iter_py_files(root)
    all_results: list[CheckResult] = []
    combined_text = ""
    # prod_text excludes test files — used for advisory checks that should only
    # reflect production code (app-subclass-missing, entry-point).
    prod_text = ""

    scan_root = root if root.is_dir() else root.parent
    for path in py_files:
        is_test = _is_test_path(path, root=scan_root)
        all_results += check_file(path, is_test=is_test)
        try:
            content = path.read_text(encoding="utf-8") + "\n"
            combined_text += content
            if not is_test:
                prod_text += content
        except OSError as e:
            logger.warning("Skipping unreadable file %s: %s", path, e, exc_info=True)

    # Extra text for entry-point detection: Dockerfile and pyproject.toml may
    # contain `application-sdk --mode combined` in CMD or [project.scripts].
    extra_entry_point_text = ""
    if root.is_dir():
        for fname in ("Dockerfile", "pyproject.toml"):
            f = root / fname
            if f.exists():
                try:
                    extra_entry_point_text += f.read_text(encoding="utf-8") + "\n"
                except OSError as e:
                    logger.warning(
                        "Skipping unreadable file %s: %s", f, e, exc_info=True
                    )

    advisories: list[str] = []

    # ── WARN: no App subclass found ───────────────────────────────────────
    # Uses prod_text to avoid false negatives from test mock classes.
    if app_subclass_required and not _RE_APP_SUBCLASS.search(prod_text):
        advisories.append(
            "WARN [app-subclass-missing]: No App subclass found. "
            "Create a class that inherits from App (or SqlApp for a SQL "
            "metadata source)."
        )

    # ── WARN: handler not using new base ─────────────────────────────────
    if re.search(
        r"class\s+\w+\s*\(.*Handler", combined_text
    ) and not _RE_HANDLER_BASE.search(combined_text):
        advisories.append(
            "WARN [handler-base]: Handler class found but does not inherit from the v3 "
            "Handler base (application_sdk.handler.Handler)."
        )

    # ── WARN: entry point not updated ────────────────────────────────────
    # Uses prod_text + extra_entry_point_text to detect Dockerfile / pyproject.toml
    # entry points that the Python scanner would otherwise miss.
    if entry_point_required and not _RE_ENTRY_POINT.search(
        prod_text + extra_entry_point_text
    ):
        advisories.append(
            "WARN [entry-point]: No run_dev_combined() call or CLI reference found. "
            "Update the entry point to use 'application-sdk --mode combined' or "
            "asyncio.run(run_dev_combined(MyApp, handler_class=MyHandler))."
        )

    # ── WARN: v2 directory structure still present ────────────────────────
    # Only check inside app/ — that's where v2 activities/ and workflows/ dirs live.
    # Checking the entire repo root would false-positive on .github/workflows,
    # virtual environments, local Dapr artifacts, node_modules, etc.
    app_dir = root / "app"
    if app_dir.is_dir():
        for subdir in sorted(app_dir.rglob("*")):
            if not subdir.is_dir() or subdir.name not in ("activities", "workflows"):
                continue
            advisories.append(
                f"WARN [no-v2-directory-structure]: v2 directory '{subdir}' still "
                "present. Consolidate into app/<app_name>.py and delete the empty "
                "directory. See Phase 2c of the migration skill."
            )

    return all_results, advisories


# ---------------------------------------------------------------------------
# Reporting
# ---------------------------------------------------------------------------

_ANSI = {
    FAIL: "\033[91m",  # red
    WARN: "\033[93m",  # yellow
    PASS: "\033[92m",  # green
    "reset": "\033[0m",
}


def _color(text: str, level: str, *, use_color: bool) -> str:
    if not use_color:
        return text
    return f"{_ANSI.get(level, '')}{text}{_ANSI['reset']}"


def print_report(
    results: list[CheckResult],
    advisories: list[str],
    *,
    use_color: bool = True,
) -> bool:
    """
    Print a structured report.

    Returns True if all FAIL checks pass (exit-code 0 semantics).
    """
    fail_count = sum(1 for r in results if r.level == FAIL)
    warn_count = sum(1 for r in results if r.level == WARN) + len(advisories)

    if not results and not advisories:
        # conformance: ignore[L005] CLI report is the tool's stdout contract; a logger would reformat/reroute it
        print(_color("✓ All migration checks passed.", PASS, use_color=use_color))
        return True

    # Group by file for readability.
    by_file: dict[Path, list[CheckResult]] = {}
    for r in results:
        by_file.setdefault(r.file, []).append(r)

    for path, file_results in sorted(by_file.items()):
        # conformance: ignore[L005] CLI report is the tool's stdout contract; a logger would reformat/reroute it
        print(f"\n{path}")
        for r in file_results:
            tag = _color(f"[{r.level}]", r.level, use_color=use_color)
            loc = f"line {r.line}: " if r.line else ""
            # conformance: ignore[L005] CLI report is the tool's stdout contract; a logger would reformat/reroute it
            print(f"  {tag} [{r.rule}] {loc}{r.message}")
            if r.excerpt:
                # conformance: ignore[L005] CLI report is the tool's stdout contract; a logger would reformat/reroute it
                print(f"        {r.excerpt}")

    if advisories:
        # conformance: ignore[L005] CLI report is the tool's stdout contract; a logger would reformat/reroute it
        print()
        for advisory in advisories:
            level = WARN if advisory.startswith("WARN") else FAIL
            # conformance: ignore[L005] CLI report is the tool's stdout contract; a logger would reformat/reroute it
            print(_color(advisory, level, use_color=use_color))

    # conformance: ignore[L005] CLI report is the tool's stdout contract; a logger would reformat/reroute it
    print()
    status = (
        _color("PASS", PASS, use_color=use_color)
        if fail_count == 0
        else _color("FAIL", FAIL, use_color=use_color)
    )
    # conformance: ignore[L005] CLI report is the tool's stdout contract; a logger would reformat/reroute it
    print(
        f"Result: {status}  "
        f"({_color(str(fail_count) + ' failure(s)', FAIL, use_color=use_color)}, "
        f"{_color(str(warn_count) + ' warning(s)', WARN, use_color=use_color)})"
    )
    return fail_count == 0


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Check whether a connector has been fully migrated to v3. "
            "Exit 0 = all FAILs pass; exit 1 = failures remain."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "targets",
        nargs="+",
        metavar="PATH",
        help="Python file(s) or directory to check.",
    )
    parser.add_argument(
        "--no-color",
        action="store_true",
        help="Disable ANSI colour output.",
    )
    parser.add_argument(
        "--no-app-check",
        action="store_true",
        help="Skip the 'App subclass exists' directory-level check.",
    )
    parser.add_argument(
        "--no-entry-point-check",
        action="store_true",
        help="Skip the 'entry point updated' directory-level check.",
    )
    parser.add_argument(
        "--classify",
        action="store_true",
        help=(
            "Auto-detect connector type before running checks "
            "(requires tools.migrate_v3.fingerprint)."
        ),
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    use_color = not args.no_color and sys.stdout.isatty()

    if args.classify:
        from tools.migrate_v3.fingerprint import fingerprint_connector

        for raw in args.targets:
            target = Path(raw)
            if not target.exists():
                # conformance: ignore[L005] CLI error message to stderr; must not route through the logging framework
                print(f"ERROR: path does not exist: {target}", file=sys.stderr)
                return 2
            result = fingerprint_connector(target)
            migrated_note = " [already migrated]" if result.already_migrated else ""
            # conformance: ignore[L005] CLI report is the tool's stdout contract; a logger would reformat/reroute it
            print(
                f"Connector type: {result.connector_type}{migrated_note} "
                f"(confidence={result.confidence:.0%})"
            )
            for ev in result.evidence:
                # conformance: ignore[L005] CLI report is the tool's stdout contract; a logger would reformat/reroute it
                print(f"  Evidence: {ev}")
        # conformance: ignore[L005] CLI report is the tool's stdout contract; a logger would reformat/reroute it
        print()

    all_results: list[CheckResult] = []
    all_advisories: list[str] = []

    for raw in args.targets:
        target = Path(raw)
        if not target.exists():
            # conformance: ignore[L005] CLI error message to stderr; must not route through the logging framework
            print(f"ERROR: path does not exist: {target}", file=sys.stderr)
            return 2

        results, advisories = check_directory(
            target,
            app_subclass_required=not args.no_app_check,
            entry_point_required=not args.no_entry_point_check,
        )
        all_results.extend(results)
        all_advisories.extend(advisories)

    passed = print_report(all_results, all_advisories, use_color=use_color)
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
