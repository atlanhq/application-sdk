"""FND-5294: the run-end merge is scheduled only when the run recorded fetch failures."""

from __future__ import annotations

from unittest import mock

import msgspec
import pytest

import application_sdk.outputs.fetch_failures as fetch_failures
import application_sdk.storage as storage
from application_sdk.app import base
from application_sdk.contracts.base import PublishInputMixin
from application_sdk.contracts.fetch_failures import (
    MergeFetchFailuresInput,
    MergeFetchFailuresOutput,
)
from application_sdk.execution._temporal import app_workflow
from application_sdk.outputs import Metric, OutputCollector, current_outputs
from application_sdk.outputs.fetch_failures import (
    FETCH_FAILURES_FILE,
    FETCH_FAILURES_INCOMPLETE_FILE,
    FETCH_FAILURES_METRIC,
    FETCH_FAILURES_SCOPED_DUPLICATES_METRIC,
    FETCH_FAILURES_SCOPED_TRUNCATED_METRIC,
    FETCH_FAILURES_SCOPED_UNPERSISTED_METRIC,
    FETCH_FAILURES_TRUNCATED_METRIC,
    FETCH_FAILURES_UNPERSISTED_METRIC,
    MAX_SKIPPED_RECORDS,
    FetchFailureReason,
    FetchFailureScope,
    FetchFailureSink,
    current_fetch_failures,
    persist_activity_fetch_failures,
    record_fetch_failure,
)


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


async def test_scoped_losses_reach_the_merge_input(collector, app):
    collector.add_metric(Metric(name=FETCH_FAILURES_METRIC, value=7))
    collector.add_metric(Metric(name=FETCH_FAILURES_SCOPED_TRUNCATED_METRIC, value=3))
    collector.add_metric(Metric(name=FETCH_FAILURES_SCOPED_UNPERSISTED_METRIC, value=1))
    collector.add_metric(Metric(name=FETCH_FAILURES_SCOPED_DUPLICATES_METRIC, value=2))
    await app_workflow._merge_fetch_failures(app)
    app.merge_fetch_failures.assert_awaited_once_with(
        MergeFetchFailuresInput(
            failure_count=7,
            scoped_truncated_count=3,
            scoped_unpersisted_count=1,
            scoped_duplicate_count=2,
        )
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


class _Out(PublishInputMixin):
    pass


def test_path_is_the_merge_key_whatever_output_path_is(collector):
    """R3.1: the advertised path is where ``merge_fetch_failures`` writes."""
    out = _Out(output_path="custom/place/for/this/run")
    collector.add_metric(Metric(name=FETCH_FAILURES_METRIC, value=4))

    app_workflow._stamp_fetch_failures(out, "my-app", "wf-1", "run-1")

    # merge_fetch_failures writes under build_output_path() of the same run.
    with (
        mock.patch(
            "application_sdk.app.registry.AppRegistry.resolve_running_app_name",
            return_value="my-app",
        ),
        mock.patch(
            "application_sdk.execution._temporal.activity_utils.get_workflow_id",
            return_value="wf-1",
        ),
        mock.patch(
            "application_sdk.execution._temporal.activity_utils.get_workflow_run_id",
            return_value="run-1",
        ),
    ):
        from application_sdk.execution._temporal.activity_utils import (
            build_output_path,
        )

        merge_key = f"{build_output_path()}/{FETCH_FAILURES_FILE}"
    assert out.fetch_failures_path == merge_key
    assert out.fetch_failure_count == 4


def test_count_is_zero_with_no_failures(collector):
    out = _Out()
    assert out.fetch_failure_count == -1  # unknown until the framework sets it
    app_workflow._stamp_fetch_failures(out, "my-app", "wf-1", "run-1")
    assert out.fetch_failure_count == 0


def test_a_non_publish_result_is_left_alone(collector):
    out = MergeFetchFailuresOutput()
    app_workflow._stamp_fetch_failures(out, "my-app", "wf-1", "run-1")
    assert not hasattr(out, "fetch_failures_path")


_RUN = "artifacts/run"
_MARKER_KEY = f"{_RUN}/{FETCH_FAILURES_INCOMPLETE_FILE}"
_FILE_KEY = f"{_RUN}/{FETCH_FAILURES_FILE}"


def _line(i: int, prefix: str | None = None) -> bytes:
    scope = None if prefix is None else {"prefix": prefix, "types": None}
    return (
        msgspec.json.encode(
            {"record_id": f"r{i}", "reason": "not_found", "scope": scope},
        )
        + b"\n"
    )


@pytest.fixture
def store(tmp_path):
    """Object-store double holding parts, the merged file and the marker."""
    objects: dict[str, bytes] = {}

    async def upload_file(key, local_path):
        objects[key] = local_path.read_bytes()

    async def download_file(key, local_path):
        local_path.write_bytes(objects[key])

    async def list_data_keys(prefix):
        return [k for k in objects if k.startswith(prefix)]

    async def delete(key):
        return objects.pop(key, None) is not None

    with (
        mock.patch("application_sdk.execution.build_output_path", return_value=_RUN),
        mock.patch(
            "application_sdk.execution._temporal.activity_utils.run_temp_dir",
            return_value=str(tmp_path),
        ),
        mock.patch.multiple(
            storage,
            upload_file=upload_file,
            download_file=download_file,
            list_data_keys=list_data_keys,
            delete=delete,
        ),
    ):
        yield objects


def _part(objects, name: str, lines) -> None:
    objects[f"{_RUN}/fetch-failures/parts/{name}"] = b"".join(lines)


async def _merge(failure_count: int, **counts: int):
    return await base.App.merge_fetch_failures(
        mock.MagicMock(), MergeFetchFailuresInput(failure_count=failure_count, **counts)
    )


@pytest.mark.parametrize(
    ("counts", "pending"),
    [
        ({}, {"pending": True}),
        ({"unpersisted_count": 2}, {"pending": True}),  # unscoped: no count
        ({"scoped_unpersisted_count": 2}, {"pending": True, "unpersisted": 2}),
    ],
)
async def test_marker_is_pending_while_the_merge_runs(
    collector, store, counts, pending
):
    with (
        mock.patch(
            "application_sdk.outputs.skipped.merge_run_log",
            side_effect=RuntimeError("store down"),
        ),
        pytest.raises(RuntimeError),
    ):
        await _merge(5, **counts)

    assert msgspec.json.decode(store[_MARKER_KEY]) == pending


async def test_unscoped_past_the_cap_keeps_every_scoped_line_and_no_marker(
    collector, store
):
    """R3.2: more than MAX_SKIPPED_RECORDS unscoped lines, one scoped line."""
    scoped = _line(0, "default/snowflake/1700000000/DB1")
    _part(store, "a.ndjson", [_line(i) for i in range(MAX_SKIPPED_RECORDS)])
    _part(store, "b.ndjson", [scoped, _line(1), _line(2)])

    # 2 unscoped lines past the cap, 4 more lost to an unscoped upload failure
    out = await _merge(MAX_SKIPPED_RECORDS + 7, unpersisted_count=4)

    merged = store[_FILE_KEY].splitlines(keepends=True)
    assert scoped in merged
    assert len(merged) == MAX_SKIPPED_RECORDS + 1
    assert out.truncated == 2
    assert collector.numeric_metric(FETCH_FAILURES_TRUNCATED_METRIC) == 2
    assert _MARKER_KEY not in store  # lost unscoped lines protect nothing


async def test_scoped_lines_are_deduplicated(collector, store):
    scoped = _line(0, "default/snowflake/1700000000/DB1")
    _part(store, "a.ndjson", [scoped, _line(1)])
    _part(store, "b.ndjson", [_line(9, "default/snowflake/1700000000/DB1")])

    await _merge(3)

    assert store[_FILE_KEY] == scoped + _line(1)
    assert not collector.numeric_metric(FETCH_FAILURES_TRUNCATED_METRIC)


async def test_merge_dedupe_ignores_the_order_of_types(collector, store):
    def scoped(types):
        return (
            msgspec.json.encode(
                {
                    "reason": "not_found",
                    "scope": {"prefix": "default/snowflake/1/DB1", "types": types},
                },
            )
            + b"\n"
        )

    _part(store, "a.ndjson", [scoped(["Table", "View"])])
    _part(store, "b.ndjson", [scoped(["View", "Table"])])

    out = await _merge(2)

    assert out.kept == 1


async def _record_persist_and_merge(tmp_path, scopes) -> None:
    """One activity records ``scopes`` (None = unscoped), then the run merges."""
    sink = FetchFailureSink()
    token = current_fetch_failures.set(sink)
    try:
        for i, scope in enumerate(scopes):
            record_fetch_failure(
                FetchFailureReason.SOURCE_UNAVAILABLE,
                entity_type="Database",
                record_id=f"db{i}",
                scope=scope,
            )
    finally:
        current_fetch_failures.reset(token)
    with (
        mock.patch(
            "application_sdk.execution._temporal.activity_utils.build_output_path",
            return_value=_RUN,
        ),
        mock.patch.object(
            fetch_failures,
            "_part_location",
            return_value=(tmp_path / "part.ndjson", "part.ndjson"),
        ),
    ):
        await persist_activity_fetch_failures(sink)

    app = mock.MagicMock()
    app.merge_fetch_failures = lambda inp: base.App.merge_fetch_failures(
        mock.MagicMock(), inp
    )
    await app_workflow._merge_fetch_failures(app)


async def test_repeated_scoped_calls_are_not_truncated(collector, store, tmp_path):
    db1 = FetchFailureScope(prefix="default/snowflake/1700000000/DB1")

    await _record_persist_and_merge(tmp_path, [db1] * 5)

    assert len(store[_FILE_KEY].splitlines()) == 1
    metrics = collector.to_dict()["metrics"]
    assert metrics[FETCH_FAILURES_METRIC] == 5
    assert metrics[FETCH_FAILURES_SCOPED_DUPLICATES_METRIC] == 4
    assert FETCH_FAILURES_TRUNCATED_METRIC not in metrics
    assert _MARKER_KEY not in store


async def test_scoped_line_past_the_bound_counts_only_as_scoped_truncated(
    collector, store, tmp_path
):
    with mock.patch.object(fetch_failures, "MAX_SCOPED_FETCH_FAILURES", 1):
        await _record_persist_and_merge(
            tmp_path,
            [
                FetchFailureScope(prefix="default/snowflake/1/DB1"),
                FetchFailureScope(prefix="default/snowflake/1/DB2"),
            ],
        )

    metrics = collector.to_dict()["metrics"]
    assert metrics[FETCH_FAILURES_SCOPED_TRUNCATED_METRIC] == 1
    assert FETCH_FAILURES_TRUNCATED_METRIC not in metrics
    assert msgspec.json.decode(store[_MARKER_KEY]) == {"truncated": 1, "unpersisted": 0}


async def test_scoped_bound_exceeded_in_the_merge_writes_the_marker(collector, store):
    with mock.patch(
        "application_sdk.outputs.fetch_failures.MAX_SCOPED_FETCH_FAILURES", 2
    ):
        _part(
            store,
            "a.ndjson",
            [_line(i, f"default/snowflake/1/DB{i}") for i in range(2)],
        )
        _part(store, "b.ndjson", [_line(2, "default/snowflake/1/DB2"), _line(3)])
        out = await _merge(4)

    assert out.kept == 3
    assert msgspec.json.decode(store[_MARKER_KEY]) == {"truncated": 1, "unpersisted": 0}
    assert collector.numeric_metric(FETCH_FAILURES_SCOPED_TRUNCATED_METRIC) == 1
    assert not collector.numeric_metric(FETCH_FAILURES_TRUNCATED_METRIC)


@pytest.mark.parametrize(
    ("counts", "marker"),
    [
        ({"scoped_truncated_count": 3}, {"truncated": 3, "unpersisted": 0}),
        ({"scoped_unpersisted_count": 2}, {"truncated": 0, "unpersisted": 2}),
    ],
)
async def test_scoped_losses_from_activities_leave_the_counts(
    collector, store, counts, marker
):
    _part(store, "a.ndjson", [_line(1)])

    await _merge(1, **counts)

    assert msgspec.json.decode(store[_MARKER_KEY]) == marker


async def test_complete_merge_deletes_the_marker(collector, store):
    _part(store, "a.ndjson", [_line(1), _line(2, "default/snowflake/1/DB1")])

    await _merge(2)
    await _merge(2)  # a retry is idempotent

    assert _MARKER_KEY not in store
    assert _FILE_KEY in store


async def test_failed_marker_delete_is_logged_not_raised(collector, store):
    _part(store, "a.ndjson", [_line(1)])

    with (
        mock.patch.object(
            storage, "delete", mock.AsyncMock(side_effect=RuntimeError("store down"))
        ),
        mock.patch("application_sdk.outputs.fetch_failures._logger") as logger,
    ):
        out = await _merge(1)

    assert out.kept == 1
    assert "incomplete marker" in logger.warning.call_args.args[0]
    assert msgspec.json.decode(store[_MARKER_KEY]) == {"pending": True}
