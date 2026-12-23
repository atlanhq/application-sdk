"""The shared preflight runner (FND-4113), driven directly through a transport.

The gate's own tests (``tests/unit/execution/test_preflight_gate_*``) run the
same code through the gate activity and pin what the gate decides from each
fact. These pin the facts themselves, without Temporal: what the runner
reports for each way a handler call can end, and that it decides nothing.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable

import pytest

from application_sdk.errors.leaves import AuthError, InternalError
from application_sdk.handler.context import AppIdentity
from application_sdk.handler.contracts import (
    ALL_CHECK_TIERS,
    CheckTier,
    HandlerCredential,
    PreflightCheck,
    PreflightInput,
    PreflightOutput,
    PreflightStatus,
    WarmupInput,
    WarmupObservation,
    WarmupState,
)
from application_sdk.preflight import runner
from application_sdk.preflight.runner import (
    CredentialsFailed,
    HandlerRaised,
    OutsideTiers,
    RequestCredentials,
    ResolvedCredentials,
    RunBudget,
    TimedOut,
    Verdict,
    redact_rows,
    run_preflight,
)
from tests.unit.private_stdlib import private_stdlib

_SECRET = "hunter2-synthetic-secret"
_CREDS = [
    HandlerCredential(key="password", value=_SECRET),
    HandlerCredential(key="username", value="svc-user"),
]


class _Transport:
    """Answers with whatever *answer* returns for the input it is given."""

    def __init__(self, answer: Callable[[PreflightInput], Awaitable[object]]) -> None:
        self._answer = answer
        self.inputs: list[PreflightInput] = []

    async def preflight_check(self, input: PreflightInput) -> PreflightOutput:
        self.inputs.append(input)
        return await self._answer(input)  # type: ignore[return-value]

    async def warmup(self, input: WarmupInput) -> WarmupObservation:
        return WarmupObservation(state=WarmupState.READY)


def _returns(output: object) -> _Transport:
    async def answer(_: PreflightInput) -> object:
        return output

    return _Transport(answer)


async def _creds() -> list[HandlerCredential]:
    return list(_CREDS)


class _Source:
    """A CredentialSource that answers with whatever *resolve* returns."""

    def __init__(self, resolve: Callable[[], Awaitable[list[HandlerCredential]]]):
        self._resolve = resolve

    async def resolve(self) -> ResolvedCredentials:
        return ResolvedCredentials(credentials=await self._resolve())


def _build(resolved: ResolvedCredentials, seconds: int) -> PreflightInput:
    return PreflightInput(credentials=resolved.credentials, timeout_seconds=seconds)


class _Clock:
    """A monotonic clock the test moves by hand."""

    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


async def _run(
    transport: _Transport,
    *,
    seconds: float = 30.0,
    clock: Callable[[], float] | None = None,
    tiers: frozenset[CheckTier] = ALL_CHECK_TIERS,
    resolve: Callable[[], Awaitable[list[HandlerCredential]]] = _creds,
    **kwargs: object,
) -> runner.PreflightRun:
    clock = clock or _Clock()
    return await run_preflight(
        transport,
        app=AppIdentity("myapp"),
        budget=RunBudget(seconds=seconds, started=clock(), clock=clock),
        tiers=tiers,
        credentials=_Source(resolve),
        build_input=_build,
        **kwargs,  # type: ignore[arg-type]
    )


class TestAVerdict:
    async def test_a_typed_verdict_is_reported_as_returned(self) -> None:
        output = PreflightOutput(
            status=PreflightStatus.READY,
            checks=[PreflightCheck(name="reachable", passed=True)],
        )
        run = await _run(_returns(output))
        assert isinstance(run, Verdict)
        assert run.output is output
        assert run.platform_failed is False

    async def test_a_verdict_with_no_rows_passes_through(self) -> None:
        # A handler with nothing to probe answers READY with no rows; the
        # runner neither invents a row nor refuses the verdict.
        run = await _run(_returns(PreflightOutput(status=PreflightStatus.READY)))
        assert isinstance(run, Verdict)
        assert run.output.checks == []

    async def test_a_not_ready_verdict_is_a_fact_not_a_decision(self) -> None:
        # The runner never raises or blocks on a verdict: deciding is
        # gate_action()'s, on the surface.
        output = PreflightOutput(
            status=PreflightStatus.NOT_READY,
            checks=[
                PreflightCheck(
                    name="auth",
                    passed=False,
                    error=AuthError(message="bad password").to_failure_details(),
                )
            ],
        )
        run = await _run(_returns(output))
        assert isinstance(run, Verdict)
        assert run.output.status is PreflightStatus.NOT_READY


class TestTypedOutput:
    @pytest.mark.parametrize("returned", [None, {"status": "READY"}, True])
    async def test_an_untyped_return_is_the_handlers_fault(
        self, returned: object
    ) -> None:
        run = await _run(_returns(returned))
        assert isinstance(run, HandlerRaised)
        assert isinstance(run.exc, InternalError)
        assert type(returned).__name__ in run.exc.message
        assert "not a PreflightOutput" in run.exc.message

    async def test_a_raise_is_reported_with_the_exception(self) -> None:
        boom = AuthError(message="denied")

        async def answer(_: PreflightInput) -> object:
            raise boom

        run = await _run(_Transport(answer))
        assert isinstance(run, HandlerRaised)
        assert run.exc is boom


class TestBudget:
    async def test_the_handler_is_told_what_is_left(self) -> None:
        clock = _Clock()

        async def slow_vault() -> list[HandlerCredential]:
            clock.now += 7.5
            return list(_CREDS)

        transport = _returns(PreflightOutput(status=PreflightStatus.READY))
        run = await _run(transport, seconds=30, clock=clock, resolve=slow_vault)
        assert isinstance(run, Verdict)
        assert run.handler_budget == 22
        assert transport.inputs[0].timeout_seconds == 22

    async def test_an_overrun_is_abandoned_at_the_deadline(self) -> None:
        cancelled = asyncio.Event()

        async def hangs(_: PreflightInput) -> object:
            try:
                await asyncio.sleep(30)
            except asyncio.CancelledError:
                cancelled.set()
                raise
            return PreflightOutput(status=PreflightStatus.READY)

        run = await _run(_Transport(hangs), seconds=2.5)
        assert isinstance(run, TimedOut)
        assert run.handler_budget == 2
        assert "2s budget" in run.exc.message
        await asyncio.wait_for(cancelled.wait(), timeout=5)

    async def test_a_handler_that_swallows_cancel_cannot_hold_the_run(self) -> None:
        released = asyncio.Event()

        async def stubborn(_: PreflightInput) -> object:
            # Swallows the runner's cancel and keeps going until the test lets
            # it finish, so the loop can close cleanly.
            try:
                await asyncio.sleep(30)
            except asyncio.CancelledError:
                await released.wait()
            return PreflightOutput(status=PreflightStatus.READY)

        run = await asyncio.wait_for(
            _run(_Transport(stubborn), seconds=2.5), timeout=10
        )
        assert isinstance(run, TimedOut)
        released.set()
        await asyncio.sleep(0)

    async def test_a_platform_reserve_comes_out_of_the_advertised_budget(
        self,
    ) -> None:
        class _Reserving:
            def reserve_seconds(self, remaining: float) -> float:
                return 10.0

            async def append(self, result: PreflightOutput, budget: RunBudget) -> bool:
                return False

        transport = _returns(PreflightOutput(status=PreflightStatus.READY))
        run = await _run(transport, seconds=30, platform_checks=(_Reserving(),))
        assert isinstance(run, Verdict)
        assert transport.inputs[0].timeout_seconds == 20

    async def test_the_handler_budget_is_at_least_one_second(self) -> None:
        clock = _Clock()

        async def slow_vault() -> list[HandlerCredential]:
            clock.now += 29.8
            return list(_CREDS)

        transport = _returns(PreflightOutput(status=PreflightStatus.READY))
        run = await _run(transport, seconds=30, clock=clock, resolve=slow_vault)
        assert isinstance(run, Verdict)
        assert run.handler_budget == 1


class TestCredentials:
    async def test_a_resolver_raise_is_reported_not_raised(self) -> None:
        boom = RuntimeError("vault down")

        async def broken() -> list[HandlerCredential]:
            raise boom

        transport = _returns(PreflightOutput(status=PreflightStatus.READY))
        run = await _run(transport, resolve=broken)
        assert isinstance(run, CredentialsFailed)
        assert run.exc is boom
        assert run.deadline_reached is False
        assert transport.inputs == []

    async def test_a_resolver_that_spends_its_deadline_says_so(self) -> None:
        async def hung() -> list[HandlerCredential]:
            await asyncio.sleep(30)
            return []

        # Real clock: the deadline is the loop's. A 2s budget leaves the
        # handler its 1s floor, so resolution gets 1s.
        transport = _returns(PreflightOutput(status=PreflightStatus.READY))
        run = await run_preflight(
            transport,
            app=AppIdentity("myapp"),
            budget=RunBudget(seconds=2.0, started=runner.time.monotonic()),
            tiers=ALL_CHECK_TIERS,
            credentials=_Source(hung),
            build_input=_build,
        )
        assert isinstance(run, CredentialsFailed)
        assert isinstance(run.exc, TimeoutError)
        assert run.deadline_reached is True
        assert transport.inputs == []


class TestTierFilter:
    async def test_a_row_outside_the_requested_tiers_is_no_verdict(self) -> None:
        output = PreflightOutput(
            status=PreflightStatus.READY,
            checks=[PreflightCheck(name="scan", passed=True, tier=CheckTier.WARMUP)],
        )
        run = await _run(_returns(output), tiers=frozenset({CheckTier.PREFLIGHT}))
        assert isinstance(run, OutsideTiers)
        assert run.names == ["scan"]
        assert "outside the requested tiers: scan" in run.exc.message

    async def test_platform_checks_do_not_run_without_a_verdict(self) -> None:
        appended: list[PreflightOutput] = []

        class _Recording:
            def reserve_seconds(self, remaining: float) -> float:
                return 0.0

            async def append(self, result: PreflightOutput, budget: RunBudget) -> bool:
                appended.append(result)
                return False

        output = PreflightOutput(
            status=PreflightStatus.READY,
            checks=[PreflightCheck(name="scan", passed=True, tier=CheckTier.WARMUP)],
        )
        await _run(
            _returns(output),
            tiers=frozenset({CheckTier.PREFLIGHT}),
            platform_checks=(_Recording(),),
        )
        assert appended == []


class TestSteps:
    async def test_surface_steps_run_in_order_before_the_handler(self) -> None:
        order: list[str] = []

        async def answer(_: PreflightInput) -> object:
            order.append("handler")
            return PreflightOutput(status=PreflightStatus.READY)

        async def first(_: RunBudget) -> None:
            order.append("first")

        async def second(_: RunBudget) -> None:
            order.append("second")

        await _run(_Transport(answer), surface_steps=(first, second))
        assert order == ["first", "second", "handler"]

    async def test_a_step_that_stops_the_run_raises_through(self) -> None:
        class _Stop(Exception):
            pass

        async def stop(_: RunBudget) -> None:
            raise _Stop

        transport = _returns(PreflightOutput(status=PreflightStatus.READY))
        with pytest.raises(_Stop):
            await _run(transport, surface_steps=(stop,))
        assert transport.inputs == []

    async def test_a_failed_platform_check_is_reported(self) -> None:
        class _Failing:
            def reserve_seconds(self, remaining: float) -> float:
                return 0.0

            async def append(self, result: PreflightOutput, budget: RunBudget) -> bool:
                result.checks.append(PreflightCheck(name="store", passed=False))
                result.status = PreflightStatus.NOT_READY
                return True

        run = await _run(
            _returns(PreflightOutput(status=PreflightStatus.READY)),
            platform_checks=(_Failing(),),
        )
        assert isinstance(run, Verdict)
        assert run.platform_failed is True
        assert [c.name for c in run.output.checks] == ["store"]


class TestRowRedaction:
    async def test_a_handlers_str_exc_is_redacted_on_the_row(self) -> None:
        # The handler put a raw exception string on the deprecated free-text
        # field: a URL with a token in its query and the bare password.
        raw = (
            "connect failed: https://db.example.test/x?token=abc123 "
            f"password rejected: {_SECRET}"
        )
        output = PreflightOutput(
            status=PreflightStatus.NOT_READY,
            message=raw,
            checks=[PreflightCheck(name="auth", passed=False, message=raw)],
        )
        run = await _run(_returns(output))
        assert isinstance(run, Verdict)
        for text in (run.output.message, run.output.checks[0].message):
            assert _SECRET not in text
            assert "abc123" not in text
            assert "connect failed" in text

    async def test_the_secret_is_masked_inside_typed_errors_too(self) -> None:
        error = AuthError(message=f"rejected {_SECRET}").to_failure_details()
        output = PreflightOutput(
            status=PreflightStatus.NOT_READY,
            error=error,
            checks=[PreflightCheck(name="auth", passed=False, error=error)],
        )
        run = await _run(_returns(output))
        assert isinstance(run, Verdict)
        assert run.output.error is not None
        assert _SECRET not in run.output.error.message
        check_error = run.output.checks[0].error
        assert check_error is not None
        assert _SECRET not in check_error.message

    def test_non_secret_credentials_are_left_readable(self) -> None:
        output = PreflightOutput(
            status=PreflightStatus.NOT_READY,
            checks=[
                PreflightCheck(
                    name="grant", passed=False, message="svc-user lacks SELECT"
                )
            ],
        )
        redact_rows(output, _CREDS)
        assert output.checks[0].message == "svc-user lacks SELECT"

    def test_redaction_is_idempotent(self) -> None:
        output = PreflightOutput(
            status=PreflightStatus.NOT_READY,
            checks=[
                PreflightCheck(name="auth", passed=False, message=f"bad {_SECRET}")
            ],
        )
        once = redact_rows(output, _CREDS).checks[0].message
        twice = redact_rows(output, _CREDS).checks[0].message
        assert once == twice


class TestShortSecrets:
    """A secret under four characters is masked where it stands as a token."""

    def test_a_bare_short_password_is_masked(self) -> None:
        output = PreflightOutput(
            status=PreflightStatus.NOT_READY,
            checks=[
                PreflightCheck(
                    name="auth", passed=False, message="authentication rejected: abc"
                )
            ],
        )
        redact_rows(output, [HandlerCredential(key="password", value="abc")])
        assert output.checks[0].message == "authentication rejected: ***"

    def test_a_one_letter_token_leaves_words_readable(self) -> None:
        output = PreflightOutput(
            status=PreflightStatus.NOT_READY,
            checks=[
                PreflightCheck(
                    name="auth", passed=False, message="token t was rejected"
                )
            ],
        )
        redact_rows(output, [HandlerCredential(key="token", value="t")])
        assert output.checks[0].message == "token *** was rejected"

    def test_a_short_secret_is_masked_in_typed_errors(self) -> None:
        error = AuthError(message="rejected: abc").to_failure_details()
        output = PreflightOutput(
            status=PreflightStatus.NOT_READY,
            checks=[PreflightCheck(name="auth", passed=False, error=error)],
        )
        redact_rows(output, [HandlerCredential(key="password", value="abc")])
        check_error = output.checks[0].error
        assert check_error is not None
        assert check_error.message == "rejected: ***"


class TestRowTextCap:
    """Every free-text field on the rows is capped, typed errors included."""

    async def test_oversized_text_is_capped_on_every_field(self) -> None:
        long = "x" * 10_000
        error = AuthError(message=long, suggested_action=long).to_failure_details()
        output = PreflightOutput(
            status=PreflightStatus.NOT_READY,
            message=long,
            error=error,
            checks=[
                PreflightCheck(name="auth", passed=False, message=long, error=error)
            ],
        )
        run = await _run(_returns(output))
        assert isinstance(run, Verdict)
        check = run.output.checks[0]
        assert check.error is not None and run.output.error is not None
        for text in (
            run.output.message,
            check.message,
            check.error.message,
            check.error.suggested_action,
            run.output.error.message,
        ):
            assert text is not None
            assert len(text) < 2_100
            assert "chars elided" in text


class TestOutsideTiersIsRedacted:
    async def test_the_rejected_output_carries_no_secret(self) -> None:
        output = PreflightOutput(
            status=PreflightStatus.READY,
            checks=[
                PreflightCheck(
                    name="scan",
                    passed=False,
                    tier=CheckTier.WARMUP,
                    message=f"scan failed with {_SECRET}",
                )
            ],
        )
        run = await _run(_returns(output), tiers=frozenset({CheckTier.PREFLIGHT}))
        assert isinstance(run, OutsideTiers)
        assert _SECRET not in run.output.checks[0].message


class TestSurfaceStepsSpendTheBudget:
    async def test_credential_wait_is_what_the_steps_left(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        clock = _Clock()
        waited: list[float] = []

        async def slow_step(_: RunBudget) -> None:
            clock.now += 14.0

        real_wait_for = asyncio.wait_for

        async def recording_wait_for(aw: Awaitable[object], timeout: float) -> object:
            waited.append(timeout)
            return await real_wait_for(aw, timeout)

        # The runner's own copy of asyncio, never the module every thread on
        # the worker shares.
        with private_stdlib(runner, "asyncio") as local_asyncio:
            monkeypatch.setattr(local_asyncio, "wait_for", recording_wait_for)
            await _run(
                _returns(PreflightOutput(status=PreflightStatus.READY)),
                seconds=30,
                clock=clock,
                surface_steps=(slow_step,),
            )
        # 30s budget, 1s handler floor, 14s spent by the step.
        assert waited == [15.0]

    async def test_steps_that_spend_the_allowance_skip_resolution(self) -> None:
        clock = _Clock()
        resolved: list[bool] = []

        async def slow_step(_: RunBudget) -> None:
            clock.now += 29.5

        async def resolve() -> list[HandlerCredential]:
            resolved.append(True)
            return list(_CREDS)

        transport = _returns(PreflightOutput(status=PreflightStatus.READY))
        run = await _run(
            transport,
            seconds=30,
            clock=clock,
            resolve=resolve,
            surface_steps=(slow_step,),
        )
        assert isinstance(run, CredentialsFailed)
        assert run.deadline_reached is True
        assert resolved == []
        assert transport.inputs == []


class TestMaskBeforeCap:
    def test_a_secret_straddling_the_cut_leaves_no_fragment(self) -> None:
        # The cap keeps the first 1,200 characters; the secret starts just
        # before that cut, so capping first would keep a fragment of it.
        secret = "Zq7Wv9Ks"
        text = "a" * 1_196 + secret + "b" * 2_000
        error = AuthError(message=text).to_failure_details()
        output = PreflightOutput(
            status=PreflightStatus.NOT_READY,
            message=text,
            checks=[
                PreflightCheck(name="auth", passed=False, message=text, error=error)
            ],
        )
        redact_rows(output, [HandlerCredential(key="password", value=secret)])
        check_error = output.checks[0].error
        assert check_error is not None
        for redacted in (output.message, output.checks[0].message, check_error.message):
            assert secret[:4] not in redacted
            assert "chars elided" in redacted


class TestCredentialSources:
    """The runner takes credentials from a per-surface source (FND-4116)."""

    async def test_request_credentials_are_the_requests_own(self) -> None:
        by_name = {"oauth": [HandlerCredential(key="token", value="t-synthetic")]}
        resolved = await RequestCredentials(_CREDS, by_name).resolve()
        assert resolved.credentials == _CREDS
        assert resolved.by_name == by_name

    def test_every_group_is_in_all(self) -> None:
        token = HandlerCredential(key="token", value="t-synthetic")
        resolved = ResolvedCredentials(credentials=list(_CREDS), by_name={"o": [token]})
        assert resolved.all() == [*_CREDS, token]

    async def test_a_secret_in_a_named_group_is_masked(self) -> None:
        secret = "named-group-synthetic-secret"
        transport = _returns(
            PreflightOutput(
                status=PreflightStatus.READY,
                checks=[PreflightCheck(name="c", passed=True, message=secret)],
            )
        )
        clock = _Clock()
        run = await run_preflight(
            transport,
            app=AppIdentity("myapp"),
            budget=RunBudget(seconds=30, started=clock(), clock=clock),
            tiers=ALL_CHECK_TIERS,
            credentials=RequestCredentials(
                [], {"o": [HandlerCredential(key="password", value=secret)]}
            ),
            build_input=_build,
        )
        assert isinstance(run, Verdict)
        assert secret not in run.output.checks[0].message


class TestAppIdentity:
    """The handler's context names the app the run is for, never the process's."""

    async def test_the_context_carries_the_runs_identity(self) -> None:
        from application_sdk.handler.context import get_handler_context

        seen: list[tuple[str, str | None, str | None]] = []

        async def answer(_: PreflightInput) -> object:
            ctx = get_handler_context()
            assert ctx is not None
            seen.append((ctx.app_name, ctx.app_id, ctx.app_version))
            return PreflightOutput(status=PreflightStatus.READY)

        clock = _Clock()
        await run_preflight(
            _Transport(answer),
            app=AppIdentity("hosted-app", app_id="app-id-123", version="1.2.3"),
            budget=RunBudget(seconds=30, started=clock(), clock=clock),
            tiers=ALL_CHECK_TIERS,
            credentials=RequestCredentials([]),
            build_input=_build,
        )
        assert seen == [("hosted-app", "app-id-123", "1.2.3")]
