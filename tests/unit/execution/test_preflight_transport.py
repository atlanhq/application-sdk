"""The gate reaches the handler only through ``PreflightTransport`` (FND-3280).

The transport here is a plain object — not a ``Handler`` — so a gate that still
reached around the seam (``transport.handler``, an ``isinstance`` check, a
``Handler``-only method) would fail these tests rather than pass by accident.
"""

from __future__ import annotations

import sys
import types
from typing import Any
from unittest import mock

import pytest

from application_sdk.app.base import App
from application_sdk.app.entrypoint import entrypoint
from application_sdk.contracts.base import Input, Output
from application_sdk.errors.leaves import InternalError
from application_sdk.execution._temporal import preflight_gate
from application_sdk.execution._temporal.preflight_gate import (
    PreflightGateInput,
    build_preflight_gate_activity,
    build_preflight_warmup_activity,
)
from application_sdk.execution._temporal.preflight_transport import (
    InProcessPreflightTransport,
    PreflightTransport,
)
from application_sdk.execution._temporal.worker import create_worker
from application_sdk.handler.base import DefaultHandler
from application_sdk.handler.context import HandlerContext, bind_invocation_context
from application_sdk.handler.contracts import (
    CheckTier,
    PreflightCheck,
    PreflightInput,
    PreflightOutput,
    PreflightStatus,
    WarmupInput,
    WarmupObservation,
    WarmupState,
)
from tests.unit.handler._service_support import _install_fake_app_module


class _RecordingTransport:
    """A transport with no handler behind it: records each call, answers fixed."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, PreflightInput | WarmupInput]] = []

    async def preflight_check(self, input: PreflightInput) -> PreflightOutput:
        self.calls.append(("preflight_check", input))
        # Answers only the tiers asked for, as the post-call tier check requires.
        return PreflightOutput(
            status=PreflightStatus.READY,
            checks=[PreflightCheck(name="reachable", passed=True)]
            if CheckTier.PREFLIGHT in input.tiers
            else [],
        )

    async def warmup(self, input: WarmupInput) -> WarmupObservation:
        self.calls.append(("warmup", input))
        return WarmupObservation(state=WarmupState.READY)


def _as_transport(transport: PreflightTransport) -> PreflightTransport:
    """Typed identity: pyright checks each argument satisfies the protocol."""
    return transport


class TestTheGateCallsOnlyTheTransport:
    async def test_the_check_activity_returns_the_transports_verdict(self) -> None:
        transport = _RecordingTransport()
        gate = build_preflight_gate_activity(_as_transport(transport), "myapp")
        with mock.patch.object(preflight_gate, "logger"):
            result = await gate(PreflightGateInput(entrypoint="crawl"))
        assert result.status is PreflightStatus.READY
        assert [c.name for c in result.checks] == ["reachable"]
        # The probe is its own activity: the check activity never calls warmup.
        assert [op for op, _ in transport.calls] == ["preflight_check"]
        assert all(seen.entrypoint == "crawl" for _, seen in transport.calls)

    @pytest.mark.parametrize(
        "tiers",
        [None, frozenset({CheckTier.PREFLIGHT}), frozenset({CheckTier.WARMUP})],
        ids=["every-tier", "preflight", "warmup"],
    )
    async def test_no_check_dispatch_calls_warmup(
        self, tiers: frozenset[CheckTier] | None
    ) -> None:
        transport = _RecordingTransport()
        gate = build_preflight_gate_activity(_as_transport(transport), "myapp")
        with mock.patch.object(preflight_gate, "logger"):
            await gate(PreflightGateInput(entrypoint="crawl", tiers=tiers))
        assert [op for op, _ in transport.calls] == ["preflight_check"]

    async def test_the_warmup_activity_calls_the_warmup_operation(self) -> None:
        transport = _RecordingTransport()
        poll = build_preflight_warmup_activity(_as_transport(transport), "myapp")
        polled = await poll(PreflightGateInput(entrypoint="crawl"))
        assert polled.observation.state is WarmupState.READY
        assert [op for op, _ in transport.calls] == ["warmup"]


class _Handler(DefaultHandler):
    async def preflight_check(self, input: PreflightInput) -> PreflightOutput:
        return PreflightOutput(
            status=PreflightStatus.NOT_READY, message=input.entrypoint
        )

    async def warmup(self, input: WarmupInput) -> WarmupObservation:
        return WarmupObservation(state=WarmupState.WARMING, source_state="probe")


class TestTheInProcessTransport:
    async def test_each_call_is_the_handlers_own_answer(self) -> None:
        # No context bound: a direct call that reaches the Handler method
        # works exactly as it did before hooks were resolved here.
        transport = InProcessPreflightTransport(_Handler())
        input = PreflightInput(entrypoint="crawl")
        assert (await transport.preflight_check(input)).message == "crawl"
        warmup = await transport.warmup(WarmupInput(entrypoint="crawl"))
        assert warmup.source_state == "probe"

    async def test_a_direct_call_on_the_default_handler_stays_ready(self) -> None:
        transport = InProcessPreflightTransport(DefaultHandler())
        assert (
            await transport.preflight_check(PreflightInput())
        ).status is PreflightStatus.READY

    async def test_a_bound_context_changes_nothing_for_the_handler(self) -> None:
        transport = InProcessPreflightTransport(_Handler())
        with bind_invocation_context("myapp", []):
            checked = await transport.preflight_check(
                PreflightInput(entrypoint="crawl")
            )
        assert checked.message == "crawl"

    def test_a_handler_satisfies_the_protocol(self) -> None:
        # Structural: existing callers passing a Handler keep type-checking.
        assert _as_transport(DefaultHandler()) is not None


class TestTheTransportHonoursEntrypointHooks:
    """FND-4114: a per-entrypoint ``handler.py`` hook answers through the
    transport, so the gate and SDR honour it as HTTP ``/check`` always has."""

    @pytest.fixture
    def hooks(self, monkeypatch: pytest.MonkeyPatch) -> list[str]:
        seen: list[str] = []
        module = types.ModuleType("fnd4114app.crawl.handler")

        async def preflight_check(
            input: PreflightInput, ctx: HandlerContext
        ) -> PreflightOutput:
            seen.append(f"hook:preflight_check:{ctx.app_name}")
            return PreflightOutput(status=PreflightStatus.READY, message="hook")

        async def warmup(input: WarmupInput, ctx: HandlerContext) -> WarmupObservation:
            seen.append(f"hook:warmup:{ctx.app_name}")
            return WarmupObservation(state=WarmupState.WARMING, source_state="hook")

        module.preflight_check = preflight_check  # type: ignore[attr-defined]
        module.warmup = warmup  # type: ignore[attr-defined]
        for name in ("fnd4114app", "fnd4114app.crawl"):
            pkg = types.ModuleType(name)
            pkg.__path__ = []  # type: ignore[attr-defined]
            monkeypatch.setitem(sys.modules, name, pkg)
        monkeypatch.setitem(sys.modules, "fnd4114app.crawl.handler", module)
        return seen

    async def test_the_hook_answers_for_its_entrypoint(self, hooks: list[str]) -> None:
        transport = InProcessPreflightTransport(_Handler(), app_package="fnd4114app")
        with bind_invocation_context("myapp", []):
            checked = await transport.preflight_check(
                PreflightInput(entrypoint="crawl")
            )
            warmed = await transport.warmup(WarmupInput(entrypoint="crawl"))
        assert checked.message == "hook"
        assert warmed.source_state == "hook"
        assert hooks == ["hook:preflight_check:myapp", "hook:warmup:myapp"]

    async def test_a_hook_with_no_context_bound_is_refused(
        self, hooks: list[str]
    ) -> None:
        # A module hook takes the bound context as its second argument, so an
        # unbound call to one is the surface's bug, named as one, not a crash
        # inside the hook.
        transport = InProcessPreflightTransport(_Handler(), app_package="fnd4114app")
        with pytest.raises(InternalError, match="no HandlerContext bound"):
            await transport.preflight_check(PreflightInput(entrypoint="crawl"))
        with pytest.raises(InternalError, match="no HandlerContext bound"):
            await transport.warmup(WarmupInput(entrypoint="crawl"))
        assert hooks == []

    async def test_other_entrypoints_reach_the_handler(self, hooks: list[str]) -> None:
        transport = InProcessPreflightTransport(_Handler(), app_package="fnd4114app")
        with bind_invocation_context("myapp", []):
            checked = await transport.preflight_check(PreflightInput(entrypoint="load"))
            implicit = await transport.preflight_check(PreflightInput())
        assert checked.message == "load"
        assert implicit.message == ""
        assert hooks == []

    async def test_the_gate_honours_the_hook(self, hooks: list[str]) -> None:
        transport = InProcessPreflightTransport(_Handler(), app_package="fnd4114app")
        gate = build_preflight_gate_activity(transport, "myapp")
        with mock.patch.object(preflight_gate, "logger"):
            result = await gate(PreflightGateInput(entrypoint="crawl"))
        assert result.message == "hook"
        poll = build_preflight_warmup_activity(transport, "myapp")
        polled = await poll(PreflightGateInput(entrypoint="crawl"))
        assert polled.observation.source_state == "hook"
        assert hooks == ["hook:preflight_check:myapp", "hook:warmup:myapp"]


class _In(Input, allow_unbounded_fields=True):
    x: str = ""


class _Out(Output, allow_unbounded_fields=True):
    y: str = ""


class TestTheWorkerWiring:
    def test_the_worker_builds_every_gate_activity_on_the_in_process_transport(
        self,
    ) -> None:
        class _WarmApp(App):
            async def run(self, input: _In) -> _Out:
                return _Out()

        seen: list[Any] = []

        def _gate(transport: Any, *args: Any, **kwargs: Any) -> Any:
            seen.append(transport)
            return real_gate(transport, *args, **kwargs)

        def _warmups(transport: Any, *args: Any, **kwargs: Any) -> Any:
            seen.append(transport)
            return real_warmups(transport, *args, **kwargs)

        real_gate = preflight_gate.build_preflight_gate_activity
        real_warmups = preflight_gate.build_preflight_warmup_activity
        client = mock.MagicMock()
        client.namespace = "default"
        client.service_client.config.target_host = "localhost:7233"
        with (
            mock.patch.object(preflight_gate, "build_preflight_gate_activity", _gate),
            mock.patch.object(
                preflight_gate, "build_preflight_warmup_activity", _warmups
            ),
            mock.patch("application_sdk.execution._temporal.worker.Worker"),
        ):
            create_worker(client, enable_sdr=False)
        assert len(seen) == 2
        assert all(isinstance(t, InProcessPreflightTransport) for t in seen)

    @pytest.mark.parametrize("hooked", [True, False], ids=["hook", "no-hook"])
    def test_an_entrypoint_warmup_hook_turns_the_gates_warmup_on(
        self, monkeypatch: pytest.MonkeyPatch, hooked: bool
    ) -> None:
        # FND-4114: the transport resolves app.<segment>.handler.warmup, so the
        # worker must not skip the warmup activity for an app whose Handler
        # keeps the default warmup but whose entry point has a hook.
        class _HookedWarmApp(App):
            async def run(self, input: _In) -> _Out:
                return _Out()

        if hooked:

            async def warmup(input: WarmupInput, ctx: Any) -> WarmupObservation:
                return WarmupObservation(state=WarmupState.WARMING)

            _install_fake_app_module(monkeypatch, "run", "handler", warmup=warmup)

        seen: dict[str, Any] = {}

        def _warmups(transport: Any, *args: Any, **kwargs: Any) -> Any:
            seen.update(kwargs)
            return real_warmups(transport, *args, **kwargs)

        real_warmups = preflight_gate.build_preflight_warmup_activity
        client = mock.MagicMock()
        client.namespace = "default"
        client.service_client.config.target_host = "localhost:7233"
        with (
            mock.patch.object(
                preflight_gate, "build_preflight_warmup_activity", _warmups
            ),
            mock.patch("application_sdk.execution._temporal.worker.Worker"),
        ):
            create_worker(client, enable_sdr=False)
        assert seen["has_warmup"] is hooked

    def test_warmup_discovery_reads_the_version_the_worker_serves(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # Versions registered out of semver order: the latest (served) one
        # adds the entry point with the warmup hook. list_all() yields the
        # older version last, so reading it would miss the hook.
        class _Latest(App):
            name = "fnd4114-versioned"
            version = "2.0.0"

            @entrypoint(name="crawl", default=True)
            async def crawl(self, input: _In) -> _Out:
                return _Out()

            @entrypoint(name="warmed")
            async def warmed(self, input: _In) -> _Out:
                return _Out()

        class _Older(App):
            name = "fnd4114-versioned"
            version = "1.0.0"

            @entrypoint(name="crawl", default=True)
            async def crawl(self, input: _In) -> _Out:
                return _Out()

        async def warmup(input: WarmupInput, ctx: Any) -> WarmupObservation:
            return WarmupObservation(state=WarmupState.WARMING)

        _install_fake_app_module(monkeypatch, "warmed", "handler", warmup=warmup)
        seen: dict[str, Any] = {}

        def _warmups(transport: Any, *args: Any, **kwargs: Any) -> Any:
            seen.update(kwargs)
            return real_warmups(transport, *args, **kwargs)

        real_warmups = preflight_gate.build_preflight_warmup_activity
        client = mock.MagicMock()
        client.namespace = "default"
        client.service_client.config.target_host = "localhost:7233"
        with (
            mock.patch.object(
                preflight_gate, "build_preflight_warmup_activity", _warmups
            ),
            mock.patch("application_sdk.execution._temporal.worker.Worker"),
        ):
            create_worker(client, enable_sdr=False)
        assert seen["has_warmup"] is True
