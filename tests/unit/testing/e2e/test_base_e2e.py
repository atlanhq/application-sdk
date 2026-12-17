"""Unit tests for BaseE2ETest — manifest loader and substitution walker.

Covers the two methods the review flagged as uncovered (TEST-001/G4):
  - ``_apply_mustache_subs``: recursive {{...}} replacement
  - ``_seed_dag_from_manifest``: manifest JSON loading + queue patching + subs

Also covers the extract task queue, agent identity, connection QN, entrypoint
and connector-config-name derivation. Setup tiers and warnings live in
``test_base_e2e_setup.py``, the progress watchdog in
``test_base_e2e_watchdog.py``, teardown in ``test_base_e2e_teardown.py``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import msgspec
import pytest

from application_sdk.testing.e2e._errors import (
    HarnessMethodNotImplementedError,
    ManifestDagMissingError,
    ManifestFileNotFoundError,
)
from application_sdk.testing.e2e.credential import CredentialBody
from application_sdk.testing.e2e.payload import AgentSpec, DatabaseSpec, RunMode
from application_sdk.testing.harness import identity as identity_mod
from tests.unit.private_stdlib import private_stdlib
from tests.unit.testing.e2e._base_e2e_support import (
    _AgentModeE2ETest,
    _ConcreteE2ETest,
)

# ---------------------------------------------------------------------------
# _apply_mustache_subs
# ---------------------------------------------------------------------------


class TestApplyMustacheSubs:
    """Recursive {{...}} replacement — exact-match only, no partial substitution."""

    def setup_method(self) -> None:
        self.harness = _ConcreteE2ETest()

    def test_replaces_matching_string(self) -> None:
        assert self.harness._apply_mustache_subs("{{foo}}", {"{{foo}}": "bar"}) == "bar"

    def test_leaves_non_matching_string(self) -> None:
        assert (
            self.harness._apply_mustache_subs("{{foo}}", {"{{other}}": "bar"})
            == "{{foo}}"
        )

    def test_partial_match_not_substituted(self) -> None:
        # Only whole-string matches are replaced; substrings are left alone.
        result = self.harness._apply_mustache_subs(
            "prefix-{{foo}}-suffix", {"{{foo}}": "bar"}
        )
        assert result == "prefix-{{foo}}-suffix"

    def test_recurses_into_dict_values(self) -> None:
        result = self.harness._apply_mustache_subs(
            {"key": "{{val}}", "nested": {"k2": "{{v2}}"}},
            {"{{val}}": "a", "{{v2}}": 42},
        )
        assert result == {"key": "a", "nested": {"k2": 42}}

    def test_dict_keys_are_not_substituted(self) -> None:
        result = self.harness._apply_mustache_subs(
            {"{{foo}}": "literal-key"}, {"{{foo}}": "bar"}
        )
        # Values are substituted but keys are preserved.
        assert result == {"{{foo}}": "literal-key"}

    def test_recurses_into_list(self) -> None:
        result = self.harness._apply_mustache_subs(
            ["{{x}}", "unchanged", {"y": "{{x}}"}],
            {"{{x}}": "replaced"},
        )
        assert result == ["replaced", "unchanged", {"y": "replaced"}]

    def test_non_string_scalar_passthrough(self) -> None:
        assert self.harness._apply_mustache_subs(42, {"{{foo}}": "bar"}) == 42

    def test_none_passthrough(self) -> None:
        assert self.harness._apply_mustache_subs(None, {"{{foo}}": "bar"}) is None

    def test_replacement_value_can_be_dict(self) -> None:
        payload = {"conn": "{{connection}}"}
        subs = {"{{connection}}": {"typeName": "Connection", "attributes": {}}}
        result = self.harness._apply_mustache_subs(payload, subs)
        assert result["conn"]["typeName"] == "Connection"


# ---------------------------------------------------------------------------
# _seed_dag_from_manifest
# ---------------------------------------------------------------------------


def _write_manifest(tmp_path: Path, dag: dict[str, Any]) -> Path:
    manifest = tmp_path / "manifest.json"
    manifest.write_text(msgspec.json.encode({"dag": dag}).decode())
    return manifest


class TestSeedDagFromManifest:
    """Manifest loader: file resolution, queue patching, mustache substitution."""

    def setup_method(self) -> None:
        self.harness = _ConcreteE2ETest()
        self.harness.tenant_deployment_name = "production"  # type: ignore[attr-defined]

    # --- error paths -------------------------------------------------------

    def test_missing_file_raises(self) -> None:
        self.harness.manifest_path = "/no/such/file/manifest.json"  # type: ignore[attr-defined]
        with pytest.raises(ManifestFileNotFoundError):
            self.harness._seed_dag_from_manifest("atlan-openapi-agent-1")

    def test_missing_dag_key_raises(self, tmp_path: Path) -> None:
        manifest = tmp_path / "manifest.json"
        manifest.write_text(msgspec.json.encode({"other_key": {}}).decode())
        self.harness.manifest_path = str(manifest)  # type: ignore[attr-defined]
        with pytest.raises(ManifestDagMissingError):
            self.harness._seed_dag_from_manifest("atlan-openapi-agent-1")

    def test_empty_dag_raises(self, tmp_path: Path) -> None:
        manifest = tmp_path / "manifest.json"
        manifest.write_text(msgspec.json.encode({"dag": {}}).decode())
        self.harness.manifest_path = str(manifest)  # type: ignore[attr-defined]
        with pytest.raises(ManifestDagMissingError):
            self.harness._seed_dag_from_manifest("atlan-openapi-agent-1")

    # --- happy path --------------------------------------------------------

    def test_extract_node_queue_replaced_with_caller_queue(
        self, tmp_path: Path
    ) -> None:
        dag: dict[str, Any] = {
            "extract": {
                "node_type": "workflow",
                "app_name": "openapi",
                "app_task_queue": "atlan-openapi-{deployment_name}",
                "inputs": {
                    "task_queue": "atlan-openapi-{deployment_name}",
                    "args": {},
                },
            }
        }
        self.harness.manifest_path = str(_write_manifest(tmp_path, dag))  # type: ignore[attr-defined]
        result = self.harness._seed_dag_from_manifest("atlan-openapi-agent-99")
        assert result["extract"]["inputs"]["task_queue"] == "atlan-openapi-agent-99"

    def test_non_extract_queue_substitutes_deployment_name(
        self, tmp_path: Path
    ) -> None:
        dag = {
            "publish": {
                "node_type": "workflow",
                "app_name": "publish",
                "app_task_queue": "atlan-publish-{deployment_name}",
                "inputs": {
                    "task_queue": "atlan-publish-{deployment_name}",
                    "args": {},
                },
            }
        }
        self.harness.manifest_path = str(_write_manifest(tmp_path, dag))  # type: ignore[attr-defined]
        result = self.harness._seed_dag_from_manifest("atlan-openapi-agent-1")
        assert result["publish"]["inputs"]["task_queue"] == "atlan-publish-production"

    def test_env_overrides_the_class_deployment_name(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # A tenant whose system apps are not registered under "production" is a
        # per-leg env var (from the cross-CSP tenant matrix), not a code change.
        monkeypatch.setenv("E2E_TENANT_DEPLOYMENT_NAME", "staging")
        dag = {
            "publish": {
                "node_type": "workflow",
                "app_name": "publish",
                "app_task_queue": "atlan-publish-{deployment_name}",
                "inputs": {
                    "task_queue": "atlan-publish-{deployment_name}",
                    "args": {},
                },
            }
        }
        self.harness.manifest_path = str(_write_manifest(tmp_path, dag))  # type: ignore[attr-defined]
        result = self.harness._seed_dag_from_manifest("atlan-openapi-agent-1")
        assert result["publish"]["inputs"]["task_queue"] == "atlan-publish-staging"

    @pytest.mark.parametrize("value", ["", "   "])
    def test_blank_env_falls_back_to_the_class_default(
        self, value: str, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # An unset GitHub Actions env var arrives as "", and an empty deployment
        # name would address `atlan-publish-` and fail far from its cause.
        monkeypatch.setenv("E2E_TENANT_DEPLOYMENT_NAME", value)
        assert self.harness.resolved_tenant_deployment_name() == "production"

    def test_unset_env_falls_back_to_the_class_default(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv("E2E_TENANT_DEPLOYMENT_NAME", raising=False)
        assert self.harness.resolved_tenant_deployment_name() == "production"

    def test_app_name_placeholder_substituted(self, tmp_path: Path) -> None:
        dag = {
            "extract": {
                "node_type": "workflow",
                "app_name": "{app_name}",
                "app_task_queue": "atlan-{app_name}-production",
                "inputs": {
                    "task_queue": "atlan-{app_name}-production",
                    "app_name": "{app_name}",
                    "args": {},
                },
            }
        }
        self.harness.manifest_path = str(_write_manifest(tmp_path, dag))  # type: ignore[attr-defined]
        result = self.harness._seed_dag_from_manifest("atlan-openapi-agent-1")
        assert result["extract"]["app_name"] == "openapi"
        assert result["extract"]["inputs"]["app_name"] == "openapi"

    def test_mustache_subs_applied_to_args(self, tmp_path: Path) -> None:
        dag = {
            "extract": {
                "node_type": "workflow",
                "app_name": "openapi",
                "app_task_queue": "atlan-openapi-production",
                "inputs": {
                    "task_queue": "atlan-openapi-production",
                    "args": {
                        "connection": "{{connection}}",
                        "static_value": "unchanged",
                    },
                },
            }
        }
        self.harness.manifest_path = str(_write_manifest(tmp_path, dag))  # type: ignore[attr-defined]
        result = self.harness._seed_dag_from_manifest("atlan-openapi-agent-1")
        args = result["extract"]["inputs"]["args"]
        # {{connection}} is replaced with the typed ConnectionRef dict.
        assert isinstance(args["connection"], dict)
        assert args["connection"]["typeName"] == "Connection"
        assert (
            args["connection"]["attributes"]["qualifiedName"]
            == "default/openapi/test-123"
        )
        # Static values pass through unchanged.
        assert args["static_value"] == "unchanged"

    def test_unresolved_mustache_key_left_as_is(self, tmp_path: Path) -> None:
        dag = {
            "extract": {
                "node_type": "workflow",
                "app_name": "openapi",
                "app_task_queue": "atlan-openapi-production",
                "inputs": {
                    "task_queue": "atlan-openapi-production",
                    "args": {"unknown_key": "{{no-such-sub}}"},
                },
            }
        }
        self.harness.manifest_path = str(_write_manifest(tmp_path, dag))  # type: ignore[attr-defined]
        result = self.harness._seed_dag_from_manifest("atlan-openapi-agent-1")
        # Keys absent from the subs model are left as literal strings.
        assert result["extract"]["inputs"]["args"]["unknown_key"] == "{{no-such-sub}}"

    def test_returns_all_dag_nodes(self, tmp_path: Path) -> None:
        dag = {
            "extract": {
                "node_type": "workflow",
                "app_name": "openapi",
                "app_task_queue": "atlan-openapi-production",
                "inputs": {"task_queue": "atlan-openapi-production", "args": {}},
            },
            "publish": {
                "node_type": "workflow",
                "app_name": "publish",
                "app_task_queue": "atlan-publish-{deployment_name}",
                "inputs": {"task_queue": "atlan-publish-{deployment_name}", "args": {}},
                "depends_on": {"node_id": "extract"},
            },
        }
        self.harness.manifest_path = str(_write_manifest(tmp_path, dag))  # type: ignore[attr-defined]
        result = self.harness._seed_dag_from_manifest("atlan-openapi-agent-1")
        assert set(result.keys()) == {"extract", "publish"}


# ---------------------------------------------------------------------------
# _extract_task_queue
# ---------------------------------------------------------------------------


class TestExtractTaskQueue:
    """The extract task queue is the single source of truth shared by the seed
    DAG and the stall-guard diagnostic (must match the deployed worker's queue).
    """

    def test_agent_mode_uses_agent_name(self) -> None:
        class _AgentModeTest(_ConcreteE2ETest):
            mode = RunMode.AGENT

            def agent_spec(self) -> AgentSpec:
                return AgentSpec(agent_name="openapi-e2e-full-ci-42")

        assert _AgentModeTest()._extract_task_queue() == "atlan-openapi-e2e-full-ci-42"

    def test_direct_mode_falls_back_to_connector_default(self) -> None:
        # _ConcreteE2ETest is RunMode.DIRECT → agent_spec() is None.
        assert _ConcreteE2ETest()._extract_task_queue() == "atlan-openapi-default"


class TestAgentSpecDerivation:
    """AGENT mode derives the agent identity — and therefore the extract queue —
    from the worker's ATLAN_APPLICATION_NAME + ATLAN_DEPLOYMENT_NAME env, so a
    per-leg ATLAN_DEPLOYMENT_NAME (set by the CI action) isolates each matrix
    leg's queue with no per-connector hard-coding. Mirrors
    application_sdk.main._derive_task_queue's atlan-{app}-{deployment} shape.
    """

    def test_derives_agent_name_and_queue_from_env(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("ATLAN_APPLICATION_NAME", "openapi")
        monkeypatch.setenv("ATLAN_DEPLOYMENT_NAME", "e2e-full-ci-42-connection-create")

        class _T(_ConcreteE2ETest):
            mode = RunMode.AGENT

        spec = _T().agent_spec()
        assert spec is not None
        assert spec.agent_name == "openapi-e2e-full-ci-42-connection-create"
        # The extract node lands on exactly the worker's atlan-{app}-{deployment}
        # queue (see _derive_task_queue), byte-for-byte.
        assert (
            _T()._extract_task_queue()
            == "atlan-openapi-e2e-full-ci-42-connection-create"
        )

    def test_distinct_deployment_yields_distinct_queues(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("ATLAN_APPLICATION_NAME", "openapi")

        class _T(_ConcreteE2ETest):
            mode = RunMode.AGENT

        monkeypatch.setenv("ATLAN_DEPLOYMENT_NAME", "e2e-full-ci-42-connection-create")
        create_q = _T()._extract_task_queue()
        monkeypatch.setenv("ATLAN_DEPLOYMENT_NAME", "e2e-full-ci-42-connection-reuse")
        reuse_q = _T()._extract_task_queue()
        assert create_q != reuse_q

    def test_subclass_override_still_wins(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("ATLAN_APPLICATION_NAME", "openapi")
        monkeypatch.setenv("ATLAN_DEPLOYMENT_NAME", "e2e-full-ci-42")

        class _T(_ConcreteE2ETest):
            mode = RunMode.AGENT

            def agent_spec(self) -> AgentSpec:
                return AgentSpec(agent_name="pinned-name")

        assert _T().agent_spec().agent_name == "pinned-name"

    # The fallback branch fires under three env conditions — deployment-only,
    # application-only, and both-absent — all resolving to the same run-id-keyed
    # name. Each is asserted separately so a future split of the branch can't
    # silently regress one. run_id is normally set by setup_method() from
    # GITHUB_RUN_ID; these minimal instances deliberately bypass setup_method
    # (see _ConcreteE2ETest), so they pin run_id as a class attribute rather than
    # mutating the instance post-construction. run_id must be an int — production
    # sets it via int(GITHUB_RUN_ID) (setup_method), so 42 matches that type.
    class _AgentModeFixed(_ConcreteE2ETest):
        mode = RunMode.AGENT
        run_id = 42

    def test_agent_mode_without_deployment_env_falls_back_to_run_id(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # APP set, DEPLOYMENT absent (a local run without the CI action) → the
        # two-var shape isn't derivable, so fall back to the run-id-keyed name
        # {connector}-{connection_name_prefix}-{run_id} rather than raising. This
        # is what lets connectors drop their agent_spec override entirely (T017).
        monkeypatch.setenv("ATLAN_APPLICATION_NAME", "openapi")
        monkeypatch.delenv("ATLAN_DEPLOYMENT_NAME", raising=False)

        spec = self._AgentModeFixed().agent_spec()
        assert spec is not None
        assert spec.agent_name == "openapi-e2e-full-ci-42"

    def test_agent_mode_without_application_env_falls_back_to_run_id(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # Symmetric branch: DEPLOYMENT set, APP absent → still not the two-var
        # shape, so the same run-id fallback applies.
        monkeypatch.delenv("ATLAN_APPLICATION_NAME", raising=False)
        monkeypatch.setenv("ATLAN_DEPLOYMENT_NAME", "e2e-full-ci-42-connection-create")

        spec = self._AgentModeFixed().agent_spec()
        assert spec is not None
        assert spec.agent_name == "openapi-e2e-full-ci-42"

    def test_agent_mode_without_any_env_falls_back_to_run_id(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # Both vars absent — a fully local run with no CI context at all. The
        # third and last trigger of the fallback branch; asserted explicitly so
        # the branch's coverage is complete, not just the two one-var cases.
        monkeypatch.delenv("ATLAN_APPLICATION_NAME", raising=False)
        monkeypatch.delenv("ATLAN_DEPLOYMENT_NAME", raising=False)

        spec = self._AgentModeFixed().agent_spec()
        assert spec is not None
        assert spec.agent_name == "openapi-e2e-full-ci-42"


class TestConnectionQnUniqueness:
    """The connection QN must be unique per test instance so parallel matrix
    legs (and overlapping same-ref runs) don't collide on one connection."""

    def _bootstrap_env(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("ATLAN_BASE_URL", "https://test.example.invalid")
        monkeypatch.setenv("ATLAN_API_KEY", "test-token")
        monkeypatch.setenv("GITHUB_RUN_ID", "9999999")

    def test_same_second_instances_get_distinct_numeric_qns(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        self._bootstrap_env(monkeypatch)

        # Freeze the clock so both instances share an epoch — the exact
        # same-second race two parallel matrix legs can hit. The random suffix
        # must still make them distinct.
        class _T(_ConcreteE2ETest):
            connection_admin_roles = ("test-admin-role-guid",)  # skip net lookup

        with private_stdlib(identity_mod, "time") as local_time:
            monkeypatch.setattr(local_time, "time", lambda: 1783979480.0)
            a = _T()
            a.setup_method()
            b = _T()
            b.setup_method()

        assert a.connection_qualified_name != b.connection_qualified_name
        for qn in (a.connection_qualified_name, b.connection_qualified_name):
            assert qn.startswith("default/openapi/")
            # Pure-numeric trailing segment so Atlas never rejects the name.
            assert qn.rsplit("/", 1)[-1].isdigit()


# ---------------------------------------------------------------------------
# _resolved_entrypoint — app-entrypoint derivation (pure logic, no I/O)
# ---------------------------------------------------------------------------


class TestResolvedEntrypoint:
    """A wrong parse silently degrades a multi-entrypoint connector to a bare
    manifest fetch (AE 404), so every derivation branch is covered here."""

    @pytest.mark.parametrize(
        ("entrypoint", "manifest_path", "expected"),
        [
            # Explicit entrypoint always wins; manifest_path is not consulted.
            ("crawler", "app/generated/miner/manifest.json", "crawler"),
            ("miner", "", "miner"),
            # Derived from a namespaced manifest subdir: <ep>/manifest.json.
            ("", "app/generated/miner/manifest.json", "miner"),
            ("", "some/root/app/generated/lineage/manifest.json", "lineage"),
            # Bare manifest (single-entrypoint) → no selector sent.
            ("", "app/generated/manifest.json", ""),
            # Unset manifest_path → no selector.
            ("", "", ""),
            # /generated/ marker present but the file isn't manifest.json.
            ("", "app/generated/miner/other.json", ""),
            # No /generated/ marker → can't derive → no selector.
            ("", "some/other/path/manifest.json", ""),
            # Deeper than one subdir under /generated/ → not a clean <ep>.
            ("", "app/generated/a/b/manifest.json", ""),
        ],
    )
    def test_derivation_branches(
        self, entrypoint: str, manifest_path: str, expected: str
    ) -> None:
        harness = _ConcreteE2ETest()
        harness.entrypoint = entrypoint  # type: ignore[misc]
        harness.manifest_path = manifest_path  # type: ignore[misc]

        assert harness._resolved_entrypoint() == expected


# ---------------------------------------------------------------------------
# agent_json() override → _build_ae_payload wiring
# ---------------------------------------------------------------------------


def _payload_params(payload: dict) -> dict[str, Any]:
    """Flatten the AE submit payload's task parameters to a name→value map."""
    tasks = payload["spec"]["templates"][0]["dag"]["tasks"]
    return {p["name"]: p["value"] for p in tasks[0]["arguments"]["parameters"]}


class TestAgentJsonOverrideReachesPayload:
    """The build_ae_payload(agent_json=...) mechanism is covered in isolation in
    test_harness_payload.py; this asserts the thin hook-forwarding — a subclass
    overriding agent_json() actually has that shape reach _build_ae_payload's
    submit body (not the AgentSpec-derived default)."""

    def test_custom_agent_json_shape_reaches_submit_payload(self) -> None:
        class _KeypairOverrideTest(_AgentModeE2ETest):
            def agent_json(self) -> dict[str, Any]:
                return {
                    "host": "db.example.com",
                    "port": 5432,
                    "auth-type": "keypair",
                    "agent-name": "openapi-e2e-ci-1234",
                    "agent-type": "new-app-framework",
                    "key-type": "single-key",
                    "secret-path": "openapi-credentials",
                }

        harness = _KeypairOverrideTest()
        # Attrs setup_method() normally derives — set directly so the test stays
        # hermetic (no env / no $admin-role network lookup).
        harness.run_id = 1234  # type: ignore[misc]
        harness.connection_display_name = "test-conn"  # type: ignore[misc]
        harness.connection_qualified_name = "default/openapi/1234"  # type: ignore[misc]

        params = _payload_params(harness._build_ae_payload("openapi-slug"))

        # The agent-json blob is the override verbatim, not the basic shape.
        blob = msgspec.json.decode(params["agent-json"])
        assert blob["auth-type"] == "keypair"
        assert blob["host"] == "db.example.com"
        assert blob["secret-path"] == "openapi-credentials"
        # And the flat routing rows the cluster template reads follow it.
        assert params["agent-json.auth-type"] == "keypair"
        assert params["agent-json.host"] == "db.example.com"


# ---------------------------------------------------------------------------
# resolved_connector_config_name — FND-857
# ---------------------------------------------------------------------------


class _NoDatabaseSpecTest(_ConcreteE2ETest):
    """A suite with no ``database_spec()`` hook at all (the common non-SQL shape)."""


class _LegacyFieldOnlyTest(_ConcreteE2ETest):
    """Declares the credential-config name only on the deprecated spec field.

    This is the metabase shape: a plain ``BaseE2ETest`` subclass that defines
    ``database_spec()`` ad hoc (there is no such hook on the base) and sets
    ``connector_config_name`` on the returned :class:`DatabaseSpec`.
    """

    def database_spec(self) -> DatabaseSpec:
        return DatabaseSpec(
            host="metabase",
            port=3000,
            username="u",
            password="p",
            connector_config_name="atlan-connectors-legacy",
        )


class _BothAgreeTest(_LegacyFieldOnlyTest):
    """The mysql shape: ClassVar pinned, spec field restating it."""

    connector_config_name = "atlan-connectors-legacy"


class _BothDisagreeTest(_LegacyFieldOnlyTest):
    """ClassVar and spec field give different answers — the field loses."""

    connector_config_name = "atlan-connectors-classvar"


class _BrokenSpecWithClassVarTest(_ConcreteE2ETest):
    """ClassVar answers; ``database_spec()`` blows up on an unrelated cause."""

    connector_config_name = "atlan-connectors-classvar"

    def database_spec(self) -> DatabaseSpec:
        raise RuntimeError("credentials env not set")


class TestResolvedConnectorConfigName:
    def test_classvar_is_used_when_set(self) -> None:
        class _T(_ConcreteE2ETest):
            connector_config_name = "atlan-connectors-classvar"

        assert _T().resolved_connector_config_name() == "atlan-connectors-classvar"

    def test_empty_when_nothing_declared(self) -> None:
        """Both empty leaves build_ae_payload to derive the conventional name."""
        assert _NoDatabaseSpecTest().resolved_connector_config_name() == ""

    def test_sql_default_hook_is_not_an_error(self) -> None:
        """An unoverridden ``SQLAppE2ETest.database_spec()`` raises; that is a
        "no legacy value here", not a harness failure."""

        class _T(_ConcreteE2ETest):
            def database_spec(self) -> DatabaseSpec:
                raise HarnessMethodNotImplementedError(
                    message="subclass must override database_spec()",
                    operation="database_spec",
                )

        assert _T().resolved_connector_config_name() == ""

    def test_legacy_field_is_honoured_when_classvar_empty(self) -> None:
        """The point of the ticket: the field consumers populate is not inert."""
        harness = _LegacyFieldOnlyTest()
        with pytest.warns(DeprecationWarning, match="DatabaseSpec"):
            assert harness.resolved_connector_config_name() == "atlan-connectors-legacy"

    def test_honoured_warning_says_the_value_is_being_submitted(self) -> None:
        with pytest.warns(DeprecationWarning) as record:
            _LegacyFieldOnlyTest().resolved_connector_config_name()
        message = str(record[0].message)
        assert "atlan-connectors-legacy" in message
        assert "submitting" in message
        assert "removed in v4.0" in message
        assert "connector_config_name` ClassVar" in message

    def test_classvar_wins_over_a_disagreeing_legacy_field(self) -> None:
        """Never let the hand-written copy override a generated identity."""
        harness = _BothDisagreeTest()
        with pytest.warns(DeprecationWarning, match="IGNORED"):
            assert (
                harness.resolved_connector_config_name() == "atlan-connectors-classvar"
            )

    def test_ignored_warning_names_both_values(self) -> None:
        with pytest.warns(DeprecationWarning) as record:
            _BothDisagreeTest().resolved_connector_config_name()
        message = str(record[0].message)
        assert "atlan-connectors-legacy" in message
        assert "atlan-connectors-classvar" in message

    def test_agreeing_legacy_field_still_warns_as_redundant(self) -> None:
        """Agreement today is luck, not wiring — the line still has to go."""
        harness = _BothAgreeTest()
        with pytest.warns(DeprecationWarning, match="no effect"):
            assert harness.resolved_connector_config_name() == "atlan-connectors-legacy"

    def test_broken_database_spec_does_not_break_a_declared_classvar(self) -> None:
        """The lookup is advisory once the ClassVar has answered, so a hook that
        cannot be built must not take the payload down with it."""
        harness = _BrokenSpecWithClassVarTest()
        assert harness.resolved_connector_config_name() == "atlan-connectors-classvar"

    def test_broken_database_spec_propagates_when_it_is_load_bearing(self) -> None:
        """With no ClassVar the hook is the only source, so swallowing here
        would silently fall back to the conventional name — the original trap."""

        class _T(_ConcreteE2ETest):
            def database_spec(self) -> DatabaseSpec:
                raise RuntimeError("credentials env not set")

        with pytest.raises(RuntimeError, match="credentials env not set"):
            _T().resolved_connector_config_name()

    def test_build_ae_payload_submits_the_legacy_value(self) -> None:
        """End to end: the field reaches the wire, not just the resolver.

        ``connectorConfigName`` is backfilled onto the credential body from the
        resolved credential type, so a body that does not set one is what shows
        whether the resolution reached the submit.
        """

        class _T(_LegacyFieldOnlyTest):
            def _credential_body(self) -> CredentialBody:
                return CredentialBody()

        harness = _T()
        harness.run_id = 1
        harness.connection_qualified_name = "default/openapi/1"
        harness.connection_display_name = "openapi-1"
        harness._admin_role_guid = "role-guid-123"

        with pytest.warns(DeprecationWarning):
            payload = harness._build_ae_payload("openapi-slug")

        body = payload["payload"][0]["body"]
        assert body["connectorConfigName"] == "atlan-connectors-legacy"
