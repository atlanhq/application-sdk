"""Meta-tests for the B-series deprecation checks (B001–B008).

These checks fan out across the fleet — a buggy check false-positives across many
apps and triggers spurious remediations.  So each rule is tested to fire *exactly*
when it should and stay silent otherwise: both false positives and false negatives
are guarded.
"""

from __future__ import annotations

import ast
import importlib
import inspect
from pathlib import Path

import pytest

from conformance.suite.checks._ast_common import _parse_directives
from conformance.suite.checks._ast_common._safe_swap import (
    PUBLIC_REEXPORTS,
    source_lines,
)
from conformance.suite.checks._version import parse_version, version_reached
from conformance.suite.checks.deprecation._authoring import scan_authoring
from conformance.suite.checks.deprecation._consumer import (
    PUBLIC_RENAMES,
    scan_consumer,
    unsafe_renames,
)
from conformance.suite.checks.deprecation._extractor import (
    extract_notices,
    extract_sites,
)
from conformance.suite.checks.deprecation._manifest import (
    DeprecatedSymbol,
    Manifest,
    load_manifest,
)
from conformance.suite.checks.deprecation._private_imports import (
    own_import_roots,
    scan_private_imports,
)
from conformance.suite.checks.deprecation._sdk_types import SdkClass
from conformance.suite.rules import get_rule
from conformance.suite.schema.disposition import EnforcementTier, RuleScope
from conformance.suite.schema.extensions import SafeSwap


def _tree_and_directives(src: str) -> tuple[ast.Module, dict]:
    return ast.parse(src), _parse_directives(src)


_BME = "application_sdk.templates.base_metadata_extractor.BaseMetadataExtractor"
_BME_IMPORT = (
    "from application_sdk.templates.base_metadata_extractor import "
    "BaseMetadataExtractor\n"
)

# A small fixture manifest for the consumer (B001) tests.
_MANIFEST = Manifest(
    symbols=(
        DeprecatedSymbol(
            symbol="DiscoveryError",
            kind="class",
            module="application_sdk.discovery",
            marker_via="warn",
            message="DiscoveryError is deprecated; use InvalidInputError — removed in v4.0",
            migration_target=True,
            removal_version="4.0",
        ),
        DeprecatedSymbol(
            symbol="BaseMetadataExtractor",
            kind="class",
            module="application_sdk.templates.base_metadata_extractor",
            marker_via="warn",
            message="Use application_sdk.templates.SqlApp instead. Will be removed in v4.0.0.",
            migration_target=True,
            removal_version="4.0.0",
        ),
        DeprecatedSymbol(
            symbol="upload_to_atlan",
            kind="method",
            module="application_sdk.templates.base_metadata_extractor",
            marker_via="decorator",
            message="upload_to_atlan is deprecated. Migrate to App.upload(...).",
            migration_target=True,
            removal_version=None,
            owner="BaseMetadataExtractor",
        ),
        DeprecatedSymbol(
            symbol="DataframeType.daft",
            kind="enum_member",
            module="application_sdk.common.types",
            marker_via="enum-member",
            message=(
                "DataframeType.daft is deprecated; use DataframeType.pandas "
                "instead — will be removed in v4.0.0."
            ),
            migration_target=True,
            removal_version="4.0.0",
        ),
    ),
    classes={_BME: SdkClass()},
)


def _b001(src: str) -> list:
    tree, directives = _tree_and_directives(src)
    return scan_consumer(tree, "x.py", _MANIFEST, directives)


def _authoring_ids(src: str, version: str | None = "3.18.0") -> list[str]:
    tree, directives = _tree_and_directives(src)
    return [f.rule_id for f in scan_authoring(tree, "x.py", version, directives)]


# ── B001 DeprecatedSdkSymbolUsage (consumer / app scope) ────────────────────────


def test_b001_fires_on_deprecated_import() -> None:
    src = "from application_sdk.discovery import DiscoveryError\n"
    findings = _b001(src)
    assert [f.rule_id for f in findings] == ["B001"]
    assert "DiscoveryError" in findings[0].message
    # The SDK's migration guidance rides along for the remediation loop.
    assert "InvalidInputError" in findings[0].message


def test_b001_silent_on_non_deprecated_import() -> None:
    src = "from application_sdk.errors import AppError\n"
    assert _b001(src) == []


def test_b001_silent_on_same_name_from_other_package() -> None:
    # Name-anchored within application_sdk: a same-named symbol elsewhere is safe.
    src = "from mypkg.discovery import DiscoveryError\n"
    assert _b001(src) == []


def test_b001_fires_on_subclassing_deprecated_base() -> None:
    src = (
        "from application_sdk.templates.base_metadata_extractor import "
        "BaseMetadataExtractor\n\n"
        "class MyExtractor(BaseMetadataExtractor):\n    pass\n"
    )
    # One finding for the import, one for the subclass.
    ids = [f.rule_id for f in _b001(src)]
    assert ids == ["B001", "B001"]


def test_b001_fires_on_deprecated_method_call() -> None:
    src = _BME_IMPORT + (
        "def run(extractor: BaseMetadataExtractor):\n"
        "    return extractor.upload_to_atlan(data)\n"
    )
    findings = _b001(src)
    assert [f.rule_id for f in findings] == ["B001", "B001"]
    assert "upload_to_atlan" in findings[1].message


def test_b001_does_not_match_a_method_call_on_an_untyped_receiver() -> None:
    # FND-6220 reverses the old name-only match: before it, this call was a
    # finding. A receiver whose class cannot be proven is not matched, so a
    # same-named method of any other class is never reported.
    src = "def run(extractor):\n    return extractor.upload_to_atlan(data)\n"
    assert _b001(src) == []


def test_b001_skips_a_method_name_called_on_an_own_module() -> None:
    # FND-4919: an app's own module exposing a function named like a
    # deprecated SDK method. ``events.upload_to_atlan(...)`` runs the
    # module's function; it cannot be the SDK method.
    src = (
        "from app.toolshed import events\n"
        "def run(data):\n    return events.upload_to_atlan(data)\n"
    )
    assert _b001(src) == []


def test_b001_skips_a_method_name_called_on_an_imported_module() -> None:
    src = (
        "import events as ev\nimport pkg.events\n"
        "ev.upload_to_atlan(1)\npkg.upload_to_atlan(2)\n"
    )
    assert _b001(src) == []


def test_b001_resolves_a_relative_import_of_an_own_module() -> None:
    src = "from . import events\nevents.upload_to_atlan(1)\n"
    assert _b001(src) == []


def test_b001_does_not_match_an_object_imported_from_an_app_module() -> None:
    # FND-6220 reverses this: ``logger`` from an app module was matched by
    # name. Its class is not provable from here, so it no longer is.
    src = "from app.utils import logger\nlogger.upload_to_atlan(1)\n"
    assert _b001(src) == []


def test_b001_fires_when_a_module_name_is_rebound_to_a_typed_value() -> None:
    src = _BME_IMPORT + (
        "import events\n"
        "def run(make):\n"
        "    events: BaseMetadataExtractor = make()\n"
        "    return events.upload_to_atlan(1)\n"
    )
    assert [f.rule_id for f in _b001(src)] == ["B001", "B001"]


def test_b001_does_not_match_when_a_name_is_bound_to_two_types() -> None:
    src = _BME_IMPORT + (
        "def run(make, flag):\n"
        "    x: BaseMetadataExtractor = make()\n"
        "    if flag:\n"
        "        x = make()\n"
        "    return x.upload_to_atlan(1)\n"
    )
    assert [f.rule_id for f in _b001(src)] == ["B001"]


def test_b001_does_not_match_an_attribute_receiver_of_a_module() -> None:
    # FND-6220 reverses this: ``mod.extractor`` was matched by name.
    src = "import mod\nmod.extractor.upload_to_atlan(1)\n"
    assert _b001(src) == []


def test_b001_scan_all_exempts_own_module_receiver(tmp_path) -> None:
    """The FND-4919 shape, through scan_all and the committed manifest.

    An app module's ``activity()`` context manager must not be reported as
    the deprecated ``AtlanLoggerAdapter.activity``; the SDK logger's own
    ``activity()`` call in the same file still is, because the manifest
    records that ``get_logger`` returns an ``AtlanLoggerAdapter``.
    """
    from conformance.suite.checks.deprecation import scan_all

    root = _repo(
        tmp_path,
        {
            "pyproject.toml": '[project]\nname = "atlan-example-app"\nversion = "0.1.0"\n',
            "app/toolshed/lookup_events.py": "def activity(labels):\n    pass\n",
            "app/main.py": (
                "from application_sdk.observability.logger_adaptor import get_logger\n"
                "from app.toolshed import lookup_events\n"
                "logger = get_logger(__name__)\n"
                "with lookup_events.activity({}):\n"
                "    logger.activity('x')\n"
            ),
        },
    )
    lines = [
        f.line
        for f in scan_all([root / "app/main.py"], root)
        if f.rule_id == "B001" and "'activity'" in f.message
    ]
    assert lines == [5]


def test_b001_never_matches_a_deprecated_property_as_a_call() -> None:
    # A property is read, not called: ``x.client(...)`` cannot be a use of the
    # deprecated ``BaseE2ETest.client`` property (FND-2711).
    manifest = Manifest(
        symbols=(
            DeprecatedSymbol(
                symbol="client",
                kind="property",
                module="application_sdk.testing.e2e.base",
                marker_via="decorator",
                message="BaseE2ETest.client is deprecated.",
                migration_target=True,
                removal_version=None,
            ),
        ),
    )
    src = "import boto3\n\ns3 = boto3.Session(region_name='x').client('s3')\n"
    tree, directives = _tree_and_directives(src)
    assert scan_consumer(tree, "x.py", manifest, directives) == []


def test_b001_silent_on_boto3_session_client_with_committed_manifest() -> None:
    # The FND-2711 regression against the real manifest: every AWS-backed
    # connector calls ``session.client("s3")`` / ``("sts")``.
    src = (
        "import boto3\n\n"
        "def make(region):\n"
        "    session = boto3.Session(region_name=region)\n"
        "    return session.client('s3'), session.client('sts')\n"
    )
    tree, directives = _tree_and_directives(src)
    assert scan_consumer(tree, "app/clients.py", load_manifest(), directives) == []


def test_b001_fires_on_deprecated_enum_member() -> None:
    src = (
        "from application_sdk.common.types import DataframeType\n"
        "t = DataframeType.daft\n"
    )
    findings = _b001(src)
    assert [f.rule_id for f in findings] == ["B001"]
    assert "DataframeType.daft" in findings[0].message
    assert "DataframeType.pandas" in findings[0].message


def test_b001_enum_member_respects_import_alias() -> None:
    src = (
        "from application_sdk.common.types import DataframeType as DfType\n"
        "t = DfType.daft\n"
    )
    assert [f.rule_id for f in _b001(src)] == ["B001"]


def test_b001_enum_member_matches_through_a_parent_package_reexport() -> None:
    # The manifest records application_sdk.common.types; importing from the
    # re-exporting parent must still match, as it does for classes.
    src = "from application_sdk.common import DataframeType\nt = DataframeType.daft\n"
    assert [f.rule_id for f in _b001(src)] == ["B001"]


def test_b001_enum_member_matches_module_qualified_access() -> None:
    src = "import application_sdk.common.types as types\nt = types.DataframeType.daft\n"
    assert [f.rule_id for f in _b001(src)] == ["B001"]


def test_b001_silent_on_non_deprecated_enum_member() -> None:
    src = (
        "from application_sdk.common.types import DataframeType\n"
        "t = DataframeType.pandas\n"
    )
    assert _b001(src) == []


def test_b001_enum_member_is_module_aware() -> None:
    """An app's own same-named enum must not pick up the SDK's deprecated members.

    The member name alone (``daft``) is meaningless out of context, which is why
    the manifest stores the qualified name and matching goes through the enum
    class's import.
    """
    src = "from app.types import DataframeType\nt = DataframeType.daft\n"
    assert _b001(src) == []


def test_b001_enum_member_suppressed_inline() -> None:
    src = (
        "from application_sdk.common.types import DataframeType\n"
        "t = DataframeType.daft  # conformance: ignore[B001] pinned to old reader\n"
    )
    findings = _b001(src)
    assert len(findings) == 1
    assert findings[0].suppressed is True


def test_b001_suppressed_inline() -> None:
    src = (
        "from application_sdk.discovery import DiscoveryError  "
        "# conformance: ignore[B001] migration scheduled next sprint\n"
    )
    findings = _b001(src)
    assert len(findings) == 1
    assert findings[0].suppressed is True


def test_b001_empty_manifest_is_silent() -> None:
    tree, directives = _tree_and_directives(
        "from application_sdk.discovery import DiscoveryError\n"
    )
    empty = Manifest(symbols=())
    assert scan_consumer(tree, "x.py", empty, directives) == []


def test_b001_module_aware_match_with_fixture() -> None:
    # The deprecated symbol lives in a specific module; importing the *same name*
    # from a sibling module is the recommended replacement and must stay silent.
    manifest = Manifest(
        symbols=(
            DeprecatedSymbol(
                symbol="AppError",
                kind="class",
                module="application_sdk.app.base",
                marker_via="warn",
                message="use application_sdk.errors.AppError — removed in v4.0",
                migration_target=True,
                removal_version="4.0",
            ),
        )
    )

    def ids(src: str) -> list[str]:
        tree, directives = _tree_and_directives(src)
        return [f.rule_id for f in scan_consumer(tree, "x.py", manifest, directives)]

    # Deprecated module (or a submodule of it) → flagged.
    assert ids("from application_sdk.app import AppError\n") == ["B001"]
    # Recommended replacement, same bare name, different module → silent.
    assert ids("from application_sdk.errors import AppError\n") == []


# ── B001 against the REAL committed manifest (collision regression) ─────────────


def test_b001_real_manifest_does_not_flag_recommended_app_error() -> None:
    """Guard the AppError name collision against the *real* manifest, not a fixture.

    ``application_sdk.app.AppError`` is deprecated; its replacement
    ``application_sdk.errors.AppError`` shares the bare name and is the normal
    base every app subclasses.  Name-only matching would fire on essentially
    every consumer — the exact mass-false-positive this rule must avoid.
    """
    manifest = load_manifest()
    src = (
        "from application_sdk.errors import AppError\n\n\n"
        "class MyError(AppError):\n    pass\n"
    )
    tree, directives = _tree_and_directives(src)
    assert scan_consumer(tree, "app/errors.py", manifest, directives) == []


def test_b001_real_manifest_flags_deprecated_discovery_error() -> None:
    """Sanity: the real manifest still fires on a genuinely deprecated import."""
    manifest = load_manifest()
    tree, directives = _tree_and_directives(
        "from application_sdk.discovery import DiscoveryError\n"
    )
    ids = [f.rule_id for f in scan_consumer(tree, "app/x.py", manifest, directives)]
    assert ids == ["B001"]


def test_b001_real_manifest_flags_legacy_transformers() -> None:
    """BLDX-1399: the real manifest fires on the legacy transformer surface.

    Importing / subclassing ``AtlasTransformer`` / ``QueryBasedTransformer`` /
    ``TransformerInterface`` is the YAML/Daft transformer path we are steering
    apps off; B001 must surface it with the asset-mapper migration guidance the
    SDK's deprecation notice carries.
    """
    manifest = load_manifest()
    src = (
        "from application_sdk.transformers.atlas import AtlasTransformer\n"
        "from application_sdk.transformers.query import QueryBasedTransformer\n\n\n"
        "class MyTransformer(AtlasTransformer):\n    pass\n"
    )
    tree, directives = _tree_and_directives(src)
    findings = scan_consumer(tree, "app/connector.py", manifest, directives)
    # two imports + one subclass
    assert [f.rule_id for f in findings] == ["B001", "B001", "B001"]
    # the asset-mapper migration target rides along for the remediation loop
    assert all("asset-mapper" in f.message for f in findings)
    assert all("v4.0" in f.message for f in findings)


def test_b001_real_manifest_flags_transformer_interface_import() -> None:
    """The ABC itself is flagged — an app subclassing it directly is the target."""
    manifest = load_manifest()
    src = "from application_sdk.transformers import TransformerInterface\n"
    tree, directives = _tree_and_directives(src)
    ids = [f.rule_id for f in scan_consumer(tree, "app/x.py", manifest, directives)]
    assert ids == ["B001"]


@pytest.mark.parametrize(
    ("src", "target"),
    [
        (
            "from application_sdk.transformers.common.utils import "
            "get_yaml_query_template_path_mappings\n",
            "application_sdk.common.yaml_templates.yaml_template_paths",
        ),
        (
            "from application_sdk.transformers.common.utils import "
            "flatten_yaml_columns\n",
            "application_sdk.common.yaml_templates.flatten_yaml_columns",
        ),
        (
            "from application_sdk.transformers.common.utils import "
            "build_atlas_qualified_name\n",
            "creator(",
        ),
        (
            "from application_sdk.transformers.common.last_sync import "
            "LastSyncDetails\n",
            "application_sdk.common.last_sync.LastSyncDetails",
        ),
        (
            "from application_sdk.transformers.errors import "
            "TransformerNotImplementedError\n",
            "application_sdk.errors.UnimplementedError",
        ),
    ],
)
def test_b001_real_manifest_flags_transformer_helper_modules(
    src: str, target: str
) -> None:
    """FND-4690: the transformers helper modules reach the fleet through B001.

    ``transformers.common.utils``, ``transformers.common.last_sync`` and
    ``transformers.errors`` were absent from the manifest while 17 apps
    imported them, so the v4.0 removal of ``transformers/`` would have broken
    those apps with no prior finding. Each finding names the replacement.
    """
    tree, directives = _tree_and_directives(src)
    findings = scan_consumer(tree, "app/x.py", load_manifest(), directives)
    assert [f.rule_id for f in findings] == ["B001"]
    assert target in findings[0].message
    assert "v4.0" in findings[0].message


@pytest.mark.parametrize(
    "src",
    [
        "from application_sdk.common.yaml_templates import flatten_yaml_columns\n",
        "from application_sdk.common.yaml_templates import yaml_template_paths\n",
        "from application_sdk.common.last_sync import LastSyncDetails\n",
    ],
)
def test_b001_real_manifest_silent_on_rehomed_transformer_helpers(src: str) -> None:
    """The re-homed names share the deprecated names; module-aware matching
    must leave the migration target itself unflagged."""
    tree, directives = _tree_and_directives(src)
    assert scan_consumer(tree, "app/x.py", load_manifest(), directives) == []


def test_b001_real_manifest_transformer_suppressible() -> None:
    """A justified inline suppression silences the transformer finding (and is
    still emitted to SARIF in its own category by the runner)."""
    manifest = load_manifest()
    src = (
        "from application_sdk.transformers.atlas import AtlasTransformer  "
        "# conformance: ignore[B001] legacy compat shim\n"
    )
    tree, directives = _tree_and_directives(src)
    findings = scan_consumer(tree, "app/x.py", manifest, directives)
    # The finding is still emitted (audit trail) but marked suppressed, so the
    # runner counts it in its own SUPPRESSED category, not as a live WARNING.
    assert len(findings) == 1
    assert findings[0].suppressed is True


def test_b001_real_manifest_flags_sql_app_private_run_helpers() -> None:
    """FND-2143: the two ``SqlApp`` run()-override shims are visible to B001.

    Six connector repos still call ``self._resolve_credential_ref`` /
    ``SqlApp._build_transform_input``, each on its own upgrade timeline. They
    were marked with a bare ``warnings.warn`` inside an ordinary method, which
    the extractor does not read, so nothing entered the manifest and B001 had
    nothing to match. Decorating them with ``@deprecated`` is what puts them
    here — this test is the tripwire on that marker, not on the shims.
    """
    manifest = load_manifest()
    src = (
        "from application_sdk.templates import SqlApp\n"
        "class MyConnector(SqlApp):\n"
        "    async def run(self, input):\n"
        "        ref = self._resolve_credential_ref(input)\n"
        "        return SqlApp._build_transform_input(input, None)\n"
    )
    tree, directives = _tree_and_directives(src)
    findings = scan_consumer(tree, "app/connector.py", manifest, directives)
    assert [f.rule_id for f in findings] == ["B001", "B001"]
    assert any("_resolve_credential_ref" in f.message for f in findings)
    assert any("_build_transform_input" in f.message for f in findings)
    # Each finding carries the public replacement and the removal version, so
    # the remediation loop can propose the concrete edit.
    assert all("v4.0.0" in f.message for f in findings)


def test_b001_real_manifest_flags_sql_app_per_entity_engine_shims() -> None:
    """FND-4686: the per-entity engine's old underscore names are visible to B001.

    Connectors call ``_extract_entity`` / ``_transform_entity`` /
    ``_resolve_output_path`` from their own tasks. ``@deprecated`` on the shims
    puts them in the manifest; this test is the tripwire on that marker.
    """
    manifest = load_manifest()
    src = (
        "from application_sdk.templates import SqlApp\n"
        "class MyConnector(SqlApp):\n"
        "    async def extract_functions(self, input):\n"
        "        path = self._resolve_output_path(input)\n"
        "        return await self._extract_entity(\n"
        "            entity_type='function', sql_template='', input=input\n"
        "        )\n"
        "    async def transform_functions(self, input):\n"
        "        return await self._transform_entity(\n"
        "            entity_type='function', mapper_fn=self.map_table, input=input\n"
        "        )\n"
    )
    tree, directives = _tree_and_directives(src)
    findings = scan_consumer(tree, "app/connector.py", manifest, directives)
    assert [f.rule_id for f in findings] == ["B001", "B001", "B001"]
    for name in ("_resolve_output_path", "_extract_entity", "_transform_entity"):
        assert any(name in f.message for f in findings)
    assert all("v4.0.0" in f.message for f in findings)


# ── B002 MalformedDeprecationNotice (sdk scope) ─────────────────────────────────


def test_b002_fires_when_removal_version_missing() -> None:
    src = (
        "import warnings\n"
        "def old():\n"
        "    warnings.warn('old() is deprecated; use new()', DeprecationWarning)\n"
    )
    assert _authoring_ids(src) == ["B002"]


def test_b002_fires_when_migration_target_missing() -> None:
    src = (
        "import warnings\n"
        "def old():\n"
        "    warnings.warn('old() is deprecated, removed in v9.0', DeprecationWarning)\n"
    )
    assert _authoring_ids(src) == ["B002"]


def test_b002_silent_on_well_formed_notice() -> None:
    src = (
        "import warnings\n"
        "def old():\n"
        "    warnings.warn('old() is deprecated; use new() — removed in v9.0', "
        "DeprecationWarning)\n"
    )
    assert _authoring_ids(src) == []


def test_b002_silent_on_non_deprecation_warning() -> None:
    # A non-DeprecationWarning warn is not a deprecation notice.
    src = "import warnings\ndef f():\n    warnings.warn('something', UserWarning)\n"
    assert _authoring_ids(src) == []


def test_b002_recognises_category_keyword() -> None:
    src = (
        "import warnings\n"
        "def old():\n"
        "    warnings.warn('old is deprecated', category=DeprecationWarning)\n"
    )
    assert _authoring_ids(src) == ["B002"]


def test_b002_suppressed_inline() -> None:
    src = (
        "import warnings\n"
        "def old():\n"
        "    warnings.warn('old() is deprecated; use new()', DeprecationWarning)  "
        "# conformance: ignore[B002] message intentionally terse\n"
    )
    tree, directives = _tree_and_directives(src)
    findings = scan_authoring(tree, "x.py", "3.18.0", directives)
    assert [f.rule_id for f in findings] == ["B002"]
    assert findings[0].suppressed is True


# ── B003 OverdueDeprecationRemoval (sdk scope) ──────────────────────────────────


def test_b003_fires_when_removal_version_reached() -> None:
    src = (
        "import warnings\n"
        "def old():\n"
        "    warnings.warn('old is deprecated; use new — removed in v3.2.0', "
        "DeprecationWarning)\n"
    )
    assert _authoring_ids(src, version="3.18.0") == ["B003"]


def test_b003_silent_when_removal_in_future() -> None:
    src = (
        "import warnings\n"
        "def old():\n"
        "    warnings.warn('old is deprecated; use new — removed in v4.0', "
        "DeprecationWarning)\n"
    )
    assert _authoring_ids(src, version="3.18.0") == []


def test_b003_skipped_when_version_unknown() -> None:
    src = (
        "import warnings\n"
        "def old():\n"
        "    warnings.warn('old is deprecated; use new — removed in v3.2.0', "
        "DeprecationWarning)\n"
    )
    # No version -> overdue-ness undecidable, B003 silent (B002 also silent: well-formed).
    assert _authoring_ids(src, version=None) == []


def test_b003_fires_on_parameter_deprecation() -> None:
    # The canonical case: a deprecated *parameter* whose removal version has passed.
    src = (
        "import warnings\n"
        "def serve(state_store=None):\n"
        "    if state_store:\n"
        "        warnings.warn('state_store is deprecated; use vault. "
        "Will be removed in v3.2.0.', DeprecationWarning)\n"
    )
    assert _authoring_ids(src, version="3.18.0") == ["B003"]


# ── B004 UnmarkedDeprecationClaim (sdk scope) ───────────────────────────────────


def test_b004_fires_on_unmarked_class_claim() -> None:
    src = (
        "class Old:\n"
        '    """Deprecated: use New instead — removed in v4.0."""\n'
        "    pass\n"
    )
    assert _authoring_ids(src) == ["B004"]


def test_b004_silent_when_decorator_present() -> None:
    src = (
        "from typing_extensions import deprecated\n\n"
        "@deprecated('use New instead — removed in v4.0')\n"
        "class Old:\n"
        '    """Deprecated: use New instead."""\n'
        "    pass\n"
    )
    # Decorator notice is well-formed, so no B002/B003 either.
    assert _authoring_ids(src) == []


def test_b004_silent_when_body_emits_warning() -> None:
    # Claims deprecation AND enforces it via a body warn -> not "unmarked".
    src = (
        "import warnings\n"
        "def old():\n"
        '    """Deprecated: use new() — removed in v4.0."""\n'
        "    warnings.warn('old() is deprecated; use new() — removed in v4.0', "
        "DeprecationWarning)\n"
    )
    assert _authoring_ids(src) == []


def test_b004_silent_without_docstring_claim() -> None:
    src = 'class Fine:\n    """A perfectly current class."""\n    pass\n'
    assert _authoring_ids(src) == []


def test_b004_silent_on_prose_starting_with_deprecated_word() -> None:
    # Free-form prose whose line merely starts with "Deprecated" (no colon) is
    # not a claim — the regex requires the SDK's "Deprecated:" convention.
    src = (
        "class Registry:\n"
        '    """Filters APIs by status.\n\n'
        "    Deprecated APIs are filtered out of the public listing here.\n"
        '    """\n'
        "    pass\n"
    )
    assert _authoring_ids(src) == []


def test_b004_silent_on_field_named_deprecated() -> None:
    # The `deprecated: bool` field trap must not be read as a claim.
    src = (
        "from dataclasses import dataclass\n\n"
        "@dataclass\n"
        "class Config:\n"
        '    """Live config."""\n'
        "    deprecated: bool = False\n"
    )
    assert _authoring_ids(src) == []


def test_b004_suppressed_inline() -> None:
    src = (
        "# conformance: ignore[B004] doc-only legacy note, intentional\n"
        "class Old:\n"
        '    """Deprecated: use New instead."""\n'
        "    pass\n"
    )
    tree, directives = _tree_and_directives(src)
    findings = scan_authoring(tree, "x.py", "3.18.0", directives)
    assert [f.rule_id for f in findings] == ["B004"]
    assert findings[0].suppressed is True


# ── Extractor + version helpers ─────────────────────────────────────────────────


def test_extractor_finds_decorated_method() -> None:
    src = (
        "from typing_extensions import deprecated\n\n"
        "class A:\n"
        "    @deprecated('gone soon')\n"
        "    def m(self):\n"
        "        pass\n"
    )
    sites = extract_sites(ast.parse(src))
    method = next(s for s in sites if s.symbol == "m")
    assert method.kind == "method"
    assert method.marker_via == "decorator"


def test_extractor_records_deprecated_property_as_property() -> None:
    src = (
        "import functools\n"
        "from typing_extensions import deprecated\n\n"
        "class A:\n"
        "    @property\n"
        "    @deprecated('gone soon')\n"
        "    def client(self):\n"
        "        pass\n\n"
        "    @functools.cached_property\n"
        "    @deprecated('gone soon')\n"
        "    def session(self):\n"
        "        pass\n"
    )
    kinds = {s.symbol: s.kind for s in extract_sites(ast.parse(src))}
    assert kinds == {"client": "property", "session": "property"}


def test_extractor_finds_qualified_decorator() -> None:
    # Qualified form (@te.deprecated / @warnings.deprecated) must be recognised,
    # not just the bare-name @deprecated.
    src = (
        "import typing_extensions as te\n\n"
        "@te.deprecated('gone soon — removed in v9.0')\n"
        "def old():\n"
        "    pass\n"
    )
    sites = extract_sites(ast.parse(src))
    assert any(s.symbol == "old" and s.marker_via == "decorator" for s in sites)


def test_removal_version_takes_last_match() -> None:
    from conformance.suite.checks.deprecation._extractor import removal_version

    msg = "removed in v2.0 from internals; will be removed in v4.0 for callers"
    assert removal_version(msg) == "4.0"


def test_extractor_attributes_init_subclass_warn_to_class() -> None:
    src = (
        "import warnings\n"
        "class Base:\n"
        "    def __init_subclass__(cls, **kw):\n"
        "        warnings.warn('Base is deprecated; use New — removed in v4.0', "
        "DeprecationWarning)\n"
    )
    sites = extract_sites(ast.parse(src))
    assert any(s.symbol == "Base" and s.marker_via == "warn" for s in sites)


def test_extract_notices_walks_method_bodies() -> None:
    src = (
        "import warnings\n"
        "class A:\n"
        "    def m(self):\n"
        "        warnings.warn('p is deprecated', DeprecationWarning)\n"
    )
    notices = extract_notices(ast.parse(src))
    assert len(notices) == 1


# ── __deprecated_members__ (the enum-member convention) ────────────────────────


_ENUM_SRC = (
    "from enum import Enum\n\n"
    "class Codec(Enum):\n"
    "    __deprecated_members__ = {\n"
    '        "legacy": "Codec.legacy is deprecated; use Codec.modern — will be '
    'removed in v5.0.0.",\n'
    "    }\n\n"
    '    modern = "modern"\n'
    '    legacy = "legacy"\n'
)


def test_extractor_finds_deprecated_enum_member() -> None:
    site = next(
        s for s in extract_sites(ast.parse(_ENUM_SRC)) if s.kind == "enum_member"
    )
    assert site.symbol == "Codec.legacy"
    assert site.marker_via == "enum-member"
    assert site.removal_version_raw == "5.0.0"
    assert site.has_migration_target is True


def test_deprecated_members_mapping_is_not_itself_a_symbol() -> None:
    # The dunder is class metadata, not a member: EnumMeta skips it and so must
    # the extractor, or the manifest would carry a phantom symbol.
    symbols = {s.symbol for s in extract_sites(ast.parse(_ENUM_SRC))}
    assert "__deprecated_members__" not in symbols
    assert "Codec.modern" not in symbols


def test_enum_member_notice_is_subject_to_authoring_hygiene() -> None:
    # The convention buys B002/B003 for free: an entry that names no removal
    # version is malformed the same way a @deprecated message would be.
    src = (
        "from enum import Enum\n\n"
        "class Codec(Enum):\n"
        '    __deprecated_members__ = {"legacy": "Codec.legacy is deprecated."}\n\n'
        '    legacy = "legacy"\n'
    )
    assert "B002" in _authoring_ids(src)


def test_enum_member_notice_removal_can_fall_overdue() -> None:
    src = (
        "from enum import Enum\n\n"
        "class Codec(Enum):\n"
        "    __deprecated_members__ = {\n"
        '        "legacy": "Codec.legacy is deprecated; use Codec.modern — will '
        'be removed in v2.0.",\n'
        "    }\n\n"
        '    legacy = "legacy"\n'
    )
    assert "B003" in _authoring_ids(src, version="3.18.0")


def test_extractor_ignores_non_literal_deprecated_members_entries() -> None:
    # A computed key names no member we could report and a computed message has
    # no notice text to grade, so neither is recorded.
    src = (
        "from enum import Enum\n\n"
        "KEY = 'legacy'\n"
        "class Codec(Enum):\n"
        "    __deprecated_members__ = {KEY: 'gone', 'other': SOME_CONST}\n\n"
        '    legacy = "legacy"\n'
    )
    assert [s for s in extract_sites(ast.parse(src)) if s.kind == "enum_member"] == []


def test_sdk_manifest_carries_the_dataframe_type_member() -> None:
    # End-to-end: the committed manifest is what B001 reads fleet-wide, so the
    # convention is only real if the generated artifact carries the entry.
    from conformance.suite.checks.deprecation._manifest import load_manifest

    record = next(
        s for s in load_manifest().symbols if s.symbol == "DataframeType.daft"
    )
    assert record.kind == "enum_member"
    assert record.module == "application_sdk.common.types"
    assert record.removal_version == "4.0.0"


def test_load_manifest_warns_on_malformed_json(tmp_path, capsys) -> None:
    # A corrupted committed manifest must degrade to empty *and* surface a
    # stderr warning, so a packaging bug isn't silently invisible fleet-wide.
    bad = tmp_path / "deprecated_symbols.json"
    bad.write_text("{ this is not json", encoding="utf-8")
    manifest = load_manifest(bad)
    assert manifest.symbols == ()
    assert "malformed" in capsys.readouterr().err.lower()


def test_load_manifest_silent_when_absent(tmp_path, capsys) -> None:
    # An absent manifest is graceful (older wheel) — empty, no warning noise.
    manifest = load_manifest(tmp_path / "nope.json")
    assert manifest.symbols == ()
    assert capsys.readouterr().err == ""


def test_parse_version_and_reached() -> None:
    assert parse_version("v3.2.0") == (3, 2, 0)
    assert parse_version("4.0") == (4, 0)
    assert parse_version("not a version") is None
    assert version_reached((3, 2, 0), (3, 18, 0)) is True
    assert version_reached((4, 0), (3, 18, 0)) is False
    assert version_reached((3, 2), (3, 2, 0)) is True


# ── B007 DaftOnlyDataframeApiUsage (consumer / app scope) ───────────────────────

from conformance.suite.checks.deprecation._daft_runtime import (  # noqa: E402
    scan_daft_runtime,
)

_SDK_IMPORT = "from application_sdk.io import ParquetFileReader\n"


def _b007(src: str) -> list:
    tree, directives = _tree_and_directives(src)
    return scan_daft_runtime(tree, "x.py", directives)


def test_b007_fires_on_count_rows() -> None:
    src = _SDK_IMPORT + "n = dataframe.count_rows()\n"
    findings = _b007(src)
    assert [f.rule_id for f in findings] == ["B007"]
    assert "count_rows" in findings[0].message
    assert "len(frame)" in findings[0].message


def test_b007_fires_on_to_pylist_on_reader_frame() -> None:
    src = _SDK_IMPORT + "records = dataframe.to_pylist()\n"
    findings = _b007(src)
    assert [f.rule_id for f in findings] == ["B007"]
    assert 'to_dict("records")' in findings[0].message


def test_b007_exempts_to_pylist_on_pyarrow_table() -> None:
    # pyarrow.Table.to_pylist() is a real API — the SDK itself uses it.
    src = (
        _SDK_IMPORT
        + "import pyarrow as pa\n"
        + "table = pa.Table.from_pandas(df)\n"
        + "rows = table.to_pylist()\n"
        + "direct = db.execute(sql).to_arrow_table().to_pylist()\n"
    )
    assert _b007(src) == []


def test_b007_fires_on_names_attribute() -> None:
    src = _SDK_IMPORT + "cols = dataframe.names\n"
    findings = _b007(src)
    assert [f.rule_id for f in findings] == ["B007"]
    assert "frame.columns" in findings[0].message


def test_b007_exempts_attribute_chain_names() -> None:
    # pyarrow's schema.names and pandas' index.names are legitimate chains;
    # self.names is the app's own attribute.
    src = (
        _SDK_IMPORT
        + "a = dataframe.schema.names\n"
        + "b = frame.index.names\n"
        + "c = self.names\n"
    )
    assert _b007(src) == []


def test_b007_no_longer_owns_dataframetype_daft() -> None:
    """The enum member moved to the generated manifest, so B007 must stay silent.

    Leaving the hand-coded copy in place would double-report the one line
    alongside B001 and reopen the drift the manifest's byte-gate prevents.
    """
    src = (
        "from application_sdk.common.types import DataframeType\n"
        "t = DataframeType.daft\n"
    )
    assert _b007(src) == []


def test_b007_silent_without_sdk_import() -> None:
    # A standalone daft script is not consuming SDK reader frames.
    src = "import daft\nn = df.count_rows()\ncols = df.names\n"
    assert _b007(src) == []


def test_b007_silent_on_unrelated_daft_attribute() -> None:
    # .daft on a non-DataframeType receiver was never the enum alias, and is
    # not one now that B001 owns the member.
    src = _SDK_IMPORT + "x = config.daft\n"
    assert _b007(src) == []


def test_b007_suppressed_inline() -> None:
    src = (
        _SDK_IMPORT
        + "# conformance: ignore[B007] receiver is a daft frame from a local path\n"
        + "n = frame.count_rows()\n"
    )
    findings = _b007(src)
    assert len(findings) == 1
    assert findings[0].suppressed


# ── Regression: the pyarrow exemption must not cross function scopes ─────────


def test_b007_pyarrow_exemption_is_scoped_per_function() -> None:
    """A pyarrow-bound `df` in one function must not exempt a real SDK reader
    frame of the same name in another.

    Collected module-wide, the guard erased the very findings it exists to
    protect: `df`, `table`, `data`, `result` are exactly the names that recur
    across functions in real connector modules.
    """
    src = (
        _SDK_IMPORT
        + "import pyarrow as pa\n"
        + "\n"
        + "def unrelated():\n"
        + "    df = pa.table({})\n"
        + "    return df.to_pylist()\n"
        + "\n"
        + "def process_reader_output(frame):\n"
        + "    df = frame\n"
        + "    return df.to_pylist()\n"
    )
    findings = _b007(src)
    assert [f.rule_id for f in findings] == ["B007"]
    assert findings[0].line == 10


def test_b007_pyarrow_exemption_still_applies_within_its_own_scope() -> None:
    src = (
        _SDK_IMPORT
        + "import pyarrow as pa\n"
        + "\n"
        + "def helper():\n"
        + "    df = pa.table({})\n"
        + "    return df.to_pylist()\n"
    )
    assert _b007(src) == []


def test_b007_pyarrow_exemption_reaches_a_closure() -> None:
    """A nested function can legitimately see an enclosing binding."""
    src = (
        _SDK_IMPORT
        + "import pyarrow as pa\n"
        + "\n"
        + "def outer():\n"
        + "    table = pa.table({})\n"
        + "\n"
        + "    def inner():\n"
        + "        return table.to_pylist()\n"
        + "\n"
        + "    return inner\n"
    )
    assert _b007(src) == []


def test_b007_rule_metadata() -> None:
    """WARN is what keeps a new rule off the dogfooded gate — assert it per rule."""
    rule = get_rule("B007")
    assert rule.name == "DaftOnlyDataframeApiUsage"
    assert rule.tier == EnforcementTier.WARN
    assert rule.scope == RuleScope.APP
    assert rule.rationale.strip()


def test_b007_class_body_binding_does_not_leak_into_methods() -> None:
    """Real Python scoping never lets a method see a class-body name.

    Folding class bodies into the module scope let one `df = pa.table({})` in a
    class body exempt every same-named receiver in every method of the file.
    """
    src = (
        _SDK_IMPORT
        + "import pyarrow as pa\n"
        + "\n"
        + "class Foo:\n"
        + "    df = pa.table({})\n"
        + "\n"
        + "    def method(self, frame):\n"
        + "        df = frame\n"
        + "        return df.to_pylist()\n"
    )
    assert [f.rule_id for f in _b007(src)] == ["B007"]


def test_b007_rebinding_a_pyarrow_name_voids_the_exemption() -> None:
    """The last binding before the use decides, not "bound anywhere in scope"."""
    src = (
        _SDK_IMPORT
        + "import pyarrow as pa\n"
        + "\n"
        + "def f(frame):\n"
        + "    df = pa.table({})\n"
        + "    df = frame\n"
        + "    return df.to_pylist()\n"
    )
    assert [f.rule_id for f in _b007(src)] == ["B007"]


def test_b007_exemption_holds_before_a_later_rebind() -> None:
    """Order-awareness must not break the ordinary in-scope exemption."""
    src = (
        _SDK_IMPORT
        + "import pyarrow as pa\n"
        + "\n"
        + "def f(frame):\n"
        + "    df = pa.table({})\n"
        + "    rows = df.to_pylist()\n"
        + "    df = frame\n"
        + "    return rows\n"
    )
    assert _b007(src) == []


def test_b007_closure_defined_before_its_binding_is_exempt() -> None:
    """A closure body runs at call time, not where it is written.

    Applying the line filter when walking OUT to an enclosing scope flagged
    correct code.
    """
    src = (
        _SDK_IMPORT
        + "import pyarrow as pa\n"
        + "\n"
        + "def outer():\n"
        + "    def inner():\n"
        + "        return table.to_pylist()\n"
        + "    table = pa.table({})\n"
        + "    return inner()\n"
    )
    assert _b007(src) == []


def test_b007_tracks_every_rebinding_form() -> None:
    """A stale pyarrow exemption must not survive a non-`Assign` rebinding.

    Tracking only `ast.Assign` reopened the round-2 false-negative class through
    walrus, loop and context-manager targets.
    """
    prelude = _SDK_IMPORT + "import pyarrow as pa\n\n"
    for label, body in (
        ("walrus", "    if (df := frame):\n        pass\n"),
        ("for", "    for df in pages:\n        pass\n"),
        ("with", "    with frame as df:\n        pass\n"),
    ):
        src = (
            prelude
            + "def f(frame, pages):\n"
            + "    df = pa.table({})\n"
            + body
            + "    return df.to_pylist()\n"
        )
        assert [f.rule_id for f in _b007(src)] == ["B007"], label


def test_b007_comprehension_over_pyarrow_tables_is_exempt() -> None:
    """`to_pylist()` on a real pyarrow Table is the non-deprecated API.

    Untracked binding forms defaulted to "not pyarrow-bound", which over-reported
    a genuinely-pyarrow comprehension target.
    """
    src = (
        _SDK_IMPORT
        + "import pyarrow as pa\n"
        + "\n"
        + "def f():\n"
        + "    tables = [pa.table({}) for _ in range(3)]\n"
        + "    return [t.to_pylist() for t in tables]\n"
    )
    assert _b007(src) == []


def test_b007_comprehension_over_reader_frames_still_fires() -> None:
    """The exemption must not swallow the ordinary case."""
    src = (
        _SDK_IMPORT
        + "def f(frames):\n"
        + "    return [t.to_pylist() for t in frames]\n"
    )
    assert [f.rule_id for f in _b007(src)] == ["B007"]


def test_b007_pyarrow_iterable_in_a_sibling_scope_does_not_exempt() -> None:
    """A pyarrow ``tables`` binding in one function exempts nothing in another.

    The iterable-name lookup scanned every scope's bindings, so
    ``tables = [pa.table({}) ...]`` in ``g`` cleared
    ``[t.to_pylist() for t in tables]`` in ``f`` — where ``tables`` is an SDK
    reader frame and the call is a real B007 violation. Bindings are collected
    per scope precisely so generic names cannot leak exemptions across
    functions; the lookup now walks only the comprehension's own scope chain.
    """
    src = (
        _SDK_IMPORT
        + "import pyarrow as pa\n"
        + "\n"
        + "def g():\n"
        + "    tables = [pa.table({}) for _ in range(3)]\n"
        + "    return tables\n"
        + "\n"
        + "def f(tables):\n"
        + "    return [t.to_pylist() for t in tables]\n"
    )
    assert [f.rule_id for f in _b007(src)] == ["B007"]


def test_b007_parameter_shadowing_a_module_pyarrow_binding_does_not_exempt() -> None:
    """A same-named function parameter kills an enclosing pyarrow exemption.

    ``_pyarrow_bindings_by_scope`` collected assignments only, so walking
    outward from ``f``'s body found the module-level
    ``tables = [pa.table({}) ...]`` and cleared
    ``[t.to_pylist() for t in tables]`` — even though the parameter ``tables``
    shadows the global at runtime and holds whatever the caller passed (an SDK
    reader frame, say). Parameters are now recorded as unknown/non-pyarrow
    bindings in the function's scope, so the shadowing name voids the
    exemption before the walk ever reaches the module binding.
    """
    src = (
        _SDK_IMPORT
        + "import pyarrow as pa\n"
        + "\n"
        + "tables = [pa.table({}) for _ in range(3)]\n"
        + "\n"
        + "def f(tables):\n"
        + "    return [t.to_pylist() for t in tables]\n"
    )
    assert [f.rule_id for f in _b007(src)] == ["B007"]


def test_b007_lambda_parameter_shadowing_a_module_pyarrow_binding_does_not_exempt() -> (
    None
):
    """A same-named lambda parameter kills an enclosing pyarrow exemption.

    ``ast.Lambda`` was absent from both ``_FUNCTION_SCOPES`` and
    ``_SCOPE_NODES``, so a lambda parameter created no binding and the outward
    walk reached the module-level ``tables = [pa.table({}) ...]`` — clearing
    ``[t.to_pylist() for t in tables]`` even though the lambda's ``tables``
    shadows the global exactly as a ``def`` parameter does. Lambdas now open a
    scope and record their parameters as unknown/non-pyarrow.
    """
    src = (
        _SDK_IMPORT
        + "import pyarrow as pa\n"
        + "\n"
        + "tables = [pa.table({}) for _ in range(3)]\n"
        + "\n"
        + "f = lambda tables: [t.to_pylist() for t in tables]\n"
    )
    assert [f.rule_id for f in _b007(src)] == ["B007"]


def test_b007_rebinding_a_parameter_to_pyarrow_restores_the_exemption() -> None:
    """A parameter rebound to pyarrow inside the body is exempt from that line.

    Parameters are recorded as unknown/non-pyarrow at the ``def`` line, which
    sorts before every use — so a later ``tables = [pa.table({}) ...]`` inside
    the body wins the own-scope last-binding-before-the-use rule, and the
    shadow-then-rebind sequence ends pyarrow, exactly as the runtime does.
    """
    src = (
        _SDK_IMPORT
        + "import pyarrow as pa\n"
        + "\n"
        + "def f(tables):\n"
        + "    tables = [pa.table({}) for _ in range(3)]\n"
        + "    return [t.to_pylist() for t in tables]\n"
    )
    assert _b007(src) == []


def test_b007_pyarrow_iterable_in_an_enclosing_scope_still_exempts() -> None:
    """The enclosing chain is still honoured — only sibling scopes are cut off."""
    src = (
        _SDK_IMPORT
        + "import pyarrow as pa\n"
        + "\n"
        + "def outer():\n"
        + "    tables = [pa.table({}) for _ in range(3)]\n"
        + "\n"
        + "    def inner():\n"
        + "        return [t.to_pylist() for t in tables]\n"
        + "\n"
        + "    return inner\n"
    )
    assert _b007(src) == []


def test_b007_loop_over_a_pyarrow_iterable_is_exempt() -> None:
    """`for t in [pa.table({})]` binds a real Table — same shape as a comprehension.

    Hardcoding the loop branch to "never a producer call" contradicted the
    comprehension branch ten lines below, which inspects the iterable and is
    right. One helper now serves both.
    """
    src = (
        _SDK_IMPORT
        + "import pyarrow as pa\n"
        + "\n"
        + "def f():\n"
        + "    for t in [pa.table({})]:\n"
        + "        return t.to_pylist()\n"
    )
    assert _b007(src) == []


def test_b007_loop_over_reader_frames_still_fires() -> None:
    src = (
        _SDK_IMPORT
        + "def f(pages):\n"
        + "    for t in pages:\n"
        + "        return t.to_pylist()\n"
    )
    assert [f.rule_id for f in _b007(src)] == ["B007"]


def test_b007_chained_assignment_kills_a_stale_exemption() -> None:
    """`a = df = frame` — the `len(targets) == 1` guard dropped the rebinding."""
    src = (
        _SDK_IMPORT
        + "import pyarrow as pa\n"
        + "\n"
        + "def f(frame):\n"
        + "    df = pa.table({})\n"
        + "    a = df = frame\n"
        + "    return df.to_pylist()\n"
    )
    assert [f.rule_id for f in _b007(src)] == ["B007"]


def test_b007_tuple_unpacking_kills_a_stale_exemption() -> None:
    """`df, other = frame, 1` — `target.id` silently dropped unpacking targets."""
    src = (
        _SDK_IMPORT
        + "import pyarrow as pa\n"
        + "\n"
        + "def f(frame):\n"
        + "    df = pa.table({})\n"
        + "    df, other = frame, 1\n"
        + "    return df.to_pylist()\n"
    )
    assert [f.rule_id for f in _b007(src)] == ["B007"]


def test_b007_augmented_assignment_kills_a_stale_exemption() -> None:
    """`df += frame` rebinds `df` to an unknown value — the exemption must die.

    `ast.AugAssign` was the one binding form the walk never recorded, so a
    pyarrow-bound `df` kept its exemption past the `+=` and the genuine SDK
    reader frame on the next line went unreported.
    """
    src = (
        _SDK_IMPORT
        + "import pyarrow as pa\n"
        + "\n"
        + "def f(frame):\n"
        + "    df = pa.table({})\n"
        + "    df += frame\n"
        + "    return df.to_pylist()\n"
    )
    assert [f.rule_id for f in _b007(src)] == ["B007"]


def test_b007_tuple_unpacking_pairs_element_wise() -> None:
    """`df, other = pa.table({}), 1` binds a genuine Table to `df`."""
    src = (
        _SDK_IMPORT
        + "import pyarrow as pa\n"
        + "\n"
        + "def f():\n"
        + "    df, other = pa.table({}), 1\n"
        + "    return df.to_pylist()\n"
    )
    assert _b007(src) == []


# ── _DEPRECATED_CONSTANTS (the PEP 562 module-constant convention) ─────────────
#
# FND-2388. A module constant can carry neither @deprecated nor
# __deprecated_members__, so a module __getattr__ is the only vehicle left. Until
# this marker existed the six constants application-sdk#3843 restored that way
# were invisible to the manifest, and B001 could not nudge one app off them.


_CONST_SRC = (
    "import warnings\n\n"
    "_DEPRECATED_CONSTANTS = {\n"
    '    "GATE_RETRY": ("gate_retry_policy(GATE_ATTEMPTS_DEFAULT)", '
    '"the policy built from an app\'s declared attempts"),\n'
    "}\n\n"
    "def __getattr__(name):\n"
    "    replacement, note = _DEPRECATED_CONSTANTS[name]\n"
    "    warnings.warn(\n"
    '        f"{name} is deprecated; use {replacement} instead — {note}. "\n'
    '        "Will be removed in v3.40.0.",\n'
    "        DeprecationWarning,\n"
    "        stacklevel=2,\n"
    "    )\n"
    "    return None\n"
)


def test_extractor_finds_a_pep562_constant_alias() -> None:
    site = next(s for s in extract_sites(ast.parse(_CONST_SRC)) if s.kind == "constant")
    assert site.symbol == "GATE_RETRY"
    assert site.marker_via == "module-getattr"


def test_pep562_constant_notice_is_glued_from_both_halves() -> None:
    """Neither half carries a complete notice, so B002/B003 need both.

    The per-name replacement lives in the mapping; the removal version lives in
    the ``__getattr__`` f-string. Graded separately, every entry would read as a
    notice naming no removal version — a B002 finding on correct code.
    """
    site = next(s for s in extract_sites(ast.parse(_CONST_SRC)) if s.kind == "constant")
    assert site.has_migration_target is True
    assert site.removal_version_raw == "3.40.0"


def test_pep562_constant_accepts_a_plain_notice_string() -> None:
    """The preferred shape — it reads well in a B001 finding."""
    src = (
        "import warnings\n\n"
        "_DEPRECATED_CONSTANTS = {\n"
        '    "OLD": "OLD is deprecated; use NEW — will be removed in v4.0.0.",\n'
        "}\n\n"
        "def __getattr__(name):\n"
        "    warnings.warn(_DEPRECATED_CONSTANTS[name], DeprecationWarning)\n"
        "    return None\n"
    )
    site = next(s for s in extract_sites(ast.parse(src)) if s.kind == "constant")
    assert site.symbol == "OLD"
    assert site.removal_version_raw == "4.0.0"


def test_alias_mapping_without_a_shim_records_nothing() -> None:
    """The mapping alone serves no name.

    Recording its keys would tell every app the name is still importable when
    accessing it raises ``AttributeError`` — worse than no signal at all.
    """
    src = '_DEPRECATED_CONSTANTS = {"OLD": "use NEW — removed in v4.0.0"}\n'
    assert [s for s in extract_sites(ast.parse(src)) if s.kind == "constant"] == []


def test_lazy_import_getattr_is_not_a_deprecation() -> None:
    """Several SDK packages use ``__getattr__`` for lazy imports. Not a marker."""
    src = (
        "def __getattr__(name):\n"
        "    import importlib\n"
        "    return getattr(importlib.import_module('.impl', __name__), name)\n"
    )
    assert [s for s in extract_sites(ast.parse(src)) if s.kind == "constant"] == []


def test_alias_mapping_is_not_itself_a_symbol() -> None:
    symbols = {s.symbol for s in extract_sites(ast.parse(_CONST_SRC))}
    assert "_DEPRECATED_CONSTANTS" not in symbols


_CONST_MANIFEST = Manifest(
    symbols=(
        DeprecatedSymbol(
            symbol="CLASSIFICATION_VERDICT",
            kind="constant",
            module="application_sdk.execution._temporal.preflight_gate",
            marker_via="module-getattr",
            message="use PreflightClassification.VERDICT — removed in v3.40.0",
            migration_target=True,
            removal_version="3.40.0",
        ),
    )
)


def test_b001_fires_on_importing_a_deprecated_constant() -> None:
    """The manifest recording it is worth nothing if B001 ignores the kind."""
    src = (
        "from application_sdk.execution._temporal.preflight_gate import (\n"
        "    CLASSIFICATION_VERDICT,\n"
        ")\n"
    )
    tree, directives = _tree_and_directives(src)
    findings = scan_consumer(tree, "app/x.py", _CONST_MANIFEST, directives)
    assert [f.rule_id for f in findings] == ["B001"]


def test_b001_constant_match_is_module_aware() -> None:
    """An app's own same-named constant must never be flagged."""
    tree, directives = _tree_and_directives(
        "from application_sdk.constants import CLASSIFICATION_VERDICT\n"
    )
    assert scan_consumer(tree, "app/x.py", _CONST_MANIFEST, directives) == []


# ── B008 PrivateSdkModuleImport ───────────────────────────────────────────────
#
# FND-2388. Python enforces nothing about a leading underscore, so the SDK's
# private boundary held only as long as nobody crossed it. Fifteen repos crossed
# it and stopped collecting tests when 3.36.0 reshaped
# application_sdk/execution/_temporal/preflight_gate.py.


#: Top-level import roots a connector app owns, as `own_import_roots` derives
#: them from the repo (openapi and hello-world both have app/ and tests/).
_OWN = frozenset({"app", "tests", "local", "scripts"})


def _b008(src: str, own: frozenset[str] = _OWN) -> list:
    tree, directives = _tree_and_directives(src)
    return scan_private_imports(
        tree, "tests/test_x.py", directives, own, lines=source_lines(src)
    )


def test_b008_fires_on_the_fnd_2388_import() -> None:
    """The literal line nine repos carried."""
    src = (
        "from application_sdk.execution._temporal.preflight_gate import (\n"
        "    _GATE_BROKEN_CATEGORIES,\n"
        ")\n"
    )
    assert [f.rule_id for f in _b008(src)] == ["B008"]


def test_b008_fires_on_a_plain_import_of_a_private_module() -> None:
    src = "import application_sdk.execution._temporal.worker\n"
    assert [f.rule_id for f in _b008(src)] == ["B008"]


def test_b008_fires_on_importing_a_submodule_out_of_a_private_package() -> None:
    src = "from application_sdk.execution._temporal import preflight_gate\n"
    assert [f.rule_id for f in _b008(src)] == ["B008"]


def test_b008_fires_on_a_private_name_from_a_public_module() -> None:
    """The module is public; the name is not."""
    src = "from application_sdk.app.base import _resolve_gate_enforcement\n"
    assert [f.rule_id for f in _b008(src)] == ["B008"]


def test_b008_silent_on_public_sdk_imports() -> None:
    src = (
        "from application_sdk.app import App\n"
        "from application_sdk.errors import AuthError\n"
        "import application_sdk.constants\n"
    )
    assert _b008(src) == []


def test_b008_silent_on_a_dunder() -> None:
    """``__init__`` is plumbing, not a private subpackage."""
    assert _b008("from application_sdk.app.__init__ import App\n") == []


def test_b008_fires_on_any_third_party_private_not_just_the_sdk() -> None:
    """Nothing about the FND-2388 failure was specific to the SDK.

    `pandas._libs` is exactly as free to change under an app as
    `application_sdk._temporal` was, with the same absence of warning.
    """
    src = "from temporalio.api._grpc import x\nfrom pandas._libs import y\n"
    assert [f.rule_id for f in _b008(src)] == ["B008", "B008"]


def test_b008_silent_on_an_apps_own_relative_private_import() -> None:
    """``from ._helpers import x`` resolves against the app's own package."""
    assert _b008("from ._helpers import build\n") == []


def test_b008_silent_on_an_apps_own_absolute_private_import() -> None:
    """An app owns no published surface, so its own internals are its business."""
    src = (
        "from app._helpers import build\n"
        "from tests._fixtures import make\n"
        "import app._internal\n"
    )
    assert _b008(src) == []


def test_b008_fires_on_module_qualified_use_not_just_the_import() -> None:
    """`import application_sdk as sdk` is clean; the reach happens at the use."""
    src = "import application_sdk as sdk\n\nx = sdk.execution._temporal.thing\n"
    findings = _b008(src)
    assert [f.rule_id for f in findings] == ["B008"]
    assert "_temporal" in findings[0].message


def test_b008_silent_on_public_module_qualified_use() -> None:
    src = "import application_sdk as sdk\n\nx = sdk.app.App\n"
    assert _b008(src) == []


def test_b008_own_roots_read_from_the_repo(tmp_path) -> None:
    """The exemption comes from the tree, not from a hardcoded list."""
    (tmp_path / "app").mkdir()
    (tmp_path / "tests").mkdir()
    (tmp_path / ".venv").mkdir()
    (tmp_path / "conftest.py").write_text("")
    roots = own_import_roots(tmp_path)
    assert {"app", "tests", "conftest"} <= roots
    assert ".venv" not in roots


def test_b008_own_roots_find_a_src_layout_package(tmp_path) -> None:
    """`src/commons` is imported as `commons.…` — own code, not foreign.

    atlan-local-marketplace-app. A top-level-only sweep called every one of
    these foreign; they were 40+ of a first fleet pass's findings.
    """
    (tmp_path / "src" / "commons").mkdir(parents=True)
    assert "commons" in own_import_roots(tmp_path)


def test_b008_own_roots_find_a_deeply_nested_sibling(tmp_path) -> None:
    """A test importing a script four levels down is still own code.

    atlan-snowflake-app keeps one under `.claude/skills/…/scripts/`, so dot
    directories are repo content and must not be pruned wholesale.
    """
    nested = tmp_path / ".claude" / "skills" / "parity" / "scripts"
    nested.mkdir(parents=True)
    (nested / "resolve_paths.py").write_text("")
    assert "resolve_paths" in own_import_roots(tmp_path)


def test_b008_own_roots_prune_the_virtualenv(tmp_path) -> None:
    """Every installed dependency lives in .venv — exempting those would gut it."""
    (tmp_path / ".venv" / "lib" / "pandas").mkdir(parents=True)
    assert "pandas" not in own_import_roots(tmp_path)


def test_b008_silent_on_a_documented_public_underscore_name() -> None:
    """`os._exit` is documented, supported API with no non-underscore equivalent.

    The convention is not universal; flagging these is wrong, not conservative.
    """
    assert _b008("import os\n\nos._exit(1)\n") == []
    assert _b008("from os import _exit\n") == []


def test_b008_unreadable_repo_over_reports_rather_than_falling_silent() -> None:
    """No own-roots means everything foreign — the safe direction for a WARN."""
    assert [f.rule_id for f in _b008("from app._x import y\n", frozenset())] == ["B008"]


def test_b008_reports_each_private_import_once() -> None:
    src = (
        "from application_sdk.execution._temporal.preflight_gate import (\n"
        "    _GATE_BROKEN_CATEGORIES,\n"
        "    _is_gate_broken,\n"
        ")\n"
    )
    # One finding for the statement, not one per name: the module path is what
    # is private, and two findings on one line is noise.
    assert len(_b008(src)) == 1


def test_b008_message_names_the_private_component() -> None:
    src = "from application_sdk.execution._temporal.preflight_gate import X\n"
    assert "_temporal" in _b008(src)[0].message


def test_b008_is_suppressible_inline() -> None:
    src = (
        "# conformance: ignore[B008] no public equivalent — tracked in FND-9999\n"
        "from application_sdk.execution._temporal.preflight_gate import X\n"
    )
    findings = _b008(src)
    assert len(findings) == 1
    assert findings[0].suppressed is True


def test_b008_rule_is_registered_app_scoped_and_warn() -> None:
    rule = get_rule("B008")
    assert rule.scope is RuleScope.APP
    assert rule.tier is EnforcementTier.WARN


# ── The documented shim, graded end to end ────────────────────────────────────
#
# The site-level tests above prove extract_sites() reads the mapping. They say
# nothing about B002/B003, which grade through a SEPARATE extractor walking
# warnings.warn calls — and that is where the documented idiom was found to
# trip. Review caught this: an SDK author following docs/standards/symbols.md
# got a spurious B002 on a correctly authored deprecation.


_DOCUMENTED_SHIM = (
    "import warnings\n\n"
    "_DEPRECATED_CONSTANTS: dict[str, tuple[str, str]] = {\n"
    '    "CLASSIFICATION_VERDICT": (\n'
    '        "PreflightClassification.VERDICT",\n'
    '        "the enum member carrying the same wire value",\n'
    "    ),\n"
    "}\n\n"
    "def __getattr__(name: str) -> object:\n"
    "    entry = _DEPRECATED_CONSTANTS.get(name)\n"
    "    if entry is None:\n"
    "        raise AttributeError(name)\n"
    "    replacement, note = entry\n"
    "    warnings.warn(\n"
    '        f"{name} is deprecated; use {replacement} instead — {note}. "\n'
    '        "Will be removed in v3.40.0.",\n'
    "        DeprecationWarning,\n"
    "        stacklevel=2,\n"
    "    )\n"
    "    return None\n"
)


def test_documented_shim_grades_clean_end_to_end() -> None:
    """The shape `docs/standards/symbols.md` prescribes must not trip B002.

    A standard that produces a finding when followed is worse than no standard:
    the author either suppresses a correct deprecation or stops writing them.
    """
    tree, directives = _tree_and_directives(_DOCUMENTED_SHIM)
    findings = scan_authoring(tree, "application_sdk/x.py", "3.36.0", directives)
    assert [f.rule_id for f in findings] == [], [f.message for f in findings]


def test_documented_shim_also_yields_a_complete_site() -> None:
    """Both halves: the site carries the target and the version B001 needs."""
    site = next(
        s for s in extract_sites(ast.parse(_DOCUMENTED_SHIM)) if s.kind == "constant"
    )
    assert site.symbol == "CLASSIFICATION_VERDICT"
    assert site.has_migration_target is True
    assert site.removal_version_raw == "3.40.0"


def test_passing_the_notice_as_a_variable_still_trips_b002() -> None:
    """Pins WHY the standard says to inline the f-string.

    `_static_str` reads a literal or an f-string; hand it a name and it yields
    "". If this ever starts passing, `_static_str` has learned to resolve a
    name binding — at which point the restriction in symbols.md can go, and
    this test should be replaced rather than deleted quietly.
    """
    src = (
        "import warnings\n\n"
        "_DEPRECATED_CONSTANTS: dict[str, str] = {\n"
        '    "OLD": "OLD is deprecated; use NEW — will be removed in v4.0.0.",\n'
        "}\n\n"
        "def __getattr__(name: str) -> object:\n"
        "    notice = _DEPRECATED_CONSTANTS[name]\n"
        "    warnings.warn(notice, DeprecationWarning, stacklevel=2)\n"
        "    return None\n"
    )
    tree, directives = _tree_and_directives(src)
    findings = scan_authoring(tree, "application_sdk/x.py", "3.36.0", directives)
    assert [f.rule_id for f in findings] == ["B002"]


# ── B007: pyarrow receivers traced through rebinding and method chains ──────────


def test_b007_exempts_pyarrow_table_rebound_by_a_method() -> None:
    src = (
        _SDK_IMPORT
        + "import pyarrow.parquet as pq\n"
        + "table = pq.read_table(path)\n"
        + "table = table.rename_columns([c.lower() for c in table.column_names])\n"
        + "for row in table.to_pylist():\n"
        + "    pass\n"
    )
    assert _b007(src) == []


def test_b007_exempts_to_pylist_on_a_pyarrow_column() -> None:
    src = (
        _SDK_IMPORT
        + "import pyarrow.parquet as pq\n"
        + "for batch in pq.ParquetFile(path).iter_batches():\n"
        + "    names = batch.column('type_name').to_pylist()\n"
    )
    assert _b007(src) == []


def test_b007_exempts_a_parameter_annotated_as_pyarrow() -> None:
    src = (
        _SDK_IMPORT
        + "import pyarrow as pa\n"
        + "def rows(table: pa.Table) -> list:\n"
        + "    return table.to_pylist()\n"
    )
    assert _b007(src) == []


def test_b007_still_fires_after_leaving_pyarrow_for_pandas() -> None:
    src = (
        _SDK_IMPORT
        + "import pyarrow.parquet as pq\n"
        + "frame = pq.read_table(path).to_pandas()\n"
        + "rows = frame.to_pylist()\n"
    )
    assert [f.rule_id for f in _b007(src)] == ["B007"]


def test_b007_still_fires_on_an_unresolved_helper_result() -> None:
    src = _SDK_IMPORT + "rows = load_arrow_batch(path).to_pylist()\n"
    assert [f.rule_id for f in _b007(src)] == ["B007"]


def test_b007_still_fires_on_a_subscript_of_an_unresolved_frame() -> None:
    src = _SDK_IMPORT + "values = frame['col'].to_pylist()\n"
    assert [f.rule_id for f in _b007(src)] == ["B007"]


def test_b007_local_binding_shadows_a_pyarrow_import_of_the_same_name() -> None:
    src = (
        _SDK_IMPORT
        + "from pyarrow import table\n"
        + "def rows(r):\n"
        + "    table = r.read()\n"
        + "    return table.to_pylist()\n"
    )
    assert [f.rule_id for f in _b007(src)] == ["B007"]


def test_b007_fires_on_column_of_an_unresolved_receiver() -> None:
    src = _SDK_IMPORT + "values = reader.column('a').to_pylist()\n"
    assert [f.rule_id for f in _b007(src)] == ["B007"]


def test_b007_fires_on_batches_of_an_sdk_reader() -> None:
    src = (
        _SDK_IMPORT
        + "for batch in ParquetFileReader(path).iter_batches():\n"
        + "    rows = batch.to_pylist()\n"
    )
    assert [f.rule_id for f in _b007(src)] == ["B007"]


def test_b007_follows_a_long_rebinding_chain() -> None:
    lines = ["import pyarrow.parquet as pq\n", "t0 = pq.read_table(path)\n"]
    lines += [f't{i} = t{i - 1}.select(["a"])\n' for i in range(1, 12)]
    src = _SDK_IMPORT + "".join(lines) + "rows = t11.to_pylist()\n"
    assert _b007(src) == []


def test_b007_exempts_an_optional_pyarrow_annotation() -> None:
    src = (
        _SDK_IMPORT
        + "import pyarrow as pa\n"
        + "from typing import Optional\n"
        + "def a(t: pa.Table | None) -> list:\n"
        + "    return t.to_pylist()\n"
        + "def b(t: Optional[pa.Table]) -> list:\n"
        + "    return t.to_pylist()\n"
    )
    assert _b007(src) == []


def test_b007_pyarrow_import_in_a_helper_does_not_exempt_a_module_name() -> None:
    # The import binds `frame` only inside `helper`; the module-level `frame`
    # is still the fixture's reader frame.
    src = (
        _SDK_IMPORT
        + "from fixtures import frame\n"
        + "def helper():\n"
        + "    import pyarrow as frame\n"
        + "    return frame\n"
        + "rows = frame.to_pylist()\n"
    )
    assert [f.rule_id for f in _b007(src)] == ["B007"]


def test_b007_pyarrow_import_in_an_enclosing_scope_still_exempts() -> None:
    src = (
        _SDK_IMPORT
        + "def rows(path):\n"
        + "    import pyarrow.parquet as pq\n"
        + "    def inner():\n"
        + "        return pq.ParquetFile(path).read().to_pylist()\n"
        + "    return inner()\n"
    )
    assert _b007(src) == []


def test_b007_local_import_shadows_a_module_pyarrow_import() -> None:
    src = (
        _SDK_IMPORT
        + "import pyarrow as pa\n"
        + "def rows():\n"
        + "    from fixtures import pa\n"
        + "    return pa.to_pylist()\n"
    )
    assert [f.rule_id for f in _b007(src)] == ["B007"]


def test_b007_comprehension_of_pyarrow_method_chains_is_exempt() -> None:
    src = (
        _SDK_IMPORT
        + "import pyarrow as pa\n"
        + "table = pa.table({'x': [1]})\n"
        + "columns = [table.column('x') for _ in range(1)]\n"
        + "pairs = (table.column('x'), table.column('x'))\n"
        + "rows = [col.to_pylist() for col in columns]\n"
        + "more = [col.to_pylist() for col in pairs]\n"
    )
    assert _b007(src) == []


def test_b007_comprehension_of_reader_method_chains_still_fires() -> None:
    src = (
        _SDK_IMPORT
        + "columns = [reader.column('x') for _ in range(1)]\n"
        + "rows = [col.to_pylist() for col in columns]\n"
    )
    assert [f.rule_id for f in _b007(src)] == ["B007"]


# ── Safe-swap markers (atlan/safeSwap) ──────────────────────────────────────────


def _apply_swap(src: str, finding) -> str:
    swap = SafeSwap.from_properties(finding.properties)
    assert swap is not None
    lines = src.splitlines(keepends=True)
    line = lines[finding.line - 1]
    assert line.count(swap.find) == 1
    lines[finding.line - 1] = line.replace(swap.find, swap.replace)
    return "".join(lines)


def test_b008_marks_a_module_level_public_reexport_import_as_a_safe_swap() -> None:
    src = (
        "from application_sdk.execution._temporal.activity_utils import (\n"
        "    build_output_path,\n"
        "    get_object_store_prefix as prefix,\n"
        ")\n"
    )
    findings = _b008(src)
    swap = SafeSwap.from_properties(findings[0].properties)
    assert swap is not None
    assert swap.id == "public-reexport"
    assert swap.requires.package == "atlan-application-sdk"
    assert swap.requires.min == "3.0.0"
    fixed = _apply_swap(src, findings[0])
    assert fixed.startswith("from application_sdk.execution import (\n")
    assert _b008(fixed) == []


def test_b008_leaves_a_function_local_reexport_import_unmarked() -> None:
    src = (
        "def f():\n"
        "    from application_sdk.execution._temporal.activity_utils import (\n"
        "        get_object_store_prefix,\n"
        "    )\n"
        "    return get_object_store_prefix\n"
    )
    findings = _b008(src)
    assert [f.rule_id for f in findings] == ["B008"]
    assert SafeSwap.from_properties(findings[0].properties) is None


def test_b008_leaves_an_import_with_a_name_lacking_a_public_home_unmarked() -> None:
    src = (
        "from application_sdk.execution._temporal.activity_utils import (\n"
        "    get_object_store_prefix,\n"
        "    get_workflow_id,\n"
        ")\n"
    )
    findings = _b008(src)
    assert [f.rule_id for f in findings] == ["B008"]
    assert SafeSwap.from_properties(findings[0].properties) is None


def test_b008_public_reexports_are_the_same_objects() -> None:
    for private, (public, _since, names) in PUBLIC_REEXPORTS.items():
        for name in names:
            assert getattr(importlib.import_module(public), name) is getattr(
                importlib.import_module(private), name
            )


def test_b001_public_renames_delegate_with_the_same_signature() -> None:
    from application_sdk.templates.sql_app import SqlApp

    for deprecated, (public, _since) in PUBLIC_RENAMES.items():
        assert inspect.signature(getattr(SqlApp, deprecated)) == inspect.signature(
            getattr(SqlApp, public)
        )
        assert public in inspect.getsource(getattr(SqlApp, deprecated))


_RENAME_CALLER = (
    "from application_sdk.templates import SqlApp\n"
    "class MyConnector(SqlApp):\n"
    "    async def run(self, input):\n"
    "        ref = self._resolve_credential_ref(input)\n"
    "        return SqlApp._build_transform_input(input, None)\n"
)


def _repo(tmp_path, files: dict[str, str]):
    for name, src in files.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(src)
    return tmp_path


def _b001_in(root, file: str) -> list:
    source = (root / file).read_text()
    tree, directives = _tree_and_directives(source)
    return scan_consumer(
        tree, file, load_manifest(), directives, unsafe_renames(root), source
    )


def _rename_marks(root, file: str = "app/connector.py") -> list:
    return [
        SafeSwap.from_properties(f.properties)
        for f in _b001_in(root, file)
        if f.message.startswith("Calls deprecated SDK method")
    ]


def test_b001_marks_a_rename_call_when_the_repo_defines_and_tests_neither_name(
    tmp_path,
) -> None:
    root = _repo(
        tmp_path,
        {
            "app/connector.py": _RENAME_CALLER,
            "tests/test_x.py": "def test_x():\n    pass\n",
        },
    )
    findings = _b001_in(root, "app/connector.py")
    assert [f.rule_id for f in findings] == ["B001", "B001"]
    fixed = _RENAME_CALLER
    for finding in findings:
        swap = SafeSwap.from_properties(finding.properties)
        assert swap is not None and swap.id == "public-rename"
        assert swap.requires.min == "3.33.2"
        fixed = _apply_swap(fixed, finding)
    assert "self.resolve_credential_ref(input)" in fixed
    assert "SqlApp.build_transform_input(input, None)" in fixed
    (root / "app/connector.py").write_text(fixed)
    assert _b001_in(root, "app/connector.py") == []


def test_b001_leaves_a_rename_call_unmarked_when_the_app_overrides_either_name(
    tmp_path,
) -> None:
    for override in ("_resolve_credential_ref", "resolve_credential_ref"):
        root = _repo(
            tmp_path / override,
            {
                "app/connector.py": _RENAME_CALLER,
                "app/base.py": f"class Base:\n    def {override}(self, input):\n        return None\n",
            },
        )
        found = {
            f.message.split("'")[1]: SafeSwap.from_properties(f.properties)
            for f in _b001_in(root, "app/connector.py")
        }
        assert found["_resolve_credential_ref"] is None
        assert found["_build_transform_input"] is not None


def test_b001_leaves_a_rename_call_unmarked_when_a_test_names_the_old_method(
    tmp_path,
) -> None:
    root = _repo(
        tmp_path,
        {
            "app/connector.py": _RENAME_CALLER,
            "tests/unit/test_connector.py": 'PATCH = ("SqlApp", "_build_transform_input")\n',
        },
    )
    found = {
        f.message.split("'")[1]: SafeSwap.from_properties(f.properties)
        for f in _b001_in(root, "app/connector.py")
    }
    assert found["_build_transform_input"] is None
    assert found["_resolve_credential_ref"] is not None


def test_b001_rename_marks_do_not_depend_on_which_files_are_scanned(tmp_path) -> None:
    from conformance.suite.checks.deprecation import scan_all

    root = _repo(
        tmp_path,
        {
            "pyproject.toml": '[project]\nname = "atlan-example-app"\nversion = "0.1.0"\n',
            "app/connector.py": _RENAME_CALLER,
            "app/base.py": "class Base:\n    def _resolve_credential_ref(self, input):\n        return None\n",
        },
    )
    only = [
        f for f in scan_all([root / "app/connector.py"], root) if f.rule_id == "B001"
    ]
    marked = {
        f.message.split("'")[1] for f in only if SafeSwap.from_properties(f.properties)
    }
    assert marked == {"_build_transform_input"}


def test_b001_rename_check_ignores_installed_packages_and_reads_root_test_files(
    tmp_path,
) -> None:
    sdk_copy = "class SqlApp:\n    def _resolve_credential_ref(self, input):\n        return None\n"
    root = _repo(
        tmp_path,
        {
            "app/connector.py": _RENAME_CALLER,
            ".venv311/lib/application_sdk/templates/sql_app.py": sdk_copy,
            "pyenv311/lib/python3.11/site-packages/application_sdk/templates/sql_app.py": sdk_copy,
            "test_connector.py": 'PATCH = ("SqlApp", "_build_transform_input")\n',
        },
    )
    found = {
        f.message.split("'")[1]: SafeSwap.from_properties(f.properties)
        for f in _b001_in(root, "app/connector.py")
    }
    assert found["_resolve_credential_ref"] is not None
    assert found["_build_transform_input"] is None


@pytest.mark.parametrize(
    "binding",
    [
        "from application_sdk.templates import SqlApp\n"
        "def custom(self, input):\n    return None\n"
        "class Connector(SqlApp):\n    _resolve_credential_ref = custom\n",
        "from application_sdk.templates import SqlApp\n"
        "def custom(self, input):\n    return None\n"
        "SqlApp._resolve_credential_ref = custom\n",
        "from application_sdk.templates import SqlApp\n"
        "setattr(SqlApp, 'resolve_credential_ref', lambda self, input: None)\n",
        "from vendor.auth import resolve_credential_ref\n",
    ],
)
def test_b001_leaves_a_rename_call_unmarked_when_any_binding_of_either_name_exists(
    tmp_path, binding: str
) -> None:
    root = _repo(tmp_path, {"app/connector.py": _RENAME_CALLER, "app/base.py": binding})
    found = {
        f.message.split("'")[1]: SafeSwap.from_properties(f.properties)
        for f in _b001_in(root, "app/connector.py")
    }
    assert found["_resolve_credential_ref"] is None
    assert found["_build_transform_input"] is not None


@pytest.mark.parametrize(
    "src",
    [
        # A third-party object whose method happens to share the name.
        "from vendor.auth import client\n"
        "def run(input):\n    return client._resolve_credential_ref(input)\n",
        # A second base can supply the method ahead of SqlApp in the MRO.
        "from application_sdk.templates import SqlApp\n"
        "from vendor.auth import Mixin\n"
        "class C(Mixin, SqlApp):\n"
        "    def run(self, input):\n        return self._resolve_credential_ref(input)\n",
        # The base is defined in another file: the chain cannot be seen here.
        "from app.base import Base\n"
        "class C(Base):\n"
        "    def run(self, input):\n        return self._resolve_credential_ref(input)\n",
        # The receiver is rebound inside the method.
        "from application_sdk.templates import SqlApp\n"
        "from vendor.auth import client\n"
        "class C(SqlApp):\n"
        "    def run(self, input):\n"
        "        self = client\n        return self._resolve_credential_ref(input)\n",
        # A staticmethod's first parameter is not the instance.
        "from application_sdk.templates import SqlApp\n"
        "class C(SqlApp):\n"
        "    @staticmethod\n"
        "    def run(other, input):\n        return other._resolve_credential_ref(input)\n",
        # SqlApp from a module that is not the SDK's.
        "from vendor.templates import SqlApp\n"
        "class C(SqlApp):\n"
        "    def run(self, input):\n        return self._resolve_credential_ref(input)\n",
    ],
)
def test_b001_does_not_match_a_rename_call_when_the_receiver_is_not_proven_sqlapp(
    tmp_path, src: str
) -> None:
    # Before FND-6220 each of these was a finding, left without a safe swap.
    # A receiver not proven to be SqlApp is now not matched at all.
    root = _repo(tmp_path, {"app/connector.py": src})
    assert _rename_marks(root) == []


def test_b001_marks_a_rename_call_through_a_same_file_sqlapp_subclass_chain(
    tmp_path,
) -> None:
    src = (
        "import application_sdk.templates as t\n"
        "class Base(t.SqlApp):\n    pass\n"
        "class C(Base):\n"
        "    def run(self, input):\n        return self._resolve_credential_ref(input)\n"
        "    @classmethod\n"
        "    def make(cls, input):\n        return cls._build_transform_input(input, None)\n"
    )
    root = _repo(tmp_path, {"app/connector.py": src})
    marks = _rename_marks(root)
    assert len(marks) == 2 and all(m is not None for m in marks)


@pytest.mark.parametrize(
    "line",
    [
        "        return (self._resolve_credential_ref(a), self._resolve_credential_ref(b))\n",
        "        return self._resolve_credential_ref (a)\n",
        "        return self._resolve_credential_ref(a)  # was ._resolve_credential_ref(\n",
    ],
)
def test_b001_leaves_a_rename_call_unmarked_without_one_exact_text_match(
    tmp_path, line: str
) -> None:
    src = (
        "from application_sdk.templates import SqlApp\n"
        "class C(SqlApp):\n"
        "    def run(self, a, b):\n" + line
    )
    root = _repo(tmp_path, {"app/connector.py": src})
    marks = _rename_marks(root)
    assert marks and all(m is None for m in marks)


def test_b001_rename_marks_need_the_source_text(tmp_path) -> None:
    root = _repo(tmp_path, {"app/connector.py": _RENAME_CALLER})
    tree, directives = _tree_and_directives(_RENAME_CALLER)
    findings = scan_consumer(
        tree, "app/connector.py", load_manifest(), directives, unsafe_renames(root)
    )
    assert [SafeSwap.from_properties(f.properties) for f in findings] == [None, None]


def test_b001_rename_check_prunes_skipped_directories_from_the_walk(
    tmp_path, monkeypatch
) -> None:
    import os

    from conformance.suite.checks.deprecation import _receiver_types

    root = _repo(
        tmp_path,
        {
            "app/connector.py": _RENAME_CALLER,
            ".venv/lib/python3.11/site-packages/pkg/mod.py": "x = 1\n",
            "pyenv/lib/site-packages/pkg/deep/mod.py": "x = 1\n",
            "node_modules/a/b.py": "x = 1\n",
        },
    )
    visited: list[str] = []
    real_walk = os.walk

    def spy(top, *args, **kwargs):
        for entry in real_walk(top, *args, **kwargs):
            visited.append(entry[0])
            yield entry

    monkeypatch.setattr(_receiver_types.os, "walk", spy)
    unsafe_renames(root)
    entered = {Path(d).relative_to(root).parts for d in visited}
    assert not any(
        part in {".venv", "site-packages", "node_modules"}
        for parts in entered
        for part in parts
    )
    assert ("app",) in entered


# ── The SDK's shared helpers (application_sdk._deprecation, FND-4300) ──────────


def test_warn_deprecated_call_is_a_graded_notice() -> None:
    src = (
        "from application_sdk import _deprecation\n"
        "def old():\n"
        "    _deprecation.warn_deprecated('old', 'new', '9.0.0', note='renamed')\n"
    )
    (notice,) = extract_notices(ast.parse(src))
    assert notice.message == (
        "old is deprecated; use new instead — renamed. Will be removed in v9.0.0."
    )
    assert notice.removal_version_raw == "9.0.0"
    assert _authoring_ids(src) == []


def test_warn_deprecated_with_an_unreadable_version_is_flagged() -> None:
    src = (
        "from application_sdk._deprecation import warn_deprecated\n"
        "def old(version):\n"
        "    warn_deprecated('old', 'new', version)\n"
    )
    assert _authoring_ids(src) == ["B002"]


def test_warn_deprecated_in_init_subclass_marks_the_class() -> None:
    src = (
        "class Old:\n"
        "    def __init_subclass__(cls, **kw):\n"
        "        warn_deprecated('Old', 'New', '9.0.0')\n"
    )
    (site,) = extract_sites(ast.parse(src))
    assert (site.symbol, site.marker_via, site.removal_version_raw) == (
        "Old",
        "warn",
        "9.0.0",
    )


# Marker 5 (FND-4269): a public def whose body opens with a DeprecationWarning.


@pytest.mark.parametrize(
    ("src", "symbol", "kind"),
    [
        pytest.param(
            "import warnings\n"
            "def old():\n"
            '    """Old."""\n'
            "    warnings.warn('old is deprecated; use new — removed in v4.0.0', "
            "DeprecationWarning, stacklevel=2)\n"
            "    return new()\n",
            "old",
            "function",
            id="function-warnings-warn",
        ),
        pytest.param(
            "class Ref:\n"
            "    @classmethod\n"
            "    def from_args(cls, args):\n"
            '        """Build one."""\n'
            "        import warnings\n"
            "        warnings.warn(\n"
            "            'Ref.from_args is deprecated; use Ref.resolve — removed in v4.0.0',\n"
            "            category=DeprecationWarning,\n"
            "        )\n"
            "        return cls()\n",
            "from_args",
            "method",
            id="method-after-local-import",
        ),
        pytest.param(
            "class Err:\n"
            "    @property\n"
            "    def error_code(self):\n"
            "        _deprecation.warn_deprecated('error_code', 'code', '4.0.0')\n"
            "        return None\n",
            "error_code",
            "property",
            id="property-warn-deprecated",
        ),
    ],
)
def test_opening_warn_marks_the_def(src: str, symbol: str, kind: str) -> None:
    sites = [s for s in extract_sites(ast.parse(src)) if s.symbol == symbol]
    assert [(s.kind, s.marker_via, s.removal_version_raw) for s in sites] == [
        (kind, "warn", "4.0.0")
    ]


@pytest.mark.parametrize(
    "src",
    [
        pytest.param(
            "import warnings\n"
            "def read(path, mode=None):\n"
            "    if mode is not None:\n"
            "        warnings.warn('mode is deprecated; use x — removed in v4.0.0', "
            "DeprecationWarning)\n",
            id="conditional-warn-deprecates-a-parameter",
        ),
        pytest.param(
            "import warnings\n"
            "def warn_problem(attr):\n"
            "    message = f'{attr} is bad; use y — removed in v4.0.0'\n"
            "    warnings.warn(message, DeprecationWarning)\n",
            id="later-warn-is-a-forwarding-helper",
        ),
        pytest.param(
            "import warnings\n"
            "def _warn_old_params():\n"
            "    warnings.warn('p is deprecated; use q — removed in v4.0.0', "
            "DeprecationWarning)\n",
            id="private-helper",
        ),
        pytest.param(
            "import warnings\n"
            "def notify():\n"
            "    warnings.warn('heads up', UserWarning)\n",
            id="not-a-deprecation-warning",
        ),
    ],
)
def test_opening_warn_ignores_non_symbol_deprecations(src: str) -> None:
    assert extract_sites(ast.parse(src)) == []


def test_decorator_wins_over_opening_warn() -> None:
    src = (
        "import warnings\n"
        "from typing_extensions import deprecated\n"
        "@deprecated('old is deprecated; use new — removed in v4.0.0')\n"
        "def old():\n"
        "    warnings.warn('other text; use new — removed in v5.0.0', "
        "DeprecationWarning)\n"
    )
    (site,) = extract_sites(ast.parse(src))
    assert (site.marker_via, site.removal_version_raw) == ("decorator", "4.0.0")


_FACTORY_SHIM = (
    "from application_sdk import _deprecation\n"
    "_DEPRECATED_CONSTANTS = {\n"
    "    'OLD': ('pkg.NEW', 'moved'),\n"
    "    'GONE': 'GONE is deprecated and has no effect; it will be removed in v9.0.0.',\n"
    "}\n"
    "__getattr__ = _deprecation.deprecated_module_getattr(\n"
    "    __name__, _DEPRECATED_CONSTANTS, remove_in='9.0.0'\n"
    ")\n"
)


def test_factory_shim_serves_its_table_as_constants() -> None:
    sites = {s.symbol: s for s in extract_sites(ast.parse(_FACTORY_SHIM))}
    assert set(sites) == {"OLD", "GONE"}
    assert sites["OLD"].marker_via == "module-getattr"
    # The removal version comes from the factory's remove_in= keyword.
    assert sites["OLD"].removal_version_raw == "9.0.0"
    assert sites["OLD"].has_migration_target
    assert _authoring_ids(_FACTORY_SHIM) == []


def test_factory_shim_removal_can_fall_overdue() -> None:
    assert "B003" in _authoring_ids(_FACTORY_SHIM, version="9.0.0")


def test_table_without_any_getattr_is_still_not_a_shim() -> None:
    src = "_DEPRECATED_CONSTANTS = {'OLD': ('pkg.NEW', 'moved')}\n"
    assert extract_sites(ast.parse(src)) == []


@pytest.mark.parametrize(
    "notice",
    [
        "f is deprecated; construct Store(client) directly. Will be removed in v9.0.0.",
        "f is deprecated; call g() and h(). Will be removed in v9.0.0.",
        "E is deprecated and will be removed in v9.0.0. Catch the category leaf.",
        "f has no effect: nothing registers it. Will be removed in v9.0.0.",
        "needs_lock has no effect. Remove the decorator; it will be removed in v9.0.0.",
        "f(x=None) is deprecated. Pass x=True, or omit x. Removed in v9.0.0.",
        "f is deprecated; drop the call. Will be removed in v9.0.0.",
    ],
)
def test_b002_reads_an_imperative_or_no_op_notice_as_naming_a_migration(
    notice: str,
) -> None:
    src = f"import warnings\ndef f():\n    warnings.warn({notice!r}, DeprecationWarning)\n"
    assert _authoring_ids(src) == []


@pytest.mark.parametrize(
    "notice",
    [
        # A verb in passing, not opening a clause, names nothing to do.
        "E is deprecated: nothing in the SDK raises it. Will be removed in v9.0.0.",
        "f is deprecated and has no caller. Will be removed in v9.0.0.",
    ],
)
def test_b002_still_fires_on_a_verb_in_passing(notice: str) -> None:
    src = f"import warnings\ndef f():\n    warnings.warn({notice!r}, DeprecationWarning)\n"
    assert _authoring_ids(src) == ["B002"]


@pytest.mark.parametrize(
    ("notice", "version"),
    [
        ("plain strings are rejected in v9.0.0; use a Dir", "9.0.0"),
        ("use X instead; this will be an error in v9.1", "9.1"),
        ("override g() instead; the old hook keeps working until v9.0.0", "9.0.0"),
    ],
)
def test_removal_version_reads_a_behaviour_change_horizon(
    notice: str, version: str
) -> None:
    src = f"import warnings\ndef f():\n    warnings.warn({notice!r}, DeprecationWarning)\n"
    (read,) = extract_notices(ast.parse(src))
    assert read.removal_version_raw == version


def test_until_without_a_v_is_not_a_version() -> None:
    src = (
        "import warnings\ndef f():\n"
        "    warnings.warn('use g instead; retried until 3 attempts', DeprecationWarning)\n"
    )
    (read,) = extract_notices(ast.parse(src))
    assert read.removal_version_raw is None


def test_b002_reads_a_notice_held_in_a_local_variable() -> None:
    src = (
        "import warnings\n"
        "REMOVAL = '9.0.0'\n"
        "def f(name):\n"
        "    message = (\n"
        "        f'{name}: old() is deprecated; use new() — removed in v{REMOVAL}.'\n"
        "    )\n"
        "    warnings.warn(message, DeprecationWarning, stacklevel=2)\n"
    )
    (read,) = extract_notices(ast.parse(src))
    assert read.removal_version_raw == "9.0.0"
    assert _authoring_ids(src) == []


def test_b002_still_fires_on_a_variable_it_cannot_read() -> None:
    src = (
        "import warnings\n"
        "def f(message):\n"
        "    warnings.warn(message, DeprecationWarning)\n"
    )
    assert _authoring_ids(src) == ["B002"]


def test_an_unknown_name_in_an_f_string_leaves_the_version_unread() -> None:
    src = (
        "import warnings\n"
        "from elsewhere import REMOVAL\n"
        "def f():\n"
        "    warnings.warn(f'use new() — removed in v{REMOVAL}', DeprecationWarning)\n"
    )
    assert _authoring_ids(src) == ["B002"]


def test_reemitting_an_enum_members_notice_is_not_a_second_notice() -> None:
    src = (
        "import warnings\n"
        "def f(status):\n"
        "    warnings.warn(\n"
        "        Status.__deprecated_members__['PARTIAL'], DeprecationWarning\n"
        "    )\n"
    )
    assert extract_notices(ast.parse(src)) == []


def test_b004_silent_on_a_directive_that_deprecates_a_field() -> None:
    src = (
        "class Plan:\n"
        '    """How a run is addressed.\n'
        "\n"
        "    Attributes:\n"
        "        run_id: Ignored.\n"
        "\n"
        "            .. deprecated:: 3.34.0\n"
        "               Nothing reads this. Removed in v4.0.\n"
        '    """\n'
    )
    assert _authoring_ids(src) == []


def test_b004_still_fires_on_a_top_level_directive() -> None:
    src = (
        "def old():\n"
        '    """Do the old thing.\n'
        "\n"
        "    .. deprecated:: 3.37\n"
        "        Use new(). Removed in v4.0.\n"
        '    """\n'
    )
    assert _authoring_ids(src) == ["B004"]


def test_b002_and_b004_block() -> None:
    assert get_rule("B002").tier is EnforcementTier.BLOCK
    assert get_rule("B004").tier is EnforcementTier.BLOCK


def test_a_later_unreadable_write_hides_an_earlier_literal() -> None:
    src = (
        "import warnings\n"
        "def f():\n"
        "    message = 'old() is deprecated; use new() — removed in v9.0.0.'\n"
        "    message = build_notice()\n"
        "    warnings.warn(message, DeprecationWarning)\n"
    )
    assert _authoring_ids(src) == ["B002"]


def test_a_nested_scopes_binding_does_not_feed_the_outer_warning() -> None:
    src = (
        "import warnings\n"
        "def f():\n"
        "    def helper():\n"
        "        message = 'old() is deprecated; use new() — removed in v9.0.0.'\n"
        "        return message\n"
        "    warnings.warn(message, DeprecationWarning)\n"
    )
    assert _authoring_ids(src) == ["B002"]


def test_a_module_level_notice_constant_is_read() -> None:
    src = (
        "import warnings\n"
        "NOTICE = 'Old is deprecated; use New. Will be removed in v9.0.0.'\n"
        "def f():\n"
        "    warnings.warn(NOTICE, DeprecationWarning)\n"
    )
    (read,) = extract_notices(ast.parse(src))
    assert read.removal_version_raw == "9.0.0"
    assert _authoring_ids(src) == []


def test_a_local_write_shadows_the_module_constant() -> None:
    src = (
        "import warnings\n"
        "NOTICE = 'Old is deprecated; use New. Will be removed in v9.0.0.'\n"
        "def f():\n"
        "    NOTICE = compute()\n"
        "    warnings.warn(NOTICE, DeprecationWarning)\n"
    )
    assert _authoring_ids(src) == ["B002"]
