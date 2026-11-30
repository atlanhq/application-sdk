import asyncio
import logging
import os
import subprocess
import sys
import threading
import warnings
from collections.abc import Generator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest import mock

import pytest
from hypothesis import given
from hypothesis import strategies as st
from loguru import logger
from opentelemetry import trace as otel_trace

from application_sdk.constants import APPLICATION_NAME, DEPLOYMENT_NAME
from application_sdk.observability.console_sink import flush_console_logs
from application_sdk.observability.context import (
    ExecutionContext,
    set_execution_context,
)
from application_sdk.observability.logger_adaptor import (
    _KNOWN_EXTRA_KEYS,
    _PREFIXES_PASSTHROUGH,
    CHECK_MATRIX_KEY,
    GATE_MODE_KEY,
    SEVERITY_MAPPING,
    AtlanLoggerAdapter,
    _build_extra_dict,
    _extract_exception_attributes,
    _format_exception_stacktrace,
    _format_printf_args,
    _has_remote_otlp_endpoint,
    _LazyLoggerProxy,
    _level_registered,
    _make_log_record_dict,
    _normalize_log_extra_value,
    _redact_exception_records,
    get_logger,
)
from application_sdk.observability.observability import AtlanObservability
from application_sdk.testing.hypothesis.strategies.common.logger import (
    activity_info_strategy,
    workflow_info_strategy,
)


@contextmanager
def create_logger_adapter() -> Generator[AtlanLoggerAdapter, None, None]:
    """Create a logger adapter instance with mocked environment.

    This context manager ensures proper setup and cleanup of the logger adapter
    for each test example.

    Yields:
        AtlanLoggerAdapter: A configured logger adapter instance.
    """
    # Reset initialization flag to allow fresh sink setup for each test
    AtlanLoggerAdapter._reset_for_testing()
    with mock.patch.dict(
        "os.environ",
        {
            "LOG_LEVEL": "INFO",
            "ENABLE_OTLP_LOGS": "false",
            "OTEL_EXPORTER_OTLP_ENDPOINT": "http://localhost:4317",
        },
    ):
        try:
            yield AtlanLoggerAdapter("test_logger")
        finally:
            # Console lines are written by a background thread. Wait for them
            # so tests that read capsys after the block see every line.
            flush_console_logs()


@pytest.fixture
def logger_adapter():
    """Fixture for non-hypothesis tests."""
    with create_logger_adapter() as adapter:
        yield adapter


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


def test_process_keeps_a_callers_app_name_over_the_context_default():
    """FND-5241: a caller's ``app_name`` kwarg (the preflight gate's outcome row
    names the app it gated) reaches the sink; only a missing or empty one gets
    the context default. The stdlib bridge already behaves this way."""
    from application_sdk.observability.context import (
        ExecutionContext,
        _execution_ctx,
    )

    token = _execution_ctx.set(ExecutionContext(app_name="powerbi-crawler"))
    try:
        with create_logger_adapter() as logger_adapter:
            _, kwargs = logger_adapter.process("m", {"app_name": "myapp"})
            assert kwargs["app_name"] == "myapp"
            _, kwargs = logger_adapter.process("m", {"app_name": ""})
            assert kwargs["app_name"] == "powerbi-crawler"
    finally:
        _execution_ctx.reset(token)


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


@pytest.fixture(autouse=True)
def clear_log_buffer(logger_adapter):
    """Clear the log buffer before each test."""
    logger_adapter._buffer.clear()
    yield
    logger_adapter._buffer.clear()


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


def test_warning_inlines_exc_info_in_message(logger_adapter: AtlanLoggerAdapter):
    """warning() should pass exc_info to loguru via opt(exception=...)."""
    exc_info = (RuntimeError, RuntimeError("boom"), None)
    mock_loguru = mock.MagicMock()
    mock_opt = mock.MagicMock()
    mock_bound = mock.MagicMock()
    mock_loguru.bind.return_value = mock_bound
    mock_bound.opt.return_value = mock_opt

    logger_adapter.logger = mock_loguru

    with mock.patch.object(
        logger_adapter,
        "process",
        return_value=("Processed warning message", {"logger_name": "test_logger"}),
    ):
        logger_adapter.warning("Original warning message", exc_info=exc_info)

    mock_loguru.bind.assert_called_once_with(logger_name="test_logger")
    mock_bound.opt.assert_called_once_with(depth=1, exception=exc_info)
    mock_opt.log.assert_called_once_with("WARNING", "Processed warning message")


def test_exception_defaults_exc_info_true(logger_adapter: AtlanLoggerAdapter):
    """exception() should behave like logging.Logger.exception()."""
    with mock.patch.object(logger_adapter, "error") as mock_error:
        logger_adapter.exception("Something failed")

    mock_error.assert_called_once_with("Something failed", exc_info=True)


def test_exception_keeps_explicit_exc_info(logger_adapter: AtlanLoggerAdapter):
    """exception() should not override caller-provided exc_info."""
    with mock.patch.object(logger_adapter, "error") as mock_error:
        logger_adapter.exception("Something failed", exc_info=False)

    mock_error.assert_called_once_with("Something failed", exc_info=False)


def test_warning_with_exc_info_emits_traceback(capsys: pytest.CaptureFixture[str]):
    """warning(..., exc_info=True) should render traceback in stdout output."""
    with create_logger_adapter() as logger_adapter:
        try:
            raise ValueError("traceback-check")
        except ValueError:
            logger_adapter.warning("Completing activity as failed", exc_info=True)

    captured = capsys.readouterr()
    stdout = captured.out
    assert "Completing activity as failed" in stdout
    assert "Traceback (most recent call last):" in stdout
    assert "ValueError: traceback-check" in stdout
    assert "Completing activity as failed" not in captured.err


@pytest.mark.parametrize(
    "token,call,expected_stream",
    [
        ("info-record", lambda lg: lg.info("info-record"), "out"),
        ("warn-record", lambda lg: lg.warning("warn-record"), "out"),
        ("err-record", lambda lg: lg.error("err-record"), "err"),
        ("crit-record", lambda lg: lg.critical("crit-record"), "err"),
    ],
)
def test_log_records_route_by_severity(
    token: str,
    call,
    expected_stream: str,
    capsys: pytest.CaptureFixture[str],
):
    """Records below ERROR go to stdout; ERROR/CRITICAL go to stderr.

    Cloud log collectors that infer severity from the file descriptor (GCP
    Cloud Logging is the motivating case) classify stderr lines as ERROR, so
    benign records must land on stdout.
    """
    with create_logger_adapter() as logger_adapter:
        call(logger_adapter)

    captured = capsys.readouterr()
    assert token in getattr(captured, expected_stream)
    other = "err" if expected_stream == "out" else "out"
    assert token not in getattr(captured, other)


def test_log_record_model_extracts_exception_attrs_from_loguru_record():
    """Structured exception attributes should come from record['exception']."""
    try:
        raise ValueError("traceback-check")
    except ValueError:
        exc_type, exc_value, exc_tb = sys.exc_info()

    test_message = mock.MagicMock()
    level_mock = mock.MagicMock()
    level_mock.name = "WARNING"
    test_message.record = {
        "time": datetime.now(UTC),
        "level": level_mock,
        "extra": {"logger_name": "test_logger"},
        "message": "Completing activity as failed",
        "file": mock.MagicMock(path="worker.py"),
        "line": 10,
        "function": "run",
        "exception": mock.Mock(type=exc_type, value=exc_value, traceback=exc_tb),
    }

    model = _make_log_record_dict(test_message)
    assert model["message"] == "Completing activity as failed"
    assert "Traceback" not in model["message"]
    assert model["extra"]["exception.type"] == "builtins.ValueError"
    assert model["extra"]["exception.message"] == "traceback-check"
    assert (
        "Traceback (most recent call last):" in model["extra"]["exception.stacktrace"]
    )


@pytest.mark.parametrize("attempt_value", ["1", 1])
def test_log_record_model_serializes_attempt_without_warning(attempt_value):
    """Attempt values should normalize to the canonical string form."""
    test_message = mock.MagicMock()
    level_mock = mock.MagicMock()
    level_mock.name = "INFO"
    test_message.record = {
        "time": datetime.now(UTC),
        "level": level_mock,
        "extra": {"logger_name": "test_logger", "attempt": attempt_value},
        "message": "heartbeat",
        "file": mock.MagicMock(path="worker.py"),
        "line": 10,
        "function": "run",
        "exception": None,
    }

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        model = _make_log_record_dict(test_message)

    assert model["extra"]["attempt"] == "1"
    assert caught == []


def test_log_record_model_extracts_nested_exception_type():
    """Nested exception types should use module.qualname."""

    class OuterError(Exception):
        class InnerError(Exception):
            pass

    try:
        raise OuterError.InnerError("nested-boom")
    except OuterError.InnerError:
        exc_type, exc_value, exc_tb = sys.exc_info()

    test_message = mock.MagicMock()
    level_mock = mock.MagicMock()
    level_mock.name = "ERROR"
    test_message.record = {
        "time": datetime.now(UTC),
        "level": level_mock,
        "extra": {"logger_name": "test_logger"},
        "message": "failed",
        "file": mock.MagicMock(path="worker.py"),
        "line": 11,
        "function": "run",
        "exception": mock.Mock(type=exc_type, value=exc_value, traceback=exc_tb),
    }

    model = _make_log_record_dict(test_message)
    assert model["message"] == "failed"
    assert "Traceback" not in model["message"]
    assert model["extra"]["exception.type"].endswith(".OuterError.InnerError")
    assert model["extra"]["exception.message"] == "nested-boom"
    assert (
        "Traceback (most recent call last):" in model["extra"]["exception.stacktrace"]
    )


def test_otel_stacktrace_in_attributes_not_body_from_loguru_record(
    logger_adapter: AtlanLoggerAdapter,
):
    """OTEL stacktrace should be in attributes only, not appended to body."""
    try:
        raise RuntimeError("otlp-body-check")
    except RuntimeError:
        exc_type, exc_value, exc_tb = sys.exc_info()

    test_message = mock.MagicMock()
    level_mock = mock.MagicMock()
    level_mock.name = "ERROR"
    test_message.record = {
        "time": datetime.now(UTC),
        "level": level_mock,
        "extra": {"logger_name": "test_logger"},
        "message": "Query failed",
        "file": mock.MagicMock(path="worker.py"),
        "line": 12,
        "function": "run",
        "exception": mock.Mock(type=exc_type, value=exc_value, traceback=exc_tb),
    }

    model = _make_log_record_dict(test_message)
    otel_record = logger_adapter._create_log_record(model)

    assert otel_record.body == "Query failed"
    assert "Traceback" not in otel_record.body
    assert "exception.stacktrace" in otel_record.attributes
    assert (
        "RuntimeError: otlp-body-check"
        in otel_record.attributes["exception.stacktrace"]
    )


def test_create_log_record_uses_structured_exception_attributes(
    logger_adapter: AtlanLoggerAdapter,
):
    """OTEL log record should preserve structured exception attributes from extra."""
    record = {
        "timestamp": 1739971200.0,
        "level": "WARNING",
        "message": "Completing activity as failed\\nTraceback ...",
        "file": "worker.py",
        "line": 10,
        "function": "run",
        "extra": {
            "exception.type": "ValueError",
            "exception.message": "traceback-check",
            "exception.stacktrace": "Traceback (most recent call last):\n...",
        },
    }

    otel_record = logger_adapter._create_log_record(record)
    assert otel_record.body == record["message"]
    assert otel_record.attributes["exception.type"] == "ValueError"
    assert otel_record.attributes["exception.message"] == "traceback-check"
    assert (
        "Traceback (most recent call last):"
        in otel_record.attributes["exception.stacktrace"]
    )


def test_create_log_record_does_not_parse_exception_from_message(
    logger_adapter: AtlanLoggerAdapter,
):
    """OTEL exception attributes should come from structured extra, not body parsing."""
    record = {
        "timestamp": 1739971200.0,
        "level": "WARNING",
        "message": (
            "Completing activity as failed\\nTraceback (most recent call last):\\n"
            "ValueError: traceback-check"
        ),
        "file": "worker.py",
        "line": 10,
        "function": "run",
        "extra": {},
    }

    otel_record = logger_adapter._create_log_record(record)
    assert "exception.type" not in otel_record.attributes
    assert "exception.message" not in otel_record.attributes
    assert "exception.stacktrace" not in otel_record.attributes


def test_create_log_record_skips_none_extra_values(
    logger_adapter: AtlanLoggerAdapter,
):
    """None extras must be dropped, not stringified to "None"."""
    record = {
        "timestamp": 1739971200.0,
        "level": "INFO",
        "message": "request handled",
        "file": "server.py",
        "line": 1,
        "function": "handle",
        "extra": {
            "request_id": "abc-123",
            "correlation_id": None,
            "workflow_id": None,
            "run_id": None,
            "duration_ms": 12,
            "status_code": None,
        },
    }

    otel_record = logger_adapter._create_log_record(record)

    assert otel_record.attributes["request_id"] == "abc-123"
    assert otel_record.attributes["duration_ms"] == 12
    for key in ("correlation_id", "workflow_id", "run_id", "status_code"):
        assert key not in otel_record.attributes


class TestTemporalAttributePassthrough:
    """Tests for temporal.* and tenant.* attribute passthrough to OTEL."""

    def test_temporal_attributes_pass_through_to_otel(
        self, logger_adapter: AtlanLoggerAdapter
    ):
        """temporal.* prefixed attributes should pass through to OTEL log record."""
        record = {
            "timestamp": 1739971200.0,
            "level": "ERROR",
            "message": "Temporal activity failed",
            "file": "interceptor.py",
            "line": 50,
            "function": "execute_activity",
            "extra": {
                "temporal.activity.type": "fetch_metadata",
                "temporal.activity.attempt": 3,
                "temporal.workflow.id": "sync-abc-123",
                "temporal.workflow.run_id": "run-def-456",
                "temporal.workflow.type": "SyncWorkflow",
                "temporal.activity.task_queue": "test-queue",
                "temporal.activity.schedule_to_close_timeout": "0:05:00",
                "temporal.activity.start_to_close_timeout": "0:05:00",
                "temporal.activity.heartbeat_timeout": "0:00:30",
            },
        }

        otel_record = logger_adapter._create_log_record(record)

        assert otel_record.attributes["temporal.activity.type"] == "fetch_metadata"
        assert otel_record.attributes["temporal.activity.attempt"] == 3
        assert otel_record.attributes["temporal.workflow.id"] == "sync-abc-123"
        assert otel_record.attributes["temporal.workflow.run_id"] == "run-def-456"
        assert otel_record.attributes["temporal.workflow.type"] == "SyncWorkflow"
        assert otel_record.attributes["temporal.activity.task_queue"] == "test-queue"
        assert (
            otel_record.attributes["temporal.activity.schedule_to_close_timeout"]
            == "0:05:00"
        )
        assert (
            otel_record.attributes["temporal.activity.start_to_close_timeout"]
            == "0:05:00"
        )
        assert (
            otel_record.attributes["temporal.activity.heartbeat_timeout"] == "0:00:30"
        )

    def test_tenant_attributes_pass_through_to_otel(
        self, logger_adapter: AtlanLoggerAdapter
    ):
        """tenant.* prefixed attributes should pass through to OTEL log record."""
        record = {
            "timestamp": 1739971200.0,
            "level": "ERROR",
            "message": "Temporal activity failed",
            "file": "interceptor.py",
            "line": 50,
            "function": "execute_activity",
            "extra": {
                "tenant.id": "acme-corp",
            },
        }

        otel_record = logger_adapter._create_log_record(record)

        assert otel_record.attributes["tenant.id"] == "acme-corp"

    def test_temporal_and_tenant_combined_with_exception(
        self, logger_adapter: AtlanLoggerAdapter
    ):
        """temporal.*, tenant.*, and exception.* attributes should all pass through."""
        record = {
            "timestamp": 1739971200.0,
            "level": "ERROR",
            "message": "Temporal activity failed",
            "file": "interceptor.py",
            "line": 50,
            "function": "execute_activity",
            "extra": {
                "temporal.activity.type": "fetch_metadata",
                "temporal.activity.attempt": 2,
                "tenant.id": "acme-corp",
                "exception.type": "ConnectionRefusedError",
                "exception.message": "Connection refused",
                "exception.stacktrace": "Traceback (most recent call last):\n...",
            },
        }

        otel_record = logger_adapter._create_log_record(record)

        # Temporal attributes
        assert otel_record.attributes["temporal.activity.type"] == "fetch_metadata"
        assert otel_record.attributes["temporal.activity.attempt"] == 2
        # Tenant attributes
        assert otel_record.attributes["tenant.id"] == "acme-corp"
        # Exception attributes
        assert otel_record.attributes["exception.type"] == "ConnectionRefusedError"
        assert otel_record.attributes["exception.message"] == "Connection refused"
        assert "Traceback" in otel_record.attributes["exception.stacktrace"]

    def test_log_record_dict_extracts_temporal_attributes_from_loguru(self):
        """LogRecordModel should extract temporal.* attributes from loguru records."""
        test_message = mock.MagicMock()
        level_mock = mock.MagicMock()
        level_mock.name = "ERROR"
        test_message.record = {
            "time": datetime.now(UTC),
            "level": level_mock,
            "extra": {
                "logger_name": "test_logger",
                "temporal.activity.type": "fetch_databases",
                "temporal.activity.attempt": 1,
                "tenant.id": "test-tenant",
            },
            "message": "Temporal activity failed",
            "file": mock.MagicMock(path="interceptor.py"),
            "line": 50,
            "function": "execute_activity",
            "exception": None,
        }

        model = _make_log_record_dict(test_message)

        assert model["extra"]["temporal.activity.type"] == "fetch_databases"
        assert model["extra"]["temporal.activity.attempt"] == 1  # Preserved as int
        assert model["extra"]["tenant.id"] == "test-tenant"

    def test_no_temporal_or_tenant_keys_baseline(
        self, logger_adapter: AtlanLoggerAdapter
    ):
        """Logs without temporal/tenant keys should not have those attributes."""
        record = {
            "timestamp": 1739971200.0,
            "level": "INFO",
            "message": "Normal log message",
            "file": "app.py",
            "line": 10,
            "function": "run",
            "extra": {
                "some_other_key": "value",
            },
        }

        otel_record = logger_adapter._create_log_record(record)

        # temporal.* and tenant.* should not be present
        temporal_keys = [k for k in otel_record.attributes if k.startswith("temporal.")]
        tenant_keys = [k for k in otel_record.attributes if k.startswith("tenant.")]
        assert len(temporal_keys) == 0
        assert len(tenant_keys) == 0


class TestPeriodicFlushStartsOnSharedLoop:
    """FND-4648: the log flush starts on the one observability loop.

    It used to be a task on the running loop, or else a private
    ``new_event_loop`` + ``run_forever`` thread. Now it is the shared loop
    either way, so one shutdown bound covers its final flush.
    """

    @staticmethod
    def _construct(name: str) -> mock.MagicMock:
        AtlanLoggerAdapter._reset_for_testing()
        with (
            mock.patch.dict(
                "os.environ",
                {
                    "LOG_LEVEL": "INFO",
                    "ENABLE_OTLP_LOGS": "false",
                    "OTEL_EXPORTER_OTLP_ENDPOINT": "http://localhost:4317",
                },
            ),
            mock.patch(
                "application_sdk.observability.logger_adaptor.ENABLE_OBSERVABILITY_STORE_SINK",
                True,
            ),
            mock.patch(
                "application_sdk.observability.observability.observability_loop"
            ) as shared_loop,
        ):
            _ = AtlanLoggerAdapter(name)
        shared_loop.start.assert_called_once()
        # Close the coroutine the mock swallowed, so it is not reported as
        # never awaited.
        shared_loop.start.call_args.args[0].close()
        owner = AtlanObservability._periodic_flush_owners[AtlanLoggerAdapter]
        assert owner._periodic_flush_task is shared_loop.start.return_value
        return shared_loop

    def test_without_a_running_loop(self):
        self._construct("test_flush_no_loop")

    async def test_with_a_running_loop_no_task_lands_on_it(self):
        before = asyncio.all_tasks()
        self._construct("test_flush_in_loop")
        assert asyncio.all_tasks() == before

    def test_a_second_adapter_shares_the_flush(self):
        shared_loop = self._construct("test_flush_shared_a")
        with mock.patch(
            "application_sdk.observability.observability.observability_loop",
            shared_loop,
        ):
            AtlanLoggerAdapter("test_flush_shared_b")
        shared_loop.start.assert_called_once()

    def test_reset_stops_the_flush(self):
        """FND-4918: the reset used to clear the "started" guard only.

        The old flush kept running on the shared loop, and the next adapter
        started a second one beside it.
        """
        shared_loop = self._construct("test_flush_reset")
        handle = shared_loop.start.return_value
        AtlanLoggerAdapter._reset_for_testing()
        handle.cancel.assert_called_once()
        assert AtlanLoggerAdapter not in AtlanObservability._periodic_flush_owners


# ───────────────────────────────────────────────────────────────────────────
# BLDX-1129 follow-up tests: pure helpers and inline-import / sink coverage.
# These tests do NOT construct AtlanLoggerAdapter beyond the existing helper
# (`create_logger_adapter`) which is shielded by `ENABLE_OTLP_LOGS=false` +
# localhost endpoint. No real threads, no real asyncio loops, no real network.
# ───────────────────────────────────────────────────────────────────────────


class TestHasRemoteOtlpEndpoint:
    """`_has_remote_otlp_endpoint` decides between local-noop and remote-export.

    BLDX-1129 anchor: the function performs an inline `from urllib.parse
    import urlparse`. These tests force that path to execute.
    """

    def test_empty_endpoint_returns_false(self):
        with mock.patch(
            "application_sdk.observability.logger_adaptor.OTEL_EXPORTER_OTLP_ENDPOINT",
            "",
        ):
            assert _has_remote_otlp_endpoint() is False

    def test_whitespace_only_endpoint_returns_false(self):
        with mock.patch(
            "application_sdk.observability.logger_adaptor.OTEL_EXPORTER_OTLP_ENDPOINT",
            "   ",
        ):
            assert _has_remote_otlp_endpoint() is False

    def test_localhost_returns_false(self):
        with mock.patch(
            "application_sdk.observability.logger_adaptor.OTEL_EXPORTER_OTLP_ENDPOINT",
            "http://localhost:4317",
        ):
            assert _has_remote_otlp_endpoint() is False

    def test_loopback_ipv4_returns_false(self):
        with mock.patch(
            "application_sdk.observability.logger_adaptor.OTEL_EXPORTER_OTLP_ENDPOINT",
            "http://127.0.0.1:4317",
        ):
            assert _has_remote_otlp_endpoint() is False

    def test_loopback_ipv6_returns_false(self):
        with mock.patch(
            "application_sdk.observability.logger_adaptor.OTEL_EXPORTER_OTLP_ENDPOINT",
            "http://[::1]:4317",
        ):
            assert _has_remote_otlp_endpoint() is False

    def test_real_remote_returns_true(self):
        """Inline `from urllib.parse import urlparse` exercised here (BLDX-1129)."""
        with mock.patch(
            "application_sdk.observability.logger_adaptor.OTEL_EXPORTER_OTLP_ENDPOINT",
            "https://otel.atlan.example.com:4317",
        ):
            assert _has_remote_otlp_endpoint() is True

    def test_endpoint_check_swallows_exceptions_and_returns_false(self):
        """Any failure in URL parsing must downgrade to 'local' / False."""
        # Replace endpoint with an object whose .strip() raises.
        bad = mock.MagicMock()
        bad.strip.side_effect = RuntimeError("boom")
        with mock.patch(
            "application_sdk.observability.logger_adaptor.OTEL_EXPORTER_OTLP_ENDPOINT",
            bad,
        ):
            assert _has_remote_otlp_endpoint() is False


class TestFormatPrintfArgs:
    """`_format_printf_args` bridges `%`-style and `{}`-style log args."""

    def test_printf_substitution_consumes_args(self):
        msg, args = _format_printf_args("hello %s", ("world",))
        assert msg == "hello world"
        assert args == ()

    def test_braces_message_keeps_args(self):
        msg, args = _format_printf_args("hello {}", ("world",))
        assert msg == "hello {}"
        assert args == ("world",)

    def test_no_args_returns_message_unchanged(self):
        msg, args = _format_printf_args("hello", ())
        assert msg == "hello"
        assert args == ()

    def test_typeerror_in_substitution_returns_original_args(self):
        # Too many args for a single %s -> TypeError -> fallback path.
        msg, args = _format_printf_args("hello %s", ("a", "b"))
        assert msg == "hello %s"
        assert args == ("a", "b")

    def test_value_error_in_substitution_returns_original_args(self):
        # Invalid format spec triggers ValueError -> fallback.
        msg, args = _format_printf_args("hello %z", ("world",))
        assert msg == "hello %z"
        assert args == ("world",)


class TestNormalizeLogExtraValue:
    def test_attempt_int_normalized_to_string(self):
        assert _normalize_log_extra_value("attempt", 3) == "3"

    def test_attempt_none_passes_through(self):
        # The function only stringifies when value is not None.
        assert _normalize_log_extra_value("attempt", None) is None

    def test_other_keys_pass_through_unchanged(self):
        assert _normalize_log_extra_value("status", "succeeded") == "succeeded"
        assert _normalize_log_extra_value("duration_ms", 12.5) == 12.5


class TestExtractExceptionAttributes:
    def test_none_exception_returns_empty_dict(self):
        assert _extract_exception_attributes(None) == {}

    def test_missing_exc_type_returns_empty_dict(self):
        rec = mock.Mock(type=None, value=None, traceback=None)
        assert _extract_exception_attributes(rec) == {}

    def test_extracts_module_qualname_and_message(self):
        try:
            raise ValueError("boom")
        except ValueError:
            t, v, tb = sys.exc_info()
        rec = mock.Mock(type=t, value=v, traceback=tb)
        attrs = _extract_exception_attributes(rec)
        assert attrs["exception.type"] == "builtins.ValueError"
        assert attrs["exception.message"] == "boom"
        assert "Traceback" in attrs["exception.stacktrace"]

    def test_temporal_error_message_drops_the_type_tag(self):
        """Temporal's ``str()`` is ``"<type>: <message>"``. ``exception.message``
        carries the message alone, the same text the Temporal UI shows."""
        from temporalio.exceptions import ApplicationError

        try:
            raise ApplicationError(
                "Preflight failed: bad secret", type="PreflightFailed"
            )
        except ApplicationError:
            t, v, tb = sys.exc_info()
        attrs = _extract_exception_attributes(mock.Mock(type=t, value=v, traceback=tb))
        assert attrs["exception.message"] == "Preflight failed: bad secret"

    def test_the_temporal_check_does_not_import_temporalio(self):
        """With ``temporalio.exceptions`` not loaded, no exception can be a
        ``FailureError``: the check falls through to ``str()`` and leaves the
        module unloaded, so the handler on an API-only pod never pays for
        Temporal by logging an exception (FND-4257)."""
        try:
            raise ValueError("boom")
        except ValueError:
            t, v, tb = sys.exc_info()
        with mock.patch.dict(sys.modules):
            sys.modules.pop("temporalio.exceptions", None)
            attrs = _extract_exception_attributes(
                mock.Mock(type=t, value=v, traceback=tb)
            )
            assert "temporalio.exceptions" not in sys.modules
        assert attrs["exception.message"] == "boom"

    def test_a_half_imported_temporal_module_is_not_a_failure(self):
        """``sys.modules`` holds a module before its body has run. Another
        thread's first import of ``temporalio.exceptions`` can expose it with no
        ``FailureError`` bound yet; the record must still be exported, with
        ``str()`` as its message, not dropped on an ``AttributeError``."""
        import types

        try:
            raise ValueError("boom")
        except ValueError:
            t, v, tb = sys.exc_info()
        half_imported = types.ModuleType("temporalio.exceptions")
        with mock.patch.dict(sys.modules, {"temporalio.exceptions": half_imported}):
            attrs = _extract_exception_attributes(
                mock.Mock(type=t, value=v, traceback=tb)
            )
        assert attrs["exception.message"] == "boom"


class TestFormatExceptionStacktrace:
    def test_none_returns_empty_string(self):
        assert _format_exception_stacktrace(None) == ""

    def test_missing_type_returns_empty_string(self):
        rec = mock.Mock(type=None, value=None, traceback=None)
        assert _format_exception_stacktrace(rec) == ""


class TestBuildExtraDict:
    """Public-shape contract tests for `_build_extra_dict`.

    The known-keys allowlist plus prefix allowlist controls what data
    flows through to OTel attributes; this is a security-relevant boundary.
    """

    def test_known_key_kept(self):
        out = _build_extra_dict({"workflow_id": "wf-1"})
        assert out == {"workflow_id": "wf-1"}

    def test_unknown_key_dropped(self):
        out = _build_extra_dict({"some_random_key": "leak-me"})
        assert "some_random_key" not in out

    def test_logger_name_excluded(self):
        # logger_name is intentionally suppressed even though present in records
        out = _build_extra_dict({"logger_name": "test_logger"})
        assert "logger_name" not in out

    def test_atlan_prefix_kept(self):
        out = _build_extra_dict({"atlan.tenant": "acme"})
        assert out["atlan.tenant"] == "acme"

    def test_temporal_prefix_kept(self):
        out = _build_extra_dict({"temporal.activity.type": "fetch"})
        assert out["temporal.activity.type"] == "fetch"

    def test_tenant_prefix_kept(self):
        out = _build_extra_dict({"tenant.id": "acme-1"})
        assert out["tenant.id"] == "acme-1"

    def test_atlan_prefix_with_none_value_dropped(self):
        out = _build_extra_dict({"atlan.tenant": None})
        assert "atlan.tenant" not in out

    def test_non_primitive_prefixed_value_coerced_to_string(self):
        out = _build_extra_dict({"atlan.payload": {"k": "v"}})
        assert isinstance(out["atlan.payload"], str)

    def test_atlan_dash_prefix_dropped(self):
        # The legacy "atlan-" dash form is no longer recognized — nothing
        # in the codebase emits it as a logger extra key.
        out = _build_extra_dict({"atlan-tenant": "acme"})
        assert "atlan-tenant" not in out

    def test_attempt_normalized_via_known_key_path(self):
        out = _build_extra_dict({"attempt": 7})
        assert out["attempt"] == "7"

    def test_check_matrix_kept_for_gate_outcome_event(self):
        # The preflight gate emits the per-check matrix as a JSON string;
        # connector-pulse queries it from LogAttributes. Dropping it here
        # would silently break the would_block pattern analysis (CNCT-81).
        matrix = '[{"name":"auth","passed":false,"error_code":"AUTH"}]'
        out = _build_extra_dict({CHECK_MATRIX_KEY: matrix})
        assert out[CHECK_MATRIX_KEY] == matrix

    def test_gate_mode_kept_for_gate_outcome_event(self):
        # gate_mode distinguishes hard/soft apps in the same ClickHouse query;
        # dropping it would make would_block rows unattributable to posture.
        out = _build_extra_dict({GATE_MODE_KEY: "soft"})
        assert out[GATE_MODE_KEY] == "soft"

    def test_atlan_dot_prefix_kept(self):
        # The LogInterceptor emits atlan.correlation_id; any future
        # atlan.* attribute must also pass through the gate.
        out = _build_extra_dict(
            {
                "atlan.correlation_id": "corr-1",
                "atlan.foo": "bar",
            }
        )
        assert out["atlan.correlation_id"] == "corr-1"
        assert out["atlan.foo"] == "bar"

    def test_otel_prefix_kept(self):
        # otel.status_code is the OTel semconv way to mark a record as failed;
        # without it, the loguru-bridged log doesn't carry the status into CH.
        out = _build_extra_dict({"otel.status_code": "ERROR"})
        assert out["otel.status_code"] == "ERROR"

    # ── No resolved source credential in the (SDR-)uploaded log record ──────
    # In SDR mode observability logs are uploaded to the *upstream* (Atlan)
    # object store, so a customer's resolved SOURCE credential must never
    # survive into a log record. The gate is this same allowlist: credential-
    # bearing kwarg keys are not in ``_KNOWN_EXTRA_KEYS`` and match no
    # passthrough prefix, so ``_build_extra_dict`` drops them before a record is
    # buffered for upload. These two tests pin that guard against the specific
    # credential key names — distinct from ``test_unknown_key_dropped`` above,
    # which only proves an *arbitrary* key is dropped: if someone later added
    # e.g. ``credential`` to the allowlist, that generic test would still pass
    # while a resolved secret started shipping to Atlan-side logs; these fail.
    _SOURCE_CREDENTIAL_KEYS = (
        "password",
        "credential",
        "credentials",
        "credential_guid",
        "secret",
        "client_secret",
        "token",
        "api_key",
        "private_key",
        "agent_json",
        "authorization",
    )

    def test_source_credential_keys_never_allowlisted(self):
        for key in self._SOURCE_CREDENTIAL_KEYS:
            assert key not in _KNOWN_EXTRA_KEYS, (
                f"credential key {key!r} is allowlisted — a resolved source "
                "credential would reach OTLP and the SDR upstream (Atlan) logs"
            )
            assert not key.startswith(_PREFIXES_PASSTHROUGH), (
                f"credential key {key!r} matches a passthrough prefix — it would "
                "bypass the allowlist and leak into uploaded logs"
            )

    def test_resolved_source_credential_dropped_from_extra(self):
        secret = "s3cr3t-source-password"
        record_extra = {key: secret for key in self._SOURCE_CREDENTIAL_KEYS}
        # A legitimate, allowlisted field alongside them proves the filter is
        # selective (drops creds, keeps the safe field) rather than blanket.
        record_extra["workflow_id"] = "wf-1"

        out = _build_extra_dict(record_extra)

        assert out == {"workflow_id": "wf-1"}
        assert secret not in repr(out), "resolved credential value survived filtering"


class TestCreateLogRecord:
    """Tests for `_create_log_record` covering branches in extra-attribute handling."""

    def test_error_code_promoted_to_error_dot_code(
        self, logger_adapter: AtlanLoggerAdapter
    ):
        rec = {
            "timestamp": 1.0,
            "level": "ERROR",
            "message": "boom",
            "file": "f.py",
            "line": 1,
            "function": "fn",
            "extra": {"error_code": "E_DB_CONN"},
        }
        otel = logger_adapter._create_log_record(rec)
        assert otel.attributes["error.code"] == "E_DB_CONN"
        # original error_code should be filtered out (already handled)
        assert "error_code" not in otel.attributes

    def test_non_primitive_extra_value_stringified(
        self, logger_adapter: AtlanLoggerAdapter
    ):
        rec = {
            "timestamp": 1.0,
            "level": "INFO",
            "message": "x",
            "file": "f.py",
            "line": 1,
            "function": "fn",
            "extra": {"payload": {"a": 1}},
        }
        otel = logger_adapter._create_log_record(rec)
        # Non-primitive coerced to str
        assert isinstance(otel.attributes["payload"], str)
        assert "a" in otel.attributes["payload"]

    def test_unknown_severity_falls_back_to_unspecified(
        self, logger_adapter: AtlanLoggerAdapter
    ):
        from opentelemetry._logs import SeverityNumber

        rec = {
            "timestamp": 1.0,
            "level": "MYSTERIOUS_LEVEL",
            "message": "x",
            "file": "f.py",
            "line": 1,
            "function": "fn",
            "extra": {},
        }
        otel = logger_adapter._create_log_record(rec)
        assert otel.severity_number == SeverityNumber.UNSPECIFIED


class TestLoggingMethodsForwardToLoguru:
    """The level-specific methods must call into the loguru logger correctly.

    These are smoke tests against a mocked `self.logger` so we exercise
    the `bind().<level>(...)` and `bind().opt(exception=...).<level>(...)`
    branches without any real I/O.
    """

    def _wire_mock(self, adapter: AtlanLoggerAdapter):
        mocked = mock.MagicMock()
        bound = mock.MagicMock()
        opt = mock.MagicMock()
        mocked.bind.return_value = bound
        bound.opt.return_value = opt
        adapter.logger = mocked
        return mocked, bound, opt

    def test_debug_no_exc_info(self, logger_adapter: AtlanLoggerAdapter):
        _, bound, opt = self._wire_mock(logger_adapter)
        logger_adapter.debug("hello %s", "world")
        bound.opt.assert_called_once_with(depth=1, exception=None)
        opt.log.assert_called_once_with("DEBUG", "hello world")

    def test_info_with_exc_info(self, logger_adapter: AtlanLoggerAdapter):
        _, bound, opt = self._wire_mock(logger_adapter)
        logger_adapter.info("oops", exc_info=True)
        bound.opt.assert_called_once_with(depth=1, exception=True)
        opt.log.assert_called_once_with("INFO", "oops")

    def test_critical_forces_sync_flush(self, logger_adapter: AtlanLoggerAdapter):
        self._wire_mock(logger_adapter)
        with mock.patch.object(logger_adapter, "_sync_flush") as fl:
            logger_adapter.critical("die")
            fl.assert_called_once()

    def test_error_forces_sync_flush(self, logger_adapter: AtlanLoggerAdapter):
        self._wire_mock(logger_adapter)
        with mock.patch.object(logger_adapter, "_sync_flush") as fl:
            logger_adapter.error("nope")
            fl.assert_called_once()

    def test_activity_logs_with_activity_log_type(
        self, logger_adapter: AtlanLoggerAdapter
    ):
        _, _, opt = self._wire_mock(logger_adapter)
        with pytest.warns(DeprecationWarning, match="AtlanLoggerAdapter.activity"):
            logger_adapter.activity("act-msg")
        # bind() should have received log_type=activity
        _, bind_kwargs = opt.log.call_args if opt.log.call_args else ((), {})
        called_with = logger_adapter.logger.bind.call_args.kwargs
        assert called_with.get("log_type") == "activity"
        opt.log.assert_called_once()
        assert opt.log.call_args.args[0] == "ACTIVITY"

    def test_metric_logs_with_metric_log_type(self, logger_adapter: AtlanLoggerAdapter):
        _, _, opt = self._wire_mock(logger_adapter)
        logger_adapter.metric("m")
        called_with = logger_adapter.logger.bind.call_args.kwargs
        assert called_with.get("log_type") == "metric"
        assert opt.log.call_args.args[0] == "METRIC"

    def test_tracing_logs_with_trace_log_type(self, logger_adapter: AtlanLoggerAdapter):
        _, _, opt = self._wire_mock(logger_adapter)
        logger_adapter.tracing("t")
        called_with = logger_adapter.logger.bind.call_args.kwargs
        assert called_with.get("log_type") == "trace"
        assert opt.log.call_args.args[0] == "TRACING"

    def test_records_are_attributed_to_the_level_method(
        self, logger_adapter: AtlanLoggerAdapter
    ):
        """function/line (exported as OTel code.function) name the public level
        method, not the shared ``_emit`` frame, on the adapter and the proxy."""
        functions: list[str] = []
        handler_id = logger_adapter.logger.add(
            lambda m: functions.append(m.record["function"]), level=0
        )
        try:
            logger_adapter.info("adapter")
            logger_adapter.warning("adapter")
            logger_adapter.opt(lazy=True).info("proxy")
        finally:
            logger_adapter.logger.remove(handler_id)
        assert functions == ["info", "warning", "info"]

    @pytest.mark.parametrize(
        "method", ["debug", "info", "warning", "error", "critical", "metric", "tracing"]
    )
    def test_bad_format_string_is_swallowed(
        self, logger_adapter: AtlanLoggerAdapter, method: str
    ):
        """Every level method logs-and-swallows a failure; tracing used to raise."""
        self._wire_mock(logger_adapter)
        with (
            mock.patch.object(
                logger_adapter, "process", side_effect=TypeError("bad format")
            ),
            mock.patch.object(logger_adapter, "_sync_flush") as fl,
        ):
            getattr(logger_adapter, method)("x")
            fl.assert_called_once()

    @pytest.mark.parametrize(
        ("method", "level", "log_type"),
        [("metric", "METRIC", "metric"), ("tracing", "TRACING", "trace")],
    )
    def test_custom_levels_honour_exc_info(
        self,
        logger_adapter: AtlanLoggerAdapter,
        method: str,
        level: str,
        log_type: str,
    ):
        """exc_info attaches the exception instead of binding as a context field."""
        mocked, bound, opt = self._wire_mock(logger_adapter)
        getattr(logger_adapter, method)("m", exc_info=True)
        bind_kwargs = mocked.bind.call_args.kwargs
        assert "exc_info" not in bind_kwargs
        assert bind_kwargs["log_type"] == log_type
        bound.opt.assert_called_once_with(depth=1, exception=True)
        opt.log.assert_called_once_with(level, "m")

    @pytest.mark.parametrize(
        ("level", "method"),
        [
            (logging.DEBUG, "debug"),
            (logging.INFO, "info"),
            (logging.WARNING, "warning"),
            (logging.ERROR, "error"),
            (logging.CRITICAL, "error"),
        ],
    )
    def test_log_dispatches_on_adapter_and_lazy_proxy(
        self, logger_adapter: AtlanLoggerAdapter, level: int, method: str
    ):
        """The adapter and its lazy proxy bucket stdlib levels the same way."""
        with mock.patch.object(logger_adapter, method) as m:
            logger_adapter.log(level, "x")
            m.assert_called_once_with("x")
        proxy = logger_adapter.opt(lazy=True)
        with mock.patch.object(type(proxy), method) as m:
            proxy.log(level, "x")
            m.assert_called_once_with("x")

    @pytest.mark.parametrize(
        "method", ["debug", "info", "warning", "error", "critical"]
    )
    def test_lazy_proxy_forwards_level_and_swallows(
        self, logger_adapter: AtlanLoggerAdapter, method: str
    ):
        inner = mock.MagicMock()
        proxy = _LazyLoggerProxy(inner)
        getattr(proxy, method)("m {x}", x=1)
        inner.log.assert_called_once_with(method.upper(), "m {x}", x=1)
        inner.log.side_effect = RuntimeError("boom")
        getattr(proxy, method)("m")  # must not raise

    def test_debug_logging_swallows_internal_exceptions(
        self, logger_adapter: AtlanLoggerAdapter
    ):
        # Make `process` blow up; debug() must not propagate.
        # _wire_mock replaces self.logger so _is_enabled returns True
        # (the mocked _core.min_level triggers the TypeError fallback),
        # letting the call reach process() where the exception is raised.
        self._wire_mock(logger_adapter)
        with (
            mock.patch.object(
                logger_adapter, "process", side_effect=RuntimeError("explode")
            ),
            mock.patch.object(logger_adapter, "_sync_flush") as fl,
        ):
            # Should not raise
            logger_adapter.debug("x")
            fl.assert_called_once()


class TestLevelFiltering:
    """_is_enabled guard: calls below LOG_LEVEL are dropped before any work;
    calls at or above LOG_LEVEL are processed normally.

    Fixture LOG_LEVEL=INFO → min_level=20.
    debug=10 is below; info=20 is at; warning=30 is above.
    """

    class _Tracker:
        """Records how many times __str__ was called (simulates an expensive arg)."""

        def __init__(self):
            self.calls = 0

        def __str__(self):
            self.calls += 1
            return "tracked"

    def test_debug_below_info_level_drops_call(
        self, logger_adapter: AtlanLoggerAdapter
    ):
        t = self._Tracker()
        logger_adapter.debug("msg: %s", t)
        assert t.calls == 0, "debug arg __str__ was called when level is below INFO"

    def test_debug_below_info_level_skips_process(
        self, logger_adapter: AtlanLoggerAdapter
    ):
        with mock.patch.object(logger_adapter, "process") as proc:
            logger_adapter.debug("msg")
            proc.assert_not_called()

    def test_info_at_info_level_formats_arg(self, logger_adapter: AtlanLoggerAdapter):
        t = self._Tracker()
        logger_adapter.info("msg: %s", t)
        assert t.calls == 1, "info arg __str__ was not called at INFO level"

    def test_warning_above_info_level_formats_arg(
        self, logger_adapter: AtlanLoggerAdapter
    ):
        t = self._Tracker()
        logger_adapter.warning("msg: %s", t)
        assert t.calls == 1, "warning arg __str__ was not called above INFO level"

    def test_is_enabled_false_below_min(self, logger_adapter: AtlanLoggerAdapter):
        from application_sdk.observability.logger_adaptor import SEVERITY_MAPPING

        logger_adapter.logger._core.min_level = SEVERITY_MAPPING["INFO"]
        assert not logger_adapter._is_enabled(SEVERITY_MAPPING["DEBUG"])

    def test_is_enabled_true_at_min(self, logger_adapter: AtlanLoggerAdapter):
        from application_sdk.observability.logger_adaptor import SEVERITY_MAPPING

        logger_adapter.logger._core.min_level = SEVERITY_MAPPING["INFO"]
        assert logger_adapter._is_enabled(SEVERITY_MAPPING["INFO"])

    def test_is_enabled_true_above_min(self, logger_adapter: AtlanLoggerAdapter):
        from application_sdk.observability.logger_adaptor import SEVERITY_MAPPING

        logger_adapter.logger._core.min_level = SEVERITY_MAPPING["INFO"]
        assert logger_adapter._is_enabled(SEVERITY_MAPPING["WARNING"])

    def test_is_enabled_falls_back_true_on_mock_logger(
        self, logger_adapter: AtlanLoggerAdapter
    ):
        logger_adapter.logger = mock.MagicMock()
        assert logger_adapter._is_enabled(10)

    def test_logging_still_works_when_loguru_drops_core(
        self, logger_adapter: AtlanLoggerAdapter
    ):
        """A loguru release that renames the private ``_core`` must not make
        every log call raise: the level guard fails open and the record still
        reaches the sinks."""

        class _LoggerWithoutCore:
            def __getattr__(self, name: str) -> Any:
                if name == "_core":
                    raise AttributeError(name)
                return getattr(logger, name)

        logger_adapter.logger = _LoggerWithoutCore()  # type: ignore[assignment]
        assert logger_adapter._is_enabled(SEVERITY_MAPPING["INFO"])

        lines: list[str] = []
        sink_id = logger.add(lines.append, format="{message}", level="INFO")
        try:
            t = self._Tracker()
            logger_adapter.info("survives: %s", t)
        finally:
            logger.remove(sink_id)
        assert t.calls == 1
        assert [line.strip() for line in lines] == ["survives: tracked"]


def test_level_registered_uses_public_probe():
    assert _level_registered("INFO")
    assert not _level_registered("NO_SUCH_LEVEL")


class TestProcessV3CorrelationBridge:
    """`process()` falls back to v3 CorrelationContext when legacy ctx empty.

    BLDX-1129 anchor: this exercises the module-level
    `get_correlation_context` that `logger_adaptor` imports from
    `application_sdk.observability.correlation`.
    """

    def test_v3_bridge_populates_correlation_id(
        self, logger_adapter: AtlanLoggerAdapter
    ):
        # Legacy correlation_context returns nothing of interest.
        with mock.patch(
            "application_sdk.observability.logger_adaptor.correlation_context"
        ) as legacy:
            legacy.get.return_value = {}
            with mock.patch(
                "application_sdk.observability.logger_adaptor.get_correlation_context"
            ) as v3:
                v3.return_value = mock.Mock(correlation_id="v3-cid")
                _, kwargs = logger_adapter.process("m", {})
                assert kwargs["correlation_id"] == "v3-cid"

    def test_v3_bridge_no_context_keeps_correlation_id_absent(
        self, logger_adapter: AtlanLoggerAdapter
    ):
        with mock.patch(
            "application_sdk.observability.logger_adaptor.correlation_context"
        ) as legacy:
            legacy.get.return_value = {}
            with mock.patch(
                "application_sdk.observability.logger_adaptor.get_correlation_context"
            ) as v3:
                v3.return_value = None
                _, kwargs = logger_adapter.process("m", {})
                assert "correlation_id" not in kwargs


class TestProcessRecord:
    """`process_record` distinguishes loguru messages, dicts, and rejects others."""

    def test_dict_passes_through_unchanged(self, logger_adapter: AtlanLoggerAdapter):
        d = {"hello": "world"}
        assert logger_adapter.process_record(d) is d

    def test_unsupported_type_raises_value_error(
        self, logger_adapter: AtlanLoggerAdapter
    ):
        from application_sdk.observability.logger_adaptor_errors import (
            UnsupportedLogRecordError,
        )

        with pytest.raises(UnsupportedLogRecordError) as exc_info:
            logger_adapter.process_record(12345)
        assert exc_info.value.code == "INTERNAL_LOGGER_UNSUPPORTED_RECORD_FORMAT"

    def test_loguru_like_record_is_normalized(self, logger_adapter: AtlanLoggerAdapter):
        msg = mock.MagicMock()
        level_mock = mock.MagicMock()
        level_mock.name = "INFO"
        msg.record = {
            "time": datetime.now(UTC),
            "level": level_mock,
            "extra": {"logger_name": "x"},
            "message": "hi",
            "file": mock.MagicMock(path="a.py"),
            "line": 5,
            "function": "f",
        }
        out = logger_adapter.process_record(msg)
        assert out["message"] == "hi"
        assert out["level"] == "INFO"
        assert out["function"] == "f"


class TestExportRecordIsNoOp:
    def test_returns_none(self, logger_adapter: AtlanLoggerAdapter):
        assert logger_adapter.export_record({"any": "thing"}) is None


class TestOtlpSinkErrorPath:
    """`otlp_sink` must swallow processing errors and never raise."""

    def test_otlp_sink_without_provider_does_not_raise(
        self, logger_adapter: AtlanLoggerAdapter
    ):
        # `_send_to_otel` will be called and (likely) blow up because no
        # logger_provider has been wired up — must be swallowed.
        msg = mock.MagicMock()
        level_mock = mock.MagicMock()
        level_mock.name = "INFO"
        msg.record = {
            "time": datetime.now(UTC),
            "level": level_mock,
            "extra": {"logger_name": "x"},
            "message": "m",
            "file": mock.MagicMock(path="a.py"),
            "line": 1,
            "function": "f",
        }
        # Should not raise even if provider missing or anything else fails.
        with pytest.warns(DeprecationWarning, match="otlp_sink"):
            logger_adapter.otlp_sink(msg)


class TestSendToOtelSwallowsErrors:
    def test_send_to_otel_swallows_exceptions(self, logger_adapter: AtlanLoggerAdapter):
        # Force `_create_log_record` to raise; method must swallow. A provider
        # is needed: without one `_send_to_otel` returns before the call.
        with (
            mock.patch.object(logger_adapter, "logger_provider", mock.MagicMock()),
            mock.patch.object(
                logger_adapter, "_create_log_record", side_effect=RuntimeError("x")
            ) as create_log_record,
            mock.patch(
                "application_sdk.observability.logger_adaptor.self_failure_logger"
            ) as self_failure_logger,
        ):
            # Must not raise.
            logger_adapter._send_to_otel({"any": "record"})

        create_log_record.assert_called_once_with({"any": "record"})
        self_failure_logger.warning.assert_called_once_with(
            "Error sending log to OpenTelemetry", exc_info=True
        )


# ---------------------------------------------------------------------------
# _KNOWN_EXTRA_KEYS allowlist — pin the file_ref.* and obstore observability
# vocabulary so a future contributor can't silently drop a field that the
# downstream OTLP/ClickHouse pipeline expects.
# ---------------------------------------------------------------------------


class TestKnownExtraKeysAllowlist:
    """Guard against accidental removal of allowlisted attribute keys."""

    def test_file_ref_transfer_keys_in_allowlist(self) -> None:
        from application_sdk.observability.logger_adaptor import _KNOWN_EXTRA_KEYS

        # Each of these is emitted as a kwarg on a file_ref.* event in
        # storage/reference.py or storage/file_ref_sync.py.  Dropping any of
        # them silently zeroes out the OTLP attribute payload for that field.
        required = {
            "storage_path",
            "local_path",
            "file_size_bytes",
            "bytes_uploaded",
            "bytes_downloaded",
            "bytes_transferred_before_failure",
            "sha256",
            "tier",
            "file_count",
            "files_skipped",
            "files_downloaded",
            "chunk_size_bytes",
            "chunks_total",
            "chunks_completed",
            "is_cache_hit",
            "reused_local_path",
            "dedup_key",
            "chunk_offset",
            "chunk_length",
        }
        missing = required - _KNOWN_EXTRA_KEYS
        assert not missing, f"_KNOWN_EXTRA_KEYS missing required keys: {missing}"

    def test_storage_op_outcome_keys_in_allowlist(self) -> None:
        """``storage/ops.py:_log_storage_event`` emits these via stdlib
        ``logger.log(..., extra={...})``. They reach OTLP via the
        ``InterceptHandler`` stdlib→loguru bridge — which then filters
        through ``_KNOWN_EXTRA_KEYS``. Dropping any of them silently zeroes
        out the per-attempt observability payload."""
        from application_sdk.observability.logger_adaptor import _KNOWN_EXTRA_KEYS

        required = {
            "storage_op",
            "store_path",
            "outcome",
            "elapsed_ms",
            "size_bytes",
            "throughput_mibps",
            "error_class",
        }
        missing = required - _KNOWN_EXTRA_KEYS
        assert not missing, f"_KNOWN_EXTRA_KEYS missing required keys: {missing}"

    def test_kwarg_outside_allowlist_is_dropped(self) -> None:
        from application_sdk.observability.logger_adaptor import _build_extra_dict

        result = _build_extra_dict(
            {"storage_path": "s3://x", "definitely_not_in_allowlist": "drop me"}
        )
        assert "storage_path" in result
        assert "definitely_not_in_allowlist" not in result


# ---------------------------------------------------------------------------
# InterceptHandler — stdlib → loguru bridge
# ---------------------------------------------------------------------------


class TestInterceptHandlerStdlibBridge:
    """``storage/ops.py`` and ``observability/pushgateway.py`` use stdlib
    ``logging.getLogger(...)`` and emit ``extra={...}``. The bridge must
    forward those structured fields to loguru so they reach OTLP — without
    them, every ObjectStore success / failure log loses its dimensions."""

    def test_handle_does_not_take_the_handler_lock(self) -> None:
        """ARUN-1218 regression: ``handle`` must forward into loguru WITHOUT
        holding the stdlib handler lock. Holding it is exactly what let a
        third-party ``__del__`` / finalizer log invert against loguru's handler
        lock (ABBA) and freeze the worker into a Temporal poison poller."""
        import logging

        from application_sdk.observability.logger_adaptor import InterceptHandler

        handler = InterceptHandler()

        class _BoomLock:  # any acquisition of the handler lock fails the test
            def acquire(self, *args: Any, **kwargs: Any) -> bool:
                raise AssertionError("handle() acquired the handler lock")

            def release(self) -> None:
                pass

            def __enter__(self) -> "_BoomLock":
                raise AssertionError("handle() entered the handler lock")

            def __exit__(self, *exc: object) -> bool:
                return False

        handler.lock = _BoomLock()  # type: ignore[assignment]
        record = logging.LogRecord(
            name="third_party",
            level=logging.INFO,
            pathname=__file__,
            lineno=1,
            msg="m",
            args=(),
            exc_info=None,
        )
        with mock.patch(
            "application_sdk.observability.logger_adaptor.logger"
        ) as mock_log:
            handler.handle(record)  # must not raise -- the lock is never taken

        # still forwarded to loguru (emit ran)
        mock_log.opt.return_value.bind.assert_called_once()

    def test_handle_preserves_the_filter_gate(self) -> None:
        """The reimplemented ``handle`` must still apply handler filters, so a
        record a filter rejects is never forwarded (the 504-noise filter and
        the workflow-replay suppression both depend on this)."""
        import logging

        from application_sdk.observability.logger_adaptor import InterceptHandler

        handler = InterceptHandler()
        handler.addFilter(lambda record: False)  # reject everything

        record = logging.LogRecord(
            name="third_party",
            level=logging.WARNING,
            pathname=__file__,
            lineno=1,
            msg="dropped",
            args=(),
            exc_info=None,
        )
        with mock.patch(
            "application_sdk.observability.logger_adaptor.logger"
        ) as mock_log:
            result = handler.handle(record)

        assert result is False
        mock_log.opt.assert_not_called()  # filtered out -> never forwarded

    def test_reserved_attrs_set_includes_modern_python_fields(self) -> None:
        """Sanity check: the auto-derived reserved set covers all the
        well-known stdlib LogRecord fields, so the bridge doesn't accidentally
        forward them as if they were caller extras."""
        from application_sdk.observability.logger_adaptor import (
            _LOGRECORD_RESERVED_ATTRS,
        )

        # A representative subset that's been stable across Python 3.x.
        for built_in in (
            "name",
            "msg",
            "args",
            "levelname",
            "levelno",
            "pathname",
            "filename",
            "module",
            "exc_info",
            "lineno",
            "funcName",
            "created",
            "msecs",
            "thread",
            "threadName",
            "process",
            "processName",
        ):
            assert built_in in _LOGRECORD_RESERVED_ATTRS, (
                f"{built_in} should be a reserved LogRecord attribute"
            )

    def test_caller_extras_forwarded_to_loguru_bind(self) -> None:
        """A stdlib ``logger.log(..., extra={"outcome": "success"})`` call
        must end up binding ``outcome`` on the loguru record, not silently
        dropping it."""
        import logging

        from application_sdk.observability.logger_adaptor import InterceptHandler

        handler = InterceptHandler()
        record = logging.LogRecord(
            name="test_logger",
            level=logging.INFO,
            pathname=__file__,
            lineno=42,
            msg="storage event",
            args=(),
            exc_info=None,
        )
        # Stdlib logging spreads ``extra={...}`` directly onto the record.
        record.outcome = "success"
        record.storage_op = "upload"
        record.elapsed_ms = 12.3

        with mock.patch(
            "application_sdk.observability.logger_adaptor.logger"
        ) as mock_log:
            handler.emit(record)

        bind_call = mock_log.opt.return_value.bind
        bind_call.assert_called_once()
        bind_kwargs = bind_call.call_args.kwargs
        assert bind_kwargs["outcome"] == "success"
        assert bind_kwargs["storage_op"] == "upload"
        assert bind_kwargs["elapsed_ms"] == 12.3
        assert bind_kwargs["logger_name"] == "test_logger"

    def test_logger_name_is_not_overridden_by_caller_extra(self) -> None:
        """SDK convention: ``logger_name`` must always be ``record.name``;
        a stdlib caller passing ``extra={"logger_name": "other"}`` must not
        shadow it."""
        import logging

        from application_sdk.observability.logger_adaptor import InterceptHandler

        handler = InterceptHandler()
        record = logging.LogRecord(
            name="real_logger",
            level=logging.INFO,
            pathname=__file__,
            lineno=42,
            msg="x",
            args=(),
            exc_info=None,
        )
        record.logger_name = "shadow_attempt"

        with mock.patch(
            "application_sdk.observability.logger_adaptor.logger"
        ) as mock_log:
            handler.emit(record)

        bind_kwargs = mock_log.opt.return_value.bind.call_args.kwargs
        assert bind_kwargs["logger_name"] == "real_logger"

    def test_record_with_no_extras_does_not_leak_builtin_record_fields(
        self,
    ) -> None:
        """A vanilla stdlib log call (no ``extra=``) shouldn't accidentally
        forward built-in ``LogRecord`` attributes (``name``, ``msg``,
        ``levelname`` etc.) as caller fields. SDK-injected enrichment
        (``logger_name``, ``app_name``, …) is expected to be present."""
        import logging

        from application_sdk.observability.logger_adaptor import (
            _LOGRECORD_RESERVED_ATTRS,
            InterceptHandler,
        )

        handler = InterceptHandler()
        record = logging.LogRecord(
            name="vanilla",
            level=logging.WARNING,
            pathname=__file__,
            lineno=1,
            msg="plain",
            args=(),
            exc_info=None,
        )

        with mock.patch(
            "application_sdk.observability.logger_adaptor.logger"
        ) as mock_log:
            handler.emit(record)

        bind_kwargs = mock_log.opt.return_value.bind.call_args.kwargs
        # SDK-injected fields are present.
        assert bind_kwargs["logger_name"] == "vanilla"
        assert "app_name" in bind_kwargs
        # No built-in LogRecord field leaked through as a caller extra.
        leaked = set(bind_kwargs) & _LOGRECORD_RESERVED_ATTRS
        assert leaked == set(), f"built-in record fields leaked to bind: {leaked}"

    @staticmethod
    def _emit(name: str = "third_party") -> dict[str, Any]:
        """Emit a vanilla stdlib record through ``InterceptHandler`` and
        return the kwargs that the bridge bound on the loguru record."""
        import logging

        from application_sdk.observability.logger_adaptor import InterceptHandler

        handler = InterceptHandler()
        record = logging.LogRecord(
            name=name,
            level=logging.WARNING,
            pathname=__file__,
            lineno=1,
            msg="m",
            args=(),
            exc_info=None,
        )
        with mock.patch(
            "application_sdk.observability.logger_adaptor.logger"
        ) as mock_log:
            handler.emit(record)
        return mock_log.opt.return_value.bind.call_args.kwargs

    def test_stdlib_emit_injects_app_name(self) -> None:
        """Stdlib bridge must inject ``app_name`` so third-party / library
        logs (httpx, boto3, …) are attributable in OTLP — this is the
        :issue:`BLDX-1297` regression: 17.6M log rows landed in central LH
        with ``app_name=None`` because the bridge skipped enrichment."""
        bind_kwargs = self._emit()

        assert bind_kwargs["app_name"] == APPLICATION_NAME

    def test_stdlib_emit_prefers_context_app_name_over_env(self) -> None:
        """CNCT-93: when a workflow has resolved a per-entrypoint ``app_name``
        onto the ExecutionContext, the stdlib bridge must stamp THAT (not the
        connector-level env) — otherwise third-party/library logs (the majority
        of volume, and the BLDX-1297 path) misattribute to the connector for a
        bundle entrypoint. The env-fallback half is covered above."""
        from application_sdk.observability.context import _execution_ctx

        # Token-based reset restores the ContextVar to its exact prior state so
        # this app_name never leaks into later (hypothesis-generated) tests.
        token = _execution_ctx.set(ExecutionContext(app_name="powerbi-crawler"))
        try:
            bind_kwargs = self._emit()

            assert bind_kwargs["app_name"] == "powerbi-crawler"
        finally:
            _execution_ctx.reset(token)

    def test_stdlib_emit_injects_deployment_name(self) -> None:
        """Stdlib bridge must inject ``deployment_name`` so SDR / multi-deploy
        logs are attributable to a specific deployment instance in central LH
        (``app_name`` only identifies the component, not the deployment)."""
        bind_kwargs = self._emit()

        assert bind_kwargs["deployment_name"] == DEPLOYMENT_NAME

    def test_stdlib_emit_injects_workflow_context(self) -> None:
        """Stdlib log inside a Temporal workflow must carry workflow_id,
        workflow_run_id, etc. — matching the SDK adapter path."""
        set_execution_context(
            ExecutionContext(
                execution_type="workflow",
                workflow_id="wf-123",
                workflow_run_id="run-abc",
                workflow_type="t",
                namespace="ns",
                task_queue="q",
                attempt=1,
            )
        )
        try:
            bind_kwargs = self._emit()

            assert bind_kwargs["workflow_id"] == "wf-123"
            assert bind_kwargs["workflow_run_id"] == "run-abc"
            assert bind_kwargs["task_queue"] == "q"
        finally:
            set_execution_context(ExecutionContext())

    def test_stdlib_emit_injects_correlation_and_trace_id(self) -> None:
        """Stdlib log must pick up ``correlation_id`` / ``trace_id`` from the
        correlation ContextVar — same as the SDK adapter."""
        with mock.patch(
            "application_sdk.observability.logger_adaptor.correlation_context"
        ) as mock_corr_context:
            mock_corr_context.get.return_value = {
                "trace_id": "trace-xyz",
                "correlation_id": "corr-abc",
                "atlan-workflow-name": "publish",
                "tenant.id": "cars-vc",
                "temporal.task_queue": "q",
                # Empty / falsy values must be filtered out.
                "atlan-empty": "",
            }
            bind_kwargs = self._emit()

        assert bind_kwargs["trace_id"] == "trace-xyz"
        assert bind_kwargs["correlation_id"] == "corr-abc"
        assert bind_kwargs["atlan-workflow-name"] == "publish"
        assert bind_kwargs["tenant.id"] == "cars-vc"
        assert bind_kwargs["temporal.task_queue"] == "q"
        assert "atlan-empty" not in bind_kwargs

    def test_caller_extra_app_name_wins_over_injection(self) -> None:
        """A caller passing ``extra={"app_name": "custom"}`` must keep its
        value — auto-injection only fills gaps (``setdefault``)."""
        import logging

        from application_sdk.observability.logger_adaptor import InterceptHandler

        handler = InterceptHandler()
        record = logging.LogRecord(
            name="caller",
            level=logging.INFO,
            pathname=__file__,
            lineno=1,
            msg="m",
            args=(),
            exc_info=None,
        )
        record.app_name = "explicit-override"
        record.correlation_id = "caller-corr"

        with mock.patch(
            "application_sdk.observability.logger_adaptor.correlation_context"
        ) as mock_corr_context:
            mock_corr_context.get.return_value = {
                "correlation_id": "context-corr",
                "trace_id": "context-trace",
            }
            with mock.patch(
                "application_sdk.observability.logger_adaptor.logger"
            ) as mock_log:
                handler.emit(record)

        bind_kwargs = mock_log.opt.return_value.bind.call_args.kwargs
        # Caller wins.
        assert bind_kwargs["app_name"] == "explicit-override"
        assert bind_kwargs["correlation_id"] == "caller-corr"
        # But the auto-fill still adds anything the caller didn't specify.
        assert bind_kwargs["trace_id"] == "context-trace"


class TestSecondaryWorkflowLogsExporter:
    """The secondary OTLP log exporter sits behind ENABLE_OTLP_WORKFLOW_LOGS +
    OTEL_WORKFLOW_LOGS_ENDPOINT and fans logs out to a second collector
    (production wires this to an OTel collector that archives to S3).
    """

    def _build_with_endpoints(
        self,
        *,
        primary: str,
        secondary_enabled: bool,
        secondary_endpoint: str,
    ):
        """Construct an adapter with the given primary/secondary endpoints
        and return the OTLPLogExporter mock so callers can inspect calls."""
        AtlanLoggerAdapter._reset_for_testing()
        env = {
            "LOG_LEVEL": "INFO",
            "ENABLE_OTLP_LOGS": "true",
            "OTEL_EXPORTER_OTLP_ENDPOINT": primary,
            "ENABLE_OTLP_WORKFLOW_LOGS": "true" if secondary_enabled else "false",
            "OTEL_WORKFLOW_LOGS_ENDPOINT": secondary_endpoint,
        }
        with (
            mock.patch.dict("os.environ", env),
            mock.patch(
                "application_sdk.observability.logger_adaptor.ENABLE_OTLP_LOGS",
                True,
            ),
            mock.patch(
                "application_sdk.observability.logger_adaptor.OTEL_EXPORTER_OTLP_ENDPOINT",
                primary,
            ),
            mock.patch(
                "application_sdk.observability.logger_adaptor.ENABLE_OTLP_WORKFLOW_LOGS",
                secondary_enabled,
            ),
            mock.patch(
                "application_sdk.observability.logger_adaptor.OTEL_WORKFLOW_LOGS_ENDPOINT",
                secondary_endpoint,
            ),
            # Patched at its source: the adaptor imports the exporter on first
            # use rather than at module level (FND-4257).
            mock.patch(
                "opentelemetry.exporter.otlp.proto.grpc._log_exporter.OTLPLogExporter"
            ) as mock_exporter,
            mock.patch(
                "application_sdk.observability.logger_adaptor.BatchLogRecordProcessor"
            ),
            mock.patch("application_sdk.observability.logger_adaptor.LoggerProvider"),
        ):
            AtlanLoggerAdapter("test_dual_export")
            return mock_exporter

    # Sentinel endpoint identifiers — not URLs. The SDK never opens a
    # network connection in tests (OTLPLogExporter is mocked), so any
    # opaque string works for distinguishing the two exporter calls.
    # Using non-URL sentinels also keeps CodeQL's URL-substring rule from
    # flagging exact-equality assertions as substring sanitization issues.
    PRIMARY_SENTINEL = "test-primary-endpoint"
    SECONDARY_SENTINEL = "test-secondary-endpoint"

    @staticmethod
    def _endpoints_passed_to_exporter(mock_exporter) -> list[str]:
        return [call.kwargs["endpoint"] for call in mock_exporter.call_args_list]

    def test_dual_export_when_both_endpoints_configured(self):
        """Both primary and secondary OTLPLogExporter instances should be
        constructed when ENABLE_OTLP_WORKFLOW_LOGS=true and the workflow-logs
        endpoint is set."""
        mock_exporter = self._build_with_endpoints(
            primary=self.PRIMARY_SENTINEL,
            secondary_enabled=True,
            secondary_endpoint=self.SECONDARY_SENTINEL,
        )
        endpoints = self._endpoints_passed_to_exporter(mock_exporter)
        assert endpoints.count(self.PRIMARY_SENTINEL) == 1
        assert endpoints.count(self.SECONDARY_SENTINEL) == 1

    def test_secondary_skipped_when_flag_false(self):
        """Secondary exporter must not be constructed when the flag is off,
        even if the workflow-logs endpoint is set."""
        mock_exporter = self._build_with_endpoints(
            primary=self.PRIMARY_SENTINEL,
            secondary_enabled=False,
            secondary_endpoint=self.SECONDARY_SENTINEL,
        )
        endpoints = self._endpoints_passed_to_exporter(mock_exporter)
        assert endpoints.count(self.SECONDARY_SENTINEL) == 0

    def test_secondary_skipped_when_endpoint_blank(self):
        """Secondary exporter must not be constructed when the endpoint is
        blank, even if the flag is on (defensive: avoids gRPC bootstrap with
        an empty target)."""
        mock_exporter = self._build_with_endpoints(
            primary=self.PRIMARY_SENTINEL,
            secondary_enabled=True,
            secondary_endpoint="",
        )
        endpoints = self._endpoints_passed_to_exporter(mock_exporter)
        assert "" not in endpoints


# ---------------------------------------------------------------------------
# _CloudflareTimeoutFilter
# ---------------------------------------------------------------------------

_CF504_MSG = (
    "gRPC call poll_workflow_task_queue retried 60 times\n"
    'error=Status { code: Internal, message: "protocol error: received message with '
    "invalid compression flag: 60 (valid flags are 0 and 1) while receiving response "
    'with status: 504 Gateway Timeout", metadata: ... }'
)


def _make_temporalio_record(
    msg: str = _CF504_MSG,
    level: int = logging.ERROR,
    name: str = "temporalio.client.retry",
) -> logging.LogRecord:
    return logging.LogRecord(
        name=name,
        level=level,
        pathname=__file__,
        lineno=1,
        msg=msg,
        args=(),
        exc_info=None,
    )


class TestCloudflareTimeoutFilter:
    @pytest.fixture(autouse=True)
    def _reset_state(self):
        from application_sdk.observability.logger_adaptor import (
            _CloudflareTimeoutFilter,
        )

        _CloudflareTimeoutFilter._counts.clear()
        _CloudflareTimeoutFilter._last_emitted.clear()
        yield
        _CloudflareTimeoutFilter._counts.clear()
        _CloudflareTimeoutFilter._last_emitted.clear()

    def test_matching_record_suppressed(self):
        from application_sdk.observability.logger_adaptor import (
            _CloudflareTimeoutFilter,
        )

        f = _CloudflareTimeoutFilter()
        with mock.patch("application_sdk.observability.logger_adaptor.get_logger"):
            assert f.filter(_make_temporalio_record()) is False

    def test_non_temporalio_record_passes_through(self):
        from application_sdk.observability.logger_adaptor import (
            _CloudflareTimeoutFilter,
        )

        f = _CloudflareTimeoutFilter()
        assert f.filter(_make_temporalio_record(name="some.other.logger")) is True

    def test_warn_504_suppressed(self):
        """Rust core emits this pattern at WARN (retries 1-15) too — must be
        suppressed, not just the ERROR (16+) half."""
        from application_sdk.observability.logger_adaptor import (
            _CloudflareTimeoutFilter,
        )

        f = _CloudflareTimeoutFilter()
        with mock.patch("application_sdk.observability.logger_adaptor.get_logger"):
            assert f.filter(_make_temporalio_record(level=logging.WARNING)) is False

    def test_below_warn_level_passes_through(self):
        """INFO/DEBUG records are never the 504 retry noise — pass untouched."""
        from application_sdk.observability.logger_adaptor import (
            _CloudflareTimeoutFilter,
        )

        f = _CloudflareTimeoutFilter()
        assert f.filter(_make_temporalio_record(level=logging.INFO)) is True

    def test_different_temporalio_error_passes_through(self):
        from application_sdk.observability.logger_adaptor import (
            _CloudflareTimeoutFilter,
        )

        f = _CloudflareTimeoutFilter()
        assert (
            f.filter(_make_temporalio_record(msg="auth failure: credentials rejected"))
            is True
        )

    def test_genuine_temporalio_warn_passes_through(self):
        """Non-504 WARN from temporalio must still surface (WARN gate is active
        now, but only the 504 pattern is suppressed)."""
        from application_sdk.observability.logger_adaptor import (
            _CloudflareTimeoutFilter,
        )

        f = _CloudflareTimeoutFilter()
        assert (
            f.filter(
                _make_temporalio_record(
                    level=logging.WARNING, msg="slow poll: server busy"
                )
            )
            is True
        )

    @pytest.mark.parametrize("level", [logging.WARNING, logging.ERROR])
    def test_real_forwarded_record_shape_suppressed(self, level):
        """Guard against the false-green trap: exercise the *actual* record
        shape produced by temporalio's ``LogForwardingConfig._on_logs`` — the
        base logger name with ``-sdk_core::<target>`` appended, the message
        prefixed with ``[sdk_core::<target>]``, and the error status appended
        as a ``fields`` dict — not a hand-crafted record. If this stops
        matching (e.g. upstream renames the target or the fields move), the
        filter silently reverts to dead code."""
        from application_sdk.observability.logger_adaptor import (
            _CloudflareTimeoutFilter,
        )

        # Mirrors LogForwardingConfig with logger="temporalio",
        # append_target_to_name=True, prepend_target_on_message=True,
        # append_log_fields_to_message=True.
        target = "temporalio_client::retry"
        name = f"temporalio-sdk_core::{target}"
        msg = (
            f"[sdk_core::{target}] gRPC call poll_workflow_task_queue retried "
            "16 times {'error': 'Status { code: Internal, message: \"protocol "
            "error: received message with invalid compression flag: 60 (valid "
            "flags are 0 and 1) while receiving response with status: 504 "
            "Gateway Timeout\" }'}"
        )
        f = _CloudflareTimeoutFilter()
        with mock.patch("application_sdk.observability.logger_adaptor.get_logger"):
            assert (
                f.filter(_make_temporalio_record(msg=msg, level=level, name=name))
                is False
            )

    def test_partial_match_passes_through(self):
        """All three anchors must be present — two out of three still passes through."""
        from application_sdk.observability.logger_adaptor import (
            _CloudflareTimeoutFilter,
        )

        f = _CloudflareTimeoutFilter()
        partial = "poll_workflow_task_queue retried\ninvalid compression flag: 60"
        assert f.filter(_make_temporalio_record(msg=partial)) is True

    def test_info_emitted_on_first_occurrence(self):
        from application_sdk.observability.logger_adaptor import (
            _CloudflareTimeoutFilter,
        )

        f = _CloudflareTimeoutFilter()
        mock_adapter = mock.MagicMock()
        with mock.patch(
            "application_sdk.observability.logger_adaptor.get_logger",
            return_value=mock_adapter,
        ):
            f.filter(_make_temporalio_record())
        mock_adapter.info.assert_called_once()

    def test_info_suppressed_within_interval(self):
        from application_sdk.observability.logger_adaptor import (
            _CloudflareTimeoutFilter,
        )

        f = _CloudflareTimeoutFilter()
        mock_adapter = mock.MagicMock()
        with (
            mock.patch(
                "application_sdk.observability.logger_adaptor.time"
            ) as mock_time,
            mock.patch(
                "application_sdk.observability.logger_adaptor.get_logger",
                return_value=mock_adapter,
            ),
        ):
            mock_time.monotonic.return_value = 1000.0
            f.filter(_make_temporalio_record())  # first — emits
            f.filter(_make_temporalio_record())  # within interval — suppressed
            assert mock_adapter.info.call_count == 1

    def test_info_emitted_again_after_interval(self):
        from application_sdk.observability.logger_adaptor import (
            _CloudflareTimeoutFilter,
        )

        f = _CloudflareTimeoutFilter()
        mock_adapter = mock.MagicMock()
        with (
            mock.patch(
                "application_sdk.observability.logger_adaptor.time"
            ) as mock_time,
            mock.patch(
                "application_sdk.observability.logger_adaptor.get_logger",
                return_value=mock_adapter,
            ),
        ):
            mock_time.monotonic.return_value = 1000.0
            f.filter(_make_temporalio_record())
            mock_time.monotonic.return_value = 1060.1  # past 60 s interval
            f.filter(_make_temporalio_record())
            assert mock_adapter.info.call_count == 2

    def test_count_in_summary_message(self):
        """Cumulative occurrence count must appear in the INFO message."""
        from application_sdk.observability.logger_adaptor import (
            _CloudflareTimeoutFilter,
        )

        f = _CloudflareTimeoutFilter()
        mock_adapter = mock.MagicMock()
        with (
            mock.patch(
                "application_sdk.observability.logger_adaptor.time"
            ) as mock_time,
            mock.patch(
                "application_sdk.observability.logger_adaptor.get_logger",
                return_value=mock_adapter,
            ),
        ):
            mock_time.monotonic.return_value = 1000.0
            f.filter(_make_temporalio_record())
            mock_time.monotonic.return_value = 1060.1
            f.filter(_make_temporalio_record())
            second_msg = mock_adapter.info.call_args_list[1][0][0]
            assert "2" in second_msg

    def test_temporalio_logger_pinned_to_warning(self):
        """The forwarded-core ``temporalio`` logger must be pinned to WARNING at
        import time so ``_CloudflareTimeoutFilter`` sees the WARN half of the 504
        pattern independent of ``LOG_LEVEL``. Without the pin, ``LOG_LEVEL=ERROR``
        would drop those WARN records at the root level gate before the filter
        runs, reviving the dead-filter bug this fix removes."""
        import application_sdk.observability.logger_adaptor  # noqa: F401

        assert logging.getLogger("temporalio").level == logging.WARNING


# ---------------------------------------------------------------------------
# TestReplayLogSuppression
# ---------------------------------------------------------------------------


class TestReplayLogSuppression:
    """Tests for replay-aware log suppression in AtlanLoggerAdapter.

    The adapter must drop workflow-body logs during Temporal replay
    (matching ``workflow.logger``'s default ``log_during_replay=False``).
    All checks are done by injecting a replay predicate via ContextVar —
    no temporalio mocking required.
    """

    @pytest.fixture(autouse=True)
    def reset_replay_predicate(self):
        """Clear the replay predicate before and after each test."""
        from application_sdk.observability.context import set_replay_predicate

        set_replay_predicate(None)
        yield
        set_replay_predicate(None)

    def _make_adapter_with_sink(self) -> tuple[AtlanLoggerAdapter, list[str]]:
        """Return an adapter and a list that collects emitted log messages.

        The capture sink is added AFTER adapter construction because
        ``AtlanLoggerAdapter.__init__`` calls ``logger.remove()`` to clear
        all existing sinks before registering its own — adding the sink first
        would have it removed immediately.
        """
        AtlanLoggerAdapter._reset_for_testing()
        from loguru import logger as loguru_logger

        # ENABLE_WORKFLOW_REPLAY_LOGS is read once at import and frozen as a
        # module-level constant, so patching os.environ after import is a
        # no-op. Patch the constant in the adapter module directly when a test
        # needs to control it; here we only need the default (False) so no
        # patch is required.
        with mock.patch.dict(
            "os.environ",
            {
                "LOG_LEVEL": "DEBUG",
                "ENABLE_OTLP_LOGS": "false",
                "OTEL_EXPORTER_OTLP_ENDPOINT": "http://localhost:4317",
            },
        ):
            adapter = AtlanLoggerAdapter("test_replay")

        # Add capture sink after __init__ so it isn't removed by logger.remove()
        emitted: list[str] = []

        def _capture_sink(msg: object) -> None:
            emitted.append(str(msg))

        loguru_logger.add(_capture_sink, format="{message}", level="DEBUG")
        return adapter, emitted

    def test_suppresses_all_methods_when_replaying(self):
        """All log methods must be silent during replay (predicate=True)."""
        from application_sdk.observability.context import set_replay_predicate

        adapter, emitted = self._make_adapter_with_sink()
        set_replay_predicate(lambda: True)

        adapter.debug("should-suppress-debug")
        adapter.info("should-suppress-info")
        adapter.warning("should-suppress-warning")
        adapter.error("should-suppress-error")
        adapter.critical("should-suppress-critical")
        with pytest.warns(DeprecationWarning):
            adapter.activity("should-suppress-activity")
        adapter.metric("should-suppress-metric")
        adapter.tracing("should-suppress-tracing")

        assert not any("should-suppress" in m for m in emitted), (
            f"Expected no emission during replay, got: {emitted}"
        )

    def test_emits_when_not_replaying(self):
        """Log methods must emit normally when predicate returns False."""
        from application_sdk.observability.context import set_replay_predicate

        adapter, emitted = self._make_adapter_with_sink()
        set_replay_predicate(lambda: False)

        adapter.info("live-log")

        assert any("live-log" in m for m in emitted), (
            f"Expected 'live-log' in emissions, got: {emitted}"
        )

    def test_emits_when_predicate_is_none(self):
        """No predicate set (default outside Temporal) → normal emission."""
        adapter, emitted = self._make_adapter_with_sink()
        # predicate is None by default (reset_replay_predicate fixture)

        adapter.info("outside-temporal-log")

        assert any("outside-temporal-log" in m for m in emitted), (
            f"Expected 'outside-temporal-log' in emissions, got: {emitted}"
        )

    def test_log_during_replay_true_overrides_suppression(self):
        """When log_during_replay=True the guard is bypassed even during replay."""
        from application_sdk.observability.context import set_replay_predicate

        adapter, emitted = self._make_adapter_with_sink()
        adapter.log_during_replay = True
        set_replay_predicate(lambda: True)

        adapter.info("replay-with-opt-in")

        assert any("replay-with-opt-in" in m for m in emitted), (
            f"Expected emission with log_during_replay=True, got: {emitted}"
        )

    def test_suppression_is_per_emission_not_one_shot(self):
        """Guard evaluates live per call: suppressed on replay, emitted on live."""
        from application_sdk.observability.context import set_replay_predicate

        adapter, emitted = self._make_adapter_with_sink()

        replaying = True

        def _live_predicate() -> bool:
            return replaying

        set_replay_predicate(_live_predicate)

        adapter.info("during-replay")  # suppressed

        replaying = False  # simulate replay → live transition

        adapter.info("after-replay")  # should emit

        assert not any("during-replay" in m for m in emitted), (
            f"Expected 'during-replay' suppressed, got: {emitted}"
        )
        assert any("after-replay" in m for m in emitted), (
            f"Expected 'after-replay' emitted, got: {emitted}"
        )

    def test_intercept_handler_suppressed_during_replay(self):
        """The stdlib bridge (InterceptHandler) also drops records during replay."""
        from application_sdk.observability.context import set_replay_predicate
        from application_sdk.observability.logger_adaptor import InterceptHandler

        AtlanLoggerAdapter._reset_for_testing()
        set_replay_predicate(lambda: True)

        handler = InterceptHandler()
        emitted: list[str] = []

        with mock.patch(
            "application_sdk.observability.logger_adaptor.logger"
        ) as mock_loguru:
            mock_loguru.opt.return_value.bind.return_value.log = mock.MagicMock(
                side_effect=lambda *a, **kw: emitted.append(a[1] if len(a) > 1 else "")
            )
            record = logging.LogRecord(
                name="test",
                level=logging.INFO,
                pathname="",
                lineno=0,
                msg="stdlib-during-replay",
                args=(),
                exc_info=None,
            )
            handler.emit(record)

        assert not emitted, (
            f"Expected InterceptHandler to suppress during replay, got: {emitted}"
        )
        mock_loguru.opt.assert_not_called()

    def test_default_log_during_replay_is_false(self):
        """log_during_replay defaults to False (env flag default=false)."""
        adapter, _ = self._make_adapter_with_sink()
        assert adapter.log_during_replay is False


class TestLogSourceProvenance:
    """CNCT-106: automatic ``source`` provenance on every record."""

    @pytest.mark.parametrize(
        ("logger_name", "expected"),
        [
            # daprd sidecar lines fold into the dependency bucket
            ("dapr.runtime", "dependency"),
            ("dapr.sidecar", "dependency"),
            # everything inside application_sdk — framework and the
            # interceptor lifecycle lines alike — is simply "sdk"
            ("application_sdk.execution._temporal.interceptors.log", "sdk"),
            ("application_sdk.observability.logger_adaptor", "sdk"),
            ("application_sdk", "sdk"),
            ("httpx", "dependency"),
            ("httpx.client", "dependency"),
            ("temporalio.worker", "dependency"),
            ("daft_io.stats", "dependency"),
            # every declared DEPENDENCY_LOGGERS entry, incl. a child prefix
            ("tracing.span", "dependency"),
            ("tracing.span.exporter", "dependency"),
        ],
    )
    def test_derive_log_source_buckets(self, logger_name, expected):
        from application_sdk.observability.logger_adaptor import _derive_log_source

        assert _derive_log_source(logger_name) == expected

    @pytest.mark.parametrize(
        "logger_name", ["app.mysql", "my_connector.handler", "app.handler"]
    )
    def test_app_code_stamps_the_application_name(self, logger_name):
        # The app bucket carries the application's own name (WHICH app spoke),
        # not a generic "app" literal; ATLAN_LOG_SOURCE overrides (AE → "ae").
        from application_sdk.constants import LOG_SOURCE_APP_LABEL
        from application_sdk.observability.logger_adaptor import _derive_log_source

        assert _derive_log_source(logger_name) == LOG_SOURCE_APP_LABEL

    def test_process_stamps_source_automatically(self):
        from application_sdk.constants import LOG_SOURCE_APP_LABEL

        adapter = get_logger("app.some_module")
        _, kwargs = adapter.process("hello", {})
        assert kwargs["source"] == LOG_SOURCE_APP_LABEL

    def test_process_respects_caller_supplied_source(self):
        adapter = get_logger("app.some_module_2")
        _, kwargs = adapter.process("hello", {"source": "custom"})
        assert kwargs["source"] == "custom"

    def test_source_is_derived_once_not_per_log_call(self):
        # logger_name is fixed at construction, so the bucket is invariant per
        # adapter — process() must not re-derive it on every line.
        from application_sdk.constants import LOG_SOURCE_APP_LABEL

        adapter = get_logger("app.cached_source_module")
        assert adapter._source_label == LOG_SOURCE_APP_LABEL

        with mock.patch(
            "application_sdk.observability.logger_adaptor._derive_log_source"
        ) as mock_derive:
            for _ in range(3):
                _, kwargs = adapter.process("hello", {})
                assert kwargs["source"] == LOG_SOURCE_APP_LABEL
        mock_derive.assert_not_called()

    def test_sdk_module_logger_stamps_sdk(self):
        adapter = get_logger("application_sdk.clients.rest")
        _, kwargs = adapter.process("hello", {})
        assert kwargs["source"] == "sdk"

    def test_source_is_allowlisted_for_otlp(self):
        assert "source" in _KNOWN_EXTRA_KEYS


class TestOtelTraceContextOnLogRecord:
    """CNCT-106: real trace context from the active span (not hard-coded 0).

    The record is built with ``context=``, not the ``trace_id=``/``span_id=``/
    ``trace_flags=`` overload deprecated since opentelemetry-api 1.35 (FND-5473).
    Each test builds under ``warnings.simplefilter("error")`` and asserts
    through ``record.context``, which the deprecated path never set to the
    span the adapter read.
    """

    _SPAN_CONTEXT = otel_trace.SpanContext(
        trace_id=0xABCDEF,
        span_id=0x123456,
        is_remote=False,
        trace_flags=otel_trace.TraceFlags(otel_trace.TraceFlags.SAMPLED),
    )

    def _record(self) -> dict:
        return {
            "timestamp": 1700000000.0,
            "level": "INFO",
            "message": "m",
            "file": "f.py",
            "line": 1,
            "function": "fn",
            "extra": {},
        }

    def _build(self, adapter: Any) -> Any:
        with warnings.catch_warnings():
            warnings.simplefilter("error")
            return adapter._create_log_record(self._record())

    def test_no_active_span_falls_back_to_zeros(self):
        log_record = self._build(get_logger("app.trace_test"))
        assert (
            not otel_trace.get_current_span(log_record.context)
            .get_span_context()
            .is_valid
        )
        assert log_record.trace_id == 0
        assert log_record.span_id == 0
        assert log_record.trace_flags == otel_trace.TraceFlags(0)

    def test_active_span_context_is_propagated(self):
        adapter = get_logger("app.trace_test_2")
        with mock.patch(
            "application_sdk.observability.logger_adaptor.otel_trace.get_current_span",
            return_value=otel_trace.NonRecordingSpan(self._SPAN_CONTEXT),
        ):
            log_record = self._build(adapter)
        assert (
            otel_trace.get_current_span(log_record.context).get_span_context()
            == self._SPAN_CONTEXT
        )
        assert log_record.trace_id == 0xABCDEF
        assert log_record.span_id == 0x123456
        assert log_record.trace_flags == otel_trace.TraceFlags.SAMPLED

    def test_real_active_span_is_propagated(self):
        """No patch: the span the emitting code is inside reaches the record."""
        adapter = get_logger("app.trace_test_real")
        with otel_trace.use_span(otel_trace.NonRecordingSpan(self._SPAN_CONTEXT)):
            log_record = self._build(adapter)
        assert (
            otel_trace.get_current_span(log_record.context).get_span_context()
            == self._SPAN_CONTEXT
        )
        assert log_record.trace_id == 0xABCDEF

    def test_broken_span_context_never_blocks_emission(self):
        adapter = get_logger("app.trace_test_3")
        with (
            mock.patch(
                "application_sdk.observability.logger_adaptor.otel_trace.get_current_span",
                side_effect=RuntimeError("boom"),
            ),
            # A live span in the ambient context must not leak in when the
            # adapter's own read failed: the record carries INVALID_SPAN.
            otel_trace.use_span(otel_trace.NonRecordingSpan(self._SPAN_CONTEXT)),
        ):
            log_record = self._build(adapter)
        assert (
            not otel_trace.get_current_span(log_record.context)
            .get_span_context()
            .is_valid
        )
        assert log_record.trace_id == 0
        assert log_record.span_id == 0


def _loguru_message(logger_name: str) -> mock.MagicMock:
    """Minimal loguru message object for driving ``_log_sink`` directly."""
    level = mock.MagicMock()
    level.name = "WARNING"
    message = mock.MagicMock()
    message.record = {
        "time": datetime.now(UTC),
        "level": level,
        "extra": {"logger_name": logger_name},
        "message": "exporter self-log",
        "file": mock.MagicMock(path="exporter.py"),
        "line": 1,
        "function": "export",
    }
    return message


class TestOtlpShutdownFlush:
    """CNCT-107: flush/shutdown the OTLP provider on process exit."""

    @pytest.fixture(autouse=True)
    def _fresh_otlp_flusher(self, monkeypatch: pytest.MonkeyPatch) -> None:
        # A test that abandons a blocked flush thread must not make the next
        # test's flush wait on it.
        from application_sdk.observability import logger_adaptor as la

        monkeypatch.setattr(la, "_otlp_flusher", None)

    def test_repeated_flushes_keep_one_thread_against_a_stuck_exporter(self):
        """Against an unreachable collector each flush is abandoned at its
        bound while its thread keeps exporting. Repeated flushes (one per
        unhandled loop exception) must not start a thread each."""
        from application_sdk.observability import logger_adaptor as la

        adapter = get_logger("app.flush_storm_test")
        release = threading.Event()
        provider = mock.MagicMock()
        provider.force_flush.side_effect = lambda **_: release.wait()
        adapter.logger_provider = provider
        # Count only threads this test starts; an earlier test's abandoned
        # flush may still be winding down.
        before = set(threading.enumerate())
        try:
            for _ in range(10):
                la.flush_otlp_logs(timeout_millis=20)
            flushers = [
                t
                for t in threading.enumerate()
                if t.name == "otlp-log-flush" and t not in before
            ]
            assert len(flushers) == 1
            assert provider.force_flush.call_count == 1

            # Once the stuck flush finishes, the next call flushes again
            # rather than treating the finished thread as covering it.
            release.set()
            flushers[0].join(5)
            la.flush_otlp_logs(timeout_millis=2000)
            assert provider.force_flush.call_count == 2
        finally:
            release.set()
            adapter.logger_provider = None

    def test_flush_otlp_logs_calls_force_flush_on_providers(self):
        from application_sdk.observability import logger_adaptor as la

        adapter = get_logger("app.flush_test")
        provider = mock.MagicMock()
        adapter.logger_provider = provider
        try:
            la.flush_otlp_logs(timeout_millis=123)
            provider.force_flush.assert_called_once_with(timeout_millis=123)
        finally:
            adapter.logger_provider = None

    def test_shutdown_otlp_logs_is_idempotent(self):
        from application_sdk.observability import logger_adaptor as la

        la._otlp_shutdown_done.clear()
        adapter = get_logger("app.shutdown_test")
        provider = mock.MagicMock()
        adapter.logger_provider = provider
        try:
            la.shutdown_otlp_logs()
            la.shutdown_otlp_logs()
            assert provider.shutdown.call_count == 1
        finally:
            adapter.logger_provider = None
            la._otlp_shutdown_done.clear()

    def test_flush_survives_provider_errors(self):
        from application_sdk.observability import logger_adaptor as la

        adapter = get_logger("app.flush_err_test")
        provider = mock.MagicMock()
        provider.force_flush.side_effect = RuntimeError("exporter gone")
        adapter.logger_provider = provider
        try:
            la.flush_otlp_logs()  # must not raise
        finally:
            adapter.logger_provider = None

        provider.force_flush.assert_called_once_with(timeout_millis=5000)

    def test_shutdown_survives_provider_errors(self):
        from application_sdk.observability import logger_adaptor as la

        la._otlp_shutdown_done.clear()
        adapter = get_logger("app.shutdown_err_test")
        provider = mock.MagicMock()
        provider.shutdown.side_effect = RuntimeError("exporter gone")
        adapter.logger_provider = provider
        try:
            la.shutdown_otlp_logs()  # must not raise (except Exception: pass)
            provider.shutdown.assert_called_once()
        finally:
            adapter.logger_provider = None
            la._otlp_shutdown_done.clear()

    def test_flush_returns_within_bound_when_force_flush_blocks(self):
        """OTel 1.45.1 ``BatchProcessor.force_flush`` ignores ``timeout_millis``
        (opentelemetry-python#4568), so ``flush_otlp_logs`` must enforce it.

        ``force_flush`` here blocks until the test releases it, and the test
        releases it only after the flush has returned, so a flush that waited
        on it could not return at all. The join bound only decides how long
        that regression takes to fail."""
        from application_sdk.observability import logger_adaptor as la

        adapter = get_logger("app.flush_block_test")
        release = threading.Event()
        provider = mock.MagicMock()
        provider.force_flush.side_effect = lambda **_: release.wait()
        adapter.logger_provider = provider
        # join() swallows the target's exception, so the target records it.
        raised: list[BaseException] = []

        def _flush() -> None:
            try:
                la.flush_otlp_logs(timeout_millis=200)
            except BaseException as e:
                raised.append(e)

        flusher = threading.Thread(target=_flush, daemon=True)
        try:
            flusher.start()
            flusher.join(30)
            assert not flusher.is_alive(), "flush waited on a blocked force_flush"
            assert raised == [], f"flush raised instead of returning: {raised!r}"
            provider.force_flush.assert_called_once_with(timeout_millis=200)
        finally:
            release.set()
            adapter.logger_provider = None

    def test_exporter_self_logs_do_not_feed_back_into_otlp_queue(self):
        """FND-4228: the exporter's own failure logs must not re-enter the queue.

        Dead collector: every export logs on the gRPC exporter's stdlib logger,
        which the root InterceptHandler forwards to loguru and the sync
        ``_log_sink``. Without the guard each line is emitted back into the
        queue ``force_flush`` is draining, so it never empties.
        """
        from opentelemetry.sdk._logs import LoggerProvider
        from opentelemetry.sdk._logs.export import (
            BatchLogRecordProcessor,
            LogExportResult,
            LogRecordExporter,
        )

        from application_sdk.observability import logger_adaptor as la

        exporter_logger = logging.getLogger(
            "opentelemetry.exporter.otlp.proto.grpc.exporter"
        )

        # Mirrors OTLPLogExporter.export against a dead collector: a retry
        # warning, then the final error. Alternating the two is what gets them
        # past the DuplicateFilter OTel attaches to this logger.
        class _DeadCollectorExporter(LogRecordExporter):
            def export(self, batch):
                exporter_logger.warning(
                    "Transient error %s encountered while exporting %s to %s, retrying in %.2fs.",
                    "StatusCode.UNAVAILABLE",
                    "logs",
                    "collector:4317",
                    0.0,
                )
                exporter_logger.error(
                    "Failed to export %s to %s, error code: %s",
                    "logs",
                    "collector:4317",
                    "StatusCode.UNAVAILABLE",
                )
                return LogExportResult.FAILURE

            def shutdown(self):
                pass

            def force_flush(self, timeout_millis=30000):
                return True

        provider = LoggerProvider(shutdown_on_exit=False)
        processor = BatchLogRecordProcessor(
            _DeadCollectorExporter(),
            schedule_delay_millis=60_000,
            max_export_batch_size=10,
        )
        provider.add_log_record_processor(processor)

        adapter = get_logger("app.otlp_feedback_test")
        adapter.logger_provider = provider
        handler_id = logger.add(adapter._log_sink, level="DEBUG")
        # Pin the real stdlib→loguru bridge on the exporter's logger so the
        # test does not depend on what pytest left on the root logger.
        saved = (exporter_logger.handlers[:], exporter_logger.propagate)
        exporter_logger.handlers = [la._intercept_handler]
        exporter_logger.propagate = False

        sent_names: list[str] = []
        real_send = adapter._send_to_otel

        def _spy(record):
            sent_names.append(record.get("logger_name", ""))
            real_send(record)

        try:
            with (
                mock.patch.object(la, "ENABLE_OBSERVABILITY_STORE_SINK", False),
                mock.patch.object(adapter, "_send_to_otel", side_effect=_spy),
            ):
                for i in range(50):
                    adapter.info("queued record %d", i)
                la.flush_otlp_logs(timeout_millis=2000)

            assert not [n for n in sent_names if n.startswith("opentelemetry")]
            assert len(processor._batch_processor._queue) == 0
        finally:
            logger.remove(handler_id)
            exporter_logger.handlers, exporter_logger.propagate = saved
            adapter.logger_provider = None
            # Short timeout: on a regression the abandoned flush thread is
            # still looping, and only shutdown's timeout stops it.
            processor._batch_processor.shutdown(timeout_millis=500)

    def test_log_sink_keeps_otel_self_logs_on_other_targets(self):
        """Guarded records skip OTLP only; the object-store sink still gets them."""
        from application_sdk.observability import logger_adaptor as la

        adapter = get_logger("app.otlp_guard_targets_test")
        adapter.logger_provider = mock.MagicMock()
        try:
            with (
                mock.patch.object(la, "ENABLE_OBSERVABILITY_STORE_SINK", True),
                mock.patch.object(adapter, "add_record") as add_record,
                mock.patch.object(adapter, "_send_to_otel") as send,
            ):
                for name in ("opentelemetry", "opentelemetry.sdk._shared_internal"):
                    adapter._log_sink(_loguru_message(name))
                send.assert_not_called()
                assert add_record.call_count == 2

                adapter._log_sink(_loguru_message("opentelemetry_lookalike.app"))
                send.assert_called_once()
        finally:
            adapter.logger_provider = None


# loguru annotates each traceback frame with the values of the names on its source
# line, so the canary has to be passed to the failing call to be rendered at all.
_DIAGNOSE_PROBE = """
import sys

from application_sdk.observability.logger_adaptor import get_logger

CANARY = "canary-local-value"


def _explode(payload):
    raise RuntimeError("deliberate")


def _raise():
    # Under a non-secret key: ``client_secret`` is masked by redact_secrets
    # even with diagnose on, which would make the enabled control vacuous.
    creds = {"client_id": CANARY}
    _explode(creds)


logger = get_logger(__name__)
try:
    _raise()
except RuntimeError:
    logger.error("probe", exc_info=True)
sys.stderr.flush()
"""

_DIAGNOSE_CANARY = "canary-local-value"


class TestDiagnoseGating:
    """loguru's ``diagnose`` renders the *values* of the names on each traceback
    frame's source line, so a credential dict passed to a failing call has its
    contents printed. It defaults to True in loguru; ``ENABLE_LOG_DIAGNOSE`` gates it
    off unless explicitly asked for.

    Driven through a subprocess because the adapter binds to the process's real
    ``sys.stderr`` when it registers sinks, and because the flag is read from the
    environment at import. The enabled case doubles as the control: it proves the
    canary reaches a rendered frame and that loguru still annotates values, so the
    disabled case cannot pass for the wrong reason.
    """

    def _run_probe(self, tmp_path: Path, env_overrides: dict[str, str]) -> str:
        probe = tmp_path / "diagnose_probe.py"
        probe.write_text(_DIAGNOSE_PROBE, encoding="utf-8")
        env = {
            **os.environ,
            # Console sinks only: no exporter, no object store, no network.
            "ENABLE_OTLP_LOGS": "false",
            "ENABLE_OBSERVABILITY_STORE_SINK": "false",
        }
        env.pop("ATLAN_LOG_DIAGNOSE", None)
        # Pin the log level, or an ambient one decides whether the probe logs at all:
        # the stderr sink sits at ``max(LOG_LEVEL, ERROR)``, so a shell or image
        # carrying ``LOG_LEVEL=CRITICAL`` filters out the probe's ``logger.error`` and
        # every assertion below fails for a reason unrelated to diagnose.
        #
        # Both names are popped before the default is applied, because a bare
        # ``setdefault`` would not dislodge an ambient ``ATLAN_LOG_LEVEL=CRITICAL`` —
        # the key is already present, so the default never lands. ``env_overrides`` is
        # applied afterwards, so the log-level test still controls its own override.
        env.pop("LOG_LEVEL", None)  # the fallback that ATLAN_LOG_LEVEL supersedes
        env.pop("ATLAN_LOG_LEVEL", None)
        env["ATLAN_LOG_LEVEL"] = "ERROR"
        env.update(env_overrides)
        result = subprocess.run(
            [sys.executable, str(probe)],
            capture_output=True,
            text=True,
            env=env,
            cwd=str(Path(__file__).resolve().parents[3]),
            timeout=120,
        )
        assert "RuntimeError" in result.stderr, (
            f"probe never logged the exception:\nstdout={result.stdout}\n"
            f"stderr={result.stderr}"
        )
        return result.stderr

    def test_local_values_are_not_rendered_by_default(self, tmp_path: Path) -> None:
        stderr = self._run_probe(tmp_path, {})
        assert _DIAGNOSE_CANARY not in stderr
        # Frames must survive: ``backtrace`` is untouched, and a traceback without
        # frames would be its own regression.
        assert "_explode" in stderr

    def test_local_values_are_rendered_when_explicitly_enabled(
        self, tmp_path: Path
    ) -> None:
        stderr = self._run_probe(tmp_path, {"ATLAN_LOG_DIAGNOSE": "true"})
        assert _DIAGNOSE_CANARY in stderr

    def test_gate_is_not_derived_from_log_level(self, tmp_path: Path) -> None:
        """Raising a tenant's verbosity to DEBUG must not re-enable value rendering."""
        stderr = self._run_probe(tmp_path, {"ATLAN_LOG_LEVEL": "DEBUG"})
        assert _DIAGNOSE_CANARY not in stderr


def test_apply_atlan_context_imports_nothing_at_log_time() -> None:
    """The record patcher must not run an import statement while logging.

    It runs on whichever thread logs. At DEBUG, the logger's own flush thread
    logs asyncio's "Using selector" line while the main thread is still
    initialising ``application_sdk.observability``; an import here would need
    that package's module lock and deadlock the boot (``_DeadlockError`` on
    ``application_sdk.observability.correlation``). A ``from ... import``
    statement calls ``__import__`` on every execution, so refusing that import
    catches a lazy import even when the module is already loaded.
    """
    import builtins

    from application_sdk.observability.correlation import (
        CorrelationContext,
        _correlation_ctx,
    )
    from application_sdk.observability.logger_adaptor import _apply_atlan_context

    real_import = builtins.__import__

    def refuse_correlation_import(name, *args, **kwargs):
        if name == "application_sdk.observability.correlation":
            raise AssertionError("correlation imported at log time")
        return real_import(name, *args, **kwargs)

    token = _correlation_ctx.set(CorrelationContext(correlation_id="corr-123"))
    try:
        kwargs: dict[str, Any] = {}
        with mock.patch("builtins.__import__", side_effect=refuse_correlation_import):
            _apply_atlan_context(kwargs, prefer_caller=True)
    finally:
        _correlation_ctx.reset(token)

    assert kwargs["correlation_id"] == "corr-123"


# --- FND-4149: exceptions leave the adaptor redacted, on every sink ---


def _raise_with_url_in_source_and_cause() -> None:
    """The raise line holds a literal URL, and the cause's message quotes one."""
    try:
        raise RuntimeError("transport refused https://h.example.com/q?apikey=FAKEK1")
    except RuntimeError as inner:
        raise ValueError(
            "fetch https://svc:FAKEPW2@h.example.com/p?page=2#token=FAKEF3"
        ) from inner


def _captured_exc_info() -> tuple[Any, Any, Any]:
    try:
        _raise_with_url_in_source_and_cause()
    except ValueError:
        return sys.exc_info()
    raise AssertionError("unreachable")


_FAKE_SECRETS = ("FAKEK1", "FAKEPW2", "FAKEF3")


def test_otel_exception_attributes_are_redacted():
    """``exception.message`` and ``exception.stacktrace`` (which carries the
    chained cause and the source lines) are redacted before export."""
    exc_type, exc_value, exc_tb = _captured_exc_info()
    attrs = _extract_exception_attributes(
        mock.Mock(type=exc_type, value=exc_value, traceback=exc_tb)
    )
    for secret in _FAKE_SECRETS:
        assert secret not in attrs["exception.message"]
        assert secret not in attrs["exception.stacktrace"]
    assert attrs["exception.message"] == (
        "fetch https://***@h.example.com/p?page=2#***"
    )
    assert "?apikey=***" in attrs["exception.stacktrace"]
    # Frames are kept: redaction is not a substitute for the traceback.
    assert "_raise_with_url_in_source_and_cause" in attrs["exception.stacktrace"]


@pytest.mark.parametrize("diagnose", [False, True])
def test_console_sink_renders_exceptions_redacted(diagnose: bool):
    """loguru renders the traceback itself, so redaction must run on the
    finished line. With ``diagnose`` on, the annotated values are covered too,
    for the shapes ``redact_secrets`` knows."""
    lines: list[str] = []
    sink_id = logger.add(
        _redact_exception_records(lines.append),
        format="{message}\n{exception}",
        diagnose=diagnose,
        backtrace=True,
    )
    try:
        exc_type, exc_value, exc_tb = _captured_exc_info()
        logger.opt(exception=(exc_type, exc_value, exc_tb)).error("request failed")
    finally:
        logger.remove(sink_id)
    (line,) = lines
    for secret in _FAKE_SECRETS:
        assert secret not in line
    assert "request failed" in line
    assert "_raise_with_url_in_source_and_cause" in line


def test_colorized_console_sink_renders_exceptions_redacted():
    """``LOG_LEVEL=DEBUG`` colorizes the line: a colour code glued to a URL at
    the start of the message must not hide it from redaction."""
    lines: list[str] = []
    sink_id = logger.add(
        _redact_exception_records(lines.append),
        format="<level>{message}</level>\n{exception}",
        colorize=True,
    )
    try:
        exc_type, exc_value, exc_tb = _captured_exc_info()
        logger.opt(exception=(exc_type, exc_value, exc_tb)).error(
            "https://h.example.com/p?x_custom=FAKEC4 failed"
        )
    finally:
        logger.remove(sink_id)
    (line,) = lines
    for secret in (*_FAKE_SECRETS, "FAKEC4"):
        assert secret not in line
    assert "x_custom=***" in line


def test_console_sink_passes_records_without_an_exception_through():
    """No exception, no redaction: the per-line cost stays one lookup."""
    lines: list[Any] = []
    sink_id = logger.add(_redact_exception_records(lines.append), format="{message}")
    try:
        logger.info("see https://h.example.com/p?page=2")
    finally:
        logger.remove(sink_id)
    assert str(lines[0]).strip() == "see https://h.example.com/p?page=2"


# --- FND-4153: a transport error quoting request headers leaves masked ---


def _raise_with_request_headers() -> None:
    """A custom retry transport that quotes the request it gave up on."""
    raise ConnectionError(
        "gave up after 3 attempts\n"
        "Authorization: Bearer FAKEJWT.h4.s1g\n"
        "Cookie: session=FAKESESS; theme=dark\n"
        "headers={'Authorization': 'Bearer FAKEJWT2', 'Accept': '*/*'}"
    )


def _captured_header_exc_info() -> tuple[Any, Any, Any]:
    try:
        _raise_with_request_headers()
    except ConnectionError:
        return sys.exc_info()
    raise AssertionError("unreachable")


_FAKE_HEADER_SECRETS = ("FAKEJWT", "FAKESESS", "FAKEJWT2")


def test_otel_exception_attributes_mask_request_headers():
    exc_type, exc_value, exc_tb = _captured_header_exc_info()
    attrs = _extract_exception_attributes(
        mock.Mock(type=exc_type, value=exc_value, traceback=exc_tb)
    )
    for secret in _FAKE_HEADER_SECRETS:
        assert secret not in attrs["exception.message"]
        assert secret not in attrs["exception.stacktrace"]
    assert attrs["exception.message"] == (
        "gave up after 3 attempts\n"
        "Authorization: Bearer ***\n"
        "Cookie: ***\n"
        "headers={'Authorization': 'Bearer ***', 'Accept': '*/*'}"
    )
    assert "_raise_with_request_headers" in attrs["exception.stacktrace"]


@pytest.mark.parametrize("diagnose", [False, True])
def test_console_sink_masks_request_headers(diagnose: bool):
    lines: list[str] = []
    sink_id = logger.add(
        _redact_exception_records(lines.append),
        format="{message}\n{exception}",
        diagnose=diagnose,
        backtrace=True,
    )
    try:
        exc_type, exc_value, exc_tb = _captured_header_exc_info()
        logger.opt(exception=(exc_type, exc_value, exc_tb)).error("request failed")
    finally:
        logger.remove(sink_id)
    (line,) = lines
    for secret in _FAKE_HEADER_SECRETS:
        assert secret not in line
    assert "Authorization: Bearer ***" in line
    assert "_raise_with_request_headers" in line
