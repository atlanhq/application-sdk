"""Tests for the skip-tolerant DAG success gate (BaseE2ETest._core_dag_ok).

Pure logic — no tenant needed; we build fake DAGRunResults and assert the gate
tolerates intentionally-skipped downstream nodes when lineage isn't expected,
while staying strict (== all_nodes_succeeded) when it is.
"""

from __future__ import annotations

import dataclasses

import pytest

from application_sdk.testing.e2e import BaseE2ETest
from application_sdk.testing.e2e._base_types import DAGSpec
from application_sdk.testing.e2e._errors import EmptyRequiredDAGNodesError
from application_sdk.testing.e2e.system_app import SystemAppE2ETest
from application_sdk.testing.harness.automation_engine import (
    DAGNodeStatus,
    DAGRunStatus,
)
from tests.unit.testing._ae_fakes import node, run_result


class _LineageExpected(BaseE2ETest):
    connector_short_name = "x"
    argo_package_name = "@atlan/x"
    argo_template_name = "t"
    expect_lineage = True


class _NoLineage(BaseE2ETest):
    connector_short_name = "x"
    argo_package_name = "@atlan/x"
    argo_template_name = "t"
    expect_lineage = False


class _NoLineageWithBranch(BaseE2ETest):
    connector_short_name = "x"
    argo_package_name = "@atlan/x"
    argo_template_name = "t"
    expect_lineage = False
    required_dag_nodes = ("branch", "extract", "publish")


class TestDAGNodeStatusSkipped:
    def test_skipped_and_omitted_are_terminal(self) -> None:
        assert DAGNodeStatus.SKIPPED.is_terminal
        assert DAGNodeStatus.OMITTED.is_terminal

    def test_skipped_is_not_success(self) -> None:
        assert not DAGNodeStatus.SKIPPED.is_success
        assert not DAGNodeStatus.OMITTED.is_success

    def test_is_skipped_flag(self) -> None:
        assert DAGNodeStatus.SKIPPED.is_skipped
        assert DAGNodeStatus.OMITTED.is_skipped
        assert not DAGNodeStatus.SUCCEEDED.is_skipped
        assert not DAGNodeStatus.PENDING.is_skipped

    def test_skipped_parses_from_wire(self) -> None:
        from application_sdk.testing.harness.automation_engine.wire import (
            safe_node_status as _safe_node_status,
        )

        assert _safe_node_status("Skipped") is DAGNodeStatus.SKIPPED
        assert _safe_node_status("Omitted") is DAGNodeStatus.OMITTED


class TestCoreDAGOkLineageExpected:
    def test_all_succeeded_passes(self) -> None:
        r = run_result(
            DAGRunStatus.SUCCEEDED,
            node("extract", DAGNodeStatus.SUCCEEDED),
            node("qi", DAGNodeStatus.SUCCEEDED),
            node("publish", DAGNodeStatus.SUCCEEDED),
        )
        assert _LineageExpected()._core_dag_ok(r) is True

    def test_skipped_node_fails_when_lineage_expected(self) -> None:
        # Strict gate: a skipped lineage node is a failure when lineage IS wanted.
        r = run_result(
            DAGRunStatus.SUCCEEDED,
            node("extract", DAGNodeStatus.SUCCEEDED),
            node("qi", DAGNodeStatus.SKIPPED),
            node("publish", DAGNodeStatus.SUCCEEDED),
        )
        assert _LineageExpected()._core_dag_ok(r) is False


class TestCoreDAGOkNoLineage:
    def test_skipped_downstream_tolerated(self) -> None:
        r = run_result(
            DAGRunStatus.SUCCEEDED,
            node("extract", DAGNodeStatus.SUCCEEDED),
            node("publish", DAGNodeStatus.SUCCEEDED),
            node("qi", DAGNodeStatus.SKIPPED),
            node("lineage-app", DAGNodeStatus.SKIPPED),
            node("lineage-publish", DAGNodeStatus.OMITTED),
        )
        assert _NoLineage()._core_dag_ok(r) is True

    def test_pending_downstream_tolerated(self) -> None:
        # Older AE service downgrades Skipped -> Pending; still tolerated.
        r = run_result(
            DAGRunStatus.SUCCEEDED,
            node("extract", DAGNodeStatus.SUCCEEDED),
            node("publish", DAGNodeStatus.SUCCEEDED),
            node("qi", DAGNodeStatus.PENDING),
        )
        assert _NoLineage()._core_dag_ok(r) is True

    def test_required_node_not_succeeded_fails(self) -> None:
        r = run_result(
            DAGRunStatus.SUCCEEDED,
            node("extract", DAGNodeStatus.SUCCEEDED),
            node("publish", DAGNodeStatus.PENDING),
        )
        assert _NoLineage()._core_dag_ok(r) is False

    def test_missing_required_node_fails(self) -> None:
        r = run_result(DAGRunStatus.SUCCEEDED, node("extract", DAGNodeStatus.SUCCEEDED))
        assert _NoLineage()._core_dag_ok(r) is False

    def test_hard_failure_anywhere_fails(self) -> None:
        r = run_result(
            DAGRunStatus.SUCCEEDED,
            node("extract", DAGNodeStatus.SUCCEEDED),
            node("publish", DAGNodeStatus.SUCCEEDED),
            node("qi", DAGNodeStatus.FAILED),
        )
        assert _NoLineage()._core_dag_ok(r) is False

    def test_error_message_on_skipped_node_fails(self) -> None:
        # A node carrying an error message is a genuine failure even if its
        # status string isn't in the hard-fail set.
        r = run_result(
            DAGRunStatus.SUCCEEDED,
            node("extract", DAGNodeStatus.SUCCEEDED),
            node("publish", DAGNodeStatus.SUCCEEDED),
            node("qi", DAGNodeStatus.SKIPPED, error="boom"),
        )
        assert _NoLineage()._core_dag_ok(r) is False

    def test_branch_node_required_when_declared(self) -> None:
        ok = run_result(
            DAGRunStatus.SUCCEEDED,
            node("branch", DAGNodeStatus.SUCCEEDED),
            node("extract", DAGNodeStatus.SUCCEEDED),
            node("publish", DAGNodeStatus.SUCCEEDED),
            node("qi", DAGNodeStatus.SKIPPED),
        )
        assert _NoLineageWithBranch()._core_dag_ok(ok) is True

        missing_branch = run_result(
            DAGRunStatus.SUCCEEDED,
            node("extract", DAGNodeStatus.SUCCEEDED),
            node("publish", DAGNodeStatus.SUCCEEDED),
        )
        assert _NoLineageWithBranch()._core_dag_ok(missing_branch) is False


class _NoRequiredNodes(BaseE2ETest):
    connector_short_name = "x"
    argo_package_name = "@atlan/x"
    argo_template_name = "t"
    expect_lineage = False
    required_dag_nodes = ()


class _SystemAppNoRequiredNodes(SystemAppE2ETest):
    connector_short_name = "x"
    required_dag_nodes = ()


class _SystemApp(SystemAppE2ETest):
    connector_short_name = "x"
    required_dag_nodes = ("purge",)


def _all_pending(
    *names: str,
    timed_out_after_seconds: float | None = 1800,
    progress_stalled_after_seconds: float | None = None,
):
    return run_result(
        DAGRunStatus.RUNNING,
        *(node(n, DAGNodeStatus.PENDING) for n in names),
        timed_out_after_seconds=timed_out_after_seconds,
        progress_stalled_after_seconds=progress_stalled_after_seconds,
    )


class TestEmptyRequiredDAGNodesRejected:
    """An empty tuple made the gate vacuously pass a DAG that never ran."""

    def test_the_error_is_in_the_errors_module_export_surface(self) -> None:
        from application_sdk.testing.e2e import _errors

        assert "EmptyRequiredDAGNodesError" in _errors.__all__

    def test_resolving_a_spec_with_an_empty_tuple_raises(self) -> None:
        with pytest.raises(EmptyRequiredDAGNodesError, match="required_dag_nodes"):
            _NoLineage().resolve_dag(DAGSpec(required_dag_nodes=()))

    def test_the_error_names_the_run_label(self) -> None:
        with pytest.raises(EmptyRequiredDAGNodesError, match="'incremental'"):
            _NoLineage().resolve_dag(
                DAGSpec(label="incremental", required_dag_nodes=())
            )

    def test_an_empty_class_attribute_raises_on_resolve(self) -> None:
        with pytest.raises(EmptyRequiredDAGNodesError):
            _NoRequiredNodes().resolve_dag(None)

    def test_setup_validation_rejects_a_single_run_suite(self) -> None:
        # One run, no dag_runs: _validate_dag_runs used to return before
        # resolving anything, so the empty tuple surfaced only mid-leg.
        with pytest.raises(EmptyRequiredDAGNodesError):
            _NoRequiredNodes()._validate_dag_runs()

    def test_setup_validation_rejects_one_empty_run_among_several(self) -> None:
        class _Runs(_NoLineage):
            dag_runs = (
                DAGSpec(label="full"),
                DAGSpec(label="empty", required_dag_nodes=()),
            )

        with pytest.raises(EmptyRequiredDAGNodesError, match="'empty'"):
            _Runs()._validate_dag_runs()

    def test_a_spec_override_rescues_an_empty_class_attribute(self) -> None:
        dag = _NoRequiredNodes().resolve_dag(DAGSpec(required_dag_nodes=("purge",)))
        assert dag.required_dag_nodes == ("purge",)

    def test_system_app_suite_with_an_empty_tuple_is_rejected(self) -> None:
        with pytest.raises(EmptyRequiredDAGNodesError):
            _SystemAppNoRequiredNodes()._validate_dag_runs()

    def test_system_app_suite_naming_its_node_resolves(self) -> None:
        _SystemApp()._validate_dag_runs()
        assert _SystemApp().resolve_dag(None).required_dag_nodes == ("purge",)


class TestCoreDAGOkStoppedWatching:
    """A run the poll gave up on is not a verdict the gate may pass."""

    @pytest.mark.parametrize(
        "required",
        [("extract", "publish"), ("branch", "extract", "publish"), ("purge",)],
    )
    def test_timed_out_all_pending_fails_for_any_declared_tuple(
        self, required: tuple[str, ...]
    ) -> None:
        suite = _NoLineage()
        suite._active_dag = dataclasses.replace(
            suite.resolve_dag(None), required_dag_nodes=required
        )
        assert suite._core_dag_ok(_all_pending(*required, "qi")) is False

    def test_timed_out_with_an_empty_tuple_fails(self) -> None:
        # resolve_dag rejects (), so build the resolved run around it: the gate
        # must stay closed even for a ResolvedDAG constructed some other way.
        suite = _NoLineage()
        suite._active_dag = dataclasses.replace(
            suite.resolve_dag(None), required_dag_nodes=()
        )
        assert suite._core_dag_ok(_all_pending("purge")) is False
        assert suite._core_dag_ok(_all_pending()) is False

    def test_progress_stalled_with_an_empty_tuple_fails(self) -> None:
        suite = _NoLineage()
        suite._active_dag = dataclasses.replace(
            suite.resolve_dag(None), required_dag_nodes=()
        )
        stalled = _all_pending(
            "purge", timed_out_after_seconds=None, progress_stalled_after_seconds=600
        )
        assert suite._core_dag_ok(stalled) is False

    def test_timed_out_after_every_required_node_succeeded_passes(self) -> None:
        # The required path finished; only a tolerated downstream node was
        # still Pending when the ceiling hit. That is the documented carve-out.
        r = run_result(
            DAGRunStatus.RUNNING,
            node("extract", DAGNodeStatus.SUCCEEDED),
            node("publish", DAGNodeStatus.SUCCEEDED),
            node("qi", DAGNodeStatus.PENDING),
            timed_out_after_seconds=1800,
        )
        assert _NoLineage()._core_dag_ok(r) is True

    def test_timed_out_with_a_required_node_running_fails(self) -> None:
        r = run_result(
            DAGRunStatus.RUNNING,
            node("extract", DAGNodeStatus.SUCCEEDED),
            node("publish", DAGNodeStatus.RUNNING),
            timed_out_after_seconds=1800,
        )
        assert _NoLineage()._core_dag_ok(r) is False
