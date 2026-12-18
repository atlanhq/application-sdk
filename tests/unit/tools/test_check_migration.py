"""Unit tests for tools/migrate_v3/check_migration.py.

Each test constructs a minimal Python snippet (or a temporary directory tree),
runs the checker, and asserts on the resulting CheckResult list / advisories.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tools.migrate_v3.check_migration import FAIL, WARN, check_directory, check_file

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _write(tmp_path: Path, filename: str, source: str) -> Path:
    """Write *source* to *tmp_path/filename* and return the Path."""
    p = tmp_path / filename
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(source, encoding="utf-8")
    return p


def _rules(results: list) -> set[str]:
    return {r.rule for r in results}


def _levels(results: list) -> set[str]:
    return {r.level for r in results}


# ---------------------------------------------------------------------------
# Check A: handler-typed-signatures
# ---------------------------------------------------------------------------


class TestHandlerTypedSignatures:
    """FAIL fires when a Handler subclass still uses *args / **kwargs."""

    _HANDLER_BASE = "from application_sdk.handler import Handler\n\n"

    @pytest.mark.parametrize(
        "method",
        [
            pytest.param(
                "async def test_auth(self, *args, **kwargs) -> bool:", id="test_auth"
            ),
            pytest.param("async def preflight_check(self, **kwargs):", id="preflight"),
            pytest.param(
                "async def fetch_metadata(self, *args, **kwargs):", id="fetch_metadata"
            ),
        ],
    )
    def test_handler_kwargs_detected(self, tmp_path: Path, method: str) -> None:
        source = (
            self._HANDLER_BASE + "class MyHandler(Handler):\n"
            f"    {method}\n"
            "        pass\n"
        )
        path = _write(tmp_path, "handler.py", source)
        results = check_file(path)
        assert any(
            r.rule == "handler-typed-signatures" and r.level == FAIL for r in results
        )

    def test_handler_typed_signature_passes(self, tmp_path: Path) -> None:
        source = (
            self._HANDLER_BASE
            + "from application_sdk.handler.contracts import AuthInput, AuthOutput\n\n"
            "class MyHandler(Handler):\n"
            "    async def test_auth(self, input: AuthInput) -> AuthOutput:\n"
            "        return AuthOutput(status='success')\n"
        )
        path = _write(tmp_path, "handler.py", source)
        results = check_file(path)
        assert not any(r.rule == "handler-typed-signatures" for r in results)

    def test_handler_kwargs_only_in_handler_files(self, tmp_path: Path) -> None:
        """Non-handler files with test_auth(**kwargs) must NOT trigger the rule."""
        source = (
            "# utility module — not a Handler subclass\n"
            "async def test_auth(self, **kwargs) -> bool:\n"
            "    return True\n"
        )
        path = _write(tmp_path, "utils.py", source)
        results = check_file(path)
        assert not any(r.rule == "handler-typed-signatures" for r in results)


# ---------------------------------------------------------------------------
# Check B: no-unbounded-escape-hatch
# ---------------------------------------------------------------------------


class TestNoUnboundedEscapeHatch:
    """FAIL fires whenever allow_unbounded_fields=True appears in connector code."""

    def test_unbounded_escape_hatch_detected(self, tmp_path: Path) -> None:
        source = (
            "from application_sdk.contracts.base import Input\n\n"
            "class MyInput(Input, allow_unbounded_fields=True):\n"
            "    items: list[str]\n"
        )
        path = _write(tmp_path, "contracts.py", source)
        results = check_file(path)
        assert any(
            r.rule == "no-unbounded-escape-hatch" and r.level == FAIL for r in results
        )

    def test_unbounded_escape_hatch_with_spaces(self, tmp_path: Path) -> None:
        source = (
            "from application_sdk.contracts.base import Input\n\n"
            "class MyInput(Input, allow_unbounded_fields = True):\n"
            "    pass\n"
        )
        path = _write(tmp_path, "contracts.py", source)
        results = check_file(path)
        assert any(
            r.rule == "no-unbounded-escape-hatch" and r.level == FAIL for r in results
        )

    def test_no_escape_hatch_passes(self, tmp_path: Path) -> None:
        source = (
            "from application_sdk.contracts.base import Input\n"
            "from typing import Annotated\n"
            "from application_sdk.contracts.types import MaxItems\n\n"
            "class MyInput(Input):\n"
            "    items: Annotated[list[str], MaxItems(1000)]\n"
        )
        path = _write(tmp_path, "contracts.py", source)
        results = check_file(path)
        assert not any(r.rule == "no-unbounded-escape-hatch" for r in results)

    def test_escape_hatch_false_does_not_trigger(self, tmp_path: Path) -> None:
        source = (
            "from application_sdk.contracts.base import Input\n\n"
            "class MyInput(Input, allow_unbounded_fields=False):\n"
            "    pass\n"
        )
        path = _write(tmp_path, "contracts.py", source)
        results = check_file(path)
        assert not any(r.rule == "no-unbounded-escape-hatch" for r in results)


# ---------------------------------------------------------------------------
# Check C: no-v2-directory-structure
# ---------------------------------------------------------------------------


class TestNoV2DirectoryStructure:
    """WARN fires when activities/ or workflows/ directories are still present."""

    def test_activities_dir_detected(self, tmp_path: Path) -> None:
        activities_dir = tmp_path / "app" / "activities"
        activities_dir.mkdir(parents=True)
        (activities_dir / "my_connector.py").write_text(
            "class MyConnector: pass\n", encoding="utf-8"
        )
        _, advisories = check_directory(
            tmp_path, app_subclass_required=False, entry_point_required=False
        )
        assert any(
            "no-v2-directory-structure" in a and "activities" in a for a in advisories
        )

    def test_workflows_dir_detected(self, tmp_path: Path) -> None:
        workflows_dir = tmp_path / "app" / "workflows"
        workflows_dir.mkdir(parents=True)
        (workflows_dir / "my_workflow.py").write_text("# re-export\n", encoding="utf-8")
        _, advisories = check_directory(
            tmp_path, app_subclass_required=False, entry_point_required=False
        )
        assert any(
            "no-v2-directory-structure" in a and "workflows" in a for a in advisories
        )

    def test_no_v2_dirs_clean(self, tmp_path: Path) -> None:
        app_dir = tmp_path / "app"
        app_dir.mkdir()
        (app_dir / "my_connector.py").write_text(
            "from application_sdk.templates import SqlMetadataExtractor\n\n"
            "class MyConnector(SqlMetadataExtractor): pass\n",
            encoding="utf-8",
        )
        _, advisories = check_directory(
            tmp_path, app_subclass_required=False, entry_point_required=False
        )
        assert not any("no-v2-directory-structure" in a for a in advisories)


# ---------------------------------------------------------------------------
# Check D: app-subclass-missing excludes test files
# ---------------------------------------------------------------------------


class TestAppSubclassMissingExcludesTests:
    """WARN for app-subclass-missing should only look at production code."""

    @pytest.mark.parametrize(
        "source",
        [
            pytest.param(
                "from application_sdk.templates import SqlMetadataExtractor\n\n"
                "class MyConnector(SqlMetadataExtractor): pass\n",
                id="single_base",
            ),
            pytest.param(
                "from application_sdk.templates import SqlMetadataExtractor\n\n"
                "class MyConnector(\n    SqlMetadataExtractor\n): pass\n",
                id="multiline_class_signature",
            ),
            pytest.param(
                "from application_sdk.templates import SqlApp\n\n"
                "class MyConnector(SqlApp): pass\n",
                id="sql_app",
            ),
            pytest.param(
                "from application_sdk.app import App\n\n"
                "class MyConnector(App, SomeMixin): pass\n",
                id="app_with_mixin",
            ),
            # Mixins come first in the MRO, so the v3 base is often not the first base.
            pytest.param(
                "from application_sdk.templates import SqlApp\n\n"
                "class MyConnector(\n    SomeMixin,\n    SqlApp,\n): pass\n",
                id="sql_app_after_mixin",
            ),
        ],
    )
    def test_app_subclass_in_prod_not_warned(self, tmp_path: Path, source: str) -> None:
        app_dir = tmp_path / "app"
        app_dir.mkdir()
        (app_dir / "my_connector.py").write_text(source, encoding="utf-8")
        _, advisories = check_directory(
            tmp_path, app_subclass_required=True, entry_point_required=False
        )
        assert not any("app-subclass-missing" in a for a in advisories)

    def test_app_subclass_only_in_tests_is_warned(self, tmp_path: Path) -> None:
        # App class only in test file — should still WARN because prod has no App subclass.
        tests_dir = tmp_path / "tests"
        tests_dir.mkdir()
        (tests_dir / "test_connector.py").write_text(
            "from application_sdk.templates import SqlMetadataExtractor\n\n"
            "class MockConnector(SqlMetadataExtractor): pass\n",
            encoding="utf-8",
        )
        _, advisories = check_directory(
            tmp_path, app_subclass_required=True, entry_point_required=False
        )
        assert any("app-subclass-missing" in a for a in advisories)

    def test_base_name_suffix_not_detected(self, tmp_path: Path) -> None:
        # ``MyApp`` / ``NotSqlApp`` are not v3 bases: the match is on whole names.
        app_dir = tmp_path / "app"
        app_dir.mkdir()
        (app_dir / "my_connector.py").write_text(
            "class MyConnector(SomeMixin, NotSqlApp): pass\n",
            encoding="utf-8",
        )
        _, advisories = check_directory(
            tmp_path, app_subclass_required=True, entry_point_required=False
        )
        assert any("app-subclass-missing" in a for a in advisories)


# ---------------------------------------------------------------------------
# Check E: entry-point detection expansion
# ---------------------------------------------------------------------------


class TestEntryPointExpansion:
    """Entry-point check should detect CLI references in Dockerfile and pyproject.toml."""

    @pytest.mark.parametrize(
        ("filename", "content"),
        [
            pytest.param(
                "main.py",
                "from application_sdk.main import run_dev_combined\n"
                "import asyncio\nasyncio.run(run_dev_combined(MyApp))\n",
                id="py_file",
            ),
            pytest.param(
                "Dockerfile",
                'FROM python:3.11\nCMD ["application-sdk", "--mode", "combined"]\n',
                id="dockerfile",
            ),
            pytest.param(
                "pyproject.toml",
                '[project.scripts]\nmy-connector = "application_sdk --mode combined"\n',
                id="pyproject",
            ),
        ],
    )
    def test_entry_point_found(
        self, tmp_path: Path, filename: str, content: str
    ) -> None:
        (tmp_path / filename).write_text(content, encoding="utf-8")
        _, advisories = check_directory(
            tmp_path, app_subclass_required=False, entry_point_required=True
        )
        assert not any("entry-point" in a for a in advisories)

    def test_entry_point_missing_warns(self, tmp_path: Path) -> None:
        (tmp_path / "app.py").write_text("class MyApp: pass\n", encoding="utf-8")
        _, advisories = check_directory(
            tmp_path, app_subclass_required=False, entry_point_required=True
        )
        assert any("entry-point" in a for a in advisories)

    def test_entry_point_only_in_tests_is_warned(self, tmp_path: Path) -> None:
        # Entry point in a test file should not suppress the WARN.
        tests_dir = tmp_path / "tests"
        tests_dir.mkdir()
        (tests_dir / "test_main.py").write_text(
            "from application_sdk.main import run_dev_combined\n",
            encoding="utf-8",
        )
        _, advisories = check_directory(
            tmp_path, app_subclass_required=False, entry_point_required=True
        )
        assert any("entry-point" in a for a in advisories)


# ---------------------------------------------------------------------------
# Check F: response-format-change WARN
# ---------------------------------------------------------------------------


class TestResponseFormatChange:
    """WARN fires when a Handler subclass defines fetch_metadata or preflight_check."""

    _HANDLER_BASE = "from application_sdk.handler import Handler\n\n"

    def test_fetch_metadata_warns(self, tmp_path: Path) -> None:
        source = (
            self._HANDLER_BASE + "class MyHandler(Handler):\n"
            "    async def fetch_metadata(self, input):\n"
            "        return []\n"
        )
        path = _write(tmp_path, "handler.py", source)
        results = check_file(path)
        assert any(
            r.rule == "response-format-change" and r.level == WARN for r in results
        )

    def test_preflight_check_warns(self, tmp_path: Path) -> None:
        source = (
            self._HANDLER_BASE + "class MyHandler(Handler):\n"
            "    async def preflight_check(self, input):\n"
            "        return {}\n"
        )
        path = _write(tmp_path, "handler.py", source)
        results = check_file(path)
        assert any(
            r.rule == "response-format-change" and r.level == WARN for r in results
        )

    def test_both_methods_emit_two_warns(self, tmp_path: Path) -> None:
        source = (
            self._HANDLER_BASE + "class MyHandler(Handler):\n"
            "    async def fetch_metadata(self, input):\n"
            "        return []\n"
            "    async def preflight_check(self, input):\n"
            "        return {}\n"
        )
        path = _write(tmp_path, "handler.py", source)
        results = check_file(path)
        rfc_results = [r for r in results if r.rule == "response-format-change"]
        assert len(rfc_results) == 2

    def test_non_handler_file_no_warn(self, tmp_path: Path) -> None:
        source = (
            "class MyClass:\n"
            "    async def fetch_metadata(self, input):\n"
            "        return []\n"
        )
        path = _write(tmp_path, "other.py", source)
        results = check_file(path)
        assert not any(r.rule == "response-format-change" for r in results)

    def test_fetch_metadata_message_mentions_flat_list(self, tmp_path: Path) -> None:
        source = (
            self._HANDLER_BASE + "class MyHandler(Handler):\n"
            "    async def fetch_metadata(self, input):\n"
            "        return []\n"
        )
        path = _write(tmp_path, "handler.py", source)
        results = check_file(path)
        rfc = next(r for r in results if r.rule == "response-format-change")
        assert "flat list" in rfc.message or "MetadataOutput" in rfc.message

    def test_preflight_message_mentions_output_type(self, tmp_path: Path) -> None:
        source = (
            self._HANDLER_BASE + "class MyHandler(Handler):\n"
            "    async def preflight_check(self, input):\n"
            "        return {}\n"
        )
        path = _write(tmp_path, "handler.py", source)
        results = check_file(path)
        rfc = next(r for r in results if r.rule == "response-format-change")
        assert "PreflightOutput" in rfc.message or "authenticationCheck" in rfc.message


# ---------------------------------------------------------------------------
# Check G: no-base-application (E5)
# ---------------------------------------------------------------------------


class TestNoBaseApplication:
    """FAIL fires when BaseApplication( is found."""

    def test_base_application_detected(self, tmp_path: Path) -> None:
        source = (
            "from application_sdk.application import BaseApplication\n\n"
            "app = BaseApplication(MyWorkflow, MyActivities)\n"
            "app.run()\n"
        )
        path = _write(tmp_path, "main.py", source)
        results = check_file(path)
        assert any(r.rule == "no-base-application" and r.level == FAIL for r in results)

    def test_base_application_with_args_detected(self, tmp_path: Path) -> None:
        source = "result = BaseApplication(workflow=Wf, activities=[Act])\n"
        path = _write(tmp_path, "main.py", source)
        results = check_file(path)
        assert any(r.rule == "no-base-application" for r in results)

    def test_clean_run_dev_combined_passes(self, tmp_path: Path) -> None:
        source = (
            "from application_sdk.main import run_dev_combined\n"
            "import asyncio\nasyncio.run(run_dev_combined(MyApp))\n"
        )
        path = _write(tmp_path, "main.py", source)
        results = check_file(path)
        assert not any(r.rule == "no-base-application" for r in results)

    def test_base_application_class_name_without_call_not_triggered(
        self, tmp_path: Path
    ) -> None:
        # "BaseApplication" as an import name (without call parens) should not trigger.
        source = "from application_sdk.application import BaseApplication\n"
        path = _write(tmp_path, "main.py", source)
        results = check_file(path)
        assert not any(r.rule == "no-base-application" for r in results)


# ---------------------------------------------------------------------------
# Check H: no-dapr-client (E5)
# ---------------------------------------------------------------------------


class TestNoDaprClient:
    """FAIL fires for DaprClient() in production files; skipped in test files."""

    def test_dapr_client_detected_in_prod(self, tmp_path: Path) -> None:
        source = "from dapr.clients import DaprClient\n\nclient = DaprClient()\n"
        path = _write(tmp_path, "service.py", source)
        results = check_file(path, is_test=False)
        assert any(r.rule == "no-dapr-client" and r.level == FAIL for r in results)

    def test_dapr_client_skipped_in_test_files(self, tmp_path: Path) -> None:
        source = "client = DaprClient()\n"
        path = _write(tmp_path, "test_service.py", source)
        # Pass is_test=True explicitly
        results = check_file(path, is_test=True)
        assert not any(r.rule == "no-dapr-client" for r in results)

    def test_dapr_client_skipped_via_check_directory(self, tmp_path: Path) -> None:
        tests_dir = tmp_path / "tests"
        tests_dir.mkdir()
        (tests_dir / "test_dapr.py").write_text(
            "from dapr.clients import DaprClient\nclient = DaprClient()\n",
            encoding="utf-8",
        )
        results, _ = check_directory(
            tmp_path, app_subclass_required=False, entry_point_required=False
        )
        assert not any(r.rule == "no-dapr-client" for r in results)

    def test_no_dapr_client_passes(self, tmp_path: Path) -> None:
        source = "class MyService:\n    pass\n"
        path = _write(tmp_path, "service.py", source)
        results = check_file(path)
        assert not any(r.rule == "no-dapr-client" for r in results)


# ---------------------------------------------------------------------------
# Check I: no-temporalio-direct-import (E5)
# ---------------------------------------------------------------------------


class TestNoTemporalioDirectImport:
    """FAIL fires for 'from temporalio import workflow' or 'from temporalio import activity'."""

    def test_workflow_import_detected(self, tmp_path: Path) -> None:
        source = "from temporalio import workflow\n"
        path = _write(tmp_path, "connector.py", source)
        results = check_file(path)
        assert any(
            r.rule == "no-temporalio-direct-import" and r.level == FAIL for r in results
        )

    def test_activity_import_detected(self, tmp_path: Path) -> None:
        source = "from temporalio import activity\n"
        path = _write(tmp_path, "connector.py", source)
        results = check_file(path)
        assert any(r.rule == "no-temporalio-direct-import" for r in results)

    def test_sub_module_import_not_triggered(self, tmp_path: Path) -> None:
        # 'from temporalio.common import ...' is fine
        source = "from temporalio.common import RetryPolicy\n"
        path = _write(tmp_path, "connector.py", source)
        results = check_file(path)
        assert not any(r.rule == "no-temporalio-direct-import" for r in results)

    def test_clean_code_passes(self, tmp_path: Path) -> None:
        source = "from application_sdk.app import App, task\n"
        path = _write(tmp_path, "connector.py", source)
        results = check_file(path)
        assert not any(r.rule == "no-temporalio-direct-import" for r in results)


# ---------------------------------------------------------------------------
# Check J: use-app-state (E5)
# ---------------------------------------------------------------------------


class TestUseAppState:
    """WARN fires when self._state is accessed directly."""

    def test_self_state_detected(self, tmp_path: Path) -> None:
        source = (
            "class MyApp:\n"
            "    async def run(self, input):\n"
            "        value = self._state.get('key')\n"
        )
        path = _write(tmp_path, "app.py", source)
        results = check_file(path)
        assert any(r.rule == "use-app-state" and r.level == WARN for r in results)

    def test_self_state_multiple_occurrences(self, tmp_path: Path) -> None:
        source = (
            "class MyApp:\n"
            "    async def run(self, input):\n"
            "        a = self._state.get('a')\n"
            "        b = self._state.get('b')\n"
        )
        path = _write(tmp_path, "app.py", source)
        results = check_file(path)
        assert sum(1 for r in results if r.rule == "use-app-state") == 2

    def test_context_state_store_passes(self, tmp_path: Path) -> None:
        source = (
            "class MyApp:\n"
            "    async def run(self, input):\n"
            "        value = await self.context.state_store.get('key')\n"
        )
        path = _write(tmp_path, "app.py", source)
        results = check_file(path)
        assert not any(r.rule == "use-app-state" for r in results)

    def test_state_in_string_fires_as_false_positive(self, tmp_path: Path) -> None:
        # The regex fires on string contents too — this is a known false positive.
        # Document it here so it's not a surprise.
        source = 'msg = "use self._state here"\n'
        path = _write(tmp_path, "app.py", source)
        check_file(path)  # just confirm it doesn't raise; no assertion on result


# ---------------------------------------------------------------------------
# False positive fixes (BLDX-1115)
# ---------------------------------------------------------------------------


class TestNoV2DirectoryStructureFalsePositives:
    """Verify .github/workflows and other non-source dirs are not flagged."""

    def test_github_workflows_not_flagged(self, tmp_path: Path) -> None:
        """`.github/workflows/` is required by GitHub Actions, not a v2 artifact."""
        app_dir = tmp_path / "app"
        app_dir.mkdir()
        _write(tmp_path, "app/__init__.py", "")
        gh_wf = tmp_path / ".github" / "workflows"
        gh_wf.mkdir(parents=True)
        (gh_wf / "ci.yml").write_text("name: CI")

        _, advisories = check_directory(tmp_path)
        assert not any("no-v2-directory-structure" in a for a in advisories)

    def test_app_workflows_still_flagged(self, tmp_path: Path) -> None:
        """app/workflows/ IS a v2 artifact and should still be flagged."""
        wf_dir = tmp_path / "app" / "workflows"
        wf_dir.mkdir(parents=True)
        (wf_dir / "__init__.py").write_text("")
        _write(tmp_path, "app/__init__.py", "")

        _, advisories = check_directory(tmp_path)
        assert any("no-v2-directory-structure" in a for a in advisories)

    def test_app_activities_still_flagged(self, tmp_path: Path) -> None:
        """app/activities/ IS a v2 artifact and should still be flagged."""
        act_dir = tmp_path / "app" / "activities"
        act_dir.mkdir(parents=True)
        (act_dir / "__init__.py").write_text("")
        _write(tmp_path, "app/__init__.py", "")

        _, advisories = check_directory(tmp_path)
        assert any("no-v2-directory-structure" in a for a in advisories)

    def test_venv_workflows_not_flagged(self, tmp_path: Path) -> None:
        """Virtual env dirs with 'workflows' should not be flagged."""
        app_dir = tmp_path / "app"
        app_dir.mkdir()
        _write(tmp_path, "app/__init__.py", "")
        venv_wf = tmp_path / "my_venv" / "lib" / "workflows"
        venv_wf.mkdir(parents=True)

        _, advisories = check_directory(tmp_path)
        # Only checks inside app/ — anything outside is ignored
        assert not any("no-v2-directory-structure" in a for a in advisories)


class TestResponseFormatChangeFalsePositives:
    """Verify v3-migrated handlers don't get response-format-change warnings."""

    def test_v3_handler_with_typed_contracts_no_warning(self, tmp_path: Path) -> None:
        """Handler with MetadataInput/PreflightInput should NOT warn."""
        source = """
from application_sdk.handler.base import Handler
from application_sdk.handler.contracts import MetadataInput, PreflightInput

class MyHandler(Handler):
    async def fetch_metadata(self, input: MetadataInput):
        pass
    async def preflight_check(self, input: PreflightInput):
        pass
"""
        path = _write(tmp_path, "handler.py", source)
        results = check_file(path)
        assert not any(r.rule == "response-format-change" for r in results)

    def test_v2_handler_without_typed_contracts_warns(self, tmp_path: Path) -> None:
        """Handler without typed contracts SHOULD warn."""
        source = """
from application_sdk.handler.base import Handler

class MyHandler(Handler):
    async def fetch_metadata(self, **kwargs):
        pass
    async def preflight_check(self, **kwargs):
        pass
"""
        path = _write(tmp_path, "handler.py", source)
        results = check_file(path)
        format_warnings = [r for r in results if r.rule == "response-format-change"]
        assert len(format_warnings) == 2  # one for each method


# ---------------------------------------------------------------------------
# Runs on the stdlib alone
# ---------------------------------------------------------------------------

_BLOCK_NON_STDLIB = """
import sys

class _Block:
    def find_spec(self, name, path=None, target=None):
        if name.split(".")[0] in {"application_sdk", "libcst", "msgspec", "conformance"}:
            raise ImportError(f"blocked: {name}")
        return None

sys.meta_path.insert(0, _Block())
from tools.migrate_v3.check_migration import main
sys.exit(main(["--no-color", sys.argv[1]]))
"""


def test_runs_without_the_sdk_installed(tmp_path: Path) -> None:
    """certify runs the checker against an app; it must not need the SDK
    (or the tool's libcst half) importable to do so (FND-4675). A v2 import
    still fails, so the run below checked something."""
    import subprocess
    import sys

    _write(
        tmp_path, "app.py", "from application_sdk.workflows import WorkflowInterface\n"
    )
    repo_root = Path(__file__).resolve().parents[3]
    proc = subprocess.run(
        [sys.executable, "-c", _BLOCK_NON_STDLIB, str(tmp_path)],
        cwd=repo_root,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert "blocked" not in proc.stderr, proc.stderr
    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert "no-deprecated-imports" in proc.stdout


# ---------------------------------------------------------------------------
# A synced virtualenv is not the app's code (FND-5729)
# ---------------------------------------------------------------------------

_CLEAN_V3_APP = (
    "import asyncio\n"
    "from application_sdk.app import App\n"
    "from application_sdk.main import run_dev_combined\n\n"
    "class MyApp(App):\n"
    "    pass\n\n"
    "asyncio.run(run_dev_combined(MyApp))\n"
)
_THIRD_PARTY = "from temporalio import workflow\n"


class TestVirtualenvSkipped:
    """certify runs ``uv sync`` in the app before this check, so a ``.venv``
    full of third-party code sits under the scanned root."""

    @pytest.mark.parametrize(
        "venv_dir", [".venv", "venv", ".venv-py311", "node_modules"]
    )
    def test_clean_app_with_venv_exits_zero(
        self, tmp_path: Path, venv_dir: str
    ) -> None:
        from tools.migrate_v3.check_migration import main

        _write(tmp_path, "app/my_app.py", _CLEAN_V3_APP)
        _write(
            tmp_path,
            f"{venv_dir}/lib/python3.11/site-packages/thirdparty/mod.py",
            _THIRD_PARTY,
        )
        assert main(["--no-color", str(tmp_path)]) == 0

    def test_same_file_outside_venv_still_fails(self, tmp_path: Path) -> None:
        # Control: the file is skipped for where it is, not for what it says.
        from tools.migrate_v3.check_migration import main

        _write(tmp_path, "app/my_app.py", _CLEAN_V3_APP)
        _write(tmp_path, "app/thirdparty/mod.py", _THIRD_PARTY)
        assert main(["--no-color", str(tmp_path)]) == 1

    def test_root_under_dotted_ancestor_is_still_scanned(self, tmp_path: Path) -> None:
        # The skip rule applies below the root only: an app checked out under
        # .claude/worktrees/ is still checked.
        root = tmp_path / ".claude" / "worktrees" / "app"
        _write(root, "app/my_app.py", _THIRD_PARTY)
        results, _ = check_directory(root)
        assert "no-temporalio-direct-import" in _rules(results)


# ---------------------------------------------------------------------------
# no-deprecated-imports: every module conformance B009 records as removed
# ---------------------------------------------------------------------------


class TestNoDeprecatedImports:
    """FAIL fires on an import from any removed SDK module, including those
    removed after 3.0.0, which conformance B009 also flags (FND-5731)."""

    @pytest.mark.parametrize(
        "source",
        [
            "from application_sdk.workflows import WorkflowInterface\n",
            "from application_sdk.server.fastapi.middleware.metrics import X\n",
            "from application_sdk.clients.utils import get_client\n",
            "from application_sdk.common.exc_utils import rewrite\n",
            "from application_sdk.testing.e2e.pods import PodManager\n",
            "from application_sdk.decorators.locks import needs_lock\n",
            "import application_sdk.clients.utils\n",
            "import application_sdk.workflows.metadata_extraction.sql as sql\n",
            "from application_sdk import workflows\n",
            "from application_sdk.clients import utils, atlan_client\n",
            "from application_sdk.testing.e2e import (\n    base,\n    pods,\n)\n",
            "def load():\n    import application_sdk.decorators\n",
        ],
    )
    def test_removed_module_import_fails(self, tmp_path: Path, source: str) -> None:
        path = _write(tmp_path, "connector.py", source)
        results = check_file(path)
        assert any(
            r.rule == "no-deprecated-imports" and r.level == FAIL for r in results
        )

    @pytest.mark.parametrize(
        "source",
        [
            "from application_sdk.testing.e2e import E2ETest\n",
            "from application_sdk.clients.atlan_client import AtlanClient\n",
            "from application_sdk.common.sql_utils_v2 import x\n",
            "from application_sdk.app import App\n",
            "import application_sdk.clients.atlan_client\n",
            "from application_sdk import app, testing\n",
            "from .workflows import local_thing\n",
        ],
    )
    def test_live_module_import_passes(self, tmp_path: Path, source: str) -> None:
        path = _write(tmp_path, "connector.py", source)
        results = check_file(path)
        assert not any(r.rule == "no-deprecated-imports" for r in results)

    def test_one_finding_per_statement_at_its_line(self, tmp_path: Path) -> None:
        source = "x = 1\nfrom application_sdk import workflows, worker\n"
        path = _write(tmp_path, "connector.py", source)
        found = [r for r in check_file(path) if r.rule == "no-deprecated-imports"]
        assert [(r.line, r.excerpt) for r in found] == [
            (2, "from application_sdk import workflows, worker")
        ]

    def test_unparseable_file_falls_back_to_the_line_pattern(
        self, tmp_path: Path
    ) -> None:
        source = "from application_sdk.workflows import X\ndef broken(:\n"
        path = _write(tmp_path, "connector.py", source)
        found = [r for r in check_file(path) if r.rule == "no-deprecated-imports"]
        assert [r.line for r in found] == [1]

    def test_module_imports_of_removed_packages_fail_each_line(
        self, tmp_path: Path
    ) -> None:
        """The three module-import forms FND-5730 found reported as migrated:
        each fails at its own line, uses through the alias included."""
        source = (
            "import application_sdk.workflows\n"
            "import application_sdk.handlers.base as hb\n"
            "from application_sdk import workflows, handlers\n"
            "\n"
            "class W(hb.BaseHandler):\n"
            "    pass\n"
        )
        path = _write(tmp_path, "connector.py", source)
        found = [
            r
            for r in check_file(path)
            if r.rule == "no-deprecated-imports" and r.level == FAIL
        ]
        assert [r.line for r in found] == [1, 2, 3]

    def test_unparseable_file_falls_back_for_a_module_import(
        self, tmp_path: Path
    ) -> None:
        source = (
            "import application_sdk.handlers.base as hb\n"
            "import application_sdk.clients.atlan_client\n"
            "def broken(:\n"
        )
        path = _write(tmp_path, "connector.py", source)
        found = [r for r in check_file(path) if r.rule == "no-deprecated-imports"]
        assert [r.line for r in found] == [1]

    @pytest.mark.parametrize(
        "statement",
        [
            "x = 1; import application_sdk.workflows",
            "x = 1;from application_sdk.workflows import X",
        ],
    )
    def test_unparseable_file_falls_back_for_an_import_after_a_semicolon(
        self, tmp_path: Path, statement: str
    ) -> None:
        source = f"y = 2\n{statement}\ndef broken(:\n"
        path = _write(tmp_path, "connector.py", source)
        found = [r for r in check_file(path) if r.rule == "no-deprecated-imports"]
        assert [r.line for r in found] == [2]


# ---------------------------------------------------------------------------
# no-unbound-renamed-name
# ---------------------------------------------------------------------------


class TestNoUnboundRenamedName:
    """A v2 renamed symbol used where nothing binds it fails the check."""

    def _found(self, tmp_path: Path, source: str) -> list[tuple[int, str]]:
        path = _write(tmp_path, "connector.py", source)
        return [
            (r.line, r.excerpt)
            for r in check_file(path)
            if r.rule == "no-unbound-renamed-name"
        ]

    def test_import_renamed_but_use_left_fails(self, tmp_path: Path) -> None:
        # What the rewriter used to produce for a BaseHandler subclass.
        source = (
            "from application_sdk.handler.base import DefaultHandler\n"
            "\n"
            "class H(BaseHandler):\n"
            "    pass\n"
        )
        path = _write(tmp_path, "connector.py", source)
        found = [r for r in check_file(path) if r.rule == "no-unbound-renamed-name"]
        assert [(r.level, r.line, r.excerpt) for r in found] == [
            (FAIL, 3, "class H(BaseHandler):")
        ]
        assert "DefaultHandler" in found[0].message

    def test_use_inside_a_function_fails(self, tmp_path: Path) -> None:
        source = "def make():\n    return Worker(client=None)\n"
        assert self._found(tmp_path, source) == [(2, "return Worker(client=None)")]

    @pytest.mark.parametrize(
        ("source", "line"),
        [
            # A default is evaluated in the enclosing scope, not the function's.
            ("def make(Worker=Worker):\n    return Worker\n", 1),
            ("lambda Worker=Worker: Worker\n", 1),
            # So are decorators and annotations.
            ("@auto_heartbeater\ndef run(auto_heartbeater):\n    pass\n", 1),
            ("def run(Worker: Worker):\n    pass\n", 1),
            ("def run(Worker) -> Worker:\n    pass\n", 1),
            # A class body's names are not visible to its methods.
            (
                "class C:\n    Worker = 1\n    def m(self):\n        return Worker\n",
                4,
            ),
            # Nor to a comprehension in it, beyond its first iterable.
            ("class C:\n    Worker = 1\n    xs = [Worker for _ in range(2)]\n", 3),
            # A class's bases are evaluated outside it.
            ("class C(Worker):\n    Worker = 1\n", 1),
        ],
    )
    def test_load_evaluated_outside_the_binding_scope_fails(
        self, tmp_path: Path, source: str, line: int
    ) -> None:
        assert [lineno for lineno, _ in self._found(tmp_path, source)] == [line]

    @pytest.mark.parametrize(
        "source",
        [
            "from application_sdk.handler.base import DefaultHandler as BaseHandler\n"
            "class H(BaseHandler): pass\n",
            "from somewhere import Worker\nWorker()\n",
            "class Worker: pass\nWorker()\n",
            "def f(Worker):\n    return Worker\n",
            "def f():\n    global Worker\n    Worker = 1\nprint(Worker)\n",
            "try:\n    pass\nexcept Exception as get_client:\n    get_client\n",
            "[Worker for Worker in range(3)]\n",
            "from somewhere import *\nWorker()\n",
            "x.Worker()\n",
            "Worker = 1\n",
            "class C:\n    Worker = 1\n    y = Worker\n",
            "class C:\n    Worker = [1]\n    xs = [i for i in Worker]\n",
            "def outer(Worker):\n    def inner():\n        return Worker\n",
            "def outer(Worker):\n    class C:\n        y = Worker\n",
        ],
    )
    def test_bound_or_not_a_load_passes(self, tmp_path: Path, source: str) -> None:
        assert self._found(tmp_path, source) == []

    def test_unparseable_file_is_skipped(self, tmp_path: Path) -> None:
        assert self._found(tmp_path, "Worker()\ndef broken(:\n") == []

    def test_rewriter_output_passes_for_a_pure_rename(self, tmp_path: Path) -> None:
        from tools.migrate_v3.rewrite_imports import rewrite_file

        path = _write(
            tmp_path,
            "connector.py",
            "from application_sdk.handlers.base import BaseHandler\n"
            "class H(BaseHandler):\n"
            "    pass\n",
        )
        rewrite_file(path)
        assert self._found(tmp_path, path.read_text(encoding="utf-8")) == []

    def test_rewriter_output_fails_for_a_structural_rename(
        self, tmp_path: Path
    ) -> None:
        from tools.migrate_v3.rewrite_imports import rewrite_file

        path = _write(
            tmp_path,
            "connector.py",
            "from application_sdk.worker import Worker\nworker = Worker(client=None)\n",
        )
        rewrite_file(path)
        assert self._found(tmp_path, path.read_text(encoding="utf-8")) == [
            (3, "worker = Worker(client=None)")
        ]
