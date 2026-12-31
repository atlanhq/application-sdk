"""Checker — assembles L-series rule mixins and drives the AST visitor dispatch."""

from __future__ import annotations

import ast
from collections.abc import Mapping
from types import MappingProxyType

from conformance.suite.checks._ast_common import _IgnoreDirective, make_finding
from conformance.suite.schema.findings import Finding

from ._config import ConfigMixin
from ._format import FormatMixin
from ._helpers import (
    Framework,
    collect_bounded_loop_caps,
    collect_int_constants,
    collect_logging_aliases,
    collect_path_segment_names,
    collect_redacted_names,
    detect_framework,
    is_adapter_file,
    is_script_file,
)
from ._level import LevelMixin, _collect_l022_module_context
from ._performance import PerformanceMixin
from ._print import PrintMixin
from ._security import SecurityMixin
from ._traceback import TracebackMixin


def _is_main_guard(test: ast.expr) -> bool:
    """True if *test* is the ``__name__ == '__main__'`` guard expression."""
    if not isinstance(test, ast.Compare):
        return False
    left = test.left
    if not (isinstance(left, ast.Name) and left.id == "__name__"):
        return False
    return any(
        isinstance(comp, ast.Constant) and comp.value == "__main__"
        for comp in test.comparators
    )


class Checker(
    FormatMixin,
    LevelMixin,
    TracebackMixin,
    SecurityMixin,
    PerformanceMixin,
    PrintMixin,
    ConfigMixin,
    ast.NodeVisitor,
):
    """Walk a module AST and emit L-series findings.

    Per-file checks only (L001–L009, L010–L015, L017–L020, L022).
    L002 and L016 are cross-file and run in ``scan_all`` (``__init__.py``).
    """

    def __init__(
        self,
        filename: str,
        directives: dict[int, _IgnoreDirective],
        framework: Framework,
        adapter_file: bool,
        logging_module_names: frozenset[str],
        logging_warn_names: frozenset[str],
        script_file: bool = False,
        redacted_names: frozenset[str] = frozenset(),
    ) -> None:
        self._filename = filename
        self._directives = directives
        self._framework = framework
        self._is_adapter_file = adapter_file
        self._logging_module_names = logging_module_names
        self._logging_warn_names = logging_warn_names
        self._is_script_file = script_file
        self._redacted_names = redacted_names
        self._findings: list[Finding] = []
        # Context stacks — managed by visit_* methods
        self._loop_stack: list[ast.For | ast.AsyncFor | ast.While] = []
        self._bounded_loop_caps: dict[ast.For | ast.AsyncFor, int] = {}
        self._int_constants: dict[str, int] = {}
        self._except_stack: list[ast.ExceptHandler] = []
        self._function_stack: list[ast.FunctionDef | ast.AsyncFunctionDef] = []
        self._l022_failure_helpers: Mapping[str, bool] = MappingProxyType({})
        self._l022_exit_status_functions: frozenset[
            ast.FunctionDef | ast.AsyncFunctionDef
        ] = frozenset()
        # Innermost enclosing function's URL path-segment names (L010)
        self._path_segment_names: frozenset[str] = frozenset()
        # Track __main__ guard depth so L005 can exempt those blocks
        self._in_main_block: int = 0

    # ── Finding creation ──────────────────────────────────────────────────────

    def _add(self, rule_id: str, node: ast.AST, message: str) -> None:
        self._findings.append(
            make_finding(
                filename=self._filename,
                rule_id=rule_id,
                node=node,
                message=message,
                directives=self._directives,
            )
        )

    # ── Context management ────────────────────────────────────────────────────

    def visit_Module(self, node: ast.Module) -> None:
        self._bounded_loop_caps = collect_bounded_loop_caps(node)
        self._int_constants = collect_int_constants(node)
        self._l022_failure_helpers, self._l022_exit_status_functions = (
            _collect_l022_module_context(node)
        )
        self.generic_visit(node)

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        # Reset loop/except context: handlers in a nested function are not
        # "inside" the outer function's loop or except block.
        self._visit_function(node)

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        self._visit_function(node)

    def _visit_function(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        saved_loops = self._loop_stack
        saved_excepts = self._except_stack
        saved_segments = self._path_segment_names
        self._loop_stack = []
        self._except_stack = []
        self._path_segment_names = collect_path_segment_names(node)
        self._function_stack.append(node)
        self.generic_visit(node)
        self._function_stack.pop()
        self._loop_stack = saved_loops
        self._except_stack = saved_excepts
        self._path_segment_names = saved_segments

    def visit_For(self, node: ast.For) -> None:
        self._loop_stack.append(node)
        self.generic_visit(node)
        self._loop_stack.pop()

    def visit_AsyncFor(self, node: ast.AsyncFor) -> None:
        self._loop_stack.append(node)
        self.generic_visit(node)
        self._loop_stack.pop()

    def visit_While(self, node: ast.While) -> None:
        self._loop_stack.append(node)
        self.generic_visit(node)
        self._loop_stack.pop()

    def visit_ExceptHandler(self, node: ast.ExceptHandler) -> None:
        self._except_stack.append(node)
        self._check_l004_in_handler(node)
        self.generic_visit(node)
        self._except_stack.pop()

    def visit_If(self, node: ast.If) -> None:
        in_main = _is_main_guard(node.test)
        if in_main:
            self._in_main_block += 1
        self.generic_visit(node)
        if in_main:
            self._in_main_block -= 1

    # ── Call dispatch ─────────────────────────────────────────────────────────

    def visit_Call(self, node: ast.Call) -> None:
        # Format rules
        self._check_l001(node)
        self._check_l003(node)
        self._check_l011(node)
        self._check_l014(node)
        self._check_l018(node)
        self._check_l020(node)
        # Level rules
        self._check_l006(node)
        self._check_l007(node)
        self._check_l017(node)
        self._check_l022(node)
        # Security
        self._check_l010(node)
        # Performance
        self._check_l008(node)
        # Config / crash rules
        self._check_l012(node)
        self._check_l013(node)
        self._check_l015(node)
        # Print
        if not self._in_main_block:
            self._check_l005(node)
        self.generic_visit(node)

    # ── Expression dispatch (for bare calls) ──────────────────────────────────

    def visit_Expr(self, node: ast.Expr) -> None:
        """Check L019 — discarded bind() result (only meaningful on bare exprs)."""
        call = node.value
        if isinstance(call, ast.Await):
            call = call.value
        if isinstance(call, ast.Call):
            self._check_l019(call)
        self.generic_visit(node)


# ---------------------------------------------------------------------------
# Module-level factory
# ---------------------------------------------------------------------------


def build_checker(
    text: str,
    file: str,
    directives: dict[int, _IgnoreDirective],
) -> tuple[Checker, ast.Module] | None:
    """Parse *text* and build a ready-to-run Checker.

    Returns ``None`` on ``SyntaxError`` so callers can skip the file cleanly.
    """
    try:
        tree = ast.parse(text, filename=file)
    except SyntaxError:
        return None
    framework = detect_framework(tree)
    adapter = is_adapter_file(tree)
    logging_module_names, logging_warn_names = collect_logging_aliases(tree)
    checker = Checker(
        filename=file,
        directives=directives,
        framework=framework,
        adapter_file=adapter,
        logging_module_names=logging_module_names,
        logging_warn_names=logging_warn_names,
        script_file=is_script_file(text, tree),
        redacted_names=collect_redacted_names(tree),
    )
    return checker, tree
