"""The gate's app identity comes from its build, never from module scope (FND-4116).

The persisted verdict and the handler's invocation context both name the app
the gate was built for. On a worker that is this process's own app, read once
when the gate is built; nothing in the activity or the runner reads
``APP_ID`` or ``APPLICATION_VERSION`` per run.
"""

from __future__ import annotations

from unittest import mock

import pytest

from application_sdk.execution._temporal.preflight_gate import (
    PreflightGateInput,
    build_preflight_gate_activity,
)
from application_sdk.handler.context import AppIdentity, get_handler_context
from application_sdk.handler.contracts import (
    PreflightInput,
    PreflightOutput,
    PreflightStatus,
    WarmupInput,
    WarmupObservation,
    WarmupState,
)
from tests.unit.execution._preflight_gate_activity_support import _GATE


class _RecordingHandler:
    """Records the invocation context the gate bound around its call."""

    def __init__(self) -> None:
        self.seen: list[tuple[str, str | None, str | None]] = []

    async def preflight_check(self, input: PreflightInput) -> PreflightOutput:
        ctx = get_handler_context()
        assert ctx is not None
        self.seen.append((ctx.app_name, ctx.app_id, ctx.app_version))
        return PreflightOutput(status=PreflightStatus.READY)

    async def warmup(self, input: WarmupInput) -> WarmupObservation:
        return WarmupObservation(state=WarmupState.READY)


class TestGateIdentity:
    async def test_persist_and_context_read_the_identity_it_was_built_with(
        self, capture_preflight_outcomes
    ) -> None:
        handler = _RecordingHandler()
        gate = build_preflight_gate_activity(
            handler,
            "myapp",
            identity=AppIdentity("myapp", app_id="app-id-123", version="1.2.3"),
        )
        with mock.patch(f"{_GATE}.persist_check_result") as persist:
            await gate(PreflightGateInput())
        assert handler.seen == [("myapp", "app-id-123", "1.2.3")]
        assert persist.call_args.kwargs["app_id"] == "app-id-123"
        assert persist.call_args.kwargs["app_version"] == "1.2.3"

    async def test_without_one_it_is_this_process_read_at_build(
        self, capture_preflight_outcomes, monkeypatch
    ) -> None:
        monkeypatch.setattr("application_sdk.constants.APP_ID", "built-id")
        monkeypatch.setattr("application_sdk.constants.APPLICATION_VERSION", "9.9.9")
        handler = _RecordingHandler()
        gate = build_preflight_gate_activity(handler, "myapp")
        # Read once, at build: a later change to the process values is not
        # read per run.
        monkeypatch.setattr("application_sdk.constants.APP_ID", "changed-id")
        with mock.patch(f"{_GATE}.persist_check_result") as persist:
            await gate(PreflightGateInput())
        assert handler.seen == [("myapp", "built-id", "9.9.9")]
        assert persist.call_args.kwargs["app_id"] == "built-id"

    async def test_an_unset_app_id_persists_as_before(
        self, capture_preflight_outcomes, monkeypatch
    ) -> None:
        monkeypatch.setattr("application_sdk.constants.APP_ID", "")
        monkeypatch.setattr("application_sdk.constants.APPLICATION_VERSION", "")
        gate = build_preflight_gate_activity(_RecordingHandler(), "myapp")
        with mock.patch(f"{_GATE}.persist_check_result") as persist:
            await gate(PreflightGateInput())
        assert persist.call_args.kwargs["app_id"] == ""
        assert persist.call_args.kwargs["app_version"] == ""

    def test_an_identity_for_another_app_is_refused(self) -> None:
        with pytest.raises(ValueError, match="not the gate's app"):
            build_preflight_gate_activity(
                _RecordingHandler(), "myapp", identity=AppIdentity("other-app")
            )


class TestWorkerAppIdentity:
    def test_it_reads_the_process_values(self, monkeypatch) -> None:
        from application_sdk.execution._temporal.preflight_gate import (
            worker_app_identity,
        )

        monkeypatch.setattr("application_sdk.constants.APP_ID", "proc-id")
        monkeypatch.setattr("application_sdk.constants.APPLICATION_VERSION", "2.0.0")
        assert worker_app_identity("app-c") == AppIdentity(
            "app-c", app_id="proc-id", version="2.0.0"
        )

    def test_unset_process_values_read_as_none(self, monkeypatch) -> None:
        from application_sdk.execution._temporal.preflight_gate import (
            worker_app_identity,
        )

        monkeypatch.setattr("application_sdk.constants.APP_ID", "")
        monkeypatch.setattr("application_sdk.constants.APPLICATION_VERSION", "")
        assert worker_app_identity("app-d") == AppIdentity("app-d")

    def test_the_deprecated_reexports_still_resolve(self) -> None:
        from application_sdk import constants
        from application_sdk.execution._temporal import preflight_gate

        with pytest.warns(DeprecationWarning, match="Will be removed in v4.0.0"):
            assert preflight_gate.APP_ID == constants.APP_ID
        with pytest.warns(DeprecationWarning, match="Will be removed in v4.0.0"):
            assert preflight_gate.APPLICATION_VERSION == constants.APPLICATION_VERSION


class TestWarmupIdentity:
    def test_an_identity_for_another_app_is_refused(self) -> None:
        from application_sdk.execution._temporal.preflight_gate import (
            build_preflight_warmup_activity,
        )

        with pytest.raises(ValueError, match="not the warmup's app"):
            build_preflight_warmup_activity(
                _RecordingHandler(), "myapp", identity=AppIdentity("other-app")
            )
