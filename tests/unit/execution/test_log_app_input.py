"""``_log_app_input`` is best-effort: a failing logger must not escape it.

It runs before ``_run``'s ``try/finally``, so an exception escaping here would
skip ``_complete_run`` and ``on_complete()``.
"""

from __future__ import annotations

from unittest.mock import patch

from application_sdk.app.context import AppContext
from application_sdk.execution._temporal import app_workflow


def _context() -> AppContext:
    return AppContext(app_name="example-app", app_version="0.0.0")


def test_logs_app_input_without_the_input() -> None:
    calls: list[tuple[str, str, dict[str, object]]] = []

    def record(level: str, message: str, **attrs: object) -> None:
        calls.append((level, message, attrs))

    with patch.object(app_workflow, "_safe_log", side_effect=record):
        app_workflow._log_app_input(_context())

    assert [(level, message) for level, message, _ in calls] == [("info", "App input")]
    assert set(calls[0][2]) == {"app_name", "run_id", "correlation_id"}


def test_a_failing_logger_does_not_escape() -> None:
    with patch.object(
        app_workflow, "_safe_log", side_effect=RuntimeError("logger down")
    ) as safe_log:
        app_workflow._log_app_input(_context())

    assert [c.args[:2] for c in safe_log.call_args_list] == [
        ("info", "App input"),
        ("warning", "Failed to log app input"),
    ]


def test_falls_back_to_a_warning_when_only_the_info_emit_fails() -> None:
    levels: list[str] = []

    def fail_info(level: str, message: str, **attrs: object) -> None:
        levels.append(level)
        if level == "info":
            raise RuntimeError("emit failed")

    with patch.object(app_workflow, "_safe_log", side_effect=fail_info):
        app_workflow._log_app_input(_context())

    assert levels == ["info", "warning"]
