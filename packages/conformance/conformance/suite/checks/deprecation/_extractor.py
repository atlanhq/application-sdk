"""Shared deprecation extractor — the single AST pass behind the whole B-series.

Every B-series view reads from this one extraction so detection never drifts
between the manifest generator and the authoring checks:

* the **manifest generator** (``conformance.tools.generate_deprecations``) records
  every *marked* symbol so B001 can flag app consumption of it fleet-wide;
* **B002** flags a marked symbol whose notice is missing a migration target
  and/or a removal version;
* **B003** flags a marked symbol whose stated removal version the SDK has already
  reached;
* **B004** flags a symbol whose docstring *claims* deprecation but carries no
  machine-readable marker at all.

What counts as a machine-readable marker (derived empirically from the SDK):

1. a ``@deprecated("…")`` decorator (PEP 702 / ``typing_extensions``) on a
   function / method / class — the message is its first string argument;
2. a class whose ``__init__`` or ``__init_subclass__`` body directly emits
   ``warnings.warn(<msg>, DeprecationWarning, …)`` — attributed to the *class*;
3. a ``__deprecated_members__ = {"<member>": "<notice>"}`` mapping in an enum's
   class body — one site per entry, attributed to ``<Enum>.<member>``;
4. a ``_DEPRECATED_CONSTANTS = {"<name>": "<notice>"}`` mapping at module level
   in a module that also defines ``__getattr__`` (PEP 562) — one site per entry,
   attributed to the bare constant name. ``__getattr__`` is either a ``def`` or
   ``__getattr__ = deprecated_module_getattr(..., remove_in="X.Y.Z")``, the
   SDK's shared factory (``application_sdk._deprecation``);
5. a public function / method / property whose body *opens* with an
   unconditional ``warnings.warn(<msg>, DeprecationWarning, …)`` — the first
   statement after the docstring and any local imports. Every call warns, so
   the def itself is deprecated, exactly as if it carried ``@deprecated``.

A call to the SDK's ``warn_deprecated(name, replacement, remove_in)`` helper
counts as a ``warnings.warn(..., DeprecationWarning)`` call everywhere above;
its notice is rebuilt from the literal arguments.

Markers 3 and 4 exist for the same reason: a decorator cannot reach either
target. An enum member is an assignment in a class body and a module constant is
an assignment at module level, so ``@deprecated`` has nothing to attach to. Left
unsolved, such a deprecation lives in a comment, is invisible here, and gets
hand-coded into a checker instead — which inverts the design where this manifest
is the single generated source of truth and the drift gate means what it says.

Marker 4 was added by FND-2388. application-sdk#3843 restored six removed
``preflight_gate`` constants through exactly this shim, and every one of them
was invisible to the manifest: B001 could not nudge a single app off them. That
is the gap FND-2388 was filed about, reproduced one layer down. The dunder name
in marker 3 keeps ``EnumMeta`` from reading the mapping as a member; marker 4's
name is prescribed by ``docs/standards/symbols.md``. See
``application_sdk/common/types.py`` for the authoring-side statement of the enum
convention.

Marker 5 was added by FND-4269: ``CredentialRef.from_workflow_args`` warned on
every call but was absent from the manifest, so B001 never nudged an app off
it. Only the *opening* statement counts. A warn behind an ``if`` deprecates a
parameter or a mode, and a warn later in the body is a forwarding helper
(``warn_config_problem`` builds and emits someone else's notice); recording
either would flag every caller of a def that is not itself deprecated. A
private (``_``-prefixed) def is skipped for the same reason: in the SDK those
are the helpers a deprecated path calls to emit its notice
(``_warn_retention_params_deprecated``), and no app should import them anyway.

Everything else (a warn inside a branch, deprecated *parameters*, deprecated
*modes*) is an intentional, documented coverage limit: a warn call-site is not
itself a symbol, and scraping it would mis-attribute the deprecation to the
def that merely accepts the parameter. B002/B003 still grade those notices
through :func:`extract_notices`.

Symbol extraction (``extract_sites`` — the manifest and B004) walks only the
module top level and one class level deep, so a ``@deprecated`` symbol *guarded*
by ``if sys.version_info >= …:`` / ``try/except ImportError:`` is invisible to it.
Notice extraction (``extract_notices`` — B002/B003) uses a full ``ast.walk`` and
so still sees guarded notices; only the importable-symbol surface has this limit.
This is acceptable: the SDK does not guard deprecated public symbols today.
"""

from __future__ import annotations

import ast
import re
from dataclasses import dataclass

from conformance.suite.checks._deprecation_warn import (
    _class_warn_message,
    _is_deprecation_warn_call,
    _static_str,
    warn_deprecated_message,
)

#: The SDK's PEP 562 factory (``application_sdk._deprecation``). A module that
#: assigns ``__getattr__ = deprecated_module_getattr(...)`` has the shim, and
#: the call's ``remove_in=`` keyword is its removal version.
_MODULE_GETATTR_FACTORY = "deprecated_module_getattr"

# Decorator / call names we recognise.
_DEPRECATED_DECORATORS: frozenset[str] = frozenset({"deprecated"})
# Decorators that turn a class-body def into an attribute read, not a call.
_PROPERTY_DECORATORS: frozenset[str] = frozenset({"property", "cached_property"})

# Class-body mapping that marks individual enum members as deprecated.
_DEPRECATED_MEMBERS_ATTR = "__deprecated_members__"

# Module-level mapping that marks removed constants served by a PEP 562
# ``__getattr__`` shim.  See ``docs/standards/symbols.md``.
_DEPRECATED_CONSTANTS_ATTR = "_DEPRECATED_CONSTANTS"

# A migration target is named when the notice points at a replacement.  Derived
# from every notice the SDK writes today: "use X", "Use X instead",
# "Migrate to Y", "Migrate now: …", "replaced by Z", "… instead".
#
# The second alternative is an imperative that opens a clause ("…; construct
# DaprSecretStore(…) directly", ". Catch the category leaf", ". Remove the
# decorator"): it tells the caller what to do instead even without the word
# "use". Anchoring it to the start of a clause keeps a verb in passing ("the
# activities that raise it", "no caller") from counting. "has no effect" is the
# migration for a no-op: delete the usage, and nothing changes.
_MIGRATION_RE = re.compile(
    r"\b(use|migrate|replaced\s+by|instead|switch\s+to|prefer)\b"
    r"|(?:^|[.;:,—]\s*)(?:read|raise|catch|construct|call|remove|pass|omit|drop|declare)\b"
    r"|\bhas\s+no\s+effect\b",
    re.IGNORECASE,
)

# A removal version is named as "removed in vX[.Y[.Z]]" / "will be removed in …",
# as the release a deprecated usage starts failing ("rejected in vX", "will be
# an error in vX"), or as the end of a grace period ("keeps working … until
# vX"). The forms other than "removed in" require the "v", so "until 3 retries"
# is not read as a version.
_REMOVAL_RE = re.compile(
    r"(?:removed\s+in\s+[vV]?|(?:rejected|an\s+error)\s+in\s+[vV]|until\s+[vV])"
    r"(\d+(?:\.\d+)*)",
    re.IGNORECASE,
)

# A docstring claims deprecation when a line opens with "Deprecated:" (the SDK's
# convention) or carries the Sphinx ``.. deprecated::`` directive.  Requiring the
# colon (rather than a bare "Deprecated" word boundary) keeps free-form prose like
# "Deprecated APIs are filtered out here" from reading as a claim, while still
# matching every real notice ("Deprecated: use X — removed in v4.0").
#
# Only at the docstring's own indentation (after ``inspect.cleandoc``): a
# directive indented under an ``Attributes:`` / ``Args:`` entry or a list item
# deprecates that field or parameter, not the symbol, and a field cannot carry
# ``@deprecated``.
_DOCSTRING_CLAIM_RE = re.compile(
    r"^deprecated\s*:|^\.\.\s*deprecated::",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class DeprecationNotice:
    """One deprecation *notice* anywhere in a module — a ``@deprecated`` message or
    a ``warnings.warn(..., DeprecationWarning)`` call, regardless of what it
    deprecates.

    Notice-level (vs symbol-level :class:`DeprecationSite`) because authoring
    hygiene is a property of the *notice text and its promise*, not of an
    importable symbol: a deprecated **parameter** or **mode** still must name a
    replacement and a removal version, and its removal can still fall overdue.
    """

    message: str
    via: str
    """``"decorator"`` | ``"warn"`` | ``"enum-member"`` | ``"module-getattr"``."""
    has_migration_target: bool
    removal_version_raw: str | None
    lineno: int


@dataclass(frozen=True)
class DeprecationSite:
    """A deprecated symbol discovered in one source module.

    ``marker_via`` is ``None`` for a *claim-only* site (docstring says deprecated
    but nothing enforces it) — that is exactly what B004 reports.  ``message`` is
    the empty string for a claim-only site or a marker whose message could not be
    statically extracted (e.g. a non-literal ``warnings.warn`` argument).
    """

    symbol: str
    """Public symbol name, e.g. ``"DiscoveryError"`` or ``"upload_to_atlan"``.

    Qualified for an ``enum_member`` (``"DataframeType.daft"``): the bare member
    name is not importable and would collide across enums, whereas the qualified
    form is exactly the attribute access a consumer writes."""

    kind: str
    """``"function"`` | ``"method"`` | ``"property"`` | ``"class"`` |
    ``"enum_member"`` | ``"constant"``.

    ``"property"`` is a ``@property`` / ``@cached_property`` def inside a class.
    It is kept apart from ``"method"`` because a consumer *reads* a property
    (``self.client``) rather than calling it, so B001 must never match it as a
    call (FND-2711)."""

    marker_via: str | None
    """``"decorator"`` | ``"warn"`` | ``"enum-member"`` | ``"module-getattr"``
    for a marked symbol; ``None`` if claim-only."""

    message: str
    """The deprecation notice text (best-effort static extraction)."""

    has_migration_target: bool
    """Whether *message* names a replacement (drives B002)."""

    removal_version_raw: str | None
    """The ``"removed in vX"`` version string, if the notice carries one."""

    docstring_claim: bool
    """Whether the symbol's docstring claims deprecation (drives B004)."""

    emits_warning: bool
    """Whether the symbol's own body emits a ``DeprecationWarning`` anywhere.  A
    claim-only symbol that *does* warn at runtime is still enforced, so B004 must
    not fire on it (the notice may be malformed — that is B002's job)."""

    lineno: int
    """Line of the symbol definition (1-based)."""

    owner: str | None = None
    """The class whose body defines a ``method`` / ``property``; ``None`` for
    every other kind.  B001 matches a deprecated method call only when its
    receiver is provably this class (or a subclass), so two classes'
    same-named methods are kept apart."""


# ---------------------------------------------------------------------------
# Message helpers
# ---------------------------------------------------------------------------


def has_migration_target(message: str) -> bool:
    """True if *message* points at a replacement."""
    return bool(_MIGRATION_RE.search(message))


def removal_version(message: str) -> str | None:
    """Return the ``removed in vX`` version string in *message*, else ``None``.

    Takes the *last* ``removed in vX`` match rather than the first, so a notice
    that mentions an earlier version before the operative one (e.g. "was removed
    in v2 internals, will be removed in v4 for callers") resolves to the version
    callers actually care about.
    """
    matches = _REMOVAL_RE.findall(message)
    return matches[-1] if matches else None


# ---------------------------------------------------------------------------
# Marker detection
# ---------------------------------------------------------------------------


def _deprecated_decorator_message(node: ast.AST) -> str | None:
    """If *node* (a def/class) carries ``@deprecated(...)``, return its message.

    Returns the (possibly empty) message string when the decorator is present,
    ``None`` when it is absent.  Handles stacked decorators, both the bare
    ``@deprecated`` and called ``@deprecated("…")`` forms, and both the plain
    (``@deprecated``) and qualified (``@typing_extensions.deprecated``) names.
    """
    decorators = getattr(node, "decorator_list", [])
    for dec in decorators:
        if isinstance(dec, ast.Call):
            target = dec.func
            args = dec.args
        else:
            target = dec
            args = []
        if isinstance(target, ast.Name):
            name = target.id
        elif isinstance(target, ast.Attribute):
            name = target.attr  # qualified: te.deprecated / warnings.deprecated
        else:
            name = None
        if name in _DEPRECATED_DECORATORS:
            return _static_str(args[0]) if args else ""
    return None


def _deprecated_members(class_node: ast.ClassDef) -> list[tuple[str, str, int]]:
    """Return ``(member, notice, lineno)`` for each ``__deprecated_members__`` entry.

    Reads a straight-line ``__deprecated_members__ = {...}`` assignment (plain or
    annotated) in the class body.  Only string-literal keys with statically
    extractable messages are returned — a computed key names no member we could
    report, and a computed message has no notice text to grade.

    ``lineno`` is the entry's own line, not the assignment's, so a finding points
    at the member being deprecated rather than at the top of the mapping.
    """
    out: list[tuple[str, str, int]] = []
    for item in class_node.body:
        if isinstance(item, ast.Assign):
            targets = item.targets
            value = item.value
        elif isinstance(item, ast.AnnAssign) and item.value is not None:
            targets = [item.target]
            value = item.value
        else:
            continue
        if not any(
            isinstance(target, ast.Name) and target.id == _DEPRECATED_MEMBERS_ATTR
            for target in targets
        ):
            continue
        if not isinstance(value, ast.Dict):
            continue
        for key, message_node in zip(value.keys, value.values, strict=True):
            if not (isinstance(key, ast.Constant) and isinstance(key.value, str)):
                continue
            message = _static_str(message_node)
            if not message:
                continue
            out.append((key.value, message, getattr(key, "lineno", class_node.lineno)))
    return out


def _module_getattr(tree: ast.Module) -> ast.AST | None:
    """The module's PEP 562 ``__getattr__``: a ``def``, or a factory call.

    Returns the ``def`` node, or the ``deprecated_module_getattr(...)`` call a
    ``__getattr__ = …`` assignment binds; ``None`` when the module has neither.
    """
    for node in tree.body:
        if (
            isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef)
            and node.name == "__getattr__"
        ):
            return node
        if (
            isinstance(node, ast.Assign)
            and any(
                isinstance(t, ast.Name) and t.id == "__getattr__" for t in node.targets
            )
            and _is_module_getattr_factory(node.value)
        ):
            return node.value
    return None


def _is_module_getattr_factory(node: ast.expr) -> bool:
    if not isinstance(node, ast.Call):
        return False
    func = node.func
    called = (
        func.id
        if isinstance(func, ast.Name)
        else func.attr
        if isinstance(func, ast.Attribute)
        else None
    )
    return called == _MODULE_GETATTR_FACTORY


def _module_getattr_tail(tree: ast.Module) -> str:
    """The shared notice text inside a module's PEP 562 ``__getattr__`` shim.

    The idiom keeps the per-name parts in :data:`_DEPRECATED_CONSTANTS_ATTR` and
    the sentence they are formatted into — crucially, the removal version —
    inside ``__getattr__``'s ``warnings.warn`` f-string, or in the factory's
    ``remove_in=`` keyword. Neither half carries a complete notice on its own,
    so B002/B003 need both glued back together.

    Returns the constant parts of that f-string (for the factory, a sentence
    naming its ``remove_in``), or ``""`` when the module has no shim or one
    whose message is not statically extractable.
    """
    getter = _module_getattr(tree)
    if isinstance(getter, ast.Call):
        remove_in = next(
            (_static_str(kw.value) for kw in getter.keywords if kw.arg == "remove_in"),
            "",
        )
        return f"Will be removed in v{remove_in}." if remove_in else ""
    if getter is None:
        return ""
    for inner in ast.walk(getter):
        message = _is_deprecation_warn_call(inner)
        if message:
            return message
    return ""


def _deprecated_constants(tree: ast.Module) -> list[tuple[str, str, int]]:
    """Return ``(name, notice, lineno)`` for each PEP 562 constant alias.

    The fourth machine-readable marker, and it exists for the same reason the
    third one does. A module-level constant can carry neither ``@deprecated``
    (which decorates a def or a class) nor ``__deprecated_members__`` (which
    lives in an enum body), so the only vehicle left is a module ``__getattr__``
    that serves the old name once more with a ``DeprecationWarning``. Until this
    marker existed, the six constants restored that way in application-sdk#3843
    were invisible to the manifest, and B001 could not nudge a single app off
    them — the precise gap FND-2388 was filed about, reproduced one layer down.

    Read from a ``_DEPRECATED_CONSTANTS = {...}`` module-level mapping, and only
    when the module also defines ``__getattr__``: the mapping alone serves
    nothing, so recording its keys would tell apps a name is available when it
    is not. ``docs/standards/symbols.md`` prescribes the shape.

    A value may be the notice string itself (preferred — it reads well in a B001
    finding) or a tuple of parts, which are joined. The module's ``__getattr__``
    tail is appended in both cases, because that is where the idiom keeps the
    removal version.
    """
    if _module_getattr(tree) is None:
        return []
    # Only the removal VERSION is taken from the shim's message, not its text.
    # Concatenating the text produced notices like "GATE_BROKEN — the enum
    # member carrying the same wire value  is deprecated; use  instead — .
    # Will be removed in v3.40.0." — machine-correct and unreadable, and this
    # string is exactly what a B001 finding shows a human.
    tail_version = removal_version(_module_getattr_tail(tree))
    out: list[tuple[str, str, int]] = []
    for item in tree.body:
        if isinstance(item, ast.Assign):
            targets, value = item.targets, item.value
        elif isinstance(item, ast.AnnAssign) and item.value is not None:
            targets, value = [item.target], item.value
        else:
            continue
        if not any(
            isinstance(target, ast.Name) and target.id == _DEPRECATED_CONSTANTS_ATTR
            for target in targets
        ):
            continue
        if not isinstance(value, ast.Dict):
            continue
        for key, message_node in zip(value.keys, value.values, strict=True):
            if not (isinstance(key, ast.Constant) and isinstance(key.value, str)):
                continue
            name = key.value
            if isinstance(message_node, ast.Tuple | ast.List):
                parts = [p for p in (_static_str(e) for e in message_node.elts) if p]
                if not parts:
                    continue
                replacement = parts[0]
                note = parts[1].rstrip(" .") if len(parts) > 1 else ""
                notice = (
                    f"{name} is deprecated; use {replacement} — {note}."
                    if note
                    else f"{name} is deprecated; use {replacement}."
                )
            else:
                notice = _static_str(message_node)
            if not notice:
                continue
            # The mapping carries the replacement; the shim's f-string carries
            # the horizon. Only glue the second on when the entry lacks one, so
            # a self-contained notice string is passed through untouched.
            if removal_version(notice) is None and tail_version:
                notice = f"{notice} Will be removed in v{tail_version}."
            out.append((name, notice, getattr(key, "lineno", item.lineno)))
    return out


def _docstring_claims(node: ast.AST) -> bool:
    """True if *node*'s docstring opens with "Deprecated" or a ``.. deprecated::``."""
    if not isinstance(
        node, ast.Module | ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef
    ):
        return False
    doc = ast.get_docstring(node, clean=True)
    if not doc:
        return False
    return any(_DOCSTRING_CLAIM_RE.match(line) for line in doc.splitlines())


def _opening_warn_message(
    node: ast.FunctionDef | ast.AsyncFunctionDef,
    constants: dict[str, str],
    bindings: dict[tuple[str, int], str],
) -> str | None:
    """Marker 5: the notice a public def emits as its first statement, else ``None``.

    The docstring and local imports (``import warnings``) are skipped; the next
    statement must be a bare ``DeprecationWarning`` emission. See the module
    docstring for why a later or conditional warn does not count.
    """
    if node.name.startswith("_"):
        return None
    body = list(node.body)
    if (
        body
        and isinstance(body[0], ast.Expr)
        and isinstance(body[0].value, ast.Constant)
    ):
        body = body[1:]
    while body and isinstance(body[0], ast.Import | ast.ImportFrom):
        body = body[1:]
    if not body or not isinstance(body[0], ast.Expr):
        return None
    notice = _warn_notice(body[0].value, constants, bindings)
    return None if notice is None else notice.message


def _emits_deprecation_warning(node: ast.AST) -> bool:
    """True if *node*'s subtree emits a ``DeprecationWarning`` anywhere."""
    return any(_is_deprecation_warn_call(sub) is not None for sub in ast.walk(node))


def _build_site(
    *,
    symbol: str,
    kind: str,
    node: ast.AST,
    marker_via: str | None,
    message: str,
    owner: str | None = None,
) -> DeprecationSite:
    return DeprecationSite(
        symbol=symbol,
        kind=kind,
        marker_via=marker_via,
        message=message,
        has_migration_target=has_migration_target(message),
        removal_version_raw=removal_version(message),
        docstring_claim=_docstring_claims(node),
        emits_warning=_emits_deprecation_warning(node),
        lineno=getattr(node, "lineno", 1),
        owner=owner,
    )


# ---------------------------------------------------------------------------
# Module extraction
# ---------------------------------------------------------------------------


def _notice(message: str, via: str, lineno: int) -> DeprecationNotice:
    return DeprecationNotice(
        message=message,
        via=via,
        has_migration_target=has_migration_target(message),
        removal_version_raw=removal_version(message),
        lineno=lineno,
    )


def _warn_notice(
    node: ast.AST,
    constants: dict[str, str],
    bindings: dict[tuple[str, int], str],
) -> DeprecationNotice | None:
    """The notice a ``DeprecationWarning`` call emits, or ``None`` for any other node.

    A plain ``warnings.warn`` message is read through a local binding or a
    module-level string constant when it is not a literal. Re-emitting an enum
    member's notice is not a second notice: it is graded where it is declared.
    """
    message = _is_deprecation_warn_call(node)
    if message is None:
        return None
    assert isinstance(node, ast.Call)  # _is_deprecation_warn_call checked it
    # warn_deprecated's notice is rebuilt from all its arguments, not the first.
    first = (
        node.args[0] if node.args and warn_deprecated_message(node) is None else None
    )
    if _is_member_notice_lookup(first):
        return None
    if isinstance(first, ast.Name):
        # A name the function writes is read from that write; otherwise it is a
        # module-level constant, or unreadable.
        key = (first.id, node.lineno)
        message = message or (
            bindings[key] if key in bindings else constants.get(first.id, "")
        )
    elif isinstance(first, ast.JoinedStr):
        message = _render(first, constants)
    return _notice(message, "warn", node.lineno)


def extract_notices(tree: ast.Module) -> list[DeprecationNotice]:
    """Return every deprecation *notice* in *tree* (decorator or warn call).

    Walks the whole module — including method bodies — so notices for deprecated
    parameters / modes (which are not importable symbols) are still subject to the
    authoring-hygiene checks B002 (format) and B003 (overdue removal).
    """
    notices: list[DeprecationNotice] = []
    constants = _module_string_constants(tree)
    bindings = _local_string_bindings(tree, constants)
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            dec_message = _deprecated_decorator_message(node)
            if dec_message is not None:
                notices.append(_notice(dec_message, "decorator", node.lineno))
        if isinstance(node, ast.ClassDef):
            for _member, message, lineno in _deprecated_members(node):
                notices.append(_notice(message, "enum-member", lineno))
        warn_notice = _warn_notice(node, constants, bindings)
        if warn_notice is not None:
            notices.append(warn_notice)
    # A factory-built shim has no warn call in the module for the walk above to
    # find; its notices are the table entries, each completed with remove_in=.
    if isinstance(_module_getattr(tree), ast.Call):
        for _name, message, lineno in _deprecated_constants(tree):
            notices.append(_notice(message, "module-getattr", lineno))
    return notices


def _is_member_notice_lookup(node: ast.expr | None) -> bool:
    """``Enum.__deprecated_members__["X"]``: the notice of a deprecated member.

    Warning with it re-emits a notice already graded at the enum, so it is not
    a second notice.
    """
    return (
        isinstance(node, ast.Subscript)
        and isinstance(node.value, ast.Attribute)
        and node.value.attr == _DEPRECATED_MEMBERS_ATTR
    )


def _module_string_constants(tree: ast.Module) -> dict[str, str]:
    """Module-level ``NAME = "text"`` bindings, for reading f-string notices.

    A removal version kept in one constant (``REMOVAL_VERSION = "4.0.0"``) and
    interpolated into the notice is good practice, and the notice is still
    statically known: the constant is a literal in the same module.
    """
    out: dict[str, str] = {}
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1:
            target, value = node.targets[0], node.value
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            target, value = node.target, node.value
        else:
            continue
        if (
            isinstance(target, ast.Name)
            and isinstance(value, ast.Constant)
            and isinstance(value.value, str)
        ):
            out[target.id] = value.value
    return out


def _render(node: ast.expr | None, constants: dict[str, str]) -> str:
    """:func:`_static_str`, with ``{NAME}`` filled from *constants* where known."""
    if not isinstance(node, ast.JoinedStr):
        return _static_str(node)
    parts: list[str] = []
    for part in node.values:
        if isinstance(part, ast.Constant) and isinstance(part.value, str):
            parts.append(part.value)
        elif (
            isinstance(part, ast.FormattedValue)
            and isinstance(part.value, ast.Name)
            and part.format_spec is None
            and part.conversion == -1
        ):
            parts.append(constants.get(part.value.id, ""))
    return "".join(parts)


def _own_scope(function: ast.FunctionDef | ast.AsyncFunctionDef):
    """The nodes of *function*'s body, not descending into nested scopes."""
    pending = list(ast.iter_child_nodes(function))
    while pending:
        node = pending.pop()
        yield node
        if not isinstance(
            node, ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda | ast.ClassDef
        ):
            pending.extend(ast.iter_child_nodes(node))


def _bound_names(node: ast.AST) -> list[tuple[str, ast.expr | None]]:
    """``(name, value)`` for each plain name *node* writes; value ``None`` if unknown."""
    if isinstance(node, ast.Assign):
        if len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            return [(node.targets[0].id, node.value)]
        return [
            (n.id, None)
            for t in node.targets
            for n in ast.walk(t)
            if isinstance(n, ast.Name)
        ]
    if isinstance(node, ast.AnnAssign | ast.AugAssign) and isinstance(
        node.target, ast.Name
    ):
        value = node.value if isinstance(node, ast.AnnAssign) else None
        return [(node.target.id, value)]
    if isinstance(node, ast.NamedExpr):
        return [(node.target.id, node.value)]
    return []


def _local_string_bindings(
    tree: ast.Module, constants: dict[str, str]
) -> dict[tuple[str, int], str]:
    """The text a ``warn(name, …)`` call's *name* holds, keyed by ``(name, call line)``.

    ``message = (f"…"); warnings.warn(message, DeprecationWarning)`` is a common
    shape when the same text also goes to a logger. For each such call, the
    nearest write of that name above it in the same function is the notice:
    a plain ``name = <string or f-string>`` gives its text, and any other write
    gives ``""`` (unreadable), so an earlier literal is never reused. Writes in
    nested functions or classes are another scope and do not count. A name the
    function never writes is absent, for the caller to look up at module level.
    """
    out: dict[tuple[str, int], str] = {}
    for func in ast.walk(tree):
        if not isinstance(func, ast.FunctionDef | ast.AsyncFunctionDef):
            continue
        assigned: dict[str, list[tuple[int, str]]] = {}
        calls: list[tuple[str, int]] = []
        for node in _own_scope(func):
            for name, value in _bound_names(node):
                text = _render(value, constants) if value is not None else ""
                assigned.setdefault(name, []).append((getattr(node, "lineno", 0), text))
            if (
                isinstance(node, ast.Call)
                and node.args
                and isinstance(node.args[0], ast.Name)
                and _is_deprecation_warn_call(node) == ""
            ):
                calls.append((node.args[0].id, node.lineno))
        for name, line in calls:
            before = [entry for entry in assigned.get(name, []) if entry[0] < line]
            if before:
                out[(name, line)] = max(before)[1]
    return out


def extract_sites(tree: ast.Module) -> list[DeprecationSite]:
    """Return every deprecated/claimed symbol in *tree*.

    Marked symbols come first conceptually but the list preserves source order.
    A symbol is emitted at most once even if it carries both a decorator and a
    docstring claim (the marker wins; ``docstring_claim`` is still recorded).
    """
    sites: list[DeprecationSite] = []
    constants = _module_string_constants(tree)
    bindings = _local_string_bindings(tree, constants)

    def _is_property(node: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
        """Whether *node* is decorated ``@property`` / ``@cached_property``.

        Matches the bare and the qualified spelling (``@functools.cached_property``)
        by the decorator's final name.
        """
        for dec in node.decorator_list:
            name = (
                dec.id
                if isinstance(dec, ast.Name)
                else dec.attr
                if isinstance(dec, ast.Attribute)
                else None
            )
            if name in _PROPERTY_DECORATORS:
                return True
        return False

    def _visit_def(
        node: ast.FunctionDef | ast.AsyncFunctionDef,
        kind: str,
        owner: str | None = None,
    ) -> None:
        dec_message = _deprecated_decorator_message(node)
        warn_message = (
            _opening_warn_message(node, constants, bindings)
            if dec_message is None
            else None
        )
        if dec_message is not None:
            sites.append(
                _build_site(
                    symbol=node.name,
                    kind=kind,
                    node=node,
                    marker_via="decorator",
                    message=dec_message,
                    owner=owner,
                )
            )
        elif warn_message is not None:
            sites.append(
                _build_site(
                    symbol=node.name,
                    kind=kind,
                    node=node,
                    marker_via="warn",
                    message=warn_message,
                    owner=owner,
                )
            )
        elif _docstring_claims(node):
            sites.append(
                _build_site(
                    symbol=node.name,
                    kind=kind,
                    node=node,
                    marker_via=None,
                    message="",
                    owner=owner,
                )
            )

    def _visit_class(node: ast.ClassDef) -> None:
        dec_message = _deprecated_decorator_message(node)
        warn_message = _class_warn_message(node)
        if dec_message is not None:
            marker_via, message = "decorator", dec_message
        elif warn_message is not None:
            marker_via, message = "warn", warn_message
        else:
            marker_via, message = None, ""
        if marker_via is not None or _docstring_claims(node):
            sites.append(
                _build_site(
                    symbol=node.name,
                    kind="class",
                    node=node,
                    marker_via=marker_via,
                    message=message,
                )
            )
        # Deprecated enum members are their own sites, qualified by the enum they
        # belong to: the bare member name (``daft``) is not importable and would
        # collide across enums, while ``DataframeType.daft`` is exactly the
        # attribute access a consumer writes.
        for member, member_message, lineno in _deprecated_members(node):
            sites.append(
                DeprecationSite(
                    symbol=f"{node.name}.{member}",
                    kind="enum_member",
                    marker_via="enum-member",
                    message=member_message,
                    has_migration_target=has_migration_target(member_message),
                    removal_version_raw=removal_version(member_message),
                    docstring_claim=False,
                    emits_warning=False,
                    lineno=lineno,
                )
            )

    # Walk top-level and one class level deep: top-level funcs/classes are
    # importable symbols; methods (one level inside a class) cover @deprecated
    # methods like ``upload_to_atlan``.  Deeper nesting is not an importable
    # surface and is out of scope.
    for node in tree.body:
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            _visit_def(node, "function")
        elif isinstance(node, ast.ClassDef):
            _visit_class(node)
            for item in node.body:
                if isinstance(item, ast.FunctionDef | ast.AsyncFunctionDef):
                    _visit_def(
                        item,
                        "property" if _is_property(item) else "method",
                        owner=node.name,
                    )

    # Constants served by a PEP 562 ``__getattr__`` shim. Emitted last because
    # they are synthesised from a mapping rather than found at a def site, so
    # source order does not apply to them the way it does above.
    for name, message, lineno in _deprecated_constants(tree):
        sites.append(
            DeprecationSite(
                symbol=name,
                kind="constant",
                marker_via="module-getattr",
                message=message,
                has_migration_target=has_migration_target(message),
                removal_version_raw=removal_version(message),
                docstring_claim=False,
                emits_warning=True,
                lineno=lineno,
            )
        )

    return sites
