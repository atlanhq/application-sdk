"""Shared handlers, gate factories and patch helpers for the preflight-gate activity tests.

Used by ``test_preflight_gate_activity.py`` and its sibling
``test_preflight_gate_activity_*.py`` modules.
"""

from __future__ import annotations

from typing import Any

from application_sdk.execution._temporal.preflight_gate import (
    build_preflight_gate_activity,
)
from application_sdk.handler.base import DefaultHandler, Handler
from application_sdk.handler.contracts import (
    AuthInput,
    AuthOutput,
    AuthStatus,
    MetadataInput,
    PreflightGateMode,
    PreflightInput,
    PreflightOutput,
    PreflightStatus,
    SqlMetadataOutput,
)
from application_sdk.testing.preflight import PreflightOutcomeCapture


class _StubHandler(Handler):
    """Records the preflight input it was called with."""

    def __init__(self) -> None:
        super().__init__()
        self.preflight_input: PreflightInput | None = None

    async def test_auth(self, input: AuthInput) -> AuthOutput:
        return AuthOutput(status=AuthStatus.SUCCESS, message="ok")

    async def preflight_check(self, input: PreflightInput) -> PreflightOutput:
        self.preflight_input = input
        return PreflightOutput(status=PreflightStatus.READY, checks=[])

    async def fetch_metadata(self, input: MetadataInput) -> SqlMetadataOutput:
        return SqlMetadataOutput(objects=[])


def _gate(handler: Handler, *, verify_storage: bool = False):
    activity = build_preflight_gate_activity(
        handler, app_name="myapp", verify_storage=verify_storage
    )
    assert getattr(activity, "__temporal_activity_definition").name == "myapp:preflight"
    return activity


class _VerdictHandler(DefaultHandler):
    """Returns a fixed PreflightOutput, to drive the gate's block decision."""

    def __init__(self, output: PreflightOutput) -> None:
        self._output = output

    async def preflight_check(self, input: PreflightInput) -> PreflightOutput:
        return self._output


def _verdict_gate(
    output: PreflightOutput, *, mode: PreflightGateMode = PreflightGateMode.HARD
):
    return build_preflight_gate_activity(
        _VerdictHandler(output), app_name="myapp", mode=mode
    )


def _outcome_event(capture: PreflightOutcomeCapture) -> dict[str, Any] | None:
    """The first outcome row the real sink received, or ``None`` if none was.

    Reads the shared ``capture_preflight_outcomes`` fixture, so a connector
    suite and this one read the row the same way, at every level it can arrive at.
    """
    rows = capture.rows
    return rows[0] if rows else None


_GATE = "application_sdk.execution._temporal.preflight_gate"
