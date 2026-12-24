"""Unit tests for SQLAppE2ETest, build_seed_dag, build_agent_json, FullDAGOutcome."""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from application_sdk.testing.e2e.base import FullDAGOutcome
from application_sdk.testing.e2e.payload import (
    AgentSpec,
    ConnectionSpec,
    DatabaseSpec,
    RunMode,
    build_agent_json,
    build_seed_dag,
)
from application_sdk.testing.e2e.sql_app import SQLAppE2ETest
from application_sdk.testing.harness.automation_engine import (
    DAGNodeStatus,
    DAGRunStatus,
)
from tests.unit.testing._ae_fakes import numbered

_CONNECTION = ConnectionSpec(
    name="e2e-ci-mysql-1",
    qualified_name="default/mysql/e2e-ci-1",
    connector_name="mysql",
    source_logo="https://assets.atlan.com/assets/mysql.png",
    admin_roles=("role-guid-123",),
)

_DATABASE = DatabaseSpec(
    host="db.example.com",
    port=3306,
    username="user",
    password="pass",
)

_AGENT = AgentSpec(agent_name="mysql-e2e-ci-1")


# ---------------------------------------------------------------------------
# FullDAGOutcome
# ---------------------------------------------------------------------------


class TestFullDAGOutcome:
    def test_succeeded_when_all_nodes_ok_and_connection_in_atlas(self) -> None:
        result = numbered(DAGRunStatus.SUCCEEDED, DAGNodeStatus.SUCCEEDED)
        outcome = FullDAGOutcome(
            ae_result=result,
            connection_qualified_name="default/mysql/1",
            connection_in_atlas=True,
        )
        assert outcome.succeeded is True

    def test_not_succeeded_when_connection_missing(self) -> None:
        result = numbered(DAGRunStatus.SUCCEEDED, DAGNodeStatus.SUCCEEDED)
        outcome = FullDAGOutcome(
            ae_result=result,
            connection_qualified_name="default/mysql/1",
            connection_in_atlas=False,
        )
        assert outcome.succeeded is False

    def test_not_succeeded_when_node_failed(self) -> None:
        result = numbered(
            DAGRunStatus.FAILED, DAGNodeStatus.SUCCEEDED, DAGNodeStatus.FAILED
        )
        outcome = FullDAGOutcome(
            ae_result=result,
            connection_qualified_name="default/mysql/1",
            connection_in_atlas=True,
        )
        assert outcome.succeeded is False

    def test_default_asset_counts_empty(self) -> None:
        result = numbered(DAGRunStatus.SUCCEEDED, DAGNodeStatus.SUCCEEDED)
        outcome = FullDAGOutcome(
            ae_result=result,
            connection_qualified_name="default/mysql/1",
            connection_in_atlas=True,
        )
        assert outcome.asset_counts == {}

    def test_lineage_present_false_by_default(self) -> None:
        result = numbered(DAGRunStatus.SUCCEEDED, DAGNodeStatus.SUCCEEDED)
        outcome = FullDAGOutcome(
            ae_result=result,
            connection_qualified_name="default/mysql/1",
            connection_in_atlas=True,
        )
        assert outcome.lineage_present is False


# ---------------------------------------------------------------------------
# build_agent_json
# ---------------------------------------------------------------------------


class TestBuildAgentJson:
    def test_basic_fields_present(self) -> None:
        result = build_agent_json(_DATABASE, _AGENT, "mysql")
        assert result["host"] == "db.example.com"
        assert result["port"] == 3306
        assert result["auth-type"] == "basic"
        assert result["agent-name"] == "mysql-e2e-ci-1"
        assert result["agent-type"] == "new-app-framework"

    def test_sdr_credential_keys_use_connector_name(self) -> None:
        result = build_agent_json(_DATABASE, _AGENT, "mysql")
        assert result["basic.username"] == "SDR_MYSQL_USERNAME"
        assert result["basic.password"] == "SDR_MYSQL_PASSWORD"

    def test_connector_name_uppercased_in_sdr_keys(self) -> None:
        result = build_agent_json(_DATABASE, _AGENT, "mssql")
        assert result["basic.username"] == "SDR_MSSQL_USERNAME"
        assert result["basic.password"] == "SDR_MSSQL_PASSWORD"

    def test_agent_spec_fields_propagated(self) -> None:
        agent = AgentSpec(
            agent_name="my-agent",
            key_type="multi-key",
            aws_auth_method="role",
            azure_auth_method="service_principal",
        )
        result = build_agent_json(_DATABASE, agent, "mysql")
        assert result["key-type"] == "multi-key"
        assert result["aws-auth-method"] == "role"
        assert result["azure-auth-method"] == "service_principal"


# ---------------------------------------------------------------------------
# build_seed_dag
# ---------------------------------------------------------------------------


class TestBuildSeedDag:
    def test_returns_five_standard_nodes(self) -> None:
        dag = build_seed_dag(
            connector_short_name="mysql",
            extract_task_queue="atlan-mysql-agent-1",
            connection=_CONNECTION,
        )
        assert set(dag.keys()) == {
            "extract",
            "qi",
            "publish",
            "lineage-app",
            "lineage-publish",
        }

    def test_extract_task_queue_set_on_extract_node(self) -> None:
        dag = build_seed_dag(
            connector_short_name="mysql",
            extract_task_queue="atlan-mysql-agent-99",
            connection=_CONNECTION,
        )
        assert dag["extract"]["inputs"]["task_queue"] == "atlan-mysql-agent-99"
        assert dag["extract"]["app_task_queue"] == "atlan-mysql-agent-99"

    def test_extract_workflow_type_defaults_to_connector_name(self) -> None:
        dag = build_seed_dag(
            connector_short_name="mysql",
            extract_task_queue="atlan-mysql-agent-1",
            connection=_CONNECTION,
        )
        assert dag["extract"]["inputs"]["workflow_type"] == "mysql"

    def test_extract_workflow_type_override(self) -> None:
        dag = build_seed_dag(
            connector_short_name="mysql",
            extract_task_queue="atlan-mysql-agent-1",
            connection=_CONNECTION,
            extract_workflow_type="mysql-metadata-extractor",
        )
        assert dag["extract"]["inputs"]["workflow_type"] == "mysql-metadata-extractor"

    def test_connection_qualified_name_in_qi_args(self) -> None:
        dag = build_seed_dag(
            connector_short_name="mysql",
            extract_task_queue="atlan-mysql-agent-1",
            connection=_CONNECTION,
        )
        assert (
            dag["qi"]["inputs"]["args"]["connection_qualified_name"]
            == "default/mysql/e2e-ci-1"
        )

    def test_agent_mode_includes_agent_json_in_extract_args(self) -> None:
        dag = build_seed_dag(
            connector_short_name="mysql",
            extract_task_queue="atlan-mysql-agent-1",
            connection=_CONNECTION,
            mode=RunMode.AGENT,
            agent=_AGENT,
            database=_DATABASE,
        )
        assert "agent_json" in dag["extract"]["inputs"]["args"]
        assert (
            dag["extract"]["inputs"]["args"]["agent_json"]["host"] == "db.example.com"
        )

    def test_direct_mode_omits_agent_json(self) -> None:
        dag = build_seed_dag(
            connector_short_name="mysql",
            extract_task_queue="atlan-mysql-agent-1",
            connection=_CONNECTION,
            mode=RunMode.DIRECT,
        )
        assert "agent_json" not in dag["extract"]["inputs"]["args"]

    def test_publish_task_queue_propagated(self) -> None:
        dag = build_seed_dag(
            connector_short_name="mysql",
            extract_task_queue="atlan-mysql-agent-1",
            publish_task_queue="atlan-publish-staging",
            connection=_CONNECTION,
        )
        assert dag["publish"]["inputs"]["task_queue"] == "atlan-publish-staging"
        assert dag["lineage-publish"]["inputs"]["task_queue"] == "atlan-publish-staging"

    def test_lineage_app_depends_on_qi_and_publish(self) -> None:
        dag = build_seed_dag(
            connector_short_name="mysql",
            extract_task_queue="atlan-mysql-agent-1",
            connection=_CONNECTION,
        )
        conditions = dag["lineage-app"]["depends_on"]["and_conditions"]
        node_ids = {c["node_id"] for c in conditions}
        assert node_ids == {"qi", "publish"}

    def test_omits_args_qi_and_lineage_no_longer_read(self) -> None:
        dag = build_seed_dag(
            connector_short_name="mysql",
            extract_task_queue="atlan-mysql-agent-1",
            connection=_CONNECTION,
        )
        qi_args = dag["qi"]["inputs"]["args"]
        assert not {"timestamp_key", "parsing_mode"} & qi_args.keys()
        assert "cache_path" not in dag["lineage-app"]["inputs"]["args"]

    def test_qi_parsing_mode_warns_and_is_ignored(self) -> None:
        with pytest.warns(DeprecationWarning, match="qi_parsing_mode"):
            dag = build_seed_dag(
                connector_short_name="mysql",
                extract_task_queue="atlan-mysql-agent-1",
                connection=_CONNECTION,
                qi_parsing_mode="competitive",
            )
        assert "parsing_mode" not in dag["qi"]["inputs"]["args"]


# ---------------------------------------------------------------------------
# SQLAppE2ETest
# ---------------------------------------------------------------------------


class _ConcreteSQLTest(SQLAppE2ETest):
    connector_short_name = "mysql"
    argo_package_name = "@atlan/mysql"
    argo_template_name = "atlan-mysql"
    mode = RunMode.AGENT
    app_service_url = "http://mysql.svc"
    connector_config_name = "atlan-connectors-mysql"

    def database_spec(self) -> DatabaseSpec:
        return _DATABASE

    def _credential_body(self):
        return None

    @staticmethod
    def _resolve_admin_role_guid() -> str:
        return "role-guid-123"


@pytest.fixture(autouse=True)
def _restore_class_mode() -> Iterator[None]:
    """Put ``_ConcreteSQLTest.mode`` back after a test rebinds the ClassVar.

    ``_make_test`` sets the mode on the *class*, not the instance, so without
    this every test leaks its mode into the shared class default and a later
    reader of that default becomes order-dependent.
    """
    original = _ConcreteSQLTest.mode
    try:
        yield
    finally:
        _ConcreteSQLTest.mode = original


class TestSQLAppE2ETestHooks:
    def _make_test(self, mode: RunMode = RunMode.AGENT) -> _ConcreteSQLTest:
        t = _ConcreteSQLTest()
        t.run_id = 1
        t.connection_qualified_name = "default/mysql/1"
        t.connection_display_name = "mysql-1"
        t._admin_role_guid = "role-guid-123"
        t.__class__.mode = mode
        return t

    def test_agent_spec_returns_none_in_direct_mode(self) -> None:
        t = self._make_test(RunMode.DIRECT)
        assert t.agent_spec() is None

    def test_agent_spec_returns_agent_in_agent_mode(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # Deployment env absent → run_id template path.
        monkeypatch.delenv("ATLAN_APPLICATION_NAME", raising=False)
        monkeypatch.delenv("ATLAN_DEPLOYMENT_NAME", raising=False)
        t = self._make_test(RunMode.AGENT)
        spec = t.agent_spec()
        assert spec is not None
        assert "mysql" in spec.agent_name
        assert str(t.run_id) in spec.agent_name

    def test_agent_spec_prefers_env_derivation_when_deployment_set(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # Per-leg isolation: when the worker's ATLAN_APPLICATION_NAME +
        # ATLAN_DEPLOYMENT_NAME are set, the agent name (and thus the extract
        # queue) is derived from them — not the run_id template — so SQL matrix
        # legs land on their own per-leg queue.
        monkeypatch.setenv("ATLAN_APPLICATION_NAME", "mysql")
        monkeypatch.setenv("ATLAN_DEPLOYMENT_NAME", "e2e-full-ci-1-connection-reuse")
        t = self._make_test(RunMode.AGENT)
        spec = t.agent_spec()
        assert spec is not None
        assert spec.agent_name == "mysql-e2e-full-ci-1-connection-reuse"

    def test_connection_spec_uses_admin_role_guid(self) -> None:
        t = self._make_test()
        spec = t.connection_spec()
        assert "role-guid-123" in spec.admin_roles

    def test_connection_spec_falls_back_to_auto_admin_users(self) -> None:
        """A suite that pins no admin users still gets the API token on the ACL.

        Without this the spec ships an EMPTY adminUsers, the publish path
        creates the connection with only its own service account as admin, and
        teardown_method — running as the API token — cannot purge it. Atlas
        answers ATLAS-403-00-001 and the connection plus every descendant is
        orphaned while the leg still passes.
        """
        t = self._make_test()
        assert not t.connection_admin_users  # suite pins none
        t._auto_admin_users = ("service-account-apikey-abc",)
        spec = t.connection_spec()
        assert spec.admin_users == ("service-account-apikey-abc",)

    def test_connection_spec_prefers_explicit_admin_users(self) -> None:
        """An explicit class-level ACL still wins over the fallback."""
        t = self._make_test()
        t.__class__.connection_admin_users = ("explicit-user",)
        try:
            t._auto_admin_users = ("service-account-apikey-abc",)
            spec = t.connection_spec()
            assert spec.admin_users == ("explicit-user",)
        finally:
            t.__class__.connection_admin_users = ()

    def test_connection_spec_survives_missing_auto_admin_users(self) -> None:
        """No setup_method run (hence no _auto_admin_users) must not explode."""
        t = self._make_test()
        assert not hasattr(t, "_auto_admin_users")
        spec = t.connection_spec()
        assert spec.admin_users == ()

    def test_mustache_substitutions_returns_sql_type(self) -> None:
        from application_sdk.testing.e2e.substitutions import SQLMustacheSubstitutions

        t = self._make_test()
        subs = t._mustache_substitutions()
        assert isinstance(subs, SQLMustacheSubstitutions)

    def test_build_legacy_seed_dag_returns_five_nodes(self) -> None:
        t = self._make_test()
        agent = t.agent_spec()
        assert agent is not None
        extract_queue = f"atlan-{agent.agent_name}"
        dag = t._build_legacy_seed_dag(extract_queue)
        assert set(dag.keys()) == {
            "extract",
            "qi",
            "publish",
            "lineage-app",
            "lineage-publish",
        }

    def test_build_legacy_seed_dag_sets_extract_queue(self) -> None:
        t = self._make_test()
        dag = t._build_legacy_seed_dag("atlan-mysql-ci-agent-1")
        assert dag["extract"]["inputs"]["task_queue"] == "atlan-mysql-ci-agent-1"


# ---------------------------------------------------------------------------
# SQLAppE2ETest.agent_json — the hook that feeds build_ae_payload's agent branch
# ---------------------------------------------------------------------------


def _submit_params(payload: dict) -> dict[str, object]:
    tasks = payload["spec"]["templates"][0]["dag"]["tasks"]
    return {p["name"]: p["value"] for p in tasks[0]["arguments"]["parameters"]}


class TestSQLAppAgentJsonHook:
    """One derivation: the mustache blob and the flat AE rows share a source.

    Before the hook was wired, ``BaseE2ETest.agent_json()`` returned None for
    every SQL connector, ``build_ae_payload`` skipped its whole agent branch,
    and each connector overrode ``_build_ae_payload`` to re-append the routing
    rows by hand — a second derivation that could drift from the blob.
    """

    def _make_test(self, mode: RunMode = RunMode.AGENT) -> _ConcreteSQLTest:
        t = _ConcreteSQLTest()
        t.run_id = 1
        t.connection_qualified_name = "default/mysql/1"
        t.connection_display_name = "mysql-1"
        t._admin_role_guid = "role-guid-123"
        t.__class__.mode = mode
        return t

    def test_returns_none_in_direct_mode(self) -> None:
        assert self._make_test(RunMode.DIRECT).agent_json() is None

    def test_matches_build_agent_json(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.delenv("ATLAN_APPLICATION_NAME", raising=False)
        monkeypatch.delenv("ATLAN_DEPLOYMENT_NAME", raising=False)
        t = self._make_test(RunMode.AGENT)
        agent = t.agent_spec()
        assert agent is not None
        assert t.agent_json() == build_agent_json(_DATABASE, agent, "mysql")

    def test_mustache_blob_comes_from_the_same_hook(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv("ATLAN_APPLICATION_NAME", raising=False)
        monkeypatch.delenv("ATLAN_DEPLOYMENT_NAME", raising=False)
        t = self._make_test(RunMode.AGENT)
        subs = t._mustache_substitutions()
        assert subs.model_dump(by_alias=True)["{{agent-json}}"] == t.agent_json()

    def test_subclass_emits_routing_rows_with_no_payload_override(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The point of the issue: no ``_build_ae_payload`` override needed."""
        monkeypatch.delenv("ATLAN_APPLICATION_NAME", raising=False)
        monkeypatch.delenv("ATLAN_DEPLOYMENT_NAME", raising=False)
        assert "_build_ae_payload" not in vars(_ConcreteSQLTest)
        t = self._make_test(RunMode.AGENT)
        agent = t.agent_spec()
        assert agent is not None

        params = _submit_params(t._build_ae_payload("mysql-slug"))

        assert params["agent-json.host"] == _DATABASE.host
        assert params["agent-json.port"] == _DATABASE.port
        assert params["agent-json.auth-type"] == _DATABASE.auth_type
        assert params["agent-json.agent-name"] == agent.agent_name
        assert params["agent-json.agent-type"] == agent.agent_type
        assert params["agent-json.key-type"] == agent.key_type
        assert params["agent-json.aws-auth-method"] == agent.aws_auth_method
        assert params["agent-json.azure-auth-method"] == agent.azure_auth_method
        assert params["credential-guid.auth-type"] == _DATABASE.auth_type
        assert params["credential-guid.credential-type"] == "atlan-connectors-mysql"

    def test_blob_and_flat_rows_agree(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Same source, so the JSON blob cannot disagree with the flat rows."""
        import msgspec

        monkeypatch.delenv("ATLAN_APPLICATION_NAME", raising=False)
        monkeypatch.delenv("ATLAN_DEPLOYMENT_NAME", raising=False)
        t = self._make_test(RunMode.AGENT)
        params = _submit_params(t._build_ae_payload("mysql-slug"))
        blob = msgspec.json.decode(params["agent-json"])
        assert blob == t.agent_json()
        for key, value in blob.items():
            flat = f"agent-json.{key}"
            if flat in params:
                assert params[flat] == value

    def test_direct_mode_emits_no_routing_rows(self) -> None:
        t = self._make_test(RunMode.DIRECT)
        params = _submit_params(t._build_ae_payload("mysql-slug"))
        assert not [k for k in params if k.startswith("agent-json.")]
        assert not [k for k in params if k.startswith("credential-guid.")]
