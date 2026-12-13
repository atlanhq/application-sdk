"""HTTP ``/workflows/v1/check`` on the shared preflight runner (FND-4114).

The route now runs the handler through
:func:`~application_sdk.preflight.runner.run_preflight`, so it gains a budget
it never had (the request's ``timeout_seconds``, clamped), the runner's typed
output check and its hook resolution through the transport. The HTTP status
mapping is unchanged: a budget overrun is TIMEOUT, answered 504.
"""

from __future__ import annotations

import asyncio
from unittest import mock

import pytest

from application_sdk.handler import routes
from application_sdk.handler.base import DefaultHandler
from application_sdk.handler.context import HandlerContext
from application_sdk.handler.contracts import (
    PreflightCheck,
    PreflightInput,
    PreflightOutput,
    PreflightStatus,
)
from application_sdk.preflight.runner import (
    CHECK_BUDGET_MAX_SECONDS,
    CHECK_BUDGET_MIN_SECONDS,
    check_budget_seconds,
)
from tests.unit.handler._service_support import (
    _install_fake_app_module,
    _make_client,
)


class _RecordingHandler(DefaultHandler):
    def __init__(self) -> None:
        super().__init__()
        self.seen: list[PreflightInput] = []

    async def preflight_check(self, input: PreflightInput) -> PreflightOutput:
        self.seen.append(input)
        return PreflightOutput(
            status=PreflightStatus.READY,
            checks=[PreflightCheck(name="reachable", passed=True)],
        )


class _SlowHandler(DefaultHandler):
    async def preflight_check(self, input: PreflightInput) -> PreflightOutput:
        await asyncio.sleep(30)
        return PreflightOutput(status=PreflightStatus.READY)


class _UntypedHandler(DefaultHandler):
    async def preflight_check(self, input: PreflightInput) -> PreflightOutput:
        return {"status": "ready"}  # type: ignore[return-value]


class TestCheckBudgetSeconds:
    @pytest.mark.parametrize(
        ("requested", "expected"),
        [
            (60, 60),
            (1, CHECK_BUDGET_MIN_SECONDS),
            (0, CHECK_BUDGET_MIN_SECONDS),
            (10_000, CHECK_BUDGET_MAX_SECONDS),
            ("not a number", 60),
            (None, 60),
            (True, 60),
        ],
    )
    def test_the_request_timeout_is_clamped(
        self, requested: object, expected: int
    ) -> None:
        assert check_budget_seconds(requested) == expected


class TestCheckRunsOnTheRunner:
    def test_the_handler_is_told_the_runs_budget(self) -> None:
        handler = _RecordingHandler()
        client = _make_client(handler)
        response = client.post(
            "/workflows/v1/check", json={"credentials": [], "timeout_seconds": 10_000}
        )
        assert response.status_code == 200
        (seen,) = handler.seen
        # Clamped to the ceiling, less the moment the run took to start.
        assert CHECK_BUDGET_MAX_SECONDS - 1 <= seen.timeout_seconds
        assert seen.timeout_seconds <= CHECK_BUDGET_MAX_SECONDS

    def test_a_budget_overrun_answers_504_with_a_timeout_verdict(self) -> None:
        client = _make_client(_SlowHandler())
        # One second, so the test does not wait the 60s default.
        with mock.patch.object(routes, "check_budget_seconds", return_value=1):
            response = client.post("/workflows/v1/check", json={"credentials": []})
        assert response.status_code == 504
        body = response.json()
        assert body["success"] is False
        assert body["preflight"]["status"] == "not_ready"
        assert body["error"]["category"] == "TIMEOUT"
        assert "1s budget" in body["detail"]

    def test_an_untyped_return_is_the_handlers_internal_fault(self) -> None:
        client = _make_client(_UntypedHandler())
        response = client.post("/workflows/v1/check", json={"credentials": []})
        assert response.status_code == 500
        body = response.json()
        assert body["error"]["category"] == "INTERNAL"
        assert "not a PreflightOutput" in body["detail"]

    def test_the_handler_runs_in_the_routes_own_context(self) -> None:
        # The runner rebinds nothing on HTTP: the handler's context is the one
        # the route built, so its request id is the outcome row's.
        seen: list[HandlerContext] = []

        class _ContextHandler(DefaultHandler):
            async def preflight_check(self, input: PreflightInput) -> PreflightOutput:
                seen.append(self.context)
                return PreflightOutput(status=PreflightStatus.READY)

        client = _make_client(_ContextHandler())
        with mock.patch("application_sdk.handler.service.logger") as ml:
            response = client.post("/workflows/v1/check", json={"credentials": []})
        assert response.status_code == 200
        event = next(
            c.kwargs
            for c in ml.info.call_args_list
            if c.args and c.args[0] == "Preflight check outcome"
        )
        (context,) = seen
        assert context.app_name == "test-app"
        assert context.request_id_str == event["request_id"]

    def test_an_entrypoint_hook_answers_through_the_runner(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async def preflight_check(
            input: PreflightInput, ctx: HandlerContext
        ) -> PreflightOutput:
            return PreflightOutput(
                status=PreflightStatus.READY,
                message=f"hook {ctx.app_name} {input.timeout_seconds}",
                checks=[PreflightCheck(name="hooked", passed=True)],
            )

        _install_fake_app_module(
            monkeypatch, "fnd-4114-ep", "handler", preflight_check=preflight_check
        )
        handler = _RecordingHandler()
        client = _make_client(handler)
        response = client.post(
            "/workflows/v1/check",
            json={"credentials": [], "entrypoint": "fnd-4114-ep"},
        )
        assert response.status_code == 200
        body = response.json()
        assert body["data"]["hooked"]["success"] is True
        assert body["preflight"]["message"].startswith("hook test-app ")
        assert handler.seen == []
