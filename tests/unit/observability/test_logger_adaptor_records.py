"""How a log call becomes a record: exception info handling, the
``LogRecordModel`` and OTel record building, Temporal attribute passthrough,
the pure record helpers (printf args, extra dict, exception attributes), the
logging methods' forwarding to loguru, level filtering and the v3
correlation bridge in ``process()``.
"""

import logging
import sys
import warnings
from datetime import UTC, datetime
from typing import Any
from unittest import mock

import pytest
from loguru import logger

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
    _LazyLoggerProxy,
    _level_registered,
    _make_log_record_dict,
    _normalize_log_extra_value,
)
from tests.unit.observability._logger_adaptor_support import (
    clear_log_buffer,  # noqa: F401
    create_logger_adapter,
)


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
    mock_bound.opt.assert_called_once_with(depth=2, exception=exc_info)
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


# ───────────────────────────────────────────────────────────────────────────
# BLDX-1129 follow-up tests: pure helpers and inline-import / sink coverage.
# These tests do NOT construct AtlanLoggerAdapter beyond the existing helper
# (`create_logger_adapter`) which is shielded by `ENABLE_OTLP_LOGS=false` +
# localhost endpoint. No real threads, no real asyncio loops, no real network.
# ───────────────────────────────────────────────────────────────────────────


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
        from opentelemetry.logs import SeverityNumber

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

    @pytest.mark.parametrize(
        ("level", "wire_severity"),
        [
            ("DEBUG", 5),
            ("INFO", 9),
            ("WARNING", 13),
            ("ERROR", 17),
            ("CRITICAL", 21),
            ("ACTIVITY", 9),
            ("METRIC", 5),
            ("TRACING", 5),
        ],
    )
    def test_otlp_wire_severity_is_on_the_otel_scale(
        self, logger_adapter: AtlanLoggerAdapter, level: str, wire_severity: int
    ):
        """The encoded OTLP record carries OTel's severity, not the stdlib number.

        opentelemetry-sdk 1.46 sends a plain int severity as is, so a stdlib
        INFO (20) reached the collector as OTel ERROR4. Encodes through the real
        OTLP log encoder, the bytes a collector receives.
        """
        from opentelemetry.exporter.otlp.proto.common.log_encoder import encode_logs
        from opentelemetry.sdk.logs import ReadWriteLogRecord
        from opentelemetry.sdk.resources import Resource
        from opentelemetry.sdk.util.instrumentation import InstrumentationScope

        rec = {
            "timestamp": 1.0,
            "level": level,
            "message": "x",
            "file": "f.py",
            "line": 1,
            "function": "fn",
            "extra": {},
        }
        record = ReadWriteLogRecord(
            logger_adapter._create_log_record(rec),
            resource=Resource.create({}),
            instrumentation_scope=InstrumentationScope("test"),
        )
        wire = encode_logs([record]).resource_logs[0].scope_logs[0].log_records[0]
        assert wire.severity_number == wire_severity
        assert wire.severity_text == level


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
        bound.opt.assert_called_once_with(depth=2, exception=None)
        opt.log.assert_called_once_with("DEBUG", "hello world")

    def test_info_with_exc_info(self, logger_adapter: AtlanLoggerAdapter):
        _, bound, opt = self._wire_mock(logger_adapter)
        logger_adapter.info("oops", exc_info=True)
        bound.opt.assert_called_once_with(depth=2, exception=True)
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

    def test_records_are_attributed_to_the_calling_function(
        self, logger_adapter: AtlanLoggerAdapter
    ):
        """function/line (exported as OTel code.function/code.lineno) name the
        app code that logged, on every entry point of the adapter and the proxy,
        however many of the adapter's own frames the entry point passes through."""
        records: list[tuple[str, str]] = []
        handler_id = logger_adapter.logger.add(
            lambda m: records.append((m.record["function"], m.record["file"].path)),
            level=0,
        )
        try:
            logger_adapter.debug("adapter")
            logger_adapter.info("adapter")
            logger_adapter.warning("adapter")
            logger_adapter.error("adapter")
            logger_adapter.critical("adapter")
            try:
                raise ValueError("boom")
            except ValueError:
                logger_adapter.exception("adapter")
            logger_adapter.log(logging.WARNING, "adapter")
            logger_adapter.metric("adapter")
            logger_adapter.tracing("adapter")
            logger_adapter.opt(lazy=True).info("proxy")
            logger_adapter.opt(lazy=True).log(logging.ERROR, "proxy")
        finally:
            logger_adapter.logger.remove(handler_id)
        assert (
            records
            == [("test_records_are_attributed_to_the_calling_function", __file__)] * 11
        )

    def test_user_file_named_like_importlib_bootstrap_keeps_the_record(
        self, logger_adapter: AtlanLoggerAdapter
    ):
        """Only frozen ``<frozen importlib._bootstrap...>`` frames are skipped;
        a real source file whose path holds ``importlib`` and ``_bootstrap``
        is app code and keeps the record."""
        records: list[tuple[str, str]] = []
        handler_id = logger_adapter.logger.add(
            lambda m: records.append((m.record["function"], m.record["file"].path)),
            level=0,
        )
        path = "/app/vendor/importlib/_bootstrap_helpers.py"
        namespace: dict[str, object] = {"adapter": logger_adapter}
        exec(
            compile("def app_fn():\n    adapter.info('x')\n", path, "exec"),
            namespace,
        )
        try:
            namespace["app_fn"]()  # type: ignore[operator]
        finally:
            logger_adapter.logger.remove(handler_id)
        assert records == [("app_fn", path)]

    def test_proxy_caller_depth_counts_from_the_caller(
        self, logger_adapter: AtlanLoggerAdapter
    ):
        """``opt(depth=1)`` attributes past the function that called the proxy,
        as loguru's own ``opt(depth=1)`` does."""
        functions: list[str] = []
        handler_id = logger_adapter.logger.add(
            lambda m: functions.append(m.record["function"]), level=0
        )

        def helper() -> None:
            logger_adapter.opt(depth=1).info("via helper")

        try:
            helper()
        finally:
            logger_adapter.logger.remove(handler_id)
        assert functions == ["test_proxy_caller_depth_counts_from_the_caller"]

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
        bound.opt.assert_called_once_with(depth=2, exception=True)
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
        proxy = _LazyLoggerProxy(inner, {"lazy": True})
        getattr(proxy, method)("m {x}", x=1)
        inner.opt.assert_called_once_with(depth=2, lazy=True)
        inner.opt.return_value.log.assert_called_once_with(method.upper(), "m {x}", x=1)
        inner.opt.return_value.log.side_effect = RuntimeError("boom")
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


def test_app_context_module_is_a_logging_facade_for_caller_attribution():
    """``_caller_depth`` skips ``app/context.py`` frames, so a task's
    ``self.logger`` record names the task, not ``_WorkflowSafeLogger``.

    The facade path is built from this module's own path; this fails if
    ``app/context.py`` moves without the set following it.
    """
    import application_sdk.app.context as app_context
    from application_sdk.observability.logger_adaptor import _LOGGING_FACADE_FILES

    context_file = app_context._WorkflowSafeLogger._log.__code__.co_filename
    assert context_file in _LOGGING_FACADE_FILES
