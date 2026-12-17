"""The typed states the Temporal reader returns, and the one predicate over them.

Split out of the package ``__init__`` when the backend landed (FND-247), for the
same reason :mod:`application_sdk.testing.harness.cluster._states` was: the
backend module has to import these, and a package whose ``__init__`` both defines
them *and* imports the backend is a cycle. Every name here is re-exported from
:mod:`application_sdk.testing.harness.temporal`, which stays the import path.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime
from enum import Enum

__all__ = [
    "PendingTask",
    "PendingTaskKind",
    "PendingTaskState",
    "PollerInfo",
    "TaskQueueType",
    "WorkflowExecutionStatus",
    "WorkflowLiveness",
    "WorkflowStatus",
    "stale_version_pollers",
]


class TaskQueueType(str, Enum):
    """Which half of a task queue a poller is holding.

    A Temporal task queue name addresses *two* queues — one for workflow tasks
    and one for activity tasks — and a worker polls both. They are separate
    ``DescribeTaskQueue`` reads, so "how many pollers does this queue have" has
    no single answer, and collapsing the two into one count is what makes the
    half-polling state invisible: a worker process whose workflow poll loop has
    died while its activity poll loop is alive still answers "1 poller" to a
    union count, which is exactly the zombie shape a harness exists to catch.
    Every :class:`PollerInfo` therefore says which queue it was seen on.
    """

    WORKFLOW = "Workflow"
    ACTIVITY = "Activity"
    NEXUS = "Nexus"


class WorkflowExecutionStatus(str, Enum):
    """Terminal and non-terminal states a workflow execution can report.

    Mirrors Temporal's own ``WorkflowExecutionStatus`` rather than inventing a
    parallel vocabulary — the harness's job is to report what Temporal says.

    :attr:`UNKNOWN` is the one member Temporal's Python enum has no counterpart
    for: it models the proto's ``UNSPECIFIED``, which ``temporalio`` surfaces as
    ``None``. It is here for the reason
    :attr:`~application_sdk.testing.harness.cluster.PodPhase.UNKNOWN` is: a
    status this SDK has never heard of is precisely what "unknown" means, and
    raising on it would turn a new upstream status name into a harness crash.
    """

    RUNNING = "Running"
    COMPLETED = "Completed"
    FAILED = "Failed"
    CANCELED = "Canceled"
    TERMINATED = "Terminated"
    CONTINUED_AS_NEW = "ContinuedAsNew"
    TIMED_OUT = "TimedOut"
    UNKNOWN = "Unknown"


@dataclass(frozen=True, slots=True, kw_only=True)
class PollerInfo:
    """One worker seen polling a task queue.

    Attributes:
        identity: The worker's self-reported identity, usually
            ``{pid}@{hostname}``. This is what tells "the wrong worker is
            polling" from "nothing is polling".
        last_access: When Temporal last saw this poller. An unset timestamp reads
            as the Unix epoch, which is the safe direction for a staleness check:
            a poller whose last access cannot be read must not read as fresh.
        task_queue_type: Which half of the queue this poller was seen on — see
            :class:`TaskQueueType` for why every poller carries it.
        build_id: Worker build identifier, when versioning is in use. Names the
            specific build holding the queue — the shape behind an older build
            keeping the pollers while the current one sits at zero. ``None`` for
            an unversioned worker, which :func:`stale_version_pollers` treats as
            stale rather than as "no opinion".
        deployment_name: Worker Deployment the build belongs to, when versioning
            is in use. Carried alongside :attr:`build_id` because that is the
            pair a Worker Deployment version is: this SDK's worker sets both
            (``ATLAN_APP_DEPLOYMENT_NAME`` / ``ATLAN_APP_BUILD_ID``), so a build
            id on its own cannot be matched against the deployment a
            ``TemporalWorkerDeployment`` names.
    """

    identity: str
    last_access: datetime
    task_queue_type: TaskQueueType = TaskQueueType.WORKFLOW
    build_id: str | None = None
    deployment_name: str | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class WorkflowStatus:
    """One workflow execution's state.

    Attributes:
        workflow_id: The workflow ID asked about.
        run_id: The specific run this status describes.
        status: Execution status as Temporal reports it.
        task_queue: Queue the execution is dispatched on. Exposed because the
            queue-name seam — ``atlan-{application}-{deployment}``, derived
            independently in several places — is checkable here without a pod
            exec.
        history_length: Events in the execution's history so far. This is the
            *progress* signal, and it is the reason the field exists: a wait on
            :attr:`status` alone has nothing that changes between "running" and
            "finished", so
            :func:`~application_sdk.testing.harness.waiting.poll_until` could
            only ever report that wait as ``Expired``. A history length that
            stops growing is what makes ``Stalled`` — "it started and then
            stopped moving" — available as a verdict at all.
        started_at: When the execution started.
        closed_at: When it reached a terminal state, or ``None`` while running.
    """

    workflow_id: str
    run_id: str
    status: WorkflowExecutionStatus
    task_queue: str
    history_length: int = 0
    started_at: datetime | None = None
    closed_at: datetime | None = None


class PendingTaskKind(str, Enum):
    """What kind of work a pending task is."""

    ACTIVITY = "ACTIVITY"
    WORKFLOW_TASK = "WORKFLOW_TASK"


class PendingTaskState(str, Enum):
    """Where a pending task is between being queued and being worked on.

    Narrowed from the wire's two enums (``PendingActivityState`` and
    ``PendingWorkflowTaskState``) to the distinction a wait acts on. Anything
    else the wire reports (a cancel or pause request, or a value this SDK has
    never seen) reads as :attr:`OTHER`, which never counts as waiting.
    """

    SCHEDULED = "SCHEDULED"
    STARTED = "STARTED"
    OTHER = "OTHER"


@dataclass(frozen=True, slots=True, kw_only=True)
class PendingTask:
    """One task an open workflow is waiting on.

    Attributes:
        kind: An activity, or the workflow's own pending workflow task.
        workflow_id: The workflow that owns the task.
        name: The activity type, or the workflow type for a workflow task.
        state: Queued, being worked on, or something else.
        attempt: The attempt the state belongs to, counted from 1.
        task_queue: Queue the task is dispatched on, or ``None`` when the wire
            did not say. For an activity this is the activity's own queue, which
            is not always the workflow's: a publish workflow runs on one queue
            and dispatches its ``publish`` activities to another pool's.
        scheduled_at: When the task was queued, when the wire says.
        ever_started: Whether any worker has started an attempt of this task.
    """

    kind: PendingTaskKind
    workflow_id: str
    name: str
    state: PendingTaskState
    attempt: int = 1
    task_queue: str | None = None
    scheduled_at: datetime | None = None
    ever_started: bool = False

    @property
    def awaiting_first_worker(self) -> bool:
        """True while this task has been queued and no worker has ever claimed it.

        Only the first attempt counts. A later attempt that is ``SCHEDULED`` is a
        retry waiting out its backoff after a worker already took and failed the
        task, which is not a capacity wait: an activity retrying through repeated
        heartbeat timeouts is exactly the wedge a progress watchdog exists to
        catch.
        """
        return (
            self.state is PendingTaskState.SCHEDULED
            and self.attempt <= 1
            and not self.ever_started
        )


@dataclass(frozen=True, slots=True, kw_only=True)
class WorkflowLiveness:
    """What an open workflow tree is doing right now.

    Built by
    :meth:`~application_sdk.testing.harness.temporal.TemporalServiceReader.workflow_liveness`
    from ``DescribeWorkflowExecution`` on a workflow and, recursively, on its
    pending children.

    Attributes:
        workflow_id: The root of the tree that was read.
        open: Whether the root workflow is still running.
        history_length: Events across every workflow read in the tree. Grows only
            when something really happens: a task completes, a child starts, a
            timer fires. A heartbeat or a retry attempt does not add an event.
        pending: Every pending task across the tree.
        workflows_read: How many workflows the read described.
    """

    workflow_id: str
    open: bool
    history_length: int = 0
    pending: tuple[PendingTask, ...] = ()
    workflows_read: int = 1

    @property
    def awaiting_worker(self) -> bool:
        """True when the tree has pending work and none of it has a worker yet.

        Every pending task must be a first attempt that no worker has claimed. A
        tree with nothing pending is not waiting: it is between tasks or about to
        close. A tree with one task claimed is being worked on, so it is not
        waiting either, even if another task beside it is still queued.
        """
        return bool(self.pending) and all(
            task.awaiting_first_worker for task in self.pending
        )

    @property
    def unclaimed_queues(self) -> tuple[str, ...]:
        """The queues of the tasks no worker has claimed, sorted, without repeats.

        A task whose queue the wire did not name is left out, so the result can
        be empty even while :attr:`awaiting_worker` is true.
        """
        return tuple(
            sorted(
                {
                    task.task_queue
                    for task in self.pending
                    if task.awaiting_first_worker and task.task_queue
                }
            )
        )


def stale_version_pollers(
    pollers: Iterable[PollerInfo], *, current_build_id: str | None
) -> Sequence[PollerInfo]:
    """Return the pollers that are *not* on *current_build_id*.

    The second half of the runtime suite's precondition gate — "the intended
    version is Current, **and no stale-version workers are still polling**". The
    first half is a
    :meth:`~application_sdk.testing.harness.cluster.CustomResourceReader.custom_resources`
    read of the ``TemporalWorkerDeployment`` that names the intended version, so
    it needs nothing from this module.

    Lifted from the Go harness's ``hasUnversionedPoller`` rather than left to the
    call site, because the obvious one-liner gets the unversioned case wrong in
    the quiet direction: a worker with **no** build id is stale — it is a build
    that predates versioning, or one whose deployment config did not take — and
    ``poller.build_id and poller.build_id != current`` skips exactly those. A
    gate that passes because it could not see the offending worker is the
    fail-open shape this package exists to remove.

    Args:
        pollers: Pollers read from a task queue.
        current_build_id: The build id the deployment intends to be serving.
            ``None`` means "versioning is not in use here", in which case no
            poller can be stale and the result is empty — the alternative,
            reporting every poller as stale, would red every unversioned
            deployment.

    Returns:
        The stale pollers, in the order given. Empty is the passing state.
    """
    if current_build_id is None:
        return ()
    return tuple(poller for poller in pollers if poller.build_id != current_build_id)
