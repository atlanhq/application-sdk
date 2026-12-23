"""E009 — a caught exception stored and never re-raised."""

from __future__ import annotations

import ast

from .._helpers import (
    _any_logging_in,
)


class E009Mixin:
    """Rule methods for E009."""

    # ── E009 ─────────────────────────────────────────────────────────────────

    def _check_p009(self, node: ast.ExceptHandler) -> None:
        real_stmts = [
            s
            for s in node.body
            if not (
                isinstance(s, ast.Expr)
                and isinstance(s.value, ast.Constant)
                and isinstance(s.value.value, str)
            )
        ]
        if not real_stmts:
            return
        if not all(
            isinstance(s, (ast.Assign, ast.AugAssign, ast.AnnAssign))
            for s in real_stmts
        ):
            return
        if _any_logging_in(node.body):
            return
        if self._handler_stashes_for_reraise(node):
            return
        self._add(
            "E009",
            node,
            "except block only assigns a variable — the exception is silently hidden. "
            "Log before the assignment: logger.warning(..., exc_info=True), or a "
            "recognized sanitizer at WARNING on a credential path. Inside a "
            "preflight_check override or a helper it reaches, where a typed "
            "PreflightCheck carries the failure, log a sanitized DEBUG instead "
            "(F005 forbids WARNING there).",
        )
