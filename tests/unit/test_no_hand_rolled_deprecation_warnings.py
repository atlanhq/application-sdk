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
from collections import Counter
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[2]
_SDK_ROOT = _REPO_ROOT / "application_sdk"
_EXEMPT = {"application_sdk/_deprecation.py"}

#: ``(file, enclosing scope) -> count`` of the hand-written sites that predate
#: the rule. Do not add to it: route a new notice through ``warn_deprecated``.
_LEGACY_SITES: dict[tuple[str, str], int] = {
    ("application_sdk/app/base.py", "AppError.__init__"): 1,
    ("application_sdk/app/entrypoint.py", "EntryPointContractError.__init__"): 1,
    ("application_sdk/app/task.py", "TaskContractError.__init__"): 1,
    ("application_sdk/common/error_codes.py", "AtlanError.__init__"): 1,
    ("application_sdk/contracts/base.py", "ContractValidationError.__init__"): 1,
    ("application_sdk/credentials/utils.py", "resolve_credential_file"): 1,
    ("application_sdk/dev/_runner.py", "run_dev_combined"): 2,
    ("application_sdk/discovery.py", "DiscoveryError.__init__"): 1,
    (
        "application_sdk/execution/_temporal/preflight_gate.py",
        "_mode_from_deprecated_enforce",
    ): 1,
    ("application_sdk/handler/_preflight_outcome.py", "warn_if_partial"): 1,
    ("application_sdk/handler/base.py", "HandlerError.__init__"): 1,
    (
        "application_sdk/handler/object_routes.py",
        "register_object_routes.update_workflow_config",
    ): 1,
    ("application_sdk/handler/workflow_routes.py", "_parse_start_request"): 1,
    ("application_sdk/infrastructure/bindings.py", "BindingError.__init__"): 1,
    (
        "application_sdk/infrastructure/credential_vault.py",
        "CredentialVaultError.__init__",
    ): 1,
    ("application_sdk/infrastructure/pubsub.py", "PubSubError.__init__"): 1,
    ("application_sdk/infrastructure/state.py", "StateStoreError.__init__"): 1,
    (
        "application_sdk/observability/observability.py",
        "_warn_retention_params_deprecated",
    ): 1,
    ("application_sdk/storage/formats/__init__.py", "Writer.write"): 1,
    ("application_sdk/storage/formats/__init__.py", "Writer.write_batches"): 1,
    ("application_sdk/storage/formats/json.py", "JsonFileReader.__init__"): 2,
    ("application_sdk/storage/formats/json.py", "JsonFileWriter.__init__"): 2,
    ("application_sdk/storage/formats/parquet.py", "ParquetFileReader.__init__"): 2,
    ("application_sdk/storage/formats/parquet.py", "ParquetFileWriter.__init__"): 2,
    (
        "application_sdk/templates/base_metadata_extractor.py",
        "BaseMetadataExtractor.__init_subclass__",
    ): 1,
    (
        "application_sdk/templates/incremental_sql_metadata_extractor.py",
        "IncrementalSqlMetadataExtractor.__init_subclass__",
    ): 2,
    (
        "application_sdk/templates/sql_metadata_extractor.py",
        "SqlMetadataExtractor.__init_subclass__",
    ): 1,
    (
        "application_sdk/templates/sql_query_extractor.py",
        "SqlQueryExtractor.__init_subclass__",
    ): 1,
    ("application_sdk/testing/e2e/client.py", "_warn_vestigial_forbidden_attempts"): 1,
    ("application_sdk/testing/e2e/config.py", "AppConfig.__init__"): 1,
    ("application_sdk/testing/full_dag/__init__.py", "<module>"): 1,
    (
        "application_sdk/testing/full_dag/base.py",
        "BaseFullDAGE2ETest.__init_subclass__",
    ): 1,
    (
        "application_sdk/testing/full_dag/sql_app.py",
        "SQLAppE2EFullTest.__init_subclass__",
    ): 1,
    ("application_sdk/testing/parity/__main__.py", "<module>"): 1,
    ("application_sdk/testing/scale_data_generator/driver.py", "<module>"): 1,
    (
        "application_sdk/testing/sdr/base.py",
        "BaseSDRIntegrationTest.__init_subclass__",
    ): 1,
    ("application_sdk/transformers/__init__.py", "<module>"): 1,
    (
        "application_sdk/transformers/__init__.py",
        "TransformerInterface.__init_subclass__",
    ): 1,
    ("application_sdk/transformers/atlas/__init__.py", "<module>"): 1,
    ("application_sdk/transformers/atlas/__init__.py", "AtlasTransformer.__init__"): 1,
    ("application_sdk/transformers/query/__init__.py", "<module>"): 1,
    (
        "application_sdk/transformers/query/__init__.py",
        "QueryBasedTransformer.__init__",
    ): 1,
}


def _names_deprecation_warning(expr: ast.expr) -> bool:
    return isinstance(expr, ast.Name) and expr.id == "DeprecationWarning"


def _is_hand_rolled(call: ast.Call) -> bool:
    """``<anything>.warn(msg, DeprecationWarning)`` or a bare ``warn(...)``.

    Matches an aliased ``import warnings as _warnings`` too, as conformance's
    own reader does.
    """
    func = call.func
    is_warn = (isinstance(func, ast.Attribute) and func.attr == "warn") or (
        isinstance(func, ast.Name) and func.id == "warn"
    )
    if not is_warn:
        return False
    positional = len(call.args) >= 2 and _names_deprecation_warning(call.args[1])
    keyword = any(
        kw.arg == "category" and _names_deprecation_warning(kw.value)
        for kw in call.keywords
    )
    return positional or keyword


class _SiteCollector(ast.NodeVisitor):
    def __init__(self, path: str) -> None:
        self.path = path
        self.scope: list[str] = []
        self.sites: Counter[tuple[str, str]] = Counter()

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
        if _is_hand_rolled(node):
            self.sites[(self.path, ".".join(self.scope) or "<module>")] += 1
        self.generic_visit(node)


def _collect(source: str, path: str) -> Counter[tuple[str, str]]:
    collector = _SiteCollector(path)
    collector.visit(ast.parse(source, filename=path))
    return collector.sites


def _sdk_sites() -> Counter[tuple[str, str]]:
    sites: Counter[tuple[str, str]] = Counter()
    for file in sorted(_SDK_ROOT.rglob("*.py")):
        path = file.relative_to(_REPO_ROOT).as_posix()
        if path not in _EXEMPT:
            sites += _collect(file.read_text(encoding="utf-8"), path)
    return sites


def test_no_new_hand_rolled_deprecation_warning() -> None:
    new = {
        site: count - _LEGACY_SITES.get(site, 0)
        for site, count in _sdk_sites().items()
        if count > _LEGACY_SITES.get(site, 0)
    }
    assert not new, (
        "warnings.warn(..., DeprecationWarning) written by hand; emit it with "
        "application_sdk._deprecation.warn_deprecated(name, replacement, "
        "remove_in, note=...) and literal name/replacement/remove_in instead: "
        f"{sorted(new)}"
    )


def test_legacy_sites_list_only_shrinks() -> None:
    sites = _sdk_sites()
    stale = {
        site: count
        for site, count in _LEGACY_SITES.items()
        if sites.get(site, 0) < count
    }
    assert not stale, (
        "these sites no longer hand-write a DeprecationWarning (or have fewer); "
        f"lower or remove their _LEGACY_SITES entries: {sorted(stale)}"
    )


def test_collector_flags_each_spelling() -> None:
    source = """
import warnings
import warnings as _w
from warnings import warn

def a():
    warnings.warn(message, DeprecationWarning, stacklevel=2)

class B:
    def c(self):
        _w.warn("x", category=DeprecationWarning)

warn("y", DeprecationWarning)
warnings.warn("not a deprecation", UserWarning)
warn_deprecated("n", "r", "4.0.0")
"""
    assert _collect(source, "m.py") == Counter(
        {("m.py", "a"): 1, ("m.py", "B.c"): 1, ("m.py", "<module>"): 1}
    )
