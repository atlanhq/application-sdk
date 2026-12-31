"""AST helpers shared across L-series rule modules."""

from __future__ import annotations

import ast
from pathlib import PurePosixPath
from typing import Literal, TypeGuard

from .._ast_common._exc_info import has_exc_info_traceback
from .._ast_common._names import leaf_name
from ._constants import (
    ADAPTER_MARKERS,
    CREDENTIAL_LABEL_SUFFIXES,
    CREDENTIAL_VALUE_SUFFIXES,
    LOG_METHODS,
    LOGGER_NAMES,
    RESOURCE_TOKEN_AUTH_QUALIFIERS,
)

Framework = Literal["stdlib", "structlog", "loguru", "unknown"]

# Dev-harness exemption for the block-tier L002 rule (mirrors the S-series
# policy in ``checks/security``): ``run_dev*.py`` and anything under
# ``scripts/`` are local dev entry points, never shipped workflow code, so
# the correlation-ID/provenance argument behind L002 does not apply there.
_HARNESS_DIRS: frozenset[str] = frozenset({"scripts"})


def is_dev_harness(rel_path: str) -> bool:
    """True when *rel_path* is a dev harness (``scripts/`` or ``run_dev*.py``).

    *rel_path* is a repo-root-relative path string as carried on findings.
    Used by the L002 cross-file pass; test files are already excluded by the
    shared discovery walk and need no handling here.
    """
    parts = PurePosixPath(rel_path.replace("\\", "/")).parts
    if parts and parts[-1].startswith("run_dev"):
        return True
    return bool(set(parts[:-1]) & _HARNESS_DIRS)


# ---------------------------------------------------------------------------
# Framework detection
# ---------------------------------------------------------------------------


def detect_framework(tree: ast.Module) -> Framework:
    """Scan module-level imports and return the logging framework in use.

    Priority: structlog > loguru > stdlib.  When a file imports both stdlib
    ``logging`` and a higher-level framework (common in adapters), the
    higher-level framework wins.
    """
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                root = alias.name.split(".")[0]
                if root == "structlog":
                    found.add("structlog")
                elif root == "loguru":
                    found.add("loguru")
                elif root == "logging":
                    found.add("stdlib")
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            root = module.split(".")[0]
            if root == "structlog":
                found.add("structlog")
            elif root == "loguru":
                found.add("loguru")
            elif root == "logging":
                found.add("stdlib")
    if "structlog" in found:
        return "structlog"
    if "loguru" in found:
        return "loguru"
    if "stdlib" in found:
        return "stdlib"
    return "unknown"


def collect_logging_aliases(
    tree: ast.Module,
) -> tuple[frozenset[str], frozenset[str]]:
    """Return ``(logging_module_names, warn_function_names)`` for *tree*.

    *logging_module_names* — all names bound to the ``logging`` module itself,
    e.g. ``{"logging", "L"}`` after ``import logging as L``.  Always includes
    ``"logging"``.

    *warn_function_names* — all names bound to ``logging.warn`` via a
    ``from logging import warn [as X]`` import, e.g. ``{"warn", "log_warn"}``.
    """
    module_names: set[str] = {"logging"}
    warn_names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.split(".")[0] == "logging":
                    module_names.add(alias.asname or alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom):
            if (node.module or "").split(".")[0] == "logging":
                for alias in node.names:
                    if alias.name == "warn":
                        warn_names.add(alias.asname or "warn")
    return frozenset(module_names), frozenset(warn_names)


# ---------------------------------------------------------------------------
# Logger-call recognition
# ---------------------------------------------------------------------------


def is_logger_call(
    node: ast.Call,
    module_names: frozenset[str] = frozenset({"logging"}),
) -> bool:
    """True if *node* is a recognised ``logger.<method>(...)`` call.

    Matches:
    * Named-variable receivers in ``LOGGER_NAMES`` (``logger.info(...)``)
    * Module-level stdlib form — any name in *module_names*
      (``logging.info(...)``, ``L.info(...)`` after ``import logging as L``)
    * Attribute receivers whose terminal attr is in ``LOGGER_NAMES``
      (``self.logger.error(...)``, ``cls._logger.warning(...)``)

    Pass ``module_names=self._logging_module_names`` from mixin call sites so
    that files using ``import logging as L`` are not silently skipped.

    Note: receiver must be a simple ``Name`` or a one-level ``Attribute``
    (e.g. ``self.logger``).  Deeper chains (``self.x.y.logger``) are not
    matched to keep false-positive risk low.
    """
    func = node.func
    if not isinstance(func, ast.Attribute):
        return False
    if func.attr not in LOG_METHODS:
        return False
    obj = func.value
    if isinstance(obj, ast.Name):
        return obj.id in LOGGER_NAMES or obj.id in module_names
    # Accept self.logger / cls._logger — one-level attribute receiver
    if isinstance(obj, ast.Attribute):
        return obj.attr in LOGGER_NAMES
    return False


def get_logger_method(
    node: ast.Call,
    module_names: frozenset[str] = frozenset({"logging"}),
) -> str | None:
    """Return the method name when *node* is a logger call, else ``None``.

    Pass ``module_names=self._logging_module_names`` from mixin call sites so
    that aliased stdlib imports (``import logging as L``) are not skipped.
    """
    if not isinstance(node.func, ast.Attribute):
        return None
    attr = node.func.attr
    if attr not in LOG_METHODS:
        return None
    obj = node.func.value
    if isinstance(obj, ast.Name) and (obj.id in LOGGER_NAMES or obj.id in module_names):
        return attr
    if isinstance(obj, ast.Attribute) and obj.attr in LOGGER_NAMES:
        return attr
    return None


def has_exc_info_true(call: ast.Call, exception_name: str | None = None) -> bool:
    """True if the call has literal or current-exception ``exc_info``.

    Thin alias over :func:`_ast_common.has_exc_info_traceback` — the E-series
    shares the same predicate, and keeping one definition is what stops
    ``exc_info=exc`` being silent for one series and a finding for the other.
    """
    return has_exc_info_traceback(call, exception_name)


def has_exc_info_kwarg(call: ast.Call) -> bool:
    """True if the call has any ``exc_info=`` keyword (regardless of value)."""
    return any(kw.arg == "exc_info" for kw in call.keywords)


# ---------------------------------------------------------------------------
# Adapter-file detection
# ---------------------------------------------------------------------------


def is_adapter_file(tree: ast.Module) -> bool:
    """True if this file defines the logging adapter.

    Files that define ``AtlanLoggerAdapter`` or ``get_logger`` at module
    top-level are the logging infrastructure itself and are entirely exempt
    from L017 (.exception() shim) and L018 (kwargs in the factory / adapter
    body).  The exemption is whole-file, not method-scoped.

    Only top-level definitions are checked (``tree.body``): a nested method
    named ``get_logger`` inside an unrelated class must not exempt the file.
    """
    for node in tree.body:
        if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            if node.name in ADAPTER_MARKERS:
                return True
    return False


# ---------------------------------------------------------------------------
# Loop-bound detection
# ---------------------------------------------------------------------------


# Builtins whose call semantics the cap analysis relies on.
_CAP_BUILTINS: frozenset[str] = frozenset({"range", "zip"})


def _shadowed_builtins(tree: ast.Module) -> frozenset[str]:
    """Return the cap-relevant builtins rebound anywhere in the module.

    Over-approximates on purpose: a binding of ``range``/``zip`` in any scope
    (assignment, parameter, import, def/class, global, except/match capture)
    or a star import means a call spelled that way may not be the builtin, so
    loops over it get no cap.
    """
    bound: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and not isinstance(node.ctx, ast.Load):
            bound.add(node.id)
        elif isinstance(node, ast.arg):
            bound.add(node.arg)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            bound.add(node.name)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            for alias in node.names:
                if alias.name == "*":
                    return _CAP_BUILTINS
                bound.add(alias.asname or alias.name.split(".")[0])
        elif isinstance(node, (ast.Global, ast.Nonlocal)):
            bound.update(node.names)
        elif isinstance(node, (ast.ExceptHandler, ast.MatchAs, ast.MatchStar)):
            if node.name:
                bound.add(node.name)
        elif isinstance(node, ast.MatchMapping) and node.rest:
            bound.add(node.rest)
    return _CAP_BUILTINS & frozenset(bound)


def _is_builtin_call(
    expression: ast.AST | None, name: str, shadowed: frozenset[str]
) -> TypeGuard[ast.Call]:
    return (
        isinstance(expression, ast.Call)
        and isinstance(expression.func, ast.Name)
        and expression.func.id == name
        and name not in shadowed
    )


def _mapping_items_receiver(iterable: ast.expr) -> ast.expr | None:
    """Return the receiver of a no-argument ``mapping.items()`` call."""
    if (
        isinstance(iterable, ast.Call)
        and isinstance(iterable.func, ast.Attribute)
        and iterable.func.attr == "items"
        and not iterable.args
        and not iterable.keywords
    ):
        return iterable.func.value
    return None


def _literal_iterable_cap(
    iterable: ast.expr, shadowed: frozenset[str] = frozenset()
) -> int | None:
    """Return a proven upper bound for a directly literal iterable."""
    if _is_builtin_call(iterable, "range", shadowed):
        if len(iterable.args) == 1 and not iterable.keywords:
            arg = iterable.args[0]
            if isinstance(arg, ast.Constant) and isinstance(arg.value, int):
                return max(int(arg.value), 0)
    if isinstance(iterable, (ast.List, ast.Tuple, ast.Set)):
        if any(isinstance(element, ast.Starred) for element in iterable.elts):
            return None
        return len(iterable.elts)
    if isinstance(iterable, ast.Dict):
        if any(key is None for key in iterable.keys):
            return None
        return len(iterable.keys)
    mapping = _mapping_items_receiver(iterable)
    if isinstance(mapping, ast.Dict):
        return _literal_iterable_cap(mapping, shadowed)
    return None


def _function_scope_nodes(
    function: ast.FunctionDef | ast.AsyncFunctionDef,
) -> list[ast.AST]:
    """Yield nodes in one function body, excluding nested scopes/comprehensions."""
    nested_scopes = (
        ast.FunctionDef,
        ast.AsyncFunctionDef,
        ast.ClassDef,
        ast.Lambda,
        ast.ListComp,
        ast.SetComp,
        ast.DictComp,
        ast.GeneratorExp,
    )
    pending = list(reversed(function.body))
    nodes: list[ast.AST] = []
    while pending:
        node = pending.pop()
        if isinstance(node, nested_scopes):
            continue
        nodes.append(node)
        pending.extend(reversed(list(ast.iter_child_nodes(node))))
    return nodes


def _function_store_counts(
    function: ast.FunctionDef | ast.AsyncFunctionDef,
) -> dict[str, int]:
    """Count every binding of each name in *function*'s own scope.

    Plain ``ast.Name`` stores are not the only way to rebind a local: match
    captures, ``except ... as``, imports and nested ``def``/``class`` names all
    bind a name without an ``ast.Name`` store node. Missing any of them lets a
    later rebind replace a proven-small iterable unnoticed, so over-counting is
    the safe direction.
    """
    counts: dict[str, int] = {}

    def bind(name: str | None) -> None:
        if name is not None:
            counts[name] = counts.get(name, 0) + 1

    # *function* itself is included so defs written directly in its body,
    # which _function_scope_nodes skips as nested scopes, still count.
    for node in [function, *_function_scope_nodes(function)]:
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
            bind(node.id)
        elif isinstance(node, (ast.MatchAs, ast.MatchStar)):
            bind(node.name)
        elif isinstance(node, ast.MatchMapping):
            bind(node.rest)
        elif isinstance(node, ast.ExceptHandler):
            bind(node.name)
        elif isinstance(node, ast.alias):
            bind((node.asname or node.name).split(".")[0])
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                bind(child.name)
    return counts


def _direct_assignment_values(
    function: ast.FunctionDef | ast.AsyncFunctionDef,
) -> list[tuple[ast.expr, ast.expr, ast.stmt]]:
    """Return assignments in function suites and straight-line try/with bodies.

    A try/with-body assignment can be skipped when an earlier statement raises
    into a handler or a suppressing context manager, so a later read may still
    see the name's previous value. For a local that previous state is unbound
    (no iteration happens), but a function parameter keeps the caller's value,
    so a try/with-body rebinding of a parameter proves nothing.
    """
    arguments = function.args
    parameters = {
        argument.arg
        for argument in (
            *arguments.posonlyargs,
            *arguments.args,
            *arguments.kwonlyargs,
            *(a for a in (arguments.vararg, arguments.kwarg) if a is not None),
        )
    }
    assignments: list[tuple[ast.expr, ast.expr, ast.stmt]] = []
    pending: list[tuple[ast.stmt, bool]] = [
        (statement, False) for statement in reversed(function.body)
    ]
    while pending:
        statement, guarded = pending.pop()
        if isinstance(statement, ast.Assign):
            targets = list(statement.targets)
            value = statement.value
        elif isinstance(statement, ast.AnnAssign) and statement.value is not None:
            targets = [statement.target]
            value = statement.value
        else:
            if isinstance(statement, (ast.Try, ast.With, ast.AsyncWith)):
                pending.extend((child, True) for child in reversed(statement.body))
            continue
        assignments.extend(
            (target, value, statement)
            for target in targets
            if not (
                guarded and isinstance(target, ast.Name) and target.id in parameters
            )
        )
    return assignments


def _is_literal_binding_store(
    node: ast.Name, parents: dict[ast.AST, ast.AST], shadowed: frozenset[str]
) -> bool:
    statement = parents.get(node)
    if isinstance(statement, ast.Assign):
        return (
            len(statement.targets) == 1
            and statement.targets[0] is node
            and _literal_iterable_cap(statement.value, shadowed) is not None
        )
    if isinstance(statement, ast.AnnAssign):
        return (
            statement.target is node
            and _literal_iterable_cap(statement.value, shadowed) is not None
        )
    return False


def _is_loop_source_reference(
    node: ast.Name, parents: dict[ast.AST, ast.AST], shadowed: frozenset[str]
) -> bool:
    parent = parents.get(node)
    if isinstance(parent, (ast.For, ast.AsyncFor)) and parent.iter is node:
        return True
    if isinstance(parent, ast.IfExp) and (parent.body is node or parent.orelse is node):
        loop = parents.get(parent)
        return isinstance(loop, (ast.For, ast.AsyncFor)) and loop.iter is parent
    if isinstance(parent, ast.Attribute) and parent.value is node:
        call = parents.get(parent)
        if (
            isinstance(call, ast.Call)
            and call.func is parent
            and parent.attr == "items"
            and _mapping_items_receiver(call) is node
        ):
            loop = parents.get(call)
            return isinstance(loop, (ast.For, ast.AsyncFor)) and loop.iter is call
    if _is_builtin_call(parent, "zip", shadowed):
        if node not in parent.args:
            return False
        loop = parents.get(parent)
        return isinstance(loop, (ast.For, ast.AsyncFor)) and loop.iter is parent
    return False


def _local_literal_bindings(
    function: ast.FunctionDef | ast.AsyncFunctionDef,
    parents: dict[ast.AST, ast.AST],
    shadowed: frozenset[str],
) -> dict[str, tuple[int, int]]:
    """Map unambiguous, unmutated local literal iterables to their caps."""
    store_counts = _function_store_counts(function)
    # global/nonlocal names can be rebound by other scopes between the
    # assignment and the loop, so their literal cap proves nothing.
    non_local = {
        name
        for node in _function_scope_nodes(function)
        if isinstance(node, (ast.Global, ast.Nonlocal))
        for name in node.names
    }
    bindings: dict[str, tuple[int, int]] = {}
    for target, value, statement in _direct_assignment_values(function):
        if (
            not isinstance(target, ast.Name)
            or store_counts.get(target.id) != 1
            or target.id in non_local
        ):
            continue
        references = [
            node
            for node in ast.walk(function)
            if isinstance(node, ast.Name) and node.id == target.id
        ]
        if any(
            _enclosing_function(node, parents) is not function
            or not (
                _is_literal_binding_store(node, parents, shadowed)
                if isinstance(node.ctx, ast.Store)
                else _is_loop_source_reference(node, parents, shadowed)
                if isinstance(node.ctx, ast.Load)
                else False
            )
            for node in references
        ):
            continue
        cap = _literal_iterable_cap(value, shadowed)
        if cap is not None:
            bindings[target.id] = (cap, statement.lineno)
    return bindings


def _iterable_cap(
    iterable: ast.expr, local_caps: dict[str, int], shadowed: frozenset[str]
) -> int | None:
    cap = _literal_iterable_cap(iterable, shadowed)
    if cap is not None:
        return cap
    if isinstance(iterable, ast.IfExp):
        body_cap = _iterable_cap(iterable.body, local_caps, shadowed)
        else_cap = _iterable_cap(iterable.orelse, local_caps, shadowed)
        if body_cap is None or else_cap is None:
            return None
        return max(body_cap, else_cap)
    if isinstance(iterable, ast.Name):
        return local_caps.get(iterable.id)
    mapping = _mapping_items_receiver(iterable)
    if isinstance(mapping, ast.Name):
        return local_caps.get(mapping.id)
    if _is_builtin_call(iterable, "zip", shadowed):
        if not iterable.args:
            return 0
        known_caps = [
            arg_cap
            for arg in iterable.args
            if (arg_cap := _iterable_cap(arg, local_caps, shadowed)) is not None
        ]
        return min(known_caps) if known_caps else None
    return None


def _caps_before(bindings: dict[str, tuple[int, int]], line: int) -> dict[str, int]:
    return {
        name: cap
        for name, (cap, assignment_line) in bindings.items()
        if assignment_line < line
    }


def _mapping_get_parts(expression: ast.expr) -> tuple[ast.expr, ast.expr] | None:
    """Return the receiver and explicit default for a positional ``dict.get``."""
    if (
        not isinstance(expression, ast.Call)
        or not isinstance(expression.func, ast.Attribute)
        or expression.func.attr != "get"
        or len(expression.args) != 2
        or expression.keywords
    ):
        return None
    return expression.func.value, expression.args[1]


def _literal_mapping_get_cap(
    mapping: ast.Dict, default: ast.expr, shadowed: frozenset[str]
) -> int | None:
    """Prove the maximum iterable length returned by a literal mapping's ``get``."""
    if any(key is None for key in mapping.keys):
        return None
    caps = [_literal_iterable_cap(value, shadowed) for value in mapping.values]
    default_cap = _literal_iterable_cap(default, shadowed)
    if default_cap is None or any(cap is None for cap in caps):
        return None
    return max([default_cap, *(cap for cap in caps if cap is not None)])


def _statement_suite_and_index(
    statement: ast.stmt, parents: dict[ast.AST, ast.AST]
) -> tuple[list[ast.AST], int] | None:
    """Return the containing statement list and *statement*'s index in it."""
    parent = parents.get(statement)
    if parent is None:
        return None
    for _, values in ast.iter_fields(parent):
        if isinstance(values, list):
            index = next(
                (index for index, value in enumerate(values) if value is statement),
                None,
            )
            if index is not None:
                return values, index
    return None


def _simple_name_assignment(
    statement: ast.stmt,
) -> tuple[ast.Name, ast.expr] | None:
    """Return the target and value of a single-name assignment statement."""
    if isinstance(statement, ast.Assign) and len(statement.targets) == 1:
        target = statement.targets[0]
        value = statement.value
    elif isinstance(statement, ast.AnnAssign) and statement.value is not None:
        target = statement.target
        value = statement.value
    else:
        return None
    return (target, value) if isinstance(target, ast.Name) else None


def _preceding_name_assignment(
    name: str, before: ast.stmt, parents: dict[ast.AST, ast.AST]
) -> tuple[ast.Name, ast.expr, ast.stmt] | None:
    """Find the nearest direct assignment to *name* earlier in *before*'s suite."""
    suite_info = _statement_suite_and_index(before, parents)
    if suite_info is None:
        return None
    suite, index = suite_info
    for statement in reversed(suite[:index]):
        if not isinstance(statement, ast.stmt):
            continue
        binding = _simple_name_assignment(statement)
        if binding is not None and binding[0].id == name:
            return binding[0], binding[1], statement
    return None


def _is_length_reference(
    node: ast.Name, parents: dict[ast.AST, ast.AST], shadowed: frozenset[str]
) -> bool:
    """True when *node* is the sole argument to the unshadowed builtin ``len``."""
    call = parents.get(node)
    return (
        isinstance(call, ast.Call)
        and _is_builtin_call(call, "len", shadowed)
        and len(call.args) == 1
        and call.args[0] is node
        and not call.keywords
    )


def _is_truthiness_reference(node: ast.Name, parents: dict[ast.AST, ast.AST]) -> bool:
    """True when *node* is read directly as an ``if`` truthiness test."""
    parent = parents.get(node)
    if isinstance(parent, ast.If) and parent.test is node:
        return True
    if isinstance(parent, ast.UnaryOp) and isinstance(parent.op, ast.Not):
        ancestor = parents.get(parent)
        return isinstance(ancestor, ast.If) and ancestor.test is parent
    return False


def _function_nonlocal_names(
    function: ast.FunctionDef | ast.AsyncFunctionDef,
) -> set[str]:
    return {
        name
        for node in _function_scope_nodes(function)
        if isinstance(node, (ast.Global, ast.Nonlocal))
        for name in node.names
    }


def _function_parameter_names(
    function: ast.FunctionDef | ast.AsyncFunctionDef,
) -> set[str]:
    arguments = function.args
    parameters = [
        *arguments.posonlyargs,
        *arguments.args,
        *arguments.kwonlyargs,
    ]
    if arguments.vararg is not None:
        parameters.append(arguments.vararg)
    if arguments.kwarg is not None:
        parameters.append(arguments.kwarg)
    return {argument.arg for argument in parameters}


def _is_read_only_loop_binding(
    target: ast.Name,
    function: ast.FunctionDef | ast.AsyncFunctionDef,
    parents: dict[ast.AST, ast.AST],
    shadowed: frozenset[str],
) -> bool:
    """True when a local binding is only measured or used as a loop source."""
    name = target.id
    if _function_store_counts(function).get(
        name
    ) != 1 or name in _function_nonlocal_names(function):
        return False
    references = [
        node
        for node in ast.walk(function)
        if isinstance(node, ast.Name) and node.id == name
    ]
    return all(
        _enclosing_function(node, parents) is function
        and (
            node is target
            or (
                isinstance(node.ctx, ast.Load)
                and (
                    _is_loop_source_reference(node, parents, shadowed)
                    or _is_length_reference(node, parents, shadowed)
                    or _is_truthiness_reference(node, parents)
                )
            )
        )
        for node in references
    )


def _literal_mapping_get_loop_cap(
    loop: ast.For | ast.AsyncFor,
    function: ast.FunctionDef | ast.AsyncFunctionDef,
    parents: dict[ast.AST, ast.AST],
    shadowed: frozenset[str],
) -> int | None:
    """Prove a loop cap for a local, unmutated literal mapping's ``get`` result."""
    if not isinstance(loop.iter, ast.Name):
        return None
    result_binding = _preceding_name_assignment(loop.iter.id, loop, parents)
    if result_binding is None:
        return None
    result_target, expression, result_statement = result_binding
    if not _is_read_only_loop_binding(result_target, function, parents, shadowed):
        return None
    get_parts = _mapping_get_parts(expression)
    if get_parts is None:
        return None
    receiver, default = get_parts
    if isinstance(receiver, ast.Dict):
        mapping = receiver
    elif isinstance(receiver, ast.Name):
        mapping_binding = _preceding_name_assignment(
            receiver.id, result_statement, parents
        )
        if mapping_binding is None:
            return None
        mapping_target, mapping_expression, _ = mapping_binding
        if not isinstance(mapping_expression, ast.Dict):
            return None
        mapping_name = mapping_target.id
        if _function_store_counts(function).get(
            mapping_name
        ) != 1 or mapping_name in _function_nonlocal_names(function):
            return None
        references = [
            node
            for node in ast.walk(function)
            if isinstance(node, ast.Name) and node.id == mapping_name
        ]
        if any(
            _enclosing_function(node, parents) is not function
            or (node is not mapping_target and node is not receiver)
            for node in references
        ):
            return None
        mapping = mapping_expression
    else:
        return None
    return _literal_mapping_get_cap(mapping, default, shadowed)


def _captured_mapping_items_loop_cap(
    loop: ast.For | ast.AsyncFor,
    function: ast.FunctionDef | ast.AsyncFunctionDef,
    parents: dict[ast.AST, ast.AST],
    shadowed: frozenset[str],
) -> int | None:
    """Prove the cap of a nested function's read-only captured mapping loop."""
    receiver = _mapping_items_receiver(loop.iter)
    if not isinstance(receiver, ast.Name):
        return None

    enclosing = _enclosing_function(function, parents)
    if enclosing is None:
        return None

    name = receiver.id
    if (
        name in _function_parameter_names(function)
        or _function_store_counts(function).get(name)
        or name in _function_nonlocal_names(function)
        or _function_store_counts(enclosing).get(name) != 1
        or name in _function_nonlocal_names(enclosing)
    ):
        return None

    # Single-target bindings only: ``targets = alias = {...}`` leaves an alias
    # the reference walk below cannot see, which could grow the mapping.
    binding = next(
        (
            (assignment[0], assignment[1], statement)
            for statement in enclosing.body
            if (assignment := _simple_name_assignment(statement)) is not None
            and assignment[0].id == name
        ),
        None,
    )
    if binding is None:
        return None
    target, mapping_literal, statement = binding
    if (
        not isinstance(mapping_literal, ast.Dict)
        or _literal_iterable_cap(mapping_literal, shadowed) is None
        or statement.lineno >= function.lineno
    ):
        return None

    for reference in ast.walk(enclosing):
        if (
            not isinstance(reference, ast.Name)
            or reference.id != name
            or reference is target
        ):
            continue
        scope = _enclosing_function(reference, parents)
        if scope is not enclosing and scope is not function:
            return None
        if not isinstance(reference.ctx, ast.Load) or not (
            _is_loop_source_reference(reference, parents, shadowed)
            or _is_length_reference(reference, parents, shadowed)
            or _is_truthiness_reference(reference, parents)
        ):
            return None

    return _literal_iterable_cap(mapping_literal, shadowed)


def _function_loop_caps(
    function: ast.FunctionDef | ast.AsyncFunctionDef,
    local_bindings: dict[str, tuple[int, int]],
    shadowed: frozenset[str],
    parents: dict[ast.AST, ast.AST],
) -> dict[ast.For | ast.AsyncFor, int]:
    loop_caps: dict[ast.For | ast.AsyncFor, int] = {}
    for node in _function_scope_nodes(function):
        if not isinstance(node, (ast.For, ast.AsyncFor)):
            continue
        cap = _iterable_cap(
            node.iter, _caps_before(local_bindings, node.lineno), shadowed
        )
        if cap is None:
            cap = _literal_mapping_get_loop_cap(node, function, parents, shadowed)
        if cap is None:
            cap = _captured_mapping_items_loop_cap(node, function, parents, shadowed)
        if cap is not None:
            loop_caps[node] = cap
    return loop_caps


def _parent_map(tree: ast.AST) -> dict[ast.AST, ast.AST]:
    return {
        child: parent
        for parent in ast.walk(tree)
        for child in ast.iter_child_nodes(parent)
    }


def _enclosing_function(
    node: ast.AST, parents: dict[ast.AST, ast.AST]
) -> ast.FunctionDef | ast.AsyncFunctionDef | None:
    nested_scopes = (
        ast.Lambda,
        ast.ListComp,
        ast.SetComp,
        ast.DictComp,
        ast.GeneratorExp,
        ast.ClassDef,
    )
    current = parents.get(node)
    while current is not None:
        if isinstance(current, (ast.FunctionDef, ast.AsyncFunctionDef)):
            return current
        if isinstance(current, nested_scopes):
            return None
        current = parents.get(current)
    return None


def collect_int_constants(tree: ast.Module) -> dict[str, int]:
    """``{name: value}`` for module-level ``NAME = <int literal>`` bindings.

    A name the module binds anywhere else (another assignment, a parameter, an
    import) is left out: its value at the point of use is then not known.
    """
    bindings: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and not isinstance(node.ctx, ast.Load):
            bindings.append(node.id)
        elif isinstance(node, ast.arg):
            bindings.append(node.arg)
        elif isinstance(node, ast.alias):
            bindings.append(node.asname or node.name)
    values: dict[str, int] = {}
    for statement in tree.body:
        if isinstance(statement, ast.Assign) and len(statement.targets) == 1:
            target, value = statement.targets[0], statement.value
        elif isinstance(statement, ast.AnnAssign):
            target, value = statement.target, statement.value
        else:
            continue
        if (
            isinstance(target, ast.Name)
            and isinstance(value, ast.Constant)
            and type(value.value) is int
            and bindings.count(target.id) == 1
        ):
            values[target.id] = value.value
    return values


def collect_bounded_loop_caps(tree: ast.Module) -> dict[ast.For | ast.AsyncFor, int]:
    """Prove loop caps for every ``for`` loop in the module before the checker runs.

    Beyond literal loop expressions, recognize an unambiguous local name
    assigned a small literal collection and only ever read as a loop (or
    builtin ``zip``) source in the same function. A nested function may also
    use a directly enclosing literal mapping as a read-only ``.items()`` source
    when its binding and references prove the cap. Other values do not cross a
    function boundary: a method's return value can be rebuilt by its
    constructor or replaced by a subclass override, so it is not a proof.
    Calls spelled ``range``/``zip`` count only when the module never rebinds
    those names.
    """
    parents = _parent_map(tree)
    shadowed = _shadowed_builtins(tree)
    all_loop_caps: dict[ast.For | ast.AsyncFor, int] = {}
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            bindings = _local_literal_bindings(node, parents, shadowed)
            all_loop_caps.update(_function_loop_caps(node, bindings, shadowed, parents))
    for node in ast.walk(tree):
        if isinstance(node, (ast.For, ast.AsyncFor)) and node not in all_loop_caps:
            cap = _literal_iterable_cap(node.iter, shadowed)
            if cap is not None:
                all_loop_caps[node] = cap
    return all_loop_caps


def loop_is_bounded(
    loop_node: ast.For | ast.AsyncFor,
    known_loop_caps: dict[ast.For | ast.AsyncFor, int] | None = None,
) -> bool:
    """True if the loop has a proven upper bound of at most 10 iterations.

    *known_loop_caps* (from :func:`collect_bounded_loop_caps`) is authoritative
    when given; without it only a literal ``range``/collection iterable counts.
    """
    if known_loop_caps is not None:
        cap = known_loop_caps.get(loop_node)
    else:
        cap = _literal_iterable_cap(loop_node.iter)
    return cap is not None and cap <= 10


# ---------------------------------------------------------------------------
# __main__ block detection
# ---------------------------------------------------------------------------


def main_block_lines(tree: ast.Module) -> frozenset[int]:
    """Return all line numbers that fall inside ``if __name__ == '__main__':``."""
    lines: set[int] = set()
    for node in tree.body:
        if not isinstance(node, ast.If):
            continue
        test = node.test
        if not isinstance(test, ast.Compare):
            continue
        left = test.left
        if not (isinstance(left, ast.Name) and left.id == "__name__"):
            continue
        for comp in test.comparators:
            if isinstance(comp, ast.Constant) and comp.value == "__main__":
                for child in ast.walk(node):
                    if hasattr(child, "lineno"):
                        lines.add(child.lineno)  # pyright: ignore[reportAttributeAccessIssue, reportUnknownMemberType]
                break
    return frozenset(lines)


# ---------------------------------------------------------------------------
# Credential-name heuristics
# ---------------------------------------------------------------------------


def _is_credential_value_name(name: str) -> bool:
    """True if *name* looks like a credential *value* identifier.

    A name matches when it ends with one of the credential-value suffixes and
    does NOT also end with a label suffix (``_name``, ``_type``, ``_id``, …)
    that indicates the variable holds a label rather than the secret itself.
    """
    lower = name.lower()
    # If the name ends with a label suffix, it is a label, not a value.
    if any(lower.endswith(suf) for suf in CREDENTIAL_LABEL_SUFFIXES):
        return False
    return any(lower.endswith(suf) or lower == suf for suf in CREDENTIAL_VALUE_SUFFIXES)


def is_resource_token_name(name: str) -> bool:
    """True if *name* is ``<noun>_token`` for a noun that is not an auth word.

    Many source APIs call their resource identifiers "tokens" (Mode's
    ``report_token``, ``collection_token``).  The name alone cannot tell those
    apart from a secret, so this is only ever a *precondition* for the L010
    path-segment exemption (:func:`collect_path_segment_names`), never an
    exemption by itself.  A bare ``token`` and any auth-qualified token
    (``access_token``, ``refresh_token``, ``github_token``, …) never qualify.
    """
    lower = name.lower().lstrip("_")
    if not lower.endswith("_token"):
        return False
    qualifier = lower[: -len("_token")]
    if not qualifier:
        return False
    return qualifier.rsplit("_", 1)[-1] not in RESOURCE_TOKEN_AUTH_QUALIFIERS


def _path_segment_names_in_joined_str(parts: list[ast.expr]) -> set[str]:
    """Names interpolated as a URL path segment in one f-string.

    Query-string and fragment context belongs to the whole f-string, not the
    Constant immediately before ``{name}``.  Once any Constant contains ``?``
    or ``#``, later interpolations are refused.
    """
    names: set[str] = set()
    in_query_or_fragment = False
    for i, part in enumerate(parts):
        if isinstance(part, ast.Constant) and isinstance(part.value, str):
            if "?" in part.value or "#" in part.value:
                in_query_or_fragment = True
            continue
        if in_query_or_fragment or i == 0 or not isinstance(part, ast.FormattedValue):
            continue
        name = leaf_name(part.value)
        before = parts[i - 1]
        if name is None or not (
            isinstance(before, ast.Constant) and isinstance(before.value, str)
        ):
            continue
        prefix = before.value
        if not prefix.endswith("/") or prefix.endswith("//"):
            continue
        after = parts[i + 1] if i + 1 < len(parts) else None
        if after is None or (
            isinstance(after, ast.Constant)
            and isinstance(after.value, str)
            and after.value[:1] in ("/", "?", "#", " ")
        ):
            names.add(name)
    return names


def collect_path_segment_names(func: ast.AST) -> frozenset[str]:
    """Names *func* interpolates as a URL path segment in an f-string.

    A segment is ``/{name}`` followed by ``/``, ``?``, ``#``, whitespace or the
    end of the string — ``f"/api/{ws}/reports/{report_token}/queries"``,
    ``f"queries/{rpt_token}"``.  A value that opens the authority
    (``f"https://{token}@host"``: preceded by ``//`` or followed by ``@``/``:``)
    is not a segment.

    Query-string and fragment context belongs to the whole f-string, not the
    Constant immediately before ``{name}``.  Once any Constant contains ``?``
    or ``#``, later interpolations are refused — so
    ``f"/api?prefix={prefix}/{private_token}"``,
    ``f"/search?q={foo}&path=/{report_token}"``, and
    ``f"/page#/reports/{report_token}"`` do not collect.  A ``?``/``#`` that
    *follows* the name (``f"/reports/{report_token}?page=1"``) still counts:
    the token is a path segment and the query starts after it.

    A secret is usually sent in a header or a query parameter, so a
    ``<noun>_token`` used this way within the same function is treated as a
    resource identifier — unless its noun is an auth word
    (``RESOURCE_TOKEN_AUTH_QUALIFIERS``), which covers the secrets that do ride
    in a path (webhook, bot, service URLs).  Nested functions are scanned
    separately by the caller, so their f-strings are not collected here.
    """
    names: set[str] = set()
    stack: list[ast.AST] = list(ast.iter_child_nodes(func))
    while stack:
        node = stack.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            continue
        stack.extend(ast.iter_child_nodes(node))
        if isinstance(node, ast.JoinedStr):
            names.update(_path_segment_names_in_joined_str(node.values))
    return frozenset(names)


# ---------------------------------------------------------------------------
# Script/CLI detection (L005 exemption) and redaction-placeholder tracking
# (L010 exemption) — FND-61 follow-up: rule-level fixes so fleet code does not
# need inline suppressions for these shapes.
# ---------------------------------------------------------------------------

#: Substrings that mark a string constant as a redaction placeholder.
_REDACTION_MARKERS: tuple[str, ...] = ("redact", "masked", "***", "xxxx")


def is_script_file(text: str, tree: ast.Module) -> bool:
    """True when the module is a standalone script/CLI rather than app code.

    Signals (either suffices):

    * a shebang line — the file is meant to be executed directly;
    * an ``if __name__ == "__main__":`` guard at module level — the file has a
      direct-execution entry point.

    A bare ``argparse`` import is **not** sufficient evidence on its own: a
    mixed library/CLI module imports ``argparse`` for its ``__main__`` block
    yet keeps most of its ``print()`` calls in reusable library functions
    unrelated to the CLI path, and exempting the whole file would hide those.
    Such a module almost always pairs the import with a ``__main__`` guard to
    actually run the parser, so requiring the guard keeps the exemption
    targeted at real scripts without exempting library code.

    For such files stdout is the user interface; ``print()`` is not a logging
    bypass (L005).
    """
    if text.startswith("#!"):
        return True
    for node in tree.body:
        if isinstance(node, ast.If):
            t = node.test
            if (
                isinstance(t, ast.Compare)
                and isinstance(t.left, ast.Name)
                and t.left.id == "__name__"
                and len(t.comparators) == 1
                and isinstance(t.comparators[0], ast.Constant)
                and t.comparators[0].value == "__main__"
            ):
                return True
    return False


def _is_redaction_placeholder_expr(value: ast.expr) -> bool:
    """True for ``"[REDACTED]"``-style constants, or conditionals whose every
    branch is such a constant or ``None`` (``x if cond else None``)."""
    if isinstance(value, ast.Constant):
        if value.value is None:
            return False  # bare None alone is not a placeholder
        if isinstance(value.value, str):
            lowered = value.value.lower()
            return any(m in lowered for m in _REDACTION_MARKERS)
        return False
    if isinstance(value, ast.IfExp):
        branches = (value.body, value.orelse)
        placeholderish = 0
        for b in branches:
            if isinstance(b, ast.Constant) and b.value is None:
                continue
            if _is_redaction_placeholder_expr(b):
                placeholderish += 1
            else:
                return False
        return placeholderish >= 1
    return False


def _iter_bound_names(target: ast.expr):
    """Yield every plain name bound by an assignment *target*.

    Recurses into tuple/list/starred destructuring so that
    ``password, tok = a, b`` and ``(password, *rest) = ...`` both yield their
    leaf names; attribute/subscript targets (``self.x = …``) bind no plain name
    and are skipped.
    """
    if isinstance(target, ast.Name):
        yield target.id
    elif isinstance(target, ast.Starred):
        yield from _iter_bound_names(target.value)
    elif isinstance(target, (ast.Tuple, ast.List)):
        for elt in target.elts:
            yield from _iter_bound_names(elt)


def _iter_arg_names(args: ast.arguments):
    """Yield every parameter name bound by a function/lambda signature."""
    for a in (*args.posonlyargs, *args.args, *args.kwonlyargs):
        yield a.arg
    if args.vararg is not None:
        yield args.vararg.arg
    if args.kwarg is not None:
        yield args.kwarg.arg


def _iter_match_capture_names(pattern: ast.AST):
    """Yield every name captured by a ``match`` *pattern*.

    ``case {"pw": password}:`` binds ``password``; ``case [first, *rest]:``
    binds ``first``/``rest``; ``case Point(x=px):`` binds ``px``.  ``MatchAs``
    (``case password:`` / ``case … as password:``) and ``MatchStar``
    (``case [*password]:``) carry the bound name directly; the wrapper patterns
    (``MatchValue``/``MatchSingleton``/``MatchSequence``/``MatchMapping``/
    ``MatchClass``/``MatchOr``) recurse into their sub-patterns.  ``ast.walk``
    over the pattern reaches every nested node, so the two name-bearing types
    are all that need explicit handling.
    """
    for node in ast.walk(pattern):
        if isinstance(node, ast.MatchAs):
            if node.name is not None:
                yield node.name
        elif isinstance(node, ast.MatchStar):
            if node.name is not None:
                yield node.name
        # MatchMapping.rest / MatchAs capture via .name are covered above; a
        # bare ``**rest`` in a mapping pattern lands on MatchMapping.rest.
        if isinstance(node, ast.MatchMapping) and node.rest is not None:
            yield node.rest


def collect_redacted_names(tree: ast.Module) -> frozenset[str]:
    """Names *safely* bound to a redaction placeholder, scope- and order-aware.

    ``password = "[REDACTED]" if credentials.get("password") else None`` marks
    ``password`` as a *presence indicator*: logging it discloses nothing, so
    L010 must not flag it (the check matches argument names, not values).

    The set is deliberately conservative — a name is exempt only when **every**
    binding of that name anywhere in the module is a redaction placeholder
    (or an ``Annotated``/plain annotation with no value).  This closes the
    cross-scope and rebinding bypasses:

    * **Cross-function** — a name is only exempt in the lexical scope that
      bound it to a placeholder.  ``password = "[REDACTED]"`` in ``connect``
      must not exempt ``password = creds.get("password")`` in ``reconnect``:
      the real credential value would go unflagged.  Because the two bindings
      live in different scopes, ``reconnect``'s binding is a non-placeholder,
      so the name is dropped from the exempt set entirely.

    * **Rebinding** — if a name is assigned a placeholder once and a real
      value anywhere else (either order), the placeholder does not reliably
      reach the log call, so the exemption is invalidated.  A name that is
      *only* ever rebound between placeholder literals (``x = "[REDACTED]"`` …
      ``x = "***masked***"``) stays exempt.  Note that a bare ``x = None``
      counts as a **real** binding here (``None`` alone is not a placeholder),
      so it too invalidates the exemption — the conservative, BLOCK-tier-safe
      direction.

    Every binding form counts, not just ``x = <value>``: an ``AugAssign``
    (``password += creds.get(...)``), a ``for``/``with … as``/comprehension
    target, an ``import`` binding, tuple/list/starred unpacking, an
    ``except … as`` target, a function/lambda parameter, or a ``match``
    capture pattern all (re)bind a name to a non-placeholder value, so any of
    them drops the name from the exempt set.  L010 is BLOCK tier, so the
    conservative (over-flagging) direction is the safe one — a missed exemption
    is a false positive, a kept one a leak.

    A single source-ordered walk records each binding as placeholder /
    non-placeholder / annotation; a name survives only if it has at least one
    placeholder binding and **no** non-placeholder binding.
    """
    # name -> [saw_placeholder_binding, saw_real_binding]
    state: dict[str, list[bool]] = {}

    def record(name: str, placeholder: bool | None) -> None:
        saw_placeholder, saw_real = state.get(name, [False, False])
        if placeholder is True:
            saw_placeholder = True
        elif placeholder is False:
            saw_real = True
        # placeholder is None → bare annotation; leaves both flags unchanged
        state[name] = [saw_placeholder, saw_real]

    def record_target(target: ast.expr, placeholder: bool) -> None:
        for name in _iter_bound_names(target):
            record(name, placeholder)

    class _Binder(ast.NodeVisitor):
        """Visit bindings in source order, tracking placeholder-ness.

        Every visitor ends in ``generic_visit``, so nested scopes are entered
        and every function/class body is walked — a binding in any scope
        counts toward that name's module-wide state.  This is what makes the
        check cross-function: a non-placeholder binding in *any* scope
        disqualifies the name everywhere.

        Only ``Assign``/``AnnAssign``/``NamedExpr`` can carry a placeholder
        *value*, so they alone may mark a name exempt.  Every other binding
        form is recorded as a real binding and disqualifies the name.  The set
        of forms is exhaustive rather than allow-listed one node type at a
        time — ``AugAssign``, ``for``/``with``/comprehension targets, imports,
        ``except … as``, function/lambda parameters, ``match`` capture
        patterns, and definition names (``def``/``class``/``type``) all rebind
        a name to a non-placeholder value, so recording them ends the
        "one new form per round" class instead of chasing it.
        """

        def visit_Assign(self, node: ast.Assign) -> None:
            placeholder = _is_redaction_placeholder_expr(node.value)
            for target in node.targets:
                record_target(target, placeholder)
            self.generic_visit(node)

        def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
            if node.value is None:
                # bare ``x: str`` — no value yet; do not disqualify the name
                for name in _iter_bound_names(node.target):
                    record(name, None)
            else:
                record_target(node.target, _is_redaction_placeholder_expr(node.value))
            self.generic_visit(node)

        # ``password += creds.get(...)`` — the value is mutated from a
        # non-placeholder source, so the name no longer holds a placeholder.
        def visit_AugAssign(self, node: ast.AugAssign) -> None:
            record_target(node.target, False)
            self.generic_visit(node)

        # Walrus in any expression position binds a name to a real value.
        def visit_NamedExpr(self, node: ast.NamedExpr) -> None:
            record_target(node.target, _is_redaction_placeholder_expr(node.value))
            self.generic_visit(node)

        # ``for password in …`` / ``async for`` — loop targets bind real values.
        def visit_For(self, node: ast.For) -> None:
            record_target(node.target, False)
            self.generic_visit(node)

        def visit_AsyncFor(self, node: ast.AsyncFor) -> None:
            record_target(node.target, False)
            self.generic_visit(node)

        # ``with open() as password:`` — the as-target binds a real value.
        def visit_With(self, node: ast.With) -> None:
            for item in node.items:
                if item.optional_vars is not None:
                    record_target(item.optional_vars, False)
            self.generic_visit(node)

        def visit_AsyncWith(self, node: ast.AsyncWith) -> None:
            for item in node.items:
                if item.optional_vars is not None:
                    record_target(item.optional_vars, False)
            self.generic_visit(node)

        # Comprehension loop variables bind real values (``[p for p in …]``).
        def visit_comprehension(self, node: ast.comprehension) -> None:
            record_target(node.target, False)
            self.generic_visit(node)

        # ``import password`` / ``from x import password`` bind module names.
        def visit_Import(self, node: ast.Import) -> None:
            for alias in node.names:
                record(alias.asname or alias.name.split(".")[0], False)
            self.generic_visit(node)

        def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
            for alias in node.names:
                record(alias.asname or alias.name, False)
            self.generic_visit(node)

        # ``except Exception as password:`` binds the caught exception object.
        def visit_ExceptHandler(self, node: ast.ExceptHandler) -> None:
            if node.name:
                record(node.name, False)
            self.generic_visit(node)

        # ``def connect(password):`` / ``lambda password: …`` — every parameter
        # binds a real argument value at call time, and the definition name
        # itself (``def password():``) binds the function object.
        def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
            record(node.name, False)  # the definition name binds the function object
            for name in _iter_arg_names(node.args):
                record(name, False)
            self.generic_visit(node)

        def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
            record(node.name, False)
            for name in _iter_arg_names(node.args):
                record(name, False)
            self.generic_visit(node)

        def visit_Lambda(self, node: ast.Lambda) -> None:
            # A lambda has no name of its own — only its parameters bind.
            for name in _iter_arg_names(node.args):
                record(name, False)
            self.generic_visit(node)

        # ``class password:`` binds the class object to the name.
        def visit_ClassDef(self, node: ast.ClassDef) -> None:
            record(node.name, False)
            self.generic_visit(node)

        # ``type password = str`` (Python ≥ 3.12) binds the alias object.
        def visit_TypeAlias(self, node: ast.TypeAlias) -> None:  # pyright: ignore[reportAttributeAccessIssue, reportUnknownMemberType]
            record_target(node.name, False)
            self.generic_visit(node)

        # ``case {"pw": password}:`` — capture patterns bind real values.
        def visit_Match(self, node: ast.Match) -> None:
            for case in node.cases:
                for name in _iter_match_capture_names(case.pattern):
                    record(name, False)
            self.generic_visit(node)

    _Binder().visit(tree)
    return frozenset(
        name
        for name, (saw_placeholder, saw_real) in state.items()
        if saw_placeholder and not saw_real
    )
