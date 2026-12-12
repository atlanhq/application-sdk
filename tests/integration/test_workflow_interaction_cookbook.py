"""Runnable verification of the runtime interactions cookbook
(`docs/guides/runtime-interactions.md`).

Each test mirrors one cookbook example — the App class is as close to the
prose example as practical, with the I/O bits replaced by deterministic
stand-ins so the test runs under the workflow sandbox.

If any of these break, the cookbook is wrong and must be updated in lockstep.
"""

from __future__ import annotations

from datetime import timedelta
from uuid import uuid4

import pytest
from temporalio.client import WorkflowUpdateFailedError
from temporalio.worker import Worker
from temporalio.worker.workflow_sandbox import SandboxedWorkflowRunner

from application_sdk.app import query, signal, sleep, update, wait_condition
from application_sdk.app.base import (
    App,
)
from application_sdk.app.entrypoint import EntryPointMetadata
from application_sdk.contracts.base import Input, Output
from application_sdk.execution._temporal.app_workflow import (
    generate_workflow_class,
)
from application_sdk.execution.sandbox import SandboxConfig
from tests.integration._query_poll import query_until

pytestmark = pytest.mark.integration

_SANDBOX_RUNNER = SandboxedWorkflowRunner(
    restrictions=SandboxConfig().to_temporal_restrictions()
)


def _ep(input_type: type, output_type: type) -> EntryPointMetadata:
    return EntryPointMetadata(
        name="run",
        input_type=input_type,
        output_type=output_type,
        method_name="run",
        implicit=True,
    )


# ---------------------------------------------------------------------------
# Cookbook 1 — Pause / Resume / Graceful Cancel
# ---------------------------------------------------------------------------


class _ExtractInput(Input, allow_unbounded_fields=True):
    total_batches: int = 5


class _ExtractOutput(Output, allow_unbounded_fields=True):
    rows_extracted: int = 0
    final_state: str = ""


class _ReasonInput(Input):
    reason: str = ""


class _StateMessageOutput(Output):
    message: str = ""


class _PauseResumeApp(App):
    def __init__(self) -> None:
        self.state: str = "running"
        self.rows_extracted: int = 0

    async def run(self, input: _ExtractInput) -> _ExtractOutput:
        for _ in range(input.total_batches):
            await wait_condition(lambda: self.state != "paused")
            if self.state == "cancelled":
                break
            self.rows_extracted += 100
            # Yield so updates fired mid-run can interleave between batches.
            # Real apps do I/O here; the test stand-in needs an explicit await.
            await sleep(timedelta(milliseconds=100))
        return _ExtractOutput(
            rows_extracted=self.rows_extracted, final_state=self.state
        )

    @update
    async def pause(self, input: _ReasonInput) -> _StateMessageOutput:
        self.state = "paused"
        return _StateMessageOutput(message=f"paused: {input.reason}")

    @update
    async def resume(self, input: _ReasonInput) -> _StateMessageOutput:
        self.state = "running"
        return _StateMessageOutput(message="resumed")

    @update
    async def graceful_cancel(self, input: _ReasonInput) -> _StateMessageOutput:
        self.state = "cancelled"
        return _StateMessageOutput(message=f"cancelling: {input.reason}")


_PAUSE_RESUME_WF = generate_workflow_class(
    _PauseResumeApp, _ep(_ExtractInput, _ExtractOutput)
)


async def test_cookbook_pause_resume_cycle(temporal_client, task_queue) -> None:
    """Customer pauses mid-extract, then resumes; run completes with full progress."""
    async with Worker(
        temporal_client,
        task_queue=task_queue,
        workflows=[_PAUSE_RESUME_WF],
        workflow_runner=_SANDBOX_RUNNER,
    ):
        handle = await temporal_client.start_workflow(
            _PAUSE_RESUME_WF.run,
            _ExtractInput(total_batches=3),
            id=f"cookbook-pause-resume-{uuid4().hex[:8]}",
            task_queue=task_queue,
            result_type=_ExtractOutput,
        )
        assert (
            await handle.execute_update("pause", _ReasonInput(reason="maintenance"))
        )["message"] == "paused: maintenance"
        assert (await handle.execute_update("resume", _ReasonInput()))[
            "message"
        ] == "resumed"
        result = await handle.result()
    assert result.final_state == "running"
    assert result.rows_extracted == 300  # 3 batches × 100 rows


async def test_cookbook_graceful_cancel_short_circuits_run(
    temporal_client, task_queue
) -> None:
    """graceful_cancel flips state; run() exits its loop without processing
    remaining batches, but with partial progress preserved."""
    async with Worker(
        temporal_client,
        task_queue=task_queue,
        workflows=[_PAUSE_RESUME_WF],
        workflow_runner=_SANDBOX_RUNNER,
    ):
        handle = await temporal_client.start_workflow(
            _PAUSE_RESUME_WF.run,
            _ExtractInput(total_batches=100),
            id=f"cookbook-graceful-cancel-{uuid4().hex[:8]}",
            task_queue=task_queue,
            result_type=_ExtractOutput,
        )
        msg = await handle.execute_update(
            "graceful_cancel", _ReasonInput(reason="user-request")
        )
        assert msg["message"] == "cancelling: user-request"
        result = await handle.result()
    assert result.final_state == "cancelled"
    assert result.rows_extracted < 100 * 100  # short-circuited before all batches


# ---------------------------------------------------------------------------
# Cookbook 2 — Live progress / ETA query
# ---------------------------------------------------------------------------


class _ProgressOutput(Output):
    tables_done: int = 0
    tables_total: int = 0


class _MetricsApp(App):
    def __init__(self) -> None:
        self.tables_done: int = 0
        self.tables_total: int = 5
        self.unblock: bool = False

    async def run(self, input: _ExtractInput) -> _ExtractOutput:
        self.tables_total = input.total_batches
        # Block until the client has had a chance to issue a query.
        await wait_condition(lambda: self.unblock)
        for _ in range(self.tables_total):
            self.tables_done += 1
        return _ExtractOutput(rows_extracted=self.tables_done)

    @query
    def progress(self) -> _ProgressOutput:
        return _ProgressOutput(
            tables_done=self.tables_done, tables_total=self.tables_total
        )

    @signal
    async def go(self) -> None:
        self.unblock = True


_METRICS_WF = generate_workflow_class(_MetricsApp, _ep(_ExtractInput, _ExtractOutput))


async def test_cookbook_progress_query_returns_live_state(
    temporal_client, task_queue
) -> None:
    """Operator queries get_progress mid-run; query reads live App state."""
    async with Worker(
        temporal_client,
        task_queue=task_queue,
        workflows=[_METRICS_WF],
        workflow_runner=_SANDBOX_RUNNER,
    ):
        handle = await temporal_client.start_workflow(
            _METRICS_WF.run,
            _ExtractInput(total_batches=7),
            id=f"cookbook-progress-{uuid4().hex[:8]}",
            task_queue=task_queue,
            result_type=_ExtractOutput,
        )
        # ``tables_total`` is set by run(), so a query answered before run()
        # starts still shows the default; wait for run's value.
        mid_run = await query_until(
            handle, "progress", lambda p: p["tables_total"] == 7
        )
        assert mid_run["tables_done"] == 0
        assert mid_run["tables_total"] == 7
        await handle.signal("go")
        await handle.result()


# ---------------------------------------------------------------------------
# Cookbook 3 — In-flight rate-limit + validator
# ---------------------------------------------------------------------------


class _RateLimitInput(Input):
    rps: int = 100


class _RateLimitOutput(Output):
    rps: int = 0


class _RateLimitedApp(App):
    def __init__(self) -> None:
        self.rps_limit: int = 100
        self.unblock: bool = False

    async def run(self, input: _ExtractInput) -> _ExtractOutput:
        await wait_condition(lambda: self.unblock)
        return _ExtractOutput(rows_extracted=self.rps_limit)

    @update
    async def set_rate_limit(self, input: _RateLimitInput) -> _RateLimitOutput:
        self.rps_limit = input.rps
        return _RateLimitOutput(rps=self.rps_limit)

    @set_rate_limit.validator
    def _validate_rps(self, input: _RateLimitInput) -> None:
        if input.rps < 1 or input.rps > 10_000:
            raise ValueError("rps must be in [1, 10_000]")

    @signal
    async def go(self) -> None:
        self.unblock = True


_RATE_LIMITED_WF = generate_workflow_class(
    _RateLimitedApp, _ep(_ExtractInput, _ExtractOutput)
)


async def test_cookbook_rate_limit_validator_rejects_out_of_range(
    temporal_client, task_queue
) -> None:
    """Out-of-range rate limit is rejected by the validator before the
    interaction body runs; in-range update succeeds and mutates state."""
    async with Worker(
        temporal_client,
        task_queue=task_queue,
        workflows=[_RATE_LIMITED_WF],
        workflow_runner=_SANDBOX_RUNNER,
    ):
        handle = await temporal_client.start_workflow(
            _RATE_LIMITED_WF.run,
            _ExtractInput(),
            id=f"cookbook-rate-limit-{uuid4().hex[:8]}",
            task_queue=task_queue,
            result_type=_ExtractOutput,
        )
        with pytest.raises(WorkflowUpdateFailedError) as exc_info:
            await handle.execute_update("set_rate_limit", _RateLimitInput(rps=99_999))
        assert "rps must be in" in str(exc_info.value.cause)

        new_limit = await handle.execute_update(
            "set_rate_limit", _RateLimitInput(rps=250)
        )
        assert new_limit["rps"] == 250

        await handle.signal("go")
        result = await handle.result()
    assert result.rows_extracted == 250  # state was actually mutated


# ---------------------------------------------------------------------------
# Cookbook 4 — External update advances a watermark
# ---------------------------------------------------------------------------


class _WatermarkInput(Input):
    new_watermark: str = ""


class _WatermarkOutput(Output):
    watermark: str = ""


class _IncrementalApp(App):
    def __init__(self) -> None:
        self.watermark: str = ""
        self.advance_signal: bool = False

    async def run(self, input: _ExtractInput) -> _ExtractOutput:
        # One advance cycle for the test; production code would loop.
        await wait_condition(lambda: self.advance_signal)
        return _ExtractOutput(rows_extracted=0, final_state=self.watermark)

    @update
    async def new_data_available(self, input: _WatermarkInput) -> _WatermarkOutput:
        self.watermark = input.new_watermark
        self.advance_signal = True
        return _WatermarkOutput(watermark=self.watermark)


_INCREMENTAL_WF = generate_workflow_class(
    _IncrementalApp, _ep(_ExtractInput, _ExtractOutput)
)


async def test_cookbook_external_update_advances_watermark(
    temporal_client, task_queue
) -> None:
    """An external service sends a watermark update; run() observes it on the same instance."""
    async with Worker(
        temporal_client,
        task_queue=task_queue,
        workflows=[_INCREMENTAL_WF],
        workflow_runner=_SANDBOX_RUNNER,
    ):
        handle = await temporal_client.start_workflow(
            _INCREMENTAL_WF.run,
            _ExtractInput(),
            id=f"cookbook-watermark-{uuid4().hex[:8]}",
            task_queue=task_queue,
            result_type=_ExtractOutput,
        )
        result_update = await handle.execute_update(
            "new_data_available", _WatermarkInput(new_watermark="2026-05-21T08:00:00Z")
        )
        assert result_update["watermark"] == "2026-05-21T08:00:00Z"
        result = await handle.result()
    assert result.final_state == "2026-05-21T08:00:00Z"


# ---------------------------------------------------------------------------
# Cookbook 5 — Operator probe via query for incident response
# ---------------------------------------------------------------------------


class _CheckpointOutput(Output):
    partition: str | None = None
    offset: int = 0


class _CheckpointedApp(App):
    def __init__(self) -> None:
        self.checkpoint: _CheckpointOutput = _CheckpointOutput()
        self.unblock: bool = False

    async def run(self, input: _ExtractInput) -> _ExtractOutput:
        # Simulate work that updates the checkpoint as it goes.
        self.checkpoint = _CheckpointOutput(partition="shard-7", offset=1842394)
        await wait_condition(lambda: self.unblock)
        return _ExtractOutput(rows_extracted=0)

    @query
    def get_checkpoint(self) -> _CheckpointOutput:
        return self.checkpoint

    @signal
    async def finish(self) -> None:
        self.unblock = True


_CHECKPOINTED_WF = generate_workflow_class(
    _CheckpointedApp, _ep(_ExtractInput, _ExtractOutput)
)


async def test_cookbook_checkpoint_query_returns_position(
    temporal_client, task_queue
) -> None:
    """Oncall queries the live checkpoint without restarting the run."""
    async with Worker(
        temporal_client,
        task_queue=task_queue,
        workflows=[_CHECKPOINTED_WF],
        workflow_runner=_SANDBOX_RUNNER,
    ):
        handle = await temporal_client.start_workflow(
            _CHECKPOINTED_WF.run,
            _ExtractInput(),
            id=f"cookbook-checkpoint-{uuid4().hex[:8]}",
            task_queue=task_queue,
            result_type=_ExtractOutput,
        )
        checkpoint = await query_until(
            handle, "get_checkpoint", lambda c: c["partition"] is not None
        )
        assert checkpoint["partition"] == "shard-7"
        assert checkpoint["offset"] == 1842394
        await handle.signal("finish")
        await handle.result()
