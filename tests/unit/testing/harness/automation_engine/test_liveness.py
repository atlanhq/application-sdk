"""``poll_native_status`` with Temporal liveness: waiting for a worker is not a stall.

Each scenario is a function of the fake clock, so the AE node statuses and the
Temporal liveness readings come from one timeline, the way they do on a tenant.
The first scenario is the shape that motivated FND-6513: every node succeeds,
but a shared publish pool starts from zero twice, and judged on node status
alone the cold start reads as a wedge.
"""

from __future__ import annotations

from collections.abc import Callable
from unittest.mock import patch

import pytest

from application_sdk.errors.categories import Audience
from application_sdk.testing.harness._poll import fake_clock, monotonic
from application_sdk.testing.harness.automation_engine._errors import (
    DAGProgressStalledError,
    NoWorkerCapacityError,
    NoWorkerOnTaskQueueError,
)
from application_sdk.testing.harness.automation_engine._liveness import (
    NodeLivenessReader,
    TemporalNodeLiveness,
)
from application_sdk.testing.harness.automation_engine.client import AEClient
from application_sdk.testing.harness.automation_engine.wire import (
    DAGNodeStatus,
    DAGRunResult,
    DAGRunStatus,
)
from application_sdk.testing.harness.temporal import (
    PendingTask,
    PendingTaskKind,
    PendingTaskState,
    WorkflowLiveness,
)
from tests.unit.testing._ae_fakes import node, run_result

pytestmark = pytest.mark.asyncio

_RUN_ID = "run-1"
_METASTORE = "atlan-publish-metastore"
_PUBLISH = "atlan-publish-production"

#: The harness defaults: 10s polls, a 600s ceiling, a 300s watchdog.
_INTERVAL = 10
_CEILING = 600
_WATCHDOG = 300

Timeline = Callable[[float], DAGRunResult]
Liveness = Callable[[float, str], WorkflowLiveness | None]


def _queued(
    queue: str, *, kind: PendingTaskKind = PendingTaskKind.ACTIVITY
) -> PendingTask:
    """A first attempt no worker has claimed."""
    return PendingTask(
        kind=kind,
        workflow_id="wf",
        name="publish",
        state=PendingTaskState.SCHEDULED,
        task_queue=queue,
    )


def _claimed(queue: str) -> PendingTask:
    """A task a worker is working on."""
    return PendingTask(
        kind=PendingTaskKind.ACTIVITY,
        workflow_id="wf",
        name="publish",
        state=PendingTaskState.STARTED,
        task_queue=queue,
        ever_started=True,
    )


def _retrying(queue: str) -> PendingTask:
    """A retry waiting out its backoff after a worker took and failed it."""
    return PendingTask(
        kind=PendingTaskKind.ACTIVITY,
        workflow_id="wf",
        name="publish",
        state=PendingTaskState.SCHEDULED,
        attempt=2,
        task_queue=queue,
        ever_started=True,
    )


def _tree(history: int, *pending: PendingTask) -> WorkflowLiveness:
    return WorkflowLiveness(
        workflow_id="wf", open=True, history_length=history, pending=pending
    )


class _ClockLiveness:
    """A liveness reader answering from the fake clock."""

    def __init__(self, at: Liveness) -> None:
        self._at = at
        self.reads = 0

    async def read(self, run_id: str, node_id: str) -> WorkflowLiveness | None:
        del run_id
        self.reads += 1
        return self._at(monotonic(), node_id)


class _FlappingLiveness:
    """Fails every other read, answering from the clock in between."""

    def __init__(self, at: Liveness) -> None:
        self._at = at
        self.reads = 0

    async def read(self, run_id: str, node_id: str) -> WorkflowLiveness | None:
        del run_id
        self.reads += 1
        if self.reads % 2 == 0:
            raise ConnectionError("frontend blipped")
        return self._at(monotonic(), node_id)


class _BrokenLiveness:
    """A liveness reader whose every read fails."""

    def __init__(self) -> None:
        self.reads = 0

    async def read(self, run_id: str, node_id: str) -> WorkflowLiveness | None:
        del run_id, node_id
        self.reads += 1
        raise ConnectionError("frontend unreachable")


async def _poll(
    timeline: Timeline,
    liveness: NodeLivenessReader | None,
    *,
    capacity: int | None = 900,
) -> DAGRunResult:
    client = AEClient("https://tenant.example.com", "tok-test")

    async def _read(_run_id: str) -> DAGRunResult:
        return timeline(monotonic())

    with patch.object(client, "get_native_status", side_effect=_read), fake_clock():
        return await client.poll_native_status(
            _RUN_ID,
            interval_seconds=_INTERVAL,
            timeout_seconds=_CEILING,
            stall_grace_seconds=180,
            progress_stall_seconds=_WATCHDOG,
            liveness=liveness,
            capacity_wait_seconds=capacity,
        )


def _run(
    status: DAGRunStatus, extract: DAGNodeStatus, publish: DAGNodeStatus
) -> DAGRunResult:
    return run_result(
        status, node("extract", extract), node("publish", publish), run_id=_RUN_ID
    )


# ---------------------------------------------------------------------------
# The cold-pool run: every node succeeds, the publish pools start from zero
# ---------------------------------------------------------------------------


def _cold_publish(now: float) -> DAGRunResult:
    """Extract until 200s, then publish until 610s, then success."""
    if now < 200:
        return _run(DAGRunStatus.RUNNING, DAGNodeStatus.RUNNING, DAGNodeStatus.PENDING)
    if now < 610:
        return _run(
            DAGRunStatus.RUNNING, DAGNodeStatus.SUCCEEDED, DAGNodeStatus.RUNNING
        )
    return _run(
        DAGRunStatus.SUCCEEDED, DAGNodeStatus.SUCCEEDED, DAGNodeStatus.SUCCEEDED
    )


def _cold_publish_liveness(now: float, node_id: str) -> WorkflowLiveness | None:
    """What Temporal shows for each node along :func:`_cold_publish`.

    Publish waits about 70s for its own pool, works for 50s, then waits about
    220s for the on-demand metastore pool before finishing: the measured shape.
    """
    if node_id == "extract":
        return _tree(int(now) // 10, _claimed("atlan-app")) if now < 200 else None
    if now < 200:
        return None
    if now < 270:
        return _tree(2, _queued(_PUBLISH, kind=PendingTaskKind.WORKFLOW_TASK))
    if now < 320:
        return _tree(10 + int(now - 270), _claimed(_PUBLISH))
    if now < 540:
        return _tree(70, _queued(_METASTORE))
    return _tree(70 + int(now - 540), _claimed(_METASTORE))


async def test_a_cold_publish_pool_passes_with_the_default_budgets() -> None:
    """The regression: a healthy run whose shared pools started from zero.

    Publish sits ``Running`` for 410s with no node changing state, which is past
    the 300s watchdog, and the DAG finishes at 610s, which is past the 600s
    ceiling. Both are queueing, not work: the liveness read holds the watchdog
    while nothing has claimed the work and gives that time back to the ceiling.
    """
    result = await _poll(_cold_publish, _ClockLiveness(_cold_publish_liveness))

    assert result.status is DAGRunStatus.SUCCEEDED
    assert not result.timed_out


async def test_the_same_run_without_liveness_is_judged_stalled() -> None:
    """The control: node status alone reads the cold start as a wedge."""
    with pytest.raises(DAGProgressStalledError):
        await _poll(_cold_publish, None)


async def test_a_reader_that_always_fails_falls_back_to_node_status() -> None:
    """A route that does not work changes no verdict, and stops being tried."""
    broken = _BrokenLiveness()

    with pytest.raises(DAGProgressStalledError):
        await _poll(_cold_publish, broken)

    assert broken.reads == 3


# ---------------------------------------------------------------------------
# What is still a stall
# ---------------------------------------------------------------------------


def _publish_stuck(now: float) -> DAGRunResult:
    """Extract until 100s, then publish ``Running`` for good."""
    if now < 100:
        return _run(DAGRunStatus.RUNNING, DAGNodeStatus.RUNNING, DAGNodeStatus.PENDING)
    return _run(DAGRunStatus.RUNNING, DAGNodeStatus.SUCCEEDED, DAGNodeStatus.RUNNING)


async def test_a_claimed_task_that_stops_moving_still_stalls() -> None:
    """A worker took the work and nothing was recorded since: the wedge."""

    def liveness(now: float, node_id: str) -> WorkflowLiveness | None:
        if node_id == "extract" or now < 100:
            return None
        return _tree(40, _claimed(_METASTORE))

    with pytest.raises(DAGProgressStalledError):
        await _poll(_publish_stuck, _ClockLiveness(liveness))


async def test_a_read_that_fails_every_other_poll_cannot_hide_a_stall() -> None:
    """A failed read is no information, so it must not read as progress.

    Each failure resets the consecutive-failure count, so this reader is never
    turned off. If a failure changed the fingerprint, every other poll would
    look like progress and a stuck node would run to the ceiling.
    """

    def liveness(now: float, node_id: str) -> WorkflowLiveness | None:
        if node_id == "extract" or now < 100:
            return None
        return _tree(40, _claimed(_METASTORE))

    with pytest.raises(DAGProgressStalledError):
        await _poll(_publish_stuck, _FlappingLiveness(liveness))


async def test_a_retry_waiting_out_its_backoff_is_not_a_capacity_wait() -> None:
    """``SCHEDULED`` on attempt 2 means a worker already took and failed it.

    An activity retrying through repeated heartbeat timeouts is the FND-708
    shape. Reading its backoff as "waiting for a worker" would hold the watchdog
    for exactly the wedge it exists to catch.
    """

    def liveness(now: float, node_id: str) -> WorkflowLiveness | None:
        if node_id == "extract" or now < 100:
            return None
        return _tree(40, _retrying(_METASTORE))

    with pytest.raises(DAGProgressStalledError):
        await _poll(_publish_stuck, _ClockLiveness(liveness))


async def test_one_node_working_while_another_waits_is_not_waiting() -> None:
    """Waiting holds the watchdog only when every open node is waiting."""

    def timeline(now: float) -> DAGRunResult:
        del now
        return _run(DAGRunStatus.RUNNING, DAGNodeStatus.RUNNING, DAGNodeStatus.RUNNING)

    def liveness(now: float, node_id: str) -> WorkflowLiveness | None:
        del now
        if node_id == "extract":
            return _tree(12, _claimed("atlan-app"))
        return _tree(3, _queued(_METASTORE))

    with pytest.raises(DAGProgressStalledError):
        await _poll(timeline, _ClockLiveness(liveness))


# ---------------------------------------------------------------------------
# Bounds on waiting
# ---------------------------------------------------------------------------


def _never_claimed(now: float, node_id: str) -> WorkflowLiveness | None:
    if node_id == "extract" or now < 100:
        return None
    return _tree(5, _queued(_METASTORE))


async def test_waiting_past_the_capacity_budget_names_the_queue() -> None:
    """Nothing ever claims the work: the poll stops, says where, and routes it
    to the platform rather than to the app's agent_spec()."""
    with pytest.raises(NoWorkerCapacityError, match=_METASTORE) as raised:
        await _poll(_publish_stuck, _ClockLiveness(_never_claimed), capacity=240)

    assert "publish" in str(raised.value)
    assert type(raised.value).audience is Audience.PLATFORM
    # Still the parent leaf, so a suite catching it keeps working.
    assert isinstance(raised.value, NoWorkerOnTaskQueueError)


async def test_the_ceiling_is_extended_by_at_most_itself() -> None:
    """With no capacity budget, the wait still ends: at twice the ceiling."""
    result = await _poll(_publish_stuck, _ClockLiveness(_never_claimed), capacity=None)

    assert result.timed_out
    assert result.timed_out_after_seconds == 2 * _CEILING


# ---------------------------------------------------------------------------
# The AE node naming
# ---------------------------------------------------------------------------


class _ReaderById:
    """A stand-in for the Temporal reader, answering by workflow id."""

    def __init__(self, trees: dict[str, WorkflowLiveness]) -> None:
        self._trees = trees
        self.asked: list[str] = []

    async def workflow_liveness(self, workflow_id: str) -> WorkflowLiveness | None:
        self.asked.append(workflow_id)
        return self._trees.get(workflow_id)


async def test_a_node_is_read_from_its_child_workflow() -> None:
    tree = _tree(3)
    reader = _ReaderById({f"{_RUN_ID}-extract": tree})

    reading = await TemporalNodeLiveness(reader).read(_RUN_ID, "extract")  # type: ignore[arg-type]

    assert reading is tree
    assert reader.asked == [f"{_RUN_ID}-extract"]


async def test_a_publish_app_node_is_read_from_its_publish_child() -> None:
    """AE names a node dispatched to the publish app ``{run}-{node}-publish``."""
    tree = _tree(3)
    reader = _ReaderById({f"{_RUN_ID}-publish-publish": tree})

    reading = await TemporalNodeLiveness(reader).read(_RUN_ID, "publish")  # type: ignore[arg-type]

    assert reading is tree
    assert reader.asked == [f"{_RUN_ID}-publish", f"{_RUN_ID}-publish-publish"]


async def test_a_node_with_no_child_workflow_has_no_reading() -> None:
    reader = _ReaderById({})

    assert await TemporalNodeLiveness(reader).read(_RUN_ID, "qi") is None  # type: ignore[arg-type]
