"""F021: a hard gate's failure typed in a category it never blocks on (FND-4121).

A hard gate blocks a ``NOT_READY`` verdict only when the verdict's attributed
failure is in a blocking category. A failed check typed in any other category
(``AppTimeoutError`` is the usual one) leaves the run to proceed, with a
``would_block`` row as the only trace. Nothing else catches that before
release: the app passes every other rule and its hard gate silently never
blocks on that check.

The rule fires only in an app whose class body declares the hard posture,
``preflight_posture = Posture(gate_mode=PreflightGateMode.HARD)`` or the
deprecated ``preflight_gate_mode = "hard"`` (or ``PreflightGateMode.HARD``),
on two sites:

- a ``PreflightCheck`` whose ``passed`` is not literally ``True`` and whose
  ``error=`` resolves to such a category;
- a ``PreflightOutput`` whose ``status`` is not literally ``READY`` and whose
  aggregate ``error=`` does, since the aggregate is attributed outright.

The error resolves from ``X(...)``, ``X(...).to_failure_details()`` or
``FailureDetails(category=FailureCategory.X, ...)``, through simple local
bindings, with ``X`` an SDK leaf or an app class deriving from one.
Anything else is left alone: a missed finding, never a false one.

``INTERNAL`` is exempt. A NOT_READY carrying ``InternalError`` comes from the
"classify, else fall back to ``InternalError``" pattern: an unclassified
failure is the app's bug, not the customer's, so proceeding is correct.
"""

from __future__ import annotations

import ast

from conformance.suite.checks._ast_common import (
    SDK_APP_BASE_NAMES,
    leaf_name,
    make_finding,
)
from conformance.suite.schema.findings import Finding

from ._common import Registry, Source
from ._contracts import _UNKNOWN, _category_value, _Checker, _qualified
from ._untyped_failure import _resolved_kwargs

_F021 = "F021"

#: The categories a hard gate proceeds on, even on its final attempt: every
#: ``FailureCategory`` outside the SDK's ``BLOCKING`` policy set. The suite
#: runs in app repos without SDK source, so this mirrors
#: ``application_sdk.preflight.policy.describe()`` (``hard_final_attempt`` is
#: ``PROCEED``) and a drift test pins the two together.
HARD_GATE_PROCEEDS_ON: frozenset[str] = frozenset(
    {
        "CANCELLED",
        "TIMEOUT",
        "ALREADY_EXISTS",
        "DEPENDENCY_UNAVAILABLE",
        "RESOURCE_EXHAUSTED",
        "DATA_INTEGRITY",
        "INTERNAL",
        "UNIMPLEMENTED",
    }
)

#: Proceeding is the intended outcome for these; see the module docstring.
EXEMPT_CATEGORIES: frozenset[str] = frozenset({"INTERNAL"})

_PREFLIGHT_CHECK = "PreflightCheck"
_PREFLIGHT_OUTPUT = "PreflightOutput"


def _declares_hard(value: ast.expr | None) -> bool:
    """Whether a ``preflight_gate_mode`` value is the hard posture.

    Mirrors the SDK's ``coerce_gate_mode``: the enum member, or the literal
    ``"hard"`` with case and whitespace aside. Anything else resolves to soft.
    """
    if isinstance(value, ast.Constant) and isinstance(value.value, str):
        return value.value.strip().lower() == "hard"
    return (
        isinstance(value, ast.Attribute)
        and value.attr == "HARD"
        and leaf_name(value.value) == "PreflightGateMode"
    )


def _posture_declares_hard(value: ast.expr | None) -> bool:
    """Whether a ``preflight_posture`` value is ``Posture(gate_mode=<hard>)``.

    ``Posture`` refuses anything but the enum member for ``gate_mode``, so only
    ``PreflightGateMode.HARD`` counts; a positional first argument is the same
    field.
    """
    if not (isinstance(value, ast.Call) and leaf_name(value.func) == "Posture"):
        return False
    mode = next(
        (kw.value for kw in value.keywords if kw.arg == "gate_mode"),
        value.args[0] if value.args else None,
    )
    return (
        isinstance(mode, ast.Attribute)
        and mode.attr == "HARD"
        and leaf_name(mode.value) == "PreflightGateMode"
    )


def _derives_from_sdk_app(
    checker: _Checker,
    src: Source,
    cls: ast.ClassDef,
    seen: frozenset[int] = frozenset(),
) -> bool:
    """Whether *cls* is an SDK ``App``-family class, directly or through app bases.

    The SDK reads the posture off the app class only, so the same attribute on
    an unrelated class (a settings holder, say) is not a posture.
    """
    if id(cls) in seen:
        return False
    for base in cls.bases:
        name = _qualified(src, base)
        if (
            name.startswith("application_sdk.")
            and name.rsplit(".", 1)[-1] in SDK_APP_BASE_NAMES
        ):
            return True
        resolved = checker.symbol(src, base)
        if (
            resolved is not None
            and isinstance(resolved[1], ast.ClassDef)
            and _derives_from_sdk_app(
                checker, resolved[0], resolved[1], seen | {id(cls)}
            )
        ):
            return True
    return False


def declares_hard_gate(reg: Registry) -> bool:
    """Whether an app class declares the hard gate posture."""
    checker = _Checker(reg)
    for src in reg.sources:
        for cls in ast.walk(src.tree):
            if not isinstance(cls, ast.ClassDef) or not _derives_from_sdk_app(
                checker, src, cls
            ):
                continue
            for stmt in cls.body:
                if isinstance(stmt, ast.AnnAssign):
                    target, value = stmt.target, stmt.value
                elif isinstance(stmt, ast.Assign) and len(stmt.targets) == 1:
                    target, value = stmt.targets[0], stmt.value
                else:
                    continue
                if not isinstance(target, ast.Name):
                    continue
                if target.id == "preflight_gate_mode" and _declares_hard(value):
                    return True
                if target.id == "preflight_posture" and _posture_declares_hard(value):
                    return True
    return False


def _sdk_callee(src: Source, call: ast.Call) -> str | None:
    """``PreflightCheck`` or ``PreflightOutput`` when the call constructs the SDK's."""
    name = _qualified(src, call.func)
    if not name.startswith("application_sdk."):
        return None
    leaf = name.rsplit(".", 1)[-1]
    return leaf if leaf in {_PREFLIGHT_CHECK, _PREFLIGHT_OUTPUT} else None


def _error_category(
    checker: _Checker, src: Source, error: ast.expr
) -> tuple[str, str] | None:
    """``(category, described error)`` for a resolvable typed error, else ``None``."""
    if not isinstance(error, ast.Call):
        return None
    func = error.func
    if (
        isinstance(func, ast.Attribute)
        and func.attr == "to_failure_details"
        and isinstance(func.value, ast.Call)
    ):
        error = func.value
        func = error.func
    if leaf_name(func) == "FailureDetails":
        explicit = next(
            (kw.value for kw in error.keywords if kw.arg == "category"), None
        )
        category = _category_value(explicit)
        return (category, "FailureDetails") if isinstance(category, str) else None
    category = checker.class_attr(src, func, "category")
    if category is _UNKNOWN or not isinstance(category, str):
        return None
    return category, ast.unparse(func)


def _is_literal_member(node: ast.expr | None, member: str) -> bool:
    return isinstance(node, ast.Attribute) and node.attr == member


def _is_literal_true(node: ast.expr | None) -> bool:
    return isinstance(node, ast.Constant) and node.value is True


def _message(site: str, error: str, category: str) -> str:
    where = (
        "This failed check's error"
        if site == _PREFLIGHT_CHECK
        else "This verdict's aggregate error"
    )
    return (
        f"The app declares preflight_gate_mode = hard, but {where} is {error}, "
        f"category {category}, which a hard gate never blocks on. When it is the "
        "verdict's attributed failure the run proceeds and the gate only records "
        "would_block. If the failure is deterministic and the customer can act on "
        "it, raise a leaf in a blocking category (AuthError, "
        "AppPermissionDeniedError, InvalidInputError, PreconditionError, "
        "NotFoundError; SourceUnavailableError or RateLimitedError block on the "
        "gate's final attempt). If proceeding is intended, suppress this line "
        "with a justification: the gate warns and proceeds."
    )


def _check_site(checker: _Checker, src: Source, node: ast.Call) -> Finding | None:
    """The F021 finding for one constructor call, or ``None``."""
    site = _sdk_callee(src, node)
    if site is None:
        return None
    kwargs = _resolved_kwargs(node, src.tree)
    if kwargs is None or "error" not in kwargs:
        return None
    if site == _PREFLIGHT_CHECK and _is_literal_true(kwargs.get("passed")):
        return None
    if site == _PREFLIGHT_OUTPUT and _is_literal_member(kwargs.get("status"), "READY"):
        return None
    resolved = _error_category(checker, src, kwargs["error"])
    if resolved is None:
        return None
    category, error = resolved
    if category not in HARD_GATE_PROCEEDS_ON or category in EXEMPT_CATEGORIES:
        return None
    return make_finding(
        filename=src.rel,
        rule_id=_F021,
        node=node,
        message=_message(site, error, category),
        directives=src.directives,
    )


def scan(reg: Registry) -> list[Finding]:
    if not declares_hard_gate(reg):
        return []
    checker = _Checker(reg)
    findings: list[Finding] = []
    for src in reg.sources:
        for node in ast.walk(src.tree):
            if isinstance(node, ast.Call):
                finding = _check_site(checker, src, node)
                if finding is not None:
                    findings.append(finding)
    return findings
