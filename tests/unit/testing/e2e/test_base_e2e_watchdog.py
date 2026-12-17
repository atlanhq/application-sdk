"""``BaseE2ETest`` DAG-progress watchdog sizing and stuck-node diagnostics (FND-708).

Covers deriving and validating the progress-stall budget, capturing where each
node was dispatched, and the outcome headline, per-node description, full-DAG
assertion message and stall diagnostics a failed run reports.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import msgspec
import pytest

from application_sdk.testing.e2e._errors import (
    DAGProgressStalledError,
    ProgressWatchdogUnreachableError,
)
from application_sdk.testing.e2e.base import (
    FullDAGOutcome,
    NodeDispatch,
    QueuePollerReading,
    _derive_progress_stall_seconds,
)
from application_sdk.testing.harness.automation_engine import (
    DAGNodeResult,
    DAGNodeStatus,
    DAGRunResult,
    DAGRunStatus,
)
from application_sdk.testing.harness.temporal import PollerInfo, TaskQueueType
from tests.unit.testing._ae_fakes import FakeAE, node, run_result
from tests.unit.testing.e2e._base_e2e_support import (
    _ConcreteE2ETest,
    _stub_bootstrap,
    _timed_out_result,
)

# ---------------------------------------------------------------------------
# DAG-progress watchdog sizing (FND-708)
# ---------------------------------------------------------------------------


class TestDeriveProgressStallSeconds:
    """The derived window must always be reachable by the poll loop.

    An absolute 1800s default silently disabled the watchdog on every suite
    whose ``ae_poll_timeout_seconds`` was 1800 or lower: the poll loop exits
    before the window can close, so the run burned the full ceiling.
    """

    @pytest.mark.parametrize(
        ("ceiling", "expected"),
        [
            (600, 300),  # harness default: a third floors up to the minimum
            (1800, 600),  # the suite shape that regressed — now fires at ~600s
            (5400, 1800),  # capped: a 90-min ceiling doesn't wait 30 min
            (60, 30),  # short smoke suite: the floor would be unreachable
        ],
    )
    def test_windows(self, ceiling: int, expected: int) -> None:
        assert _derive_progress_stall_seconds(ceiling) == expected

    @pytest.mark.parametrize("ceiling", [0, -1])
    def test_non_positive_ceiling_disables_the_watchdog(self, ceiling: int) -> None:
        assert _derive_progress_stall_seconds(ceiling) == 0

    @pytest.mark.parametrize("ceiling", [1, 10, 60, 300, 600, 1800, 3600, 10800])
    def test_window_is_always_strictly_below_the_ceiling(self, ceiling: int) -> None:
        """The whole point: no ceiling can put the watchdog out of reach.

        A window equal to the ceiling is the unreachable case; 0 (only possible
        on a ceiling so tight no positive window fits) is a deliberate off.
        """
        assert _derive_progress_stall_seconds(ceiling) < ceiling


class TestResolvedProgressStallSeconds:
    """Unset derives from the ceiling; a pinned value (0 included) wins."""

    def test_unset_derives_from_the_ceiling(self) -> None:
        harness = _ConcreteE2ETest()
        harness.ae_poll_timeout_seconds = 1800
        assert harness._resolved_progress_stall_seconds() == 600

    def test_pinned_value_is_honoured(self) -> None:
        class _Pinned(_ConcreteE2ETest):
            ae_poll_timeout_seconds = 1800
            dag_progress_stall_seconds = 420

        assert _Pinned()._resolved_progress_stall_seconds() == 420

    def test_pinned_zero_disables_the_watchdog(self) -> None:
        class _Disabled(_ConcreteE2ETest):
            dag_progress_stall_seconds = 0

        assert _Disabled()._resolved_progress_stall_seconds() == 0

    def test_run_full_dag_passes_the_resolved_window_to_the_poll(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The resolved window actually reaches the poll — not just computed."""
        harness = _ConcreteE2ETest()
        harness.ae_poll_timeout_seconds = 1800
        harness.connection_qualified_name = "default/test/1234567890"
        harness._ae = FakeAE(RuntimeError("stop at poll"))
        _stub_bootstrap(monkeypatch)
        with pytest.raises(RuntimeError, match="stop at poll"):
            harness.run_full_dag()
        kwargs = harness._ae.calls_to("poll_native_status")[0]
        assert kwargs["progress_stall_seconds"] == 600


class TestWatchdogConfigValidation:
    """A pinned window at or above the ceiling is a disabled guard, so it must
    fail at setup rather than be discoverable only by reading both numbers."""

    @staticmethod
    def _degrade_to_worker_up(monkeypatch: pytest.MonkeyPatch) -> None:
        """Return from setup_method before it needs a tenant + credentials.

        The watchdog check runs ahead of this early return by design — it is a
        static configuration error, so it should surface on every tier.
        """
        monkeypatch.setenv("E2E_SOURCE_AVAILABLE", "false")

    @pytest.mark.parametrize("pinned", [1800, 3600])
    def test_pinned_at_or_above_the_ceiling_raises(
        self, monkeypatch: pytest.MonkeyPatch, pinned: int
    ) -> None:
        self._degrade_to_worker_up(monkeypatch)

        class _Unreachable(_ConcreteE2ETest):
            ae_poll_timeout_seconds = 1800
            dag_progress_stall_seconds = pinned

        with pytest.raises(
            ProgressWatchdogUnreachableError, match="can never fire"
        ) as exc:
            _Unreachable().setup_method()
        # The remedy names the window it would derive instead.
        assert "600s" in str(exc.value)

    def test_pinned_below_the_ceiling_is_accepted(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        self._degrade_to_worker_up(monkeypatch)

        class _Fine(_ConcreteE2ETest):
            ae_poll_timeout_seconds = 1800
            dag_progress_stall_seconds = 900

        _Fine().setup_method()  # must not raise

    def test_pinned_zero_is_accepted(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """0 is a deliberate opt-out, not an unreachable window."""
        self._degrade_to_worker_up(monkeypatch)

        class _Disabled(_ConcreteE2ETest):
            ae_poll_timeout_seconds = 1800
            dag_progress_stall_seconds = 0

        _Disabled().setup_method()  # must not raise

    def test_unset_is_accepted(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self._degrade_to_worker_up(monkeypatch)
        _ConcreteE2ETest().setup_method()  # must not raise


def _stalled_result(
    nodes: list[DAGNodeResult],
    *,
    window: float = 600.0,
    stalled: float | None = 612.0,
) -> DAGRunResult:
    """The observation attached to a ``DAGProgressStalledError``.

    The watchdog stop, not the ceiling: ``timed_out`` stays False so a
    diagnostic cannot mislabel a 600s stall as the 1800s ceiling.
    """
    return run_result(
        DAGRunStatus.RUNNING,
        *nodes,
        run_id="run-1",
        workflow_slug="slug",
        progress_stalled_after_seconds=window,
        seconds_since_last_progress=stalled,
    )


def _reading(
    queue: str = "atlan-publish-production",
    *,
    pollers: tuple[PollerInfo, ...] = (),
    namespace: str = "default",
) -> QueuePollerReading:
    """A recorded poller read. An empty ``pollers`` is the observed no-poller
    answer, not a failed read — a failed read is never recorded at all."""
    return QueuePollerReading(task_queue=queue, namespace=namespace, pollers=pollers)


def _poller(
    identity: str,
    build_id: str | None = None,
    task_queue_type: TaskQueueType = TaskQueueType.WORKFLOW,
) -> PollerInfo:
    return PollerInfo(
        identity=identity,
        last_access=datetime(2026, 9, 9, tzinfo=UTC),
        task_queue_type=task_queue_type,
        build_id=build_id,
    )


class TestCaptureNodeDispatch:
    """The seed DAG is the only local source for a node's task queue —
    ``native-status`` reports statuses, not routing."""

    def test_prefers_the_resolved_inputs_queue(self) -> None:
        """``inputs.task_queue`` is the one _seed_dag_from_manifest substitutes
        ``{deployment_name}`` into; the node-level ``app_task_queue`` is left
        with the placeholder, so it must not win."""
        harness = _ConcreteE2ETest()
        harness._capture_node_dispatch(
            {
                "publish": {
                    "app_name": "publish",
                    "app_task_queue": "atlan-publish-{deployment_name}",
                    "inputs": {"task_queue": "atlan-publish-production"},
                }
            }
        )
        assert harness._node_dispatch == {
            "publish": NodeDispatch(
                app_name="publish", task_queue="atlan-publish-production"
            )
        }

    def test_falls_back_to_the_node_level_queue(self) -> None:
        harness = _ConcreteE2ETest()
        harness._capture_node_dispatch(
            {
                "extract": {
                    "app_name": "openapi",
                    "app_task_queue": "atlan-openapi-default",
                    "inputs": {},
                }
            }
        )
        assert harness._node_dispatch["extract"] == NodeDispatch(
            app_name="openapi", task_queue="atlan-openapi-default"
        )

    def test_missing_routing_records_an_empty_dispatch(self) -> None:
        """A node with no routing at all still gets an entry, so the renderer
        reports "not resolvable" rather than KeyError-ing on a failure path."""
        harness = _ConcreteE2ETest()
        harness._capture_node_dispatch({"weird": {"inputs": None}})
        assert harness._node_dispatch["weird"] == NodeDispatch(
            app_name="", task_queue=""
        )

    def test_the_seed_build_captures_the_dag_routing(self, tmp_path: Path) -> None:
        """The capture is wired into the real seed build, not only callable."""
        manifest = tmp_path / "manifest.json"
        manifest.write_text(
            msgspec.json.encode(
                {
                    "dag": {
                        "publish": {
                            "app_name": "publish",
                            "inputs": {"task_queue": "atlan-publish-{deployment_name}"},
                        }
                    }
                }
            ).decode()
        )
        harness = _ConcreteE2ETest()
        harness.manifest_path = str(manifest)
        harness.run_id = 1
        # The real seed build, which is what the bootstrap publishes and what
        # carries the capture — no AE writes needed to exercise it.
        harness._build_seed_dag()
        assert (
            harness._node_dispatch["publish"].task_queue == "atlan-publish-production"
        )


class TestDagOutcomeHeadline:
    """A timed-out poll says the harness stopped watching — it is not a verdict
    on the nodes, and the old ``AE status=Running`` line never said so."""

    def test_timeout_names_the_ceiling_and_the_frozen_window(self) -> None:
        harness = _ConcreteE2ETest()
        headline = harness._dag_outcome_headline(
            _timed_out_result([node("publish", DAGNodeStatus.PENDING)])
        )
        assert "DAG did not complete within 1800s" in headline
        assert "AE status=Running" in headline
        assert "no DAG node changed state for the last 1311s" in headline

    def test_timeout_without_a_stall_window_omits_the_clause(self) -> None:
        harness = _ConcreteE2ETest()
        headline = harness._dag_outcome_headline(
            _timed_out_result([node("publish", DAGNodeStatus.PENDING)], stalled=None)
        )
        assert "DAG did not complete within 1800s" in headline
        assert "changed state" not in headline

    def test_terminal_run_keeps_the_plain_status_line(self) -> None:
        harness = _ConcreteE2ETest()
        result = run_result(
            DAGRunStatus.FAILED,
            node("publish", DAGNodeStatus.FAILED, error="boom"),
            run_id="run-1",
            workflow_slug="slug",
        )
        assert harness._dag_outcome_headline(result) == "AE status=Failed"

    def test_watchdog_stop_names_the_window_not_the_ceiling(self) -> None:
        """The watchdog closes first on any suite whose ceiling is <= 1800s, so
        this is the headline the FND-708 shape actually produces."""
        harness = _ConcreteE2ETest()
        headline = harness._dag_outcome_headline(
            _stalled_result([node("lineage-publish", DAGNodeStatus.PENDING)])
        )
        assert "600s watchdog window closed before the poll ceiling" in headline
        assert "AE status=Running" in headline
        assert "no DAG node changed state for the last 612s" in headline
        # Reporting a ceiling here would be a lie: the poll never reached it.
        assert "did not complete within" not in headline


class TestDescribeDagNodes:
    """The three states that used to render identically as
    ``status=<X> error=None`` must now read differently."""

    def _harness(self) -> _ConcreteE2ETest:
        harness = _ConcreteE2ETest()
        harness._node_dispatch = {
            "lineage-publish": NodeDispatch(
                app_name="publish", task_queue="atlan-publish-production"
            ),
            "publish": NodeDispatch(
                app_name="publish", task_queue="atlan-publish-production"
            ),
        }
        return harness

    def test_pending_node_names_its_queue_and_the_child_workflow(self) -> None:
        """The observed shape: a node AE held at Pending for the whole poll. The
        old line read as a node failure and named no queue, which pointed the
        reader at the connector instead."""
        harness = self._harness()
        line = harness._describe_dag_nodes(
            _timed_out_result([node("lineage-publish", DAGNodeStatus.PENDING)])
        )
        assert "AE reports Pending at the 1800s poll ceiling" in line
        assert "atlan-publish-production" in line
        assert "app_name=publish" in line
        assert "1311s" in line
        assert "error=None" not in line

    def test_pending_node_asserts_no_cause(self) -> None:
        """AE's Pending does not separate "nothing picked it up" from "the child
        workflow is running": on the run that motivated FND-708 the child had
        started 331ms in and was retrying through heartbeat timeouts. The line
        must not claim the queue is unpolled."""
        harness = self._harness()
        line = harness._describe_dag_nodes(
            _timed_out_result([node("lineage-publish", DAGNodeStatus.PENDING)])
        )
        assert "NEVER SCHEDULED" not in line
        assert "Nothing appears to be polling" not in line

    def test_pending_node_points_at_the_child_workflow_id(self) -> None:
        """The child workflow is the only place that separates the two cases, and
        its ID is ``{ae_run_id}-{node_id}`` — so the line must carry it."""
        harness = self._harness()
        line = harness._describe_dag_nodes(
            _timed_out_result([node("lineage-publish", DAGNodeStatus.PENDING)])
        )
        assert "'run-1-lineage-publish'" in line

    def test_pending_node_outside_a_timeout_omits_the_ceiling(self) -> None:
        """A terminal run can still carry a Pending node (an older service
        downgrading Skipped), where there is no ceiling to name."""
        harness = self._harness()
        result = run_result(
            DAGRunStatus.FAILED,
            node("lineage-publish", DAGNodeStatus.PENDING),
            run_id="run-1",
            workflow_slug="slug",
        )
        line = harness._describe_dag_nodes(result)
        assert "AE reports Pending —" in line
        assert "poll ceiling" not in line

    def test_running_at_the_ceiling_names_the_queue_too(self) -> None:
        """The other observed shape: a worker took the node and stopped. Naming
        the queue points at the app that owns the stuck worker."""
        harness = self._harness()
        line = harness._describe_dag_nodes(
            _timed_out_result([node("publish", DAGNodeStatus.RUNNING)])
        )
        assert "STILL RUNNING at the 1800s poll ceiling" in line
        assert "atlan-publish-production" in line

    def test_pending_node_at_the_watchdog_stop_names_its_queue(self) -> None:
        """Same diagnosis, reached via the watchdog instead of the ceiling — this
        is the path the FND-708 shape now takes."""
        harness = self._harness()
        line = harness._describe_dag_nodes(
            _stalled_result([node("lineage-publish", DAGNodeStatus.PENDING)])
        )
        assert "AE reports Pending when the 600s progress watchdog closed" in line
        assert "atlan-publish-production" in line
        assert "app_name=publish" in line
        assert "'run-1-lineage-publish'" in line
        assert "poll ceiling" not in line

    def test_running_at_the_watchdog_stop_names_the_queue_too(self) -> None:
        """A node wedged Running is the shape the watchdog was built for, so it
        must not fall through to ``status=Running error=None``."""
        harness = self._harness()
        line = harness._describe_dag_nodes(
            _stalled_result([node("publish", DAGNodeStatus.RUNNING)])
        )
        assert "STILL RUNNING when the 600s progress watchdog closed" in line
        assert "atlan-publish-production" in line
        assert "status=Running error=None" not in line

    def test_running_node_does_not_assert_that_a_worker_claimed_it(self) -> None:
        """FND-1880. AE reports Running for a task no poller ever claimed just as
        it does for one a worker picked up and stalled on. The line used to end
        by asserting the second as fact, which reads as evidence *against* a
        queue-name mismatch — the cause on the run this came from — and sends
        the reader into connector code instead."""
        harness = self._harness()
        line = harness._describe_dag_nodes(
            _stalled_result([node("publish", DAGNodeStatus.RUNNING)])
        )
        assert "A worker claimed it and stopped making progress" not in line
        assert "so this does not say which" in line

    def test_unobserved_running_node_points_at_the_queue_names_first(self) -> None:
        """The hedge has to be actionable, and the check that settled the real
        incident is the dispatched queue against the worker's own startup line —
        with the child workflow as the second step, not the first."""
        harness = self._harness()
        line = harness._describe_dag_nodes(
            _stalled_result([node("publish", DAGNodeStatus.RUNNING)])
        )
        assert "startup line (queue=...)" in line
        assert "'run-1-publish'" in line
        assert line.index("startup line") < line.index("'run-1-publish'")

    def test_an_unpolled_queue_is_reported_as_the_observed_cause(self) -> None:
        """When Temporal was read, the line says which of the two it was rather
        than hedging — zero pollers is the observed form of "never claimed"."""
        harness = self._harness()
        harness._queue_pollers = {"atlan-publish-production": _reading()}
        line = harness._describe_dag_nodes(
            _stalled_result([node("publish", DAGNodeStatus.RUNNING)])
        )
        assert "NO poller has claimed it" in line
        assert "0 pollers on 'atlan-publish-production'" in line
        assert "does not match the dispatched one" in line
        assert "so this does not say which" not in line

    def test_a_polled_queue_rules_out_the_mismatch_and_claims_no_more(self) -> None:
        """Only the negative is decidable from a poller read. ``DescribeTaskQueue``
        answers who is holding the queue *name* now, not whether this node's task
        was ever claimed — so a non-empty read must not repeat, on the measured
        path, the assertion this whole change removes."""
        harness = self._harness()
        harness._queue_pollers = {
            "atlan-publish-production": _reading(
                pollers=(
                    _poller("1@worker-a", "build-7", TaskQueueType.WORKFLOW),
                    _poller("1@worker-a", "build-7", TaskQueueType.ACTIVITY),
                )
            )
        }
        line = harness._describe_dag_nodes(
            _stalled_result([node("publish", DAGNodeStatus.RUNNING)])
        )
        assert "Something IS holding 'atlan-publish-production'" in line
        assert "rules out a queue-name mismatch" in line
        assert "not proof THIS task was claimed" in line
        assert "2 poller(s), both halves" in line
        assert "1@worker-a (Workflow, build build-7)" in line
        assert "'run-1-publish'" in line
        # The bug on the unmeasured path, not to be reintroduced on this one.
        assert "A worker claimed it and stopped making progress" not in line

    def test_a_half_polled_queue_names_the_half_it_holds(self) -> None:
        """The zombie shape: a worker whose workflow poll loop died while its
        activity loop lives holds one half, and a union count reports that as
        "1 poller" exactly as a healthy worker does."""
        harness = self._harness()
        harness._queue_pollers = {
            "atlan-publish-production": _reading(
                pollers=(_poller("1@worker-a", "build-7", TaskQueueType.WORKFLOW),)
            )
        }
        line = harness._describe_dag_nodes(
            _stalled_result([node("publish", DAGNodeStatus.RUNNING)])
        )
        assert "1 poller(s), the Workflow half only" in line
        assert "polling only the other half of the queue" in line
        assert "A worker claimed it and stopped making progress" not in line

    def test_a_reading_for_another_queue_does_not_answer_for_this_node(
        self,
    ) -> None:
        """Readings are keyed by queue, so a poller read for the extract queue
        cannot be rendered as the verdict on a node dispatched elsewhere."""
        harness = self._harness()
        harness._queue_pollers = {
            "atlan-something-else": _reading("atlan-something-else")
        }
        line = harness._describe_dag_nodes(
            _stalled_result([node("publish", DAGNodeStatus.RUNNING)])
        )
        assert "so this does not say which" in line
        assert "NO poller has claimed it" not in line

    def test_running_without_a_timeout_is_not_dressed_up(self) -> None:
        """Only a ceiling makes "still running" meaningful; a terminal run's
        Running node (AE raced us) keeps the plain status line."""
        harness = self._harness()
        result = run_result(
            DAGRunStatus.FAILED,
            node("publish", DAGNodeStatus.RUNNING),
            run_id="run-1",
            workflow_slug="slug",
        )
        assert harness._describe_dag_nodes(result) == (
            "  - publish: status=Running error=None"
        )

    def test_failed_node_still_leads_with_its_error(self) -> None:
        harness = self._harness()
        line = harness._describe_dag_nodes(
            _timed_out_result([node("publish", DAGNodeStatus.FAILED, error="boom")])
        )
        assert line == "  - publish: status=Failed error=boom"

    def test_succeeded_nodes_carry_their_timing(self) -> None:
        """Where the DAG got to before it stopped is what points at the stuck
        node's upstream — so successes are printed, with durations."""
        harness = self._harness()
        line = harness._describe_dag_nodes(
            _timed_out_result(
                [
                    node(
                        "extract",
                        DAGNodeStatus.SUCCEEDED,
                        started_at_ms=1_000_000,
                        completed_at_ms=1_152_000,
                    )
                ]
            )
        )
        assert line == "  - extract: succeeded in 152s"

    def test_skipped_node_is_not_reported_as_a_failure(self) -> None:
        harness = self._harness()
        line = harness._describe_dag_nodes(
            _timed_out_result([node("qi", DAGNodeStatus.SKIPPED)])
        )
        assert line == "  - qi: Skipped (AE did not run it)"

    def test_unknown_queue_degrades_instead_of_inventing_one(self) -> None:
        harness = _ConcreteE2ETest()
        harness._node_dispatch = {}
        line = harness._describe_dag_nodes(
            _timed_out_result([node("lineage-publish", DAGNodeStatus.PENDING)])
        )
        assert "task queue not resolvable from the seed DAG" in line

    def test_no_nodes_is_stated_rather_than_blank(self) -> None:
        harness = _ConcreteE2ETest()
        assert harness._describe_dag_nodes(_timed_out_result([])) == (
            "  (no DAG nodes reported)"
        )


class TestFullDagAssertionMessage:
    """End of the chain: the message the operator actually reads in CI."""

    def test_timeout_message_reports_the_stall_not_a_node_failure(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        harness = _ConcreteE2ETest()
        harness.source_available = True
        harness._node_dispatch = {
            "lineage-publish": NodeDispatch(
                app_name="publish", task_queue="atlan-publish-production"
            )
        }
        outcome = FullDAGOutcome(
            ae_result=_timed_out_result(
                [
                    node(
                        "publish",
                        DAGNodeStatus.SUCCEEDED,
                        started_at_ms=0,
                        completed_at_ms=152_000,
                    ),
                    node("lineage-publish", DAGNodeStatus.PENDING),
                ]
            ),
            connection_qualified_name="default/openapi/1",
            connection_in_atlas=False,
        )
        monkeypatch.setattr(_ConcreteE2ETest, "run_full_dag", lambda self: outcome)
        with pytest.raises(AssertionError) as exc:
            harness.test_full_dag_runs_end_to_end()
        message = str(exc.value)
        assert "DAG did not complete within 1800s" in message
        assert "AE reports Pending at the 1800s poll ceiling" in message
        assert "'run-1-lineage-publish'" in message
        assert "atlan-publish-production" in message
        assert "publish: succeeded in 152s" in message
        # The old header called every non-successful node a failure.
        assert "Failed nodes:" not in message


class TestProgressStallDiagnostics:
    """The watchdog raises rather than returning, so the diagnostic has to be
    wired into the exception path too — otherwise the shape this work exists to
    explain is the one shape that skips the explanation."""

    def _harness(
        self, monkeypatch: pytest.MonkeyPatch, poll: BaseException
    ) -> _ConcreteE2ETest:
        harness = _ConcreteE2ETest()
        harness.ae_poll_timeout_seconds = 1800
        harness.connection_qualified_name = "default/openapi/1"
        harness._node_dispatch = {
            "lineage-publish": NodeDispatch(
                app_name="publish", task_queue="atlan-publish-production"
            )
        }
        harness._ae = FakeAE(poll)
        _stub_bootstrap(monkeypatch)
        return harness

    def test_stall_reraises_with_the_full_per_node_breakdown(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The FND-708 shape via the watchdog: upstream succeeded, a later node
        frozen. The operator must get the queue and the child workflow here, not
        just ``name=status``."""
        harness = self._harness(
            monkeypatch,
            DAGProgressStalledError(
                message="No DAG node changed state for 600s for run run-1",
                result=_stalled_result(
                    [
                        node(
                            "extract",
                            DAGNodeStatus.SUCCEEDED,
                            started_at_ms=0,
                            completed_at_ms=98_000,
                        ),
                        node("lineage-publish", DAGNodeStatus.PENDING),
                    ]
                ),
            ),
        )
        with pytest.raises(DAGProgressStalledError) as exc:
            harness.run_full_dag()
        message = str(exc.value)
        assert "600s watchdog window closed before the poll ceiling" in message
        assert "AE reports Pending when the 600s progress watchdog closed" in message
        assert "atlan-publish-production" in message
        assert "app_name=publish" in message
        assert "'run-1-lineage-publish'" in message
        # Where the DAG got to is what points at the stuck node's upstream.
        assert "extract: succeeded in 98s" in message
        # The typed result stays attached for programmatic callers.
        assert exc.value.result is not None
        assert exc.value.result.progress_stalled is True

    def test_stall_without_an_attached_result_propagates_unchanged(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Nothing to render from, so re-raising would only lose the original."""
        original = DAGProgressStalledError(message="stalled, no result attached")
        harness = self._harness(monkeypatch, original)
        with pytest.raises(DAGProgressStalledError) as exc:
            harness.run_full_dag()
        assert exc.value is original
