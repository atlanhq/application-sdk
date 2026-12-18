"""The preflight scenario harness runs the real runner on both surfaces, and fails when it should.

The first class is the SDK proving the scenarios it owns (hung probe,
cancellation, budget overrun, malformed output) once, on the worker gate and the
hosted ASGI app, through ``run_preflight_scenarios``: the same call an app makes
against its own handler. The rest pin the harness's own judgement red: each
regression it exists to catch, introduced on purpose, has to fail the cell.
"""

from __future__ import annotations

import asyncio
from typing import Any

import msgspec
import pytest

from application_sdk.errors.leaves import AuthError, SourceUnavailableError
from application_sdk.execution._temporal import preflight_gate
from application_sdk.handler.base import DefaultHandler
from application_sdk.handler.contracts import (
    PreflightCheck,
    PreflightInput,
    PreflightOutput,
    PreflightStatus,
)
from application_sdk.infrastructure.context import (
    InfrastructureContext,
    clear_infrastructure,
    get_infrastructure,
    set_infrastructure,
)
from application_sdk.observability.events import PREFLIGHT_OUTCOME_EVENT
from application_sdk.testing import preflight_harness
from application_sdk.testing._preflight_capture import outcome_row_capture
from application_sdk.testing.preflight import (
    PreflightFault,
    PreflightScenarioReport,
    PreflightScenarioResult,
    PreflightSurface,
    run_preflight_scenarios,
)

_PASSWORD = "synthetic-correct-password"
_CREDENTIALS = {"host": "db.example", "username": "reader", "password": _PASSWORD}
_UNREACHABLE = {**_CREDENTIALS, "host": "unreachable.example"}


def _failed(name: str, error: Any) -> PreflightCheck:
    return PreflightCheck(name=name, passed=False, error=error.to_failure_details())


class _SourceHandler(DefaultHandler):
    """A handler that classifies its source the way an app should.

    Stands in for an app: an unreachable host is a returned
    SOURCE_UNAVAILABLE row, a wrong password a raised ``AuthError``.
    """

    async def preflight_check(self, input: PreflightInput) -> PreflightOutput:
        creds = {c.key: c.value for c in input.credentials}
        if creds.get("host") == "unreachable.example":
            return PreflightOutput(
                status=PreflightStatus.NOT_READY,
                checks=[
                    _failed(
                        "connectivity",
                        SourceUnavailableError(message="Could not connect"),
                    )
                ],
            )
        if creds.get("password") != _PASSWORD:
            raise AuthError(message="The source refused the login")
        return PreflightOutput(
            status=PreflightStatus.READY,
            checks=[PreflightCheck(name="connectivity", passed=True)],
        )


async def _run(
    handler: Any,
    faults: list[PreflightFault],
    surfaces: list[PreflightSurface] | None = None,
    **kwargs: Any,
) -> PreflightScenarioReport:
    return await run_preflight_scenarios(
        handler,
        app_name="harness-app",
        credentials=kwargs.pop("credentials", _CREDENTIALS),
        unreachable_credentials=kwargs.pop("unreachable_credentials", _UNREACHABLE),
        faults=faults,
        surfaces=surfaces,
        check=kwargs.pop("check", False),
        **kwargs,
    )


_CELLS = [
    pytest.param(fault, surface, id=f"{fault.value}-{surface.value}")
    for fault in PreflightFault
    for surface in PreflightSurface
]

#: How late past the budget a cell's surface may answer, and how long an
#: abandoned probe gets to stop. Wider than the harness's 1s default on
#: purpose: that measures the runner's scheduling as much as the surface, and
#: loaded CI legs answered the hung and overrun cells 1.2 to 4.6s past the
#: budget with nothing wrong. 15s is three times the worst seen, yet keeps a
#: regressed overrun cell (budget, then two probe waits) near 35s, well inside
#: the per-test timeout. The bar's own arithmetic is held exactly by
#: TestTheLatenessBar, on an elapsed time it is handed rather than a clock.
_CELL_TOLERANCE_SECONDS = 15.0


class TestEveryScenarioPassesOnBothSurfaces:
    """The SDK's own proof of each scenario, one cell per test so xdist spreads
    the two budget-long ones (hung probe, overrun) across workers."""

    @pytest.mark.parametrize(("fault", "surface"), _CELLS)
    async def test_cell(self, fault: PreflightFault, surface: PreflightSurface) -> None:
        report = await _run(
            _SourceHandler(),
            [fault],
            [surface],
            tolerance_seconds=_CELL_TOLERANCE_SECONDS,
        )
        result = report.result(fault, surface)
        assert result.passed, result.describe()

    async def test_the_cells_record_what_each_surface_answered(self) -> None:
        report = await _run(
            _SourceHandler(),
            [PreflightFault.AUTH_FAILURE, PreflightFault.MALFORMED_OUTPUT],
        )
        gate_auth = report.result(PreflightFault.AUTH_FAILURE, PreflightSurface.GATE)
        assert (gate_auth.status, gate_auth.category, gate_auth.outcome) == (
            "not_ready",
            "AUTH",
            "blocked",
        )
        hosted_malformed = report.result(
            PreflightFault.MALFORMED_OUTPUT, PreflightSurface.HOSTED
        )
        assert (hosted_malformed.category, hosted_malformed.http_status) == (
            "INTERNAL",
            500,
        )


class TestTheHarnessFailsAHandlerThatMisbehaves:
    async def test_a_handler_with_no_checks_fails_auth_and_unreachable(self) -> None:
        # DefaultHandler answers READY for anything: an app that ships no
        # preflight cannot tell a wrong password from a right one.
        report = await _run(
            None,
            [
                PreflightFault.NONE,
                PreflightFault.AUTH_FAILURE,
                PreflightFault.UNREACHABLE_SOURCE,
            ],
        )
        assert {(r.fault, r.surface) for r in report.failures} == {
            (fault, surface)
            for fault in (
                PreflightFault.AUTH_FAILURE,
                PreflightFault.UNREACHABLE_SOURCE,
            )
            for surface in PreflightSurface
        }
        problems = report.result(
            PreflightFault.AUTH_FAILURE, PreflightSurface.GATE
        ).problems
        assert any("status 'ready'" in p for p in problems), problems
        assert any("outcome 'proceeded'" in p for p in problems), problems

    async def test_a_misclassified_auth_failure_fails(self) -> None:
        class _CallsEverythingUnreachable(_SourceHandler):
            async def preflight_check(self, input: PreflightInput) -> PreflightOutput:
                return PreflightOutput(
                    status=PreflightStatus.NOT_READY,
                    checks=[
                        _failed("login", SourceUnavailableError(message="no luck"))
                    ],
                )

        report = await _run(
            _CallsEverythingUnreachable(), [PreflightFault.AUTH_FAILURE]
        )
        for surface in PreflightSurface:
            result = report.result(PreflightFault.AUTH_FAILURE, surface)
            assert any(
                "category 'SOURCE_UNAVAILABLE', expected 'AUTH'" in p
                for p in result.problems
            ), result.describe()

    async def test_a_failed_check_without_a_typed_error_fails(self) -> None:
        class _Untyped(_SourceHandler):
            async def preflight_check(self, input: PreflightInput) -> PreflightOutput:
                return PreflightOutput(
                    status=PreflightStatus.NOT_READY,
                    checks=[PreflightCheck(name="login", passed=False)],
                )

        report = await _run(
            _Untyped(), [PreflightFault.AUTH_FAILURE], [PreflightSurface.HOSTED]
        )
        result = report.result(PreflightFault.AUTH_FAILURE, PreflightSurface.HOSTED)
        assert any("without a typed error: login" in p for p in result.problems), (
            result.describe()
        )

    async def test_a_secret_in_an_unredacted_field_fails(self) -> None:
        # The runner masks a secret in every free-text field; a check *name*
        # is not free text, so a handler that puts one there leaks it.
        class _Leaky(_SourceHandler):
            async def preflight_check(self, input: PreflightInput) -> PreflightOutput:
                password = {c.key: c.value for c in input.credentials}["password"]
                return PreflightOutput(
                    status=PreflightStatus.READY,
                    checks=[PreflightCheck(name=f"login-{password}", passed=True)],
                )

        report = await _run(_Leaky(), [PreflightFault.NONE])
        for surface in PreflightSurface:
            result = report.result(PreflightFault.NONE, surface)
            assert "a credential's secret value reached the output" in (
                result.problems
            ), result.describe()

    @pytest.mark.parametrize(
        ("password", "name", "leaks"),
        [
            # Short: a token of its own is a leak.
            pytest.param("abc", "abc", True, id="short-token"),
            # Short: inside a word it is not, as the runner masks it.
            pytest.param("abc", "fabcde", False, id="short-in-word"),
            # JSON escapes the quote in the body and the row; the value a
            # client decodes is still the secret.
            pytest.param('a"bcd', 'login a"bcd', True, id="json-escaped"),
        ],
    )
    async def test_the_leak_check_reads_decoded_values_by_the_runners_rule(
        self, password: str, name: str, leaks: bool
    ) -> None:
        class _Named(DefaultHandler):
            async def preflight_check(self, input: PreflightInput) -> PreflightOutput:
                return PreflightOutput(
                    status=PreflightStatus.READY,
                    checks=[PreflightCheck(name=name, passed=True)],
                )

        report = await _run(
            _Named(),
            [PreflightFault.NONE],
            credentials={"host": "db.example", "password": password},
        )
        for surface in PreflightSurface:
            result = report.result(PreflightFault.NONE, surface)
            found = "a credential's secret value reached the output" in result.problems
            assert found is leaks, result.describe()


class TestTheHarnessFailsARunnerThatRegresses:
    """Break the runner the way each SDK-owned scenario guards against, and the
    harness must notice."""

    async def test_a_runner_that_never_cancels_the_probe_fails(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # The pre-FND-5716 shape: the handler call is left running at the
        # deadline instead of being cancelled.
        monkeypatch.setattr(
            "application_sdk.preflight.runner._abandon", lambda _task: None
        )
        report = await _run(
            _SourceHandler(),
            [PreflightFault.BUDGET_OVERRUN],
            [PreflightSurface.HOSTED],
            tolerance_seconds=0.2,
        )
        result = report.result(PreflightFault.BUDGET_OVERRUN, PreflightSurface.HOSTED)
        assert "the runner never asked the overrunning probe to stop" in (
            result.problems
        ), result.describe()

    async def test_a_surface_that_swallows_the_cancellation_fails(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from application_sdk.preflight import runner

        real = runner._call_within

        async def _swallowing(*args: Any, **kwargs: Any) -> tuple[bool, object]:
            try:
                return await real(*args, **kwargs)
            except BaseException:  # noqa: BLE001 — the regression under test
                return True, PreflightOutput(status=PreflightStatus.READY)

        monkeypatch.setattr(runner, "_call_within", _swallowing)
        report = await _run(
            _SourceHandler(), [PreflightFault.CANCELLATION], [PreflightSurface.HOSTED]
        )
        result = report.result(PreflightFault.CANCELLATION, PreflightSurface.HOSTED)
        assert "the caller's cancellation did not reach the caller" in (
            result.problems
        ), result.describe()


class TestTheLatenessBar:
    """A surface that answers later than the budget plus the tolerance fails its
    cell. Judged on a fabricated answer, so the bar is exact and no runner's
    speed is part of the test."""

    _BUDGET_SECONDS = 5
    _TOLERANCE_SECONDS = 1.0

    @classmethod
    async def _judged(cls, answered_after: float) -> PreflightScenarioResult:
        # A hung probe the surface cancelled, answered with a 504 TIMEOUT:
        # everything the cell asks for, so only the lateness can fail it.
        trace = preflight_harness._ProbeTrace()
        trace.cancel_requested.set()
        trace.finished.set()
        cell = preflight_harness._Cell(
            fault=PreflightFault.HUNG_PROBE,
            app_name="harness-app",
            app_package="app",
            entrypoint="",
            budget_seconds=cls._BUDGET_SECONDS,
            credentials=_CREDENTIALS,
            connection_config={},
            handler=DefaultHandler(),
            probe=preflight_harness._InjectedProbe(PreflightFault.HUNG_PROBE, trace),
        )
        observed = preflight_harness._Observed(
            status="not_ready",
            category="TIMEOUT",
            http_status=504,
            elapsed=answered_after,
        )
        return await preflight_harness._judge(
            cell, PreflightSurface.HOSTED, observed, cls._TOLERANCE_SECONDS
        )

    async def test_an_answer_at_the_budget_plus_the_tolerance_passes(self) -> None:
        result = await self._judged(self._BUDGET_SECONDS + self._TOLERANCE_SECONDS)
        assert result.problems == (), result.describe()

    async def test_an_answer_past_the_budget_plus_the_tolerance_fails(self) -> None:
        result = await self._judged(
            self._BUDGET_SECONDS + self._TOLERANCE_SECONDS + 0.5
        )
        assert result.problems == ("answered after 6.50s, past the 5s budget",)


class TestZeroTolerance:
    """A zero tolerance still sees what the probe already recorded: with a
    timeout of 0, ``wait_for`` cancels ``Event.wait()`` before it runs."""

    @staticmethod
    def _probe() -> preflight_harness._InjectedProbe:
        return preflight_harness._InjectedProbe(
            PreflightFault.BUDGET_OVERRUN, preflight_harness._ProbeTrace()
        )

    async def test_a_recorded_cancellation_is_seen(self) -> None:
        probe = self._probe()
        probe.trace.cancel_requested.set()
        assert await preflight_harness._cancel_requested(probe, 0)

    async def test_a_finished_probe_is_seen(self) -> None:
        probe = self._probe()
        probe.trace.finished.set()
        assert await preflight_harness._probe_stopped(probe, 0)

    async def test_nothing_recorded_reads_as_nothing(self) -> None:
        probe = self._probe()
        assert not await preflight_harness._cancel_requested(probe, 0)
        assert not await preflight_harness._probe_stopped(probe, 0)


class TestArguments:
    async def test_unreachable_source_needs_its_credentials(self) -> None:
        with pytest.raises(ValueError, match="unreachable_credentials"):
            await run_preflight_scenarios(
                _SourceHandler(), app_name="harness-app", credentials=_CREDENTIALS
            )

    async def test_auth_failure_needs_a_secret_to_get_wrong(self) -> None:
        with pytest.raises(ValueError, match="bad_credentials"):
            await run_preflight_scenarios(
                _SourceHandler(),
                app_name="harness-app",
                credentials={"host": "db.example"},
                faults=[PreflightFault.AUTH_FAILURE],
            )

    async def test_explicit_bad_credentials_are_used(self) -> None:
        report = await _run(
            _SourceHandler(),
            [PreflightFault.AUTH_FAILURE],
            [PreflightSurface.HOSTED],
            bad_credentials={**_CREDENTIALS, "password": "explicitly-wrong"},
        )
        assert report.passed, [r.describe() for r in report.failures]

    async def test_check_raises_naming_every_failed_cell(self) -> None:
        with pytest.raises(AssertionError) as excinfo:
            await _run(None, [PreflightFault.AUTH_FAILURE], check=True)
        message = str(excinfo.value)
        assert "2 of 2 preflight scenario cell(s) failed" in message
        assert "auth_failure on gate" in message
        assert "auth_failure on hosted" in message

    async def test_the_installed_infrastructure_is_put_back(self) -> None:
        installed = InfrastructureContext()
        set_infrastructure(installed)
        try:
            await _run(_SourceHandler(), [PreflightFault.NONE], [PreflightSurface.GATE])
            assert get_infrastructure() is installed
        finally:
            clear_infrastructure()

    async def test_no_infrastructure_stays_none(self) -> None:
        clear_infrastructure()
        await _run(_SourceHandler(), [PreflightFault.NONE], [PreflightSurface.GATE])
        assert get_infrastructure() is None

    async def test_a_secret_only_in_a_json_string_extra_is_got_wrong(self) -> None:
        # ``extra`` as a JSON string is a legal credential shape; its secret is
        # the one auth_failure must replace, and the shape is kept.
        class _ExtraPassword(DefaultHandler):
            async def preflight_check(self, input: PreflightInput) -> PreflightOutput:
                creds = {c.key: c.value for c in input.credentials}
                if creds.get("extra.password") != _PASSWORD:
                    raise AuthError(message="The source refused the login")
                return PreflightOutput(
                    status=PreflightStatus.READY,
                    checks=[PreflightCheck(name="login", passed=True)],
                )

        report = await _run(
            _ExtraPassword(),
            [PreflightFault.NONE, PreflightFault.AUTH_FAILURE],
            credentials={
                "host": "db.example",
                "extra": msgspec.json.encode({"password": _PASSWORD}).decode(),
            },
        )
        assert report.passed, [r.describe() for r in report.failures]


class TestScopedOutcomeCapture:
    """A scoped capture reads only rows logged inside its own block, so a gate
    run elsewhere in the process (another suite's worker, another harness
    call) cannot add to a cell's exactly-one-row count."""

    async def test_reads_its_own_rows_and_not_a_sibling_tasks(self) -> None:
        inside = asyncio.Event()
        released = asyncio.Event()

        async def _emit(outcome: str) -> None:
            preflight_gate.logger.info(PREFLIGHT_OUTCOME_EVENT, outcome=outcome)

        async def _scoped_run() -> list[dict[str, Any]]:
            with outcome_row_capture(scoped=True) as capture:
                # A task started inside the block (as the gate activity is)
                # inherits the scope.
                await asyncio.ensure_future(_emit("mine"))
                inside.set()
                await released.wait()
            return capture.rows

        async def _sibling() -> None:
            await inside.wait()
            await _emit("someone_elses")
            released.set()

        rows, _ = await asyncio.gather(_scoped_run(), _sibling())
        assert [row["outcome"] for row in rows] == ["mine"]

    async def test_unscoped_reads_every_row_as_the_fixture_always_has(self) -> None:
        released = asyncio.Event()

        async def _sibling() -> None:
            preflight_gate.logger.info(PREFLIGHT_OUTCOME_EVENT, outcome="any")
            released.set()

        with outcome_row_capture() as capture:
            await asyncio.gather(_sibling(), released.wait())
        assert [row["outcome"] for row in capture.rows] == ["any"]


class TestConcurrentRuns:
    async def test_overlapping_runs_keep_their_own_credentials_and_rows(
        self,
    ) -> None:
        # Two apps' runs in one process at once. Each handler accepts only its
        # own password and answers slowly, so the runs overlap; a shared secret
        # store or a shared outcome capture fails one of them.
        def _accepting(password: str) -> DefaultHandler:
            class _Slow(DefaultHandler):
                async def preflight_check(
                    self, input: PreflightInput
                ) -> PreflightOutput:
                    await asyncio.sleep(0.2)
                    creds = {c.key: c.value for c in input.credentials}
                    if creds.get("password") != password:
                        raise AuthError(message="The source refused the login")
                    return PreflightOutput(
                        status=PreflightStatus.READY,
                        checks=[PreflightCheck(name="login", passed=True)],
                    )

            return _Slow()

        installed = InfrastructureContext()
        set_infrastructure(installed)
        try:
            reports = await asyncio.gather(
                *(
                    _run(
                        _accepting(password),
                        [PreflightFault.NONE, PreflightFault.AUTH_FAILURE],
                        [PreflightSurface.GATE],
                        credentials={"host": "db.example", "password": password},
                    )
                    for password in ("first-app-password", "second-app-password")
                )
            )
            for report in reports:
                assert report.passed, [r.describe() for r in report.failures]
            assert get_infrastructure() is installed
        finally:
            clear_infrastructure()
