"""M: Multi-entry-point (@entrypoint) integration tests.

Verifies that Apps with multiple @entrypoint methods:
  - Dispatch to the correct method when entry_point is specified
  - Propagate NonRetryableError as non-retryable ApplicationError
  - Call on_complete() after both success and failure

Requires a running Temporal dev server (see conftest.py).
"""

from collections.abc import Mapping
from typing import ClassVar
from uuid import uuid4

import pytest
from temporalio.client import WorkflowFailureError
from temporalio.exceptions import ApplicationError

from application_sdk.app.base import App, NonRetryableError
from application_sdk.app.context import AppContext
from application_sdk.app.entrypoint import entrypoint
from application_sdk.app.task import task
from application_sdk.contracts.base import Input, Output
from application_sdk.execution.retry import NO_RETRY, RetryPolicy

# ---------------------------------------------------------------------------
# All App/Input/Output classes at module level so Temporal's sandboxed runner
# can import them by module path.  clean_registries (autouse in conftest)
# resets AppRegistry/TaskRegistry before each test; each test calls
# reregister_app() to restore entries before spinning up the worker.
# ---------------------------------------------------------------------------

# --- Dispatch ---


class ExtractInput(Input):
    source: str = ""


class ExtractOutput(Output):
    rows: int = 0


class MineInput(Input):
    query: str = ""


class MineOutput(Output):
    count: int = 0


class DispatchApp(App):
    @entrypoint
    async def extract(self, input: ExtractInput) -> ExtractOutput:
        return ExtractOutput(rows=len(input.source))

    @entrypoint
    async def mine_queries(self, input: MineInput) -> MineOutput:
        return MineOutput(count=len(input.query))


# --- NonRetryableError ---


class NRMultiInput(Input):
    pass


class NRMultiOutput(Output):
    pass


class NRMultiApp(App):
    @entrypoint
    async def fail_hard(self, input: NRMultiInput) -> NRMultiOutput:
        raise NonRetryableError("multi-ep non-retryable")

    @entrypoint
    async def succeed(self, input: NRMultiInput) -> NRMultiOutput:
        return NRMultiOutput()


# --- on_complete lifecycle ---

# Shared with workflow code (on_complete) only because the tests that read it
# pass this module through the sandbox.
_lifecycle_log: list[str] = []


class LifecycleInput(Input):
    pass


class LifecycleOutput(Output):
    pass


class LifecycleMultiApp(App):
    async def on_complete(self) -> None:
        _lifecycle_log.append("called")

    @task
    async def do_work(self, input: LifecycleInput) -> LifecycleOutput:
        return LifecycleOutput()

    @entrypoint
    async def run_a(self, input: LifecycleInput) -> LifecycleOutput:
        return await self.do_work(input)

    @entrypoint
    async def run_fail(self, input: LifecycleInput) -> LifecycleOutput:
        raise ValueError("intentional failure in run_fail")


# --- legacy workflow type aliases (CNCT-199) ---


class LegacyAliasInput(Input):
    value: str = ""


class LegacyAliasOutput(Output):
    length: int = 0


class LegacyAliasApp(App):
    """Multi-entry-point app preserving a bare legacy type on one entry point."""

    name = "legacy-alias-app"
    legacy_workflow_types: ClassVar[Mapping[str, str]] = {
        "LegacyBareWorkflow": "modern-name"
    }

    @entrypoint(default=True)
    async def modern_name(self, input: LegacyAliasInput) -> LegacyAliasOutput:
        return LegacyAliasOutput(length=len(input.value))

    @entrypoint
    async def other(self, input: LegacyAliasInput) -> LegacyAliasOutput:
        return LegacyAliasOutput(length=-1)


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


@pytest.mark.integration
async def test_extract_entry_point_dispatches_correctly(
    run_worker, executor, reregister_app
):
    """M1.1: extract entry point returns ExtractOutput with correct row count."""
    reregister_app(DispatchApp)
    async with run_worker():
        context = AppContext(app_name=DispatchApp._app_name, app_version="1.0.0")
        result = await executor.execute(
            DispatchApp,
            ExtractInput(source="abc"),
            context=context,
            retry_policy=NO_RETRY,
            entry_point="extract",
        )
    assert result.rows == 3


@pytest.mark.integration
async def test_mine_queries_entry_point_dispatches_correctly(
    run_worker, executor, reregister_app
):
    """M1.2: mine_queries entry point returns MineOutput with correct count."""
    reregister_app(DispatchApp)
    async with run_worker():
        context = AppContext(app_name=DispatchApp._app_name, app_version="1.0.0")
        result = await executor.execute(
            DispatchApp,
            MineInput(query="SELECT 1"),
            context=context,
            retry_policy=NO_RETRY,
            entry_point="mine-queries",
        )
    assert result.count == 8  # len("SELECT 1")


@pytest.mark.integration
async def test_entry_points_are_independent(run_worker, executor, reregister_app):
    """M1.3: Two entry points on the same app execute independently."""
    reregister_app(DispatchApp)
    async with run_worker():
        context = AppContext(app_name=DispatchApp._app_name, app_version="1.0.0")
        extract_result = await executor.execute(
            DispatchApp,
            ExtractInput(source="hello"),
            context=context,
            retry_policy=NO_RETRY,
            entry_point="extract",
        )
        mine_result = await executor.execute(
            DispatchApp,
            MineInput(query="hi"),
            context=context,
            retry_policy=NO_RETRY,
            entry_point="mine-queries",
        )
    assert extract_result.rows == 5
    assert mine_result.count == 2


@pytest.mark.integration
async def test_non_retryable_error_from_entrypoint_app(
    run_worker, executor, reregister_app
):
    """M2.1: NonRetryableError raised inside a @entrypoint method propagates as non-retryable."""
    reregister_app(NRMultiApp)
    async with run_worker():
        context = AppContext(app_name=NRMultiApp._app_name, app_version="1.0.0")
        with pytest.raises(WorkflowFailureError) as exc_info:
            await executor.execute(
                NRMultiApp,
                NRMultiInput(),
                context=context,
                retry_policy=RetryPolicy(max_attempts=5),
                entry_point="fail-hard",
            )

    cause: BaseException | None = exc_info.value
    while cause is not None:
        if "multi-ep non-retryable" in str(cause):
            break
        cause = getattr(cause, "cause", None) or cause.__cause__
    assert cause is not None, "Expected 'multi-ep non-retryable' in exception chain"
    assert getattr(cause, "non_retryable", False), (
        "Expected ApplicationError.non_retryable=True — error would be retried"
    )


@pytest.mark.integration
async def test_on_complete_called_after_entrypoint_success(
    run_worker, executor, reregister_app
):
    """M3.1: on_complete() fires after a successful @entrypoint execution."""
    _lifecycle_log.clear()
    reregister_app(LifecycleMultiApp)
    async with run_worker(passthrough_modules={__name__}):
        context = AppContext(app_name=LifecycleMultiApp._app_name, app_version="1.0.0")
        await executor.execute(
            LifecycleMultiApp,
            LifecycleInput(),
            context=context,
            retry_policy=NO_RETRY,
            entry_point="run-a",
        )
    assert _lifecycle_log == ["called"]


@pytest.mark.integration
async def test_on_complete_called_after_entrypoint_failure(
    run_worker, executor, reregister_app
):
    """M3.2: on_complete() fires even when a @entrypoint method raises."""
    _lifecycle_log.clear()
    reregister_app(LifecycleMultiApp)
    async with run_worker(passthrough_modules={__name__}):
        context = AppContext(app_name=LifecycleMultiApp._app_name, app_version="1.0.0")
        with pytest.raises(WorkflowFailureError) as exc_info:
            await executor.execute(
                LifecycleMultiApp,
                LifecycleInput(),
                context=context,
                retry_policy=NO_RETRY,
                entry_point="run-fail",
            )
    # The run failed because the run-fail entrypoint raised, not elsewhere.
    entrypoint_error = exc_info.value.cause
    assert isinstance(entrypoint_error, ApplicationError), repr(entrypoint_error)
    assert entrypoint_error.type == "ValueError"
    assert "intentional failure in run_fail" in str(entrypoint_error)
    assert _lifecycle_log == ["called"]


@pytest.mark.integration
@pytest.mark.parametrize(
    "workflow_type",
    ["LegacyBareWorkflow", "legacy-alias-app:modern-name"],
    ids=["legacy-alias", "canonical"],
)
async def test_alias_and_canonical_both_dispatch(
    run_worker, temporal_client, task_queue, reregister_app, workflow_type
):
    """G1: both registered types reach the entry point and return its Output.

    Dispatches by raw Temporal type rather than through the executor, because
    the point is that a caller holding either name finds a handler. A type no
    worker registered would not error — the run would sit open until timeout.
    """
    reregister_app(LegacyAliasApp)
    async with run_worker():
        result = await temporal_client.execute_workflow(
            workflow_type,
            LegacyAliasInput(value="abcd"),
            id=f"ovr-{uuid4().hex[:8]}",
            task_queue=task_queue,
            result_type=LegacyAliasOutput,
        )
    assert isinstance(result, LegacyAliasOutput)
    assert result.length == 4


@pytest.mark.integration
async def test_executor_dispatches_canonical_despite_alias(
    run_worker, executor, task_queue, reregister_app
):
    """C1: the executor emits the canonical type even when an alias exists."""
    reregister_app(LegacyAliasApp)
    async with run_worker():
        context = AppContext(app_name=LegacyAliasApp._app_name, app_version="1.0.0")
        result = await executor.execute(
            LegacyAliasApp,
            LegacyAliasInput(value="abcd"),
            context=context,
            retry_policy=NO_RETRY,
            entry_point="modern-name",
        )
    assert isinstance(result, LegacyAliasOutput)
    assert result.length == 4


@pytest.mark.integration
async def test_alias_run_logs_the_deprecation_signal(
    run_worker, temporal_client, task_queue, reregister_app
):
    """E1: a run arriving on the alias names itself in the logs; a canonical
    run stays silent.

    Asserted on the log call's structured fields through a directly-attached
    loguru sink: the SDK's logger adapter emits through loguru (stdlib
    handlers never see it), and matching the typed fields instead of prose
    keeps a rewording from breaking the test.
    """
    from loguru import logger as loguru_logger

    extras: list[dict] = []
    sink_id = loguru_logger.add(
        lambda m: extras.append(dict(m.record["extra"])), level="WARNING"
    )
    try:
        reregister_app(LegacyAliasApp)
        async with run_worker():
            await temporal_client.execute_workflow(
                "LegacyBareWorkflow",
                LegacyAliasInput(value="abcd"),
                id=f"ovr-dep-{uuid4().hex[:8]}",
                task_queue=task_queue,
                result_type=LegacyAliasOutput,
            )
            alias_signals = [
                e
                for e in extras
                if e.get("legacy_workflow_type") == "LegacyBareWorkflow"
            ]
            assert alias_signals, "alias run must log the deprecation signal"
            assert (
                alias_signals[0].get("canonical_workflow_type")
                == "legacy-alias-app:modern-name"
            )

            extras.clear()
            await temporal_client.execute_workflow(
                "legacy-alias-app:modern-name",
                LegacyAliasInput(value="abcd"),
                id=f"ovr-can-{uuid4().hex[:8]}",
                task_queue=task_queue,
                result_type=LegacyAliasOutput,
            )
            assert not any("legacy_workflow_type" in e for e in extras), (
                "canonical run must not log the deprecation signal"
            )
    finally:
        loguru_logger.remove(sink_id)


@pytest.mark.integration
async def test_entry_point_without_alias_keeps_canonical_type(
    run_worker, temporal_client, task_queue, reregister_app
):
    """M4.2: an alias for one entry point does not move its siblings."""
    reregister_app(LegacyAliasApp)
    async with run_worker():
        result = await temporal_client.execute_workflow(
            "legacy-alias-app:other",
            LegacyAliasInput(value="abcd"),
            id=f"ovr-other-{uuid4().hex[:8]}",
            task_queue=task_queue,
            result_type=LegacyAliasOutput,
        )
    assert result.length == -1
