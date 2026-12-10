"""B001 matches a deprecated method call only on its owner class's receivers (FND-6220).

The proving case is ``StateStore.list_keys``: the fleet calls ``.list_keys(``
29 times, every one on an object store or an app registry, and none of them is
a state store.  Each receiver shape found in the fleet is pinned here as not
matched, and each way to reach a real ``StateStore`` as matched.  Every test
runs against the committed manifest, so it also pins what ``gen-deprecations``
records.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from conformance.suite.checks._ast_common import _parse_directives
from conformance.suite.checks.deprecation import scan_all, scan_consumer
from conformance.suite.checks.deprecation._manifest import (
    DeprecatedSymbol,
    Manifest,
    load_manifest,
)
from conformance.suite.checks.deprecation._sdk_types import SdkClass

_PYPROJECT = '[project]\nname = "atlan-example-app"\nversion = "0.1.0"\n'


_BME_MODULE = "application_sdk.templates.base_metadata_extractor"
_BME_IMPORT = f"from {_BME_MODULE} import BaseMetadataExtractor\n"

# A deprecated class and a deprecated method it owns, for the fixture tests.
_MANIFEST = Manifest(
    symbols=(
        DeprecatedSymbol(
            symbol="BaseMetadataExtractor",
            kind="class",
            module=_BME_MODULE,
            marker_via="warn",
            message="Use application_sdk.templates.SqlApp instead. Will be removed in v4.0.0.",
            migration_target=True,
            removal_version="4.0.0",
        ),
        DeprecatedSymbol(
            symbol="upload_to_atlan",
            kind="method",
            module=_BME_MODULE,
            marker_via="decorator",
            message="upload_to_atlan is deprecated. Migrate to App.upload(...).",
            migration_target=True,
            removal_version=None,
            owner="BaseMetadataExtractor",
        ),
    ),
    classes={f"{_BME_MODULE}.BaseMetadataExtractor": SdkClass()},
)


def _b001(src: str) -> list:
    return scan_consumer(ast.parse(src), "x.py", _MANIFEST, _parse_directives(src))


def _write_repo(root: Path, files: dict[str, str]) -> Path:
    for name, src in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(src)
    return root


def _b001_methods(tmp_path: Path, files: dict[str, str], target: str) -> list[str]:
    """``"<method>:<line>"`` for each B001 method-call finding in *target*."""
    _write_repo(tmp_path, {"pyproject.toml": _PYPROJECT, **files})
    return [
        f"{f.message.split(chr(39))[1]}:{f.line}"
        for f in scan_all([tmp_path / target], tmp_path)
        if f.rule_id == "B001" and f.message.startswith("Calls deprecated SDK method")
    ]


def test_manifest_records_list_keys_on_each_state_store_class() -> None:
    owners = {
        s.owner_qualname
        for s in load_manifest().symbols
        if s.symbol == "list_keys" and s.kind == "method"
    }
    assert owners == {
        "application_sdk.infrastructure.state.StateStore",
        "application_sdk.infrastructure._dapr.client.DaprStateStore",
        "application_sdk.testing.mocks.MockStateStore",
    }


def test_manifest_types_get_infrastructure_state_store() -> None:
    manifest = load_manifest()
    ctx = "application_sdk.infrastructure.context.InfrastructureContext"
    assert (
        manifest.functions["application_sdk.infrastructure.context.get_infrastructure"]
        == ctx
    )
    assert (
        manifest.classes[ctx].attributes["state_store"]
        == "application_sdk.infrastructure.state.StateStore"
    )


# ── the fleet's object-store / registry receivers: not matched ────────────────


@pytest.mark.parametrize(
    "files",
    [
        # A module alias (athena's ``object_store``, monte-carlo's ``module``).
        {
            "app/objectstore.py": "async def list_keys(prefix, suffix=''):\n    return []\n",
            "app/main.py": (
                "from app import objectstore as object_store\n"
                "import app.objectstore as module\n"
                "async def run():\n"
                "    await object_store.list_keys('a/', suffix='.json')\n"
                "    await module.list_keys('b/')\n"
            ),
        },
        # ``self.list_keys`` on an app class with its own method.
        {
            "app/main.py": (
                "class ObjectStore:\n"
                "    async def list_keys(self, prefix):\n        return []\n"
                "    async def purge(self, prefix):\n"
                "        return await self.list_keys(prefix)\n"
            ),
        },
        # ``get_backend().list_keys`` through an app function.
        {
            "app/main.py": (
                "def get_backend():\n    return object()\n"
                "async def run(prefix):\n"
                "    return await get_backend().list_keys(prefix)\n"
            ),
        },
        # ``Storage(...).list_keys`` on an app class (dbt's test).
        {
            "app/storage.py": (
                "class Storage:\n"
                "    def __init__(self, a, b):\n        pass\n"
                "    async def list_keys(self, prefix):\n        return []\n"
            ),
            "app/main.py": (
                "from app.storage import Storage\n"
                "async def run(root):\n"
                "    return await Storage(None, root).list_keys('dbt/')\n"
            ),
        },
        # A module-level registry object (enrichment-studio's ``_registry``).
        {
            "app/main.py": (
                "class Registry:\n"
                "    def list_keys(self):\n        return []\n"
                "_registry = Registry()\n"
                "def names():\n    return _registry.list_keys()\n"
            ),
        },
        # A parameter with no annotation, and an object from a third party.
        {
            "app/main.py": (
                "from vendor.storage import client\n"
                "async def run(storage, prefix):\n"
                "    await storage.list_keys(prefix, suffix='.json')\n"
                "    await client.list_keys(prefix)\n"
            ),
        },
    ],
    ids=[
        "module-alias",
        "self-on-app-class",
        "app-accessor",
        "app-class-constructor",
        "module-level-registry",
        "untyped",
    ],
)
def test_b001_does_not_match_list_keys_on_a_non_state_store(
    tmp_path: Path, files: dict[str, str]
) -> None:
    assert _b001_methods(tmp_path, files, "app/main.py") == []


# ── a real StateStore receiver: matched ────────────────────────────────────────


@pytest.mark.parametrize(
    "src",
    [
        "from application_sdk.infrastructure.context import get_infrastructure\n"
        "async def run():\n"
        "    return await get_infrastructure().state_store.list_keys()\n",
        # Through the package re-export.
        "from application_sdk.infrastructure import get_infrastructure\n"
        "async def run():\n"
        "    return await get_infrastructure().state_store.list_keys()\n",
        # Bound to a local first.
        "from application_sdk.infrastructure import get_infrastructure\n"
        "async def run():\n"
        "    infra = get_infrastructure()\n"
        "    store = infra.state_store\n"
        "    return await store.list_keys()\n",
        "from application_sdk.infrastructure import StateStore\n"
        "async def run(store: StateStore):\n"
        "    return await store.list_keys()\n",
        "from application_sdk.infrastructure.state import StateStore\n"
        "async def run(store: 'StateStore | None'):\n"
        "    return await store.list_keys()\n",
        "import application_sdk.infrastructure.state as state\n"
        "async def run(store: state.StateStore):\n"
        "    return await store.list_keys()\n",
        "from application_sdk.testing.mocks import MockStateStore\n"
        "async def run():\n"
        "    return await MockStateStore().list_keys()\n",
    ],
    ids=[
        "get_infrastructure",
        "get_infrastructure-reexport",
        "via-locals",
        "annotated-param",
        "optional-string-annotation",
        "module-qualified-annotation",
        "mock-constructor",
    ],
)
def test_b001_matches_list_keys_on_a_state_store(tmp_path: Path, src: str) -> None:
    assert _b001_methods(tmp_path, {"app/main.py": src}, "app/main.py") == [
        f"list_keys:{len(src.splitlines())}"
    ]


def test_b001_does_not_match_when_a_typed_name_is_rebound(tmp_path: Path) -> None:
    src = (
        "from application_sdk.infrastructure import StateStore\n"
        "async def run(store: StateStore, other):\n"
        "    store = other\n"
        "    return await store.list_keys()\n"
    )
    assert _b001_methods(tmp_path, {"app/main.py": src}, "app/main.py") == []


# ── app classes: bases, MRO order, own definitions ─────────────────────────────


_SQL = "from application_sdk.templates import SqlApp\n"


def test_b001_resolves_an_app_base_class_in_another_file(tmp_path: Path) -> None:
    files = {
        "app/base.py": _SQL + "class Base(SqlApp):\n    pass\n",
        "app/connector.py": (
            "from app.base import Base\n"
            "class C(Base):\n"
            "    def run(self, input):\n"
            "        return self._resolve_output_path(input)\n"
        ),
    }
    assert _b001_methods(tmp_path, files, "app/connector.py") == [
        "_resolve_output_path:4"
    ]


def test_b001_resolves_an_sdk_subclass_of_the_owner(tmp_path: Path) -> None:
    src = (
        "from application_sdk.templates import IncrementalSqlMetadataExtractor\n"
        "class C(IncrementalSqlMetadataExtractor):\n"
        "    async def run(self, input):\n"
        "        return await self.upload_to_atlan(input)\n"
    )
    assert _b001_methods(tmp_path, {"app/main.py": src}, "app/main.py") == [
        "upload_to_atlan:4"
    ]


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        # The app defines the method itself: its own body runs.
        (
            "class C(App):\n"
            "    def _resolve_output_path(self, input):\n        return ''\n"
            "    def run(self, input):\n"
            "        return self._resolve_output_path(input)\n",
            [],
        ),
        # An app base listed before SqlApp defines it: that one runs.
        (
            "class Mixin:\n"
            "    def _resolve_output_path(self, input):\n        return ''\n"
            "class C(Mixin, SqlApp):\n"
            "    def run(self, input):\n"
            "        return self._resolve_output_path(input)\n",
            [],
        ),
        # An app mixin that does not define it: SqlApp's runs.
        (
            "class Mixin:\n"
            "    def other(self):\n        pass\n"
            "class C(Mixin, SqlApp):\n"
            "    def run(self, input):\n"
            "        return self._resolve_output_path(input)\n",
            ["_resolve_output_path:8"],
        ),
        # A third-party base before SqlApp may define it: not matched.
        (
            "from vendor import Mixin\n"
            "class C(Mixin, SqlApp):\n"
            "    def run(self, input):\n"
            "        return self._resolve_output_path(input)\n",
            [],
        ),
        # typing / abc bases define no SDK method.
        (
            "from abc import ABC\n"
            "from typing import Generic, TypeVar\n"
            "T = TypeVar('T')\n"
            "class C(ABC, Generic[T], SqlApp):\n"
            "    def run(self, input):\n"
            "        return self._resolve_output_path(input)\n",
            ["_resolve_output_path:8"],
        ),
        # An App subclass never reaches SqlApp (the fleet's sapdatasphere shape).
        (
            "class C(App):\n"
            "    def run(self, input):\n"
            "        return self._resolve_output_path(input)\n",
            [],
        ),
        # The class itself, not an instance.
        (
            "class C(SqlApp):\n    pass\n"
            "def run(input):\n"
            "    return C._resolve_output_path(input)\n",
            ["_resolve_output_path:6"],
        ),
    ],
    ids=[
        "own-def",
        "mixin-defines",
        "mixin-without",
        "third-party-base",
        "inert-bases",
        "app-not-sqlapp",
        "class-receiver",
    ],
)
def test_b001_resolves_the_method_through_app_bases_in_order(
    tmp_path: Path, body: str, expected: list[str]
) -> None:
    src = _SQL + "from application_sdk.app import App\n" + body
    assert _b001_methods(tmp_path, {"app/main.py": src}, "app/main.py") == expected


def test_b001_does_not_match_an_app_class_with_a_same_named_classmethod(
    tmp_path: Path,
) -> None:
    # glue's ``GlueTransformContext.from_workflow_args`` is its own classmethod,
    # not ``CredentialRef.from_workflow_args``.
    src = (
        "from application_sdk.credentials import CredentialRef\n"
        "class Ctx:\n"
        "    @classmethod\n"
        "    def from_workflow_args(cls, args):\n        return cls()\n"
        "def run(args):\n"
        "    Ctx.from_workflow_args(args)\n"
        "    return CredentialRef.from_workflow_args(args)\n"
    )
    assert _b001_methods(tmp_path, {"app/main.py": src}, "app/main.py") == [
        "from_workflow_args:8"
    ]


# ── fixture manifest: untyped and module receivers (FND-4919, FND-6220) ───────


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
    root = _write_repo(
        tmp_path,
        {
            "pyproject.toml": _PYPROJECT,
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


# ── scoping and MRO edge cases (lens round 1 on #5578) ────────────────────────


def test_b001_two_bindings_of_the_same_app_class_agree(tmp_path: Path) -> None:
    src = (
        _SQL + "class C(SqlApp):\n    pass\n"
        "def run(input, flag):\n"
        "    x: C = C()\n"
        "    if flag:\n"
        "        x = C()\n"
        "    return x._resolve_output_path(input)\n"
    )
    assert _b001_methods(tmp_path, {"app/main.py": src}, "app/main.py") == [
        "_resolve_output_path:8"
    ]


def test_b001_follows_c3_order_through_a_shared_base(tmp_path: Path) -> None:
    # MRO of C is C, L, R, Root, SqlApp: SqlApp's method runs.
    src = (
        _SQL + "class Root:\n    pass\n"
        "class L(Root):\n    pass\n"
        "class R(Root, SqlApp):\n    pass\n"
        "class C(L, R):\n"
        "    def run(self, input):\n"
        "        return self._resolve_output_path(input)\n"
    )
    assert _b001_methods(tmp_path, {"app/main.py": src}, "app/main.py") == [
        "_resolve_output_path:10"
    ]


def test_b001_app_override_earlier_in_c3_order_wins(tmp_path: Path) -> None:
    # MRO: C, IncrementalSqlMetadataExtractor, SqlMetadataExtractor, Mixin,
    # BaseMetadataExtractor: the app's Mixin override runs.
    src = (
        "from application_sdk.templates import BaseMetadataExtractor\n"
        "from application_sdk.templates import IncrementalSqlMetadataExtractor\n"
        "class Mixin(BaseMetadataExtractor):\n"
        "    async def upload_to_atlan(self, input):\n        return None\n"
        "class C(IncrementalSqlMetadataExtractor, Mixin):\n"
        "    async def run(self, input):\n"
        "        return await self.upload_to_atlan(input)\n"
    )
    assert _b001_methods(tmp_path, {"app/main.py": src}, "app/main.py") == []


def test_b001_reads_decorators_and_defaults_in_the_enclosing_scope(
    tmp_path: Path,
) -> None:
    src = (
        "from application_sdk.infrastructure import StateStore\n"
        "from app.registry import store\n"
        "def decorate(x):\n    return lambda f: f\n"
        "@decorate(store.list_keys())\n"
        "def run(store: StateStore, keys=store.list_keys()):\n"
        "    return store.list_keys()\n"
    )
    assert _b001_methods(tmp_path, {"app/main.py": src}, "app/main.py") == [
        "list_keys:7"
    ]


def test_b001_counts_a_conditional_class_body_override(tmp_path: Path) -> None:
    src = (
        _SQL + "import os\n"
        "class C(SqlApp):\n"
        "    if os.environ.get('X'):\n"
        "        def _resolve_output_path(self, input):\n            return ''\n"
        "    def run(self, input):\n"
        "        return self._resolve_output_path(input)\n"
    )
    assert _b001_methods(tmp_path, {"app/main.py": src}, "app/main.py") == []


def test_b001_function_local_import_is_not_visible_elsewhere(tmp_path: Path) -> None:
    src = (
        "from __future__ import annotations\n"
        "def helper():\n"
        "    from application_sdk.infrastructure import StateStore\n"
        "    return StateStore\n"
        "async def run(store: StateStore):\n"
        "    return await store.list_keys()\n"
    )
    assert _b001_methods(tmp_path, {"app/main.py": src}, "app/main.py") == []


def test_b001_function_local_import_types_its_own_function(tmp_path: Path) -> None:
    src = (
        "async def run():\n"
        "    from application_sdk.infrastructure import get_infrastructure\n"
        "    return await get_infrastructure().state_store.list_keys()\n"
    )
    assert _b001_methods(tmp_path, {"app/main.py": src}, "app/main.py") == [
        "list_keys:3"
    ]
