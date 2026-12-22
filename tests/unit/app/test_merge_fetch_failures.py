"""FND-5294: the run-end merge is scheduled only when the run recorded fetch failures."""

from __future__ import annotations

import asyncio
from unittest import mock

import msgspec
import pytest

import application_sdk.outputs.fetch_failures as fetch_failures
import application_sdk.outputs.skipped as skipped
import application_sdk.storage as storage
from application_sdk.app import base
from application_sdk.app.context import AppContext
from application_sdk.constants import _run_prefix
from application_sdk.contracts.base import Input, Output, PublishInputMixin
from application_sdk.contracts.fetch_failures import (
    MergeFetchFailuresInput,
    MergeFetchFailuresOutput,
)
from application_sdk.execution._temporal import app_workflow
from application_sdk.outputs import Metric, OutputCollector, current_outputs
from application_sdk.outputs.fetch_failures import (
    _FETCH_FAILURES_CARRY_MEMO,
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
    _FetchFailureCarry,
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


# ---------------------------------------------------------------------------
# continue_with: failures recorded before a hop reach the final run
# ---------------------------------------------------------------------------

_APP, _WF_ID = "hop-app", "wf-hop"


class _HopInput(Input):
    pass


class _HopOutput(Output):
    pass


class _HopApp(base.App):
    async def run(self, input: _HopInput) -> _HopOutput:
        return _HopOutput()


def _prefix(run_id: str) -> str:
    return _run_prefix(_APP, _WF_ID, run_id)


async def _chain_run(
    tmp_path,
    store,
    run_id,
    scopes,
    memo,
    *,
    last=False,
    upload_fails=False,
    split=False,
    activities=None,
):
    """One run of a ``continue_with`` chain, through the real seams.

    Restores the carry from *memo* (JSON round-tripped, as Temporal does),
    records and persists *scopes* (``None`` = an unscoped failure) under the
    run's prefix, then either hops through ``App.continue_with`` (returns the
    memo value it wrote) or, when *last*, merges and stamps (returns the
    stamped result). *split* records each scope in its own activity (part);
    *activities* lists each activity's scopes instead.
    """
    collector = OutputCollector()
    token = current_outputs.set(collector)
    try:
        with mock.patch(
            "application_sdk.app.base.workflow.memo_value", return_value=memo
        ):
            carry = app_workflow._restore_fetch_failures()
        for part, activity in enumerate(
            activities
            or ([[s] for s in scopes] if split else [scopes] if scopes else [])
        ):
            sink = FetchFailureSink()
            sink_token = current_fetch_failures.set(sink)
            try:
                for i, scope in enumerate(activity):
                    record_fetch_failure(
                        FetchFailureReason.SOURCE_UNAVAILABLE,
                        entity_type="Database",
                        record_id=f"{run_id}-{part}-db{i}",
                        scope=scope,
                    )
            finally:
                current_fetch_failures.reset(sink_token)
            with (
                mock.patch(
                    "application_sdk.execution._temporal.activity_utils.build_output_path",
                    return_value=_prefix(run_id),
                ),
                mock.patch.object(
                    fetch_failures,
                    "_part_location",
                    return_value=(
                        tmp_path / f"{run_id}-{part}.ndjson",
                        f"{part}.ndjson",
                    ),
                ),
                mock.patch.object(
                    storage,
                    "upload_file",
                    side_effect=RuntimeError("store down") if upload_fails else None,
                    wraps=storage.upload_file,
                ),
            ):
                await persist_activity_fetch_failures(sink)

        if last:
            app = mock.MagicMock()
            app.merge_fetch_failures = lambda inp: base.App.merge_fetch_failures(
                mock.MagicMock(), inp
            )
            with mock.patch(
                "application_sdk.execution.build_output_path",
                return_value=_prefix(run_id),
            ):
                await app_workflow._merge_fetch_failures(app, carry)
            out = _Out()
            app_workflow._stamp_fetch_failures(out, _APP, _WF_ID, run_id)
            return out, collector

        hop = _HopApp()
        hop._context = AppContext(
            app_name=_APP, app_version="0.0.1", run_id=run_id, correlation_id="c-1"
        )
        hop._fetch_failures_carried = carry
        with (
            mock.patch("application_sdk.app.base.workflow.continue_as_new") as cont,
            mock.patch("application_sdk.app.base._safe_log"),
        ):
            hop.continue_with(_HopInput())
        memo = cont.call_args.kwargs["memo"]
        assert memo["correlation_id"] == "c-1"
        carried = memo.get(_FETCH_FAILURES_CARRY_MEMO)
        return (
            None
            if carried is None
            else msgspec.json.decode(msgspec.json.encode(carried))
        )
    finally:
        current_outputs.reset(token)


_DB1 = FetchFailureScope(prefix="default/snowflake/1/DB1")
_DB2 = FetchFailureScope(prefix="default/snowflake/1/DB2", types=("View", "Table"))


def _merged(store, run_id: str) -> list[dict]:
    return [
        msgspec.json.decode(line)
        for line in store[f"{_prefix(run_id)}/{FETCH_FAILURES_FILE}"].splitlines()
    ]


async def test_failures_before_hops_reach_the_final_run(store, tmp_path):
    memo = await _chain_run(tmp_path, store, "run-1", [_DB1, None], None)
    memo = await _chain_run(tmp_path, store, "run-2", [], memo)  # nothing recorded
    assert memo["runs"] == ["run-1"]  # a run with no failures is not listed
    out, collector = await _chain_run(tmp_path, store, "run-3", [_DB2], memo, last=True)

    scopes = [line["scope"] for line in _merged(store, "run-3")]
    assert {"prefix": _DB1.prefix, "types": None} in scopes
    assert {"prefix": _DB2.prefix, "types": ["Table", "View"]} in scopes
    assert len(scopes) == 3  # two scoped, one unscoped
    assert out.fetch_failures_path == f"{_prefix('run-3')}/{FETCH_FAILURES_FILE}"
    assert out.fetch_failure_count == 3  # chain total, each failure once
    metrics = collector.to_dict()["metrics"]
    assert metrics["fetch-failures-source-unavailable"] == 3
    assert FETCH_FAILURES_TRUNCATED_METRIC not in metrics
    assert f"{_prefix('run-3')}/{FETCH_FAILURES_INCOMPLETE_FILE}" not in store


async def test_a_scope_repeated_across_hops_is_kept_once(store, tmp_path):
    memo = await _chain_run(tmp_path, store, "run-1", [_DB1], None)
    _, collector = await _chain_run(tmp_path, store, "run-2", [_DB1], memo, last=True)

    assert len(_merged(store, "run-2")) == 1
    metrics = collector.to_dict()["metrics"]
    assert metrics[FETCH_FAILURES_METRIC] == 2
    assert FETCH_FAILURES_TRUNCATED_METRIC not in metrics
    assert f"{_prefix('run-2')}/{FETCH_FAILURES_INCOMPLETE_FILE}" not in store


async def test_the_scoped_bound_spans_the_chain(store, tmp_path):
    with mock.patch.object(fetch_failures, "MAX_SCOPED_FETCH_FAILURES", 1):
        memo = await _chain_run(tmp_path, store, "run-1", [_DB1], None)
        _, collector = await _chain_run(
            tmp_path, store, "run-2", [_DB2], memo, last=True
        )

    marker = store[f"{_prefix('run-2')}/{FETCH_FAILURES_INCOMPLETE_FILE}"]
    assert msgspec.json.decode(marker) == {"truncated": 1, "unpersisted": 0}
    metrics = collector.to_dict()["metrics"]
    assert metrics[FETCH_FAILURES_SCOPED_TRUNCATED_METRIC] == 1
    assert FETCH_FAILURES_TRUNCATED_METRIC not in metrics


async def test_an_activity_truncation_marker_survives_a_hop(store, tmp_path):
    with mock.patch.object(fetch_failures, "MAX_SCOPED_FETCH_FAILURES", 1):
        memo = await _chain_run(tmp_path, store, "run-1", [_DB1, _DB2], None)
    _, collector = await _chain_run(tmp_path, store, "run-2", [], memo, last=True)

    marker = store[f"{_prefix('run-2')}/{FETCH_FAILURES_INCOMPLETE_FILE}"]
    assert msgspec.json.decode(marker) == {"truncated": 1, "unpersisted": 0}
    assert collector.numeric_metric(FETCH_FAILURES_SCOPED_TRUNCATED_METRIC) == 1


async def test_a_chain_without_failures_carries_nothing(store, tmp_path):
    memo = await _chain_run(tmp_path, store, "run-1", [], None)
    assert memo is None  # memo is exactly {"correlation_id": ...}
    out, collector = await _chain_run(tmp_path, store, "run-2", [], memo, last=True)

    assert out.fetch_failure_count == 0
    assert not collector.to_dict().get("metrics")
    assert not store


@pytest.mark.parametrize(
    "bad_memo", [{"runs": "run-1", "metrics": {}}, ["run-1"], {"runs": []}]
)
async def test_an_unreadable_carry_keeps_everything(store, tmp_path, bad_memo):
    with mock.patch.object(app_workflow, "_safe_log") as safe_log:
        out, _ = await _chain_run(tmp_path, store, "run-2", [], bad_memo, last=True)

    assert safe_log.call_args.args[0] == "error"
    assert out.fetch_failure_count > 0
    marker = store[f"{_prefix('run-2')}/{FETCH_FAILURES_INCOMPLETE_FILE}"]
    assert msgspec.json.decode(marker)["unpersisted"] >= 1


@pytest.mark.parametrize(
    "earlier", [["run-1"], ["../other-wf/run-1"], ["a/b"], [".."], [""]]
)
async def test_an_earlier_run_without_parts_keeps_everything(store, tmp_path, earlier):
    """Parts deleted (prefix cleanup) or a run ID that is not one safe segment."""
    memo = {"runs": earlier, "metrics": {FETCH_FAILURES_METRIC: 1}, "lines": [1]}
    _, collector = await _chain_run(tmp_path, store, "run-2", [_DB1], memo, last=True)

    marker = msgspec.json.decode(
        store[f"{_prefix('run-2')}/{FETCH_FAILURES_INCOMPLETE_FILE}"]
    )
    assert marker == {"truncated": 0, "unpersisted": 1, "missing_runs": 1}
    metrics = collector.to_dict()["metrics"]
    assert FETCH_FAILURES_TRUNCATED_METRIC not in metrics  # not a cap loss
    assert metrics[FETCH_FAILURES_UNPERSISTED_METRIC] == 1


async def test_a_hop_whose_upload_failed_counts_each_failure_once(store, tmp_path):
    memo = await _chain_run(
        tmp_path, store, "run-1", [_DB1, None], None, upload_fails=True
    )
    out, collector = await _chain_run(tmp_path, store, "run-2", [], memo, last=True)

    assert out.fetch_failure_count == 2
    metrics = collector.to_dict()["metrics"]
    assert metrics[FETCH_FAILURES_UNPERSISTED_METRIC] == 2  # not 3
    assert FETCH_FAILURES_TRUNCATED_METRIC not in metrics
    marker = msgspec.json.decode(
        store[f"{_prefix('run-2')}/{FETCH_FAILURES_INCOMPLETE_FILE}"]
    )
    # run-1 uploaded no lines, so none are missing from the merge.
    assert marker == {"truncated": 0, "unpersisted": 1}


def test_carry_drops_metric_names_it_does_not_own():
    carry = _FetchFailureCarry.from_memo(
        {
            "runs": ["run-1"],
            "metrics": {FETCH_FAILURES_METRIC: 2, "rows": 9},
            "lines": [1],
        }
    )
    assert carry == _FetchFailureCarry(("run-1",), {FETCH_FAILURES_METRIC: 2}, (1,))


def _run1_part(name: str) -> str:
    return f"{_prefix('run-1')}/fetch-failures/parts/{name}"


async def test_an_earlier_run_that_lost_one_of_its_parts_keeps_everything(
    store, tmp_path
):
    """F-628742: one scoped part gone, another left; not a cap loss."""
    memo = await _chain_run(tmp_path, store, "run-1", [_DB1, _DB2], None, split=True)
    assert memo["lines"] == [2]
    del store[_run1_part("1.ndjson")]
    _, collector = await _chain_run(tmp_path, store, "run-2", [], memo, last=True)

    marker = msgspec.json.decode(
        store[f"{_prefix('run-2')}/{FETCH_FAILURES_INCOMPLETE_FILE}"]
    )
    assert marker == {"truncated": 0, "unpersisted": 1, "missing_runs": 1}
    metrics = collector.to_dict()["metrics"]
    assert metrics[FETCH_FAILURES_UNPERSISTED_METRIC] == 1
    assert FETCH_FAILURES_TRUNCATED_METRIC not in metrics


async def test_lost_earlier_parts_and_a_cap_loss_are_counted_apart(store, tmp_path):
    """F-c32ced: run-1's scoped line lost with its part is unpersisted.

    The unscoped line lost with it is not checked (it protects nothing), so it
    is truncated with the final run's cap loss, as in a single run.
    """
    memo = await _chain_run(tmp_path, store, "run-1", [_DB1, None], None)
    del store[_run1_part("0.ndjson")]
    with (
        mock.patch.object(fetch_failures, "MAX_SKIPPED_RECORDS", 1),
        mock.patch.object(skipped, "MAX_SKIPPED_RECORDS", 1),
    ):
        _, collector = await _chain_run(
            tmp_path, store, "run-2", [None, None], memo, last=True
        )

    metrics = collector.to_dict()["metrics"]
    assert metrics[FETCH_FAILURES_UNPERSISTED_METRIC] == 1
    assert metrics[FETCH_FAILURES_TRUNCATED_METRIC] == 2
    assert f"{_prefix('run-2')}/{FETCH_FAILURES_INCOMPLETE_FILE}" in store


async def test_a_carry_without_lines_is_unreadable(store, tmp_path):
    """No released SDK writes a carry without "lines": it is unreadable."""
    memo = await _chain_run(tmp_path, store, "run-1", [_DB1], None)
    del memo["lines"]
    with mock.patch.object(app_workflow, "_safe_log") as safe_log:
        _, collector = await _chain_run(tmp_path, store, "run-2", [], memo, last=True)

    assert safe_log.call_args.args[0] == "error"
    marker = msgspec.json.decode(
        store[f"{_prefix('run-2')}/{FETCH_FAILURES_INCOMPLETE_FILE}"]
    )
    assert marker == {"truncated": 0, "unpersisted": 1}
    assert collector.numeric_metric(FETCH_FAILURES_SCOPED_UNPERSISTED_METRIC) == 1


async def test_unscoped_cap_loss_before_a_hop_is_truncated_not_a_marker(
    store, tmp_path
):
    """Past MAX_SKIPPED_RECORDS unscoped in an earlier run: as in a single run."""
    with mock.patch.object(fetch_failures, "_logger"):
        memo = await _chain_run(
            tmp_path, store, "run-1", [_DB1] + [None] * (MAX_SKIPPED_RECORDS + 1), None
        )
    assert memo["lines"] == [1]  # scoped lines only
    _, collector = await _chain_run(tmp_path, store, "run-2", [], memo, last=True)

    assert len(_merged(store, "run-2")) == MAX_SKIPPED_RECORDS + 1
    assert f"{_prefix('run-2')}/{FETCH_FAILURES_INCOMPLETE_FILE}" not in store
    metrics = collector.to_dict()["metrics"]
    assert metrics[FETCH_FAILURES_TRUNCATED_METRIC] == 1
    assert FETCH_FAILURES_UNPERSISTED_METRIC not in metrics


async def test_a_lost_scoped_part_beside_a_cap_loss_keeps_the_marker(store, tmp_path):
    """Each loss is classified once: the scoped part unpersisted, the cap truncated."""
    with mock.patch.object(fetch_failures, "_logger"):
        memo = await _chain_run(
            tmp_path,
            store,
            "run-1",
            [],
            None,
            activities=[[_DB1], [_DB2] + [None] * (MAX_SKIPPED_RECORDS + 1)],
        )
    assert memo["lines"] == [2]
    del store[_run1_part("0.ndjson")]
    _, collector = await _chain_run(tmp_path, store, "run-2", [], memo, last=True)

    marker = msgspec.json.decode(
        store[f"{_prefix('run-2')}/{FETCH_FAILURES_INCOMPLETE_FILE}"]
    )
    assert marker == {"truncated": 0, "unpersisted": 1, "missing_runs": 1}
    metrics = collector.to_dict()["metrics"]
    assert metrics[FETCH_FAILURES_UNPERSISTED_METRIC] == 1
    assert metrics[FETCH_FAILURES_SCOPED_UNPERSISTED_METRIC] == 1  # = marker's
    assert metrics[FETCH_FAILURES_TRUNCATED_METRIC] == 1


async def test_lines_not_matching_the_runs_fail_the_merge_and_keep_the_marker(
    store,
):
    with mock.patch(
        "application_sdk.execution.build_output_path", return_value=_prefix("run-2")
    ):
        with pytest.raises(ValueError, match="zip"):
            await base.App.merge_fetch_failures(
                mock.MagicMock(),
                MergeFetchFailuresInput(
                    failure_count=1, earlier_run_ids=["run-1"], earlier_run_lines=[]
                ),
            )

    marker = store[f"{_prefix('run-2')}/{FETCH_FAILURES_INCOMPLETE_FILE}"]
    assert msgspec.json.decode(marker) == {"pending": True}


async def test_a_scope_repeated_across_activities_before_a_hop_is_no_loss(
    store, tmp_path
):
    """Each activity uploads its own copy; the merge reads both, writes one."""
    memo = await _chain_run(tmp_path, store, "run-1", [_DB1, _DB1], None, split=True)
    assert memo["lines"] == [2]
    _, collector = await _chain_run(tmp_path, store, "run-2", [], memo, last=True)

    assert len(_merged(store, "run-2")) == 1
    assert f"{_prefix('run-2')}/{FETCH_FAILURES_INCOMPLETE_FILE}" not in store
    assert FETCH_FAILURES_UNPERSISTED_METRIC not in collector.to_dict()["metrics"]


async def test_earlier_prefixes_are_listed_concurrently_and_merged_in_order(
    store, tmp_path
):
    """F-4a26d5 / F-b933b0: bounded concurrent listings, chain order kept."""
    runs = [f"run-{i}" for i in range(40)]
    for i, run in enumerate(runs):
        store[f"{_prefix(run)}/fetch-failures/parts/0.ndjson"] = _line(
            i, f"default/snowflake/1/DB{i}"
        )
    in_flight = peak = calls = 0
    list_data_keys = storage.list_data_keys

    async def slow_list(prefix):
        nonlocal in_flight, peak, calls
        calls += 1
        in_flight += 1
        peak = max(peak, in_flight)
        await asyncio.sleep(0.001 * (calls % 3))  # finish out of order
        in_flight -= 1
        return await list_data_keys(prefix)

    with (
        mock.patch(
            "application_sdk.execution.build_output_path",
            return_value=_prefix("run-40"),
        ),
        mock.patch.object(storage, "list_data_keys", slow_list),
    ):
        await base.App.merge_fetch_failures(
            mock.MagicMock(),
            MergeFetchFailuresInput(
                failure_count=40, earlier_run_ids=runs, earlier_run_lines=[1] * 40
            ),
        )

    assert 1 < peak <= skipped._LIST_CONCURRENCY
    assert [line["record_id"] for line in _merged(store, "run-40")] == [
        f"r{i}" for i in range(40)
    ]
    assert f"{_prefix('run-40')}/{FETCH_FAILURES_INCOMPLETE_FILE}" not in store


async def test_a_two_value_appender_from_3_65_still_merges(store, tmp_path):
    """F-d3611e: an ``append`` hook returning (in_cap, outside) keeps working."""
    store[f"{_prefix('run-1')}/fetch-failures/parts/0.ndjson"] = _line(
        0, "default/snowflake/1/DB0"
    )
    seen = []

    def two_value(part, merged, room):
        seen.append(part.name)
        merged.write_bytes(merged.read_bytes() + part.read_bytes())
        return 1, 0

    with mock.patch("application_sdk.outputs.skipped.get_outputs"):
        result = await skipped.merge_run_log(
            _prefix("run-1"),
            str(tmp_path),
            fetch_failures.FETCH_FAILURES_LAYOUT,
            append=two_value,
        )

    assert seen == ["part-0.ndjson"]
    assert result.kept == 1
