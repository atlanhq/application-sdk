"""Two things claiming one registry name fail at class definition.

Tasks dispatch by name and apps resolve by name, so a second claimant used to
replace the first silently: the alphabetically-last ``@task`` or the
last-imported ``App`` won, and calls meant for the other ran it.
"""

from __future__ import annotations

import importlib.util
import sys
import textwrap
import threading
import time
from dataclasses import dataclass
from pathlib import Path

import pytest

from application_sdk.app import App, task
from application_sdk.app.registry import (
    AppNotRegisteredError,
    AppRegistry,
    AppVersionAlreadyRegisteredError,
    TaskRegistry,
)
from application_sdk.app.task import TaskDeclarationError
from application_sdk.contracts.base import Input, Output


@dataclass
class _In(Input):
    value: str = ""


@dataclass
class _Out(Output):
    result: str = ""


def _registered(name: str) -> bool:
    try:
        AppRegistry.get_instance().get(name)
    except AppNotRegisteredError:
        return False
    return True


# =============================================================================
# Task names
# =============================================================================


class TestDuplicateTaskName:
    def test_two_methods_sharing_a_task_name_raise_naming_both(self) -> None:
        with pytest.raises(TaskDeclarationError) as exc_info:

            class DupTaskApp(App):
                @task(name="work")
                async def a(self, input: _In) -> _Out:
                    return _Out(result="a")

                @task(name="work")
                async def b(self, input: _In) -> _Out:
                    return _Out(result="b")

                async def run(self, input: _In) -> _Out:
                    return _Out()

        message = str(exc_info.value)
        assert "'work'" in message
        assert "DupTaskApp.a" in message
        assert "DupTaskApp.b" in message

    def test_rejected_class_registers_neither_the_app_nor_its_tasks(self) -> None:
        with pytest.raises(TaskDeclarationError):

            class HalfRegisteredApp(App):
                @task(name="work")
                async def a(self, input: _In) -> _Out:
                    return _Out()

                @task(name="work")
                async def b(self, input: _In) -> _Out:
                    return _Out()

                async def run(self, input: _In) -> _Out:
                    return _Out()

        assert not _registered("half-registered-app")
        assert (
            TaskRegistry.get_instance().get_tasks_for_app("half-registered-app") == []
        )

    def test_task_named_like_a_framework_task_raises_naming_both(self) -> None:
        with pytest.raises(TaskDeclarationError) as exc_info:

            class ShadowUploadApp(App):
                @task(name="upload")
                async def push(self, input: _In) -> _Out:
                    return _Out()

                async def run(self, input: _In) -> _Out:
                    return _Out()

        message = str(exc_info.value)
        assert "'upload'" in message
        assert "ShadowUploadApp.push" in message
        assert "application_sdk.app.base.App.upload" in message

    def test_overriding_an_inherited_task_under_its_own_name_is_legal(self) -> None:
        class ParentTaskApp(App):
            @task
            async def work(self, input: _In) -> _Out:
                return _Out(result="parent")

            async def run(self, input: _In) -> _Out:
                return _Out()

        class ChildTaskApp(ParentTaskApp):
            name = "child-task-app"

            @task
            async def work(self, input: _In) -> _Out:
                return _Out(result="child")

        registered = TaskRegistry.get_instance().get("child-task-app", "work")
        assert registered.func is ChildTaskApp.__dict__["work"]._task_metadata.func

    def test_one_function_bound_to_two_attributes_is_legal(self) -> None:
        class AliasTaskApp(App):
            @task
            async def work(self, input: _In) -> _Out:
                return _Out()

            work_alias = work

            async def run(self, input: _In) -> _Out:
                return _Out()

        assert TaskRegistry.get_instance().get("alias-task-app", "work") is not None


# =============================================================================
# App names
# =============================================================================


def _define_app_in(module: str, qualname: str = "ClaimedApp") -> type[App]:
    """Define an App named ``claimed`` as if its class statement lived in ``module``."""

    async def run(self: App, input: _In) -> _Out:
        return _Out()

    return type(
        "ClaimedApp",
        (App,),
        {
            "__module__": module,
            "__qualname__": qualname,
            "name": "claimed",
            "run": run,
        },
    )


class TestDuplicateAppName:
    def test_second_class_claiming_a_name_raises_naming_both_module_paths(
        self,
    ) -> None:
        first = _define_app_in("connector_one.app")

        with pytest.raises(AppVersionAlreadyRegisteredError) as exc_info:
            _define_app_in("connector_two.app")

        message = str(exc_info.value)
        assert "connector_one.app.ClaimedApp" in message
        assert "connector_two.app.ClaimedApp" in message
        assert AppRegistry.get_instance().get("claimed").app_cls is first

    def test_second_class_does_not_overwrite_the_first_ones_tasks(self) -> None:
        class OwnerApp(App):
            name = "task-owner"

            @task
            async def work(self, input: _In) -> _Out:
                return _Out(result="owner")

            async def run(self, input: _In) -> _Out:
                return _Out()

        with pytest.raises(AppVersionAlreadyRegisteredError):

            class SquatterApp(App):
                name = "task-owner"

                @task
                async def work(self, input: _In) -> _Out:
                    return _Out(result="squatter")

                async def run(self, input: _In) -> _Out:
                    return _Out()

        registered = TaskRegistry.get_instance().get("task-owner", "work")
        assert registered.func is OwnerApp.__dict__["work"]._task_metadata.func

    def test_a_different_version_of_the_name_is_not_a_collision(self) -> None:
        _define_app_in("connector_one.app")

        async def run(self: App, input: _In) -> _Out:
            return _Out()

        type(
            "ClaimedApp",
            (App,),
            {
                "__module__": "connector_two.app",
                "name": "claimed",
                "version": "9.9.9",
                "run": run,
            },
        )

        assert AppRegistry.get_instance().get("claimed", "9.9.9") is not None

    def test_redefining_the_same_class_re_registers_it(self) -> None:
        first = _define_app_in("connector_one.app")
        second = _define_app_in("connector_one.app")

        assert first is not second
        assert AppRegistry.get_instance().get("claimed").app_cls is second

    def test_one_source_file_imported_under_two_module_names_re_registers(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A script run as ``__main__`` and also imported by package name."""
        source = tmp_path / "dual_import_app.py"
        source.write_text(
            textwrap.dedent(
                """
                from application_sdk.app import App
                from tests.unit.app.test_duplicate_registration import _In, _Out


                class DualImportApp(App):
                    async def run(self, input: _In) -> _Out:
                        return _Out()
                """
            )
        )

        classes = []
        for module_name in ("dual_import_app", "pkg_alias.dual_import_app"):
            spec = importlib.util.spec_from_file_location(module_name, source)
            assert spec is not None and spec.loader is not None
            module = importlib.util.module_from_spec(spec)
            monkeypatch.setitem(sys.modules, module_name, module)
            spec.loader.exec_module(module)
            classes.append(module.DualImportApp)

        assert classes[0] is not classes[1]
        assert AppRegistry.get_instance().get("dual-import-app").app_cls is classes[1]

    def test_two_same_named_class_statements_in_one_module_collide(self) -> None:
        """Same module and qualname, but two statements: not a re-definition."""

        class TwinApp(App):
            name = "twin"

            async def run(self, input: _In) -> _Out:
                return _Out(result="first")

        first = TwinApp

        with pytest.raises(AppVersionAlreadyRegisteredError):

            class TwinApp(App):
                name = "twin"

                async def run(self, input: _In) -> _Out:
                    return _Out(result="second")

        assert AppRegistry.get_instance().get("twin").app_cls is first

    def test_another_version_declaring_the_same_task_differently_raises(
        self,
    ) -> None:
        """Tasks are keyed by app name only, so v2's ``work`` would replace v1's."""

        class VersionOneApp(App):
            name = "versioned"
            version = "1.0.0"

            @task
            async def work(self, input: _In) -> _Out:
                return _Out(result="v1")

            async def run(self, input: _In) -> _Out:
                return _Out()

        with pytest.raises(TaskDeclarationError) as exc_info:

            class VersionTwoApp(App):
                name = "versioned"
                version = "2.0.0"

                @task
                async def work(self, input: _In) -> _Out:
                    return _Out(result="v2")

                async def run(self, input: _In) -> _Out:
                    return _Out()

        message = str(exc_info.value)
        assert "['work']" in message
        assert "VersionOneApp" in message
        assert "VersionTwoApp" in message
        registered = TaskRegistry.get_instance().get("versioned", "work")
        assert registered.func is VersionOneApp.__dict__["work"]._task_metadata.func

    def test_concurrent_claims_on_one_name_let_exactly_one_class_through(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The duplicate check and the registration are one atomic step.

        ``list_all`` (the check's read) stalls so the second thread arrives
        while the first is between checking and registering. Without a lock
        both would see an empty registry and both classes would register.
        """
        registry = AppRegistry.get_instance()
        real_list_all = registry.list_all
        first_checking = threading.Event()

        def slow_list_all() -> list:
            result = real_list_all()
            first_checking.set()
            time.sleep(0.3)
            return result

        monkeypatch.setattr(registry, "list_all", slow_list_all)

        outcomes: dict[str, BaseException | None] = {}

        def claim(module: str) -> None:
            try:
                _define_app_in(module)
            except BaseException as exc:  # noqa: BLE001 — recorded for the assert
                outcomes[module] = exc
            else:
                outcomes[module] = None

        first = threading.Thread(target=claim, args=("connector_one.app",))
        second = threading.Thread(target=claim, args=("connector_two.app",))
        first.start()
        assert first_checking.wait(timeout=10)
        second.start()
        first.join(timeout=10)
        second.join(timeout=10)

        assert outcomes["connector_one.app"] is None
        assert isinstance(
            outcomes["connector_two.app"], AppVersionAlreadyRegisteredError
        )
