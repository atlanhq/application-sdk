"""E024 ResponseErrorIgnored — an error inside a successful response is only logged or skipped.

Some sources answer HTTP 200 and put the failure in the body: a GraphQL ``errors``
list, a per-row ``error``, a ``schemaRetrievalError``.  Code that reads that field and
then only logs it, or skips the row, treats the response as complete.  Publish then
deletes whatever the source left out.  There is no failed status and no ``except``, so
E007, E014 and E020 cannot see it.

A finding needs all of:

* an ``if`` whose test is the *presence* of an error field: ``"error" in row``,
  ``row.get("error")``, ``row["error"]``, or a name bound from one of those.  An error
  field is a key that ends in ``error`` / ``errors``, or ``unreachable``;
* a body that holds only log calls, ``continue``, ``pass`` and counters;
* nothing else in the function that acts on the error: raises, returns, stores or
  records it.  A counter counts only when the function tests or passes it on; a
  returned count does not say which assets are missing.

Not reported: a ``continue`` that retries (the loop is a ``while`` or iterates
``range(...)``), preflight code, and a test that compares or classifies the error.

Ceiling: a field the code never reads cannot be seen here, and most code that reads a
response without looking for an error is correct.  That question belongs to reviewer
principle FP01.
"""

from __future__ import annotations

import ast
import re
from collections.abc import Iterator
from typing import TYPE_CHECKING

from .._ast_common import leaf_name
from ._helpers import _is_log_call_stmt

_ERROR_KEY = re.compile(r"(?:^|[a-z_])errors?$|^unreachable$", re.IGNORECASE)


def _read_key(node: ast.expr) -> ast.expr | None:
    """The mapping *node* reads an error field from: ``m`` in ``m.get("error")`` / ``m["error"]``."""
    if isinstance(node, ast.BoolOp) and isinstance(node.op, ast.Or):
        return _read_key(node.values[0])  # ``body.get("errors") or []``
    if (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "get"
        and node.args
    ):
        key, owner = node.args[0], node.func.value
    elif isinstance(node, ast.Subscript):
        key, owner = node.slice, node.value
    else:
        return None
    return owner if _is_error_key(key) else None


def _is_error_key(node: ast.expr) -> bool:
    return (
        isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and _ERROR_KEY.search(node.value) is not None
    )


def _error_names(function: ast.AST) -> frozenset[str]:
    """Names whose every plain assignment in *function* reads an error field."""
    reads: set[str] = set()
    other: set[str] = set()
    for node in ast.walk(function):
        if isinstance(node, ast.Assign):
            targets, value = node.targets, node.value
        elif isinstance(node, (ast.AnnAssign, ast.NamedExpr)) and node.value:
            targets, value = [node.target], node.value
        else:
            continue
        for target in targets:
            if isinstance(target, ast.Name):
                (other if _read_key(value) is None else reads).add(target.id)
    return frozenset(reads - other)


def _is_mapping(name: ast.expr, function: ast.AST) -> bool:
    """Whether *function* reads *name* by key, so ``"error" in name`` is not a text search."""
    wanted = ast.dump(name)
    return any(
        (
            isinstance(node, ast.Subscript)
            and isinstance(node.slice, ast.Constant)
            and isinstance(node.slice.value, str)
            and ast.dump(node.value) == wanted
        )
        or (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "get"
            and ast.dump(node.func.value) == wanted
        )
        for node in ast.walk(function)
    )


def _tests_presence(
    test: ast.expr, names: frozenset[str], function: ast.AST
) -> ast.expr | None:
    """The part of *test* that is true because an error field is present, or None."""
    if isinstance(test, ast.BoolOp) and isinstance(test.op, ast.Or):
        parts = (_tests_presence(value, names, function) for value in test.values)
        return next((part for part in parts if part is not None), None)
    if isinstance(test, ast.NamedExpr):
        return test.target if _read_key(test.value) is not None else None
    if isinstance(test, ast.Compare) and len(test.ops) == 1:
        right = test.comparators[0]
        if isinstance(test.ops[0], ast.In) and _is_error_key(test.left):
            return test.left if _is_mapping(right, function) else None
        if (
            isinstance(test.ops[0], ast.IsNot)
            and isinstance(right, ast.Constant)
            and right.value is None
        ):
            return _tests_presence(test.left, names, function)
        return None
    if isinstance(test, ast.Name):
        return test if test.id in names else None
    return test if _read_key(test) is not None else None


def _counter(stmt: ast.stmt) -> str | None:
    """``n`` in ``n += 1`` or ``n += len(...)``, else None (``text += "..."`` is no count)."""
    if (
        isinstance(stmt, ast.AugAssign)
        and isinstance(stmt.target, ast.Name)
        and (
            (isinstance(stmt.value, ast.Constant) and isinstance(stmt.value.value, int))
            or (
                isinstance(stmt.value, ast.Call) and leaf_name(stmt.value.func) == "len"
            )
        )
    ):
        return stmt.target.id
    return None


def _only_notes(body: list[ast.stmt]) -> bool:
    return all(
        isinstance(stmt, (ast.Continue, ast.Pass))
        or _is_log_call_stmt(stmt)
        or _counter(stmt) is not None
        for stmt in body
    )


def _acting_parts(function: ast.AST) -> Iterator[ast.AST]:
    """The parts of *function* where using an error means the code acts on it."""
    for node in ast.walk(function):
        if isinstance(node, (ast.Return, ast.Raise, ast.Yield)):
            yield node
        elif isinstance(node, ast.If):
            if any(
                isinstance(inner, (ast.Raise, ast.Return))
                for stmt in node.body
                for inner in ast.walk(stmt)
            ):
                yield node.test
        elif isinstance(node, ast.Assign):
            if any(not isinstance(target, ast.Name) for target in node.targets):
                yield node.value
        elif isinstance(node, ast.Expr) and not _is_log_call_stmt(node):
            yield node  # called for its effect: record(errors), failures.extend(errors)


def _mentions(part: ast.AST, names: set[str], *, by_key: bool) -> bool:
    return any(
        (isinstance(node, ast.Name) and node.id in names)
        or (by_key and isinstance(node, ast.expr) and _is_error_key(node))
        for node in ast.walk(part)
    )


def _retries(body: list[ast.stmt], loop: ast.AST | None) -> bool:
    """Whether a ``continue`` in *body* runs the same request again."""
    if not any(isinstance(stmt, ast.Continue) for stmt in body):
        return False
    return isinstance(loop, ast.While) or (
        isinstance(loop, (ast.For, ast.AsyncFor))
        and isinstance(loop.iter, ast.Call)
        and leaf_name(loop.iter.func) == "range"
    )


class ResponseErrorMixin:
    """Rule method for E024 (error in a successful response only logged or skipped)."""

    if TYPE_CHECKING:
        _function_stack: list[ast.FunctionDef | ast.AsyncFunctionDef]
        _loop_stack: list[ast.For | ast.AsyncFor | ast.While]
        _preflight_lines: frozenset[int]

        def _add(self, rule_id: str, node: ast.AST, message: str) -> None: ...

    def _check_e024(self, node: ast.If) -> None:
        if not self._function_stack or not _only_notes(node.body):
            return
        function = self._function_stack[-1]
        if any(f.lineno in self._preflight_lines for f in self._function_stack):
            return
        if _retries(node.body, self._loop_stack[-1] if self._loop_stack else None):
            return
        aliases = _error_names(function)
        found = _tests_presence(node.test, aliases, function)
        if found is None:
            return
        counters = {name for stmt in node.body if (name := _counter(stmt))}
        by_key = not isinstance(found, ast.Name)
        # A direct test names no variable: any name that holds the error may act on it.
        error = set(aliases) if by_key else {found.id}
        for part in _acting_parts(function):
            names = error if isinstance(part, ast.Return) else error | counters
            if _mentions(part, names, by_key=by_key):
                return
        self._add(
            "E024",
            node,
            "the response carries an error, but the code only logs or skips it, so "
            "the run treats a partial answer as complete and Publish deletes what is "
            "missing. Raise a typed error if the whole request failed. If only part "
            "of the source is missing, call record_fetch_failure with a scope for it. "
            "If no asset is lost, or an earlier step already recorded it, suppress with "
            "that reason.",
        )
