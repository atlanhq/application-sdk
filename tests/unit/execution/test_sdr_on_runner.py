"""SDR test-connection on the shared preflight runner (FND-4114).

The activity now calls the handler through
:func:`~application_sdk.preflight.runner.run_preflight` and the in-process
transport, so it honours a per-entrypoint ``handler.py`` hook as HTTP
``/check`` does, and gains the interactive surfaces' budget.
"""

from __future__ import annotations

import asyncio
import sys
import time
import types
from datetime import timedelta
from unittest import mock

import pytest

from application_sdk.execution._temporal import sdr
from application_sdk.execution._temporal.sdr import (
    SDR_PREFLIGHT_ACTIVITY,
    SdrStorageCheck,
    build_sdr_activities,
)
from application_sdk.execution.errors import ApplicationError
from application_sdk.handler.base import DefaultHandler
from application_sdk.handler.context import HandlerContext
from application_sdk.handler.contracts import (
    CheckTier,
    PreflightCheck,
    PreflightInput,
    PreflightOutput,
    PreflightStatus,
)
from application_sdk.preflight.runner import CHECK_BUDGET_MAX_SECONDS, RunBudget


class _Handler(DefaultHandler):
    async def preflight_check(self, input: PreflightInput) -> PreflightOutput:
        return PreflightOutput(
            status=PreflightStatus.READY,
            message="handler",
            checks=[PreflightCheck(name="reachable", passed=True)],
        )


def _preflight(handler: DefaultHandler, app_package: str = "app"):
    activities = build_sdr_activities(handler, "myapp", app_package=app_package)
    return next(
        a
        for a in activities
        if getattr(a, "__temporal_activity_definition").name == SDR_PREFLIGHT_ACTIVITY
    )


@pytest.fixture
def hook(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    seen: list[str] = []
    module = types.ModuleType("fnd4114sdr.crawl.handler")

    async def preflight_check(
        input: PreflightInput, ctx: HandlerContext
    ) -> PreflightOutput:
        seen.append(ctx.app_name)
        return PreflightOutput(
            status=PreflightStatus.READY,
            message="hook",
            checks=[PreflightCheck(name="hooked", passed=True)],
        )

    module.preflight_check = preflight_check  # type: ignore[attr-defined]
    for name in ("fnd4114sdr", "fnd4114sdr.crawl"):
        pkg = types.ModuleType(name)
        pkg.__path__ = []  # type: ignore[attr-defined]
        monkeypatch.setitem(sys.modules, name, pkg)
    monkeypatch.setitem(sys.modules, "fnd4114sdr.crawl.handler", module)
    return seen


class TestSdrPreflightOnTheRunner:
    async def test_an_entrypoint_hook_answers_test_connection(
        self, hook: list[str]
    ) -> None:
        preflight = _preflight(_Handler(), app_package="fnd4114sdr")
        result = await preflight(PreflightInput(entrypoint="crawl"))
        assert result.message == "hook"
        assert [c.name for c in result.checks] == ["hooked"]
        assert hook == ["myapp"]

    async def test_other_entrypoints_reach_the_handler(self, hook: list[str]) -> None:
        preflight = _preflight(_Handler(), app_package="fnd4114sdr")
        result = await preflight(PreflightInput(entrypoint="load"))
        assert result.message == "handler"
        assert hook == []

    async def test_a_budget_overrun_raises_timeout_and_writes_a_crash_row(
        self,
    ) -> None:
        class _Slow(DefaultHandler):
            async def preflight_check(self, input: PreflightInput) -> PreflightOutput:
                await asyncio.sleep(30)
                return PreflightOutput(status=PreflightStatus.READY)

        preflight = _preflight(_Slow())
        with (
            mock.patch.object(sdr, "_sdr_check_budget_seconds", return_value=1),
            mock.patch.object(sdr, "logger") as ml,
            pytest.raises(ApplicationError, match="1s budget") as exc_info,
        ):
            await preflight(PreflightInput())
        assert exc_info.value.type == "AppTimeoutError"
        assert any(
            c.args and c.args[0] == "Preflight check outcome"
            for c in ml.error.call_args_list
        )

    async def test_rows_outside_the_requested_tiers_are_no_verdict(self) -> None:
        class _Unfiltered(DefaultHandler):
            async def preflight_check(self, input: PreflightInput) -> PreflightOutput:
                return PreflightOutput(
                    status=PreflightStatus.READY,
                    checks=[
                        PreflightCheck(
                            name="compute", passed=True, tier=CheckTier.WARMUP
                        )
                    ],
                )

        preflight = _preflight(_Unfiltered())
        with (
            mock.patch.object(sdr, "logger"),
            pytest.raises(ApplicationError, match="outside the requested tiers"),
        ):
            await preflight(PreflightInput(tiers=frozenset({CheckTier.PREFLIGHT})))


class TestSdrCheckBudgetSeconds:
    def test_follows_the_request_like_http(self) -> None:
        assert sdr._sdr_check_budget_seconds(60) == 60
        assert sdr._sdr_check_budget_seconds(10_000) == CHECK_BUDGET_MAX_SECONDS - (
            sdr._SDR_BUDGET_MARGIN_SECONDS
        )

    def test_stays_inside_the_activitys_start_to_close(self) -> None:
        with mock.patch.object(sdr, "_PREFLIGHT_START_TO_CLOSE", timedelta(seconds=40)):
            assert sdr._sdr_check_budget_seconds(60) == 40 - (
                sdr._SDR_BUDGET_MARGIN_SECONDS
            )


class TestSdrStorageCheckStaysInTheBudget:
    """lens F-0ae207: the object-store probes run inside the run's budget."""

    async def test_a_hung_store_gives_an_unverified_row_at_the_budget(self) -> None:
        cancelled = asyncio.Event()

        async def _hang(_infra: object) -> list[object]:
            try:
                await asyncio.sleep(30)
            except asyncio.CancelledError:
                cancelled.set()
                raise
            return []

        result = PreflightOutput(status=PreflightStatus.READY)
        # A clock that never advances: the probe always starts with the whole
        # 0.2s, however long the runner takes to reach it. On the real clock a
        # slow runner spends the budget first, the probe is never started, and
        # ``cancelled`` is never set. The 0.2s wait itself is a relative timeout.
        budget = RunBudget(seconds=0.2, started=0.0, clock=lambda: 0.0)
        with (
            mock.patch.object(sdr, "check_object_store_access", _hang),
            mock.patch.object(sdr, "get_infrastructure", return_value=None),
            mock.patch.object(sdr, "logger"),
        ):
            downgraded = await SdrStorageCheck().append(result, budget)
        # The probe was abandoned at the budget, not awaited to its end.
        await asyncio.wait_for(cancelled.wait(), timeout=5)
        assert downgraded is False
        assert result.status is PreflightStatus.READY
        (row,) = result.checks
        assert row.name == sdr.SDR_STORAGE_UNVERIFIED_CHECK_NAME
        assert row.passed is False
        assert row.error is not None
        assert row.error.category.value == "TIMEOUT"

    async def test_no_budget_left_never_starts_the_probes(self) -> None:
        calls: list[object] = []

        async def _probe(infra: object) -> list[object]:
            calls.append(infra)
            return []

        result = PreflightOutput(status=PreflightStatus.READY)
        budget = RunBudget(seconds=1, started=time.monotonic() - 5)
        with (
            mock.patch.object(sdr, "check_object_store_access", _probe),
            mock.patch.object(sdr, "get_infrastructure", return_value=None),
            mock.patch.object(sdr, "logger"),
        ):
            await SdrStorageCheck().append(result, budget)
        await asyncio.sleep(0)
        assert calls == []
        assert [c.name for c in result.checks] == [
            sdr.SDR_STORAGE_UNVERIFIED_CHECK_NAME
        ]

    @pytest.mark.parametrize(
        ("sdr_mode", "remaining", "expected"),
        [(False, 60.0, 0.0), (True, 60.0, 15.0), (True, 10.0, 5.0)],
    )
    def test_reserves_time_only_in_sdr_mode(
        self, sdr_mode: bool, remaining: float, expected: float
    ) -> None:
        with mock.patch("application_sdk.constants.ENABLE_ATLAN_UPLOAD", sdr_mode):
            assert SdrStorageCheck().reserve_seconds(remaining) == expected
