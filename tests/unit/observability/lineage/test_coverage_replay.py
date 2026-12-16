"""An app that adds ``run_lineage_coverage`` still replays its older runs.

The committed ``defaults`` history (``tests/unit/execution/fixtures/replay``)
was recorded by an app whose ``run()`` calls one task and returns. The same
app with a lineage coverage call added must replay that history unchanged: a
run in flight when the new build deploys has no coverage activity in its
history, so scheduling one on replay is a nondeterminism error.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest
from temporalio.contrib.pydantic import pydantic_data_converter
from temporalio.worker import Replayer, UnsandboxedWorkflowRunner

from application_sdk.contracts.lineage_coverage import (
    LineageCoverageInput,
    LineageCoverageOutput,
)
from application_sdk.observability.lineage import AssetRule, CoverageSpec
from tests.unit.execution.fixtures.replay.harness import load_fixture
from tests.unit.execution.fixtures.replay.replay_app import (
    ReplayFixtureApp,
    ReplayInput,
    ReplayOutput,
)


async def test_a_history_from_before_coverage_replays_with_it_added(
    clean_app_registry, clean_task_registry
) -> None:
    from application_sdk.app.base import App
    from application_sdk.app.task import task
    from application_sdk.execution._temporal.worker import build_interceptors
    from application_sdk.execution._temporal.workflows import get_all_app_workflows
    from application_sdk.execution.settings import InterceptorSettings

    class ReplayFixtureWithCoverage(App):
        # The recorded workflow type: the same app, one build later.
        name = ReplayFixtureApp._app_name
        version = ReplayFixtureApp.version
        lineage_coverage = CoverageSpec(assets=(AssetRule("BiDataset"),))

        @task(timeout_seconds=30, retry_max_attempts=1)
        async def add_one(self, input: ReplayInput) -> ReplayOutput:
            return ReplayOutput(result=input.value + 1)

        async def run(self, input: ReplayInput) -> ReplayOutput:
            out = await self.add_one(input)
            await self.run_lineage_coverage(LineageCoverageInput(output_prefix="x"))
            return out

    replayer = Replayer(
        workflows=get_all_app_workflows(),
        interceptors=build_interceptors(
            InterceptorSettings(
                enable_event_interceptor=True, enable_cleanup_interceptor=True
            )
        ),
        workflow_runner=UnsandboxedWorkflowRunner(),
        data_converter=pydantic_data_converter,
    )
    result = await replayer.replay_workflow(
        load_fixture("defaults"), raise_on_replay_failure=False
    )
    assert result.replay_failure is None, result.replay_failure


class _WithSpec:
    lineage_coverage = CoverageSpec(assets=(AssetRule("BiDataset"),))

    def __init__(self) -> None:
        self.lineage_coverage_step = AsyncMock(
            return_value=LineageCoverageOutput(coverage_status="OK")
        )


@pytest.mark.parametrize("patched, expected", [(False, "SKIPPED"), (True, "OK")])
async def test_the_coverage_activity_is_scheduled_only_under_its_patch(
    patched: bool, expected: str
) -> None:
    from application_sdk.app import base

    app = _WithSpec()
    with (
        patch.object(base.workflow, "in_workflow", return_value=True),
        patch.object(base.workflow, "patched", return_value=patched) as marker,
    ):
        out = await base.App.run_lineage_coverage(
            app,  # type: ignore[arg-type]
            LineageCoverageInput(output_prefix="x"),
        )
    assert out.coverage_status == expected
    assert app.lineage_coverage_step.await_count == int(patched)
    marker.assert_called_once_with("lineage-coverage-step")


@pytest.mark.parametrize("recording", ["defaults", "flags_off"])
async def test_a_committed_history_replays_with_coverage_on(
    recording: str, clean_app_registry, clean_task_registry
) -> None:
    """The coverage interceptor counts activities in workflow code; that must
    add no command, so every committed history replays with the flag on."""
    from temporalio.worker.workflow_sandbox import SandboxedWorkflowRunner

    from application_sdk.app.base import _register_tasks
    from application_sdk.execution._temporal.worker import build_interceptors
    from application_sdk.execution._temporal.workflows import get_all_app_workflows
    from application_sdk.execution.sandbox import SandboxConfig, host_library_modules
    from application_sdk.execution.settings import InterceptorSettings
    from tests.unit.execution.fixtures.replay.harness import RECORDINGS

    clean_app_registry.register(
        name=ReplayFixtureApp._app_name,
        version=ReplayFixtureApp.version,
        app_cls=ReplayFixtureApp,
        input_type=ReplayFixtureApp._input_type,
        output_type=ReplayFixtureApp._output_type,
        entry_points=ReplayFixtureApp._app_metadata.entry_points,
        legacy_workflow_types=ReplayFixtureApp._app_metadata.legacy_workflow_types,
        allow_override=True,
    )
    _register_tasks(ReplayFixtureApp, ReplayFixtureApp._app_name)
    flags = RECORDINGS[recording]
    replayer = Replayer(
        workflows=get_all_app_workflows(),
        interceptors=build_interceptors(
            InterceptorSettings(
                enable_event_interceptor=flags["events"],
                enable_cleanup_interceptor=flags["cleanup"],
                enable_lineage_coverage=True,
            )
        ),
        workflow_runner=SandboxedWorkflowRunner(
            restrictions=SandboxConfig()
            .with_passthrough_modules(*host_library_modules({"tests"}))
            .to_temporal_restrictions()
        ),
        data_converter=pydantic_data_converter,
    )
    result = await replayer.replay_workflow(
        load_fixture(recording), raise_on_replay_failure=False
    )
    assert result.replay_failure is None, result.replay_failure
