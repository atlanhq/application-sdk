"""Unit tests for Temporal workflow utilities."""

from __future__ import annotations

from collections.abc import Mapping
from typing import ClassVar

import pytest

from application_sdk.app.base import App
from application_sdk.app.registry import AppRegistry
from application_sdk.contracts.base import Input, Output
from application_sdk.execution._temporal.workflows import get_all_app_workflows


class _WfInput(Input):
    value: str = ""


class _WfOutput(Output):
    result: str = ""


class _WfInput2(Input):
    value: str = ""


class _WfOutput2(Output):
    result: str = ""


class TestGetAllAppWorkflows:
    """Tests for get_all_app_workflows()."""

    def test_empty_when_no_apps_registered(self) -> None:
        workflows = get_all_app_workflows()
        assert workflows == []

    def test_returns_temporal_workflow_class_for_registered_app(self) -> None:
        class AlphaApp(App):
            async def run(self, input: _WfInput) -> _WfOutput:
                return _WfOutput()

        workflows = get_all_app_workflows()
        assert len(workflows) == 1
        # The returned class should be a Temporal workflow definition
        assert hasattr(workflows[0], "__temporal_workflow_definition")

    def test_returns_all_registered_apps(self) -> None:
        class BetaApp(App):
            async def run(self, input: _WfInput) -> _WfOutput:
                return _WfOutput()

        class GammaApp(App):
            async def run(self, input: _WfInput) -> _WfOutput:
                return _WfOutput()

        workflows = get_all_app_workflows()
        # Two apps, one entry point each → two workflow classes
        assert len(workflows) == 2

    def test_returns_class_not_metadata(self) -> None:
        class DeltaApp(App):
            async def run(self, input: _WfInput) -> _WfOutput:
                return _WfOutput()

        workflows = get_all_app_workflows()
        for item in workflows:
            assert isinstance(item, type), f"Expected type, got {type(item)}"

    def test_returns_list_type(self) -> None:
        workflows = get_all_app_workflows()
        assert isinstance(workflows, list)

    def test_generated_workflow_has_correct_name(self) -> None:
        class EpsilonApp(App):
            async def run(self, input: _WfInput) -> _WfOutput:
                return _WfOutput()

        workflows = get_all_app_workflows()
        assert len(workflows) == 1
        defn = getattr(workflows[0], "__temporal_workflow_definition")
        # Implicit single-entry-point uses just the app name (no colon)
        assert defn.name == "epsilon-app"

    def test_multi_entrypoint_app_returns_multiple_workflow_classes(self) -> None:
        from application_sdk.app.entrypoint import entrypoint

        # Use module-level types — locally-defined dataclasses can't be resolved
        # by get_type_hints() because 'from __future__ import annotations' is active.
        class MultiApp(App):
            @entrypoint
            async def extract_data(self, input: _WfInput) -> _WfOutput:
                return _WfOutput()

            @entrypoint
            async def mine_queries(self, input: _WfInput2) -> _WfOutput2:
                return _WfOutput2()

        workflows = get_all_app_workflows()
        assert len(workflows) == 2
        names = {getattr(wf, "__temporal_workflow_definition").name for wf in workflows}
        assert "multi-app:extract-data" in names
        assert "multi-app:mine-queries" in names

    def test_rejects_duplicate_workflow_types_across_apps(self) -> None:
        from application_sdk.app.entrypoint import (
            EntryPointDeclarationError,
            entrypoint,
        )

        class FirstApp(App):
            legacy_workflow_types: ClassVar[Mapping[str, str]] = {
                "SharedWorkflow": "extract"
            }

            @entrypoint
            async def extract(self, input: _WfInput) -> _WfOutput:
                return _WfOutput()

        class SecondApp(App):
            legacy_workflow_types: ClassVar[Mapping[str, str]] = {
                "SharedWorkflow": "extract"
            }

            @entrypoint
            async def extract(self, input: _WfInput) -> _WfOutput:
                return _WfOutput()

        with pytest.raises(EntryPointDeclarationError, match="SharedWorkflow"):
            get_all_app_workflows()

    def test_rejects_generated_class_collision_across_apps_in_same_module(self) -> None:
        from application_sdk.app.entrypoint import (
            EntryPointDeclarationError,
            entrypoint,
        )

        class ColonApp(App):
            legacy_workflow_types: ClassVar[Mapping[str, str]] = {
                "shared:type": "extract"
            }

            @entrypoint
            async def extract(self, input: _WfInput) -> _WfOutput:
                return _WfOutput()

        class HyphenApp(App):
            legacy_workflow_types: ClassVar[Mapping[str, str]] = {
                "shared-type": "extract"
            }

            @entrypoint
            async def extract(self, input: _WfInput) -> _WfOutput:
                return _WfOutput()

        with pytest.raises(EntryPointDeclarationError, match="_Workflow_shared_type"):
            get_all_app_workflows()

    def test_rejects_sdk_reserved_sdr_workflow_type(self) -> None:
        from application_sdk.app.entrypoint import (
            EntryPointDeclarationError,
            entrypoint,
        )

        class ReservedApp(App):
            legacy_workflow_types: ClassVar[Mapping[str, str]] = {
                "sdr:test_auth": "extract"
            }

            @entrypoint
            async def extract(self, input: _WfInput) -> _WfOutput:
                return _WfOutput()

        with pytest.raises(EntryPointDeclarationError, match="reserved"):
            get_all_app_workflows()

    def test_rejects_sdk_reserved_store_assert_workflow_type(self) -> None:
        from application_sdk.app.entrypoint import (
            EntryPointDeclarationError,
            entrypoint,
        )

        class ReservedApp(App):
            legacy_workflow_types: ClassVar[Mapping[str, str]] = {
                "sdk:store-assert": "extract"
            }

            @entrypoint
            async def extract(self, input: _WfInput) -> _WfOutput:
                return _WfOutput()

        with pytest.raises(EntryPointDeclarationError, match="SDK built-in"):
            get_all_app_workflows()

    def test_post_definition_alias_assignment_fails_at_worker_startup(self) -> None:
        """A declaration written after class definition never registered — the
        worker must refuse to start rather than boot without the alias (the
        caller would otherwise get the exact CNCT-199 open-until-timeout run)."""
        from application_sdk.app.entrypoint import (
            EntryPointDeclarationError,
            entrypoint,
        )

        class LateDeclarationApp(App):
            @entrypoint
            async def extract(self, input: _WfInput) -> _WfOutput:
                return _WfOutput()

        LateDeclarationApp.legacy_workflow_types = {"LateWorkflow": "extract"}

        with pytest.raises(EntryPointDeclarationError, match="class body"):
            get_all_app_workflows()

    def test_in_place_alias_mutation_fails_at_worker_startup(self) -> None:
        """Mutating the declared dict after registration diverges from the
        recorded snapshot; the worker refuses to start on the stale index."""
        from application_sdk.app.entrypoint import (
            EntryPointDeclarationError,
            entrypoint,
        )

        class MutatedDeclarationApp(App):
            legacy_workflow_types: ClassVar[Mapping[str, str]] = {
                "MutatedWorkflow": "extract"
            }

            @entrypoint
            async def extract(self, input: _WfInput) -> _WfOutput:
                return _WfOutput()

        MutatedDeclarationApp.legacy_workflow_types["SneakedIn"] = "extract"

        with pytest.raises(EntryPointDeclarationError, match="class body"):
            get_all_app_workflows()


class TestGenerateWorkflowClassBehaviour:
    """Tests for generate_workflow_class() — runtime behaviour and idempotency."""

    def setup_method(self) -> None:
        # Clear the cache so tests are independent
        from application_sdk.execution._temporal.app_workflow import (
            _workflow_class_cache,
        )

        _workflow_class_cache.clear()

    def teardown_method(self) -> None:
        from application_sdk.execution._temporal.app_workflow import (
            _workflow_class_cache,
        )

        _workflow_class_cache.clear()

    def test_generate_is_idempotent(self) -> None:
        """Calling generate_workflow_class twice returns the same class object."""
        from application_sdk.execution._temporal.app_workflow import (
            generate_workflow_class,
        )

        class IdempotentApp(App):
            async def run(self, input: _WfInput) -> _WfOutput:
                return _WfOutput()

        meta = AppRegistry.get_instance().get("idempotent-app")
        ep = meta.entry_points["run"]
        cls1 = generate_workflow_class(IdempotentApp, ep)
        cls2 = generate_workflow_class(IdempotentApp, ep)
        assert cls1 is cls2

    def test_generated_class_has_temporal_workflow_definition(self) -> None:
        """Generated class carries Temporal's __temporal_workflow_definition."""
        from application_sdk.execution._temporal.app_workflow import (
            generate_workflow_class,
        )

        class WfDefnApp(App):
            async def run(self, input: _WfInput) -> _WfOutput:
                return _WfOutput()

        meta = AppRegistry.get_instance().get("wf-defn-app")
        ep = meta.entry_points["run"]
        wf_cls = generate_workflow_class(WfDefnApp, ep)
        assert hasattr(wf_cls, "__temporal_workflow_definition")

    def test_generated_class_registered_in_source_module(self) -> None:
        """Generated class is injected into the app's source module namespace."""
        import sys

        from application_sdk.execution._temporal.app_workflow import (
            generate_workflow_class,
        )

        class ModuleInjectedApp(App):
            async def run(self, input: _WfInput) -> _WfOutput:
                return _WfOutput()

        meta = AppRegistry.get_instance().get("module-injected-app")
        ep = meta.entry_points["run"]
        wf_cls = generate_workflow_class(ModuleInjectedApp, ep)
        src_module = sys.modules.get(ModuleInjectedApp.__module__)
        assert src_module is not None
        assert getattr(src_module, wf_cls.__name__, None) is wf_cls

    def test_different_entry_points_produce_different_classes(self) -> None:
        """Each entry point on a multi-EP app gets its own distinct class."""
        from application_sdk.app.entrypoint import entrypoint
        from application_sdk.execution._temporal.app_workflow import (
            generate_workflow_class,
        )

        class TwoEpApp(App):
            @entrypoint
            async def step_one(self, input: _WfInput) -> _WfOutput:
                return _WfOutput()

            @entrypoint
            async def step_two(self, input: _WfInput2) -> _WfOutput2:
                return _WfOutput2()

        meta = AppRegistry.get_instance().get("two-ep-app")
        ep1 = meta.entry_points["step-one"]
        ep2 = meta.entry_points["step-two"]
        cls1 = generate_workflow_class(TwoEpApp, ep1)
        cls2 = generate_workflow_class(TwoEpApp, ep2)
        assert cls1 is not cls2
        defn1 = getattr(cls1, "__temporal_workflow_definition")
        defn2 = getattr(cls2, "__temporal_workflow_definition")
        assert defn1.name == "two-ep-app:step-one"
        assert defn2.name == "two-ep-app:step-two"
