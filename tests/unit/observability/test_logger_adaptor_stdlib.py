"""The logger adapter's attribute allowlist and stdlib/Temporal bridges:
``_KNOWN_EXTRA_KEYS``, the stdlib ``InterceptHandler``, the secondary
workflow-logs exporter, the Cloudflare-timeout filter, replay log
suppression and log source provenance.
"""

import logging
from typing import Any
from unittest import mock

import pytest

from application_sdk.constants import APPLICATION_NAME, DEPLOYMENT_NAME
from application_sdk.observability.context import (
    ExecutionContext,
    set_execution_context,
)
from application_sdk.observability.logger_adaptor import (
    _KNOWN_EXTRA_KEYS,
    AtlanLoggerAdapter,
    get_logger,
)
from tests.unit.observability._logger_adaptor_support import (
    clear_log_buffer,  # noqa: F401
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

    def test_record_is_attributed_to_the_stdlib_caller(self) -> None:
        """loguru's function/line (exported as OTel code.function/code.lineno)
        name the code that called the stdlib logger, not ``callHandlers`` in
        ``logging`` or this module's ``handle``. Covers a plain call and one
        through a stdlib ``LoggerAdapter``, which adds frames in ``logging``."""
        import logging

        from loguru import logger as loguru_logger

        from application_sdk.observability.logger_adaptor import InterceptHandler

        stdlib_logger = logging.getLogger("tests.fnd6152.attribution")
        stdlib_logger.propagate = False
        stdlib_logger.setLevel(logging.DEBUG)
        handler = InterceptHandler()
        stdlib_logger.addHandler(handler)
        records: list[tuple[str, str]] = []
        sink_id = loguru_logger.add(
            lambda m: records.append((m.record["function"], m.record["file"].path)),
            level=0,
            filter=lambda r: r["extra"].get("logger_name") == stdlib_logger.name,
        )
        try:
            stdlib_logger.warning("plain")
            logging.LoggerAdapter(stdlib_logger, {}).info("adapted")
        finally:
            loguru_logger.remove(sink_id)
            stdlib_logger.removeHandler(handler)
        assert (
            records
            == [("test_record_is_attributed_to_the_stdlib_caller", __file__)] * 2
        )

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
