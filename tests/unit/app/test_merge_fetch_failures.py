"""FND-5294: the run-end merge is scheduled only when the run recorded fetch failures."""

from __future__ import annotations

from unittest import mock

import orjson
import pytest

import application_sdk.storage as storage
from application_sdk.app import base
from application_sdk.contracts.fetch_failures import (
    MergeFetchFailuresInput,
    MergeFetchFailuresOutput,
)
from application_sdk.execution._temporal import app_workflow
from application_sdk.outputs import Metric, OutputCollector, current_outputs
from application_sdk.outputs.fetch_failures import (
    FETCH_FAILURES_INCOMPLETE_FILE,
    FETCH_FAILURES_LAYOUT,
    FETCH_FAILURES_METRIC,
    FETCH_FAILURES_TRUNCATED_METRIC,
    FETCH_FAILURES_UNPERSISTED_METRIC,
)
from application_sdk.outputs.skipped import MergeResult


@pytest.fixture
def collector():
    c = OutputCollector()
    token = current_outputs.set(c)
    yield c
    current_outputs.reset(token)


@pytest.fixture(autouse=True)
def patched():
    """Run as new workflow code: the fetch-failures-merge patch is applied."""
    with mock.patch(
        "application_sdk.app.base.workflow.patched", return_value=True
    ) as p:
        yield p


@pytest.fixture
def app():
    instance = mock.MagicMock()
    instance.merge_fetch_failures = mock.AsyncMock(
        return_value=MergeFetchFailuresOutput()
    )
    return instance


async def test_no_failures_schedules_nothing(collector, app):
    collector.add_metric(Metric(name="reports", value=5))
    await app_workflow._merge_fetch_failures(app)
    app.merge_fetch_failures.assert_not_awaited()


async def test_failures_schedule_the_merge_with_counts(collector, app):
    collector.add_metric(Metric(name=FETCH_FAILURES_METRIC, value=7))
    collector.add_metric(Metric(name=FETCH_FAILURES_UNPERSISTED_METRIC, value=2))
    await app_workflow._merge_fetch_failures(app)
    app.merge_fetch_failures.assert_awaited_once_with(
        MergeFetchFailuresInput(failure_count=7, unpersisted_count=2)
    )


async def test_replay_of_pre_patch_history_schedules_nothing(collector, app, patched):
    # An app on an older SDK emitted its own ``fetch-failures`` metric; replaying
    # that history must not gain the merge activity.
    patched.return_value = False
    collector.add_metric(Metric(name=FETCH_FAILURES_METRIC, value=3))
    await app_workflow._merge_fetch_failures(app)
    patched.assert_called_once_with("fetch-failures-merge")
    app.merge_fetch_failures.assert_not_awaited()


async def test_no_failures_does_not_record_the_patch_marker(collector, app, patched):
    await app_workflow._merge_fetch_failures(app)
    patched.assert_not_called()


async def test_merge_failure_fails_open_and_counts_the_rest(collector, app):
    collector.add_metric(Metric(name=FETCH_FAILURES_METRIC, value=7))
    collector.add_metric(Metric(name=FETCH_FAILURES_UNPERSISTED_METRIC, value=2))
    app.merge_fetch_failures.side_effect = RuntimeError("store down")
    with mock.patch.object(app_workflow, "_safe_log") as safe_log:
        await app_workflow._merge_fetch_failures(app)

    assert safe_log.call_args.args[0] == "error"
    assert collector.numeric_metric(FETCH_FAILURES_UNPERSISTED_METRIC) == 7


async def test_task_merges_the_fetch_failures_layout_and_records_truncation(
    collector,
):
    with (
        mock.patch(
            "application_sdk.execution.build_output_path", return_value="artifacts/run"
        ),
        mock.patch(
            "application_sdk.execution._temporal.activity_utils.run_temp_dir",
            return_value="/tmp/x",
        ),
        mock.patch(
            "application_sdk.outputs.skipped.merge_run_log",
            new_callable=mock.AsyncMock,
            return_value=MergeResult(key="artifacts/run/fetch-failures.ndjson", kept=5),
        ) as merge,
        mock.patch.object(
            base, "_write_incomplete_marker", new_callable=mock.AsyncMock
        ),
    ):
        out = await base.App.merge_fetch_failures(
            mock.MagicMock(),
            MergeFetchFailuresInput(failure_count=10, unpersisted_count=2),
        )

    merge.assert_awaited_once_with("artifacts/run", "/tmp/x", FETCH_FAILURES_LAYOUT)
    assert (out.kept, out.truncated) == (5, 3)
    assert collector.numeric_metric(FETCH_FAILURES_TRUNCATED_METRIC) == 3


_MARKER_KEY = f"artifacts/run/{FETCH_FAILURES_INCOMPLETE_FILE}"


@pytest.fixture
def marker_store(tmp_path):
    """Object-store double for the marker, and a merge whose result each test sets."""
    objects: dict[str, bytes] = {}

    async def upload_file(key, local_path):
        objects[key] = local_path.read_bytes()

    async def delete(key):
        return objects.pop(key, None) is not None

    with (
        mock.patch(
            "application_sdk.execution.build_output_path", return_value="artifacts/run"
        ),
        mock.patch(
            "application_sdk.execution._temporal.activity_utils.run_temp_dir",
            return_value=str(tmp_path),
        ),
        mock.patch(
            "application_sdk.outputs.skipped.merge_run_log", new_callable=mock.AsyncMock
        ) as merge,
        mock.patch.multiple(storage, upload_file=upload_file, delete=delete),
    ):
        yield objects, merge


async def _merge(failure_count: int, unpersisted_count: int = 0):
    return await base.App.merge_fetch_failures(
        mock.MagicMock(),
        MergeFetchFailuresInput(
            failure_count=failure_count, unpersisted_count=unpersisted_count
        ),
    )


@pytest.mark.parametrize(
    ("unpersisted_count", "pending"),
    [
        (0, {"pending": True}),
        (2, {"pending": True, "unpersisted": 2}),
    ],
)
async def test_marker_is_pending_while_the_merge_runs(
    collector, marker_store, unpersisted_count, pending
):
    objects, merge = marker_store
    merge.side_effect = RuntimeError("store down")

    with pytest.raises(RuntimeError):
        await _merge(5, unpersisted_count)

    assert orjson.loads(objects[_MARKER_KEY]) == pending


@pytest.mark.parametrize(
    ("failure_count", "unpersisted_count", "kept", "marker"),
    [
        (10, 2, 5, {"truncated": 3, "unpersisted": 2}),  # truncated and unpersisted
        (10, 0, 5, {"truncated": 5, "unpersisted": 0}),  # truncated only
        (4, 4, 0, {"truncated": 0, "unpersisted": 4}),  # no part reached storage
    ],
)
async def test_incomplete_merge_leaves_the_counts(
    collector, marker_store, failure_count, unpersisted_count, kept, marker
):
    objects, merge = marker_store
    merge.return_value = MergeResult(key=None, kept=kept)

    await _merge(failure_count, unpersisted_count)

    assert orjson.loads(objects[_MARKER_KEY]) == marker


async def test_complete_merge_deletes_the_marker(collector, marker_store):
    objects, merge = marker_store
    merge.return_value = MergeResult(key="artifacts/run/fetch-failures.ndjson", kept=5)

    await _merge(5)
    await _merge(5)  # a retry is idempotent

    assert objects == {}


async def test_failed_marker_delete_is_logged_not_raised(collector, marker_store):
    objects, merge = marker_store
    merge.return_value = MergeResult(key="artifacts/run/fetch-failures.ndjson", kept=5)

    with (
        mock.patch.object(
            storage, "delete", mock.AsyncMock(side_effect=RuntimeError("store down"))
        ),
        mock.patch("application_sdk.outputs.fetch_failures._logger") as logger,
    ):
        out = await _merge(5)

    assert out.kept == 5
    assert "incomplete marker" in logger.warning.call_args.args[0]
    assert orjson.loads(objects[_MARKER_KEY]) == {"pending": True}
