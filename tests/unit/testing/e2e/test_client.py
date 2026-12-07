"""Unit tests for ``AEWorkflowClient``, the sync face of the harness's AE reader.

Driven through the public sync client rather than through
:class:`~application_sdk.testing.harness.automation_engine.client.AEClient`
directly, because that is the surface every connector suite calls and the one
whose behaviour child F promised not to change. The seams patched below moved
onto ``client._ae`` with the AE half (FND-242); everything above them —
signatures, return types, which leaf is raised, how many POSTs a retry makes —
is asserted exactly as it was.

Two sleeps, two seams, as before the split:

* :data:`_SLEEP` is the *retry* loops' own inter-attempt gap, where
  ``time.sleep`` used to be, and with the same reach.
* the *deadline* loops sleep through
  :mod:`application_sdk.testing.harness._poll`, so they need
  :func:`~application_sdk.testing.harness._poll.fake_clock` instead — which is
  why patching one has never silenced the other.

This module covers polling native status. Request retries and ``Retry-After``
live in ``test_client_retry.py``; ``submit_workflow`` in
``test_client_submit.py``; the shared factory and sleep seam in
``_client_support.py``.
"""

from __future__ import annotations

from unittest.mock import patch

import pytest

from application_sdk.testing.e2e._errors import (
    AtlanApiHttpError,
    AutomationEngineNotDispatchingError,
    DAGProgressStalledError,
    NoWorkerOnTaskQueueError,
)
from application_sdk.testing.harness._poll import fake_clock
from application_sdk.testing.harness.automation_engine import (
    DAGNodeStatus,
    DAGRunStatus,
)
from application_sdk.testing.harness.automation_engine.wire import (
    safe_node_status as _safe_node_status,
)
from application_sdk.testing.harness.automation_engine.wire import (
    safe_run_status as _safe_run_status,
)
from tests.unit.testing._ae_fakes import node, run_result, succeeded
from tests.unit.testing.e2e._client_support import (
    _RUN_ID,
    _http_error,
    _make_client,
)


class TestPollNativeStatusStallGuard:
    """poll_native_status must fail fast when no node starts (no worker)."""

    def test_raises_when_no_node_starts_within_grace(self):
        """Run is Running but the extract node stays Pending → the parent is on
        the AE queue while no worker polls the extract queue. Must raise
        NoWorkerOnTaskQueueError once the grace window elapses, not hang."""
        client = _make_client()
        stuck = run_result(DAGRunStatus.RUNNING, node("extract", DAGNodeStatus.PENDING))

        with patch.object(client._ae, "get_native_status", return_value=stuck):
            with fake_clock():
                with pytest.raises(NoWorkerOnTaskQueueError) as exc:
                    client.poll_native_status(
                        _RUN_ID,
                        interval_seconds=10,
                        timeout_seconds=600,
                        stall_grace_seconds=30,
                        stall_task_queue="atlan-openapi-e2e-full-ci-42",
                    )
        # Message names the queue so the operator can spot the mismatch.
        assert "atlan-openapi-e2e-full-ci-42" in str(exc.value)

    def test_raises_when_node_stuck_in_scheduled(self):
        """Symmetric to the Pending case: production treats both Pending AND
        Scheduled as 'not started' (client.py), so a node stuck in Scheduled
        must keep the guard armed and raise. Guards against a regression that
        drops SCHEDULED from the not-started set."""
        client = _make_client()
        stuck = run_result(
            DAGRunStatus.RUNNING, node("extract", DAGNodeStatus.SCHEDULED)
        )

        with patch.object(client._ae, "get_native_status", return_value=stuck):
            with fake_clock():
                with pytest.raises(NoWorkerOnTaskQueueError):
                    client.poll_native_status(
                        _RUN_ID,
                        interval_seconds=10,
                        timeout_seconds=600,
                        stall_grace_seconds=30,
                        stall_task_queue="atlan-openapi-e2e-full-ci-42",
                    )

    def test_pending_run_is_attributed_to_ae_not_the_app(self):
        """A top-level run still Pending was never dispatched by AE.

        Nothing reached the app's task queue, so blaming a missing worker or a
        wrong agent_name sends triage at the wrong system. Must raise the AE
        error and must not name the app's queue.
        """
        client = _make_client()
        never_dispatched = run_result(
            DAGRunStatus.PENDING, node("extract", DAGNodeStatus.PENDING)
        )

        with patch.object(
            client._ae, "get_native_status", return_value=never_dispatched
        ):
            with fake_clock():
                with pytest.raises(AutomationEngineNotDispatchingError) as exc:
                    client.poll_native_status(
                        _RUN_ID,
                        interval_seconds=10,
                        timeout_seconds=600,
                        stall_grace_seconds=30,
                        stall_task_queue="atlan-openapi-e2e-full-ci-42",
                    )
        message = str(exc.value)
        assert "atlan-openapi-e2e-full-ci-42" not in message
        assert "agent_spec()" not in message
        assert "automation engine" in message.lower()

    def test_generic_queue_hint_when_stall_task_queue_empty(self):
        """With no stall_task_queue supplied, the error falls back to the
        generic 'the extract task queue' phrasing."""
        client = _make_client()
        stuck = run_result(DAGRunStatus.RUNNING, node("extract", DAGNodeStatus.PENDING))

        with patch.object(client._ae, "get_native_status", return_value=stuck):
            with fake_clock():
                with pytest.raises(NoWorkerOnTaskQueueError) as exc:
                    client.poll_native_status(
                        _RUN_ID,
                        interval_seconds=10,
                        timeout_seconds=600,
                        stall_grace_seconds=30,
                        stall_task_queue="",
                    )
        assert "the extract task queue" in str(exc.value)

    def test_no_raise_when_node_starts_before_grace(self):
        """Once any node reaches Running the guard latches off — a long-running
        node past the grace window must NOT trip it."""
        client = _make_client()
        running = run_result(
            DAGRunStatus.RUNNING, node("extract", DAGNodeStatus.RUNNING)
        )
        done = succeeded("extract")
        # Node running for many polls (well past grace), then succeeds.
        side_effects = [running] * 6 + [done]

        with patch.object(client._ae, "get_native_status", side_effect=side_effects):
            with fake_clock():
                result = client.poll_native_status(
                    _RUN_ID,
                    interval_seconds=10,
                    timeout_seconds=600,
                    stall_grace_seconds=5,
                    stall_task_queue="atlan-openapi-e2e-full-ci-42",
                )
        assert result.status == DAGRunStatus.SUCCEEDED

    def test_guard_disabled_when_grace_none(self):
        """stall_grace_seconds=None disables the guard: a stuck run polls to the
        timeout and returns the last observation instead of raising."""
        client = _make_client()
        stuck = run_result(DAGRunStatus.RUNNING, node("extract", DAGNodeStatus.PENDING))

        with patch.object(client._ae, "get_native_status", return_value=stuck):
            with fake_clock():
                result = client.poll_native_status(
                    _RUN_ID,
                    interval_seconds=10,
                    timeout_seconds=30,
                    stall_grace_seconds=None,
                )
        assert result.status == DAGRunStatus.RUNNING

    def test_guard_disabled_when_grace_zero(self):
        """stall_grace_seconds=0 also disables the guard (base passes the int
        attr directly, so 0 must be treated as off, not 'grace of 0')."""
        client = _make_client()
        stuck = run_result(DAGRunStatus.RUNNING, node("extract", DAGNodeStatus.PENDING))

        with patch.object(client._ae, "get_native_status", return_value=stuck):
            with fake_clock():
                result = client.poll_native_status(
                    _RUN_ID,
                    interval_seconds=10,
                    timeout_seconds=30,
                    stall_grace_seconds=0,
                )
        assert result.status == DAGRunStatus.RUNNING

    def test_negative_grace_does_not_fire_on_first_poll(self):
        """A negative grace is non-positive → disabled, NOT 'fire immediately'
        (elapsed 0 >= -1 would otherwise trip the guard on the first poll)."""
        client = _make_client()
        stuck = run_result(DAGRunStatus.RUNNING, node("extract", DAGNodeStatus.PENDING))

        with patch.object(client._ae, "get_native_status", return_value=stuck):
            with fake_clock():
                result = client.poll_native_status(
                    _RUN_ID,
                    interval_seconds=10,
                    timeout_seconds=30,
                    stall_grace_seconds=-1,
                )
        assert result.status == DAGRunStatus.RUNNING


class TestPollNativeStatusProgressWatchdog:
    """poll_native_status must fail fast when a node started but the DAG makes
    no forward progress for the watchdog window (a node wedged Running that the
    one-time start-stall latch cannot catch)."""

    def test_raises_when_node_stuck_running_no_progress(self):
        """Extract reaches Running (start-stall latch is off) then never changes
        state → DAGProgressStalledError once progress_stall_seconds elapses,
        instead of polling the full timeout."""
        client = _make_client()
        stuck = run_result(DAGRunStatus.RUNNING, node("extract", DAGNodeStatus.RUNNING))

        with patch.object(client._ae, "get_native_status", return_value=stuck):
            with fake_clock():
                with pytest.raises(DAGProgressStalledError) as exc:
                    client.poll_native_status(
                        _RUN_ID,
                        interval_seconds=10,
                        timeout_seconds=600,
                        stall_grace_seconds=None,  # isolate the progress watchdog
                        progress_stall_seconds=30,
                    )
        # The wedged node's state reaches the operator as the attached typed
        # result, not as a name=status list in the message: naming the task
        # queue and the child workflow needs the harness's seed DAG, so the
        # harness renders and the client only carries the observation.
        assert "No DAG node changed state for 30s" in str(exc.value)
        attached = exc.value.result
        assert attached is not None
        assert [n.name for n in attached.nodes] == ["extract"]
        assert attached.progress_stalled is True
        assert attached.progress_stalled_after_seconds == 30.0
        assert attached.stopped_watching is True
        # The watchdog is not the ceiling; conflating them would make the
        # renderer print "at the 600s poll ceiling" for a 30s stall.
        assert attached.timed_out is False
        assert attached.seconds_since_last_progress is not None
        assert attached.seconds_since_last_progress >= 30.0

    def test_disabled_when_progress_stall_none(self):
        """progress_stall_seconds=None disables the watchdog: a wedged-Running
        run polls to the timeout and returns the last observation, no raise."""
        client = _make_client()
        stuck = run_result(DAGRunStatus.RUNNING, node("extract", DAGNodeStatus.RUNNING))

        with patch.object(client._ae, "get_native_status", return_value=stuck):
            with fake_clock():
                result = client.poll_native_status(
                    _RUN_ID,
                    interval_seconds=10,
                    timeout_seconds=30,
                    stall_grace_seconds=None,
                    progress_stall_seconds=None,
                )
        assert result.status == DAGRunStatus.RUNNING

    def test_no_raise_when_run_progresses_to_terminal(self):
        """A run that keeps moving (Running → Succeeded) within the window is not
        killed — the terminal return wins and the watchdog never trips."""
        client = _make_client()
        running = run_result(
            DAGRunStatus.RUNNING, node("extract", DAGNodeStatus.RUNNING)
        )
        done = succeeded("extract")

        with patch.object(
            client._ae, "get_native_status", side_effect=[running, running, done]
        ):
            with fake_clock():
                result = client.poll_native_status(
                    _RUN_ID,
                    interval_seconds=10,
                    timeout_seconds=600,
                    stall_grace_seconds=None,
                    progress_stall_seconds=30,
                )
        assert result.status == DAGRunStatus.SUCCEEDED


class TestSkippedStatus:
    """AE emits 'Skipped' as a real status; it must parse as a terminal enum
    value rather than being swallowed to PENDING (which masked a skipped run as
    a stalled one and surfaced as a spurious NoWorkerOnTaskQueueError)."""

    def test_run_skipped_parses_and_is_terminal(self):
        assert _safe_run_status("Skipped") is DAGRunStatus.SKIPPED
        assert DAGRunStatus.SKIPPED.is_terminal is True

    def test_node_skipped_parses_terminal_but_not_success(self):
        assert _safe_node_status("Skipped") is DAGNodeStatus.SKIPPED
        assert DAGNodeStatus.SKIPPED.is_terminal is True
        assert DAGNodeStatus.SKIPPED.is_success is False

    def test_skipped_run_returns_fast_without_tripping_stall_guard(self):
        """A Skipped run is terminal, so poll_native_status returns it
        immediately — even though no node started, the stall guard (which would
        otherwise raise NoWorkerOnTaskQueueError) must not fire on a terminal
        status."""
        client = _make_client()
        skipped = run_result(
            DAGRunStatus.SKIPPED, node("extract", DAGNodeStatus.PENDING)
        )

        with patch.object(client._ae, "get_native_status", return_value=skipped):
            with fake_clock():
                result = client.poll_native_status(
                    _RUN_ID,
                    interval_seconds=10,
                    timeout_seconds=600,
                    stall_grace_seconds=5,
                    stall_task_queue="atlan-openapi-e2e-full-ci-42",
                )
        assert result.status == DAGRunStatus.SKIPPED


class TestPollNativeStatusTransientHandling:
    """poll_native_status must survive N < max_transient_failures blips."""

    def test_survives_transient_errors_below_threshold(self):
        """N=2 failures followed by success with max=5 → returns result."""
        client = _make_client()
        err = _http_error()
        ok = succeeded("extract")
        side_effects = [err, err, ok]

        with patch.object(client._ae, "get_native_status", side_effect=side_effects):
            with fake_clock():
                result = client.poll_native_status(
                    _RUN_ID,
                    interval_seconds=1,
                    timeout_seconds=60,
                    max_transient_failures=5,
                )

        assert result.status == DAGRunStatus.SUCCEEDED

    def test_gives_up_at_max_transient_failures(self):
        """N=max consecutive failures → re-raises the AppError."""
        client = _make_client()
        max_failures = 3
        side_effects = [_http_error()] * max_failures

        with patch.object(client._ae, "get_native_status", side_effect=side_effects):
            with fake_clock():
                with pytest.raises(AtlanApiHttpError):
                    client.poll_native_status(
                        _RUN_ID,
                        interval_seconds=1,
                        timeout_seconds=60,
                        max_transient_failures=max_failures,
                    )

    def test_streak_resets_after_success(self):
        """Error → success → errors below threshold → success: streak resets."""
        client = _make_client()
        err = _http_error()
        ok = succeeded("extract")
        # 2 errors, then a success (streak reset), then 2 more errors, then final success
        running = run_result(DAGRunStatus.RUNNING)
        side_effects = [err, err, running, err, err, ok]

        with patch.object(client._ae, "get_native_status", side_effect=side_effects):
            with fake_clock():
                result = client.poll_native_status(
                    _RUN_ID,
                    interval_seconds=1,
                    timeout_seconds=60,
                    max_transient_failures=5,
                )

        assert result.status == DAGRunStatus.SUCCEEDED

    def test_non_app_error_propagates_immediately(self):
        """A non-AppError exception (e.g. ValueError) is not swallowed."""
        client = _make_client()

        with (
            patch.object(
                client._ae, "get_native_status", side_effect=ValueError("unexpected")
            ),
            fake_clock(),
            pytest.raises(ValueError, match="unexpected"),
        ):
            client.poll_native_status(
                _RUN_ID,
                interval_seconds=1,
                timeout_seconds=60,
                max_transient_failures=5,
            )


class TestPollNativeStatusCeilingStamp:
    """A poll that ends on its own ceiling must say so on the result it returns.

    Returning the last observation bare made every caller read the last-seen
    node states as a verdict, so a node that was never dispatched surfaced as a
    node failure with ``error=None`` (FND-708).
    """

    def test_ceiling_stamps_the_timeout_and_the_stall_window(self):
        """Nothing ever moves → the returned observation carries the ceiling and
        the full no-progress window."""
        client = _make_client()
        stuck = run_result(DAGRunStatus.RUNNING, node("extract", DAGNodeStatus.PENDING))

        with patch.object(client._ae, "get_native_status", return_value=stuck):
            with fake_clock():
                result = client.poll_native_status(
                    _RUN_ID,
                    interval_seconds=10,
                    timeout_seconds=30,
                    stall_grace_seconds=None,
                    progress_stall_seconds=None,
                )
        assert result.timed_out is True
        assert result.timed_out_after_seconds == 30.0
        assert result.seconds_since_last_progress is not None
        assert 0.0 <= result.seconds_since_last_progress <= 30.0

    def test_stall_window_is_measured_from_the_last_transition(self):
        """A DAG that progresses and *then* freezes reports the frozen window,
        not the whole poll — that is the number that names the wedge."""
        client = _make_client()
        pending = run_result(
            DAGRunStatus.RUNNING, node("extract", DAGNodeStatus.PENDING)
        )
        running = run_result(
            DAGRunStatus.RUNNING, node("extract", DAGNodeStatus.RUNNING)
        )

        with patch.object(
            client._ae, "get_native_status", side_effect=[pending] + [running] * 20
        ):
            with fake_clock():
                result = client.poll_native_status(
                    _RUN_ID,
                    interval_seconds=10,
                    timeout_seconds=60,
                    stall_grace_seconds=None,
                    progress_stall_seconds=None,
                )
        assert result.timed_out_after_seconds == 60.0
        # The transition happened on the second poll, so the frozen window is
        # strictly shorter than the poll itself.
        assert result.seconds_since_last_progress is not None
        assert 0.0 < result.seconds_since_last_progress < 60.0

    def test_terminal_result_is_not_stamped(self):
        """A run that finished is a verdict, not a ceiling — no stamp."""
        client = _make_client()

        with patch.object(
            client._ae, "get_native_status", return_value=succeeded("extract")
        ):
            with fake_clock():
                result = client.poll_native_status(
                    _RUN_ID, interval_seconds=10, timeout_seconds=600
                )
        assert result.timed_out is False
        assert result.timed_out_after_seconds is None
        assert result.seconds_since_last_progress is None


class TestNotStartedNodes:
    """Pending/Scheduled is a status, not a dispatch fact — and not a failure.

    AE holds a node at Pending whether nothing picked it up or its child
    workflow is running, so the set says the node has not *failed*; it does not
    say the node never started.
    """

    @pytest.mark.parametrize("status", [DAGNodeStatus.PENDING, DAGNodeStatus.SCHEDULED])
    def test_not_started_statuses(self, status: DAGNodeStatus):
        assert status.is_not_started is True

    @pytest.mark.parametrize(
        "status",
        [
            DAGNodeStatus.RUNNING,
            DAGNodeStatus.SUCCEEDED,
            DAGNodeStatus.FAILED,
            DAGNodeStatus.SKIPPED,
        ],
    )
    def test_started_or_finished_statuses(self, status: DAGNodeStatus):
        assert status.is_not_started is False

    def test_not_started_nodes_excludes_a_real_failure(self):
        """``failed_nodes`` stays the wide not-successful set; the new accessor
        isolates the never-dispatched ones so a message can tell them apart."""
        result = run_result(
            DAGRunStatus.RUNNING,
            node("publish", DAGNodeStatus.FAILED, error="boom"),
            node("lineage-publish", DAGNodeStatus.PENDING),
        )
        assert [n.name for n in result.failed_nodes] == ["publish", "lineage-publish"]
        assert [n.name for n in result.not_started_nodes] == ["lineage-publish"]
