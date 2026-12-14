"""OTLP export from the logger adapter: the periodic flush on the shared
loop, remote-endpoint detection, ``process_record`` and the OTLP sink's
error paths, OTel trace context on emitted records, and the flush on
shutdown.
"""

import asyncio
import logging
import threading
import warnings
from datetime import UTC, datetime
from typing import Any
from unittest import mock

import pytest
from loguru import logger
from opentelemetry import trace as otel_trace

from application_sdk.observability.logger_adaptor import (
    AtlanLoggerAdapter,
    _has_remote_otlp_endpoint,
    get_logger,
)
from application_sdk.observability.observability import AtlanObservability
from tests.unit.observability._logger_adaptor_support import (
    clear_log_buffer,  # noqa: F401
)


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
                la.flush_otlp_logs(timeout_seconds=0.02)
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
            la.flush_otlp_logs(timeout_seconds=2.0)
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
            la.flush_otlp_logs(timeout_seconds=0.123)
            provider.force_flush.assert_called_once_with(timeout_millis=123)
        finally:
            adapter.logger_provider = None

    def test_flush_otlp_logs_timeout_millis_is_deprecated_and_still_milliseconds(
        self,
    ):
        """``timeout_millis`` (keyword or positional) keeps its meaning for one
        release and warns, so ``flush_otlp_logs(5)`` cannot silently become
        five seconds."""
        from application_sdk.observability import logger_adaptor as la

        adapter = get_logger("app.flush_millis_test")
        provider = mock.MagicMock()
        adapter.logger_provider = provider
        try:
            with pytest.warns(DeprecationWarning, match=r"timeout_millis.*4\.0\.0"):
                la.flush_otlp_logs(timeout_millis=250)
            with pytest.warns(DeprecationWarning, match=r"timeout_millis"):
                la.flush_otlp_logs(40)
        finally:
            adapter.logger_provider = None
        assert provider.force_flush.call_args_list == [
            mock.call(timeout_millis=250),
            mock.call(timeout_millis=40),
        ]

    def test_flush_otlp_logs_timeout_seconds_does_not_warn(self):
        from application_sdk.observability import logger_adaptor as la

        adapter = get_logger("app.flush_seconds_test")
        provider = mock.MagicMock()
        adapter.logger_provider = provider
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("error", DeprecationWarning)
                la.flush_otlp_logs(timeout_seconds=1.5)
                la.flush_otlp_logs()
        finally:
            adapter.logger_provider = None
        assert provider.force_flush.call_args_list == [
            mock.call(timeout_millis=1500),
            mock.call(timeout_millis=5000),
        ]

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
                la.flush_otlp_logs(timeout_seconds=0.2)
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
        from opentelemetry.sdk.logs import LoggerProvider
        from opentelemetry.sdk.logs.export import (
            BatchLogRecordProcessor,
            LogRecordExporter,
            LogRecordExportResult,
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
                return LogRecordExportResult.FAILURE

            # opentelemetry-sdk 1.46's LogRecordExporter.shutdown takes
            # timeout_millis; the batch processor forwards it when accepted.
            def shutdown(self, timeout_millis: float = 30_000) -> None:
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
                la.flush_otlp_logs(timeout_seconds=2.0)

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
