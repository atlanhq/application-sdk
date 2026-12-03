"""P070 SmallObjectReadWrittenToFile — a download done through memory.

``get_bytes`` / ``get_json`` (``application_sdk.storage``) and
``CloudStore.get_bytes`` read one object into memory. They are for small
objects: markers, configs, sidecars. They sit outside the transfer memory
budget and do not check the ``.sha256`` sidecar. Writing what they return
straight into a local file is a file download done the wrong way:

    Path(p).write_bytes(await get_bytes(key))

That works on a 2 MiB file and fails only once the object grows past the
runtime cap (``StorageObjectTooLargeError``), in production. Below the cap it
still skips the integrity check that ``download_file`` performs. So the rule
targets the pattern, not the size: it is wrong at any size.

Sources
-------
* ``get_bytes`` / ``get_json`` imported from ``application_sdk.storage`` or
  ``application_sdk.storage.ops``, plus the private ``ops._get_bytes`` that
  apps reached for before the public readers existed. The direct form, an
  ``as`` alias, and the module-attribute forms (``storage.get_bytes``,
  ``ops.get_bytes``, ``application_sdk.storage.get_bytes``) all resolve.
* ``<store>.get_bytes(...)`` where ``<store>`` is a ``CloudStore``: a local name
  every binding of which is a ``CloudStore(...)`` / ``CloudStore.<factory>(...)``
  call, or a parameter annotated ``CloudStore``.

Names are resolved the way Python resolves them (:func:`scoped_calls`), so a
function's own parameter or helper that happens to be called ``get_bytes`` is
not mistaken for the SDK reader.

Sinks
-----
* ``<x>.write_bytes(<result>)`` — ``pathlib.Path`` and ``anyio.Path`` alike.
* ``<f>.write(<result>)`` where ``<f>`` is a file opened for binary write
  (a literal mode containing ``b`` and one of ``w`` / ``a`` / ``x``) by
  ``open``, ``io.open``, ``<path>.open``, ``aiofiles.open`` or
  ``anyio.open_file``, bound through ``with`` / ``async with`` or an
  assignment, or chained directly (``open(p, "wb").write(...)``).
* ``json.dump(<get_json result>, <f>)`` — re-serialising a JSON object into a
  file is the same copy through memory.

Flow
----
The result itself, or one assignment hop inside the same function scope
(``data = await get_bytes(k)`` … ``path.write_bytes(data)``). The hop is only
followed when *every* binding of that name in the scope is such a read: a name
that is later rebound (``data = transform(data)``) holds something else by the
time it is written, and statically we cannot tell which. A second hop, or a
value that passes through any other call first, is not followed — parsing the
bytes and writing what was parsed is not a download.

Accepted false negatives: a mode string that is not a literal, a handle
passed into a helper that writes it, a ``CloudStore`` reached through an
attribute (``self.store``), and text-mode writes of a decoded value.
"""

from __future__ import annotations

import ast
from collections.abc import Callable, Iterator

from conformance.suite.checks._ast_common import (
    UNTRUSTED,
    NameResolver,
    _IgnoreDirective,
    make_finding,
    scoped_calls,
)
from conformance.suite.schema.findings import Finding

_RULE_ID = "P070"

#: Fully qualified readers that hold a whole object in memory, mapped to the
#: family name the message uses.
_READERS: dict[str, str] = {
    "application_sdk.storage.get_bytes": "get_bytes",
    "application_sdk.storage.get_json": "get_json",
    "application_sdk.storage.ops.get_bytes": "get_bytes",
    "application_sdk.storage.ops.get_json": "get_json",
    "application_sdk.storage.ops._get_bytes": "get_bytes",
}

#: Where ``CloudStore`` can be imported from.
_CLOUD_STORE_PATHS: frozenset[str] = frozenset(
    {"application_sdk.storage.CloudStore", "application_sdk.storage.cloud.CloudStore"}
)

#: Openers whose mode is the second positional argument (or ``mode=``).
_PATH_FIRST_OPENERS: frozenset[str] = frozenset(
    {"open", "io.open", "aiofiles.open", "anyio.open_file"}
)

_SDK_ROOT = "application_sdk"

_KIND_READER = "reader"
_KIND_CLOUD_CTOR = "cloud_ctor"

_FUNC_DEFS = (ast.FunctionDef, ast.AsyncFunctionDef)


# ── import resolution ────────────────────────────────────────────────────────


def _classify_import(node: ast.Import | ast.ImportFrom) -> dict[str, str]:
    """Bind each imported name to ``path:<fully qualified origin>`` for SDK names.

    Every other name an import binds is :data:`UNTRUSTED`, so it still shadows
    an outer SDK binding of the same name.
    """
    bound: dict[str, str] = {}
    if isinstance(node, ast.ImportFrom):
        module = node.module or ""
        is_sdk = node.level == 0 and (
            module == _SDK_ROOT or module.startswith(_SDK_ROOT + ".")
        )
        for alias in node.names:
            name = alias.asname or alias.name
            bound[name] = f"path:{module}.{alias.name}" if is_sdk else UNTRUSTED
        return bound
    for alias in node.names:
        is_sdk = alias.name == _SDK_ROOT or alias.name.startswith(_SDK_ROOT + ".")
        if alias.asname:
            bound[alias.asname] = f"path:{alias.name}" if is_sdk else UNTRUSTED
        else:
            root = alias.name.split(".", 1)[0]
            bound[root] = f"path:{root}" if is_sdk else UNTRUSTED
    return bound


def _qualified(func: ast.expr, resolve: NameResolver) -> str | None:
    """The fully qualified SDK path *func* names at this call, else ``None``."""
    chain: list[str] = []
    node = func
    while isinstance(node, ast.Attribute):
        chain.append(node.attr)
        node = node.value
    if not isinstance(node, ast.Name):
        return None
    kind = resolve(node.id)
    if kind is None or not kind.startswith("path:"):
        return None
    return ".".join([kind.removeprefix("path:"), *reversed(chain)])


def _match_call(call: ast.Call, resolve: NameResolver) -> tuple[str, str] | None:
    """Classify *call* as an SDK in-memory read or a ``CloudStore`` construction."""
    path = _qualified(call.func, resolve)
    if path is None:
        return None
    if path in _READERS:
        return _KIND_READER, _READERS[path]
    if path in _CLOUD_STORE_PATHS or path.rsplit(".", 1)[0] in _CLOUD_STORE_PATHS:
        # ``CloudStore(...)`` or a factory such as ``CloudStore.from_credentials``.
        return _KIND_CLOUD_CTOR, "CloudStore"
    return None


def _cloud_store_names(tree: ast.AST) -> set[str]:
    """Names this file binds to ``CloudStore`` by import, for annotations."""
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.level == 0:
            for alias in node.names:
                if f"{node.module}.{alias.name}" in _CLOUD_STORE_PATHS:
                    names.add(alias.asname or alias.name)
    return names


# ── scope walking ────────────────────────────────────────────────────────────


def _own_nodes(scope: ast.AST) -> Iterator[ast.AST]:
    """Every node in *scope*'s own body, not inside a nested function or class."""
    body = scope.body if isinstance(scope, (*_FUNC_DEFS, ast.Module)) else []
    stack: list[ast.AST] = list(body)
    while stack:
        node = stack.pop()
        yield node
        if isinstance(node, (*_FUNC_DEFS, ast.ClassDef, ast.Lambda)):
            continue
        stack.extend(ast.iter_child_nodes(node))


def _unwrap(expr: ast.expr) -> ast.expr:
    """Strip ``await`` so ``await get_bytes(k)`` and ``get_bytes(k)`` match alike."""
    while isinstance(expr, ast.Await):
        expr = expr.value
    return expr


def _names_in(target: ast.AST) -> Iterator[str]:
    """Every name a (possibly nested) assignment target binds."""
    for sub in ast.walk(target):
        if isinstance(sub, ast.Name):
            yield sub.id


def _assign_bindings(node: ast.Assign) -> Iterator[tuple[str, ast.expr | None]]:
    for target in node.targets:
        if isinstance(target, ast.Name):
            yield target.id, node.value
        else:
            # Unpacking: no single name holds the whole value.
            yield from ((name, None) for name in _names_in(target))


def _node_bindings(node: ast.AST) -> Iterator[tuple[str, ast.expr | None]]:
    """The ``(name, value)`` pairs one statement or clause binds.

    ``None`` stands for a binding whose value is not a single expression
    (a loop target, an augmented assignment, an ``except`` name, an import, a
    nested ``def``), which never counts as a source read. A ``with`` target is
    recorded as its context expression, so a file handle can be traced to the
    ``open`` that produced it.
    """
    if isinstance(node, ast.Assign):
        yield from _assign_bindings(node)
    elif isinstance(node, (ast.AnnAssign, ast.NamedExpr)):
        if isinstance(node.target, ast.Name):
            yield node.target.id, node.value
    elif isinstance(node, ast.withitem):
        if isinstance(node.optional_vars, ast.Name):
            yield node.optional_vars.id, node.context_expr
    else:
        yield from ((name, None) for name in _opaque_names(node))


def _opaque_names(node: ast.AST) -> Iterator[str]:
    """Names *node* binds to something other than a single expression."""
    if isinstance(node, (ast.AugAssign, ast.For, ast.AsyncFor, ast.comprehension)):
        yield from _names_in(node.target)
    elif isinstance(node, ast.ExceptHandler) and node.name:
        yield node.name
    elif isinstance(node, (*_FUNC_DEFS, ast.ClassDef)):
        yield node.name
    elif isinstance(node, (ast.Import, ast.ImportFrom)):
        for alias in node.names:
            yield (alias.asname or alias.name).split(".", 1)[0]


def _binding_values(scope: ast.AST) -> dict[str, list[ast.expr | None]]:
    """Each name *scope* binds, mapped to the value of every binding."""
    values: dict[str, list[ast.expr | None]] = {}
    if isinstance(scope, _FUNC_DEFS):
        a = scope.args
        for arg in (*a.posonlyargs, *a.args, *a.kwonlyargs, a.vararg, a.kwarg):
            if arg is not None:
                values.setdefault(arg.arg, []).append(None)
    for node in _own_nodes(scope):
        for name, value in _node_bindings(node):
            values.setdefault(name, []).append(value)
    return values


def _annotated_cloud_store(scope: ast.AST, cloud_names: set[str]) -> set[str]:
    """Parameters of *scope* annotated ``CloudStore`` (bare, ``| None`` or quoted)."""
    if not isinstance(scope, _FUNC_DEFS) or not cloud_names:
        return set()
    a = scope.args
    hits: set[str] = set()
    for arg in (*a.posonlyargs, *a.args, *a.kwonlyargs):
        ann = arg.annotation
        if ann is None:
            continue
        if isinstance(ann, ast.Constant) and isinstance(ann.value, str):
            try:
                ann = ast.parse(ann.value, mode="eval").body
            except SyntaxError:
                continue
        if any(isinstance(n, ast.Name) and n.id in cloud_names for n in ast.walk(ann)):
            hits.add(arg.arg)
    return hits


# ── the check ────────────────────────────────────────────────────────────────


class _Scope:
    """What one function (or module) scope binds, for source and sink tracing."""

    def __init__(
        self,
        scope: ast.AST,
        readers: dict[int, str],
        cloud_ctors: set[int],
        cloud_names: set[str],
    ) -> None:
        self._readers = readers
        self._cloud_ctors = cloud_ctors
        self._values = _binding_values(scope)
        self._cloud_params = _annotated_cloud_store(scope, cloud_names)

    def _single_kind(
        self, name: str, classify: Callable[[ast.expr], str | None]
    ) -> str | None:
        """``classify``'s answer if every binding of *name* gives the same one."""
        bound = self._values.get(name)
        if not bound:
            return None
        kinds = {classify(v) if v is not None else None for v in bound}
        if len(kinds) != 1:
            return None
        return kinds.pop()

    # sources -------------------------------------------------------------

    def _is_cloud_store(self, expr: ast.expr) -> bool:
        if not isinstance(expr, ast.Name):
            return False
        if expr.id in self._cloud_params:
            # A parameter is bound once, by the caller; a later rebinding in
            # the body would make the values list longer than this one entry.
            return len(self._values.get(expr.id, [])) == 1
        return (
            self._single_kind(
                expr.id,
                lambda v: "cloud" if id(_unwrap(v)) in self._cloud_ctors else None,
            )
            == "cloud"
        )

    def _read_family(self, expr: ast.expr) -> str | None:
        """The reader family when *expr* is itself an in-memory read."""
        expr = _unwrap(expr)
        if isinstance(expr, ast.BoolOp):
            # ``await get_bytes(k) or b""`` — the read is still what is written.
            for value in expr.values:
                family = self._read_family(value)
                if family is not None:
                    return family
            return None
        if not isinstance(expr, ast.Call):
            return None
        family = self._readers.get(id(expr))
        if family is not None:
            return family
        func = expr.func
        if (
            isinstance(func, ast.Attribute)
            and func.attr == "get_bytes"
            and self._is_cloud_store(func.value)
        ):
            return "CloudStore.get_bytes"
        return None

    def source_family(self, expr: ast.expr) -> str | None:
        """The reader family when *expr* is a read or one hop from one."""
        family = self._read_family(expr)
        if family is not None:
            return family
        expr = _unwrap(expr)
        if isinstance(expr, ast.Name):
            return self._single_kind(expr.id, self._read_family)
        return None

    # sinks ---------------------------------------------------------------

    def is_binary_write_handle(self, expr: ast.expr) -> bool:
        """True when *expr* is a file opened for binary write."""
        expr = _unwrap(expr)
        if isinstance(expr, ast.Call):
            return _opens_for_binary_write(expr)
        if isinstance(expr, ast.Name):
            return (
                self._single_kind(
                    expr.id,
                    lambda v: "bw" if self.is_binary_write_handle(v) else None,
                )
                == "bw"
            )
        return False


def _dotted(node: ast.expr) -> str | None:
    parts: list[str] = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if not isinstance(node, ast.Name):
        return None
    parts.append(node.id)
    return ".".join(reversed(parts))


def _mode_arg(call: ast.Call, position: int) -> ast.expr | None:
    for kw in call.keywords:
        if kw.arg == "mode":
            return kw.value
    return call.args[position] if len(call.args) > position else None


def _opens_for_binary_write(call: ast.Call) -> bool:
    """True when *call* opens a file with a literal binary-write mode."""
    func = call.func
    name = _dotted(func)
    if name in _PATH_FIRST_OPENERS:
        mode = _mode_arg(call, 1)
    elif isinstance(func, ast.Attribute) and func.attr == "open":
        # ``Path(p).open("wb")`` / ``anyio.Path(p).open("wb")``: mode first.
        mode = _mode_arg(call, 0)
    else:
        return False
    if not (isinstance(mode, ast.Constant) and isinstance(mode.value, str)):
        return False
    return "b" in mode.value and any(c in mode.value for c in "wax")


def _sink_payload(call: ast.Call, scope: _Scope) -> tuple[ast.expr, str] | None:
    """The written expression and a sink label when *call* writes a local file."""
    func = call.func
    if not isinstance(func, ast.Attribute):
        return None
    if func.attr == "write_bytes" and len(call.args) == 1:
        return call.args[0], "write_bytes()"
    if (
        func.attr == "write"
        and len(call.args) == 1
        and scope.is_binary_write_handle(func.value)
    ):
        return call.args[0], "a file opened for binary write"
    if func.attr == "dump" and _dotted(func.value) == "json" and len(call.args) >= 2:
        return call.args[0], "json.dump()"
    return None


def _scopes(tree: ast.AST) -> Iterator[ast.AST]:
    yield tree
    for node in ast.walk(tree):
        if isinstance(node, _FUNC_DEFS):
            yield node


def check_p070(
    tree: ast.AST,
    filename: str,
    directives: dict[int, _IgnoreDirective],
) -> list[Finding]:
    """Emit P070 where an in-memory object read is written into a local file."""
    readers: dict[int, str] = {}
    cloud_ctors: set[int] = set()
    for call, (kind, family) in scoped_calls(tree, _classify_import, _match_call):
        if kind == _KIND_READER:
            readers[id(call)] = family
        else:
            cloud_ctors.add(id(call))
    cloud_names = _cloud_store_names(tree)
    if not readers and not cloud_ctors and not cloud_names:
        return []

    findings: list[Finding] = []
    for scope_node in _scopes(tree):
        scope = _Scope(scope_node, readers, cloud_ctors, cloud_names)
        for node in _own_nodes(scope_node):
            if not isinstance(node, ast.Call):
                continue
            sink = _sink_payload(node, scope)
            if sink is None:
                continue
            payload, label = sink
            family = scope.source_family(payload)
            if family is None:
                continue
            if label == "json.dump()" and family != "get_json":
                continue
            findings.append(_finding(filename, node, family, label, directives))
    findings.sort(key=lambda f: (f.line, f.column))
    return findings


def _finding(
    filename: str,
    node: ast.Call,
    family: str,
    label: str,
    directives: dict[int, _IgnoreDirective],
) -> Finding:
    if family == "CloudStore.get_bytes":
        fix = (
            "Stream it to disk with CloudStore.download(key=..., output_dir=...), "
            "which never holds the whole object in memory."
        )
    else:
        fix = (
            "Stream it to disk with download_file(key, local_path=...), or "
            "download_file_chunked for GB-class objects: they honour the transfer "
            "memory budget and check the .sha256 sidecar, which this read does not."
        )
    return make_finding(
        filename=filename,
        rule_id=_RULE_ID,
        node=node,
        message=(
            f"The result of {family}() is written to a local file through {label}: "
            "a file download done through memory. "
            f"{family}() is for small objects (markers, configs); it holds the whole "
            "object in memory, so this works until the object grows past the "
            "small-object cap and then fails in production. "
            f"{fix} If the bytes are genuinely a small payload that must be "
            "materialised as-is, suppress with "
            "'# conformance: ignore[P070] <reason>'."
        ),
        directives=directives,
    )
