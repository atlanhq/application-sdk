"""Shared abstract state for L-series rule mixins.

All category mixins inherit from ``_MixinBase`` so pyright sees exactly one
declaration of each shared attribute (``_framework``, ``_is_adapter_file``,
etc.) rather than multiple incompatible overrides across mixin classes.
"""

from __future__ import annotations

import ast
from collections.abc import Mapping

from conformance.suite.checks._ast_common import _IgnoreDirective
from conformance.suite.schema.findings import Finding

from ._helpers import Framework


class _MixinBase:
    """Declares the attributes injected by ``Checker.__init__``.

    Mixins inherit this class; ``Checker`` provides the concrete values.
    """

    _filename: str
    _directives: dict[int, _IgnoreDirective]
    _framework: Framework
    _is_adapter_file: bool
    _findings: list[Finding]
    _loop_stack: list[ast.For | ast.AsyncFor | ast.While]
    _bounded_loop_caps: dict[ast.For | ast.AsyncFor, int]
    _int_constants: dict[str, int]
    _except_stack: list[ast.ExceptHandler]
    _function_stack: list[ast.FunctionDef | ast.AsyncFunctionDef]
    _l022_failure_helpers: Mapping[str, bool]
    _l022_exit_status_functions: frozenset[ast.FunctionDef | ast.AsyncFunctionDef]
    _in_main_block: int
    # True when the module is a standalone script/CLI (shebang / __main__
    # guard) — stdout is its interface, so L005 is exempt.
    _is_script_file: bool
    # Names assigned a redaction placeholder ("[REDACTED]" etc.) — logging
    # them is a presence indicator, so L010 is exempt.
    _redacted_names: frozenset[str]
    # Names the enclosing function interpolates as a URL path segment — a
    # ``<noun>_token`` among them is a resource identifier, so L010 is exempt.
    _path_segment_names: frozenset[str]
    # Names bound to the logging module (e.g. "logging", "L" after import logging as L)
    _logging_module_names: frozenset[str]
    # Names bound to logging.warn directly (e.g. "warn" after from logging import warn)
    _logging_warn_names: frozenset[str]

    def _add(self, rule_id: str, node: ast.AST, message: str) -> None: ...
