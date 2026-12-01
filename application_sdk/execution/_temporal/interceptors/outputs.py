"""Output interceptor for structured workflow outputs (v3).

This module provides a Temporal interceptor that automatically collects
metrics and artifacts from activities and merges them into the workflow's
return value. This enables the Automation Engine CUE UI to display metrics
like "Total Assets Extracted: 232,008".

v3 adaptation:
    In v3 App.run() returns a Pydantic Output model, not a dict.  The workflow
    interceptor detects this and sets the collected outputs on the model via
    model_copy(update=...) so the return type and every other field stay
    intact for Temporal's pydantic_data_converter.

Architecture:
    - OutputActivityInboundInterceptor: Creates a fresh collector per activity
      and writes what it collected onto the activity's own result
      (``metrics`` / ``artifacts`` on an ``Output`` model, or the reserved
      ``_atlan_outputs`` key on a dict result).
    - _OutputWorkflowOutboundInterceptor: Reads those fields back from every
      completed activity (and local activity) into the workflow's collector.
    - OutputWorkflowInboundInterceptor: At workflow exit, merges the
      workflow's collector into the return value.
    - OutputInterceptor: Top-level interceptor registering both components.

    Outputs travel through Temporal history on the activity result, never
    through process memory. An activity and the workflow that scheduled it
    may run in different worker processes (more than one replica, a restart,
    a dedicated pool queue), and a replay on another worker must rebuild the
    same metrics; a process-local store satisfies neither.

Usage:
    Activities call get_outputs().add_metric(...) during execution.
    The interceptor handles the rest automatically.
"""

import asyncio
import inspect
from collections.abc import Awaitable, Mapping
from typing import TYPE_CHECKING, Any, get_type_hints

from temporalio import activity
from temporalio.worker import (
    ActivityInboundInterceptor,
    ExecuteActivityInput,
    ExecuteWorkflowInput,
    Interceptor,
    StartActivityInput,
    StartLocalActivityInput,
    WorkflowInboundInterceptor,
    WorkflowInterceptorClassInput,
    WorkflowOutboundInterceptor,
)

from application_sdk.app.registry import _running_app_name
from application_sdk.contracts.base import Output, OutputStatus
from application_sdk.errors import InternalError
from application_sdk.execution._temporal.converter import create_data_converter
from application_sdk.observability.logger_adaptor import get_logger
from application_sdk.outputs import current_outputs
from application_sdk.outputs.collector import OutputCollector
from application_sdk.outputs.fetch_failures import (
    FETCH_FAILURES_METRIC,
    FetchFailureSink,
    current_fetch_failures,
    persist_activity_fetch_failures,
)
from application_sdk.outputs.skipped import (
    SKIPPED_RECORDS_METRIC,
    current_skipped_records,
    new_activity_sink,
    persist_activity_skips,
)

if TYPE_CHECKING:
    from pydantic import TypeAdapter
    from pydantic.fields import FieldInfo

logger = get_logger(__name__)

_METRICS_KEY = "metrics"
_ARTIFACTS_KEY = "artifacts"
# Dict results carry outputs under one reserved key rather than ``metrics`` /
# ``artifacts``: a dict activity may return keys of those names as its own
# data, and the workflow must never mistake that data for collected outputs.
_DICT_CARRIER_KEY = "_atlan_outputs"


def _attach_outputs(result: Any, collector: OutputCollector) -> Any:
    """Write an activity's collected outputs onto its result.

    - ``Output`` model: ``metrics`` / ``artifacts`` are set to exactly this
      activity's outputs, and cleared when it collected none. A task that
      returns an upstream task's output unchanged must not carry that
      upstream task's metrics a second time, or the workflow would count
      them twice.
    - dict: the collected namespaces are added under the reserved
      ``_atlan_outputs`` key; the workflow interceptor strips it from a dict
      workflow result. Left untouched when nothing was collected.
    - anything else cannot carry outputs; they are dropped with a warning.

    Returns:
        The result to hand back to Temporal (a copy when it changed).
    """
    data = collector.to_dict()
    if isinstance(result, Output):
        metrics = data.get(_METRICS_KEY)
        artifacts = data.get(_ARTIFACTS_KEY)
        if result.metrics == metrics and result.artifacts == artifacts:
            return result
        return result.model_copy(
            update={_METRICS_KEY: metrics, _ARTIFACTS_KEY: artifacts}
        )
    if not data:
        return result
    if isinstance(result, dict):
        return {**result, _DICT_CARRIER_KEY: data}
    logger.warning(
        "Activity %s recorded outputs but returned %s, which cannot carry them "
        "back to the workflow; return an Output model to keep them. Dropped "
        "metrics: %s; dropped artifacts: %s",
        activity.info().activity_type,
        type(result).__name__,
        sorted(data.get(_METRICS_KEY, {})),
        sorted(data.get(_ARTIFACTS_KEY, {})),
    )
    return result


def _carried_outputs(result: Any) -> OutputCollector | None:
    """Read the outputs an activity carried on its result, if any."""
    if isinstance(result, Output):
        metrics, artifacts = result.metrics, result.artifacts
    elif isinstance(result, Mapping):
        # Only the reserved key: a dict's own ``metrics`` / ``artifacts`` keys
        # are its data, never collected outputs.
        carried = result.get(_DICT_CARRIER_KEY)
        if not isinstance(carried, Mapping):
            return None
        metrics, artifacts = carried.get(_METRICS_KEY), carried.get(_ARTIFACTS_KEY)
    else:
        return None
    # Only the shapes ``to_dict()`` writes.
    if not isinstance(metrics, Mapping):
        metrics = None
    if not isinstance(artifacts, Mapping):
        artifacts = None
    if not metrics and not artifacts:
        return None
    return OutputCollector.from_dict(metrics, artifacts)


class OutputActivityInboundInterceptor(ActivityInboundInterceptor):
    """Interceptor for collecting activity outputs.

    Creates a fresh OutputCollector for each activity execution and writes
    what it collected onto the activity's result, so the outputs reach the
    workflow through Temporal history whichever process runs the workflow.
    """

    async def execute_activity(self, input: ExecuteActivityInput) -> Any:
        """Execute an activity with output collection.

        Args:
            input: The activity execution input.

        Returns:
            The activity's return value, carrying its collected outputs.
        """
        collector = OutputCollector()
        current_outputs.set(collector)
        # Installed up front, like the collector, so skips recorded from child
        # tasks of the activity body land in the same sink.
        current_skipped_records.set(new_activity_sink())
        fetch_failures = FetchFailureSink()
        current_fetch_failures.set(fetch_failures)
        # The task wrapper fills in the App's name; this scope keeps it until
        # the skipped-records part is persisted, under the same run prefix
        # merge_skipped_records lists, and clears it after.
        app_name_token = _running_app_name.set("")

        from application_sdk.storage.file_ref_sync import (  # noqa: PLC0415 — circular: storage imports execution through app.base
            track_attempt_uploads,
        )

        # Records what the task wrapper's persist uploads. Only the result
        # names those objects, so a failure after persist leaves them named by
        # nothing; the except below deletes them before the failure reaches
        # Temporal (FND-5629).
        with track_attempt_uploads() as uploads:
            try:
                try:
                    result = await super().execute_activity(input)
                    sink = current_skipped_records.get()
                    if sink is not None:
                        # Fails open: a storage failure is logged and counted.
                        await persist_activity_skips(sink)
                    # Fails open too; also turns the sink's counts into metrics.
                    await persist_activity_fetch_failures(fetch_failures)
                finally:
                    # Always reset so a failed/cancelled activity doesn't leak its
                    # collector into the next task that runs on this thread.
                    current_outputs.set(None)
                    current_skipped_records.set(None)
                    current_fetch_failures.set(None)
                    _running_app_name.reset(app_name_token)

                try:
                    result = _attach_outputs(result, collector)
                except Exception:
                    # Output collection is non-critical — never let it fail the activity.
                    logger.warning(
                        "Failed to attach collected outputs to the activity result; "
                        "outputs for this activity will be lost.",
                        exc_info=True,
                    )
                # Outside the non-critical block on purpose: an undecodable result
                # must fail the activity, not reach the workflow.
                _ensure_result_decodes(result, _declared_result_type(input.fn))
                if uploads:
                    await _ensure_result_fits(result)
            except Exception:
                if uploads:
                    await uploads.discard("the activity attempt failed")
                raise
        return result


def _declared_result_type(fn: object) -> object:
    """The activity's annotated return type, or ``None`` when it has none.

    This is the type the workflow decodes the result into: Temporal reads it
    from the same annotation when an activity is scheduled by reference, and
    the SDK's ``@task`` activities carry the task's ``output_type`` there.
    Resolved like Temporal's own ``_type_hints_from_func``: a callable
    instance is read through its ``__call__``.
    """
    if fn is None:
        return None
    if not (inspect.isfunction(fn) or inspect.ismethod(fn)):
        fn = getattr(fn if isinstance(fn, type) else type(fn), "__call__", None)
        if fn is None:
            return None
    try:
        return get_type_hints(fn).get("return")
    except (NameError, TypeError):
        # An unresolvable forward reference, or a callable get_type_hints
        # cannot read: fall back to the result's own type.
        return None


def _ensure_result_decodes(result: object, declared: object = None) -> None:
    """Fail the activity when its model result would not decode in the workflow.

    The workflow decodes an activity result into the activity's declared
    return type. A result that does not survive that decode would otherwise
    fail the workflow task, which Temporal retries forever with an error that
    names neither the activity nor the field. Two ways to get there: a value
    assigned after construction that the field's type rejects (a ``None`` on
    an ``int`` field; pydantic does not validate assignment), or a returned
    model of another class than the one declared. Encoding the result and
    decoding it into the declared type with the same converter turns either
    into a non-retryable activity failure that names the activity and the
    fields.

    Only pydantic model results are checked: they are what the workflow
    decodes into a typed contract. With no declared type, the result's own
    class is used. The error lists field paths and error types, never the
    values, which may be sensitive.

    Args:
        result: The value the activity returned.
        declared: The activity's annotated return type, or ``None``.

    Raises:
        InternalError: The result does not decode into the declared type.
    """
    from pydantic import (  # noqa: PLC0415 — cold path: pydantic only when serializing
        BaseModel,
        ValidationError,
    )

    if not isinstance(result, BaseModel):
        return
    converter = create_data_converter().payload_converter
    model_cls = type(result)
    target: Any = model_cls if declared is None else declared
    target_name = getattr(target, "__name__", None) or repr(target)
    try:
        converter.from_payloads(converter.to_payloads([result]), [target])
    except ValidationError as exc:
        problems = sorted(
            {
                f"{'.'.join(str(part) for part in err['loc']) or '<root>'} "
                f"({err['type']})"
                for err in exc.errors(include_input=False, include_url=False)
            }
        )
        activity_type = activity.info().activity_type
        raise InternalError(
            message=(
                f"Activity {activity_type} returned a {model_cls.__name__} that "
                f"does not decode into its declared return type {target_name}, so "
                f"the workflow could not read it: {'; '.join(problems)}. Either a "
                "field holds a value its type rejects, usually one assigned after "
                "the model was built, or the activity returned another class than "
                "it declares. Return the declared type, built with its final values."
            ),
            component=f"activity result ({activity_type})",
            invariant=f"the result decodes into {target_name} through the payload converter",
        ) from None  # the ValidationError text quotes the values


#: Per-namespace ``blob_size_limit_error`` the server reported, or ``None``
#: when it reported none. Fetched once per process: the limit is namespace
#: configuration, and sdk-core reads it the same way, once, at worker start.
_blob_limit_by_namespace: dict[str, int | None] = {}


async def _namespace_blob_limit() -> int | None:
    """The server's payload error limit for this activity's namespace.

    sdk-core enforces the same number on the completion (``TMPRL1103``) and
    learns it the same way, from ``DescribeNamespace``. ``None`` when the
    server reports no limit or the lookup fails: the pre-check then stands
    down and core's own check still applies.
    """
    from temporalio.api.workflowservice.v1 import (  # noqa: PLC0415 — cold path: only for an attempt that persisted refs
        DescribeNamespaceRequest,
    )

    namespace = activity.info().namespace
    if namespace in _blob_limit_by_namespace:
        return _blob_limit_by_namespace[namespace]
    try:
        response = await activity.client().workflow_service.describe_namespace(
            DescribeNamespaceRequest(namespace=namespace)
        )
    except Exception:
        # Not cached: a transient failure should not disable the check for
        # the life of the process.
        logger.warning(
            "Could not read the payload size limit of namespace '%s'; the "
            "result is not size-checked before Temporal's own check, so "
            "outputs this attempt uploaded stay in the store if it is too large",
            namespace,
            exc_info=True,
        )
        return None
    info = response.namespace_info
    limit = info.limits.blob_size_limit_error if info.HasField("limits") else 0
    _blob_limit_by_namespace[namespace] = limit if limit > 0 else None
    return _blob_limit_by_namespace[namespace]


async def _ensure_result_fits(result: object) -> None:
    """Fail the activity here when its result is over the payload limit.

    Temporal's own check (``PayloadsTooLarge``) runs in sdk-core after the
    activity has returned, past the last point the SDK can act. An attempt
    that persisted FileReferences must fail before that, so their objects
    can be deleted first: no result will name them.

    Measured as sdk-core measures it: the serialised size of the ``Payloads``
    the result encodes to, against the namespace's ``blob_size_limit_error``.
    The SDK's converter has no codec and no external storage, so the encode
    is the one the worker makes. Raises the same error type, which
    ``execution.retry`` already makes non-retryable.

    Raises:
        ApplicationError: ``type="PayloadsTooLarge"``, non-retryable.
    """
    from temporalio.api.common.v1 import (  # noqa: PLC0415 — cold path: only for an attempt that persisted refs
        Payloads,
    )

    from application_sdk.execution.errors import (  # noqa: PLC0415 — circular: execution/__init__.py loads sibling modules
        ApplicationError,
    )
    from application_sdk.execution.retry import (  # noqa: PLC0415 — circular: execution/__init__.py loads sibling modules
        _PAYLOADS_TOO_LARGE_TYPE,
    )

    limit = await _namespace_blob_limit()
    if limit is None:
        return
    converter = create_data_converter().payload_converter
    size = Payloads(payloads=converter.to_payloads([result])).ByteSize()
    if size <= limit:
        return
    activity_type = activity.info().activity_type
    raise ApplicationError(
        f"Activity {activity_type} returned a result of {size} bytes, over the "
        f"namespace's payload limit of {limit} bytes, so Temporal cannot record "
        "it. Move the large values into a FileReference.",
        type=_PAYLOADS_TOO_LARGE_TYPE,
        non_retryable=True,
    )


class _OutputWorkflowOutboundInterceptor(WorkflowOutboundInterceptor):
    """Harvests the outputs each completed activity carried on its result.

    The harvest reads the decoded activity result, which comes from workflow
    history, so it is deterministic and a replay on any worker rebuilds the
    same collector.
    """

    def __init__(
        self, next: WorkflowOutboundInterceptor, collector: OutputCollector
    ) -> None:
        super().__init__(next)
        self._collector = collector
        # Handles whose result has not been merged yet. The done callback
        # normally merges and drops each one; ``flush()`` covers a handle whose
        # callback had not run yet when the workflow returned. Keyed by id()
        # for O(1) removal; a dict keeps start order, so merges (and so
        # last-write-wins on string metrics and artifacts) stay deterministic.
        self._pending: dict[int, asyncio.Future[Any]] = {}

    def start_activity(self, input: StartActivityInput) -> Any:
        return self._harvest(self.next.start_activity(input))

    def start_local_activity(self, input: StartLocalActivityInput) -> Any:
        return self._harvest(self.next.start_local_activity(input))

    def _harvest(self, handle: Any) -> Any:
        # Temporal's own handle is a future; an outbound interceptor further
        # down the chain may instead return a coroutine (the Redis lock
        # interceptor does). Keep each kind its own kind, so callers of
        # ``workflow.start_activity`` still get a cancellable handle.
        if asyncio.isfuture(handle):
            self._pending[id(handle)] = handle
            handle.add_done_callback(self._on_done)
            return handle
        if isinstance(handle, Awaitable):
            return self._await_and_merge(handle)
        return handle

    async def _await_and_merge(self, awaitable: Awaitable[Any]) -> Any:
        result = await awaitable
        self._merge(result)
        return result

    def _on_done(self, fut: "asyncio.Future[Any]") -> None:
        if self._pending.pop(id(fut), None) is None:
            return  # already merged by flush()
        if fut.cancelled() or fut.exception() is not None:
            return
        self._merge(fut.result())

    def flush(self) -> None:
        """Merge every completed handle whose done callback has not run yet."""
        for fut in [f for f in self._pending.values() if f.done()]:
            self._on_done(fut)

    def _merge(self, result: Any) -> None:
        try:
            carried = _carried_outputs(result)
            if carried is not None:
                self._collector.merge(carried)
        except Exception:
            # Output enrichment is non-critical — never let it fail the workflow.
            logger.warning(
                "Failed to read outputs carried on an activity result; "
                "they will be missing from the workflow result.",
                exc_info=True,
            )


class OutputWorkflowInboundInterceptor(WorkflowInboundInterceptor):
    """Interceptor for merging outputs at workflow completion.

    Owns the workflow's collector: workflow code's ``get_outputs()`` writes to
    it, and the outbound interceptor merges each completed activity's carried
    outputs into it. After the workflow's run() method completes, merges it
    into the return value under "metrics" and "artifacts"
    namespaces.

    v3 adaptation: when the result is a Pydantic BaseModel (e.g. an Output
    subclass), the outputs are set with model_copy(update=...), so Temporal's
    pydantic_data_converter receives the same typed model back with every
    other field intact.
    """

    def __init__(self, next: WorkflowInboundInterceptor) -> None:
        super().__init__(next)
        self._collector = OutputCollector()
        self._outbound: _OutputWorkflowOutboundInterceptor | None = None

    def init(self, outbound: WorkflowOutboundInterceptor) -> None:
        self._outbound = _OutputWorkflowOutboundInterceptor(outbound, self._collector)
        super().init(self._outbound)

    async def execute_workflow(self, input: ExecuteWorkflowInput) -> Any:
        """Execute a workflow with output merging.

        Args:
            input: The workflow execution input.

        Returns:
            The workflow result, enriched with collected outputs if any.
        """
        current_outputs.set(self._collector)
        try:
            result = await super().execute_workflow(input)
        finally:
            current_outputs.set(None)

        # Only reached when super().execute_workflow() returned without raising.
        try:
            if isinstance(result, dict) and _DICT_CARRIER_KEY in result:
                # A workflow that returns an activity's dict result as its own
                # must not leak the internal carrier into its output.
                result = {k: v for k, v in result.items() if k != _DICT_CARRIER_KEY}
            if self._outbound is not None:
                self._outbound.flush()
            result = _mark_partial_success(result, self._collector)
            if self._collector.has_data():
                result = _merge_outputs_into_result(result, self._collector)
        except Exception:
            # Output enrichment is non-critical — never let it fail the workflow.
            logger.warning(
                "Failed to enrich workflow result with collected outputs; "
                "workflow result returned unchanged.",
                exc_info=True,
            )

        return result


def _mark_partial_success(result: Any, collector: OutputCollector) -> Any:
    """Mark a ``SUCCESS`` run that skipped records or failed fetches as ``PARTIAL_SUCCESS``.

    Derived from the summed ``skipped-records`` and ``fetch-failures``
    metrics, so nothing new travels on activity results. ``FAILURE`` and
    ``PARTIAL_SUCCESS`` set by the app are never changed; a run that recorded
    neither is untouched.
    """
    if not isinstance(result, Output) or result.status != OutputStatus.SUCCESS:
        return result
    if (
        collector.numeric_metric(SKIPPED_RECORDS_METRIC) <= 0
        and collector.numeric_metric(FETCH_FAILURES_METRIC) <= 0
    ):
        return result
    return result.model_copy(update={"status": OutputStatus.PARTIAL_SUCCESS})


def _merge_outputs_into_result(result: Any, collector: OutputCollector) -> Any:
    """Merge collected outputs into a workflow result.

    Handles three cases:

    - dict result: merge directly (v2 / legacy path).
    - Pydantic BaseModel result: ``model_copy(update=...)`` sets the
      ``metrics`` / ``artifacts`` fields and leaves every other field as it
      is. A ``model_dump()`` / ``model_validate()`` round trip would not:
      ``model_dump()`` emits field names, so an aliased field is rejected or
      reset to its default. Each value is first validated against its
      field's declared type, since ``model_copy`` does not validate. A model
      that does not declare those fields, or declares them with a type that
      rejects the collected map, cannot carry outputs and is returned
      unchanged.
    - Other: return just the collector dict (fallback).

    The activity's own result is never replaced by the collected outputs.
    """
    from pydantic import (  # noqa: PLC0415 — cold path: pydantic only when serializing
        BaseModel,
        ValidationError,
    )

    output_data = collector.to_dict()

    if isinstance(result, dict):
        return collector.merge_with(result)

    if isinstance(result, BaseModel):
        model_cls = type(result)
        undeclared = sorted(k for k in output_data if k not in model_cls.model_fields)
        if undeclared:
            logger.warning(
                "Workflow result %s does not declare %s, so collected outputs "
                "cannot be merged into it; returning it unchanged. Subclass "
                "Output to carry metrics and artifacts.",
                model_cls.__name__,
                undeclared,
            )
            return result
        # model_copy does not validate, so check each value against its
        # field's declared type first: a field named ``metrics`` that is not a
        # map must never be set to one.
        try:
            update = {
                k: _field_adapter(model_cls.model_fields[k]).validate_python(v)
                for k, v in output_data.items()
            }
        except ValidationError:
            logger.warning(
                "Workflow result %s declares %s with a type that cannot hold "
                "collected outputs; returning it unchanged.",
                model_cls.__name__,
                sorted(output_data),
                exc_info=True,
            )
            return result
        return result.model_copy(update=update)

    return output_data


def _field_adapter(field: "FieldInfo") -> "TypeAdapter[Any]":
    """A validator for one model field, keeping its ``Annotated`` constraints."""
    from pydantic import (  # noqa: PLC0415 — cold path: pydantic only when serializing
        TypeAdapter,
    )

    annotation: Any = field.rebuild_annotation()
    return TypeAdapter(annotation)


class OutputInterceptor(Interceptor):
    """Temporal interceptor for automatic output collection.

    This interceptor provides structured output collection for both
    workflow and activity executions, enabling metrics and artifacts
    to flow from activities to the workflow's return value.
    """

    def intercept_activity(
        self, next: ActivityInboundInterceptor
    ) -> ActivityInboundInterceptor:
        """Intercept activity executions for output collection.

        Args:
            next: The next interceptor in the chain.

        Returns:
            The output activity interceptor wrapping the chain.
        """
        return OutputActivityInboundInterceptor(super().intercept_activity(next))

    def workflow_interceptor_class(
        self, input: WorkflowInterceptorClassInput
    ) -> type[WorkflowInboundInterceptor] | None:
        """Get the workflow interceptor class for output merging.

        Args:
            input: The interceptor input.

        Returns:
            The workflow interceptor class.
        """
        return OutputWorkflowInboundInterceptor
