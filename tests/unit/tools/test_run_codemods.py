"""Tests for A8: run_codemods pipeline."""

from __future__ import annotations

from pathlib import Path

import pytest

from tools.migrate_v3.run_codemods import (
    RunResult,
    derive_app_class_name,
    main,
    run_codemods,
)


def _write(tmp_path: Path, filename: str, source: str) -> Path:
    p = tmp_path / filename
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(source, encoding="utf-8")
    return p


# ---------------------------------------------------------------------------
# derive_app_class_name
# ---------------------------------------------------------------------------


class TestDeriveAppClassName:
    def test_atlan_prefix_and_app_suffix(self) -> None:
        assert derive_app_class_name(Path("atlan-anaplan-app")) == "AnaplanApp"

    def test_hyphenated_middle(self) -> None:
        assert (
            derive_app_class_name(Path("atlan-schema-registry-app"))
            == "SchemaRegistryApp"
        )

    def test_fallback_no_convention(self) -> None:
        # No atlan- prefix, no -app suffix → still produces a reasonable name
        result = derive_app_class_name(Path("my-connector"))
        assert result == "MyConnectorApp"


# ---------------------------------------------------------------------------
# RunResult.todos_inserted
# ---------------------------------------------------------------------------


class TestRunResultTodosInserted:
    def test_counts_skipped_entries(self) -> None:
        result = RunResult(connector_type="custom", confidence=0.5)
        result.changes_by_file["workflow.py"] = {
            "A2": [
                "SKIPPED: dynamic dispatch in execute_activity_method (rewrite manually)"
            ]
        }
        assert result.todos_inserted == 1

    def test_zero_when_no_skipped(self) -> None:
        result = RunResult(connector_type="sql_metadata", confidence=1.0)
        result.changes_by_file["activities.py"] = {
            "A1": ["Removed @activity.defn from fetch_databases"]
        }
        assert result.todos_inserted == 0


# ---------------------------------------------------------------------------
# End-to-end pipeline
# ---------------------------------------------------------------------------


class TestEndToEnd:
    def test_a1_a2_a6_applied(self, tmp_path: Path) -> None:
        _write(
            tmp_path,
            "atlan-test-app/app/workflow.py",
            "from temporalio import workflow\n"
            "from temporalio.common import RetryPolicy\n\n"
            "@workflow.defn\n"
            "class TestWorkflow:\n"
            "    activities_cls = TestActivities\n\n"
            "    @staticmethod\n"
            "    def get_activities(activities):\n"
            "        return [activities.fetch_databases]\n\n"
            "    @workflow.run\n"
            "    async def run(self, workflow_config):\n"
            "        activities_instance = self.activities_cls()\n"
            "        result = await workflow.execute_activity_method(\n"
            "            activities_instance.fetch_databases,\n"
            "            args=[workflow_config],\n"
            "            retry_policy=RetryPolicy(maximum_attempts=3),\n"
            "        )\n"
            "        return result\n",
        )
        root = tmp_path / "atlan-test-app"
        result = run_codemods(root, connector_type="sql_metadata", dry_run=True)

        assert result.connector_type == "sql_metadata"
        assert result.files_changed == 1
        file_changes = result.changes_by_file["app/workflow.py"]
        # A1 removed decorators
        assert "A1" in file_changes
        # A2 rewrote execute_activity_method
        assert "A2" in file_changes
        # A6 removed activities plumbing
        assert "A6" in file_changes

    def test_dry_run_does_not_write(self, tmp_path: Path) -> None:
        p = _write(
            tmp_path,
            "atlan-test-app/app/activities.py",
            "from temporalio import activity\n\n"
            "class MyActivities:\n"
            "    @activity.defn\n"
            "    async def fetch_databases(self, workflow_args):\n"
            "        pass\n",
        )
        original = p.read_text()
        root = tmp_path / "atlan-test-app"
        result = run_codemods(root, dry_run=True)
        assert p.read_text() == original  # File unchanged
        assert result.files_changed == 1  # But changes detected

    def test_writes_files_when_not_dry_run(self, tmp_path: Path) -> None:
        p = _write(
            tmp_path,
            "atlan-test-app/app/activities.py",
            "from temporalio import activity\n\n"
            "class MyActivities:\n"
            "    @activity.defn\n"
            "    async def fetch_databases(self, workflow_args):\n"
            "        pass\n",
        )
        original = p.read_text()
        root = tmp_path / "atlan-test-app"
        run_codemods(root, dry_run=False)
        assert p.read_text() != original  # File was modified

    def test_skip_a7_skips_entry_point(self, tmp_path: Path) -> None:
        _write(
            tmp_path,
            "atlan-test-app/main.py",
            "from application_sdk.application import BaseApplication\n\n"
            "async def main():\n"
            "    app = BaseApplication(name='test')\n"
            "    await app.setup_workflow(workflow_and_activities_classes=[(WF, ACT)])\n"
            "    await app.start(workflow_class=WF)\n",
        )
        root = tmp_path / "atlan-test-app"
        result = run_codemods(root, skip=["A7"])
        # With A7 skipped, main.py should not have been changed
        main_changes = result.changes_by_file.get("main.py", {})
        assert "A7" not in main_changes

    def test_parse_error_recorded_in_errors(self, tmp_path: Path) -> None:
        _write(
            tmp_path,
            "atlan-test-app/app/broken.py",
            "def this is not valid python!!!\n",
        )
        root = tmp_path / "atlan-test-app"
        result = run_codemods(root)
        assert len(result.errors) == 1
        assert "broken.py" in result.errors[0]

    def test_connector_type_override(self, tmp_path: Path) -> None:
        _write(
            tmp_path,
            "atlan-test-app/app/activities.py",
            "from temporalio import activity\n\n"
            "class MyActivities:\n"
            "    @activity.defn\n"
            "    async def fetch_databases(self, workflow_args):\n"
            "        return ActivityStatistics(total_record_count=0)\n",
        )
        root = tmp_path / "atlan-test-app"
        result = run_codemods(root, connector_type="sql_metadata")
        assert result.connector_type == "sql_metadata"


# ---------------------------------------------------------------------------
# File collection: skip rules apply only below the root
# ---------------------------------------------------------------------------

_ACTIVITIES_SOURCE = (
    "from temporalio import activity\n\n"
    "class MyActivities:\n"
    "    @activity.defn\n"
    "    async def fetch_databases(self, workflow_args):\n"
    "        pass\n"
)


class TestCollectionUnderDottedAncestor:
    def test_app_under_dotted_ancestor_is_migrated(self, tmp_path: Path) -> None:
        # An app checked out under a dot-directory (e.g. .claude/worktrees/)
        # must still be migrated: the skip rules apply to directories inside
        # the root, never to the root's own ancestors.
        _write(tmp_path, ".hidden/app/app/activities.py", _ACTIVITIES_SOURCE)
        root = tmp_path / ".hidden" / "app"
        result = run_codemods(root, dry_run=True)
        assert result.errors == []
        assert result.files_changed > 0
        assert "app/activities.py" in result.changes_by_file

    def test_skip_dirs_inside_root_are_still_skipped(self, tmp_path: Path) -> None:
        root = tmp_path / ".hidden" / "app"
        _write(root, "app/activities.py", _ACTIVITIES_SOURCE)
        for skipped in (
            ".venv",
            "venv",
            "site-packages",
            ".git",
            "node_modules",
            "__pycache__",
            ".cache",
        ):
            _write(root, f"{skipped}/pkg/activities.py", _ACTIVITIES_SOURCE)
        result = run_codemods(root, dry_run=True)
        assert list(result.changes_by_file) == ["app/activities.py"]


# ---------------------------------------------------------------------------
# Connector type per file, from the v2 base of the classes it defines
# ---------------------------------------------------------------------------

_METADATA_ACTIVITIES = (
    "from temporalio import activity\n"
    "from application_sdk.activities.metadata_extraction.sql import (\n"
    "    BaseSQLMetadataExtractionActivities,\n"
    ")\n\n"
    "class MetadataActivities(BaseSQLMetadataExtractionActivities):\n"
    "    @activity.defn\n"
    "    async def fetch_tables(self, workflow_args):\n"
    "        pass\n"
)

_QUERY_ACTIVITIES = (
    "from temporalio import activity\n"
    "from application_sdk.activities.query_extraction.sql import (\n"
    "    SQLQueryExtractionActivities,\n"
    ")\n\n"
    "class QueryActivities(SQLQueryExtractionActivities):\n"
    "    @activity.defn\n"
    "    async def fetch_queries(self, workflow_args):\n"
    "        pass\n"
)

_INCREMENTAL_WORKFLOW = (
    "from temporalio import workflow\n"
    "from application_sdk.workflows.metadata_extraction.incremental_sql import (\n"
    "    IncrementalSQLMetadataExtractionWorkflow,\n"
    ")\n\n"
    "@workflow.defn\n"
    "class MyWorkflow(IncrementalSQLMetadataExtractionWorkflow):\n"
    "    pass\n"
)


class TestPerFileConnectorType:
    def test_two_workflow_app_rewrites_query_signatures(self, tmp_path: Path) -> None:
        root = tmp_path / "atlan-test-app"
        _write(root, "app/activities.py", _METADATA_ACTIVITIES)
        _write(root, "app/query.py", _QUERY_ACTIVITIES)

        result = run_codemods(root, dry_run=True)

        # The app fingerprints as sql_metadata ...
        assert result.connector_type == "sql_metadata"
        # ... but the query file takes the type of its own v2 base.
        assert result.connector_type_by_file == {"app/query.py": "sql_query"}
        query = result.changes_by_file["app/query.py"]
        assert "Added @task(timeout_seconds=3600) to fetch_queries" in query["A1"]
        assert (
            "Rewrote fetch_queries param: workflow_args → input: QueryFetchInput"
            in query["A3"]
        )
        assert "Updated fetch_queries return type → QueryFetchOutput" in query["A3"]
        metadata = result.changes_by_file["app/activities.py"]
        assert (
            "Rewrote fetch_tables param: workflow_args → input: FetchTablesInput"
            in metadata["A3"]
        )
        assert result.unresolved_methods == []

    def test_incremental_app_rewrites_fetch_tables(self, tmp_path: Path) -> None:
        root = tmp_path / "atlan-test-app"
        _write(root, "app/workflow.py", _INCREMENTAL_WORKFLOW)
        _write(
            root,
            "app/activities.py",
            "from temporalio import activity\n\n"
            "class MyActivities:\n"
            "    @activity.defn\n"
            "    async def fetch_tables(self, workflow_args):\n"
            "        pass\n"
            "    @activity.defn\n"
            "    async def fetch_databases(self, workflow_args):\n"
            "        pass\n",
        )

        result = run_codemods(root, dry_run=True)

        assert result.connector_type == "incremental_sql"
        changes = result.changes_by_file["app/activities.py"]
        assert "Added @task(timeout_seconds=1800) to fetch_tables" in changes["A1"]
        assert (
            "Rewrote fetch_tables param: workflow_args → input: FetchTablesIncrementalInput"
            in changes["A3"]
        )
        assert "Updated fetch_tables return type → FetchTablesOutput" in changes["A3"]
        # Methods incremental shares with sql_metadata take that contract.
        assert "Added @task(timeout_seconds=1800) to fetch_databases" in changes["A1"]
        assert (
            "Rewrote fetch_databases param: workflow_args → input: FetchDatabasesInput"
            in changes["A3"]
        )
        assert result.unresolved_methods == []

    def test_override_applies_to_every_file(self, tmp_path: Path) -> None:
        root = tmp_path / "atlan-test-app"
        _write(root, "app/activities.py", _METADATA_ACTIVITIES)
        _write(root, "app/query.py", _QUERY_ACTIVITIES)

        result = run_codemods(root, connector_type="sql_metadata", dry_run=True)

        assert result.connector_type_by_file == {}
        assert "A3" not in result.changes_by_file["app/query.py"]
        assert result.unresolved_methods == [
            "app/query.py:8: QueryActivities.fetch_queries (no sql_metadata contract)"
        ]


class TestUnresolvedMethods:
    def test_custom_activity_is_listed(self, tmp_path: Path) -> None:
        root = tmp_path / "atlan-test-app"
        _write(
            root,
            "app/activities.py",
            "from temporalio import activity\n"
            "from x import BaseSQLMetadataExtractionActivities\n\n"
            "class A(BaseSQLMetadataExtractionActivities):\n"
            "    @activity.defn\n"
            "    async def fetch_tables(self, workflow_args):\n"
            "        pass\n\n"
            "    @activity.defn(name='custom')\n"
            "    async def fetch_custom_lineage(self, workflow_args):\n"
            "        pass\n\n"
            "    async def helper(self, workflow_args):\n"
            "        pass\n",
        )

        result = run_codemods(root, dry_run=True)

        assert result.unresolved_methods == [
            "app/activities.py:10: A.fetch_custom_lineage (no sql_metadata contract)"
        ]
        assert "unresolved_methods" in result.to_dict()

    def test_cli_prints_unresolved(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        root = tmp_path / "atlan-test-app"
        _write(
            root,
            "app/activities.py",
            "from temporalio import activity\n\n"
            "class A:\n"
            "    @activity.defn\n"
            "    async def do_thing(self, workflow_args):\n"
            "        pass\n",
        )

        main([str(root), "--dry-run", "--no-color"])

        out = capsys.readouterr().out
        assert "UNRESOLVED: app/activities.py:5: A.do_thing" in out
        assert "1 unresolved method(s)" in out


class TestIncrementalRun:
    def test_incremental_workflow_run_takes_incremental_contract(
        self, tmp_path: Path
    ) -> None:
        root = tmp_path / "atlan-test-app"
        _write(
            root,
            "app/workflow.py",
            "from temporalio import workflow\n"
            "from x import IncrementalSQLMetadataExtractionWorkflow\n\n"
            "@workflow.defn\n"
            "class MyWorkflow(IncrementalSQLMetadataExtractionWorkflow):\n"
            "    @workflow.run\n"
            "    async def run(self, workflow_config):\n"
            "        pass\n",
        )

        result = run_codemods(root, dry_run=True)

        a3 = result.changes_by_file["app/workflow.py"]["A3"]
        assert (
            "Rewrote run param: workflow_config → input: IncrementalExtractionInput"
            in a3
        )
        assert "Updated run return type → IncrementalExtractionOutput" in a3
        assert result.unresolved_methods == []


class TestMixedTypeFile:
    def test_mixed_file_takes_app_type_and_lists_other_types_methods(
        self, tmp_path: Path
    ) -> None:
        root = tmp_path / "atlan-test-app"
        _write(
            root,
            "app/activities.py",
            "from temporalio import activity\n"
            "from x import BaseSQLMetadataExtractionActivities\n"
            "from x import SQLQueryExtractionActivities\n\n"
            "class M(BaseSQLMetadataExtractionActivities):\n"
            "    @activity.defn\n"
            "    async def fetch_tables(self, workflow_args):\n"
            "        pass\n\n"
            "class Q(SQLQueryExtractionActivities):\n"
            "    @activity.defn\n"
            "    async def fetch_queries(self, workflow_args):\n"
            "        pass\n",
        )

        result = run_codemods(root, dry_run=True)

        assert result.connector_type == "sql_metadata"
        assert result.connector_type_by_file == {}
        a3 = result.changes_by_file["app/activities.py"]["A3"]
        assert any("FetchTablesInput" in c for c in a3)
        assert not any("fetch_queries" in c for c in a3)
        assert result.unresolved_methods == [
            "app/activities.py:12: Q.fetch_queries (no sql_metadata contract)"
        ]
