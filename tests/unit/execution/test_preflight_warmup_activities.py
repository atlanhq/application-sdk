"""The warmup tier's activities (FND-3039).

The check activity's first-dispatch probe and its row, storage verification,
and the ``{app}:preflight_warmup`` poll activity's reading of a probe's raise.
"""

from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace
from typing import Any
from unittest import mock

import msgspec
import pytest

from application_sdk.errors.leaves import (
    AppPermissionDeniedError,
    AuthError,
    DependencyUnavailableError,
    NotFoundError,
    SourceUnavailableError,
)
from application_sdk.execution._temporal import preflight_gate
from application_sdk.execution._temporal.preflight_gate import (
    PREFLIGHT_FAILED_ERROR_TYPE,
    PreflightGateInput,
    WarmupOutcome,
    WarmupPoll,
    WarmupTransition,
    WarmupWait,
    build_preflight_gate_activity,
    build_preflight_warmup_activity,
    preflight_warmup_activity_name,
)
from application_sdk.execution.errors import ApplicationError
from application_sdk.handler.contracts import (
    PreflightGateMode,
    PreflightInput,
    PreflightOutput,
    WarmupInput,
    WarmupObservation,
    WarmupState,
)
from application_sdk.observability.logger_adaptor import (
    GATE_TIER_KEY,
    WARMUP_DURATION_KEY,
    WARMUP_OUTCOME_KEY,
    WARMUP_TRANSITIONS_KEY,
)
from application_sdk.testing import WarmingSource, WarmingSourceHandler
from tests.unit.execution._preflight_warmup_support import (
    _PREFLIGHT_ONLY,
    _READY_WAIT,
    _handler,
)

# ---------------------------------------------------------------------------
# The check activity
# ---------------------------------------------------------------------------


class _RecordingHandler(WarmingSourceHandler):
    """A scripted handler that keeps every input it was called with."""

    def __init__(self, source: WarmingSource, **kwargs: Any) -> None:
        super().__init__(source, **kwargs)
        self.warmup_inputs: list[WarmupInput] = []
        self.check_inputs: list[PreflightInput] = []

    async def warmup(self, input: WarmupInput) -> WarmupObservation:
        self.warmup_inputs.append(input)
        return await super().warmup(input)

    async def preflight_check(self, input: PreflightInput) -> PreflightOutput:
        self.check_inputs.append(input)
        return await super().preflight_check(input)


class _HangingWarmupHandler(_RecordingHandler):
    """A handler whose warmup probe never answers within any test bound."""

    async def warmup(self, input: WarmupInput) -> WarmupObservation:
        self.calls.append("probe")
        await asyncio.sleep(30)
        return WarmupObservation(state=WarmupState.READY)


class TestTheCheckActivity:
    @pytest.mark.parametrize(
        ("tiers", "warmup", "called", "row_tier", "warmup_outcome"),
        [
            (None, None, "check:preflight+warmup", None, None),
            (
                None,
                WarmupWait(outcome=WarmupOutcome.BROKEN),
                "check:preflight+warmup",
                None,
                "broken",
            ),
            (
                _PREFLIGHT_ONLY,
                WarmupWait(outcome=WarmupOutcome.WARMING),
                "check:preflight",
                "preflight",
                "warming",
            ),
            (
                _PREFLIGHT_ONLY,
                WarmupWait(outcome=WarmupOutcome.UNAVAILABLE),
                "check:preflight",
                "preflight",
                "unavailable",
            ),
            (
                _READY_WAIT,
                WarmupWait(outcome=WarmupOutcome.READY, duration_ms=1.0),
                "check:warmup",
                "warmup",
                "ready",
            ),
        ],
        ids=["every-tier", "broken-probe", "warming", "unavailable", "warmup"],
    )
    async def test_it_never_probes_and_its_row_follows_the_dispatch(
        self,
        capture_preflight_outcomes,
        tiers,
        warmup,
        called,
        row_tier,
        warmup_outcome,
    ) -> None:
        handler = _handler(WarmupState.COLD)
        gate = build_preflight_gate_activity(handler, "myapp")
        result = await gate(
            PreflightGateInput(entrypoint="crawl", tiers=tiers, warmup=warmup)
        )
        assert handler.calls == [called]
        assert handler.source.probes == 0
        assert result.warmup is None
        row = capture_preflight_outcomes.one
        assert row["outcome"] == "proceeded"
        assert row.get(GATE_TIER_KEY) == row_tier
        assert row.get(WARMUP_OUTCOME_KEY) == warmup_outcome
        if warmup is None:
            for key in (WARMUP_DURATION_KEY, WARMUP_TRANSITIONS_KEY):
                assert key not in row

    async def test_the_probe_does_not_spend_the_handlers_budget(
        self, capture_preflight_outcomes
    ) -> None:
        """A warmup that would hang is never awaited by the check activity, so
        the handler is told the whole budget.

        The gate's clock is frozen, so "the whole budget" is exact: with a real
        clock the runner's own delay before the handler call came off it, and
        the bar had to leave slack for that (FND-4233)."""
        handler = _HangingWarmupHandler(WarmingSource([WarmupState.READY]))
        gate = build_preflight_gate_activity(handler, "myapp", budget_seconds=20)
        frozen = SimpleNamespace(
            monotonic=lambda: 1000.0, get_clock_info=time.get_clock_info
        )
        with mock.patch.object(preflight_gate, "time", frozen):
            await gate(PreflightGateInput(entrypoint="crawl"))
        assert handler.warmup_inputs == []
        assert "probe" not in handler.calls
        (seen,) = handler.check_inputs
        assert seen.timeout_seconds == 20

    async def test_the_warmup_dispatch_row_carries_the_wait(
        self, capture_preflight_outcomes
    ) -> None:
        handler = _handler(WarmupState.COLD)
        wait = WarmupWait(
            outcome=WarmupOutcome.READY,
            duration_ms=12_000.0,
            transitions=[
                WarmupTransition(state=WarmupState.COLD, at_ms=0.0),
                WarmupTransition(state=WarmupState.READY, at_ms=12_000.0),
            ],
        )
        gate = build_preflight_gate_activity(handler, "myapp")
        await gate(
            PreflightGateInput(entrypoint="crawl", tiers=_READY_WAIT, warmup=wait)
        )
        row = capture_preflight_outcomes.one
        assert row[WARMUP_DURATION_KEY] == 12_000.0
        assert msgspec.json.decode(row[WARMUP_TRANSITIONS_KEY]) == [
            {"state": "cold", "at_ms": 0.0},
            {"state": "ready", "at_ms": 12_000.0},
        ]
        (matrix_row,) = capture_preflight_outcomes.matrix
        assert matrix_row["tier"] == "warmup"

    async def test_a_failing_warmup_check_is_a_verdict(
        self, capture_preflight_outcomes
    ) -> None:
        handler = _handler(WarmupState.READY, warmup_check_passes=False)
        gate = build_preflight_gate_activity(
            handler, "myapp", mode=PreflightGateMode.HARD
        )
        with pytest.raises(ApplicationError) as caught:
            await gate(
                PreflightGateInput(
                    tiers=_READY_WAIT,
                    warmup=WarmupWait(outcome=WarmupOutcome.READY, duration_ms=1.0),
                )
            )
        assert caught.value.type == PREFLIGHT_FAILED_ERROR_TYPE
        row = capture_preflight_outcomes.one
        assert row["outcome"] == "blocked"
        assert row[GATE_TIER_KEY] == "warmup"


class TestStorageVerification:
    @pytest.mark.parametrize(
        ("tiers", "verified"),
        [(None, True), (_PREFLIGHT_ONLY, True), (_READY_WAIT, False)],
        ids=["every-tier", "preflight-dispatch", "warmup-dispatch"],
    )
    async def test_every_dispatch_but_the_warmup_one_verifies_storage(
        self, capture_preflight_outcomes, tiers, verified
    ) -> None:
        storage = mock.AsyncMock(return_value=[])
        gate = build_preflight_gate_activity(
            _handler(WarmupState.READY), "myapp", verify_storage=True
        )
        with mock.patch(
            "application_sdk.storage.preflight.check_run_storage_access", storage
        ):
            await gate(PreflightGateInput(tiers=tiers))
        assert storage.await_count == (1 if verified else 0)


# ---------------------------------------------------------------------------
# The poll activity
# ---------------------------------------------------------------------------


def _poll_activity(handler: WarmingSourceHandler, probe_timeout_seconds: int = 10):
    return build_preflight_warmup_activity(
        handler, "myapp", probe_timeout_seconds=probe_timeout_seconds
    )


class TestThePollActivity:
    def test_its_name_is_reserved_under_the_app(self) -> None:
        poll = _poll_activity(_handler(WarmupState.READY))
        assert (
            getattr(poll, "__temporal_activity_definition").name
            == preflight_warmup_activity_name("myapp")
            == "myapp:preflight_warmup"
        )

    async def test_an_observation_passes_through(self) -> None:
        seen = WarmupObservation(
            state=WarmupState.QUEUED,
            source_state="QUEUED",
            queued_queries=4,
            next_poll_seconds=20,
        )
        result = await _poll_activity(_handler(seen))(PreflightGateInput())
        assert result == WarmupPoll(observation=seen)
        assert result.is_terminal is False

    @pytest.mark.parametrize(
        "raised",
        [
            AuthError(message="expired"),
            AppPermissionDeniedError(message="no grant"),
            NotFoundError(message="no such warehouse"),
        ],
    )
    async def test_a_terminal_raise_is_carried_as_the_error(self, raised) -> None:
        result = await _poll_activity(_handler(raised))(PreflightGateInput())
        assert result.is_terminal is True
        assert result.error is not None
        assert result.error.code == raised.code

    @pytest.mark.parametrize(
        "raised",
        [
            DependencyUnavailableError(message="resume API 503"),
            SourceUnavailableError(message="refused"),
            RuntimeError("connection reset"),
        ],
    )
    async def test_any_other_raise_is_warming_with_the_error(self, raised) -> None:
        result = await _poll_activity(_handler(raised))(PreflightGateInput())
        assert result.observation == WarmupObservation(state=WarmupState.WARMING)
        assert result.error is not None
        assert result.is_terminal is False

    async def test_a_probe_that_overruns_is_warming(self) -> None:
        handler = _HangingWarmupHandler(WarmingSource([WarmupState.READY]))
        result = await _poll_activity(handler, probe_timeout_seconds=1)(
            PreflightGateInput()
        )
        # WARMING, not the probe's eventual READY: the poll stopped at the
        # probe timeout instead of waiting the 30s probe out.
        assert result == WarmupPoll(
            observation=WarmupObservation(state=WarmupState.WARMING)
        )

    async def test_the_probe_gets_the_checks_input_and_the_probe_timeout(
        self,
    ) -> None:
        handler = _RecordingHandler(WarmingSource([WarmupState.READY]))
        await _poll_activity(handler, probe_timeout_seconds=7)(
            PreflightGateInput(
                entrypoint="crawl", extraction_snapshot={"warehouse_name": "wh1"}
            )
        )
        (seen,) = handler.warmup_inputs
        assert seen.probe_timeout_seconds == 7
        assert seen.entrypoint == "crawl"
        assert seen.connection_config.model_dump()["warehouse_name"] == "wh1"

    async def test_a_credential_failure_leaves_as_plumbing(self) -> None:
        handler = _handler(WarmupState.READY)
        with mock.patch.object(
            preflight_gate.GateCredentialSource,
            "resolve",
            new_callable=mock.AsyncMock,
            side_effect=DependencyUnavailableError(message="vault down"),
        ):
            with pytest.raises(ApplicationError) as caught:
                await _poll_activity(handler)(PreflightGateInput())
        assert caught.value.type == "DependencyUnavailableError"
        assert handler.probes == 0

    async def test_without_a_warmup_it_answers_ready_and_reads_no_credentials(
        self,
    ) -> None:
        """``has_warmup=False``: no secret-store read and no handler call, so an
        app without a warmup pays for the activity but not a second lookup."""
        handler = _handler(WarmupState.COLD)
        poll = build_preflight_warmup_activity(handler, "myapp", has_warmup=False)
        with mock.patch.object(
            preflight_gate.GateCredentialSource,
            "resolve",
            new_callable=mock.AsyncMock,
            side_effect=AssertionError("credentials must not be resolved"),
        ) as resolve:
            result = await poll(PreflightGateInput(entrypoint="crawl"))
        assert result == WarmupPoll(
            observation=WarmupObservation(state=WarmupState.READY)
        )
        resolve.assert_not_called()
        assert handler.probes == 0

    @pytest.mark.parametrize(
        ("error", "terminal"),
        [
            (None, False),
            (AuthError(message="expired"), True),
            (DependencyUnavailableError(message="503"), False),
        ],
    )
    def test_is_terminal_is_keyed_on_the_category(self, error, terminal) -> None:
        poll = WarmupPoll(
            observation=WarmupObservation(state=WarmupState.WARMING),
            error=None if error is None else error.to_failure_details(),
        )
        assert poll.is_terminal is terminal
