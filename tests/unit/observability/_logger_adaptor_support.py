"""Shared logger-adapter factory and fixtures for the logger-adaptor tests.

The ``test_logger_adaptor*.py`` modules all build their adapter from these.
``clear_log_buffer`` is autouse, so each module imports it by name to keep the
buffer reset around every test, as it was when they were one module. The
``logger_adapter`` fixture it depends on lives in this directory's
``conftest.py``: tests take a fixture of that name and also bind it as a local,
which an imported fixture would make a redefinition.
"""

from collections.abc import Generator
from contextlib import ExitStack, contextmanager
from unittest import mock

import pytest

from application_sdk.observability.console_sink import flush_console_logs
from application_sdk.observability.logger_adaptor import AtlanLoggerAdapter


@contextmanager
def create_logger_adapter(
    *, store_sink: bool = False
) -> Generator[AtlanLoggerAdapter, None, None]:
    """Create a logger adapter instance with mocked environment.

    This context manager ensures proper setup and cleanup of the logger adapter
    for each test example.

    Args:
        store_sink: Register the object-store log sink (``_log_sink``) after
            the console sinks, as production does, without starting its
            periodic flush, so records stay in the adapter's buffer. When
            false the ambient ``ENABLE_OBSERVABILITY_STORE_SINK`` decides.

    Yields:
        AtlanLoggerAdapter: A configured logger adapter instance.
    """
    # Reset initialization flag to allow fresh sink setup for each test
    AtlanLoggerAdapter._reset_for_testing()
    with ExitStack() as stack:
        if store_sink:
            stack.enter_context(
                mock.patch(
                    "application_sdk.observability.logger_adaptor.ENABLE_OBSERVABILITY_STORE_SINK",
                    True,
                )
            )
            stack.enter_context(
                mock.patch.object(AtlanLoggerAdapter, "_ensure_periodic_flush")
            )
        stack.enter_context(
            mock.patch.dict(
                "os.environ",
                {
                    "LOG_LEVEL": "INFO",
                    "ENABLE_OTLP_LOGS": "false",
                    "OTEL_EXPORTER_OTLP_ENDPOINT": "http://localhost:4317",
                },
            )
        )
        try:
            yield AtlanLoggerAdapter("test_logger")
        finally:
            # Console lines are written by a background thread. Wait for them
            # so tests that read capsys after the block see every line.
            flush_console_logs()


@pytest.fixture(autouse=True)
def clear_log_buffer(logger_adapter):
    """Clear the log buffer before each test."""
    logger_adapter._buffer.clear()
    yield
    logger_adapter._buffer.clear()
