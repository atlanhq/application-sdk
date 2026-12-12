"""Bounded checks for typed preflight results and gate input contracts."""

from __future__ import annotations

import ast
from functools import lru_cache

from conformance.suite.checks._ast_common import (
    leaf_name,
    make_finding,
)
from conformance.suite.checks.prescriptions._decorator_provenance import (
    is_entrypoint_decorator,
)
from conformance.suite.schema.findings import Finding

from ._behaviours import FAILURE_DETAILS, VERDICT, CoveredBehaviour
from ._common import Registry, Source, find_preflight_check_sites

Function = ast.FunctionDef | ast.AsyncFunctionDef
_UNKNOWN = object()


@lru_cache(maxsize=256)
def _origins(tree: ast.Module) -> dict[str, str]:
    result: dict[str, str] = {}
    for imp in ast.walk(tree):
        if isinstance(imp, ast.ImportFrom):
            for alias in imp.names:
                result[alias.asname or alias.name] = (
                    f"{'.' * imp.level}{imp.module + '.' if imp.module else ''}{alias.name}"
                )
        elif isinstance(imp, ast.Import):
            for alias in imp.names:
                result[alias.asname or alias.name.split(".")[0]] = (
                    alias.name if alias.asname else alias.name.split(".")[0]
                )
    return result


_SDK_ERRORS = "application_sdk.errors."
_SDK_ERROR_BASES: dict[str, tuple[str, ...]] = {
    "AppError": (),
    "TaskStalledError": ("AppTimeoutError",),
    "InvalidInputValueError": ("InvalidInputError", "ValueError"),
    "ColdStartRaceError": ("DependencyUnavailableError",),
    "DaprSidecarUnreachableError": ("ColdStartRaceError",),
    "ObjectStoreReadError": ("DependencyUnavailableError",),
    "ObjectStoreDownloadError": ("DependencyUnavailableError",),
    "DiskFullError": ("ResourceExhaustedError",),
    "SdrDiskFullError": ("DiskFullError",),
    "LocalVolumeUnwritableError": ("ResourceExhaustedError",),
    "SourceWarmupExhaustedError": ("SourceUnavailableError",),
}
_SDK_AUDIENCE: dict[str, str] = {
    "AppError": "APP_OWNER",
    "CancelledError": "APP_OWNER",
    "AppTimeoutError": "APP_OWNER",
    "RateLimitedError": "USER",
    "AuthError": "USER",
    "AppPermissionDeniedError": "USER",
    "NotFoundError": "USER",
    "AlreadyExistsError": "USER",
    "InvalidInputError": "USER",
    "PreconditionError": "USER",
    "DependencyUnavailableError": "PLATFORM",
    "SourceUnavailableError": "USER",
    "ResourceExhaustedError": "PLATFORM",
    "SdrDiskFullError": "USER",
    "DataIntegrityError": "APP_OWNER",
    "InternalError": "APP_OWNER",
    "UnimplementedError": "APP_OWNER",
}
_VOICE = {
    "USER": "write a customer-facing next step the customer can take",
    "APP_OWNER": "write an engineer-facing remediation for the connector owners",
    "PLATFORM": "write an operator hint for platform on-call",
}
_BUILTIN_ERROR_BASES = frozenset({"ValueError", "Exception", "BaseException"})
#: Each SDK leaf's ``(category, default_retryable)``. Tabled like the ancestry
#: above, because the suite runs without SDK source; pinned to the runtime
#: ClassVars by a drift test.
_SDK_CATEGORY: dict[str, tuple[str, bool]] = {
    "AppError": ("INTERNAL", False),
    "CancelledError": ("CANCELLED", False),
    "AppTimeoutError": ("TIMEOUT", True),
    "TaskStalledError": ("TIMEOUT", True),
    "RateLimitedError": ("RATE_LIMITED", True),
    "AuthError": ("AUTH", False),
    "AppPermissionDeniedError": ("PERMISSION", False),
    "NotFoundError": ("NOT_FOUND", False),
    "AlreadyExistsError": ("ALREADY_EXISTS", False),
    "InvalidInputError": ("INVALID_INPUT", False),
    "InvalidInputValueError": ("INVALID_INPUT", False),
    "PreconditionError": ("PRECONDITION", False),
    "DependencyUnavailableError": ("DEPENDENCY_UNAVAILABLE", True),
    "ColdStartRaceError": ("DEPENDENCY_UNAVAILABLE", True),
    "DaprSidecarUnreachableError": ("DEPENDENCY_UNAVAILABLE", True),
    "ObjectStoreReadError": ("DEPENDENCY_UNAVAILABLE", True),
    "ObjectStoreDownloadError": ("DEPENDENCY_UNAVAILABLE", True),
    "SourceUnavailableError": ("SOURCE_UNAVAILABLE", True),
    "SourceWarmupExhaustedError": ("SOURCE_UNAVAILABLE", True),
    "ResourceExhaustedError": ("RESOURCE_EXHAUSTED", True),
    "DiskFullError": ("RESOURCE_EXHAUSTED", True),
    "SdrDiskFullError": ("RESOURCE_EXHAUSTED", True),
    "LocalVolumeUnwritableError": ("RESOURCE_EXHAUSTED", True),
    "DataIntegrityError": ("DATA_INTEGRITY", False),
    "InternalError": ("INTERNAL", False),
    "UnimplementedError": ("UNIMPLEMENTED", False),
}
#: Categories a handler may raise for a source it could not ask this time: the
#: gate's no-verdict path records the raise as an unverifiable source. A hard
#: gate retries SOURCE_UNAVAILABLE and RATE_LIMITED and blocks only if they
#: persist to its final attempt; it never blocks on TIMEOUT. They are the gate's
#: retried categories plus its never-blocking ones minus the fail-open ones it
#: deprecated (DEPENDENCY_UNAVAILABLE, RESOURCE_EXHAUSTED, CANCELLED), whose
#: raise is the idiom F008 exists to retire. Pinned to the gate by a drift test.
RAISABLE_TRANSIENT_CATEGORIES = frozenset(
    {"SOURCE_UNAVAILABLE", "RATE_LIMITED", "TIMEOUT"}
)


def _sdk_error_leaf(name: str) -> str | None:
    leaf = name.rsplit(".", 1)[-1]
    if name.startswith(_SDK_ERRORS) and leaf.endswith("Error"):
        return leaf
    return None


def _canonical_error(name: str) -> str:
    leaf = _sdk_error_leaf(name)
    return _SDK_ERRORS + leaf if leaf is not None else name


def sdk_error_category(name: str) -> tuple[str, bool] | None:
    """Return the ``(category, default_retryable)`` an SDK error class declares."""
    return _SDK_CATEGORY.get(name.rsplit(".", 1)[-1])


def sdk_error_audience(name: str) -> str | None:
    """Return the ``Audience`` value an SDK error class declares.

    Tabled like the ancestry above and pinned to the runtime ``audience``
    ClassVar by a drift test.
    """
    pending = [name.rsplit(".", 1)[-1]]
    while pending:
        leaf = pending.pop(0)
        if leaf in _SDK_AUDIENCE:
            return _SDK_AUDIENCE[leaf]
        pending.extend(
            base
            for base in _SDK_ERROR_BASES.get(leaf, ("AppError",))
            if base not in _BUILTIN_ERROR_BASES
        )
    return None


def sdk_error_ancestry(name: str) -> set[str]:
    """Return the SDK error's MRO names: SDK classes canonicalised, builtins bare.

    The suite runs without SDK source, so the non-``AppError`` parents are
    tabled here and pinned to the runtime ``__mro__`` by a drift test.
    """
    result = {"Exception", "BaseException"}
    pending = [name.rsplit(".", 1)[-1]]
    while pending:
        leaf = pending.pop()
        if leaf in _BUILTIN_ERROR_BASES:
            result.add(leaf)
            continue
        result.add(_SDK_ERRORS + leaf)
        pending.extend(_SDK_ERROR_BASES.get(leaf, ("AppError",)))
    return result


def _qualified(src: Source, node: ast.AST | None) -> str:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        try:
            return _qualified(src, ast.parse(node.value, mode="eval").body)
        except SyntaxError:
            return ""
    if isinstance(node, ast.Attribute):
        return _qualified(src, node.value) + "." + node.attr
    if isinstance(node, ast.Name):
        name = _origins(src.tree).get(node.id, node.id)
        if name.startswith("."):
            level = len(name) - len(name.lstrip("."))
            package = src.rel.split("/")[:-1]
            prefix = package[: len(package) - level + 1]
            name = ".".join([*prefix, name.lstrip(".")])
        return name
    return ""


def _sdk(src: Source, node: ast.AST | None, name: str) -> bool:
    value = _qualified(src, node)
    return value.startswith("application_sdk.") and value.rsplit(".", 1)[-1] == name


def _literal(node: ast.AST | None) -> object:
    if isinstance(node, ast.Constant):
        return node.value
    return _UNKNOWN


def _kwargs(node: ast.Call) -> dict[str, ast.expr]:
    return {kw.arg: kw.value for kw in node.keywords if kw.arg is not None}


def _describe(node: ast.AST) -> str:
    text = " ".join(ast.unparse(node).split())
    return text if len(text) <= 60 else text[:57] + "..."


def _nodes(node: ast.AST):
    yield node
    for child in ast.iter_child_nodes(node):
        if not isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            yield from _nodes(child)


def _audience_value(node: ast.AST | None) -> str | None:
    """An ``Audience`` member or its string value, as the enum coerces both."""
    if isinstance(node, ast.Attribute) and node.attr in _VOICE:
        return node.attr
    if isinstance(node, ast.Constant) and node.value in _VOICE:
        return node.value
    return None


def _category_value(node: ast.AST | None) -> object:
    """A ``FailureCategory`` member's name, or ``_UNKNOWN`` for anything else."""
    if isinstance(node, ast.Attribute) and leaf_name(node.value) == "FailureCategory":
        return node.attr
    return _UNKNOWN


def _retryable_value(node: ast.AST | None) -> object:
    """A literal bool, or ``_UNKNOWN`` for anything the checker cannot read."""
    if isinstance(node, ast.Constant) and isinstance(node.value, bool):
        return node.value
    return _UNKNOWN


class _Checker:
    def __init__(self, reg: Registry):
        self.reg = reg
        self.findings: list[Finding] = []
        self.seen: set[tuple[str, int, int, str]] = set()

    def emit(
        self,
        src: Source,
        node: ast.AST,
        rule: str,
        message: str,
        behaviour: CoveredBehaviour | None = None,
    ) -> None:
        """Record one finding per site and rule.

        *behaviour* marks a value-level F019 gap: the F016 scenarios that
        exercise it clear it (see ``_behaviours``).
        """
        key = (src.rel, node.lineno, node.col_offset, rule)
        if key not in self.seen:
            self.seen.add(key)
            self.findings.append(
                make_finding(
                    filename=src.rel,
                    rule_id=rule,
                    node=node,
                    message=message,
                    directives=src.directives,
                    cleared_by=behaviour.cleared_by if behaviour else frozenset(),
                    properties=behaviour.properties if behaviour else None,
                )
            )

    def symbol(self, src: Source, node: ast.AST):
        name = _qualified(src, node)
        target = src
        if "." in name:
            module, name = name.rsplit(".", 1)
            target = next(
                (
                    s
                    for s in self.reg.sources
                    if s.rel.removesuffix(".py")
                    .replace("/", ".")
                    .removesuffix(".__init__")
                    == module
                ),
                None,
            )
        if target is None:
            return None
        definition = next(
            (
                n
                for n in target.tree.body
                if isinstance(n, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
                and n.name == name
            ),
            None,
        )
        return (target, definition) if definition is not None else None

    def error_names(self, src: Source, node: ast.AST, visited=frozenset()) -> set[str]:
        name = _qualified(src, node)
        if _sdk_error_leaf(name) is not None:
            return sdk_error_ancestry(name) | {name}
        resolved = self.symbol(src, node)
        if resolved is None:
            return set()
        owner, cls = resolved
        if not isinstance(cls, ast.ClassDef) or id(cls) in visited:
            return set()
        bases = set().union(
            *(self.error_names(owner, base, visited | {id(cls)}) for base in cls.bases)
        )
        return bases | {name} if bases else set()

    def audience(self, src: Source, node: ast.AST, visited=frozenset()) -> str | None:
        name = _qualified(src, node)
        if _sdk_error_leaf(name) is not None:
            return sdk_error_audience(name)
        resolved = self.symbol(src, node)
        if resolved is None:
            return None
        owner, cls = resolved
        if not isinstance(cls, ast.ClassDef) or id(cls) in visited:
            return None
        for stmt in cls.body:
            target: ast.expr | None = None
            value: ast.expr | None = None
            if isinstance(stmt, ast.AnnAssign):
                target, value = stmt.target, stmt.value
            elif isinstance(stmt, ast.Assign) and len(stmt.targets) == 1:
                target, value = stmt.targets[0], stmt.value
            if isinstance(target, ast.Name) and target.id == "audience":
                found = _audience_value(value)
                if found is not None:
                    return found
        for base in cls.bases:
            found = self.audience(owner, base, visited | {id(cls)})
            if found is not None:
                return found
        return None

    def typed_error(self, src: Source, node: ast.AST) -> bool:
        return bool(self.error_names(src, node))

    def class_attr(
        self, src: Source, node: ast.AST, attr: str, visited=frozenset()
    ) -> object:
        """The ``category`` or ``default_retryable`` an error class resolves to.

        The nearest class that assigns *attr* decides, the SDK leaves from their
        table. ``_UNKNOWN`` when the assignment is not a literal the checker can
        read, or when no class in reach declares it.
        """
        name = _qualified(src, node)
        if _sdk_error_leaf(name) is not None:
            declared = sdk_error_category(name)
            if declared is None:
                return _UNKNOWN
            return declared[0] if attr == "category" else declared[1]
        resolved = self.symbol(src, node)
        if resolved is None:
            return _UNKNOWN
        owner, cls = resolved
        if not isinstance(cls, ast.ClassDef) or id(cls) in visited:
            return _UNKNOWN
        parse = _category_value if attr == "category" else _retryable_value
        for stmt in cls.body:
            target: ast.expr | None = None
            value: ast.expr | None = None
            if isinstance(stmt, ast.AnnAssign):
                target, value = stmt.target, stmt.value
            elif isinstance(stmt, ast.Assign) and len(stmt.targets) == 1:
                target, value = stmt.targets[0], stmt.value
            if isinstance(target, ast.Name) and target.id == attr:
                return parse(value)
        for base in cls.bases:
            found = self.class_attr(owner, base, attr, visited | {id(cls)})
            if found is not _UNKNOWN:
                return found
        return _UNKNOWN

    def raisable_transient(self, src: Source, call: ast.Call) -> bool:
        """Whether ``raise <call>`` is a retryable leaf in a raisable category.

        Conservative: an unreadable category, or a ``retryable=`` the checker
        cannot read, keeps the raise flagged.
        """
        if self.class_attr(src, call.func, "category") not in (
            RAISABLE_TRANSIENT_CATEGORIES
        ):
            return False
        explicit = next(
            (kw.value for kw in call.keywords if kw.arg == "retryable"), None
        )
        if explicit is not None and not (
            isinstance(explicit, ast.Constant) and explicit.value is None
        ):
            return _retryable_value(explicit) is True
        return self.class_attr(src, call.func, "default_retryable") is True

    def defaults(
        self, src: Source, node: ast.AST, visited=frozenset()
    ) -> dict[str, ast.AST]:
        name = _qualified(src, node)
        if name.startswith("application_sdk.errors."):
            if name.rsplit(".", 1)[-1] in {
                "ObjectStoreReadError",
                "DiskFullError",
                "SdrDiskFullError",
            }:
                return {}
            return {"suggested_action": ast.Constant(value=None)}
        resolved = self.symbol(src, node)
        if resolved is None:
            return {}
        owner, cls = resolved
        if not isinstance(cls, ast.ClassDef) or id(cls) in visited:
            return {}
        if any(
            isinstance(stmt, ast.FunctionDef) and stmt.name == "__init__"
            for stmt in cls.body
        ):
            return {}
        result = {}
        for base in cls.bases:
            result.update(self.defaults(owner, base, visited | {id(cls)}))
        for stmt in cls.body:
            if (
                isinstance(stmt, ast.AnnAssign)
                and isinstance(stmt.target, ast.Name)
                and stmt.value is not None
            ):
                result[stmt.target.id] = stmt.value
            elif isinstance(stmt, ast.Assign):
                for target in stmt.targets:
                    if isinstance(target, ast.Name):
                        result[target.id] = stmt.value
        return result

    def failure(
        self, src: Source, error: ast.AST | None, bindings: dict[str, ast.AST]
    ) -> None:
        visited: set[str] = set()
        while (
            isinstance(error, ast.Name)
            and error.id in bindings
            and error.id not in visited
        ):
            visited.add(error.id)
            error = bindings[error.id]
        if not isinstance(error, ast.Call):
            return
        if (
            isinstance(error.func, ast.Attribute)
            and error.func.attr == "to_failure_details"
        ):
            error = error.func.value
        if not isinstance(error, ast.Call):
            return
        details = _sdk(src, error.func, "FailureDetails")
        typed = self.typed_error(src, error.func)
        if not (details or typed):
            return
        if any(kw.arg is None for kw in error.keywords):
            self.emit(
                src,
                error,
                "F019",
                "Expanded failure constructor arguments are unresolved; define the F016 "
                f"scenarios {FAILURE_DETAILS.scenario_list}, whose "
                "assert_preflight_result checks message and suggested_action on every "
                "failed check.",
                FAILURE_DETAILS,
            )
            return
        values = self.defaults(src, error.func)
        values.update(_kwargs(error))
        audience = self.audience(src, error.func)
        if details:
            audience = _audience_value(values.get("audience")) or "APP_OWNER"
        subject = _qualified(src, error.func).rsplit(".", 1)[-1]
        if audience is not None:
            subject = f"{subject}, audience {audience}"
        missing: list[str] = []
        for field in ("message", "suggested_action"):
            value = _literal(values.get(field))
            if field == "suggested_action" and value is _UNKNOWN and field in values:
                self.emit(
                    src,
                    error,
                    "F019",
                    "Computed suggested_action is unresolved; define the F016 "
                    f"scenarios {FAILURE_DETAILS.scenario_list}, whose "
                    "assert_preflight_result checks the final failed-check action is "
                    "nonblank.",
                    FAILURE_DETAILS,
                )
            if (
                value is None
                or isinstance(value, str)
                and not value.strip()
                or details
                and field not in values
            ):
                missing.append(field)
        if missing:
            self.emit(src, error, "F007", _f007_message(subject, missing, audience))

    def row(
        self,
        src: Source,
        func: Function,
        node: ast.AST,
        visited: frozenset[int] = frozenset(),
    ) -> bool:
        """Whether one element of a ``checks=`` display resolves to a check row.

        The element gate is resolvability, not node type. A list display whose
        elements the analysis cannot read is exactly as opaque as the variable
        it was built from, so ``checks=[*checks]`` must report what
        ``checks=checks`` reports rather than clear it.
        """
        if id(node) in visited or len(visited) > 64:
            return False
        visited = visited | {id(node)}
        if isinstance(node, ast.Await):
            return self.row(src, func, node.value, visited)
        if isinstance(node, ast.IfExp):
            return all(
                self.row(src, func, branch, visited)
                for branch in (node.body, node.orelse)
            )
        if isinstance(node, ast.Starred):
            return isinstance(node.value, (ast.List, ast.Tuple)) and all(
                self.row(src, func, element, visited) for element in node.value.elts
            )
        if isinstance(node, ast.Name):
            return self.binding(src, func, node, visited)
        if not isinstance(node, ast.Call):
            return False
        if _sdk(src, node.func, "PreflightCheck"):
            return True
        helper = self.helper(src, func, node)
        if helper is None:
            return False
        owner, target = helper
        returns = [n for n in _nodes(target) if isinstance(n, ast.Return)]
        return bool(returns) and all(
            n.value is not None and self.row(owner, target, n.value, visited)
            for n in returns
        )

    def binding(
        self, src: Source, func: Function, node: ast.Name, visited: frozenset[int]
    ) -> bool:
        """Resolve a name to its one preceding assignment, or report it opaque.

        More than one assignment, or none, leaves the value unknown: the row
        the list carries at runtime is then not the one the analysis would read.
        """
        bound: list[ast.expr] = []
        for stmt in _nodes(func):
            if getattr(stmt, "lineno", node.lineno) >= node.lineno:
                continue
            if isinstance(stmt, ast.Assign) and any(
                isinstance(target, ast.Name) and target.id == node.id
                for target in stmt.targets
            ):
                bound.append(stmt.value)
            elif (
                isinstance(stmt, ast.AnnAssign)
                and isinstance(stmt.target, ast.Name)
                and stmt.target.id == node.id
                and stmt.value is not None
            ):
                bound.append(stmt.value)
        return len(bound) == 1 and self.row(src, func, bound[0], visited)

    def result(self, src: Source, func: Function, call: ast.Call) -> None:
        kwargs = _kwargs(call)
        if _sdk(src, call.func, "PreflightCheck") and "status" in kwargs:
            self.emit(
                src,
                call,
                "F006",
                "PreflightCheck has no status field; supply passed as a boolean. An ignored status keyword leaves passed at its false default.",
            )
        if not _sdk(src, call.func, "PreflightOutput"):
            return
        status = kwargs.get("status")
        status_name = (
            status.attr if isinstance(status, ast.Attribute) else _literal(status)
        )
        if isinstance(status_name, str):
            status_name = status_name.upper()
        checks = kwargs.get("checks")
        if not isinstance(checks, (ast.List, ast.Tuple)):
            if "checks" in kwargs:
                self.emit(
                    src,
                    call,
                    "F019",
                    "Computed preflight aggregation is unresolved: mandatory/advisory "
                    "roles, short-circuiting, and retry/fallback semantics need the "
                    f"F016 real-handler scenarios {VERDICT.scenario_list} defined. "
                    "This is not a proven verdict violation.",
                    VERDICT,
                )
            return
        if not checks.elts:
            if status_name == "NOT_READY":
                self.emit(
                    src,
                    call,
                    "F009",
                    "Handler NOT_READY result has no failed check evidence; include the evaluated blocking check.",
                )
            return
        for element in checks.elts:
            if not self.row(src, func, element):
                self.emit(
                    src,
                    element,
                    "F019",
                    f"Preflight check row `{_describe(element)}` does not resolve to a "
                    "PreflightCheck construction, so its mandatory/advisory role and "
                    "verdict cannot be read from the list; wrapping an opaque "
                    "aggregation in a list display does not resolve it. Build the row "
                    "inline or in a resolvable helper, or define the F016 real-handler "
                    f"scenarios that assert it ({VERDICT.scenario_list}).",
                    VERDICT,
                )
        passed = [
            _literal(_kwargs(c).get("passed"))
            if isinstance(c, ast.Call) and _sdk(src, c.func, "PreflightCheck")
            else _UNKNOWN
            for c in checks.elts
        ]
        if status_name == "NOT_READY" and self.transient_verdict(src, func, checks):
            self.emit(
                src,
                call,
                "F008",
                "A transient is returned as the only evidence of a NOT_READY verdict. The source could not be asked, so there is no verdict to return: raise the retryable SOURCE_UNAVAILABLE, RATE_LIMITED or TIMEOUT leaf instead. The gate records the raise as an unverifiable source and never blocks on a TIMEOUT; a hard gate retries SOURCE_UNAVAILABLE and RATE_LIMITED, and blocks on them only at its final attempt.",
            )
        if (
            status_name == "READY"
            and any(p is False for p in passed)
            or status_name == "NOT_READY"
            and all(p is True for p in passed)
        ):
            self.emit(
                src,
                call,
                "F009",
                "Preflight status contradicts its literal check results; aggregate mandatory and advisory checks explicitly and test both outcomes.",
            )

    def _sole_assignment(self, func: Function, name: ast.Name) -> ast.expr | None:
        """The one value bound to ``name`` before its use in ``func``, else None.

        Every binding form counts toward "one": an annotated, augmented, loop,
        ``with``, walrus or ``except ... as`` rebinding makes the value unknown,
        so a stale earlier assignment is never read as the current one.
        """
        bindings = 0
        value: ast.expr | None = None
        for node in _nodes(func):
            if getattr(node, "lineno", name.lineno) >= name.lineno:
                continue
            if isinstance(node, ast.ExceptHandler) and node.name == name.id:
                bindings += 1
            elif (
                isinstance(node, ast.Name)
                and node.id == name.id
                and isinstance(node.ctx, ast.Store)
            ):
                bindings += 1
            elif isinstance(node, ast.Assign) and any(
                isinstance(target, ast.Name) and target.id == name.id
                for target in node.targets
            ):
                value = node.value
            elif (
                isinstance(node, ast.AnnAssign)
                and isinstance(node.target, ast.Name)
                and node.target.id == name.id
            ):
                value = node.value
        return value if bindings == 1 else None

    def _row_error(self, func: Function, error: ast.AST | None) -> ast.AST | None:
        """The error constructor a row's ``error=`` reads, through one binding
        and one ``.to_failure_details()`` on either side."""
        if isinstance(error, ast.Name):
            error = self._sole_assignment(func, error)
        if (
            isinstance(error, ast.Call)
            and isinstance(error.func, ast.Attribute)
            and error.func.attr == "to_failure_details"
        ):
            error = error.func.value
        if isinstance(error, ast.Name):
            error = self._sole_assignment(func, error)
        return error

    def transient_verdict(
        self, src: Source, func: Function, checks: ast.List | ast.Tuple
    ) -> bool:
        """Whether a literal NOT_READY check list rests only on raisable transients.

        Conservative: any row the analysis cannot read (a helper call, a name
        bound more than once, a computed ``passed`` or ``error``) clears the
        list, and so does any failed row whose error is not a retryable
        SOURCE_UNAVAILABLE, RATE_LIMITED or TIMEOUT leaf.
        """
        transient = False
        for element in checks.elts:
            row: ast.AST | None = element
            if isinstance(row, ast.Await):
                row = row.value
            if isinstance(row, ast.Name):
                row = self._sole_assignment(func, row)
            if not (
                isinstance(row, ast.Call) and _sdk(src, row.func, "PreflightCheck")
            ):
                return False
            kwargs = _kwargs(row)
            passed = _literal(kwargs.get("passed"))
            if passed is True:
                continue
            if passed is not False:
                return False
            error = self._row_error(func, kwargs.get("error"))
            if not (
                isinstance(error, ast.Call)
                and self.typed_error(src, error.func)
                and self.raisable_transient(src, error)
            ):
                return False
            transient = True
        return transient

    def helper(self, src: Source, func: Function, call: ast.Call):
        resolved = self.symbol(src, call.func)
        if resolved is not None and isinstance(
            resolved[1], (ast.FunctionDef, ast.AsyncFunctionDef)
        ):
            return resolved
        if (
            isinstance(call.func, ast.Attribute)
            and isinstance(call.func.value, ast.Name)
            and call.func.value.id in {"self", "cls"}
        ):
            for cls in ast.walk(src.tree):
                if isinstance(cls, ast.ClassDef) and func in cls.body:
                    target = next(
                        (
                            n
                            for n in cls.body
                            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
                            and n.name == call.func.attr
                        ),
                        None,
                    )
                    if target is not None:
                        return src, target
        return None

    def body(
        self,
        src: Source,
        func: Function,
        visited: frozenset[int] = frozenset(),
        protected: frozenset[str] = frozenset(),
    ) -> None:
        if id(func) in visited:
            return
        visited = visited | {id(func)}

        def walk(
            node: ast.AST,
            caught: frozenset[str],
            expected: bool = False,
            error_name: str | None = None,
        ) -> None:
            if isinstance(node, ast.Try):
                handled = set()
                for handler in node.handlers:
                    types = (
                        handler.type.elts
                        if isinstance(handler.type, ast.Tuple)
                        else [handler.type]
                    )
                    handled.update(
                        _canonical_error(_qualified(src, t))
                        if t is not None
                        else "BaseException"
                        for t in types
                    )
                for stmt in node.body:
                    walk(stmt, caught | handled, expected)
                for handler in node.handlers:
                    types = (
                        handler.type.elts
                        if isinstance(handler.type, ast.Tuple)
                        else [handler.type]
                    )
                    typed = any(
                        t is not None and self.typed_error(src, t) for t in types
                    )
                    broad = any(
                        t is None
                        or _qualified(src, t) in {"Exception", "BaseException"}
                        for t in types
                    )
                    if broad:
                        typed = any(
                            isinstance(n, ast.Raise)
                            and isinstance(n.exc, ast.Call)
                            and self.typed_error(src, n.exc.func)
                            for stmt in node.body
                            for n in _nodes(stmt)
                        )
                    for stmt in handler.body:
                        walk(stmt, caught, typed, handler.name)
                for stmt in [*node.orelse, *node.finalbody]:
                    walk(stmt, caught, expected)
                return
            if isinstance(node, ast.Raise):
                expr = node.exc
                if (
                    isinstance(expr, ast.Call)
                    and self.typed_error(src, expr.func)
                    and not self.error_names(src, expr.func).intersection(caught)
                    and not self.raisable_transient(src, expr)
                    or (
                        expr is None
                        or isinstance(expr, ast.Name)
                        and expr.id == error_name
                    )
                    and expected
                    and not caught.intersection({"Exception", "BaseException"})
                ):
                    self.emit(
                        src,
                        node,
                        "F008",
                        "Expected typed preflight failure escapes the handler. Return it as a failed check on the verdict; raise only a retryable SOURCE_UNAVAILABLE, RATE_LIMITED or TIMEOUT leaf, never a deprecated fail-open category.",
                    )
            if isinstance(node, ast.Call):
                self.result(src, func, node)
                helper = self.helper(src, func, node)
                if helper is not None:
                    self.body(helper[0], helper[1], visited, caught)
            for child in ast.iter_child_nodes(node):
                if not isinstance(
                    child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
                ):
                    walk(child, caught, expected, error_name)

        for stmt in func.body:
            walk(stmt, protected)

    def handler(self, src: Source, func: Function) -> None:
        args = [
            a
            for a in [*func.args.posonlyargs, *func.args.args, *func.args.kwonlyargs]
            if a.arg not in {"self", "cls"}
        ]
        if not any(_sdk(src, a.annotation, "PreflightInput") for a in args) or not _sdk(
            src, func.returns, "PreflightOutput"
        ):
            self.emit(
                src,
                func,
                "F006",
                "Preflight handler must declare SDK PreflightInput and PreflightOutput annotations, including aliases; optional HandlerContext is supported.",
            )
        for node in _nodes(func):
            if isinstance(node, ast.Return) and (
                isinstance(node.value, ast.Dict)
                or isinstance(node.value, ast.Constant)
                and isinstance(node.value.value, bool)
            ):
                self.emit(
                    src,
                    node,
                    "F006",
                    "Preflight handler returns a legacy dictionary or boolean; return the SDK PreflightOutput contract.",
                )
        self.body(src, func)

    def inputs(self, src: Source) -> None:
        for func in ast.walk(src.tree):
            if not isinstance(func, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            decorators = [
                d for d in func.decorator_list if is_entrypoint_decorator(d, src.prov)
            ]
            for decorator in decorators:
                name: object = func.name
                if isinstance(decorator, ast.Call) and "name" in _kwargs(decorator):
                    name = _literal(_kwargs(decorator)["name"])
                if not isinstance(name, str):
                    continue
                for node in _nodes(func):
                    if (
                        not isinstance(node, ast.Call)
                        or not _sdk(src, node.func, "PreflightInput")
                        or any(kw.arg is None for kw in node.keywords)
                    ):
                        continue
                    kwargs = _kwargs(node)
                    entrypoint = _literal(kwargs.get("entrypoint"))
                    if (
                        "entrypoint" not in kwargs
                        or isinstance(entrypoint, str)
                        and entrypoint != name
                    ):
                        self.emit(
                            src,
                            node,
                            "F010",
                            "Workflow-constructed PreflightInput does not preserve its known entrypoint; pass the selected entrypoint and resolve credentials before the SDK gate. Interactive inputs may omit entrypoint.",
                        )


def _f007_message(subject: str, missing: list[str], audience: str | None) -> str:
    asks = []
    if "message" in missing:
        asks.append("provide a meaningful explanation of what failed")
    if "suggested_action" in missing:
        asks.append(
            _VOICE.get(audience or "", "write an audience-appropriate next step")
        )
    return (
        f"Preflight failure ({subject}) has missing or blank {' and '.join(missing)}; "
        f"{', and '.join(asks)}. Keep internal file paths and exception text out of it."
    )


def scan(reg: Registry) -> list[Finding]:
    checker = _Checker(reg)
    for src, func in find_preflight_check_sites(reg):
        checker.handler(src, func)
    for src in reg.sources:
        checker.inputs(src)
    from ._error_flow import scan as scan_error_flow  # noqa: PLC0415 — circular: _error_flow imports _contracts

    scan_error_flow(checker)
    return checker.findings
