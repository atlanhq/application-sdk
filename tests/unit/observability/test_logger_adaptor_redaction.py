"""What leaves the logger adapter when an exception is logged: loguru
``diagnose`` gating, the record patcher's import-free log path, and
redaction of secrets and request headers on the OTel and console sinks.
"""

import os
import subprocess
import sys
from pathlib import Path
from typing import Any
from unittest import mock

import pytest
from loguru import logger

from application_sdk.observability.logger_adaptor import (
    _extract_exception_attributes,
    _redact_exception_records,
)
from tests.unit.observability._logger_adaptor_support import (
    clear_log_buffer,  # noqa: F401
)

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
            "ATLAN_ENABLE_OBSERVABILITY_STORE_SINK": "false",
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
