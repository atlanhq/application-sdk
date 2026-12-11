"""Shared handlers, gate factory and helpers for the preflight-gate classification tests.

Used by ``test_preflight_gate_classification.py`` and its sibling
``test_preflight_gate_classification_*.py`` modules.
"""

from __future__ import annotations

import asyncio
from unittest import mock

from application_sdk.execution._temporal.preflight_gate import (
    build_preflight_gate_activity,
)
from application_sdk.handler.base import DefaultHandler
from application_sdk.handler.contracts import (
    PreflightGateMode,
    PreflightInput,
    PreflightOutput,
    PreflightStatus,
)

_GATE = "application_sdk.execution._temporal.preflight_gate"


class _SlowHandler(DefaultHandler):
    """Sleeps past the budget, so the gate's own wait_for fires."""

    def __init__(self, sleep_for: float = 5.0) -> None:
        self._sleep_for = sleep_for
        self.completed = False

    async def preflight_check(self, input: PreflightInput) -> PreflightOutput:
        await asyncio.sleep(self._sleep_for)
        self.completed = True
        return PreflightOutput(status=PreflightStatus.READY, checks=[])


class _RaisingHandler(DefaultHandler):
    """Raises a caller-supplied exception from preflight_check."""

    def __init__(self, exc: BaseException) -> None:
        self._exc = exc

    async def preflight_check(self, input: PreflightInput) -> PreflightOutput:
        raise self._exc


class _RecordingHandler(DefaultHandler):
    """Records the budget it was handed."""

    def __init__(self) -> None:
        self.preflight_input: PreflightInput | None = None

    async def preflight_check(self, input: PreflightInput) -> PreflightOutput:
        self.preflight_input = input
        return PreflightOutput(status=PreflightStatus.READY, checks=[])


def _gate(handler, *, mode: PreflightGateMode, budget: float = 5):
    # A fast handler must never have to beat the budget on a loaded runner;
    # only the overrun tests pass a short one, because the overrun is the subject.
    return build_preflight_gate_activity(
        handler, app_name="myapp", mode=mode, budget_seconds=budget
    )


# Outcome rows are read through the shared ``capture_preflight_outcomes``
# fixture and every other gate line through ``gate_records`` (both from the
# execution conftest) — from the real sink, never from a stand-in logger.


class _ReturningHandler(DefaultHandler):
    """Returns a caller-supplied verdict."""

    def __init__(self, output: PreflightOutput) -> None:
        self._output = output

    async def preflight_check(self, input: PreflightInput) -> PreflightOutput:
        return self._output


def _primary_details(err: BaseException):
    details = getattr(err, "details", ())
    assert details, f"{type(err).__name__} left the gate without FailureDetails"
    return details[0]


def _patched_resolution(*, raises: BaseException | None = None, sleep: float = 0.0):
    from application_sdk.preflight.runner import ResolvedCredentials

    async def _resolve(_source):
        if sleep:
            await asyncio.sleep(sleep)
        if raises is not None:
            raise raises
        return ResolvedCredentials()

    return mock.patch(f"{_GATE}.GateCredentialSource.resolve", _resolve)
