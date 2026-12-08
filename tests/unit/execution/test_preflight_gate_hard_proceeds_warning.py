"""A hard gate that proceeds on a NOT_READY verdict warns once (FND-4121).

A hard-mode app whose failed check is typed in a category the gate never
blocks on (``TIMEOUT``, say) has a gate that can never block on that check.
The ``would_block`` row records every such run; the gate also warns the app
owner once per entrypoint, so the gap shows up in the worker log without
reading the outcome series. Conformance F021 catches the same shape statically.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest

from application_sdk.errors.categories import FailureCategory
from application_sdk.errors.wire import FailureDetails
from application_sdk.execution._temporal import preflight_gate
from application_sdk.execution._temporal.preflight_gate import (
    GATE_BLOCKING_CATEGORIES,
    PreflightGateInput,
    build_preflight_gate_activity,
)
from application_sdk.execution.errors import ApplicationError
from application_sdk.handler.base import DefaultHandler
from application_sdk.handler.contracts import (
    PreflightCheck,
    PreflightGateMode,
    PreflightInput,
    PreflightOutput,
    PreflightStatus,
)

_MARKER = "Hard preflight gate proceeded on a NOT_READY verdict"


class _ReturningHandler(DefaultHandler):
    def __init__(self, output: PreflightOutput) -> None:
        self._output = output

    async def preflight_check(self, input: PreflightInput) -> PreflightOutput:
        return self._output


def _verdict(category: FailureCategory) -> PreflightOutput:
    return PreflightOutput(
        status=PreflightStatus.NOT_READY,
        checks=[
            PreflightCheck(
                name="source",
                passed=False,
                error=FailureDetails(
                    category=category,
                    code="SOURCE_CHECK",
                    retryable=False,
                    message="source check failed",
                ),
            )
        ],
    )


def _gate(category: FailureCategory, mode: PreflightGateMode):
    return build_preflight_gate_activity(
        _ReturningHandler(_verdict(category)),
        app_name="myapp",
        mode=mode,
        budget_seconds=5,
    )


@pytest.fixture
def gate_warnings() -> Iterator[list[tuple[str, str]]]:
    """``(level, message)`` of every hard-proceed warning the gate logger emits.

    A real loguru sink, not a patched logger: the record must reach a sink at
    WARNING, which a stand-in logger cannot prove.
    """
    from loguru import logger as loguru_logger

    records: list[tuple[str, str]] = []
    gate_logger_name = preflight_gate.logger.logger_name

    def _sink(message: Any) -> None:
        record = message.record
        if record["extra"].get("logger_name") != gate_logger_name:
            return
        if _MARKER in record["message"]:
            records.append((record["level"].name, record["message"]))

    sink_id = loguru_logger.add(_sink, level="DEBUG", format="{message}")
    try:
        yield records
    finally:
        try:
            loguru_logger.remove(sink_id)
        except ValueError:  # conformance: ignore[E002] the sink was already removed by an adapter initialised mid-test; nothing left to take out
            pass


_PROCEEDS = sorted(
    (set(FailureCategory) - GATE_BLOCKING_CATEGORIES) - {FailureCategory.INTERNAL},
    key=lambda c: c.value,
)


@pytest.mark.parametrize("category", _PROCEEDS, ids=lambda c: c.value)
async def test_a_hard_gate_warns_once_per_entrypoint(
    category: FailureCategory, gate_warnings: list[tuple[str, str]]
) -> None:
    gate = _gate(category, PreflightGateMode.HARD)
    for _ in range(3):
        result = await gate(PreflightGateInput(entrypoint="extract"))
        assert result.status is PreflightStatus.NOT_READY
    assert len(gate_warnings) == 1
    level, message = gate_warnings[0]
    assert level == "WARNING"
    assert category.value in message
    assert "entrypoint=extract" in message
    assert "app_name=myapp" in message

    await gate(PreflightGateInput(entrypoint="mine"))
    assert len(gate_warnings) == 2
    assert "entrypoint=mine" in gate_warnings[1][1]


async def test_internal_is_the_intended_fallback(
    gate_warnings: list[tuple[str, str]],
) -> None:
    """The classify-else-InternalError pattern proceeds by design: no warning."""
    gate = _gate(FailureCategory.INTERNAL, PreflightGateMode.HARD)
    result = await gate(PreflightGateInput(entrypoint="extract"))
    assert result.status is PreflightStatus.NOT_READY
    assert gate_warnings == []


async def test_a_soft_gate_does_not_warn(
    gate_warnings: list[tuple[str, str]],
) -> None:
    """Soft mode never blocks by choice; its would_block row is the record."""
    gate = _gate(FailureCategory.TIMEOUT, PreflightGateMode.SOFT)
    await gate(PreflightGateInput(entrypoint="extract"))
    assert gate_warnings == []


async def test_a_blocking_category_blocks_without_warning(
    gate_warnings: list[tuple[str, str]],
) -> None:
    gate = _gate(FailureCategory.AUTH, PreflightGateMode.HARD)
    with pytest.raises(ApplicationError):
        await gate(PreflightGateInput(entrypoint="extract"))
    assert gate_warnings == []
