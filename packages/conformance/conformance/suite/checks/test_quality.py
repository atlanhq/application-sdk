"""T005–T009 — assertion meaningfulness and silent non-execution (BLDX-1400).

These checks close the gap between "the coverage tool is green" and "the
tests actually verify something." Two sub-families, both scanning every
``.py`` file under ``tests/``:

**Assertion meaningfulness** — a test can execute without ever checking an
outcome:

* ``T005`` AssertionFreeTest — a collected test's body is non-empty but
  contains no recognised assertion form.
* ``T006`` EmptyTestBody — a collected test's body is only a stub
  (``pass``/``...``/docstring). Checked *before* T005/T007 — a stub is
  reported as T006, never also as T005.
* ``T007`` VacuousAssertion — every assertion in a collected test is a
  constant-true expression (``assert True``, ``assert 1``) that can never
  fail.

**Silent non-execution** — a test can look present while never actually
running in CI:

* ``T008`` UncollectableTestFile — a file under ``tests/`` defines
  ``test*``/``Test*`` collectables but its filename doesn't match pytest's
  default collection glob (``test_*.py``/``*_test.py``), so it is never
  collected. When this fires, T005–T007/T009 are not evaluated for the same
  file — until the filename is fixed, nothing else about the file's content
  matters to CI.
* ``T009`` UnconditionalModuleSkip — a module-level
  ``pytest.skip(..., allow_module_level=True)`` that is not nested inside an
  ``if``/``try`` guard, unconditionally disabling every test in the file. The
  legitimate env-guarded e2e pattern (``if not os.environ.get(...):
  pytest.skip(..., allow_module_level=True)``) is *not* flagged — only a bare
  module-level call is.

Assertion vocabulary (T005/T007), intentionally broad — biased toward zero
false positives at WARN tier, matching T001's documented-limits approach:
a bare ``assert``; ``with pytest.raises/warns/deprecated_call(...)``; a call
whose attribute name starts with ``assert`` (``self.assertEqual``,
``mock.assert_called_once``, ``pandas.testing.assert_frame_equal``, a
project-local ``_assert_*`` helper) or is exactly ``fail``
(``pytest.fail``/``self.fail``); one of the SDK integration-test scenario
helpers (``.equals``/``.contains``/``.exists``/``.is_dict``/``.is_string``/
``.is_true``/``.is_list``); a direct, same-name
``super().test_full_dag_runs_end_to_end()`` delegation from a class whose base
is imported from the SDK e2e harness or the contract-generated ``_e2e_base``
(the SDK's assertion-bearing full-DAG scenario); a call to a module-level
helper whose own body holds a real ``assert``, defined in the test file or
imported from the repo's ``tests/`` tree; or an explicit ``# should not raise`` /
``# must not raise`` comment anywhere in the test body (case-insensitive).

The last form covers "the call completing without raising *is* the
assertion" tests — a real, common pattern for best-effort/swallow-errors
code paths (``# Should not raise\nawait collector.collect()``) and
``hypothesis`` ``@given`` properties that assert an input space always
validates (``validate_payload_safety(cls)  # must not raise``). It is
deliberately comment-gated rather than inferred from a bare trailing call
with no assertion — that shape is indistinguishable from a genuinely
forgotten assertion, so recognising it unconditionally would reintroduce
false negatives the rest of this vocabulary is designed to avoid. The
marker makes the "no assertion is the assertion" intent explicit, matching
the same design principle as ``pytest.raises`` requiring an explicit
context manager rather than being inferred from a bare exception-adjacent
call.

Discovery
---------
Walks the entire ``tests/`` tree (like T002/T003's ``sdr_test_checks``, not
just ``tests/integration/`` like T001) — an assertion-quality or
uncollectable-file defect can occur under any tier directory.

Inline suppression
-------------------
Add ``# conformance: ignore[T00N] <reason>`` on the offending line (the
``def`` line for T005–T007, the file's first line for T008, the ``skip(...)``
call's line for T009) or the comment-only line directly above it.

Known coverage limits (intentional — see module docstring of
``_ast_common._pytest_collection`` for the shared collection-mirror limits):

* Assertion resolution is syntactic, like T001's marker resolution — a
  dynamically-constructed assertion helper (built via ``getattr`` or stored in
  a variable before being called) is not recognised, which only produces a
  false negative (a real test is not flagged), never a false positive.
* T008/T009 only inspect module-level and class-level shapes; a test defined
  inside a helper function that itself constructs and returns a test function
  is not detected.
"""

from __future__ import annotations

import ast
import io
import re
import sys
import tokenize
from collections.abc import Iterator
from pathlib import Path

from conformance.suite.checks._ast_common import (
    _parse_directives,
    discover_tree,
    is_collectable_test_file,
    is_test_class,
    is_test_function,
    make_cli_main,
    make_finding,
    make_scan_path,
    repo_module_file,
    safe_read_text,
)
from conformance.suite.schema.findings import Finding

SERIES = "T"
RULE_T005 = "T005"
RULE_T006 = "T006"
RULE_T007 = "T007"
RULE_T008 = "T008"
RULE_T009 = "T009"

# Call attribute names recognised as an assertion beyond a bare `assert`.
_ASSERT_CONTEXT_MANAGERS: frozenset[str] = frozenset(
    {"raises", "warns", "deprecated_call"}
)
_SCENARIO_HELPER_ATTRS: frozenset[str] = frozenset(
    {"equals", "contains", "exists", "is_dict", "is_string", "is_true", "is_list"}
)

# Explicit "the assertion is: this does not raise" marker — see the module
# docstring's "Assertion vocabulary" section for why this is comment-gated
# rather than inferred from a bare call. Match the phrase anywhere in a comment.
_NO_RAISE_MARKER_RE = re.compile(r"\b(?:should|must)\s+not\s+raise\b", re.IGNORECASE)

__all__ = ["SERIES", "discover", "main", "scan_path", "scan_text"]


# ---------------------------------------------------------------------------
# Discovery
# ---------------------------------------------------------------------------


def discover(root: Path) -> list[Path]:
    """Walk the entire ``tests/`` tree for Python source files.

    Broader than T001's ``tests/integration/``-only walk (mirrors T002/T003's
    ``sdr_test_checks.discover``) because assertion-quality and
    uncollectable-file defects can occur under any tier directory. Returns
    ``[]`` when ``tests/`` is absent.
    """
    return discover_tree(root, "tests")


# ---------------------------------------------------------------------------
# Collection mirror
# ---------------------------------------------------------------------------


_PYTEST_OPT_OUT_ATTR = "__test__"


def _assigned_value(
    target: ast.expr, value: ast.expr | None
) -> tuple[bool, ast.expr | None]:
    """Return ``(binds, value)`` for ``__test__`` in an assignment *target*.

    ``value`` is the expression bound to ``__test__``, or ``None`` when it
    cannot be read statically (starred or length-mismatched unpacking).
    """
    if isinstance(target, ast.Name):
        return target.id == _PYTEST_OPT_OUT_ATTR, value
    if isinstance(target, ast.Starred):
        return _assigned_value(target.value, None)[0], None
    if isinstance(target, (ast.Tuple, ast.List)):
        paired: list[ast.expr] | None = None
        if (
            isinstance(value, (ast.Tuple, ast.List))
            and len(value.elts) == len(target.elts)
            and not any(isinstance(e, ast.Starred) for e in target.elts)
            and not any(isinstance(e, ast.Starred) for e in value.elts)
        ):
            paired = value.elts
        result: tuple[bool, ast.expr | None] = (False, None)
        for index, element in enumerate(target.elts):
            binds, bound = _assigned_value(
                element, paired[index] if paired is not None else None
            )
            if binds:
                result = (True, bound)
        return result
    return False, None


def _binds_opt_out_attr(node: ast.AST) -> bool:
    """True when *node* binds ``__test__`` in the enclosing class scope.

    Nested function, class and lambda bodies are their own scopes, so only
    their names are checked.
    """
    for child in ast.iter_child_nodes(node):
        if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            if child.name == _PYTEST_OPT_OUT_ATTR:
                return True
            continue
        if isinstance(child, ast.Lambda):
            continue
        if (
            (
                isinstance(child, ast.Name)
                and child.id == _PYTEST_OPT_OUT_ATTR
                and isinstance(child.ctx, (ast.Store, ast.Del))
            )
            or (
                isinstance(child, ast.alias)
                and (child.asname or child.name.split(".")[0]) == _PYTEST_OPT_OUT_ATTR
            )
            or (
                isinstance(child, (ast.ExceptHandler, ast.MatchAs, ast.MatchStar))
                and child.name == _PYTEST_OPT_OUT_ATTR
            )
            or (
                isinstance(child, ast.MatchMapping)
                and child.rest == _PYTEST_OPT_OUT_ATTR
            )
        ):
            return True
        if _binds_opt_out_attr(child):
            return True
    return False


def _class_has_pytest_collection_opt_out(cls: ast.ClassDef) -> bool:
    """True when the class body leaves ``__test__`` bound to the literal ``False``.

    Only unconditional top-level assignments (including tuple unpacking) are
    read. Any other binding — conditional, looped, imported, walrus, ``def`` —
    makes the value unknown, and an unknown value counts as collected so the
    class is still checked.
    """
    test_value: ast.expr | None = None
    for stmt in cls.body:
        if isinstance(stmt, ast.Assign):
            if _binds_opt_out_attr(stmt.value):
                test_value = None
            for target in stmt.targets:
                binds, bound = _assigned_value(target, stmt.value)
                if binds:
                    test_value = bound
        elif isinstance(stmt, ast.AnnAssign):
            if stmt.value is not None:
                binds, bound = _assigned_value(stmt.target, stmt.value)
                if binds:
                    test_value = bound
        elif _binds_opt_out_attr(stmt):
            test_value = None

    return isinstance(test_value, ast.Constant) and test_value.value is False


def _collect_tests(
    tree: ast.Module,
) -> list[tuple[ast.FunctionDef | ast.AsyncFunctionDef, str]]:
    """Return ``(node, qualified_name)`` for every collected test in *tree*.

    Mirrors pytest's default collection: module-level ``test*`` functions,
    and ``test*`` methods of module-level ``Test*`` classes (one level deep —
    the same shape T001 mirrors). A class whose body unconditionally leaves
    ``__test__`` bound to the literal ``False`` is excluded, as pytest does;
    inherited, conditional or dynamic values are not inferred.
    """
    collected: list[tuple[ast.FunctionDef | ast.AsyncFunctionDef, str]] = []
    for node in tree.body:
        if is_test_function(node):
            collected.append((node, node.name))
        elif is_test_class(node) and not _class_has_pytest_collection_opt_out(node):
            for sub in node.body:
                if is_test_function(sub):
                    collected.append((sub, f"{node.name}.{sub.name}"))
    return collected


# ---------------------------------------------------------------------------
# T006 — stub body
# ---------------------------------------------------------------------------


def _is_stub_body(body: list[ast.stmt]) -> bool:
    """True when *body* is only a docstring plus ``pass``/``...`` statements."""
    stmts = list(body)
    if (
        stmts
        and isinstance(stmts[0], ast.Expr)
        and isinstance(stmts[0].value, ast.Constant)
        and isinstance(stmts[0].value.value, str)
    ):
        stmts = stmts[1:]
    if not stmts:
        return True
    for stmt in stmts:
        if isinstance(stmt, ast.Pass):
            continue
        if (
            isinstance(stmt, ast.Expr)
            and isinstance(stmt.value, ast.Constant)
            and stmt.value.value is Ellipsis
        ):
            continue
        return False
    return True


# ---------------------------------------------------------------------------
# T005 / T007 — assertion presence and vacuousness
# ---------------------------------------------------------------------------


def _is_vacuous_constant(expr: ast.expr) -> bool:
    """True when *expr* is a literal constant that is always truthy."""
    return isinstance(expr, ast.Constant) and bool(expr.value)


def _call_attr_name(call: ast.Call) -> str | None:
    func = call.func
    if isinstance(func, ast.Attribute):
        return func.attr
    if isinstance(func, ast.Name):
        return func.id
    return None


def _call_is_assertion(call: ast.Call) -> bool:
    """True when *call* is a recognised assertion-vocabulary call."""
    name = _call_attr_name(call)
    if name is None:
        return False
    # ``lstrip("_")`` so a project-local ``_assert_*`` helper is recognised — the
    # documented vocabulary (see this module's docstring and the T005 rule's
    # ``full_description``) lists it, but a leading underscore fails a bare
    # ``startswith("assert")``.
    if name.lower().lstrip("_").startswith("assert"):
        return True
    if name == "fail":
        return True
    return name in _SCENARIO_HELPER_ATTRS


def _withitem_is_assertion_cm(item: ast.withitem) -> bool:
    ctx = item.context_expr
    if not isinstance(ctx, ast.Call):
        return False
    name = _call_attr_name(ctx)
    return name in _ASSERT_CONTEXT_MANAGERS


def _has_no_raise_marker(
    lines: list[str], node: ast.FunctionDef | ast.AsyncFunctionDef
) -> bool:
    """True when a no-raise marker comment appears in *node*'s body.

    Scanned over the node's full line span (``lineno``..``end_lineno``) since
    the marker may trail the call it documents or sit on the line above it.
    Tokenizing that span ensures marker-like text inside string literals is not
    mistaken for a Python comment.
    """
    end = node.end_lineno or node.lineno
    source = "\n".join(lines[node.lineno - 1 : end])
    return any(
        token.type == tokenize.COMMENT and _NO_RAISE_MARKER_RE.search(token.string)
        for token in tokenize.generate_tokens(io.StringIO(source).readline)
    )


_FULL_DAG_ASSERTION_SCENARIO = "test_full_dag_runs_end_to_end"

# Modules whose classes inherit the SDK's assertion-bearing
# ``test_full_dag_runs_end_to_end`` unchanged: the SDK harness itself, and the
# contract-emitted ``generated/[<entrypoint>/]_e2e_base`` module that subclasses
# it. An app-local intermediate base is not trusted — it may override the
# scenario with a body that asserts nothing.
_SDK_E2E_MODULE_PREFIXES: tuple[str, ...] = (
    "application_sdk.testing.e2e",
    "application_sdk.testing.full_dag",
)
_GENERATED_E2E_BASE_RE = re.compile(r"(?:^|\.)generated(?:\.\w+)?\._e2e_base$")


def _is_sdk_e2e_module(module: str) -> bool:
    return (
        any(
            module == prefix or module.startswith(prefix + ".")
            for prefix in _SDK_E2E_MODULE_PREFIXES
        )
        or _GENERATED_E2E_BASE_RE.search(module) is not None
    )


def _sdk_e2e_base_names(tree: ast.Module) -> frozenset[str]:
    """Local names bound by ``from <sdk e2e module> import X [as Y]``."""
    names: set[str] = set()
    for stmt in tree.body:
        if (
            isinstance(stmt, ast.ImportFrom)
            and stmt.level == 0
            and stmt.module is not None
            and _is_sdk_e2e_module(stmt.module)
        ):
            names.update(alias.asname or alias.name for alias in stmt.names)
    return frozenset(names)


def _inherits_sdk_full_dag_scenario(
    cls: ast.ClassDef | None, sdk_base_names: frozenset[str]
) -> bool:
    """True when a direct base of *cls* is imported from an SDK e2e module."""
    if cls is None:
        return False
    return any(
        isinstance(base, ast.Name) and base.id in sdk_base_names for base in cls.bases
    )


def _has_direct_full_dag_scenario_delegation(
    node: ast.FunctionDef | ast.AsyncFunctionDef, inherits_sdk_scenario: bool
) -> bool:
    """True for a direct same-name delegation to the SDK full-DAG test."""
    if not inherits_sdk_scenario or node.name != _FULL_DAG_ASSERTION_SCENARIO:
        return False
    for stmt in node.body:
        if not isinstance(stmt, ast.Expr) or not isinstance(stmt.value, ast.Call):
            continue
        call = stmt.value
        if (
            isinstance(call.func, ast.Attribute)
            and call.func.attr == _FULL_DAG_ASSERTION_SCENARIO
            and isinstance(call.func.value, ast.Call)
            and isinstance(call.func.value.func, ast.Name)
            and call.func.value.func.id == "super"
            and not call.func.value.args
            and not call.func.value.keywords
            and not call.args
            and not call.keywords
        ):
            return True
    return False


def _own_nodes(function: ast.FunctionDef | ast.AsyncFunctionDef) -> Iterator[ast.AST]:
    """Nodes that run when *function* is called: nested functions and classes are skipped."""
    pending: list[ast.AST] = list(function.body)
    while pending:
        node = pending.pop()
        yield node
        if not isinstance(
            node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)
        ):
            pending.extend(ast.iter_child_nodes(node))


def _module_bindings(tree: ast.Module) -> list[str]:
    """Every name *tree* binds at module level, once per binding."""
    bound: list[str] = []
    for stmt in tree.body:
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            bound.append(stmt.name)
        elif isinstance(stmt, (ast.Import, ast.ImportFrom)):
            bound.extend(alias.asname or alias.name for alias in stmt.names)
        else:
            bound.extend(
                node.id
                for node in ast.walk(stmt)
                if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store)
            )
    return bound


def _asserting_functions(tree: ast.Module) -> dict[str, bool]:
    """``{name: is async}`` for module-level functions of *tree* that assert when called.

    A plain helper only: a collected ``test_*`` function, a generator, a fixture
    or any other decorated function is not one, and neither is a name the module
    binds twice.
    """
    bound = _module_bindings(tree)
    asserting: dict[str, bool] = {}
    for stmt in tree.body:
        if (
            not isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef))
            or stmt.decorator_list
            or stmt.name.startswith("test")
            or bound.count(stmt.name) != 1
        ):
            continue
        own = list(_own_nodes(stmt))
        if any(isinstance(node, (ast.Yield, ast.YieldFrom)) for node in own):
            continue
        if any(
            isinstance(node, ast.Assert) and not _is_vacuous_constant(node.test)
            for node in own
        ):
            asserting[stmt.name] = isinstance(stmt, ast.AsyncFunctionDef)
    return asserting


def _asserting_helper_names(
    tree: ast.Module, path: Path | None, root: Path | None
) -> dict[str, bool]:
    """``{name: is async}`` for the asserting helpers *tree* defines or imports from ``tests/``.

    An imported helper is followed one import deep, and only into the repo's own
    ``tests/`` tree: product code that happens to contain an ``assert`` is not a
    test's assertion.  A name this module binds again is not the helper.
    """
    names = _asserting_functions(tree)
    if root is None:
        return names
    bound = _module_bindings(tree)
    tests_dir = (root / "tests").resolve()
    for stmt in tree.body:
        if not isinstance(stmt, ast.ImportFrom):
            continue
        source = repo_module_file(root, stmt.module, stmt.level, path)
        if source is None or not source.is_relative_to(tests_dir):
            continue
        text = safe_read_text(source)
        if text is None:
            continue
        try:
            helpers = _asserting_functions(ast.parse(text))
        except (SyntaxError, ValueError):
            continue
        for alias in stmt.names:
            local = alias.asname or alias.name
            if alias.name in helpers and bound.count(local) == 1:
                names[local] = helpers[alias.name]
    return names


#: Calls that run the coroutine they are given, so its body executes.
_COROUTINE_RUNNERS = frozenset({"run", "run_until_complete"})


def _calls_asserting_helper(
    node: ast.FunctionDef | ast.AsyncFunctionDef, helpers: dict[str, bool]
) -> bool:
    """True when *node* itself runs one of *helpers* and does not rebind the name.

    An async helper has to be awaited, or handed to ``asyncio.run`` or
    ``loop.run_until_complete``: a bare call only creates the coroutine.
    """
    if not helpers:
        return False
    arguments = node.args
    shadowed = {
        arg.arg
        for arg in (
            *arguments.posonlyargs,
            *arguments.args,
            *arguments.kwonlyargs,
        )
    }
    called: set[str] = set()
    driven: set[int] = set()
    own = list(_own_nodes(node))
    for sub in own:
        if isinstance(sub, ast.Await) or (
            isinstance(sub, ast.Call)
            and isinstance(sub.func, ast.Attribute)
            and sub.func.attr in _COROUTINE_RUNNERS
        ):
            driven.update(id(inner) for inner in ast.walk(sub))
    for sub in own:
        if isinstance(sub, ast.Name) and isinstance(sub.ctx, ast.Store):
            shadowed.add(sub.id)
        elif isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            shadowed.add(sub.name)
        elif isinstance(sub, ast.Call) and isinstance(sub.func, ast.Name):
            if not helpers.get(sub.func.id, False) or id(sub) in driven:
                called.add(sub.func.id)
    return bool((called & helpers.keys()) - shadowed)


def _assertion_signals(
    node: ast.FunctionDef | ast.AsyncFunctionDef,
    lines: list[str],
    inherits_sdk_scenario: bool = False,
    asserting_helpers: dict[str, bool] | None = None,
) -> tuple[bool, bool]:
    """Return ``(has_any_assertion, only_vacuous_plain_asserts)`` for *node*.

    ``only_vacuous_plain_asserts`` is meaningful only when ``has_any_assertion``
    is ``True``: it is set when every ``assert`` statement found is a constant-
    true literal and no other assertion form (context-manager, ``assert_*``
    call, scenario helper, inherited full-DAG scenario, or no-raise marker) is
    present.
    """
    has_assert_stmt = False
    has_nonvacuous_assert_stmt = False
    has_other_assertion = (
        _has_no_raise_marker(lines, node)
        or _has_direct_full_dag_scenario_delegation(node, inherits_sdk_scenario)
        or _calls_asserting_helper(node, asserting_helpers or {})
    )
    for sub in ast.walk(node):
        if isinstance(sub, ast.Assert):
            has_assert_stmt = True
            if not _is_vacuous_constant(sub.test):
                has_nonvacuous_assert_stmt = True
        elif isinstance(sub, ast.With):
            if any(_withitem_is_assertion_cm(item) for item in sub.items):
                has_other_assertion = True
        elif isinstance(sub, ast.Call):
            if _call_is_assertion(sub):
                has_other_assertion = True
    has_any = has_assert_stmt or has_other_assertion
    only_vacuous = (
        has_assert_stmt and not has_nonvacuous_assert_stmt and not has_other_assertion
    )
    return has_any, only_vacuous


# ---------------------------------------------------------------------------
# T009 — unconditional module-level skip
# ---------------------------------------------------------------------------


def _is_unconditional_skip_stmt(stmt: ast.stmt) -> bool:
    """True when *stmt* is a direct ``pytest.skip(..., allow_module_level=True)`` call.

    Only a statement that appears *directly* in the module body qualifies —
    the same call nested inside an ``if``/``try`` (the legitimate env-guarded
    pattern) is reached through that guard's own body, not the module body,
    so it never reaches this function.
    """
    if not isinstance(stmt, ast.Expr) or not isinstance(stmt.value, ast.Call):
        return False
    call = stmt.value
    if _call_attr_name(call) != "skip":
        return False
    return any(
        kw.arg == "allow_module_level"
        and isinstance(kw.value, ast.Constant)
        and kw.value.value is True
        for kw in call.keywords
    )


# ---------------------------------------------------------------------------
# Messages
# ---------------------------------------------------------------------------

_T005_HINT = (
    "Add an assertion on the outcome you care about (e.g. `assert result.count == "
    "3`), a `pytest.raises(...)` block, or a scenario-helper call. If the test's "
    "assertion is genuinely 'this does not raise', add a `# should not raise` "
    "comment on the call — see T005 in docs/rules/tests.md for the full "
    "recognised vocabulary."
)
_T006_HINT = (
    "Implement the test, remove it, or mark it `@pytest.mark.skip(reason=...)`."
)
_T007_HINT = "Assert on a value that actually depends on the code under test, not a literal constant."
_T009_HINT = (
    "Guard the skip behind a real precondition (e.g. `if not os.environ.get(...)`) "
    "or mark individual tests `@pytest.mark.skip(reason=...)` instead of an "
    "unconditional module-level skip."
)


def _t005_message(qualname: str) -> str:
    return f"Test '{qualname}' has a non-empty body but no recognised assertion. {_T005_HINT}"


def _t006_message(qualname: str) -> str:
    return f"Test '{qualname}' body is a stub (pass/.../docstring only). {_T006_HINT}"


def _t007_message(qualname: str) -> str:
    return (
        f"Test '{qualname}' only asserts constant-true expressions that can never "
        f"fail. {_T007_HINT}"
    )


def _t008_message(filename: str) -> str:
    return (
        f"'{filename}' defines test*/Test* collectables but its filename does not "
        "match pytest's default collection glob (test_*.py / *_test.py) — it is "
        "never collected, so every test in it silently never runs. Rename the file "
        "to match the convention."
    )


def _t009_message() -> str:
    return (
        "Module-level pytest.skip(..., allow_module_level=True) is not guarded by "
        f"an if/try — it unconditionally disables every test in this file. {_T009_HINT}"
    )


# ---------------------------------------------------------------------------
# Scan API
# ---------------------------------------------------------------------------


def scan_text(
    text: str, file: str, *, path: Path | None = None, root: Path | None = None
) -> list[Finding]:
    """Scan a single test file *text* and return all T005–T009 findings.

    *path* and *root* let T005 follow an assertion helper imported from another
    module under ``tests/``; without them only same-file helpers are known.
    """
    try:
        tree = ast.parse(text, filename=file)
    except SyntaxError:
        return []
    directives = _parse_directives(text)
    lines = text.splitlines()
    collected = _collect_tests(tree)
    sdk_base_names = _sdk_e2e_base_names(tree)
    asserting_helpers = _asserting_helper_names(tree, path, root)
    enclosing_class = {
        id(sub): cls
        for cls in tree.body
        if isinstance(cls, ast.ClassDef)
        for sub in cls.body
    }

    if not is_collectable_test_file(Path(file).name):
        if not collected:
            return []
        return [
            make_finding(
                filename=file,
                rule_id=RULE_T008,
                node=tree,
                message=_t008_message(file),
                directives=directives,
            )
        ]

    findings: list[Finding] = []
    for node, qualname in collected:
        if _is_stub_body(node.body):
            findings.append(
                make_finding(
                    filename=file,
                    rule_id=RULE_T006,
                    node=node,
                    message=_t006_message(qualname),
                    directives=directives,
                )
            )
            continue
        has_any, only_vacuous = _assertion_signals(
            node,
            lines,
            _inherits_sdk_full_dag_scenario(
                enclosing_class.get(id(node)), sdk_base_names
            ),
            asserting_helpers,
        )
        if not has_any:
            findings.append(
                make_finding(
                    filename=file,
                    rule_id=RULE_T005,
                    node=node,
                    message=_t005_message(qualname),
                    directives=directives,
                )
            )
        elif only_vacuous:
            findings.append(
                make_finding(
                    filename=file,
                    rule_id=RULE_T007,
                    node=node,
                    message=_t007_message(qualname),
                    directives=directives,
                )
            )

    for stmt in tree.body:
        if _is_unconditional_skip_stmt(stmt):
            findings.append(
                make_finding(
                    filename=file,
                    rule_id=RULE_T009,
                    node=stmt,
                    message=_t009_message(),
                    directives=directives,
                )
            )

    return findings


scan_path = make_scan_path(
    scan_text, context=lambda path, root: {"path": path, "root": root}
)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

main = make_cli_main(
    scan_text,
    description=(
        "T005-T009: scan tests/ for assertion-free/stub/vacuous tests, "
        "uncollectable test files, and unconditional module-level skips."
    ),
    discover=discover,
    default_scan_paths=("tests",),
)
"""CLI entry point for the T005–T009 test-quality checks."""


if __name__ == "__main__":
    sys.exit(main())
