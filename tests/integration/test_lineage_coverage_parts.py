"""Lineage coverage on a real worker: the step is told how many parts to expect.

Runs :class:`CoveragePartsApp` on the dev server with
``APPLICATION_SDK_ENABLE_LINEAGE_COVERAGE`` on and a real local object store.
The coverage step's scheduled input must carry ``expected_parts`` (the app's
two activities before it), and a part lost on the way must read DEGRADED.

With ``RECORD_REPLAY_FIXTURES=1`` the run with no lost part is also written to
``tests/unit/observability/lineage/fixtures/coverage_parts.json``, which
``test_coverage_replay.py`` replays on every PR::

    RECORD_REPLAY_FIXTURES=1 uv run pytest tests/integration/test_lineage_coverage_parts.py
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from uuid import uuid4

import pytest

from application_sdk.app.context import AppContext
from application_sdk.execution.retry import NO_RETRY
from tests.unit.execution.fixtures.replay.harness import RECORD_ENV
from tests.unit.execution.fixtures.replay.replay_app import ReplayInput
from tests.unit.observability.lineage._parts_app import (
    ACTIVITIES_BEFORE_THE_STEP,
    CoveragePartsApp,
)

_IDENTITY = "coverage-parts-worker"

FIXTURE = (
    Path(__file__).parents[1]
    / "unit"
    / "observability"
    / "lineage"
    / "fixtures"
    / "coverage_parts.json"
)


def _step_input_and_result(history) -> tuple[dict, dict]:
    step_input: dict = {}
    result: dict = {}
    for event in history.events:
        if event.HasField("activity_task_scheduled_event_attributes"):
            scheduled = event.activity_task_scheduled_event_attributes
            if scheduled.activity_type.name.endswith(":lineage_coverage_step"):
                for payload in scheduled.input.payloads:
                    data = json.loads(payload.data)
                    # The TaskContext rides first; the input is the payload
                    # with LineageCoverageInput's own fields.
                    if isinstance(data, dict) and "connection_qualified_name" in data:
                        step_input = data
        if event.HasField("activity_task_completed_event_attributes"):
            completed = event.activity_task_completed_event_attributes
            for payload in completed.result.payloads:
                data = json.loads(payload.data)
                if isinstance(data, dict) and "coverage_status" in data:
                    result = data
    return step_input, result


@pytest.mark.integration
@pytest.mark.parametrize("lose", ["", "explain"], ids=["every-part", "a-part-lost"])
async def test_a_real_run_tells_the_step_how_many_parts_to_expect(
    lose, run_worker, executor, reregister_app, temporal_client, monkeypatch, tmp_path
):
    from application_sdk.execution._temporal.interceptors import (
        lineage_coverage as interceptor_module,
    )
    from application_sdk.infrastructure import (
        InfrastructureContext,
        get_infrastructure,
        set_infrastructure,
    )
    from application_sdk.storage.factory import create_local_store
    from application_sdk.testing.fixtures import _redirect_temporary_path

    monkeypatch.setenv("APPLICATION_SDK_ENABLE_LINEAGE_COVERAGE", "true")
    _redirect_temporary_path(monkeypatch, str(tmp_path / "sdk-tmp"))
    inbound = interceptor_module._LineageCoverageActivityInboundInterceptor
    real_save = inbound._save

    async def save(self, recorder, info):
        if lose and info.activity_type.endswith(f":{lose}"):
            raise OSError("the store dropped this part")
        return await real_save(self, recorder, info)

    monkeypatch.setattr(inbound, "_save", save)
    reregister_app(CoveragePartsApp)
    workflow_id = f"coverage-parts-{uuid4().hex[:8]}"
    previous = get_infrastructure()
    set_infrastructure(
        InfrastructureContext(storage=create_local_store(tmp_path / "store"))
    )
    try:
        async with run_worker():
            await executor.execute(
                CoveragePartsApp,
                ReplayInput(value=1, workflow_id=workflow_id),
                context=AppContext(
                    app_name=CoveragePartsApp._app_name, app_version="1.0.0"
                ),
                retry_policy=NO_RETRY,
            )
    finally:
        set_infrastructure(previous or InfrastructureContext())

    history = await temporal_client.get_workflow_handle(workflow_id).fetch_history()
    if not lose and os.environ.get(RECORD_ENV) == "1":
        # The worker identity (pid@hostname) is stamped on events and on the
        # sticky queue's name; a committed fixture carries a neutral one.
        scrubbed = history.to_json().replace(temporal_client.identity, _IDENTITY)
        FIXTURE.write_text(json.dumps(json.loads(scrubbed), indent=2) + "\n")
    step_input, result = _step_input_and_result(history)
    assert step_input.get("expected_parts") == ACTIVITIES_BEFORE_THE_STEP
    if lose:
        assert result["coverage_status"] == "DEGRADED"
        assert "RECORDER_PARTS_MISSING" in result["warnings"]
    else:
        assert (result["coverage_status"], result["warnings"]) == ("OK", [])
