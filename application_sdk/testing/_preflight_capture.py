# conformance: ignore[L002] loguru is imported to add a capture sink that reads records, never to log; logging goes through get_logger
"""The preflight gate's outcome-row capture, shared by the fixture and the scenario harness.

:mod:`application_sdk.testing.preflight` serves every name here; import them
from there. They live in their own module so the scenario harness
(:mod:`application_sdk.testing.preflight_harness`), which that module
re-exports, can read rows without importing it back.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import TYPE_CHECKING, Any

import msgspec

if TYPE_CHECKING:
    from loguru import Message

__all__ = ["OUTCOME_LEVELS", "PreflightOutcomeCapture", "outcome_row_capture"]

#: The scoped capture the current task's code runs under, if any. A sink is
#: called synchronously in the task that logged, so it sees this task's value,
#: and a task started inside the block (the gate activity) inherits it.
_capture_scope: ContextVar[object | None] = ContextVar(
    "preflight_outcome_capture_scope", default=None
)


#: Levels the outcome row can be emitted at, in ascending severity. Both entry
#: points scan all of them, so a verdict that changes level cannot silently
#: empty a suite's assertions.
OUTCOME_LEVELS: tuple[str, ...] = ("info", "warning", "error")


def _outcome_event_name() -> str:
    from application_sdk.observability.events import (  # noqa: PLC0415 — deferred: keeps the events module off this module's import path
        PREFLIGHT_OUTCOME_EVENT,
    )

    return PREFLIGHT_OUTCOME_EVENT


class PreflightOutcomeCapture:
    """The outcome rows a test captured, with the level each arrived at.

    :func:`capture_preflight_outcomes` fills it from the real log sink. It also
    still works as a stand-in for the gate's logger, called directly: it
    records at every level in :data:`OUTCOME_LEVELS` and remembers which one
    carried each row, so a suite can assert the severity as well as the payload.
    ``debug`` is a declared no-op, so gate progress logging does not pollute the
    capture; the gate calls nothing else on its logger.
    """

    def __init__(self) -> None:
        self._rows: list[tuple[str, dict[str, Any]]] = []

    def _record(self, level: str, message: str, **kwargs: object) -> None:
        if message == _outcome_event_name():
            self._rows.append((level, kwargs))

    def info(self, message: str, *_args: object, **kwargs: object) -> None:
        self._record("info", message, **kwargs)

    def warning(self, message: str, *_args: object, **kwargs: object) -> None:
        self._record("warning", message, **kwargs)

    def error(self, message: str, *_args: object, **kwargs: object) -> None:
        self._record("error", message, **kwargs)

    def debug(self, *_args: object, **_kwargs: object) -> None:
        """Deliberately dropped — the outcome row never arrives at debug.

        Declared explicitly rather than via a ``__getattr__`` catch-all: a
        catch-all answers *every* attribute (typos, protocol probes) with a
        callable, so a misspelled assertion silently passes.
        """

    @property
    def rows(self) -> list[dict[str, Any]]:
        """Every outcome row captured, oldest first."""
        return [payload for _level, payload in self._rows]

    @property
    def levels(self) -> list[str]:
        """The level each captured row was emitted at, positionally aligned with :attr:`rows`."""
        return [level for level, _payload in self._rows]

    @property
    def one(self) -> dict[str, Any]:
        """The single outcome row, asserting exactly one was emitted."""
        rows = self.rows
        assert len(rows) == 1, (
            f"expected exactly 1 outcome row, got {len(rows)}: {rows}"
        )
        return rows[0]

    @property
    def level(self) -> str | None:
        """The level the outcome row was emitted at, or ``None`` if no row was."""
        levels = self.levels
        return levels[-1] if levels else None

    @property
    def matrix(self) -> list[dict[str, Any]]:
        """The single row's check matrix, decoded from its JSON payload."""
        from application_sdk.observability.logger_adaptor import (  # noqa: PLC0415 — deferred: the key lives with the adapter, not with this helper
            CHECK_MATRIX_KEY,
        )

        return msgspec.json.decode(self.one[CHECK_MATRIX_KEY])


@contextmanager
def outcome_row_capture(*, scoped: bool = False) -> Iterator[PreflightOutcomeCapture]:
    """The sink behind :func:`capture_preflight_outcomes`, as a context manager.

    For code that is not a pytest fixture: the scenario harness
    (:func:`run_preflight_scenarios`) reads each gate run's row through it.
    The sink is added on entry and removed on exit.

    Unscoped (the fixture's mode), it records every outcome row the process
    emits while it is open. ``scoped=True`` records only rows logged by code
    running inside this block, including tasks started there, so two
    captures open at once in one process do not see each other's rows.
    """
    from loguru import (  # noqa: PLC0415 — deferred: keeps loguru off this module's import path until a capture is asked for
        logger as loguru_logger,
    )

    from application_sdk.execution._temporal import (  # noqa: PLC0415 — deferred: the gate module pulls in temporalio
        preflight_gate,
    )

    capture = PreflightOutcomeCapture()
    gate_logger_name = preflight_gate.logger.logger_name
    event = _outcome_event_name()
    scope = object() if scoped else None

    def _sink(message: Message) -> None:
        if scope is not None and _capture_scope.get() is not scope:
            return
        record = message.record
        extra = record["extra"]
        if extra.get("logger_name") != gate_logger_name:
            return
        if record["message"] != event:
            return
        payload = {k: v for k, v in extra.items() if k != "logger_name"}
        if record["exception"] is not None:
            payload["exc_info"] = record["exception"].value
        capture._rows.append((record["level"].name.lower(), payload))

    sink_id = loguru_logger.add(_sink, level="DEBUG", format="{message}")
    token = _capture_scope.set(scope) if scope is not None else None
    try:
        yield capture
    finally:
        if token is not None:
            _capture_scope.reset(token)
        try:
            loguru_logger.remove(sink_id)
        except ValueError:  # conformance: ignore[E002] the sink was already removed by an adapter initialised mid-test; nothing left to take out
            pass
