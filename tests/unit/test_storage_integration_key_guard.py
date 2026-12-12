"""Guard: real-cloud storage integration tests must not write or delete fixed keys.

The ``tests/integration/storage/test_binding_*.py`` tests run against one real
bucket per provider, shared by every PR's storage leg and the nightly run. A key
that is the same on every run (a string literal, or a name bound only to one)
lets two overlapping runs collide: one run's ``finally`` cleanup deletes the
object the other is still downloading, which reads as a size or hash mismatch,
or a NotFound, in the storage layer. Every write or delete key must carry a
per-run component (``uuid.uuid4()``, as the SDR binding tests do).

The guard parses each file and, for every call to a storage write or delete
API, resolves the key argument through local and module-level bindings. A key
whose value is fully known without running the test fails the guard.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[2]
_BINDING_TESTS = sorted(
    (_REPO_ROOT / "tests" / "integration" / "storage").glob("test_binding_*.py")
)

# Test functions in these files that write only to a ``tmp_path`` LocalStore,
# never to the shared bucket, so a fixed key there cannot collide across runs.
# Keyed by file name; an entry whose function no longer exists fails the guard.
_LOCAL_STORE_ONLY: dict[str, frozenset[str]] = {
    "test_binding_sdr_workflow_publish.py": frozenset(
        {"test_workflow_output_persists_via_file_ref_locally"}
    ),
}

# Callee name → (positional index of the key, keyword names of the key).
# Covers the SDK write/delete entry points the binding tests use:
# ``CloudStore.upload(local_path, key)``, ``transfer.upload(local_path,
# storage_path)``, ``CloudStore.upload_dir(local_dir, prefix)``,
# ``ops.upload_file/upload_bytes/put_json/delete(key, ...)``,
# ``CloudStore.upload_bytes(key, data)`` and
# ``persist_file_refs(store, refs, output_path=...)``.
_KEY_ARGS: dict[str, tuple[int | None, tuple[str, ...]]] = {
    "upload": (1, ("key", "storage_path")),
    "transfer_upload": (1, ("storage_path",)),
    "upload_dir": (1, ("prefix",)),
    "upload_file": (0, ("key",)),
    "upload_bytes": (0, ("key",)),
    "put_json": (0, ("key",)),
    "delete": (0, ("key",)),
    "persist_file_refs": (None, ("output_path",)),
}
# Raw obstore calls take the store first: ``obstore.put(store, path, ...)``,
# ``obstore.delete(store, paths)``.
_OBSTORE_KEY_ARGS: dict[str, tuple[int | None, tuple[str, ...]]] = {
    "put": (1, ("path",)),
    "put_async": (1, ("path",)),
    "delete": (1, ("paths",)),
    "delete_async": (1, ("paths",)),
}


def _callee(call: ast.Call) -> tuple[str | None, str | None]:
    """Return ``(receiver_name, callee_name)`` for ``recv.name(...)`` or ``name(...)``."""
    func = call.func
    if isinstance(func, ast.Attribute):
        recv = func.value.id if isinstance(func.value, ast.Name) else None
        return recv, func.attr
    if isinstance(func, ast.Name):
        return None, func.id
    return None, None


def _key_arg(call: ast.Call) -> ast.expr | None:
    recv, name = _callee(call)
    if name is None:
        return None
    table = _OBSTORE_KEY_ARGS if recv == "obstore" else _KEY_ARGS
    if name not in table:
        return None
    pos, kws = table[name]
    for kw in call.keywords:
        if kw.arg in kws:
            return kw.value
    if pos is not None and len(call.args) > pos:
        arg = call.args[pos]
        return None if isinstance(arg, ast.Starred) else arg
    return None


class _Scope:
    """Name → every expression bound to it in one function (plus module scope)."""

    def __init__(self, node: ast.AST, parent: _Scope | None = None) -> None:
        self.parent = parent
        self.bindings: dict[str, list[ast.expr]] = {}
        for child in _walk_same_scope(node):
            if isinstance(child, ast.Assign):
                for target in child.targets:
                    self._bind(target, child.value)
            elif isinstance(child, (ast.AnnAssign, ast.NamedExpr)) and child.value:
                self._bind(child.target, child.value)
            elif isinstance(child, (ast.For, ast.AsyncFor, ast.comprehension)):
                self._bind_loop(child.target, child.iter)

    def _bind(self, target: ast.expr, value: ast.expr) -> None:
        if isinstance(target, ast.Name):
            self.bindings.setdefault(target.id, []).append(value)
        elif isinstance(target, ast.Starred):
            self._bind(target.value, value)
        elif isinstance(target, (ast.Tuple, ast.List)):
            # ``a, b = ("x", y)``: pair element-wise when the shapes line up.
            # Otherwise (``a, b = pair``, starred targets, loop tuples) bind
            # every name to the whole value: ``_is_fixed`` then calls a name
            # fixed when any element of that value is, which over-reports
            # rather than letting a fixed key through.
            elts = value.elts if isinstance(value, (ast.Tuple, ast.List)) else None
            paired = (
                elts is not None
                and len(elts) == len(target.elts)
                and not any(isinstance(e, ast.Starred) for e in target.elts + elts)
            )
            for i, sub in enumerate(target.elts):
                self._bind(sub, elts[i] if paired and elts else value)

    def _bind_loop(self, target: ast.expr, iterable: ast.expr) -> None:
        # ``for k in (a, b)`` / ``for k in KEYS``: bind k to the iterable;
        # ``_is_fixed`` treats a collection as fixed when any element is.
        self._bind(target, iterable)

    def lookup(self, name: str) -> list[ast.expr] | None:
        if name in self.bindings:
            return self.bindings[name]
        return self.parent.lookup(name) if self.parent else None


def _walk_same_scope(node: ast.AST):
    """Yield descendants of ``node`` without entering nested function or class bodies."""
    stack = list(ast.iter_child_nodes(node))
    while stack:
        child = stack.pop()
        yield child
        if isinstance(
            child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)
        ):
            continue
        stack.extend(ast.iter_child_nodes(child))


def _is_fixed(
    expr: ast.expr, scope: _Scope, seen: frozenset[str] = frozenset()
) -> bool:
    """True when ``expr`` evaluates to the same string on every run.

    A name is fixed when ANY of its bindings is fixed: a path that reaches a
    literal key on some branch still collides across runs.
    """
    if isinstance(expr, ast.Constant):
        return isinstance(expr.value, str)
    if isinstance(expr, ast.JoinedStr):
        return all(
            _is_fixed(v.value, scope, seen)
            for v in expr.values
            if isinstance(v, ast.FormattedValue)
        )
    if isinstance(expr, (ast.Tuple, ast.List, ast.Set)):
        return any(_is_fixed(e, scope, seen) for e in expr.elts)
    if isinstance(expr, ast.BinOp) and isinstance(expr.op, (ast.Add, ast.Mod)):
        return _is_fixed(expr.left, scope, seen) and _is_fixed(expr.right, scope, seen)
    if isinstance(expr, ast.Name):
        if expr.id in seen:
            return False
        bound = scope.lookup(expr.id)
        if not bound:
            return False  # parameter, import, or runtime value
        return any(_is_fixed(b, scope, seen | {expr.id}) for b in bound)
    return False


def fixed_key_sites(
    source: str, exempt_functions: frozenset[str] = frozenset()
) -> tuple[list[str], int]:
    """Return ``(violations, key_sites_seen)`` for one module's source.

    Calls inside a function named in ``exempt_functions`` (at any nesting
    depth) are skipped.
    """
    tree = ast.parse(source)
    module_scope = _Scope(tree)
    violations: list[str] = []
    sites = 0

    def visit(node: ast.AST, scope: _Scope) -> None:
        nonlocal sites
        for child in _walk_same_scope(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                if child.name not in exempt_functions:
                    visit(child, _Scope(child, scope))
            elif isinstance(child, ast.Call):
                key = _key_arg(child)
                if key is None:
                    continue
                sites += 1
                if _is_fixed(key, scope):
                    violations.append(
                        f"line {child.lineno}: {ast.unparse(child.func)}"
                        f"(... {ast.unparse(key)} ...)"
                    )

    visit(tree, module_scope)
    return violations, sites


# ---------------------------------------------------------------------------
# The guard
# ---------------------------------------------------------------------------


def test_binding_tests_were_found() -> None:
    names = {p.name for p in _BINDING_TESTS}
    assert "test_binding_gcs.py" in names, names


@pytest.mark.parametrize("path", _BINDING_TESTS, ids=lambda p: p.name)
def test_no_fixed_key_written_or_deleted(path: Path) -> None:
    exempt = _LOCAL_STORE_ONLY.get(path.name, frozenset())
    violations, _ = fixed_key_sites(path.read_text(encoding="utf-8"), exempt)
    assert not violations, (
        f"{path.relative_to(_REPO_ROOT)} writes or deletes a key that is the "
        "same on every run, in a bucket shared by concurrent CI runs. Put the "
        'key under a per-run prefix, e.g. f"integ-x/{uuid.uuid4().hex}/...":\n  '
        + "\n  ".join(violations)
    )


def test_local_store_exemptions_are_not_stale() -> None:
    by_name = {p.name: p for p in _BINDING_TESTS}
    for file_name, functions in _LOCAL_STORE_ONLY.items():
        assert file_name in by_name, f"exempted file {file_name} no longer exists"
        defined = {
            n.name
            for n in ast.walk(ast.parse(by_name[file_name].read_text("utf-8")))
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
        }
        missing = functions - defined
        assert not missing, f"stale exemptions in {file_name}: {sorted(missing)}"


def test_guard_sees_the_gcs_large_payload_keys() -> None:
    """Keeps the guard from going vacuous if a call shape changes: the GCS file
    has two uploads and a cleanup delete over both keys."""
    path = _REPO_ROOT / "tests" / "integration" / "storage" / "test_binding_gcs.py"
    _, sites = fixed_key_sites(path.read_text(encoding="utf-8"))
    assert sites >= 3, f"expected >=3 write/delete key sites, saw {sites}"


# ---------------------------------------------------------------------------
# The detector itself (red cases prove the guard can fail)
# ---------------------------------------------------------------------------

_FIXED_CASES = {
    "literal_via_names_and_loop": """
async def t(cs, src):
    cs_key = "integ-large/cloudstore.bin"
    ops_key = "integ-large/ops-chunked.bin"
    try:
        await cs.upload(local_path=src, key=cs_key)
        await ops.upload_file(ops_key, src, store=cs.store)
    finally:
        for k in (cs_key, ops_key):
            await ops.delete(k, store=cs.store)
""",
    "direct_literal": """
async def t(cs):
    await cs.upload_bytes("integ/x.bin", b"x")
""",
    "fstring_of_literals": """
PREFIX = "integ"
async def t(cs):
    name = "x.bin"
    await ops.delete(f"{PREFIX}/{name}", store=cs.store)
""",
    "single_tuple_unpack": """
async def t(store):
    key, = ("integ/fixed",)
    await ops.delete(key, store=store)
""",
    "paired_unpack": """
async def t(store, run):
    key, other = "integ/fixed", f"integ/{run}"
    await ops.delete(key, store=store)
""",
    "starred_unpack": """
async def t(store):
    first, *rest = ["integ/a.bin", "integ/b.bin"]
    for k in rest:
        await ops.delete(k, store=store)
""",
    "unpack_from_name": """
PAIR = ("integ/a.bin", "integ/b.bin")
async def t(store):
    a, b = PAIR
    await ops.delete(b, store=store)
""",
    "loop_over_module_list": """
KEYS = ["integ/a.bin", "integ/b.bin"]
async def t(store):
    for k in KEYS:
        await ops.delete(k, store=store)
""",
    "concatenation": """
async def t(store):
    await obstore.put(store, "integ/" + "x.bin", b"x")
""",
    "transfer_upload_storage_path": """
async def t(store):
    await transfer_upload("", "integ/published", store=store)
""",
}

_DYNAMIC_CASES = {
    "uuid_prefix": """
async def t(cs, src):
    run_prefix = f"integ-large/{uuid.uuid4().hex}"
    cs_key = f"{run_prefix}/cloudstore.bin"
    try:
        await cs.upload(local_path=src, key=cs_key)
    finally:
        for k in (cs_key,):
            await ops.delete(k, store=cs.store)
""",
    "key_from_listing": """
async def t(store, tag):
    for key in await _list_keys(store, tag):
        await ops.delete(key, store=store)
""",
    "paired_unpack_dynamic_side": """
async def t(store, run):
    label, key = "integ/fixed", f"integ/{uuid.uuid4().hex}"
    await ops.delete(key, store=store)
""",
    "key_from_helper": """
def _run_tag(p):
    return f"integ/{p}-{uuid.uuid4().hex[:8]}"
async def t(cs):
    tag = _run_tag("gcs")
    await cs.upload_bytes(f"{tag}/a.json", b"x")
""",
    "transfer_upload_literal_local_path_only": """
async def t(store, dst_prefix):
    await transfer_upload("", dst_prefix, store=store)
""",
}


def test_detector_skips_exempt_functions_only() -> None:
    source = """
async def local_only(store):
    await ops.delete("integ/a.bin", store=store)
async def shared(store):
    await ops.delete("integ/b.bin", store=store)
"""
    violations, _ = fixed_key_sites(source, frozenset({"local_only"}))
    assert len(violations) == 1 and "integ/b.bin" in violations[0], violations


@pytest.mark.parametrize("source", _FIXED_CASES.values(), ids=_FIXED_CASES.keys())
def test_detector_flags_fixed_keys(source: str) -> None:
    violations, sites = fixed_key_sites(source)
    assert sites >= 1
    assert violations


@pytest.mark.parametrize("source", _DYNAMIC_CASES.values(), ids=_DYNAMIC_CASES.keys())
def test_detector_allows_per_run_keys(source: str) -> None:
    violations, sites = fixed_key_sites(source)
    assert sites >= 1
    assert not violations, violations
