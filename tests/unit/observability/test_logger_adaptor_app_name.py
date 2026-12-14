"""A record's ``app_name`` is the run's, never a caller's (ADR-0025).

The run page reads a step's logs by equality on its DAG node's ``app_name``
(#2951, CNCT-129). A record stamped with any other value disappears from that
run's log view, which is how #5266 hid blocked runs' ERROR rows (FND-6315).
"""

from __future__ import annotations

from tests.unit.observability._logger_adaptor_support import create_logger_adapter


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
