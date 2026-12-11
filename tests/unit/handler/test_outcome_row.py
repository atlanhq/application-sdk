"""One preflight outcome row for every surface (FND-4115).

:class:`~application_sdk.preflight.outcome.OutcomeRow` is the schema the gate,
HTTP ``/check`` (worker and API host) and SDR all record. These tests pin that
the surfaces differ only in their sink: the same verdict gives the same
attributes whichever observer records it, gate-only fields stay off the
interactive rows, the persisted check result is read off the row, and the row's
keys are the wire strings the worker's logger allowlists.
"""

from __future__ import annotations

from typing import Any
from unittest import mock

import pytest

from application_sdk.errors.leaves import AuthError, InternalError
from application_sdk.execution._temporal.preflight_gate import (
    GATE_DECISION_ROW_KEYS,
    GATE_OUTCOME_ROW_KEYS,
    PreflightClassification,
    PreflightGateInput,
    gate_outcome_row,
    gate_row,
)
from application_sdk.execution._temporal.preflight_persist import build_check_result
from application_sdk.handler import _preflight_outcome, routes, service
from application_sdk.handler.contracts import (
    PreflightCheck,
    PreflightGateMode,
    PreflightOutput,
    PreflightStatus,
)
from application_sdk.observability import events, logger_adaptor
from application_sdk.preflight import outcome
from application_sdk.preflight import policy as _policy
from application_sdk.preflight.outcome import (
    OutcomeRow,
    PreflightRowOutcome,
    PreflightSurface,
)

APP = "example-app"

_VERDICTS = {
    "ready": PreflightOutput(
        status=PreflightStatus.READY,
        checks=[PreflightCheck(name="connect", passed=True)],
    ),
    "advisory": PreflightOutput(
        status=PreflightStatus.READY,
        checks=[
            PreflightCheck(name="connect", passed=True),
            PreflightCheck(name="lineage", passed=False, message="no lineage grant"),
        ],
    ),
    "not_ready": PreflightOutput(
        status=PreflightStatus.NOT_READY,
        checks=[
            PreflightCheck(
                name="auth", passed=False, error=AuthError(message="bad password")
            )
        ],
    ),
}


def _worker_call(log: mock.Mock) -> tuple[str, str, dict[str, Any]]:
    """The one ``(level, body, attributes)`` the worker's structured logger got."""
    calls = [
        (level, getattr(log, level).call_args)
        for level in ("info", "warning", "error")
        if getattr(log, level).called
    ]
    assert len(calls) == 1, calls
    level, call = calls[0]
    return level, call.args[0], dict(call.kwargs)


def _host_call(log: mock.Mock) -> tuple[str, str, dict[str, Any]]:
    """The one ``(level, body, attributes)`` the host logger got, via ``extra``."""
    calls = [
        (level, getattr(log, level).call_args)
        for level in ("info", "warning", "error")
        if getattr(log, level).called
    ]
    assert len(calls) == 1, calls
    level, call = calls[0]
    assert set(call.kwargs) == {"extra"}
    return level, call.args[0], dict(call.kwargs["extra"])


class TestTheKeysAreTheLoggersKeys:
    """The api slice spells the keys itself; they must be the worker's strings."""

    @pytest.mark.parametrize(
        "name",
        [
            "CHECK_MATRIX_KEY",
            "PREFLIGHT_SURFACE_KEY",
            "GATE_MODE_KEY",
            "GATE_CLASSIFICATION_KEY",
            "GATE_TIMEOUT_KEY",
            "GATE_DECISION_KEY",
            "GATE_DECISION_REASON_KEY",
            "GATE_DURATION_KEY",
            "GATE_ATTEMPTS_KEY",
            "GATE_TIER_KEY",
            "WARMUP_OUTCOME_KEY",
            "WARMUP_DURATION_KEY",
            "WARMUP_TRANSITIONS_KEY",
        ],
    )
    def test_key_matches_logger_adaptor(self, name: str) -> None:
        assert getattr(outcome, name) == getattr(logger_adaptor, name)

    def test_event_body_matches_events(self) -> None:
        assert outcome.PREFLIGHT_CHECK_EVENT == events.PREFLIGHT_CHECK_EVENT

    def test_reexports_are_the_same_objects(self) -> None:
        for name in (
            "OutcomeRow",
            "PreflightRowOutcome",
            "PreflightSurface",
            "_primary_failure",
            "_proceeded_failure",
            "_failure_fields",
            "_check_matrix_json",
        ):
            assert getattr(_preflight_outcome, name) is getattr(outcome, name), name


class TestEverySurfaceRecordsTheSameRow:
    """The worker's and the host's ``/check`` observers differ only in the sink."""

    @pytest.mark.parametrize("verdict", list(_VERDICTS))
    def test_verdict_row_is_identical_on_worker_and_host(self, verdict: str) -> None:
        result = _VERDICTS[verdict]
        with (
            mock.patch.object(service, "logger") as worker_log,
            mock.patch.object(routes, "logger") as host_log,
        ):
            service._GatePreflightObserver(APP).outcome(
                result, entrypoint="crawl", request_id="req-1"
            )
            routes.LoggingPreflightObserver(APP).outcome(
                result, entrypoint="crawl", request_id="req-1"
            )
        assert _host_call(host_log) == _worker_call(worker_log)

    @pytest.mark.parametrize(
        "exc", [AuthError(message="wrong password"), RuntimeError("boom")]
    )
    def test_crash_row_is_identical_on_worker_and_host(
        self, exc: BaseException
    ) -> None:
        with (
            mock.patch.object(service, "logger") as worker_log,
            mock.patch.object(routes, "logger") as host_log,
        ):
            service._GatePreflightObserver(APP).crash(
                exc, entrypoint="", request_id="req-2"
            )
            routes.LoggingPreflightObserver(APP).crash(
                exc, entrypoint="", request_id="req-2"
            )
        assert _host_call(host_log) == _worker_call(worker_log)

    def test_host_logs_a_real_crash_at_error_and_a_client_fault_at_info(
        self,
    ) -> None:
        with mock.patch.object(routes, "logger") as host_log:
            routes.LoggingPreflightObserver(APP).crash(
                RuntimeError("boom"), entrypoint="", request_id="r"
            )
        level, body, attrs = _host_call(host_log)
        assert (level, body) == ("error", "Preflight check outcome")
        assert attrs["outcome"] == "crashed"
        assert attrs["reason"] == "RuntimeError"
        assert attrs["preflight_surface"] == "http"
        assert attrs["entrypoint"] == "<implicit>"

        with mock.patch.object(routes, "logger") as host_log:
            routes.LoggingPreflightObserver(APP).crash(
                AuthError(message="wrong password"), entrypoint="", request_id="r"
            )
        level, _, attrs = _host_call(host_log)
        assert level == "info"
        assert attrs["outcome"] == "client_fault"

    def test_host_row_works_on_a_stdlib_logger(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        """An api-only install hands the host a stdlib logger; ``extra`` lands
        on the record as attributes rather than raising."""
        import logging

        stdlib = logging.getLogger("tests.outcome_row.host")
        with (
            mock.patch.object(routes, "logger", stdlib),
            caplog.at_level(logging.INFO, logger=stdlib.name),
        ):
            routes.LoggingPreflightObserver(APP).outcome(
                _VERDICTS["not_ready"], entrypoint="crawl", request_id="r"
            )
        (record,) = caplog.records
        assert record.getMessage() == "Preflight check outcome"
        assert getattr(record, "outcome") == "not_ready"
        assert getattr(record, "reason") == "AUTH"
        assert getattr(record, "failure.check") == "auth"


class TestGateOnlyFields:
    """Gate-only fields are optional: set by the gate, unset everywhere else."""

    _GATE_ONLY = set(GATE_OUTCOME_ROW_KEYS) - {
        "app_name",
        "entrypoint",
        "outcome",
        "reason",
        "checks",
        "check_matrix",
    }

    @pytest.mark.parametrize("surface", list(PreflightSurface))
    @pytest.mark.parametrize("verdict", list(_VERDICTS))
    def test_interactive_rows_carry_no_gate_field(
        self, surface: PreflightSurface, verdict: str
    ) -> None:
        attrs = OutcomeRow.for_verdict(
            _VERDICTS[verdict], APP, surface=surface
        ).attributes()
        assert not (set(attrs) & (self._GATE_ONLY | set(GATE_DECISION_ROW_KEYS)))
        assert attrs["preflight_surface"] == surface.value

    def test_gate_row_carries_every_gate_key_and_no_surface(self) -> None:
        verdict = _VERDICTS["not_ready"]
        attrs = gate_outcome_row(
            app_name=APP,
            entrypoint="crawl",
            outcome=PreflightRowOutcome.BLOCKED,
            reason="AUTH",
            checks=verdict.checks,
            mode=PreflightGateMode.HARD,
            classification=PreflightClassification.VERDICT,
            duration_ms=12.5,
            budget_seconds=60,
            attempt=1,
            decision=_policy.gate_action(
                _policy.GateVerdict(_policy.VerdictKind.NOT_READY, AuthError.category),
                _policy.Posture(gate_mode=PreflightGateMode.HARD),
                _policy.Attempt(final=True),
            ),
        )
        assert set(GATE_OUTCOME_ROW_KEYS) <= set(attrs)
        assert set(GATE_DECISION_ROW_KEYS) <= set(attrs)
        assert "preflight_surface" not in attrs
        assert "request_id" not in attrs


class TestThePersistedResultIsAViewOfTheRow:
    """The store row is read off the same ``OutcomeRow`` the gate logs."""

    def _row(self, verdict: PreflightOutput | None) -> OutcomeRow:
        return gate_row(
            app_name=APP,
            entrypoint="crawl",
            outcome=PreflightRowOutcome.PROCEEDED,
            reason="ready",
            checks=verdict.checks if verdict is not None else [],
            mode=PreflightGateMode.SOFT,
            classification=PreflightClassification.VERDICT,
            duration_ms=1.0,
            budget_seconds=60,
            attempt=1,
            decision=None,
            verdict=verdict,
        )

    def test_row_and_bare_verdict_persist_the_same_body(self) -> None:
        gate_input = PreflightGateInput(entrypoint="crawl", workflow_slug="wf-123")
        verdict = _VERDICTS["advisory"]
        from_row = build_check_result(gate_input, self._row(verdict))
        from_verdict = build_check_result(gate_input, verdict)
        assert from_row is not None
        assert from_row == from_verdict

    def test_a_row_without_a_verdict_persists_nothing(self) -> None:
        gate_input = PreflightGateInput(entrypoint="crawl", workflow_slug="wf-123")
        assert build_check_result(gate_input, self._row(None)) is None


def test_crash_row_for_internal_error_names_its_code() -> None:
    attrs = OutcomeRow.for_crash(
        InternalError(message="x"), APP, surface=PreflightSurface.SDR
    ).attributes()
    assert attrs["outcome"] == "crashed"
    assert attrs["reason"] == InternalError(message="x").code
    assert attrs["checks"] == 0
    assert attrs["check_matrix"] == "[]"
    assert "failure.audience" in attrs
