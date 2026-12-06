"""Unit tests for tools/migrate_v3/rewrite_imports.py.

Each test feeds a snippet of v2 source through ``rewrite_file_source`` and
asserts that the output contains the expected v3 import (and optionally a
TODO comment).  The original source is never written to disk.
"""

from __future__ import annotations

import textwrap
from pathlib import Path

import libcst as cst
import pytest

from tools.migrate_v3.import_mapping import MODULE_MAP, SYMBOL_MAP
from tools.migrate_v3.rewrite_imports import (
    UnrewritableFileError,
    V3ImportRewriter,
    main,
    rewrite_file,
    rewrite_internal_imports,
    rewrite_path,
)

# ---------------------------------------------------------------------------
# Helper
# ---------------------------------------------------------------------------


def rewrite(source: str) -> tuple[str, list[str]]:
    """
    Apply V3ImportRewriter to *source* and return (new_source, changes).

    Strips leading/trailing whitespace from *source* before parsing so that
    test strings written with ``textwrap.dedent`` work cleanly.
    """
    source = textwrap.dedent(source).strip() + "\n"
    tree = cst.parse_module(source)
    rewriter = V3ImportRewriter()
    new_tree = tree.visit(rewriter)
    return new_tree.code, rewriter.changes


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


class TestSimpleSymbolRename:
    """Single-symbol imports whose symbol name changes."""

    def test_activity_statistics_renamed(self):
        src = "from application_sdk.activities.common.models import ActivityStatistics"
        out, changes = rewrite(src)
        assert "from application_sdk.common.models import TaskStatistics" in out
        assert any("ActivityStatistics" in c for c in changes)

    def test_activity_result_renamed(self):
        src = "from application_sdk.activities.common.models import ActivityResult"
        out, changes = rewrite(src)
        assert "from application_sdk.common.models import TaskResult" in out
        # TaskResult is itself deprecated, so the rewrite carries a TODO to replace it.
        assert "# TODO(upgrade-v3): TaskResult is deprecated" in out

    def test_handler_interface_renamed(self):
        src = "from application_sdk.handlers import HandlerInterface"
        out, changes = rewrite(src)
        assert "from application_sdk.handler import Handler" in out
        assert "HandlerInterface" not in out

    def test_base_handler_renamed(self):
        src = "from application_sdk.handlers.base import BaseHandler"
        out, changes = rewrite(src)
        assert "from application_sdk.handler.base import DefaultHandler" in out

    def test_mock_credential_store(self):
        src = "from application_sdk.test_utils.credentials import MockCredentialStore"
        out, changes = rewrite(src)
        assert "from application_sdk.testing import MockCredentialStore" in out


class TestModulePathChange:
    """Imports where only the module path changes (symbol name unchanged)."""

    def test_interceptors_models(self):
        src = "from application_sdk.interceptors.models import WorkflowEvent"
        out, changes = rewrite(src)
        assert "from application_sdk.contracts.events import WorkflowEvent" in out

    def test_interceptors_events(self):
        src = "from application_sdk.interceptors.events import EventInterceptor"
        out, changes = rewrite(src)
        # Interceptors are auto-registered by create_worker(); the rewriter keeps
        # the module path unchanged and emits a structural TODO to remove the import.
        assert "from application_sdk.interceptors.events import EventInterceptor" in out
        assert "# TODO(upgrade-v3): Remove this import" in out

    def test_clients_temporal(self):
        src = "from application_sdk.clients.temporal import TemporalWorkflowClient"
        out, changes = rewrite(src)
        assert "from application_sdk.execution import TemporalWorkflowClient" in out

    def test_test_utils_scale_data_generator(self):
        src = "from application_sdk.test_utils.scale_data_generator import ScaleDataGenerator"
        out, changes = rewrite(src)
        assert (
            "from application_sdk.testing.scale_data_generator import ScaleDataGenerator"
            in out
        )


class TestMultipleSymbols:
    """from X import Y, Z — multiple symbols in one statement."""

    def test_both_activity_models_renamed(self):
        src = "from application_sdk.activities.common.models import ActivityStatistics, ActivityResult"
        out, changes = rewrite(src)
        assert (
            "from application_sdk.common.models import TaskStatistics, TaskResult"
            in out
        )

    def test_multi_same_new_module(self):
        # Both symbols map to application_sdk.testing (unchanged names)
        src = "from application_sdk.test_utils import MockStateStore, MockSecretStore"
        out, changes = rewrite(src)
        assert (
            "from application_sdk.testing import MockStateStore, MockSecretStore" in out
        )


def _symbols_by_module() -> dict[str, list[str]]:
    """Every SYMBOL_MAP symbol, grouped by its v2 module."""
    grouped: dict[str, list[str]] = {}
    for module, symbol in SYMBOL_MAP:
        grouped.setdefault(module, []).append(symbol)
    return grouped


# Each v2 module whose symbols land in more than one v3 module, with one
# unmapped name that falls back to MODULE_MAP: the imports that split.
_SPLIT_IMPORTS = sorted(
    (module, [*symbols, "UnmappedThing"])
    for module, symbols in _symbols_by_module().items()
    if module in MODULE_MAP
    and len(
        {SYMBOL_MAP[(module, s)].new_module for s in symbols} | {MODULE_MAP[module][0]}
    )
    > 1
)


class TestSplitAcrossModules:
    """from X import Y, Z where Y and Z map to different v3 modules: one
    import per module, and no name is dropped."""

    def test_two_modules_keep_both_names(self) -> None:
        src = """
            from application_sdk.activities.common.utils import auto_heartbeater, get_workflow_id

            _ = get_workflow_id
        """
        out, changes = rewrite(src)
        assert "from application_sdk.app import task\n" in out
        assert "from application_sdk.execution import get_workflow_id\n" in out
        # Each import sits under its own TODO, and nothing says "split".
        assert out.count("# TODO(upgrade-v3)") == 2
        assert "Split this import" not in out
        assert len(changes) == 2
        # Before the fix get_workflow_id was dropped: NameError here.
        bound = _exec_in_stub_namespace(out)
        assert {"task", "get_workflow_id"} <= bound.keys()

    def test_parenthesized_keeps_alias_comments(self) -> None:
        src = """
            from application_sdk.handlers.sql import (
                BaseSQLHandler,  # the base
                SomethingElse,  # keep me
            )  # pragma: no cover
        """
        out, _ = rewrite(src)
        assert out == (
            "# TODO(upgrade-v3): BaseSQLHandler removed — SQL logic absorbed into "
            "SqlApp. Change handler base class to Handler and move SQL class attr...\n"
            "from application_sdk.handler import (\n"
            "    Handler,  # the base\n"
            ")  # pragma: no cover\n"
            "# TODO(upgrade-v3): SQL handler logic absorbed into SqlApp. See "
            "migration guide Step 4.\n"
            "from application_sdk.templates import (\n"
            "    SomethingElse,  # keep me\n"
            ")  # pragma: no cover\n"
        )

    def test_trailing_comment_kept_on_each_line(self) -> None:
        src = "from application_sdk.activities.common.utils import auto_heartbeater, build_output_path  # noqa: F401"
        out, _ = rewrite(src)
        assert "from application_sdk.app import task  # noqa: F401\n" in out
        assert (
            "from application_sdk.execution import build_output_path  # noqa: F401\n"
            in out
        )

    def test_shared_line_stays_joined(self) -> None:
        src = """
            def f():
                from application_sdk.activities.common.utils import auto_heartbeater, build_output_path; x = 1
        """
        out, _ = rewrite(src)
        assert (
            "    from application_sdk.app import task; "
            "from application_sdk.execution import build_output_path; x = 1\n"
        ) in out
        compile(out, "<rewritten>", "exec")

    def test_shared_line_keeps_every_todo(self) -> None:
        src = "from application_sdk.activities.common.utils import auto_heartbeater, get_workflow_id; f()"
        out, _ = rewrite(src)
        todo_lines = [line for line in out.splitlines() if line.startswith("# TODO")]
        assert len(todo_lines) == 2
        assert "@auto_heartbeater is removed" in todo_lines[0]
        assert "get_workflow_id has no public v3 import" in todo_lines[1]
        twice, changes = rewrite(out)
        assert twice == out
        assert changes == []

    def test_one_line_suite_gets_its_todos(self) -> None:
        src = """
            def f(): from application_sdk.handlers.sql import BaseSQLHandler, SomethingElse
            x = 1
        """
        out, _ = rewrite(src)
        assert out == (
            "def f():\n"
            "    # TODO(upgrade-v3): BaseSQLHandler removed — SQL logic absorbed into "
            "SqlApp. Change handler base class to Handler and move SQL class attr...\n"
            "    from application_sdk.handler import Handler\n"
            "    # TODO(upgrade-v3): SQL handler logic absorbed into SqlApp. See "
            "migration guide Step 4.\n"
            "    from application_sdk.templates import SomethingElse\n"
            # The TODO does not leak onto the next statement.
            "x = 1\n"
        )
        twice, changes = rewrite(out)
        assert twice == out
        assert changes == []

    @pytest.mark.parametrize(
        "src",
        [
            "def f(): from application_sdk.interceptors.events import EventInterceptor; y = 2\nx = 1",
            "def f(): import application_sdk.workflows\nx = 1",
        ],
        ids=["self-mapped", "removed-module"],
    )
    def test_one_line_suite_todo_does_not_leak(self, src: str) -> None:
        out, _ = rewrite(src)
        lines = out.splitlines()
        assert lines[0] == "def f():"
        assert lines[1].startswith("    # TODO(upgrade-v3)")
        assert lines[-1] == "x = 1"
        assert out.count("# TODO(upgrade-v3)") == 1
        twice, changes = rewrite(out)
        assert twice == out
        assert changes == []

    @pytest.mark.parametrize(
        ("module", "symbols"), _SPLIT_IMPORTS, ids=[m for m, _ in _SPLIT_IMPORTS]
    )
    def test_every_split_binds_every_name(
        self, module: str, symbols: list[str]
    ) -> None:
        names = ", ".join(symbols)
        once, _ = rewrite(f"from {module} import {names}")
        bound = _exec_in_stub_namespace(once)
        for symbol in symbols:
            target = SYMBOL_MAP.get((module, symbol))
            new_symbol = target.new_symbol if target and target.new_symbol else symbol
            # A pure rename binds New as Old when its uses are not renamed.
            assert new_symbol in bound or symbol in bound, (symbol, once)
        twice, changes = rewrite(once)
        assert twice == once
        assert changes == []

    def test_split_imports_cover_the_issue_modules(self) -> None:
        # Control: the parametrization is not empty and includes the
        # modules the issue named.
        modules = {m for m, _ in _SPLIT_IMPORTS}
        assert {
            "application_sdk.handlers.sql",
            "application_sdk.activities.common.utils",
        } <= modules


class TestAliasedImport:
    """from X import Y as Z — alias must be preserved."""

    def test_symbol_rename_preserves_alias(self):
        src = "from application_sdk.activities.common.models import ActivityStatistics as AS"
        out, changes = rewrite(src)
        # Symbol renamed to TaskStatistics but alias kept
        assert "import TaskStatistics as AS" in out

    def test_module_only_change_preserves_alias(self):
        src = "from application_sdk.handlers import HandlerInterface as HI"
        out, changes = rewrite(src)
        assert "from application_sdk.handler import Handler as HI" in out


class TestStructuralImports:
    """Imports that require structural work should emit TODO comments."""

    def test_workflow_interface_gets_todo(self):
        src = "from application_sdk.workflows import WorkflowInterface"
        out, changes = rewrite(src)
        assert "from application_sdk.app import App" in out
        assert "# TODO(upgrade-v3):" in out

    def test_sql_workflow_gets_todo(self):
        src = "from application_sdk.workflows.metadata_extraction.sql import BaseSQLMetadataExtractionWorkflow"
        out, changes = rewrite(src)
        assert "from application_sdk.templates import SqlApp" in out
        assert "# TODO(upgrade-v3):" in out

    def test_incremental_workflow_lands_on_sql_app(self):
        src = (
            "from application_sdk.workflows.metadata_extraction.incremental_sql "
            "import IncrementalSQLMetadataExtractionWorkflow"
        )
        out, changes = rewrite(src)
        assert "from application_sdk.templates import SqlApp" in out
        assert "IncrementalSqlMetadataExtractor" not in out

    def test_activities_interface_gets_todo(self):
        src = "from application_sdk.activities import ActivitiesInterface"
        out, changes = rewrite(src)
        assert "from application_sdk.app import App" in out
        assert "# TODO(upgrade-v3):" in out

    def test_auto_heartbeater_gets_todo(self):
        src = "from application_sdk.activities.common.utils import auto_heartbeater"
        out, changes = rewrite(src)
        assert "# TODO(upgrade-v3):" in out
        # Structural — removed decorator, replaced by @task built-in
        assert any("auto_heartbeater" in c for c in changes)

    def test_build_output_path_lands_on_public_execution(self):
        src = "from application_sdk.activities.common.utils import build_output_path"
        out, _ = rewrite(src)
        assert "from application_sdk.execution import build_output_path" in out
        assert "_temporal" not in out
        assert "TODO(upgrade-v3)" not in out

    def test_get_object_store_prefix_lands_on_public_execution(self):
        src = "from application_sdk.activities.common.utils import get_object_store_prefix"
        out, _ = rewrite(src)
        assert "from application_sdk.execution import get_object_store_prefix" in out
        assert "_temporal" not in out

    @pytest.mark.parametrize(
        ("name", "replacement"),
        [
            ("get_workflow_id", "input.workflow_id"),
            ("get_workflow_run_id", "self.run_id"),
        ],
    )
    def test_workflow_id_getters_get_todo_not_private_import(self, name, replacement):
        src = f"from application_sdk.activities.common.utils import {name}"
        out, _ = rewrite(src)
        assert "_temporal" not in out
        todo = next(
            line for line in out.splitlines() if line.startswith("# TODO(upgrade-v3):")
        )
        assert replacement in todo

    def test_lock_management_does_not_land_on_private_module(self):
        src = "from application_sdk.activities.lock_management import acquire_distributed_lock"
        out, _ = rewrite(src)
        assert "_temporal" not in out
        assert "# TODO(upgrade-v3): Remove this import" in out

    def test_worker_gets_todo(self):
        src = "from application_sdk.worker import Worker"
        out, changes = rewrite(src)
        assert "from application_sdk.execution import create_worker" in out
        assert "# TODO(upgrade-v3):" in out


class TestNonDeprecatedImports:
    """Non-deprecated imports must be left completely unchanged."""

    def test_temporalio_untouched(self):
        src = "from temporalio import activity, workflow"
        out, changes = rewrite(src)
        assert out.strip() == src.strip()
        assert changes == []

    def test_stdlib_untouched(self):
        src = "from typing import Any, Dict"
        out, changes = rewrite(src)
        assert out.strip() == src.strip()
        assert changes == []

    def test_non_sdk_untouched(self):
        src = "from my_connector.utils import helper"
        out, changes = rewrite(src)
        assert out.strip() == src.strip()
        assert changes == []

    def test_v3_sdk_untouched(self):
        src = "from application_sdk.app import App, task"
        out, changes = rewrite(src)
        assert out.strip() == src.strip()
        assert changes == []


class TestFullFileRewrite:
    """Integration-style test: multi-import file preserves non-import code."""

    def test_mixed_file(self):
        src = """\
            import os
            from typing import Dict, Any

            from application_sdk.workflows import WorkflowInterface
            from application_sdk.activities import ActivitiesInterface
            from application_sdk.activities.common.models import ActivityStatistics
            from application_sdk.handlers import HandlerInterface

            APPLICATION_NAME = "my-connector"

            class MyWorkflow(WorkflowInterface):
                pass
        """
        out, changes = rewrite(src)
        # All four deprecated imports rewritten
        assert "from application_sdk.app import App" in out
        assert "from application_sdk.common.models import TaskStatistics" in out
        assert "from application_sdk.handler import Handler" in out
        # Non-import code preserved
        assert 'APPLICATION_NAME = "my-connector"' in out
        assert "class MyWorkflow" in out
        # os and typing untouched
        assert "import os" in out
        assert "from typing import Dict, Any" in out
        # Changes logged
        assert len(changes) >= 4


# ---------------------------------------------------------------------------
# Tests for rewrite_internal_imports()
# ---------------------------------------------------------------------------


class TestInternalImportRewriter:
    """Tests for rewrite_internal_imports() — fixes imports after dir consolidation."""

    def test_rewrites_module_path(self, tmp_path: Path) -> None:
        src = "from app.activities.metadata_extraction import MetadataExtractor\n"
        f = tmp_path / "test_foo.py"
        f.write_text(src, encoding="utf-8")
        mapping = {"app.activities.metadata_extraction": "app.metadata_extraction"}
        rewrite_internal_imports(tmp_path, mapping)
        result = f.read_text(encoding="utf-8")
        assert "from app.metadata_extraction import MetadataExtractor" in result

    def test_symbol_name_preserved(self, tmp_path: Path) -> None:
        src = "from app.activities.foo import FooActivities\n"
        f = tmp_path / "test.py"
        f.write_text(src, encoding="utf-8")
        mapping = {"app.activities.foo": "app.foo"}
        rewrite_internal_imports(tmp_path, mapping)
        result = f.read_text(encoding="utf-8")
        assert "from app.foo import FooActivities" in result

    def test_non_matching_import_unchanged(self, tmp_path: Path) -> None:
        src = "from app.utils import helper\n"
        f = tmp_path / "test.py"
        f.write_text(src, encoding="utf-8")
        mapping = {"app.activities.foo": "app.foo"}
        results = rewrite_internal_imports(tmp_path, mapping).changes
        assert results == {}
        assert f.read_text(encoding="utf-8") == src

    def test_multiple_files_in_directory(self, tmp_path: Path) -> None:
        mapping = {"app.activities.foo": "app.foo"}
        for i in range(3):
            f = tmp_path / f"test_{i}.py"
            f.write_text(f"from app.activities.foo import Foo{i}\n", encoding="utf-8")
        results = rewrite_internal_imports(tmp_path, mapping).changes
        assert len(results) == 3

    def test_empty_mapping_changes_nothing(self, tmp_path: Path) -> None:
        src = "from app.activities.foo import Foo\n"
        f = tmp_path / "test.py"
        f.write_text(src, encoding="utf-8")
        results = rewrite_internal_imports(tmp_path, {}).changes
        assert results == {}
        assert f.read_text(encoding="utf-8") == src

    def test_returns_change_descriptions(self, tmp_path: Path) -> None:
        src = "from app.activities.foo import Foo\n"
        f = tmp_path / "test.py"
        f.write_text(src, encoding="utf-8")
        mapping = {"app.activities.foo": "app.foo"}
        results = rewrite_internal_imports(tmp_path, mapping).changes
        assert f in results
        assert any("app.activities.foo" in c for c in results[f])
        assert any("app.foo" in c for c in results[f])

    def test_multiple_symbols_same_module(self, tmp_path: Path) -> None:
        src = "from app.activities.foo import Bar, Baz\n"
        f = tmp_path / "test.py"
        f.write_text(src, encoding="utf-8")
        mapping = {"app.activities.foo": "app.foo"}
        rewrite_internal_imports(tmp_path, mapping)
        result = f.read_text(encoding="utf-8")
        assert "from app.foo import Bar, Baz" in result

    def test_single_file_target(self, tmp_path: Path) -> None:
        src = "from app.activities.bar import BarClass\n"
        f = tmp_path / "test.py"
        f.write_text(src, encoding="utf-8")
        mapping = {"app.activities.bar": "app.bar"}
        results = rewrite_internal_imports(f, mapping).changes
        assert f in results
        assert "from app.bar import BarClass" in f.read_text(encoding="utf-8")


class TestRewritePathSkipsVirtualenv:
    """``rewrite_path`` on an app root must not parse or rewrite the synced
    ``.venv`` (FND-5729)."""

    _V2 = "from application_sdk.workflows import WorkflowInterface\n"

    def _app(self, tmp_path: Path) -> tuple[Path, Path]:
        app_file = tmp_path / "app" / "workflow.py"
        venv_file = (
            tmp_path / ".venv" / "lib" / "python3.11" / "site-packages" / "x" / "m.py"
        )
        for p in (app_file, venv_file):
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(self._V2, encoding="utf-8")
        return app_file, venv_file

    def test_rewrite_path_returns_no_venv_paths(self, tmp_path: Path) -> None:
        from tools.migrate_v3.rewrite_imports import rewrite_path

        app_file, venv_file = self._app(tmp_path)
        changed = rewrite_path(tmp_path, dry_run=True).changes
        assert app_file in changed  # control: the app's own v2 import is seen
        assert not [p for p in changed if ".venv" in p.relative_to(tmp_path).parts]

    def test_rewrite_path_leaves_venv_file_untouched(self, tmp_path: Path) -> None:
        from tools.migrate_v3.rewrite_imports import rewrite_path

        _, venv_file = self._app(tmp_path)
        rewrite_path(tmp_path)
        assert venv_file.read_text(encoding="utf-8") == self._V2

    def test_rewrite_internal_imports_skips_venv(self, tmp_path: Path) -> None:
        app_file = tmp_path / "tests" / "test_x.py"
        venv_file = tmp_path / ".venv" / "site-packages" / "x.py"
        for p in (app_file, venv_file):
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text("from app.activities.foo import bar\n", encoding="utf-8")
        changed = rewrite_internal_imports(
            tmp_path, {"app.activities.foo": "app.foo"}, dry_run=True
        ).changes
        assert list(changed) == [app_file]


# ---------------------------------------------------------------------------
# Uses of a renamed symbol
# ---------------------------------------------------------------------------


class _StubModule:
    """Stands in for any imported module: every attribute is a fresh class."""

    def __getattr__(self, name: str) -> type:
        return type(name, (), {})


def _stub_import(name, globals=None, locals=None, fromlist=(), level=0):
    return _StubModule()


def _exec_in_stub_namespace(source: str) -> dict[str, object]:
    """compile() and exec *source* with every import resolved to a stub.

    A name the module uses but no longer binds raises NameError.
    """
    code = compile(source, "<rewritten>", "exec")
    namespace: dict[str, object] = {
        "__builtins__": {**__builtins__, "__import__": _stub_import}
        if isinstance(__builtins__, dict)
        else {**vars(__builtins__), "__import__": _stub_import},
        "__name__": "rewritten",
    }
    exec(code, namespace)
    return namespace


class TestRenamedSymbolUses:
    """A pure rename rewrites the uses too, so the module still binds them."""

    @pytest.mark.parametrize(
        ("module", "old", "new"),
        [
            ("application_sdk.handlers.base", "BaseHandler", "DefaultHandler"),
            ("application_sdk.handlers", "HandlerInterface", "Handler"),
            (
                "application_sdk.activities.common.models",
                "ActivityStatistics",
                "TaskStatistics",
            ),
        ],
    )
    def test_uses_renamed_and_every_used_name_bound(
        self, module: str, old: str, new: str
    ) -> None:
        src = f"""
        from {module} import {old}

        class H({old}):
            def make(self) -> "H":
                return {old}()

        instance: {old} = H().make()
        """
        out, changes = rewrite(src)
        assert old not in out
        assert f"class H({new}):" in out
        assert f"return {new}()" in out
        assert any("renamed in place" in c for c in changes)
        namespace = _exec_in_stub_namespace(out)
        assert issubclass(namespace["H"], namespace[new])  # type: ignore[arg-type]

    def test_base_handler_use_in_a_v2_handler(self) -> None:
        src = """
        from application_sdk.handlers.base import BaseHandler

        class MyHandler(BaseHandler):
            pass
        """
        out, _ = rewrite(src)
        assert out == (
            "from application_sdk.handler.base import DefaultHandler\n\n"
            "class MyHandler(DefaultHandler):\n"
            "    pass\n"
        )
        _exec_in_stub_namespace(out)

    def test_local_shadowing_name_is_not_renamed(self) -> None:
        src = """
        from application_sdk.handlers.base import BaseHandler

        def f(BaseHandler):
            return BaseHandler

        class H(BaseHandler):
            pass
        """
        out, _ = rewrite(src)
        assert "def f(BaseHandler):\n    return BaseHandler" in out
        assert "class H(DefaultHandler):" in out
        _exec_in_stub_namespace(out)

    @pytest.mark.parametrize(
        "extra",
        [
            # The new name is already used: renaming could capture a use.
            "from application_sdk.handler.base import DefaultHandler\n",
            # Re-exported by name: renaming would break __all__.
            '__all__ = ["BaseHandler"]\n',
            # A string annotation is a use libcst cannot rename.
            'x: "BaseHandler"\n',
            # So is a compound one, which names the old symbol inside it.
            'x: "BaseHandler | None"\n',
            # A forward-reference string outside an annotation position, which
            # libcst's scope analysis does not see as a use at all.
            'MaybeHandler = "BaseHandler | None"\n',
            'Handlers = list["BaseHandler"]\n',
            # Rebound later: the uses are not all the import's.
            "if False:\n    BaseHandler = object\n",
        ],
    )
    def test_unsafe_rename_keeps_old_name_bound_with_alias(self, extra: str) -> None:
        src = (
            "from application_sdk.handlers.base import BaseHandler\n"
            + extra
            + "class H(BaseHandler):\n    pass\n"
        )
        out, _ = rewrite(src)
        assert (
            "from application_sdk.handler.base import DefaultHandler as BaseHandler"
            in out
        )
        assert "class H(BaseHandler):" in out
        _exec_in_stub_namespace(out)

    def test_string_naming_a_longer_identifier_does_not_block_the_rename(
        self,
    ) -> None:
        src = """
        from application_sdk.handlers.base import BaseHandler

        doc = "MyBaseHandler and BaseHandlers are other names"

        class H(BaseHandler):
            pass
        """
        out, _ = rewrite(src)
        assert "class H(DefaultHandler):" in out
        assert " as BaseHandler" not in out

    def test_function_scope_import_keeps_old_name_bound_with_alias(self) -> None:
        src = """
        def stats():
            from application_sdk.activities.common.models import ActivityStatistics
            return ActivityStatistics()
        """
        out, _ = rewrite(src)
        assert "import TaskStatistics as ActivityStatistics" in out
        namespace = _exec_in_stub_namespace(out)
        namespace["stats"]()  # type: ignore[operator]

    def test_structural_rename_uses_are_left_for_a_human(self) -> None:
        # Worker(...) → create_worker(...) changes the call; the uses stay, and
        # check_migration's no-unbound-renamed-name fails on them.
        src = """
        from application_sdk.worker import Worker

        worker = Worker(client=None)
        """
        out, _ = rewrite(src)
        assert "from application_sdk.execution import create_worker\n" in out
        assert "worker = Worker(client=None)" in out


class TestDuplicateTargets:
    """Symbols that rewrite to the same target collapse to one alias."""

    def test_get_client_and_get_async_client_collapse(self) -> None:
        src = "from application_sdk.clients.atlan import get_client, get_async_client"
        out, changes = rewrite(src)
        assert (
            "from application_sdk.credentials.atlan_client import "
            "create_async_atlan_client\n" in out
        )
        assert out.count("create_async_atlan_client") == 2  # TODO note + import
        assert any("dropped duplicate" in c for c in changes)
        compile(out, "<rewritten>", "exec")

    def test_duplicate_last_alias_leaves_no_trailing_comma(self) -> None:
        src = "from application_sdk.clients.atlan import get_async_client, get_client"
        out, _ = rewrite(src)
        assert "import create_async_atlan_client\n" in out
        compile(out, "<rewritten>", "exec")

    def test_distinct_aliases_of_one_target_are_kept(self) -> None:
        src = "from application_sdk.clients.atlan import get_client as a, get_async_client as b"
        out, _ = rewrite(src)
        assert (
            "import create_async_atlan_client as a, create_async_atlan_client as b"
            in out
        )


class TestRemovedModuleImports:
    """``import <removed>`` and ``from <parent> import <removed>`` are left as
    they are with a TODO naming the v3 replacement (FND-5730)."""

    @pytest.mark.parametrize(
        ("source", "todo"),
        [
            (
                "import application_sdk.workflows",
                "application_sdk.workflows (now application_sdk.app)",
            ),
            (
                "import application_sdk.handlers.base as hb",
                "application_sdk.handlers.base (now application_sdk.handler.base)",
            ),
            (
                "from application_sdk import workflows, handlers",
                "application_sdk.workflows (now application_sdk.app), "
                "application_sdk.handlers (now application_sdk.handler)",
            ),
            (
                "from application_sdk.clients import utils, atlan_client",
                "application_sdk.clients.utils",
            ),
        ],
    )
    def test_import_is_kept_and_flagged(self, source: str, todo: str) -> None:
        out, changes = rewrite(source)
        todo_line, import_line = out.splitlines()
        assert import_line == source
        assert todo_line.startswith("# TODO(upgrade-v3): removed in v3")
        assert todo in todo_line
        assert len(changes) == 1

    def test_module_under_a_root_without_its_own_entry_names_the_ancestor(
        self,
    ) -> None:
        out, _ = rewrite("import application_sdk.workflows.not_mapped")
        assert "application_sdk.workflows.not_mapped (now application_sdk.app)" in out

    def test_import_inside_a_function_is_flagged_at_its_indent(self) -> None:
        out, _ = rewrite(
            """
            def load():
                import application_sdk.decorators
            """
        )
        assert out.splitlines()[1].startswith("    # TODO(upgrade-v3): removed in v3")

    def test_every_removed_import_on_one_line_is_flagged(self) -> None:
        source = (
            "import application_sdk.workflows; import application_sdk.handlers.base"
        )
        out, changes = rewrite(source)
        todo_line, import_line = out.splitlines()
        assert import_line == source
        assert "application_sdk.workflows (now application_sdk.app)" in todo_line
        assert "application_sdk.handlers.base (now application_sdk.handler.base)" in (
            todo_line
        )
        assert len(changes) == 1

    def test_removed_import_beside_a_structural_rewrite_keeps_both_todos(
        self,
    ) -> None:
        source = (
            "from application_sdk.workflows import WorkflowInterface; "
            "import application_sdk.handlers"
        )
        once, _ = rewrite(source)
        todos = [line for line in once.splitlines() if line.startswith("# TODO")]
        assert len(todos) == 2
        assert any("application_sdk.handlers (now" in t for t in todos)
        twice, changes = rewrite(once)
        assert twice == once
        assert changes == []

    def test_a_second_run_changes_nothing(self) -> None:
        source = (
            "import application_sdk.workflows\nfrom application_sdk import handlers\n"
        )
        once, _ = rewrite(source)
        twice, changes = rewrite(once)
        assert twice == once
        assert changes == []

    @pytest.mark.parametrize(
        "source",
        [
            "import application_sdk.app",
            "import application_sdk.clients.atlan_client",
            "import application_sdk",
            "from application_sdk import app, testing",
            "from .workflows import local_thing",
            "from . import workflows",
            "import os.path",
        ],
    )
    def test_live_or_local_import_is_untouched(self, source: str) -> None:
        out, changes = rewrite(source)
        assert out == source + "\n"
        assert changes == []


# ---------------------------------------------------------------------------
# A second run over the rewriter's own output (FND-5736)
# ---------------------------------------------------------------------------

_SELF_MAPPED = sorted(m for m, (new, _, _) in MODULE_MAP.items() if m == new)

_EVERY_ENTRY = (
    [f"from {module} import Thing" for module in MODULE_MAP]
    + [f"from {module} import *" for module in MODULE_MAP]
    + [
        f"from {module} import {symbol}\n\nprint({symbol})"
        for module, symbol in SYMBOL_MAP
    ]
)


class TestIdempotence:
    """The upgrade-v3 skill and the remediation loop re-run the rewriter on
    each iteration and read "no changes" as done."""

    @pytest.mark.parametrize("source", _EVERY_ENTRY, ids=lambda s: s.splitlines()[0])
    def test_second_run_changes_nothing(self, source: str) -> None:
        once, _ = rewrite(source)
        twice, changes = rewrite(once)
        assert twice == once
        assert changes == []

    def test_self_mapped_modules_are_the_interceptors(self) -> None:
        # Control: the entries the issue named are the ones that map to themselves.
        assert _SELF_MAPPED == [
            "application_sdk.interceptors.activity_failure_logging",
            "application_sdk.interceptors.cleanup",
            "application_sdk.interceptors.correlation_context",
            "application_sdk.interceptors.events",
            "application_sdk.interceptors.lock",
        ]

    @pytest.mark.parametrize("module", _SELF_MAPPED)
    @pytest.mark.parametrize("prefix", ["", "import os\n"], ids=["first", "later"])
    def test_self_mapped_import_kept_with_one_todo(
        self, module: str, prefix: str
    ) -> None:
        source = f"{prefix}from {module} import Thing"
        once, changes = rewrite(source)
        assert f"from {module} import Thing\n" in once
        assert once.count("# TODO(upgrade-v3)") == 1
        assert changes == [f"  {module} import of Thing [structural, TODO added]"]
        twice, changes = rewrite(once)
        assert twice == once
        assert changes == []

    def test_self_mapped_star_import_reports_the_todo_once(self) -> None:
        once, changes = rewrite("from application_sdk.interceptors.events import *")
        assert changes == ["  application_sdk.interceptors.events (*) [TODO added]"]
        assert rewrite(once) == (once, [])

    def test_rewrite_file_twice_leaves_the_file_alone(self, tmp_path: Path) -> None:
        f = tmp_path / "worker.py"
        f.write_text(
            "from application_sdk.interceptors.events import EventInterceptor\n",
            encoding="utf-8",
        )
        assert rewrite_file(f)
        once = f.read_bytes()
        assert rewrite_file(f) == []
        assert f.read_bytes() == once


# ---------------------------------------------------------------------------
# Files the rewriter cannot read or parse (FND-5736)
# ---------------------------------------------------------------------------

_V2_IMPORT = "from application_sdk.handlers.base import BaseHandler\n"
_NOT_UTF8 = b"# caf\xe9\nfrom application_sdk.handlers.base import BaseHandler\n"
_NOT_PYTHON = "from application_sdk.handlers.base import BaseHandler\ndef (:\n"


class TestUnrewritableFiles:
    @pytest.mark.parametrize(
        ("content", "reason"),
        [(_NOT_UTF8, "not valid UTF-8"), (_NOT_PYTHON.encode(), "does not parse")],
        ids=["not-utf8", "parse-error"],
    )
    def test_rewrite_file_raises(
        self, tmp_path: Path, content: bytes, reason: str
    ) -> None:
        f = tmp_path / "bad.py"
        f.write_bytes(content)
        with pytest.raises(UnrewritableFileError, match=reason):
            rewrite_file(f)
        assert f.read_bytes() == content

    @pytest.mark.parametrize(
        "content", [_NOT_UTF8, _NOT_PYTHON.encode()], ids=["not-utf8", "parse-error"]
    )
    def test_rewrite_path_goes_on_past_a_bad_file(
        self, tmp_path: Path, content: bytes
    ) -> None:
        # Named to sort on both sides of the bad file.
        before, bad, after = (tmp_path / n for n in ("a.py", "b.py", "c.py"))
        before.write_text(_V2_IMPORT, encoding="utf-8")
        bad.write_bytes(content)
        after.write_text(_V2_IMPORT, encoding="utf-8")
        report = rewrite_path(tmp_path)
        assert set(report.changes) == {before, after}
        assert list(report.failures) == [bad]
        assert "DefaultHandler" in after.read_text(encoding="utf-8")

    def test_rewrite_path_goes_on_past_an_unreadable_file(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        before, bad, after = (tmp_path / n for n in ("a.py", "b.py", "c.py"))
        for f in (before, bad, after):
            f.write_text(_V2_IMPORT, encoding="utf-8")
        real_read_text = Path.read_text

        def read_text(self: Path, *args: object, **kwargs: object) -> str:
            if self == bad:
                raise PermissionError(13, "Permission denied", str(self))
            return real_read_text(self, *args, **kwargs)  # type: ignore[arg-type]

        monkeypatch.setattr(Path, "read_text", read_text)
        report = rewrite_path(tmp_path)
        assert set(report.changes) == {before, after}
        assert report.failures == {bad: "cannot be read (Permission denied)"}

    @pytest.mark.parametrize(
        "content", [_NOT_UTF8, _NOT_PYTHON.encode()], ids=["not-utf8", "parse-error"]
    )
    @pytest.mark.parametrize("internal", [False, True], ids=["v3", "internal-map"])
    def test_cli_exits_1(self, tmp_path: Path, content: bytes, internal: bool) -> None:
        (tmp_path / "bad.py").write_bytes(content)
        argv = [str(tmp_path)]
        if internal:
            argv += ["--internal-map", '{"app.activities.foo": "app.foo"}']
        assert main(argv) == 1

    @pytest.mark.parametrize("internal", [False, True], ids=["v3", "internal-map"])
    def test_cli_exits_0_when_every_file_is_rewritten(
        self, tmp_path: Path, internal: bool
    ) -> None:
        # Control for test_cli_exits_1: the same run without the bad file.
        (tmp_path / "good.py").write_text(_V2_IMPORT, encoding="utf-8")
        argv = [str(tmp_path)]
        if internal:
            argv += ["--internal-map", '{"app.activities.foo": "app.foo"}']
        assert main(argv) == 0
