"""S003 CredentialInTaskPayload — flag a resolved credential crossing a task boundary.

Temporal records every task input and every task result in workflow history so
it can replay a run.  The SDK installs no payload encryption, so whatever a task
takes or returns is readable by anyone who can read that history, for the whole
retention period.  A secret must therefore be resolved inside the task that uses
it; only a reference (``CredentialRef`` / ``credential_guid``) may cross.

Two shapes fire, and the finding says which:

* **field** — an ``Input`` / ``Output`` contract declares a credential-named
  field (``password``, ``client_secret``, ``atlan_api_key``, …) whose type can
  hold the value.
* **return** — a ``@task`` puts what a credential-resolution call gave it into
  its result, whole or by a credential-named key, under any field name.

Both are per-file and name-based.  Known limits, kept on purpose so the rule
stays cheap and predictable:

* only classes that list ``Input`` / ``Output`` directly as a base are read (the
  same gate P011 / P012 use), so a nested model's fields are not inspected;
* the return shape follows a local bound straight from a resolution call.  A
  value first copied into another local, stored on ``self``, or handed to a
  helper that builds the result is not followed;
* field names are matched in snake_case only.
"""

from __future__ import annotations

import ast
import re
from collections.abc import Iterator

from conformance.suite.checks._ast_common import _IgnoreDirective, make_finding
from conformance.suite.checks._ast_common._names import leaf_name
from conformance.suite.checks.logging._constants import RESOURCE_TOKEN_AUTH_QUALIFIERS
from conformance.suite.checks.prescriptions._contract_common import (
    collect_foreign_contract_names,
    iter_contract_classes,
)
from conformance.suite.checks.prescriptions._decorator_provenance import (
    collect_import_provenance,
    is_task_decorator,
)
from conformance.suite.schema.findings import Finding

from ._secret_names import is_credential_value_name

_FIX = (
    "Temporal stores every task input and result in workflow history, readable by "
    "anyone who can read the run. Pass a CredentialRef (or credential_guid) and "
    "resolve the secret inside the task that uses it. Suppress a reviewed "
    "exception with '# conformance: ignore[S003] <reason>'."
)

_FIELD_MESSAGE = (
    "Contract field '{cls}.{name}' carries a credential value across a task boundary. "
    + _FIX
)

_RETURN_MESSAGE = (
    "Task '{task}' returns {what} from credential resolution ('{name}'), so the "
    "secret is written into the task result. " + _FIX
)

# ── field shape ──────────────────────────────────────────────────────────────────

# Types that are safe under a credential-like name: SDK references, the SDK's
# inline map, and pydantic's secret types, which serialize as a mask.
_SAFE_TYPES: frozenset[str] = frozenset(
    {
        "CredentialRef",
        "_CredentialRef",
        "AgentCredentialSpec",
        "CredentialMap",
        "CredentialValue",
        "InlineCredentials",
        "SecretStr",
        "SecretBytes",
    }
)

# Types that cannot hold a secret string (``has_password: bool``, ``token_count: int``).
_NON_SECRET_TYPES: frozenset[str] = frozenset({"bool", "int", "float", "Literal"})

# Wrappers that say nothing about what the field holds.
_TYPE_WRAPPERS: frozenset[str] = frozenset({"None", "Optional", "Union"})

# The SDK's inline channel (``route_credentials``): the local-dev and test path,
# which ``/workflows/v1/start`` strips from the request body.  Exempt on an
# ``Input`` only — nothing strips a task ``Output``.
_INLINE_CHANNEL_FIELDS: frozenset[str] = frozenset(
    {"credentials", "inline_credentials"}
)


def _type_names(annotation: ast.expr) -> set[str]:
    """The type names an annotation is built from.

    Reads through string annotations, keeps only the last part of a dotted name
    (``typing.Optional`` → ``Optional``), reads only the type out of
    ``Annotated[T, ...]``, and reports ``Literal[...]`` without its values.
    """
    if isinstance(annotation, ast.Constant):
        if annotation.value is None:
            return {"None"}
        if isinstance(annotation.value, str):
            try:
                return _type_names(ast.parse(annotation.value, mode="eval").body)
            except SyntaxError:
                return set()
        return set()
    if isinstance(annotation, ast.BinOp):
        return _type_names(annotation.left) | _type_names(annotation.right)
    if isinstance(annotation, ast.Tuple):
        return set().union(*(_type_names(e) for e in annotation.elts))
    if isinstance(annotation, ast.Subscript):
        base = leaf_name(annotation.value) or ""
        if base == "Literal":
            return {base}
        args = annotation.slice
        if base == "Annotated":
            first = args.elts[0] if isinstance(args, ast.Tuple) and args.elts else args
            return _type_names(first)
        return {base} | _type_names(args)
    name = leaf_name(annotation)
    return {name} if name else set()


def _field_can_hold_secret(annotation: ast.expr) -> bool:
    names = _type_names(annotation) - _TYPE_WRAPPERS
    if "ClassVar" in names or not names:
        return False
    return not names <= _SAFE_TYPES and not names <= _NON_SECRET_TYPES


def _is_secret_field_name(name: str) -> bool:
    """A credential-value name, minus the tokens that are identifiers or cursors.

    Many source APIs call a paging cursor or a resource id a token
    (``next_page_token``, ``workspace_token``).  A ``<word>_token`` field counts
    only when the word marks an auth token — the same list L010 uses.
    """
    lower = name.lower()
    if name.startswith("_") or not is_credential_value_name(name):
        return False
    if lower.endswith("_token"):
        qualifier = lower.removesuffix("_token").rsplit("_", 1)[-1]
        return qualifier in RESOURCE_TOKEN_AUTH_QUALIFIERS
    return True


def _check_fields(
    tree: ast.AST, filename: str, directives: dict[int, _IgnoreDirective]
) -> list[Finding]:
    findings: list[Finding] = []
    foreign = collect_foreign_contract_names(tree)
    for classdef in iter_contract_classes(tree, foreign):
        is_output = any(leaf_name(base) == "Output" for base in classdef.bases)
        for stmt in classdef.body:
            if not (
                isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name)
            ):
                continue
            name = stmt.target.id
            if not is_output and name.lower() in _INLINE_CHANNEL_FIELDS:
                continue
            if _is_secret_field_name(name) and _field_can_hold_secret(stmt.annotation):
                findings.append(
                    make_finding(
                        filename=filename,
                        rule_id="S003",
                        node=stmt,
                        message=_FIELD_MESSAGE.format(cls=classdef.name, name=name),
                        directives=directives,
                    )
                )
    return findings


# ── return shape ─────────────────────────────────────────────────────────────────

# SDK calls that hand back secret values.  ``CredentialRef.resolve`` is absent on
# purpose: it returns a reference, not a secret.
_SDK_RESOLVERS: frozenset[str] = frozenset(
    {
        "resolve_credential",
        "resolve_credential_raw",
        "resolve_credential_raw_or_inline",
        "resolve_raw",
        "get_credentials",
        "get_secret",
        "get_secret_optional",
    }
)

# App helpers that wrap one of the above: ``_resolve_credentials``,
# ``get_creds``, ``load_secret``.  Names that return a reference, a path or a
# label are left out (``resolve_credential_ref``, ``resolve_credential_file``).
_APP_RESOLVER_RE = re.compile(
    r"^_?(?:resolve|get|fetch|load|read)_(?:\w+_)?(?:credentials?|creds|secrets?)(?:_raw)?$"
)

# Methods that copy the whole object out, or build auth headers from it.
_WHOLE_COPY_METHODS: frozenset[str] = frozenset(
    {"copy", "dict", "model_dump", "items", "values", "to_headers", "to_auth_header"}
)

# Lowercase callables that build a value out of their arguments.  A CapWords
# callee (a contract or model constructor) counts too; any other call is taken
# to use the credential, not return it.
_BUILDER_CALLS: frozenset[str] = frozenset({"dict", "list", "tuple", "str", "dumps"})

_NESTED_SCOPES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)

_CARRIER_NODES = (
    ast.keyword,
    ast.Starred,
    ast.Await,
    ast.BoolOp,
    ast.JoinedStr,
    ast.FormattedValue,
    ast.Dict,
    ast.List,
    ast.Tuple,
    ast.Set,
)


def _own_nodes(func: ast.AST) -> Iterator[ast.AST]:
    """Every node of *func*'s own body, not of a function or class nested in it."""
    stack = list(ast.iter_child_nodes(func))
    while stack:
        node = stack.pop()
        yield node
        if not isinstance(node, _NESTED_SCOPES):
            stack.extend(ast.iter_child_nodes(node))


def _is_resolver_call(node: ast.expr) -> bool:
    if isinstance(node, ast.Await):
        node = node.value
    if not isinstance(node, ast.Call):
        return False
    name = leaf_name(node.func) or ""
    return name in _SDK_RESOLVERS or bool(_APP_RESOLVER_RE.match(name))


def _resolved_locals(func: ast.AST) -> set[str]:
    """Locals whose every assignment in *func* is a credential-resolution call.

    A name that is also assigned something else (``result = await run_query()``)
    is dropped: without flow analysis the checker cannot tell which value a
    later ``return`` sees.
    """
    resolved: set[str] = set()
    other: set[str] = set()
    for node in _own_nodes(func):
        if isinstance(node, ast.Assign):
            targets, value = node.targets, node.value
        elif (
            isinstance(node, (ast.AnnAssign, ast.NamedExpr)) and node.value is not None
        ):
            targets, value = [node.target], node.value
        else:
            continue
        names = {t.id for t in targets if isinstance(t, ast.Name)}
        if _is_resolver_call(value):
            resolved |= names
        else:
            other |= names
    return resolved - other


def _literal_key(node: ast.expr | None) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def _access_chain(
    node: ast.AST, parents: dict[ast.AST, ast.AST]
) -> tuple[ast.AST, list[str | None]] | None:
    """Follow ``creds["extra"].get("client_secret")`` outward from the name.

    Returns the outermost expression and the keys read on the way (``None`` for
    a key that is not a literal), or ``None`` when the chain ends in a method
    call the checker does not model.
    """
    keys: list[str | None] = []
    while True:
        parent = parents.get(node)
        if isinstance(parent, ast.Subscript) and parent.value is node:
            keys.append(_literal_key(parent.slice))
            node = parent
        elif isinstance(parent, ast.Attribute) and parent.value is node:
            call = parents.get(parent)
            if not (isinstance(call, ast.Call) and call.func is parent):
                keys.append(parent.attr)  # creds.password
                node = parent
            elif parent.attr in {"get", "pop"}:
                keys.append(_literal_key(call.args[0]) if call.args else None)
                node = call
            elif parent.attr in _WHOLE_COPY_METHODS:
                node = call
            else:
                return None
        else:
            return node, keys


def _exposed_part(keys: list[str | None]) -> str | None:
    """Which part of the credential a key chain reads, or ``None`` if not a secret."""
    if not keys:
        return "the whole credential"
    for key in keys:
        if key is not None and is_credential_value_name(key):
            return f"the '{key}' value"
    # ``resolve_credential_raw`` keeps OAuth secrets under a nested ``extra`` section.
    return "the 'extra' section" if keys[-1] == "extra" else None


def _reaches_result(
    node: ast.AST, root: ast.AST, parents: dict[ast.AST, ast.AST]
) -> bool:
    """True when *node* becomes part of the returned value.

    Walks up from *node* to the ``return`` expression.  Containers, keyword
    arguments, ``or`` defaults, f-strings and constructor calls carry the value along; a
    comparison, a test, a loop, or a call to an ordinary function does not.
    """
    while node is not root:
        parent = parents[node]
        if isinstance(parent, ast.Call):
            callee = leaf_name(parent.func) or ""
            is_builder = callee[:1].isupper() or callee in _BUILDER_CALLS
            if node is parent.func or not is_builder:
                return False
        elif isinstance(parent, ast.IfExp):
            if node is parent.test:
                return False
        elif not isinstance(parent, _CARRIER_NODES):
            return False
        node = parent
    return True


def _exposure(expr: ast.expr, resolved: set[str]) -> tuple[str, str] | None:
    """``(what, name)`` for the first resolved credential *expr* puts in the result."""
    parents: dict[ast.AST, ast.AST] = {
        child: parent
        for parent in ast.walk(expr)
        for child in ast.iter_child_nodes(parent)
    }
    for node in ast.walk(expr):
        if not (isinstance(node, ast.Name) and node.id in resolved):
            continue
        chain = _access_chain(node, parents)
        if chain is None:
            continue
        outer, keys = chain
        what = _exposed_part(keys)
        if what is not None and _reaches_result(outer, expr, parents):
            return what, node.id
    return None


def _check_returns(
    tree: ast.AST, filename: str, directives: dict[int, _IgnoreDirective]
) -> list[Finding]:
    findings: list[Finding] = []
    provenance = collect_import_provenance(tree)
    for func in ast.walk(tree):
        if not isinstance(func, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        if not any(is_task_decorator(d, provenance) for d in func.decorator_list):
            continue
        resolved = _resolved_locals(func)
        if not resolved:
            continue
        for node in _own_nodes(func):
            if not (isinstance(node, ast.Return) and node.value is not None):
                continue
            exposure = _exposure(node.value, resolved)
            if exposure is None:
                continue
            what, name = exposure
            findings.append(
                make_finding(
                    filename=filename,
                    rule_id="S003",
                    node=node,
                    message=_RETURN_MESSAGE.format(
                        task=func.name, what=what, name=name
                    ),
                    directives=directives,
                )
            )
    return findings


def check_s003(
    tree: ast.AST,
    filename: str,
    directives: dict[int, _IgnoreDirective],
) -> list[Finding]:
    """Emit S003 for credential values declared on, or returned through, a task contract."""
    return _check_fields(tree, filename, directives) + _check_returns(
        tree, filename, directives
    )
