"""Temporal activity definitions for App tasks.

Each @task method on an App becomes a named Temporal activity via
create_activity_from_task(). The activity:
- Receives a strongly-typed Input (the task's input_type)
- Returns a strongly-typed Output (the task's output_type)
- Supports heartbeating for long-running operations
- Converts NonRetryableError to Temporal's ApplicationError
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import dataclasses
from collections.abc import Callable
from datetime import timedelta
from typing import TYPE_CHECKING, Any, cast
from uuid import uuid4

from temporalio import activity
from temporalio.exceptions import FailureError
from typing_extensions import deprecated

from application_sdk._runtime.progress import ProgressTracker, bind_progress_tracker
from application_sdk.app.base import _app_state, _app_state_lock, _note_run_on_worker
from application_sdk.app.context import AppContext, TaskExecutionContext
from application_sdk.app.registry import AppRegistry, TaskRegistry, _running_app_name
from application_sdk.app.task import TaskMetadata
from application_sdk.common._env import env_bool
from application_sdk.common.atomic import (
    classify_disk_full_oserror,
    classify_unwritable_oserror,
)
from application_sdk.common.build_identity import build_identity
from application_sdk.constants import LOCAL_WORKFLOW_ID, TRACKED_FILE_REFS_KEY
from application_sdk.contracts.base import Input, Output
from application_sdk.contracts.types import FileReference
from application_sdk.errors.base import AppError as _AppError
from application_sdk.errors.leaves import WORKER_EVICTED_TYPE
from application_sdk.errors.leaves import InternalError as _InternalError
from application_sdk.execution._temporal._failure_wire import (
    _MAX_CHAIN_DEPTH,  # noqa: F401 — read by tests/unit/execution/test_cause_chain_guard.py
    _redacted_cause_chain,
    _sever_cause_chain,
    _to_application_error,
    _untyped_to_application_error,
)
from application_sdk.execution._temporal.run_flags import CLEANUP_ENV
from application_sdk.execution.progress import (
    ProgressWatchdogMode,
    resolve_max_no_progress_seconds,
    resolve_watchdog_mode,
)
from application_sdk.execution.retry import (
    RetryPolicy,
    _to_temporal_retry_policy,
    resolve_activity_time_bounds,
)
from application_sdk.execution.run_length import build_run_length_watch
from application_sdk.execution.shutdown import is_worker_shutting_down
from application_sdk.observability.logger_adaptor import get_logger
from application_sdk.validation.interceptor import (
    ARTIFACT_SIDE_HANDOFF,
    ARTIFACT_SIDE_INGEST,
    artifact_validation_enforced,
    boundary_contract_types,
    entrypoint_index,
    validate_artifacts,
)

if TYPE_CHECKING:
    from temporalio.client import Client

    from application_sdk.execution.heartbeat import (
        NoopHeartbeatController,
        TemporalHeartbeatController,
    )

logger = get_logger(__name__)


#: Tick interval for the stall-watchdog loop on an attempt that has heartbeating
#: disabled. The loop there exists only to run the watchdog — the heartbeat
#: function is a Noop, so nothing is heartbeated — and a pure watchdog tick
#: needs no operator-facing knob. Twenty seconds simply keeps a no-heartbeat
#: attempt observed at a heartbeat-like cadence; it is not derived from the
#: auto-heartbeat default (10s, per the ``@task`` decorator).
_WATCHDOG_ONLY_TICK_SECONDS = 20


#: The Temporal server's default ``limit.blobSize.error`` (2 MiB), used when the
#: namespace does not report its own limit or cannot be asked: an older server
#: leaves ``NamespaceInfo.limits`` unset, and a task run outside a Temporal
#: activity has no client to ask.
_DEFAULT_PAYLOAD_ERROR_LIMIT_BYTES = 2 * 1024 * 1024

#: Room, per ephemeral ``FileReference``, for the fields persist adds to it: a
#: ``storage_path`` and a ``manifest_path`` (each a key under the run prefix
#: plus ``/file_refs/<uuid hex><suffix>``) and the counts beside them. An upper
#: bound, not an estimate, so a result that passes still fits once persisted:
#: measured growth is 78-241 bytes per ref under a 68-character run prefix,
#: against a bound of 530 there.
_PERSISTED_KEY_TAIL_BYTES = 128
_PERSISTED_FIELDS_BYTES = 128

#: The server-reported payload error limit, per (frontend endpoint, namespace):
#: two workers in one process can talk to different clusters that share a
#: namespace name. A namespace's limit is server configuration, so one
#: ``DescribeNamespace`` per key per worker process is enough. Concurrent first
#: callers share the one lookup in flight. A failed lookup is dropped, so the
#: next call asks again.
_payload_error_limits: dict[tuple[str, str], asyncio.Future[int | None]] = {}


async def _describe_payload_error_limit(client: Client) -> int | None:
    """Ask the namespace for its payload limit; ``None`` when the call fails."""
    from temporalio.api.workflowservice.v1 import (  # noqa: PLC0415 — cold path: once per namespace per process
        DescribeNamespaceRequest,
    )

    try:
        response = await client.workflow_service.describe_namespace(
            DescribeNamespaceRequest(namespace=client.namespace)
        )
    except Exception:
        # The check is a pre-flight: temporalio still enforces the real limit
        # at completion, so a failed lookup only means the default stands in.
        logger.warning(
            "Could not read the payload limit of namespace %s; checking task "
            "results against the server default of %d bytes",
            client.namespace,
            _DEFAULT_PAYLOAD_ERROR_LIMIT_BYTES,
            exc_info=True,
        )
        return None
    reported = response.namespace_info.limits.blob_size_limit_error
    return reported if reported > 0 else _DEFAULT_PAYLOAD_ERROR_LIMIT_BYTES


async def _payload_error_limit(client: Client) -> int:
    """The payload size, in bytes, over which Temporal refuses a task result.

    The limit the namespace reports (``NamespaceInfo.limits.blob_size_limit_error``),
    which is what temporalio's worker checks a result against before it
    completes the activity. Falls back to the server default when the
    namespace reports none or cannot be asked.
    """
    key = (client.service_client.config.target_host, client.namespace)
    lookup = _payload_error_limits.get(key)
    if lookup is None:
        lookup = asyncio.ensure_future(_describe_payload_error_limit(client))
        _payload_error_limits[key] = lookup
    # Shielded: one caller's cancellation must not cancel the shared lookup.
    limit = await asyncio.shield(lookup)
    if limit is None:
        if _payload_error_limits.get(key) is lookup:
            del _payload_error_limits[key]
        return _DEFAULT_PAYLOAD_ERROR_LIMIT_BYTES
    return limit


async def _ensure_result_fits_payload_limit(
    result: object,
    refs_to_persist: int,
    output_path: str | None,
) -> None:
    """Fail the task, before persist, when its result is over the payload limit.

    temporalio checks a result's encoded size against the server's limit only
    when the activity completes, after persist has uploaded the result's
    ephemeral FileReferences. A result it refuses is never recorded, so those
    uploads would stay in the store named by no result (FND-5737). Checking
    first prevents the upload rather than adding a delete path for it.

    The result is encoded as the worker will encode it, with the data
    converter of the activity's client (payload converter, then codec), and
    compared against the limit less the room persist needs to add each ref's
    storage paths. A converter with external storage is not checked: it
    offloads a large payload instead of failing it, and encoding through it
    here would upload.

    Raises:
        ApplicationError: Of type ``PayloadsTooLarge``, non-retryable, as
            temporalio's own check raises it: the same task on the same input
            returns the same oversized result.
    """
    from application_sdk.execution._temporal.converter import (  # noqa: PLC0415 — circular: converter imports app modules that import execution
        create_data_converter,
    )
    from application_sdk.execution.errors import (  # noqa: PLC0415 — circular: execution/__init__.py loads sibling modules + app.base imports execution
        ApplicationError,
    )
    from application_sdk.execution.retry import (  # noqa: PLC0415 — circular: execution/__init__.py loads sibling modules
        _PAYLOADS_TOO_LARGE_TYPE,
    )

    try:
        client: Client | None = activity.client()
    except RuntimeError:
        # Not in a Temporal activity, or one with no client: no server to ask,
        # and the SDK's converter is the one a worker would use.
        client = None
    converter = client.data_converter if client is not None else create_data_converter()
    if converter.external_storage is not None:
        return
    payloads = converter.payload_converter.to_payloads([result])
    if converter.payload_codec is not None:
        payloads = await converter.payload_codec.encode(payloads)
    size = sum(payload.ByteSize() for payload in payloads)
    growth = refs_to_persist * (
        2 * (len(output_path or "") + _PERSISTED_KEY_TAIL_BYTES)
        + _PERSISTED_FIELDS_BYTES
    )
    limit = (
        await _payload_error_limit(client)
        if client is not None
        else _DEFAULT_PAYLOAD_ERROR_LIMIT_BYTES
    )
    if size + growth <= limit:
        return
    raise ApplicationError(
        f"Task result is {size} bytes, and {growth} more once its "
        f"{refs_to_persist} FileReference(s) are persisted, over Temporal's "
        f"payload limit of {limit} bytes. Nothing was uploaded. Return large "
        "data as a FileReference rather than inline in the result.",
        type=_PAYLOADS_TOO_LARGE_TYPE,
        non_retryable=True,
    )


@dataclasses.dataclass
class TaskContext:
    """Context passed to task execution.

    Contains metadata needed to set up the app instance.
    """

    app_name: str
    """Name of the parent app."""

    task_name: str
    """Name of the task being executed."""

    run_id: str
    """Workflow run ID."""

    workflow_id: str = LOCAL_WORKFLOW_ID
    """Temporal workflow ID. Set by the workflow side so both sites read from one transport."""

    heartbeat_timeout_seconds: int | None = 60
    """Heartbeat timeout in seconds. Set to None to disable heartbeating."""

    auto_heartbeat_seconds: int | None = 20
    """Auto-heartbeat interval in seconds. Set to None for manual heartbeats only."""

    run_started_at_epoch: float = 0.0
    """When the *run* started, as wall-clock seconds since the epoch.

    Set by the workflow side from ``workflow.info().start_time``, because nothing
    in ``activity.info()`` carries it and the run-length SLA observation
    (:mod:`application_sdk.execution.run_length`) has to measure the run rather
    than the attempt.

    ``0.0`` means unknown, and no observation is made: a task invoked outside a
    workflow, or a run dispatched by a workflow that predates this field and is
    still in flight across an SDK upgrade. Epoch seconds rather than a
    ``datetime`` so the value is one float on the wire and needs no timezone
    round-trip to be subtracted from this worker's clock."""

    progress_watchdog: ProgressWatchdogMode | None = None
    """This task's declared stall-watchdog mode, or ``None`` for "declares nothing".

    Carries the *declaration*, not the resolved mode, so the fleet-wide default
    and the ``off`` kill-switch are read in the worker actually running the
    watchdog (:func:`~application_sdk.execution.progress.resolve_watchdog_mode`).
    That also makes the field's absence do the right thing: a run dispatched by a
    workflow that predates it lands on the fleet default, so a worker upgrade is
    enough to start producing that app's warn-mode work-list."""

    max_no_progress_seconds: float | None = None
    """This task's declared no-progress allowance in seconds, or ``None`` to
    inherit the fleet-wide one. Resolved alongside
    :attr:`progress_watchdog`, for the same reasons."""

    evicted_heartbeat_details: list[Any] | None = None
    """Heartbeat details the previous attempt last sent before a worker eviction.

    Set by the workflow-side eviction retry loop when it re-dispatches this task
    as a new activity execution. Temporal scopes heartbeat details to an
    execution, so the new execution's ``activity.info().heartbeat_details`` is
    empty; the heartbeat controller falls back to these so
    ``get_heartbeat_details()`` keeps resuming from the last checkpoint across
    pod shutdowns. ``None`` (the default, and for runs dispatched by a workflow
    that predates this field) means nothing to carry."""

    cleanup_enabled: bool | None = None
    """The run's pinned end-of-run cleanup flag (``run_flags``), as the
    dispatching workflow read it.

    The worker that releases the run's state reads it to decide whether to
    delete the run's scratch directory, so a run started with cleanup off keeps
    its files on every pod, whatever that pod's own setting. ``None`` (a run
    whose flags were not pinned, or a workflow that predates this field) means
    the worker's own ``APPLICATION_SDK_ENABLE_CLEANUP_INTERCEPTOR`` decides."""


def _evicted_heartbeat_details(
    controller: TemporalHeartbeatController | NoopHeartbeatController,
) -> tuple[Any, ...]:
    """The heartbeat details to attach to this attempt's ``WorkerEvicted`` failure.

    Best effort, and it has to be: these details ride on the failure so the
    workflow-side eviction loop can hand them to the re-dispatched execution,
    but the failure itself is what makes that re-dispatch happen. If attaching
    them fails the eviction must still be reported cleanly, so every branch here
    degrades to ``()`` rather than raising.

    Two states, not one: ``last_sent_details()`` returns ``None`` when this
    attempt never beat (carry forward what the previous one left) and ``()``
    when it beat with no details (carry nothing — it superseded the checkpoint).

    The encodability check is the load-bearing part. ``ApplicationError.details``
    are serialised by the data converter at completion time, and temporalio
    handles a converter failure by discarding the whole failure and substituting
    a bare ``ApplicationFailureInfo`` with **no type** — which
    ``_is_worker_evicted`` then does not recognise, so the eviction silently
    stops being re-dispatched and burns the task's retry budget instead. That is
    strictly worse than carrying nothing. Details are unvalidated on the
    ``heartbeat_timeout_seconds=None`` path in particular, where a
    ``NoopHeartbeatController`` holds values Temporal has never encoded.
    """
    try:
        sent = controller.last_sent_details()
        details = sent if sent is not None else controller.get_last_heartbeat_details()
    except Exception:
        logger.warning(
            "Could not read heartbeat details while reporting a worker eviction; "
            "the re-dispatched execution will restart from its last durable "
            "checkpoint instead of resuming",
            exc_info=True,
        )
        return ()

    if not details:
        return ()

    try:
        converter = activity.payload_converter()
    except RuntimeError:  # not inside an activity context
        return details  # conformance: ignore[E007] no activity context means no failure conversion ahead; there is nothing for the encodability check to guard

    try:
        converter.to_payloads(details)
    except Exception:
        logger.warning(
            "Heartbeat details for task could not be serialised onto the worker-"
            "eviction failure and were dropped; the re-dispatched execution will "
            "restart from its last durable checkpoint. Heartbeat with values the "
            "Temporal data converter can encode (a HeartbeatDetails model, or "
            "plain JSON-native values)",
            exc_info=True,
        )
        return ()

    return details


def _current_workflow_type() -> str:
    """The run's workflow type, or ``""`` outside an activity context.

    Only ever used as a bounded metric attribute (one value per registered
    workflow), so an empty string on the local path is the right answer rather
    than a reason to raise.
    """
    try:
        return activity.info().workflow_type or ""
    except RuntimeError:  # not inside an activity context
        return ""  # conformance: ignore[E007] activity-context probe; an empty metric attribute is the answer on the local path, not an error worth a log line


def _state_run_key(context: TaskContext) -> tuple[str, str]:
    """``(workflow_id, run_id)`` of the run this activity belongs to.

    Read off ``activity.info()``, as ``TaskStateAccessor`` reads it, so the
    tracked refs land in the slot ``cleanup_files`` / ``cleanup_storage`` read.
    Falls back to the task context outside an activity.
    """
    try:
        info = activity.info()
    except RuntimeError:  # not inside an activity context
        return (
            context.workflow_id,
            context.run_id,
        )  # conformance: ignore[E007] activity-context probe; the task context names the same run on the local path
    return (
        info.workflow_id or context.workflow_id,
        info.workflow_run_id or context.run_id,
    )


def _track_file_refs(run: tuple[str, str], *refs: FileReference) -> None:
    """Add FileReference objects to the run's tracking set in _app_state.

    The slot is keyed by ``(workflow_id, run_id)`` and released by the
    worker's run-state sweeper once the run has closed.

    Thread-safe: acquires _app_state_lock for the full read-modify-write so
    concurrent activities cannot clobber each other's additions.
    """
    if not refs:
        return

    with _app_state_lock:
        state = _app_state.setdefault(run, {})
        tracked: set[FileReference] = state.setdefault(TRACKED_FILE_REFS_KEY, set())
        tracked.update(refs)


def create_activity_from_task(
    task_metadata: TaskMetadata,
) -> Callable[..., Any]:
    """Create a Temporal activity function from a task.

    Args:
        task_metadata: Metadata about the task (input/output types, timeouts, etc.).

    Returns:
        A decorated Temporal activity function.
    """
    activity_name = f"{task_metadata.app_name}:{task_metadata.name}"
    input_type = task_metadata.input_type
    output_type = task_metadata.output_type

    # ADR-0020 steps 7-8. Every fact artifact validation needs about *this app* is
    # constant for the worker's lifetime, so all three are resolved once here and
    # baked into the closure below — the same shape the preflight gate's posture
    # uses — rather than costing a registry lookup on every artifact hand-off.
    # None of the three raises: an app that is not registered yields empty values
    # and a soft posture, so the hook reports every hand-off as non-boundary
    # against the flat generated declaration file and blocks nothing.
    #
    # The posture in particular is resolved here rather than per hand-off on
    # purpose: a worker's blocking behaviour must not be able to change under a
    # running activity because an env var was edited mid-run, and the posture row
    # the worker emitted at boot has to describe the posture its activities
    # actually run.

    boundary_contracts = boundary_contract_types(task_metadata.app_name)
    entrypoint_by_workflow_type = entrypoint_index(task_metadata.app_name)
    enforce_artifact_validation = artifact_validation_enforced(task_metadata.app_name)

    async def activity_fn(context: TaskContext, input_data: Input) -> Output:
        """Execute the task as a Temporal activity."""
        # Resolved per call through the `heartbeat` module rather than bound at
        # module scope, and deliberately so: `application_sdk.execution.heartbeat.
        # auto_heartbeat_loop` is a patch target consumers rely on to neutralise the
        # beat in their own tests, and a module-scope `from ... import` would hold a
        # direct reference that their `patch()` could no longer reach — silently, with
        # the patch succeeding and the real loop still running. The FND-316 cycle does
        # not require hoisting this (it is an intra-`execution` import, not a
        # `storage/` one), so the seam wins.
        from application_sdk.execution.heartbeat import (  # noqa: PLC0415 — preserves the auto_heartbeat_loop patch seam; see above
            NoopHeartbeatController,
            TemporalHeartbeatController,
            auto_heartbeat_loop,
            stop_heartbeat_task,
        )
        from application_sdk.execution.progress_telemetry import (  # noqa: PLC0415 — circular: execution/__init__.py loads sibling modules + app.base imports execution
            closed_hold_observer,
        )

        app_registry = AppRegistry.get_instance()
        app_metadata = app_registry.get(context.app_name)
        app_instance = app_metadata.app_cls()

        run_id = context.run_id or str(uuid4())

        # Read correlation_id from ContextVar (set by CorrelationContextInterceptor)
        from application_sdk.observability.correlation import (  # noqa: PLC0415 — circular: execution/__init__.py loads sibling modules + app.base imports execution
            get_correlation_context,
        )

        corr_ctx = get_correlation_context()
        correlation_id = corr_ctx.correlation_id if corr_ctx else ""

        app_context = AppContext(
            app_name=context.app_name,
            app_version=app_metadata.version,
            # Activities run outside the workflow sandbox, so the image ENV is
            # readable directly here (FND-1684).
            build_id=build_identity(),
            run_id=run_id,
            workflow_id=context.workflow_id,
            correlation_id=correlation_id,
        )

        from application_sdk.infrastructure.context import (  # noqa: PLC0415 — circular: execution/__init__.py loads sibling modules + app.base imports execution
            get_infrastructure,
        )

        infra = get_infrastructure()
        if infra is not None:
            app_context._state_store = infra.state_store
            app_context._secret_store = infra.secret_store
            app_context._storage = infra.storage
            app_context._upstream_storage = infra.upstream_storage

        app_instance._context = app_context

        # Run-scoped paths built anywhere in this activity (build_output_path,
        # run_temp_dir) resolve to this App. Not reset here: the output
        # interceptor persists skipped records after this wrapper returns, and
        # owns the activity-wide scope (it resets the name with its token).
        _running_app_name.set(context.app_name)

        # Record the run on this worker before the body runs, so the run-state
        # sweeper releases it, scratch directory and all, once the run closes —
        # also when every attempt here fails or is cut off. The worker's
        # run-hold interceptor keeps the sweeper off it while the attempt, or a
        # thread it offloaded, still runs.
        _note_run_on_worker(
            _state_run_key(context),
            context.app_name,
            cleanup=(
                context.cleanup_enabled
                if context.cleanup_enabled is not None
                else env_bool(CLEANUP_ENV, True)
            ),
        )

        # Create heartbeat controller based on configuration
        carried_details = tuple(context.evicted_heartbeat_details or ())
        if context.heartbeat_timeout_seconds is not None:
            heartbeat_controller: (
                TemporalHeartbeatController | NoopHeartbeatController
            ) = TemporalHeartbeatController(fallback_details=carried_details)
        else:
            heartbeat_controller = NoopHeartbeatController(
                fallback_details=carried_details
            )

        task_exec_context = TaskExecutionContext(
            app_context=app_context,
            task_name=context.task_name,
            heartbeat_controller=heartbeat_controller,
        )
        app_instance._task_context = task_exec_context

        # One tracker per attempt, bound for the extent of the body. Created
        # unconditionally — deliberately not gated on heartbeat_timeout_seconds,
        # since the stall watchdog is what bounds a wedged attempt on a task
        # that has heartbeating disabled. The binding is what makes it reachable
        # from the framework hooks, `run_in_thread` and `holding_progress()`,
        # none of which is handed a reference (ADR-0018 → *Feeding the
        # tracker*).
        #
        # A block rather than a set/reset pair: no path out of the body can
        # leave a dead attempt's tracker bound to this context — not a raise
        # from `create_task` while the loop is closing, and not a
        # `CancelledError` (a `BaseException`) landing in the cleanup below.
        #
        # The hold observer is the second half of the warn-mode report: every
        # hold this attempt releases is measured, so long *unbounded* holds —
        # invisible to any code audit precisely because they are
        # auto-vouched-for — show up on the app's work-list alongside the
        # no-progress gaps the watchdog reports. Attached here rather than left
        # to the watchdog's own wiring because a hold is worth observing on any
        # task, including one with heartbeating disabled.
        stop_event = asyncio.Event()
        heartbeat_task = None

        # Resolve the allowance once per attempt and hand it to both consumers —
        # the hold observer (whose ``budget_seconds`` docstring names the task's
        # ``max_no_progress_seconds``) and the watchdog below. Resolving here
        # rather than inside each keeps the environment consulted the one the
        # attempt runs in, and keeps the two reports agreeing on one number.
        resolved_no_progress_seconds = resolve_max_no_progress_seconds(
            context.max_no_progress_seconds
        )

        with bind_progress_tracker(
            ProgressTracker(
                on_hold_closed=closed_hold_observer(
                    context.task_name, budget_seconds=resolved_no_progress_seconds
                ),
                # Read by drain_offloads, which bounds a storage fan-out's
                # unwind by the same allowance the watchdog applies.
                max_no_progress_seconds=resolved_no_progress_seconds,
            )
        ) as tracker:
            try:
                # Resolved here rather than on the workflow side so the
                # environment consulted is the one the watchdog runs in — which
                # is what makes `off` a kill-switch an operator can throw on the
                # worker, and what makes a run dispatched before these fields
                # existed land on the fleet default rather than on nothing.
                watchdog_mode = resolve_watchdog_mode(context.progress_watchdog)

                # The watchdog must run on every attempt it governs — including
                # one with heartbeating disabled, where a wedge is otherwise
                # bounded only by the duration backstop. Gating the loop on the
                # heartbeat config would let a declared `enforce` silently never
                # kill a wedge on exactly the tasks the design says it protects.
                # So the loop starts whenever the resolved mode is not `off`;
                # with heartbeating disabled it rides a NoopHeartbeatController
                # beat (a pure watchdog tick that emits no Temporal heartbeat).
                if watchdog_mode is not ProgressWatchdogMode.OFF:
                    # Captured here, in the attempt's own task. The handler below
                    # runs inside the heartbeat task, where
                    # `asyncio.current_task()` would be the watchdog itself — it
                    # would cancel the thing doing the watching and leave the
                    # wedged attempt running.
                    activity_task = asyncio.current_task()

                    def on_stall(
                        stalled_for_seconds: float, last_progress_label: str
                    ) -> None:
                        """Fail this attempt: record the verdict, then cancel it.

                        Recording before cancelling is what makes the two
                        orderings equivalent: the cancellation lands at the
                        attempt's next ``await``, which is never earlier than the
                        return from this call, so the observation is always
                        already there when the handler below reads it.
                        """
                        tracker.flag_stalled(
                            stalled_for_seconds=stalled_for_seconds,
                            last_progress_label=last_progress_label,
                        )
                        if activity_task is not None:
                            activity_task.cancel()

                    heartbeat_task = asyncio.create_task(
                        auto_heartbeat_loop(
                            # ADR-0018's duration *alert*: the run-length SLA
                            # rides the same tick as the beat and the stall
                            # watchdog. `None` whenever there is nothing to
                            # measure — SLA disabled, or a dispatching workflow
                            # that predates `run_started_at_epoch`.
                            run_length=build_run_length_watch(
                                context.run_started_at_epoch,
                                task_name=context.task_name,
                                workflow_type=_current_workflow_type(),
                            ),
                            # The beat interval. With heartbeating disabled the
                            # loop exists only to run the watchdog, so it ticks on
                            # a fixed beat rather than a (``None``) heartbeat
                            # interval — the controller below is then the Noop
                            # one, so the tick emits no Temporal heartbeat.
                            interval_seconds=(
                                context.auto_heartbeat_seconds
                                if context.auto_heartbeat_seconds is not None
                                else _WATCHDOG_ONLY_TICK_SECONDS
                            ),
                            # The heartbeat the tick emits — *not* the controller
                            # built above. With auto-heartbeating disabled
                            # (``auto_heartbeat_seconds=None``) the author opted
                            # out of automatic keepalives, so the loop ticks the
                            # watchdog through a Noop beat and the task's manual
                            # ``heartbeat()`` calls — on the real controller —
                            # stay the only Temporal heartbeats sent. (With
                            # heartbeating off entirely the Noop beat is a
                            # no-op either way, so one selection covers both.)
                            heartbeat_fn=(
                                heartbeat_controller.heartbeat_keepalive
                                if context.auto_heartbeat_seconds is not None
                                else NoopHeartbeatController().heartbeat_keepalive
                            ),
                            stop_event=stop_event,
                            task_name=context.task_name,
                            watchdog_mode=watchdog_mode,
                            max_no_progress_seconds=resolved_no_progress_seconds,
                            progress=tracker,
                            on_stall=on_stall,
                        )
                    )

                from application_sdk.storage.file_ref_sync import (  # noqa: PLC0415 — circular: execution/__init__.py loads sibling modules + app.base imports execution
                    _find_file_refs,
                    has_refs_to_materialize,
                    has_refs_to_persist,
                    materialize_file_refs,
                    persist_file_refs,
                )

                method_name = getattr(
                    task_metadata.func, "__name__", task_metadata.name
                )
                task_method = getattr(app_instance, method_name)

                # Resolve the store once for both FileReference hooks.
                store = infra.storage if infra is not None else None

                # ADR-0020 step 7: both artifact-validation enforcement points ride
                # this seam, and both sit *outside* the `store is not None` guards
                # below — a hand-off that moves no bytes still hands an artifact
                # over, and a check that goes quiet on some paths is
                # indistinguishable from one that passed (FND-401).
                #
                # Declarations are keyed by (entrypoint, contract field name). The
                # field name comes off the walk; the entry point comes off the run's
                # own workflow type, through the index baked in at worker build.
                entrypoint_name = entrypoint_by_workflow_type.get(
                    _current_workflow_type(), ""
                )

                # Materialise any durable FileReferences in the input before the task runs.
                if store is not None and has_refs_to_materialize(input_data):
                    input_data = await materialize_file_refs(
                        store,
                        input_data,
                        upstream_store=(
                            infra.upstream_storage if infra is not None else None
                        ),
                    )

                # Consumer side, after materialise: the bytes this task is about to
                # read are on local disk now, so re-validate them on read. This is
                # the point that stays on permanently — it is the only cover for
                # producers that are not our code and for artifacts already written.
                await validate_artifacts(
                    input_data,
                    side=ARTIFACT_SIDE_INGEST,
                    app_name=context.app_name,
                    entrypoint=entrypoint_name,
                    boundary_contracts=boundary_contracts,
                    enforce=enforce_artifact_validation,
                )

                result = await task_method(input_data)

                # Producer side, BEFORE persist: the bytes are still local and the
                # producing activity is still on the stack, so a flag blames whoever
                # wrote the artifact rather than whoever reads it three hops later.
                await validate_artifacts(
                    result,
                    side=ARTIFACT_SIDE_HANDOFF,
                    app_name=context.app_name,
                    entrypoint=entrypoint_name,
                    boundary_contracts=boundary_contracts,
                    enforce=enforce_artifact_validation,
                )

                # Persist any ephemeral FileReferences in the output after the task completes.
                if store is not None and has_refs_to_persist(result):
                    from application_sdk.execution._temporal.activity_utils import (  # noqa: PLC0415 — circular: execution/__init__.py loads sibling modules + app.base imports execution
                        build_output_path,
                    )
                    from application_sdk.execution._temporal.interceptors.outputs import (  # noqa: PLC0415 — circular: interceptors import app/storage modules that import execution
                        _ensure_result_decodes,
                    )

                    # Before persist, not only in the output interceptor after
                    # it: the check needs no persisted paths, and a result that
                    # fails it is never recorded, so anything persist uploaded
                    # first would be named by no result (FND-5629).
                    _ensure_result_decodes(result, output_type)

                    try:
                        output_path: str | None = build_output_path()
                    except Exception:
                        logger.warning(
                            "build_output_path() failed, proceeding without output path",
                            exc_info=True,
                        )
                        output_path = None

                    # Same reasoning for the size limit temporalio enforces at
                    # completion: a result over it is never recorded either
                    # (FND-5737).
                    await _ensure_result_fits_payload_limit(
                        result,
                        refs_to_persist=sum(
                            1
                            for ref in _find_file_refs(result)
                            if ref.local_path is not None
                            and not ref.is_durable
                            # persist skips these: the app owns their lifecycle
                            and ref.auto_materialize
                        ),
                        output_path=output_path,
                    )
                    result = await persist_file_refs(
                        store, result, output_path=output_path
                    )

                # Track all FileReference local paths for on_complete() cleanup.
                all_refs = _find_file_refs(input_data) + _find_file_refs(result)
                if all_refs:
                    _track_file_refs(_state_run_key(context), *all_refs)

                return cast("Output", result)

            except asyncio.CancelledError as e:
                # In Python 3.8+, ``asyncio.CancelledError`` extends ``BaseException``,
                # so it bypasses the ``except Exception`` block below. We must catch
                # it explicitly to attribute the two cancels the SDK gives a
                # meaning — a stall kill to
                # ``ApplicationError(type="TaskStalledError")`` and a pod
                # termination to ``ApplicationError(type=WORKER_EVICTED_TYPE)`` —
                # and let every other cancel propagate as today.
                #
                # NOTE: converting ``CancelledError`` to a regular exception
                # technically violates asyncio's cancellation protocol — the
                # task ends in done-with-exception state instead of cancelled,
                # so callers keying on ``Task.cancelled()`` would observe False.
                # In practice it only fires on those two attributed cancels,
                # where the only consumer is Temporal's activity wrapper (which
                # records the failure on the wire as ``ApplicationError`` — the
                # exact behaviour we want so the workflow-side eviction loop can
                # re-dispatch). The activity's ``finally`` block still runs for
                # heartbeat cleanup. If we ever surface this swap to a plain
                # asyncio caller, we'd need to relocate it to a Temporal
                # interceptor instead.

                # The stall check comes FIRST, ahead of the shutdown check, and
                # the order is load-bearing rather than stylistic: a stall and a
                # SIGTERM can coincide, and if eviction won that race, a wedged
                # attempt would be mislabelled `WorkerEvicted` and re-dispatched
                # by the workflow-side eviction-retry loop *outside* the normal
                # retry budget — the exact amplification ADR-0018 exists to
                # remove. Attributed to the stall, it spends the task's own retry
                # budget like any other failure.
                stall = tracker.stall
                if stall is not None:
                    from application_sdk.errors.leaves import (  # noqa: PLC0415 — circular: execution/__init__.py loads sibling modules + errors imports observability transitively
                        TaskStalledError,
                    )

                    last_label = stall.last_progress_label or "<none>"
                    _sever_cause_chain(e)
                    raise _to_application_error(
                        TaskStalledError(
                            message=(
                                f"Task '{context.task_name}' made no observable "
                                f"progress for {stall.stalled_for_seconds:.0f}s; "
                                f"last signal was '{last_label}'"
                            ),
                            operation=context.task_name,
                            stalled_for_seconds=stall.stalled_for_seconds,
                            # Left unset rather than "" when the attempt never
                            # reported one: absent reads as absent on the wire,
                            # and "the attempt never made a single observable
                            # signal" is a materially different finding from "it
                            # went quiet after this one".
                            last_progress_label=stall.last_progress_label or None,
                            app_name=context.app_name,
                            run_id=run_id,
                            suggested_action=(
                                "Declare an allowance for the call that "
                                "legitimately runs quiet for this long; otherwise "
                                "look for a retry loop that never exits, or a "
                                "source connection that hung without erroring"
                            ),
                        )
                    ) from _redacted_cause_chain(e)

                if is_worker_shutting_down():
                    from application_sdk.execution.errors import (  # noqa: PLC0415 — circular: execution/__init__.py loads sibling modules + app.base imports execution
                        ApplicationError,
                    )

                    _sever_cause_chain(e)
                    # Carry this attempt's last heartbeat details on the failure:
                    # the workflow-side eviction loop re-dispatches the task as a
                    # NEW activity execution, and Temporal does not carry
                    # heartbeat details across executions. Fall back to what the
                    # previous attempt left behind when this one never beat.
                    evicted_details = _evicted_heartbeat_details(heartbeat_controller)
                    raise ApplicationError(
                        "Activity terminated because the worker pod is shutting down",
                        *evicted_details,
                        type=WORKER_EVICTED_TYPE,
                        non_retryable=True,
                    ) from _redacted_cause_chain(e)
                raise

            # conformance: ignore[E004] exception translator: both branches re-raise; nothing is swallowed
            except Exception as e:
                if isinstance(e, _AppError):
                    raise _to_application_error(e) from _redacted_cause_chain(e)
                from application_sdk.outputs.skipped import (  # noqa: PLC0415 — circular
                    RecordSkipped as _RecordSkipped,
                )

                if isinstance(e, _RecordSkipped):
                    # A mapper skipped a record and the @task never caught it:
                    # an app bug, and deterministic, so retrying cannot help.
                    # str(e) names ids and reason only, never the record.

                    raise _to_application_error(
                        _InternalError(
                            message=(
                                f"{e} — {type(e).__name__} escaped the task "
                                "uncaught; catch RecordSkipped in the per-record "
                                "loop and pass it to skip_record"
                            ),
                            component=context.task_name,
                            invariant="RecordSkipped is caught by the @task loop",
                        )
                    ) from _redacted_cause_chain(e)
                # A local-write OSError on the app's own volume — read-only /
                # permission-denied (the artifact-filesystem pattern family), or
                # disk-full from a write disk_full_guard does not wrap — otherwise
                # re-raises here untyped and re-files as a fresh unclassifiable
                # pattern. Type it once, at this boundary.

                _typed: _AppError | None = classify_unwritable_oserror(e)
                if _typed is None:
                    _typed = classify_disk_full_oserror(e)
                if _typed is not None:
                    raise _to_application_error(_typed) from _redacted_cause_chain(e)
                # Temporal-native failures (including its CancelledError) keep
                # their own wire handling, and a BrokenExecutor must reach the
                # worker as itself so it fails the worker.
                if isinstance(e, (FailureError, concurrent.futures.BrokenExecutor)):
                    raise
                # Any other untyped exception would reach history through
                # Temporal's default converter, which writes str(e) and every
                # __cause__ verbatim — a driver error can quote its DSN. Record
                # the same shape (class name as the wire type, retryable, e's
                # own stack trace) with the text redacted and capped.
                _cause = e.__cause__
                raise _untyped_to_application_error(
                    e, non_retryable=False
                ).with_traceback(e.__traceback__) from (
                    _redacted_cause_chain(_cause) if _cause is not None else None
                )

            finally:
                try:
                    if heartbeat_task is not None:
                        await stop_heartbeat_task(
                            heartbeat_task, stop_event, context.task_name
                        )
                finally:
                    # Nested so the app-instance clears survive the heartbeat
                    # cleanup above raising — in particular a ``CancelledError``,
                    # which is a ``BaseException`` and would otherwise skip
                    # straight past them. (The tracker needs no such guard: its
                    # `with` block unbinds on every exit path, cancellation
                    # included.)
                    app_instance._task_context = None
                    app_instance._context = None

    # Set type annotations with the actual input/output types from task metadata.
    # This is critical for Temporal to properly deserialize the input dataclass.
    activity_fn.__annotations__ = {
        "context": TaskContext,
        "input_data": input_type,
        "return": output_type,
    }

    decorated = activity.defn(name=activity_name)(activity_fn)
    decorated._task_metadata = task_metadata  # pyright: ignore[reportFunctionMemberAccess]
    decorated._activity_name = activity_name  # pyright: ignore[reportFunctionMemberAccess]

    return decorated


def get_all_task_activities() -> list[Callable[..., Any]]:
    """Get all registered tasks as Temporal activity functions."""
    activities: list[Callable[..., Any]] = []
    task_registry = TaskRegistry.get_instance()

    for task_list in task_registry.get_all_tasks().values():
        for task_meta in task_list:
            activity_fn = create_activity_from_task(task_meta)
            activities.append(activity_fn)

    return activities


@deprecated(
    "application_sdk.execution._temporal.activities.get_activity_options is "
    "deprecated and will be removed in v4.0.0: nothing in the SDK calls it. "
    "Declare activity options on @task(...) instead; the App builds the "
    "options it hands Temporal when it registers the task."
)
def get_activity_options(task_metadata: TaskMetadata) -> dict[str, Any]:
    """Get Temporal activity options from task metadata.

    .. deprecated:: 3.59
        Not on any dispatch path: a ``@task`` method's options are built by
        ``execution._temporal.app_workflow._create_task_activity_wrapper``. Declare them on
        ``@task(...)``. Will be removed in v4.0.0.

    Args:
        task_metadata: The task metadata.

    Returns:
        Dict of activity options for workflow.execute_activity(). Carries
        ``schedule_to_close_timeout`` only when the task declares a ceiling on
        its retry product — omitted, as before, when it does not.
    """
    retry_policy = _to_temporal_retry_policy(
        task_metadata.retry_policy
        if task_metadata.retry_policy is not None
        else RetryPolicy(
            max_attempts=task_metadata.retry_max_attempts,
            initial_interval=timedelta(
                seconds=task_metadata.retry_initial_interval_seconds
            ),
            max_interval=timedelta(seconds=task_metadata.retry_max_interval_seconds),
        )
    )

    start_to_close, schedule_to_close = resolve_activity_time_bounds(
        task_metadata.timeout_seconds, task_metadata.schedule_to_close_seconds
    )

    options: dict[str, Any] = {
        "start_to_close_timeout": timedelta(seconds=start_to_close),
        "retry_policy": retry_policy,
    }
    if schedule_to_close is not None:
        options["schedule_to_close_timeout"] = timedelta(seconds=schedule_to_close)
    return options
