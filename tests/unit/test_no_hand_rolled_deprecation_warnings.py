"""No new hand-written ``warnings.warn(..., DeprecationWarning)`` in the SDK.

``application_sdk._deprecation.warn_deprecated`` is the one way to emit a
deprecation notice for a deprecated call shape. Conformance B002/B003 grade it,
and the deprecated-symbol manifest records it, only from its literal ``name``,
``replacement`` and ``remove_in`` arguments. A ``warnings.warn`` built from
a message variable is invisible to both, so the removal it promises can ship
late or never.

The sites below predate the rule. The list only shrinks: a site that moves to
``warn_deprecated`` (or is deleted) must leave it, and a new site must not
join it. Code in ``_deprecation.py`` itself is exempt, since it is the helper.
"""

from __future__ import annotations

import ast
import hashlib
from collections import Counter
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[2]
_SDK_ROOT = _REPO_ROOT / "application_sdk"
_EXEMPT = {"application_sdk/_deprecation.py"}

#: ``(file, enclosing scope, call digest)``; see :func:`_call_digest`.
_Site = tuple[str, str, str]

#: The hand-written call sites that predate the rule. Do not add to it: route a
#: new notice through ``warn_deprecated``. Editing one of these calls changes its
#: digest; convert it to ``warn_deprecated`` rather than re-recording it.
_LEGACY_SITES: frozenset[_Site] = frozenset(
    {
        ("application_sdk/app/base.py", "AppError.__init__", "461c65171a30"),
        (
            "application_sdk/app/entrypoint.py",
            "EntryPointContractError.__init__",
            "953c47388950",
        ),
        ("application_sdk/app/task.py", "TaskContractError.__init__", "a246dc441ef6"),
        (
            "application_sdk/common/error_codes.py",
            "AtlanError.__init__",
            "f3483d9f24c8",
        ),
        (
            "application_sdk/contracts/base.py",
            "ContractValidationError.__init__",
            "e2f4d29140d9",
        ),
        (
            "application_sdk/credentials/utils.py",
            "resolve_credential_file",
            "445872b2b78c",
        ),
        ("application_sdk/dev/_runner.py", "run_dev_combined", "9e2939baf2ea"),
        ("application_sdk/dev/_runner.py", "run_dev_combined", "fe6f23ffcd48"),
        ("application_sdk/discovery.py", "DiscoveryError.__init__", "e4be4863bb51"),
        (
            "application_sdk/execution/_temporal/preflight_gate.py",
            "_mode_from_deprecated_enforce",
            "85969f049015",
        ),
        (
            "application_sdk/handler/_preflight_outcome.py",
            "warn_if_partial",
            "0d2144b6d9ef",
        ),
        ("application_sdk/handler/base.py", "HandlerError.__init__", "01031d83ddc6"),
        (
            "application_sdk/handler/object_routes.py",
            "register_object_routes.update_workflow_config",
            "de6aedbc6528",
        ),
        (
            "application_sdk/handler/workflow_routes.py",
            "_parse_start_request",
            "244876c5e60d",
        ),
        (
            "application_sdk/infrastructure/bindings.py",
            "BindingError.__init__",
            "fe8c7aa36f9a",
        ),
        (
            "application_sdk/infrastructure/credential_vault.py",
            "CredentialVaultError.__init__",
            "1df6444ea23c",
        ),
        (
            "application_sdk/infrastructure/pubsub.py",
            "PubSubError.__init__",
            "eda102c69f77",
        ),
        (
            "application_sdk/infrastructure/state.py",
            "StateStoreError.__init__",
            "8b301f2f87a1",
        ),
        (
            "application_sdk/observability/observability.py",
            "_warn_retention_params_deprecated",
            "a3ba3305959f",
        ),
        ("application_sdk/storage/formats/__init__.py", "Writer.write", "9718ffc6f202"),
        (
            "application_sdk/storage/formats/__init__.py",
            "Writer.write_batches",
            "9718ffc6f202",
        ),
        (
            "application_sdk/storage/formats/json.py",
            "JsonFileReader.__init__",
            "27120ea2cdef",
        ),
        (
            "application_sdk/storage/formats/json.py",
            "JsonFileReader.__init__",
            "cd8191967eaf",
        ),
        (
            "application_sdk/storage/formats/json.py",
            "JsonFileWriter.__init__",
            "27120ea2cdef",
        ),
        (
            "application_sdk/storage/formats/json.py",
            "JsonFileWriter.__init__",
            "f2940fa3b7e4",
        ),
        (
            "application_sdk/storage/formats/parquet.py",
            "ParquetFileReader.__init__",
            "4d0f89fb7f27",
        ),
        (
            "application_sdk/storage/formats/parquet.py",
            "ParquetFileReader.__init__",
            "9558a6ad3af2",
        ),
        (
            "application_sdk/storage/formats/parquet.py",
            "ParquetFileWriter.__init__",
            "4d0f89fb7f27",
        ),
        (
            "application_sdk/storage/formats/parquet.py",
            "ParquetFileWriter.__init__",
            "c3ad9de444af",
        ),
        (
            "application_sdk/templates/base_metadata_extractor.py",
            "BaseMetadataExtractor.__init_subclass__",
            "4da8eda1938b",
        ),
        (
            "application_sdk/templates/incremental_sql_metadata_extractor.py",
            "IncrementalSqlMetadataExtractor.__init_subclass__",
            "0c2df61529a6",
        ),
        (
            "application_sdk/templates/incremental_sql_metadata_extractor.py",
            "IncrementalSqlMetadataExtractor.__init_subclass__",
            "f223d8d91e1e",
        ),
        (
            "application_sdk/templates/sql_metadata_extractor.py",
            "SqlMetadataExtractor.__init_subclass__",
            "5ea5061b66bb",
        ),
        (
            "application_sdk/templates/sql_query_extractor.py",
            "SqlQueryExtractor.__init_subclass__",
            "66e29f584c2d",
        ),
        (
            "application_sdk/testing/e2e/client.py",
            "_warn_vestigial_forbidden_attempts",
            "2a0663689494",
        ),
        ("application_sdk/testing/e2e/config.py", "AppConfig.__init__", "92e16600fb79"),
        ("application_sdk/testing/full_dag/__init__.py", "<module>", "26424e3cb2b7"),
        (
            "application_sdk/testing/full_dag/base.py",
            "BaseFullDAGE2ETest.__init_subclass__",
            "a187261785ae",
        ),
        (
            "application_sdk/testing/full_dag/sql_app.py",
            "SQLAppE2EFullTest.__init_subclass__",
            "953aebc3a22a",
        ),
        ("application_sdk/testing/parity/__main__.py", "<module>", "ca2d22c1ae88"),
        (
            "application_sdk/testing/scale_data_generator/driver.py",
            "<module>",
            "c5e113b010d1",
        ),
        (
            "application_sdk/testing/sdr/base.py",
            "BaseSDRIntegrationTest.__init_subclass__",
            "94ef7310cbc8",
        ),
        ("application_sdk/transformers/__init__.py", "<module>", "89922d11a42b"),
        (
            "application_sdk/transformers/__init__.py",
            "TransformerInterface.__init_subclass__",
            "c5cf13313aad",
        ),
        ("application_sdk/transformers/atlas/__init__.py", "<module>", "cb284d024305"),
        (
            "application_sdk/transformers/atlas/__init__.py",
            "AtlasTransformer.__init__",
            "6906b4eb1aea",
        ),
        ("application_sdk/transformers/query/__init__.py", "<module>", "7578f178a8fc"),
        (
            "application_sdk/transformers/query/__init__.py",
            "QueryBasedTransformer.__init__",
            "fac4698a02db",
        ),
    }
)


def _is_deprecation_category(expr: ast.expr, aliases: frozenset[str]) -> bool:
    """``DeprecationWarning``, ``builtins.DeprecationWarning``, or a name bound to it."""
    if isinstance(expr, ast.Name):
        return expr.id == "DeprecationWarning" or expr.id in aliases
    return isinstance(expr, ast.Attribute) and expr.attr == "DeprecationWarning"


def _category_aliases(tree: ast.Module) -> frozenset[str]:
    """Every name the module binds to ``DeprecationWarning``, in any scope.

    Covers ``category = DeprecationWarning``, a chain of such assignments and
    ``from builtins import DeprecationWarning as X``. File-wide rather than
    per-scope: a name that is a deprecation category anywhere is treated as
    one everywhere, which can only over-report.
    """
    aliases: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            aliases.update(
                alias.asname
                for alias in node.names
                if alias.name == "DeprecationWarning" and alias.asname
            )
    while True:
        found = set(aliases)
        for node in ast.walk(tree):
            if isinstance(node, ast.Assign):
                targets, value = node.targets, node.value
            elif isinstance(node, ast.AnnAssign) and node.value is not None:
                targets, value = [node.target], node.value
            else:
                continue
            if _is_deprecation_category(value, frozenset(found)):
                found.update(t.id for t in targets if isinstance(t, ast.Name))
        if found == aliases:
            return frozenset(aliases)
        aliases = found


def _is_hand_rolled(call: ast.Call, aliases: frozenset[str]) -> bool:
    """``<anything>.warn(msg, <deprecation category>)`` or a bare ``warn(...)``.

    Matches an aliased ``import warnings as _warnings`` too, as conformance's
    own reader does, and a category held in a name (see
    :func:`_category_aliases`).
    """
    func = call.func
    is_warn = (isinstance(func, ast.Attribute) and func.attr == "warn") or (
        isinstance(func, ast.Name) and func.id == "warn"
    )
    if not is_warn:
        return False
    positional = len(call.args) >= 2 and _is_deprecation_category(call.args[1], aliases)
    keyword = any(
        kw.arg == "category" and _is_deprecation_category(kw.value, aliases)
        for kw in call.keywords
    )
    return positional or keyword


def _call_digest(call: ast.Call) -> str:
    """A short fingerprint of the call's source, which pins one call site.

    Keyed by scope alone, a legacy site could be converted and a new one
    added in the same function without the count changing. Any edit to a
    legacy call changes its digest, so the edit either converts it to
    ``warn_deprecated`` or updates the entry in review.
    """
    return hashlib.sha256(ast.unparse(call).encode()).hexdigest()[:12]


class _SiteCollector(ast.NodeVisitor):
    def __init__(self, path: str, aliases: frozenset[str]) -> None:
        self.path = path
        self.aliases = aliases
        self.scope: list[str] = []
        self.sites: Counter[_Site] = Counter()

    def _visit_scope(
        self, node: ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef
    ) -> None:
        self.scope.append(node.name)
        self.generic_visit(node)
        self.scope.pop()

    visit_FunctionDef = _visit_scope
    visit_AsyncFunctionDef = _visit_scope
    visit_ClassDef = _visit_scope

    def visit_Call(self, node: ast.Call) -> None:
        if _is_hand_rolled(node, self.aliases):
            scope = ".".join(self.scope) or "<module>"
            self.sites[(self.path, scope, _call_digest(node))] += 1
        self.generic_visit(node)


def _collect(source: str, path: str) -> Counter[_Site]:
    tree = ast.parse(source, filename=path)
    collector = _SiteCollector(path, _category_aliases(tree))
    collector.visit(tree)
    return collector.sites


def _sdk_sites() -> Counter[_Site]:
    sites: Counter[_Site] = Counter()
    for file in sorted(_SDK_ROOT.rglob("*.py")):
        path = file.relative_to(_REPO_ROOT).as_posix()
        if path not in _EXEMPT:
            sites += _collect(file.read_text(encoding="utf-8"), path)
    return sites


def test_no_new_hand_rolled_deprecation_warning() -> None:
    sites = _sdk_sites()
    new = sorted(
        site for site, count in sites.items() if site not in _LEGACY_SITES or count > 1
    )
    assert not new, (
        "warnings.warn(..., DeprecationWarning) written by hand; emit it with "
        "application_sdk._deprecation.warn_deprecated(name, replacement, "
        "remove_in, note=...) and literal name/replacement/remove_in instead. "
        "An edited legacy call counts as new: convert it. "
        f"{new}"
    )


def test_legacy_sites_list_only_shrinks() -> None:
    stale = sorted(_LEGACY_SITES - _sdk_sites().keys())
    assert not stale, (
        "these listed sites no longer hand-write a DeprecationWarning; remove "
        f"their _LEGACY_SITES entries: {stale}"
    )


def _scopes(sites: Counter[_Site]) -> Counter[tuple[str, str]]:
    return Counter({(path, scope): n for (path, scope, _), n in sites.items()})


def test_collector_flags_each_spelling() -> None:
    source = """
import builtins
import warnings
import warnings as _w
from warnings import warn

def a():
    warnings.warn(message, DeprecationWarning, stacklevel=2)

class B:
    def c(self):
        _w.warn("x", category=DeprecationWarning)

def d():
    category = DeprecationWarning
    alias = category
    _w.warn("x", alias)

def e():
    warnings.warn("x", builtins.DeprecationWarning)

warn("y", DeprecationWarning)
warnings.warn("not a deprecation", UserWarning)
warn_deprecated("n", "r", "4.0.0")
"""
    assert _scopes(_collect(source, "m.py")) == Counter(
        {
            ("m.py", "a"): 1,
            ("m.py", "B.c"): 1,
            ("m.py", "d"): 1,
            ("m.py", "e"): 1,
            ("m.py", "<module>"): 1,
        }
    )


def test_a_swapped_site_in_the_same_scope_is_new() -> None:
    # Converting one legacy call and adding another in the same function must
    # not cancel out, as a per-scope count would.
    before = _collect(
        "import warnings\ndef f():\n    warnings.warn(a, DeprecationWarning)\n", "m.py"
    )
    after = _collect(
        "import warnings\ndef f():\n    warnings.warn(b, DeprecationWarning)\n", "m.py"
    )
    assert _scopes(before) == _scopes(after)
    assert before.keys().isdisjoint(after.keys())
