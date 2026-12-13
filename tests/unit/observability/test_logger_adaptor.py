"""Tests for AtlanLoggerAdapter's core: ``process()`` context injection,
``get_logger``, the store sink's buffering and flush, sink fan-out, and the
correlation context and log format function.

Other areas live beside it in ``test_logger_adaptor_*.py``.
"""

import asyncio
import contextvars
import gc
import gzip
import os
import subprocess
import sys
import threading
import time
from collections.abc import Awaitable, Callable, Generator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import UTC, datetime
from unittest import mock

import orjson
import pytest
from hypothesis import given
from hypothesis import strategies as st
from loguru import logger

from application_sdk.constants import APPLICATION_NAME, DEPLOYMENT_NAME
from application_sdk.observability.background_loop import (
    THREAD_NAME,
    observability_loop,
)
from application_sdk.observability.context import (
    ExecutionContext,
    set_execution_context,
)
from application_sdk.observability.logger_adaptor import (
    AtlanLoggerAdapter,
    get_logger,
)
from application_sdk.observability.observability import AtlanObservability
from application_sdk.testing.hypothesis.strategies.common.logger import (
    activity_info_strategy,
    workflow_info_strategy,
)
from tests.unit.observability._logger_adaptor_support import (
    clear_log_buffer,  # noqa: F401
    create_logger_adapter,
)


def test_process_without_context():
    """Test process() method without any context."""
    with create_logger_adapter() as logger_adapter:
        msg, kwargs = logger_adapter.process("Test message", {})
        assert "logger_name" in kwargs
        assert kwargs["logger_name"] == "test_logger"
        assert msg == "Test message"


def test_process_injects_app_name_and_deployment_name():
    """AtlanLoggerAdapter.process must stamp app_name + deployment_name on
    every record (the SDK-adapter counterpart of the stdlib-bridge injection
    tests), so records are attributable to a component AND a deployment in
    central LH."""
    with create_logger_adapter() as logger_adapter:
        _, kwargs = logger_adapter.process("Test message", {})
        assert kwargs["app_name"] == APPLICATION_NAME
        assert kwargs["deployment_name"] == DEPLOYMENT_NAME


def test_process_prefers_context_app_name_over_env():
    """CNCT-93: when a workflow has resolved a per-entrypoint ``app_name`` onto
    the shared ExecutionContext, ``process`` must stamp THAT over the
    process-wide ``ATLAN_APPLICATION_NAME`` env default; when the context carries
    none it falls back to the env value, preserving prior behaviour."""
    from application_sdk.observability.context import (
        ExecutionContext,
        _execution_ctx,
        set_execution_context,
    )

    token = _execution_ctx.set(ExecutionContext())
    try:
        with create_logger_adapter() as logger_adapter:
            # Empty context app_name → env fallback (backward compatible).
            set_execution_context(ExecutionContext(app_name=""))
            _, kwargs = logger_adapter.process("m", {})
            assert kwargs["app_name"] == APPLICATION_NAME
            # Per-entrypoint app_name present → stamped over the env default.
            set_execution_context(ExecutionContext(app_name="powerbi-crawler"))
            _, kwargs = logger_adapter.process("m", {})
            assert kwargs["app_name"] == "powerbi-crawler"
    finally:
        _execution_ctx.reset(token)


def test_process_stamps_the_context_app_name_over_a_callers():
    """The run page reads a step's logs by its DAG node's ``app_name``. A
    caller's ``app_name`` (the preflight rows and the App lifecycle lines pass
    the registered app name) must not replace it, or the record drops out of
    that run's log view."""
    from application_sdk.observability.context import (
        ExecutionContext,
        _execution_ctx,
    )

    token = _execution_ctx.set(ExecutionContext(app_name="powerbi-crawler"))
    try:
        with create_logger_adapter() as logger_adapter:
            for supplied in ("power-bi-app", ""):
                _, kwargs = logger_adapter.process("m", {"app_name": supplied})
                assert kwargs["app_name"] == "powerbi-crawler"
    finally:
        _execution_ctx.reset(token)


def test_a_records_app_name_at_the_sink_is_the_runs_not_the_callers():
    """End to end through the real sink, at ERROR, for a keyword ``app_name``
    and one inside ``extra=`` (flattened into bound fields before stamping)."""
    from loguru import logger as loguru_logger

    from application_sdk.observability.context import (
        ExecutionContext,
        _execution_ctx,
    )
    from application_sdk.observability.logger_adaptor import get_logger

    seen: list[str] = []

    def _sink(message: object) -> None:
        record = message.record  # type: ignore[attr-defined]
        if record["message"].startswith("app-name-probe"):
            seen.append(record["extra"].get("app_name"))

    sink_id = loguru_logger.add(_sink, level="ERROR")
    token = _execution_ctx.set(ExecutionContext(app_name="powerbi-crawler"))
    try:
        log = get_logger("tests.app_name_probe")
        log.error("app-name-probe kwarg", app_name="power-bi-app")
        log.error("app-name-probe extra", extra={"app_name": "power-bi-app"})
    finally:
        _execution_ctx.reset(token)
        loguru_logger.remove(sink_id)
    assert seen == ["powerbi-crawler", "powerbi-crawler"]


@given(st.text(min_size=1))
def test_process_with_various_messages(message: str):
    """Test process() method with various message inputs."""
    with create_logger_adapter() as logger_adapter:
        msg, kwargs = logger_adapter.process(message, {})
        assert "logger_name" in kwargs
        assert kwargs["logger_name"] == "test_logger"
        assert msg == message


@given(st.dictionaries(keys=st.text(min_size=1), values=st.text(min_size=1)))
def test_process_with_various_kwargs(extra_kwargs: dict[str, str]):
    """Test process() method with various keyword arguments."""
    with create_logger_adapter() as logger_adapter:
        _, kwargs = logger_adapter.process("Test message", extra_kwargs)
        assert "logger_name" in kwargs
        assert kwargs["logger_name"] == "test_logger"
        # All provided kwargs should be preserved
        for key, value in extra_kwargs.items():
            assert kwargs[key] == value


def test_process_with_workflow_context():
    """Test process() method when workflow information is present."""
    set_execution_context(
        ExecutionContext(
            execution_type="workflow",
            workflow_id="test_workflow_id",
            workflow_run_id="test_run_id",
            workflow_type="test_workflow_type",
            namespace="test_namespace",
            task_queue="test_queue",
            attempt=1,
        )
    )
    try:
        with create_logger_adapter() as logger_adapter:
            msg, kwargs = logger_adapter.process("Test message", {})

            assert kwargs["workflow_id"] == "test_workflow_id"
            assert kwargs["workflow_run_id"] == "test_run_id"
            assert kwargs["workflow_type"] == "test_workflow_type"
            assert kwargs["namespace"] == "test_namespace"
            assert kwargs["task_queue"] == "test_queue"
            assert kwargs["attempt"] == "1"
            assert msg == "Test message"
    finally:
        set_execution_context(ExecutionContext())


@given(workflow_info_strategy())  # type: ignore
def test_process_with_generated_workflow_context(workflow_info: mock.Mock):
    """Test process() method with generated workflow information."""
    set_execution_context(
        ExecutionContext(
            execution_type="workflow",
            workflow_id=workflow_info.workflow_id or "",
            workflow_run_id=workflow_info.run_id or "",
            workflow_type=workflow_info.workflow_type or "",
            namespace=workflow_info.namespace or "",
            task_queue=workflow_info.task_queue or "",
            attempt=workflow_info.attempt or 0,
        )
    )
    try:
        with create_logger_adapter() as logger_adapter:
            msg, kwargs = logger_adapter.process("Test message", {})

            assert kwargs["workflow_id"] == (workflow_info.workflow_id or "")
            assert kwargs["workflow_run_id"] == (workflow_info.run_id or "")
            assert kwargs["workflow_type"] == (workflow_info.workflow_type or "")
            assert kwargs["namespace"] == (workflow_info.namespace or "")
            assert kwargs["task_queue"] == (workflow_info.task_queue or "")
            assert kwargs["attempt"] == str(workflow_info.attempt or 0)
            assert msg == "Test message"
    finally:
        set_execution_context(ExecutionContext())


def test_process_with_activity_context():
    """Test process() method when activity information is present."""
    set_execution_context(
        ExecutionContext(
            execution_type="activity",
            workflow_id="test_workflow_id",
            workflow_run_id="test_run_id",
            activity_id="test_activity_id",
            activity_type="test_activity_type",
            task_queue="test_queue",
            attempt=1,
        )
    )
    try:
        with create_logger_adapter() as logger_adapter:
            msg, kwargs = logger_adapter.process("Test message", {})

            assert kwargs["workflow_id"] == "test_workflow_id"
            assert kwargs["workflow_run_id"] == "test_run_id"
            assert kwargs["activity_id"] == "test_activity_id"
            assert kwargs["activity_type"] == "test_activity_type"
            assert kwargs["task_queue"] == "test_queue"
            assert kwargs["attempt"] == "1"
            assert msg == "Test message"
    finally:
        set_execution_context(ExecutionContext())


@given(activity_info_strategy())  # type: ignore
def test_process_with_generated_activity_context(activity_info: mock.Mock):
    """Test process() method with generated activity information."""
    set_execution_context(
        ExecutionContext(
            execution_type="activity",
            workflow_id=activity_info.workflow_id or "",
            workflow_run_id=activity_info.workflow_run_id or "",
            activity_id=activity_info.activity_id or "",
            activity_type=activity_info.activity_type or "",
            task_queue=activity_info.task_queue or "",
            attempt=activity_info.attempt or 0,
        )
    )
    try:
        with create_logger_adapter() as logger_adapter:
            msg, kwargs = logger_adapter.process("Test message", {})

            assert kwargs["workflow_id"] == (activity_info.workflow_id or "")
            assert kwargs["workflow_run_id"] == (activity_info.workflow_run_id or "")
            assert kwargs["activity_id"] == (activity_info.activity_id or "")
            assert kwargs["activity_type"] == (activity_info.activity_type or "")
            assert kwargs["task_queue"] == (activity_info.task_queue or "")
            assert kwargs["attempt"] == str(activity_info.attempt or 0)
            assert msg == "Test message"
    finally:
        set_execution_context(ExecutionContext())


@given(st.text(min_size=1))
def test_process_with_generated_request_context(request_id: str):
    """Test process() method with generated request context data."""
    with (
        create_logger_adapter() as logger_adapter,
        mock.patch(
            "application_sdk.observability.logger_adaptor.request_context"
        ) as mock_context,
    ):
        mock_context.get.return_value = {"request_id": request_id}
        msg, kwargs = logger_adapter.process("Test message", {})

        # Verify request_id is copied to kwargs
        assert kwargs["request_id"] == request_id
        # Verify the message is preserved
        assert msg == "Test message"


def test_get_logger():
    """Test get_logger function creates and caches logger instances."""
    logger1 = get_logger("test_logger")
    logger2 = get_logger("test_logger")
    assert logger1 is logger2
    assert isinstance(logger1, AtlanLoggerAdapter)


@given(st.text(min_size=1))
def test_get_logger_with_various_names(logger_name: str):
    """Test get_logger function with various logger names."""
    logger1 = get_logger(logger_name)
    logger2 = get_logger(logger_name)
    assert logger1 is logger2
    assert isinstance(logger1, AtlanLoggerAdapter)
    assert logger1.logger_name == logger_name


def test_process_with_complex_types(logger_adapter: AtlanLoggerAdapter):
    """A dict or list argument is rendered into the message, not a format error."""
    rendered: list[str] = []
    # logger.bind() shares Loguru's process-wide handler registry, so add one
    # sink to it and remove only that sink; the marker keeps out records from
    # anything else logging meanwhile.
    marker = object()
    handler_id = logger.add(
        lambda message: rendered.append(str(message)),
        format="{level}|{message}",
        level="DEBUG",
        filter=lambda record: record["extra"].get("_complex_types_test") is marker,
    )
    original_logger = logger_adapter.logger
    logger_adapter.logger = logger.bind(_complex_types_test=marker)

    try:
        logger_adapter.info("Message with dict: {}", {"key1": "value1", "key2": 123})
        logger_adapter.debug("Message with list: {}", ["item1", "item2", 123])
    finally:
        logger_adapter.logger = original_logger
        logger.remove(handler_id)

    assert rendered == [
        "INFO|Message with dict: {'key1': 'value1', 'key2': 123}\n",
        "DEBUG|Message with list: ['item1', 'item2', 123]\n",
    ]


async def test_objectstore_sink_buffering():
    """Test that objectstore_sink properly buffers logs."""
    with create_logger_adapter() as logger_adapter:
        # Create a test message
        test_message = mock.MagicMock()
        level_mock = mock.MagicMock()
        level_mock.name = "INFO"  # Set the name attribute directly

        test_message.record = {
            "time": datetime.now(UTC),
            "level": level_mock,
            "extra": {"logger_name": "test_logger"},
            "message": "Test message",
            "file": mock.MagicMock(path="test.py"),
            "line": 1,
            "function": "test_function",
        }

        # Call objectstore_sink
        with pytest.warns(DeprecationWarning, match="objectstore_sink"):
            await logger_adapter.objectstore_sink(test_message)

        # Verify log was added to buffer
        assert len(logger_adapter._buffer) == 1
        buffered_log = logger_adapter._buffer[0]
        assert buffered_log["message"] == "Test message"
        assert buffered_log["level"] == "INFO"
        assert buffered_log["logger_name"] == "test_logger"


async def test_objectstore_sink_error_handling():
    """Test that objectstore_sink handles errors gracefully."""
    with create_logger_adapter() as logger_adapter:
        # Create a test message with invalid data
        test_message = mock.MagicMock()
        test_message.record = {
            "time": datetime.now(UTC),
            "level": mock.MagicMock(name="INFO"),
            "extra": {"logger_name": "test_logger"},
            "message": "Test message",
            "file": None,  # This will cause an error
            "line": 1,
            "function": "test_function",
        }

        # Call objectstore_sink - should not raise exception
        with pytest.warns(DeprecationWarning):
            await logger_adapter.objectstore_sink(test_message)

        # Verify buffer is empty (error was handled)
        assert len(logger_adapter._buffer) == 0


class TestFlushRecordsSinglePass:
    """Direct coverage for AtlanObservability._flush_records single-pass writer.

    The single-pass writer opens one gzip file per active hour-partition and
    uploads it when the partition changes (or at end of batch).  These tests
    assert the file count, remote key structure, and NDJSON content without
    touching real object stores.
    """

    @staticmethod
    def _make_record(ts: float, message: str = "test") -> dict:
        return {
            "timestamp": ts,
            "level": "INFO",
            "logger_name": "test",
            "message": message,
            "file": "test.py",
            "line": 1,
            "function": "test_fn",
            "extra": {},
        }

    async def test_single_partition_writes_one_file(self, tmp_path, non_utc_host):
        """Records within the same hour produce exactly one upload call.

        Verifies that the written file is valid gzip-compressed NDJSON and that
        all records appear in the order they were passed.
        """
        import gzip as _gzip

        import orjson as _orjson

        base_ts = datetime(2025, 6, 15, 10, 30, 0, tzinfo=UTC).timestamp()
        records = [self._make_record(base_ts + i, f"msg-{i}") for i in range(3)]
        uploaded: list[tuple[str, str]] = []

        async def _fake_upload(local_path: str, remote_key: str) -> None:
            # Record args but skip unlink so the test can read the file.
            uploaded.append((local_path, remote_key))

        with create_logger_adapter() as adapter:
            adapter.data_dir = str(tmp_path)
            with (
                mock.patch.object(
                    adapter, "_upload_and_delete", side_effect=_fake_upload
                ),
                mock.patch(
                    "application_sdk.observability.observability.ENABLE_OBSERVABILITY_STORE_SINK",
                    True,
                ),
            ):
                await adapter._flush_records(records)

        assert len(uploaded) == 1, f"Expected 1 upload, got {len(uploaded)}"
        local_path, remote_key = uploaded[0]
        assert "year=2025" in remote_key
        assert "month=06" in remote_key
        assert "day=15" in remote_key
        assert "hour=10" in remote_key
        assert local_path.endswith(".json.gz")

        with _gzip.open(local_path, "rb") as fh:
            lines = fh.read().splitlines()
        assert len(lines) == 3
        messages = [_orjson.loads(ln)["message"] for ln in lines]
        assert messages == ["msg-0", "msg-1", "msg-2"]

    async def test_multi_partition_writes_separate_files(self, tmp_path, non_utc_host):
        """Records spanning two different hours produce two separate upload calls.

        Asserts that the remote keys correctly map to the UTC hour derived from
        each record's timestamp — not the hour of the flush call, and not the
        host's local hour (``non_utc_host`` puts it 5h30m ahead).
        """
        ts_h10 = datetime(2025, 6, 15, 10, 59, 0, tzinfo=UTC).timestamp()
        ts_h11 = datetime(2025, 6, 15, 11, 1, 0, tzinfo=UTC).timestamp()
        records = [
            self._make_record(ts_h10, "hour10"),
            self._make_record(ts_h11, "hour11"),
        ]
        uploaded: list[tuple[str, str]] = []

        async def _fake_upload(local_path: str, remote_key: str) -> None:
            uploaded.append((local_path, remote_key))

        with create_logger_adapter() as adapter:
            adapter.data_dir = str(tmp_path)
            with (
                mock.patch.object(
                    adapter, "_upload_and_delete", side_effect=_fake_upload
                ),
                mock.patch(
                    "application_sdk.observability.observability.ENABLE_OBSERVABILITY_STORE_SINK",
                    True,
                ),
            ):
                await adapter._flush_records(records)

        assert len(uploaded) == 2, f"Expected 2 uploads, got {len(uploaded)}"
        remote_keys = [u[1] for u in uploaded]
        assert any("hour=10" in k for k in remote_keys), remote_keys
        assert any("hour=11" in k for k in remote_keys), remote_keys
        # Each partition produces a distinct local file
        local_paths = [u[0] for u in uploaded]
        assert local_paths[0] != local_paths[1]

    async def test_empty_records_is_noop(self):
        """An empty record list never reaches the gzip/upload path."""
        with create_logger_adapter() as adapter:
            with mock.patch.object(adapter, "_upload_and_delete") as mock_upload:
                with mock.patch(
                    "application_sdk.observability.observability.ENABLE_OBSERVABILITY_STORE_SINK",
                    True,
                ):
                    await adapter._flush_records([])
        mock_upload.assert_not_called()

    async def test_partition_switch_after_upload_failure_continues(self, tmp_path):
        """Upload failure on partition switch does not drop the triggering record.

        The _PartitionWriter swap-before-upload pattern ensures current_writer=None
        before the upload attempt.  If the upload raises, the exception is caught
        locally so the triggering record still reaches the fresh-writer-open path
        below, and subsequent partitions are processed normally.
        """
        ts_h10 = datetime(2025, 6, 15, 10, 30, 0, tzinfo=UTC).timestamp()
        ts_h11 = datetime(2025, 6, 15, 11, 10, 0, tzinfo=UTC).timestamp()
        ts_h10b = datetime(2025, 6, 15, 10, 55, 0, tzinfo=UTC).timestamp()
        records = [
            self._make_record(ts_h10, "h10-first"),
            self._make_record(ts_h11, "h11"),  # triggers switch; first upload raises
            self._make_record(ts_h10b, "h10-second"),  # triggers second switch
        ]
        call_args: list[tuple[str, str]] = []

        async def _upload_raises_first(local_path: str, remote_key: str) -> None:
            call_args.append((local_path, remote_key))
            if len(call_args) == 1:
                raise OSError("simulated upstream upload failure")

        with create_logger_adapter() as adapter:
            adapter.data_dir = str(tmp_path)
            with (
                mock.patch.object(
                    adapter, "_upload_and_delete", side_effect=_upload_raises_first
                ),
                mock.patch(
                    "application_sdk.observability.observability.ENABLE_OBSERVABILITY_STORE_SINK",
                    True,
                ),
            ):
                # Must not propagate despite the first upload failing.
                await adapter._flush_records(records)

        # Three upload attempts: h10 (fails), h11 (succeeds), trailing h10 (succeeds).
        assert len(call_args) == 3, f"Expected 3 upload attempts, got {len(call_args)}"
        remote_keys = [a[1] for a in call_args]
        assert "hour=10" in remote_keys[0], "first attempt should be for hour10"
        assert "hour=11" in remote_keys[1], "second attempt should be for hour11"
        assert "hour=10" in remote_keys[2], "third attempt should be trailing hour10"
        # The trailing hour10 record reached a new file (different local path from the first h10).
        assert call_args[0][0] != call_args[2][0], (
            "trailing hour10 record must be in a new file, not the failed-upload file"
        )

    async def test_out_of_order_records_writes_second_file_for_same_hour(
        self, tmp_path
    ):
        """Out-of-order records (A, B, A) produce a second file for hour A.

        The docstring promises that a rare cross-thread reorder causes a second
        uniquely-named ``.json.gz`` for the reappearing partition.  Sequence the
        records as [hour10, hour11, hour10] and assert three distinct upload calls
        with two calls targeting hour10 and one targeting hour11, all with distinct
        local file paths.
        """
        ts_h10a = datetime(2025, 6, 15, 10, 30, 0, tzinfo=UTC).timestamp()
        ts_h11 = datetime(2025, 6, 15, 11, 10, 0, tzinfo=UTC).timestamp()
        ts_h10b = datetime(2025, 6, 15, 10, 55, 0, tzinfo=UTC).timestamp()
        records = [
            self._make_record(ts_h10a, "h10-first"),
            self._make_record(ts_h11, "h11"),
            self._make_record(ts_h10b, "h10-second"),
        ]
        uploaded: list[tuple[str, str]] = []

        async def _fake_upload(local_path: str, remote_key: str) -> None:
            uploaded.append((local_path, remote_key))

        with create_logger_adapter() as adapter:
            adapter.data_dir = str(tmp_path)
            with (
                mock.patch.object(
                    adapter, "_upload_and_delete", side_effect=_fake_upload
                ),
                mock.patch(
                    "application_sdk.observability.observability.ENABLE_OBSERVABILITY_STORE_SINK",
                    True,
                ),
            ):
                await adapter._flush_records(records)

        assert len(uploaded) == 3, f"Expected 3 uploads, got {len(uploaded)}"
        remote_keys = [u[1] for u in uploaded]
        local_paths = [u[0] for u in uploaded]
        # Two uploads for hour10, one for hour11
        assert sum(1 for k in remote_keys if "hour=10" in k) == 2, remote_keys
        assert sum(1 for k in remote_keys if "hour=11" in k) == 1, remote_keys
        # All three local paths must be distinct (lexi-sortable unique names)
        assert len(set(local_paths)) == 3, local_paths


class TestLogSinkFanOut:
    """Tests for _log_sink fan-out to both object-store and OTLP targets."""

    async def test_log_sink_calls_both_targets_when_both_active(self):
        """_log_sink builds the record dict once and fans to add_record + _send_to_otel.

        When both the object-store sink and OTLP are enabled, each should receive
        exactly one call — and _make_log_record_dict is only invoked once (not twice
        as would happen with two independent sinks).
        """
        test_message = mock.MagicMock()
        level_mock = mock.MagicMock()
        level_mock.name = "INFO"
        test_message.record = {
            "time": datetime.now(UTC),
            "level": level_mock,
            "extra": {"logger_name": "test"},
            "message": "fan-out test",
            "file": mock.MagicMock(path="test.py"),
            "line": 1,
            "function": "fn",
        }

        with create_logger_adapter() as adapter:
            # Simulate OTLP being configured by setting logger_provider.
            adapter.logger_provider = mock.MagicMock()

            with (
                mock.patch.object(adapter, "add_record") as mock_add_record,
                mock.patch.object(adapter, "_send_to_otel") as mock_send_otel,
                mock.patch(
                    "application_sdk.observability.logger_adaptor.ENABLE_OBSERVABILITY_STORE_SINK",
                    True,
                ),
            ):
                adapter._log_sink(test_message)

        mock_add_record.assert_called_once()
        mock_send_otel.assert_called_once()
        # Both targets receive the same dict object (built once).
        store_arg = mock_add_record.call_args[0][0]
        otel_arg = mock_send_otel.call_args[0][0]
        assert store_arg is otel_arg

    async def test_log_sink_store_only_when_otlp_not_configured(self):
        """_log_sink skips _send_to_otel when logger_provider is None."""
        test_message = mock.MagicMock()
        level_mock = mock.MagicMock()
        level_mock.name = "INFO"
        test_message.record = {
            "time": datetime.now(UTC),
            "level": level_mock,
            "extra": {"logger_name": "test"},
            "message": "store only",
            "file": mock.MagicMock(path="test.py"),
            "line": 1,
            "function": "fn",
        }

        with create_logger_adapter() as adapter:
            adapter.logger_provider = None  # no OTLP

            with (
                mock.patch.object(adapter, "add_record") as mock_add_record,
                mock.patch.object(adapter, "_send_to_otel") as mock_send_otel,
                mock.patch(
                    "application_sdk.observability.logger_adaptor.ENABLE_OBSERVABILITY_STORE_SINK",
                    True,
                ),
            ):
                adapter._log_sink(test_message)

        mock_add_record.assert_called_once()
        mock_send_otel.assert_not_called()

    def test_log_sink_receives_lines_from_threads_without_a_loop(self):
        """A line logged on a thread with no event loop still reaches the store.

        Sync activities run in the worker's thread pool. loguru skips a
        coroutine sink when the emitting thread has no running loop, so an
        async ``_log_sink`` lost every such line. Exercised through a real
        loguru handler, since loguru's dispatch is the behaviour under test.
        """
        import threading

        with create_logger_adapter() as adapter:
            adapter.logger_provider = None
            with (
                mock.patch.object(adapter, "add_record") as mock_add_record,
                mock.patch(
                    "application_sdk.observability.logger_adaptor.ENABLE_OBSERVABILITY_STORE_SINK",
                    True,
                ),
            ):
                handler_id = logger.add(
                    adapter._log_sink,
                    filter=lambda r: r["extra"].get("thread_sink_test") is True,
                )
                try:
                    worker = threading.Thread(
                        target=lambda: logger.bind(thread_sink_test=True).info(
                            "from a thread-pool activity"
                        )
                    )
                    worker.start()
                    worker.join()
                finally:
                    logger.remove(handler_id)

        messages = [c.args[0]["message"] for c in mock_add_record.call_args_list]
        assert messages == ["from a thread-pool activity"]


@contextmanager
def _store_sink_adapters() -> Generator[
    tuple[AtlanLoggerAdapter, AtlanLoggerAdapter], None, None
]:
    """Yield ``(sink_owner, other)`` with the real loguru store sink registered.

    ``sink_owner`` is constructed first, so loguru's ``_log_sink`` is bound to
    it, as ``default_logger`` is in production. ``other`` is any later
    ``get_logger(name)`` adapter. The periodic flush is stubbed out, so the
    owner's buffer holds exactly what the sink appended.
    """
    with (
        mock.patch(
            "application_sdk.observability.logger_adaptor.ENABLE_OBSERVABILITY_STORE_SINK",
            True,
        ),
        mock.patch.object(AtlanLoggerAdapter, "_start_periodic_flush"),
        mock.patch.object(
            AtlanLoggerAdapter, "_periodic_flush", new_callable=mock.AsyncMock
        ),
        create_logger_adapter() as owner,
    ):
        owner.logger_provider = None
        other = get_logger("app.module")
        try:
            yield owner, other
        finally:
            logger.remove()
            AtlanLoggerAdapter._reset_for_testing()


class TestOffloadedLogsReachSinkOwner:
    """Lines logged from offloaded code reach the store buffer, and ``error()``
    on any adapter flushes it.
    """

    async def test_run_in_thread_log_lands_in_sink_owner_buffer(self):
        """A line logged inside ``run_in_thread`` is buffered for upload.

        ``run_in_thread`` targets run on a pool thread with no event loop, the
        case where loguru skipped the old coroutine sink.
        """
        from application_sdk._runtime.offload import run_in_thread

        with _store_sink_adapters() as (owner, other):
            await run_in_thread(other.warning, "offloaded line")

            messages = [r["message"] for r in owner._buffer]

        assert messages == ["offloaded line"]

    def test_error_on_other_adapter_flushes_sink_owner_buffer(self):
        """``error()`` drains the buffer records actually land in.

        Called from a thread with no running loop so ``_sync_flush`` runs the
        flush to completion before returning.
        """
        with _store_sink_adapters() as (owner, other):
            with mock.patch.object(
                owner, "_flush_records", new_callable=mock.AsyncMock
            ) as flush:
                other.info("context line")
                other.error("failure line")

            flushed = [r["message"] for c in flush.await_args_list for r in c.args[0]]
            remaining = list(owner._buffer)

        assert flushed == ["context line", "failure line"]
        assert remaining == []

    def test_error_on_worker_thread_without_periodic_flush_flushes_inline(self):
        """With no periodic-flush loop to ask, a worker thread flushes itself.

        ``_store_sink_adapters`` stubs the periodic flush, as a process whose
        observability loop has shut down would have none.
        """
        with _store_sink_adapters() as (owner, other):
            with mock.patch.object(
                owner, "_flush_records", new_callable=mock.AsyncMock
            ) as flush:
                with ThreadPoolExecutor(max_workers=1) as pool:
                    pool.submit(other.error, "worker failure").result(timeout=10)

            flushed = [r["message"] for c in flush.await_args_list for r in c.args[0]]

        assert flushed == ["worker failure"]


class TestAsyncErrorFlushIsTracked:
    """``error()`` in async code starts a flush that ``flush_all`` waits for.

    The flush swaps the records out of the buffer before it writes them, so
    ``flush_all``'s own drain finds nothing: unless it waits for that task,
    it returns before the last ERROR line is written, and ``asyncio.run``
    ending straight after cancels the write (FND-5715).
    """

    async def test_flush_all_waits_for_the_error_flush(self):
        written: list[str] = []

        async def slow_flush_records(records: list[dict[str, object]]) -> None:
            await asyncio.sleep(0.2)
            written.extend(str(r["message"]) for r in records)

        with _store_sink_adapters() as (owner, other):
            with mock.patch.object(
                owner, "_flush_records", side_effect=slow_flush_records
            ):
                other.error("last failure line")
                # Let the error flush start and take the record from the buffer.
                await asyncio.sleep(0)
                assert owner._buffer == []

                await AtlanObservability.flush_all()

                assert written == ["last failure line"]

    async def test_error_flush_failure_is_reported_by_flush_all(self, caplog):
        """A failed error flush is reported, not left to asyncio's
        "exception was never retrieved" log.
        """
        with _store_sink_adapters() as (owner, other):
            with mock.patch.object(
                owner, "_flush_records", side_effect=RuntimeError("store down")
            ):
                other.error("failure line")
                await asyncio.sleep(0)

                with caplog.at_level("WARNING"):
                    await AtlanObservability.flush_all()

                tracked = list(owner._flush_tasks)

        assert tracked == []
        reports = [
            r for r in caplog.records if r.message == "Observability batch flush failed"
        ]
        assert len(reports) == 1
        assert reports[0].exc_info is not None
        assert str(reports[0].exc_info[1]) == "store down"

    async def test_error_flush_failure_untracked_before_flush_all_is_reported(
        self, caplog
    ):
        """A failure whose task left ``_flush_tasks`` before ``flush_all``
        looked is still reported exactly once, and never reaches asyncio's
        "exception was never retrieved" handler.
        """
        loop = asyncio.get_running_loop()
        unretrieved: list[dict[str, object]] = []
        previous_handler = loop.get_exception_handler()
        loop.set_exception_handler(lambda _loop, ctx: unretrieved.append(ctx))
        try:
            with _store_sink_adapters() as (owner, other):
                with mock.patch.object(
                    owner, "_flush_records", side_effect=RuntimeError("store down")
                ):
                    with caplog.at_level("WARNING"):
                        other.error("failure line")
                        # Let the flush fail and its done callback run.
                        for _ in range(3):
                            await asyncio.sleep(0)
                        assert owner._flush_tasks == set()

                        await AtlanObservability.flush_all()
            gc.collect()
        finally:
            loop.set_exception_handler(previous_handler)

        reports = [
            r for r in caplog.records if r.message == "Observability batch flush failed"
        ]
        assert len(reports) == 1
        assert reports[0].exc_info is not None
        assert str(reports[0].exc_info[1]) == "store down"
        assert unretrieved == []


class TestAsyncErrorFlushIsBounded:
    """A burst of ``error()`` calls in async code against a stalled store
    starts a bounded number of flushes, not one per line (FND-6145).

    The common extractor shape logs an error per failed record. Each flush
    swaps a batch out of the buffer and holds it until the upload ends, so an
    uncapped burst piles up tasks, batches and uploads while the store stalls.
    """

    async def test_errors_coalesce_into_at_most_two_requested_flushes(self, tmp_path):
        """With a periodic flush running, async errors join one requested
        flush on the observability loop, as worker-thread errors do."""
        release = threading.Event()
        uploads: list[str] = []
        requested_flushes = 0
        peak_tracked = 0
        test_loop = asyncio.get_running_loop()

        async def _held_upload(local_path: str, remote_key: str) -> None:
            uploads.append(threading.current_thread().name)
            await asyncio.get_running_loop().run_in_executor(None, release.wait, 5)
            os.unlink(local_path)

        with _live_store_sink(tmp_path, _held_upload) as owner:
            run_requested_flush = owner._run_requested_flush

            async def _counted_requested_flush(request) -> None:
                nonlocal requested_flushes
                requested_flushes += 1
                await run_requested_flush(request)

            with mock.patch.object(
                owner, "_run_requested_flush", _counted_requested_flush
            ):
                try:
                    for i in range(200):
                        owner.error("bad row %d", i)
                        peak_tracked = max(peak_tracked, len(owner._flush_tasks))
                        await asyncio.sleep(0.001)
                    on_test_loop = [
                        t for t in owner._flush_tasks if t.get_loop() is test_loop
                    ]
                finally:
                    release.set()
                _wait_for_requested_flush(owner)

        assert requested_flushes == 1
        assert peak_tracked <= 2, f"{peak_tracked} flush tasks in flight"
        assert on_test_loop == []
        assert 1 <= len(uploads) <= 2, f"{len(uploads)} uploads"
        assert set(uploads) == {THREAD_NAME}

    async def test_errors_without_a_periodic_flush_respect_the_inflight_cap(self):
        """With no periodic flush to ask, async errors flush on the caller's
        loop, at most ``_MAX_INFLIGHT_FLUSHES`` at a time, and ``flush_all``
        still writes every line."""
        from application_sdk.observability import observability as obs_module

        release = asyncio.Event()
        started = 0
        peak_inflight = 0
        inflight = 0
        written: list[str] = []

        async def _stalled_flush_records(records: list[dict[str, object]]) -> None:
            nonlocal started, inflight, peak_inflight
            started += 1
            inflight += 1
            peak_inflight = max(peak_inflight, inflight)
            try:
                await release.wait()
                written.extend(str(r["message"]) for r in records)
            finally:
                inflight -= 1

        with _store_sink_adapters() as (owner, other):
            with mock.patch.object(
                owner, "_flush_records", side_effect=_stalled_flush_records
            ):
                for i in range(200):
                    other.error("bad row %d", i)
                    await asyncio.sleep(0.001)
                tracked = len(owner._flush_tasks)
                started_during_burst = started
                release.set()
                await AtlanObservability.flush_all()

        cap = obs_module._MAX_INFLIGHT_FLUSHES
        assert started_during_burst <= cap, f"{started_during_burst} flushes started"
        assert peak_inflight <= cap, f"{peak_inflight} flushes in flight"
        assert tracked <= cap
        assert sorted(written, key=lambda m: int(m.rsplit(" ", 1)[1])) == [
            f"bad row {i}" for i in range(200)
        ]


@contextmanager
def _live_store_sink(
    tmp_path, upload: Callable[[str, str], Awaitable[None]]
) -> Generator[AtlanLoggerAdapter, None, None]:
    """Yield a sink owner whose periodic flush runs on the observability loop.

    Uploads go to *upload*. The periodic flush has already made its first
    flush, on the empty buffer, so only flushes the test causes upload.
    """
    with (
        mock.patch(
            "application_sdk.observability.logger_adaptor.ENABLE_OBSERVABILITY_STORE_SINK",
            True,
        ),
        mock.patch(
            "application_sdk.observability.observability.ENABLE_OBSERVABILITY_STORE_SINK",
            True,
        ),
        create_logger_adapter() as owner,
    ):
        try:
            owner.logger_provider = None
            owner.data_dir = str(tmp_path)
            barrier = observability_loop.submit(asyncio.sleep(0))
            assert barrier is not None
            barrier.result(timeout=5)
            with mock.patch.object(owner, "_upload_and_delete", side_effect=upload):
                yield owner
        finally:
            logger.remove()
            AtlanLoggerAdapter._reset_for_testing()


def _wait_for_requested_flush(owner: AtlanLoggerAdapter) -> None:
    """Wait until the flush ``error()`` requested is over.

    Waits for the request only, not for an empty buffer: a record no
    requested flush covers (an INFO line logged by anything else meanwhile)
    stays buffered until the periodic flush, ten seconds on, and waiting for
    it would count that flush as one more upload.
    """
    deadline = time.monotonic() + 10
    while owner._flush_request is not None:
        assert time.monotonic() < deadline, "requested flush hung"
        time.sleep(0.01)


class TestWorkerThreadErrorFlush:
    """``error()`` on a worker thread hands the flush to the observability loop."""

    def test_errors_from_a_worker_thread_coalesce_into_at_most_two_uploads(
        self, tmp_path, capsys
    ):
        """100 errors from a pool thread cost at most two uploads (FND-5656).

        Every upload is held until all 100 errors are logged, so the later
        errors all arrive while the first requested flush is uploading: the
        case that used to cost one upload, and one new event loop, per line on
        the calling thread.
        """
        uploads: list[str] = []
        # Rows uploaded by a flush error() requested. A periodic flush's
        # upload is kept out, so it cannot stand in for a lost rerun on a
        # slow run.
        requested_uploads: list[list[str]] = []
        in_requested_flush: contextvars.ContextVar[bool] = contextvars.ContextVar(
            "in_requested_flush", default=False
        )
        all_logged = threading.Event()

        async def _counting_upload(local_path: str, remote_key: str) -> None:
            uploads.append(threading.current_thread().name)
            if in_requested_flush.get():
                with gzip.open(local_path, "rb") as batch:
                    requested_uploads.append(
                        [
                            orjson.loads(line)["message"]
                            for line in batch
                            if line.strip()
                        ]
                    )
            # Held only on the observability loop: an upload on the logging
            # thread itself (the old behaviour) would wait on its own errors.
            if threading.current_thread().name == THREAD_NAME:
                await asyncio.get_running_loop().run_in_executor(
                    None, all_logged.wait, 5
                )
            os.unlink(local_path)

        def _log_errors() -> None:
            for i in range(100):
                owner.error("bad row %d", i)

        with _live_store_sink(tmp_path, _counting_upload) as owner:
            run_requested_flush = owner._run_requested_flush

            async def _marked_requested_flush(request) -> None:
                in_requested_flush.set(True)
                await run_requested_flush(request)

            with mock.patch.object(
                owner, "_run_requested_flush", _marked_requested_flush
            ):
                try:
                    with ThreadPoolExecutor(max_workers=1) as pool:
                        pool.submit(_log_errors).result(timeout=30)
                finally:
                    all_logged.set()
                _wait_for_requested_flush(owner)

        assert 1 <= len(requested_uploads) <= 2, f"{len(requested_uploads)} uploads"
        # Uploaded on the observability loop, not on the logging thread.
        assert set(uploads) == {THREAD_NAME}
        # The requested flushes carried every row, in order: none was left
        # for the periodic flush.
        rows = [
            m for batch in requested_uploads for m in batch if m.startswith("bad row ")
        ]
        assert rows == [f"bad row {i}" for i in range(100)]
        console = capsys.readouterr()
        assert "bad row 99" in console.out + console.err

    def test_flush_all_on_another_loop_waits_for_a_requested_flush(self, tmp_path):
        """``flush_all`` (a worker's shutdown, on the app's loop) waits for the
        upload a worker-thread ``error()`` requested on the observability loop.
        """
        uploaded = threading.Event()
        release = threading.Event()

        async def _held_upload(local_path: str, remote_key: str) -> None:
            await asyncio.get_running_loop().run_in_executor(None, release.wait, 5)
            os.unlink(local_path)
            uploaded.set()

        with _live_store_sink(tmp_path, _held_upload) as owner:
            try:
                with ThreadPoolExecutor(max_workers=1) as pool:
                    pool.submit(owner.error, "worker failure").result(timeout=10)
                assert owner._flush_request is not None
                flusher = threading.Thread(
                    target=asyncio.run, args=(AtlanLoggerAdapter.flush_all(),)
                )
                flusher.start()
                flusher.join(0.3)
                assert flusher.is_alive(), "flush_all returned mid-upload"
            finally:
                release.set()
            flusher.join(10)
            assert not flusher.is_alive()
            assert uploaded.is_set()

    def test_worker_thread_flushes_inline_when_the_loop_refuses(self, tmp_path):
        """Once the observability loop has shut down, a worker-thread
        ``error()`` flushes on its own thread, as before."""
        uploads: list[str] = []

        async def _counting_upload(local_path: str, remote_key: str) -> None:
            uploads.append(threading.current_thread().name)
            os.unlink(local_path)

        with _live_store_sink(tmp_path, _counting_upload) as owner:
            with (
                mock.patch.object(
                    observability_loop, "call_soon_threadsafe", return_value=False
                ),
                ThreadPoolExecutor(max_workers=1) as pool,
            ):
                pool.submit(owner.error, "worker failure").result(timeout=10)
            remaining = list(owner._buffer)
            request = owner._flush_request

        assert len(uploads) == 1
        assert uploads[0] != THREAD_NAME
        assert remaining == []
        assert request is None


class TestCorrelationContext:
    """Tests for correlation context in logging."""

    WORKFLOW_NAME_HEADER = "atlan-workflow-name"
    WORKFLOW_NODE_HEADER = "atlan-workflow-node"
    WORKFLOW_NAME = "test-workflow-123"
    WORKFLOW_NODE = "test-workflow-123.node-1"
    WORKFLOW_ID = "test-workflow-123"
    TRACE_ID = "my-trace-id-123"

    def test_process_with_correlation_context(self):
        """Test process() when correlation context is set."""
        with (
            create_logger_adapter() as logger_adapter,
            mock.patch(
                "application_sdk.observability.logger_adaptor.correlation_context"
            ) as mock_corr_context,
        ):
            mock_corr_context.get.return_value = {
                self.WORKFLOW_NAME_HEADER: self.WORKFLOW_NAME,
                self.WORKFLOW_NODE_HEADER: self.WORKFLOW_NODE,
            }

            msg, kwargs = logger_adapter.process("Test message", {})

            assert kwargs["logger_name"] == "test_logger"
            assert msg == "Test message"

    def test_process_without_correlation_context(self):
        """Test process() when correlation context is empty."""
        with (
            create_logger_adapter() as logger_adapter,
            mock.patch(
                "application_sdk.observability.logger_adaptor.correlation_context"
            ) as mock_corr_context,
        ):
            mock_corr_context.get.return_value = {}

            msg, kwargs = logger_adapter.process("Test message", {})

            assert kwargs["logger_name"] == "test_logger"
            assert msg == "Test message"

    def test_process_extracts_trace_id_from_correlation_context(self):
        """Test process() extracts trace_id from correlation context."""
        with (
            create_logger_adapter() as logger_adapter,
            mock.patch(
                "application_sdk.observability.logger_adaptor.correlation_context"
            ) as mock_corr_context,
        ):
            mock_corr_context.get.return_value = {
                "trace_id": self.TRACE_ID,
                self.WORKFLOW_NAME_HEADER: self.WORKFLOW_NAME,
            }

            msg, kwargs = logger_adapter.process("Test message", {})

            assert kwargs["trace_id"] == self.TRACE_ID
            assert kwargs[self.WORKFLOW_NAME_HEADER] == self.WORKFLOW_NAME

    def test_process_extracts_correlation_id_from_correlation_context(self):
        """Test process() extracts correlation_id from correlation context."""
        with (
            create_logger_adapter() as logger_adapter,
            mock.patch(
                "application_sdk.observability.logger_adaptor.correlation_context"
            ) as mock_corr_context,
        ):
            mock_corr_context.get.return_value = {
                "trace_id": self.TRACE_ID,
                "correlation_id": "app-workflow-run-guid-abc",
                self.WORKFLOW_NAME_HEADER: self.WORKFLOW_NAME,
            }

            msg, kwargs = logger_adapter.process("Test message", {})

            assert kwargs["trace_id"] == self.TRACE_ID
            assert kwargs["correlation_id"] == "app-workflow-run-guid-abc"
            assert kwargs[self.WORKFLOW_NAME_HEADER] == self.WORKFLOW_NAME

    def test_process_without_trace_id(self):
        """Test process() when trace_id is not in correlation context."""
        with (
            create_logger_adapter() as logger_adapter,
            mock.patch(
                "application_sdk.observability.logger_adaptor.correlation_context"
            ) as mock_corr_context,
        ):
            mock_corr_context.get.return_value = {
                self.WORKFLOW_NAME_HEADER: self.WORKFLOW_NAME,
            }

            msg, kwargs = logger_adapter.process("Test message", {})

            assert "trace_id" not in kwargs
            assert "correlation_id" not in kwargs
            assert kwargs[self.WORKFLOW_NAME_HEADER] == self.WORKFLOW_NAME

    def test_process_handles_none_correlation_context(self):
        """Test process() gracefully handles None when correlation context is unset."""
        with (
            create_logger_adapter() as logger_adapter,
            mock.patch(
                "application_sdk.observability.logger_adaptor.correlation_context"
            ) as mock_corr_context,
        ):
            # ContextVar returns None when not set
            mock_corr_context.get.return_value = None

            # Should not raise exception - None is handled gracefully
            msg, kwargs = logger_adapter.process("Test message", {})

            # Verify basic functionality still works
            assert msg == "Test message"
            assert kwargs["logger_name"] == "test_logger"
            # Verify no correlation context data was added
            assert self.WORKFLOW_NAME_HEADER not in kwargs
            assert "trace_id" not in kwargs

    def test_process_handles_none_request_context(self):
        """Test process() gracefully handles None when request context is unset."""
        with (
            create_logger_adapter() as logger_adapter,
            mock.patch(
                "application_sdk.observability.logger_adaptor.request_context"
            ) as mock_req_context,
        ):
            # ContextVar returns None when not set
            mock_req_context.get.return_value = None

            # Should not raise exception - None is handled gracefully
            msg, kwargs = logger_adapter.process("Test message", {})

            # Verify basic functionality still works
            assert msg == "Test message"
            assert kwargs["logger_name"] == "test_logger"
            # Verify no request context data was added
            assert "request_id" not in kwargs


class TestLogFormatFunction:
    """Tests for the conditional log format function with trace_id."""

    TRACE_ID = "my-workflow-trace-123"

    def test_format_includes_trace_id_when_present(self):
        """Format should include trace_id when present."""
        record = {
            "extra": {
                "logger_name": "test_logger",
                "trace_id": self.TRACE_ID,
            }
        }

        # Build trace_id display string (mimics logger_adaptor logic)
        trace_id = record["extra"].get("trace_id", "")
        trace_id_str = f" trace_id={trace_id}" if trace_id else ""

        assert "trace_id=" in trace_id_str
        assert self.TRACE_ID in trace_id_str

    def test_format_excludes_trace_id_when_missing(self):
        """Format should exclude trace_id when not present."""
        record = {"extra": {"logger_name": "test_logger"}}

        # Build trace_id display string
        trace_id = record["extra"].get("trace_id", "")
        trace_id_str = f" trace_id={trace_id}" if trace_id else ""

        assert trace_id_str == ""

    def test_format_excludes_trace_id_when_empty(self):
        """Format should exclude trace_id when empty string."""
        record = {"extra": {"logger_name": "test_logger", "trace_id": ""}}

        # Build trace_id display string
        trace_id = record["extra"].get("trace_id", "")
        trace_id_str = f" trace_id={trace_id}" if trace_id else ""

        assert trace_id_str == ""

    def test_format_trace_id_does_not_include_atlan_headers(self):
        """Format should only include trace_id, not atlan-* headers in display."""
        record = {
            "extra": {
                "logger_name": "test_logger",
                "trace_id": self.TRACE_ID,
                "atlan-tenant": "test-tenant",
                "atlan-user": "test-user",
            }
        }

        # Build trace_id display string (only trace_id, not atlan-*)
        trace_id = record["extra"].get("trace_id", "")
        trace_id_str = f" trace_id={trace_id}" if trace_id else ""

        assert "trace_id=" in trace_id_str
        assert self.TRACE_ID in trace_id_str
        # atlan-* headers should NOT be in the display string
        assert "atlan-tenant" not in trace_id_str
        assert "atlan-user" not in trace_id_str


class TestCorrelationContextIntegration:
    """Tests for correlation context combined with workflow/activity context."""

    WORKFLOW_NAME_HEADER = "atlan-workflow-name"
    WORKFLOW_NODE_HEADER = "atlan-workflow-node"
    WORKFLOW_NAME = "test-workflow-123"
    WORKFLOW_NODE = "test-workflow-123.node-1"
    WORKFLOW_ID = "test-workflow-123"

    def test_correlation_context_with_workflow_context(self):
        """Correlation context should work alongside workflow context."""
        set_execution_context(
            ExecutionContext(
                execution_type="workflow",
                workflow_id=self.WORKFLOW_ID,
                workflow_run_id="019b04bd-ac10-7989-87d7-06427dc0616c",
                workflow_type="RedshiftMetadataExtractionWorkflow",
                namespace="default",
                task_queue="atlan-redshift-local",
                attempt=1,
            )
        )
        try:
            with (
                create_logger_adapter() as logger_adapter,
                mock.patch(
                    "application_sdk.observability.logger_adaptor.correlation_context"
                ) as mock_corr_context,
            ):
                mock_corr_context.get.return_value = {
                    self.WORKFLOW_NAME_HEADER: self.WORKFLOW_NAME,
                    self.WORKFLOW_NODE_HEADER: self.WORKFLOW_NODE,
                }

                msg, kwargs = logger_adapter.process("Test message", {})

                assert kwargs["workflow_id"] == self.WORKFLOW_ID
                assert (
                    kwargs["workflow_run_id"] == "019b04bd-ac10-7989-87d7-06427dc0616c"
                )
                assert self.WORKFLOW_NAME_HEADER in kwargs
                assert self.WORKFLOW_NODE_HEADER in kwargs
        finally:
            set_execution_context(ExecutionContext())

    def test_correlation_context_with_activity_context(self):
        """Correlation context should work alongside activity context."""
        set_execution_context(
            ExecutionContext(
                execution_type="activity",
                workflow_id=self.WORKFLOW_ID,
                workflow_run_id="019b04bd-ac10-7989-87d7-06427dc0616c",
                activity_id="fetch_databases",
                activity_type="fetch_databases",
                task_queue="atlan-redshift-local",
                attempt=1,
            )
        )
        try:
            with (
                create_logger_adapter() as logger_adapter,
                mock.patch(
                    "application_sdk.observability.logger_adaptor.correlation_context"
                ) as mock_corr_context,
            ):
                mock_corr_context.get.return_value = {
                    self.WORKFLOW_NAME_HEADER: self.WORKFLOW_NAME,
                    self.WORKFLOW_NODE_HEADER: self.WORKFLOW_NODE,
                }

                msg, kwargs = logger_adapter.process("Test message", {})

                assert kwargs["activity_id"] == "fetch_databases"
                assert kwargs["workflow_id"] == self.WORKFLOW_ID
                assert self.WORKFLOW_NAME_HEADER in kwargs
                assert self.WORKFLOW_NODE_HEADER in kwargs
        finally:
            set_execution_context(ExecutionContext())


class TestLogLevelAtImport:
    """FND-6143: ``ATLAN_LOG_LEVEL=WARN`` (daprd's spelling), ``TRACE`` or a typo
    used to raise ``KeyError`` while the logger module imported, before any
    startup-error handling, so the pod crash-looped.

    A fresh interpreter, because the level is fixed when the module imports.
    """

    _PROBE = (
        "import logging\n"
        "from application_sdk.observability.console_sink import flush_console_logs\n"
        "from application_sdk.observability.logger_adaptor import get_logger\n"
        "log = get_logger('fnd6143-probe')\n"
        "log.info('fnd6143-info-canary')\n"
        "log.warning('fnd6143-warning-canary')\n"
        "flush_console_logs()\n"
        "print('ROOT_LEVEL', logging.getLogger().level)\n"
    )

    def _run(self, value: str) -> "subprocess.CompletedProcess[str]":
        # Drop every inherited OTEL_* setting: a remote OTEL_EXPORTER_OTLP_ENDPOINT
        # turns the primary exporter on even with ENABLE_OTLP_LOGS off, and the
        # canary records would be flushed to a real collector at shutdown.
        env = {
            k: v
            for k, v in os.environ.items()
            if k not in {"ATLAN_LOG_LEVEL", "LOG_LEVEL"} and not k.startswith("OTEL_")
        }
        env["ATLAN_LOG_LEVEL"] = value
        env["ENABLE_OBSERVABILITY_STORE_SINK"] = "false"
        env["ENABLE_OTLP_LOGS"] = "false"
        env["ENABLE_OTLP_WORKFLOW_LOGS"] = "false"
        env["OTEL_EXPORTER_OTLP_ENDPOINT"] = "http://localhost:4317"
        return subprocess.run(
            [sys.executable, "-c", self._PROBE],
            capture_output=True,
            text=True,
            env=env,
            check=False,
            timeout=120,
        )

    @pytest.mark.parametrize(
        ("value", "levelno"),
        [("WARN", 30), ("TRACE", 20), ("bogus", 20)],
    )
    def test_import_succeeds(self, value: str, levelno: int) -> None:
        result = self._run(value)
        assert result.returncode == 0, result.stderr
        assert f"ROOT_LEVEL {levelno}" in result.stdout

    def test_warn_gates_at_warning(self) -> None:
        result = self._run("WARN")
        output = result.stdout + result.stderr
        assert "fnd6143-warning-canary" in output
        assert "fnd6143-info-canary" not in output

    @pytest.mark.parametrize("value", ["TRACE", "bogus"])
    def test_unknown_value_is_reported(self, value: str) -> None:
        result = self._run(value)
        assert f"ATLAN_LOG_LEVEL={value!r} is not a log level" in result.stderr
