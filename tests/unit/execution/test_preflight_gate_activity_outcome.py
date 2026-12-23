"""Outcome rows the preflight-gate activity emits.

The queryable 'Preflight gate outcome' event, its interactive-surface sibling
row, the crash-marked row a handler crash still produces, and how the row
names the failed check and its reason.
"""

from __future__ import annotations

import warnings
from typing import Any
from unittest import mock

import msgspec
import pytest

from application_sdk.errors.categories import FailureCategory
from application_sdk.errors.leaves import (
    AppPermissionDeniedError,
    AuthError,
    DependencyUnavailableError,
)
from application_sdk.execution._temporal.preflight_gate import (
    _INTERACTIVE_ROW_IS_LOUD,
    _LOG_ROW_IS_ONLY_CHANNEL,
    EMPTY_CHECK_MATRIX,
    FAILURE_AUDIENCE_KEY,
    FAILURE_CHECK_KEY,
    FAILURE_MESSAGE_KEY,
    FAILURE_SUGGESTED_ACTION_KEY,
    INTERACTIVE_RAISE_OUTCOMES,
    PREFLIGHT_CHECK_EVENT,
    PREFLIGHT_FALLBACK_CODE,
    PreflightClassification,
    PreflightGateInput,
    PreflightRowOutcome,
    PreflightSurface,
    _primary_failure,
    build_preflight_gate_activity,
    emit_preflight_check_outcome,
    emit_preflight_crash_outcome,
    gate_outcome_row,
    preflight_block_message,
)
from application_sdk.execution.errors import ApplicationError
from application_sdk.handler.base import DefaultHandler, HandlerError
from application_sdk.handler.contracts import (
    UNVERIFIABLE_CHECK_NAME,
    PreflightCheck,
    PreflightGateMode,
    PreflightInput,
    PreflightOutput,
    PreflightStatus,
    unverifiable_preflight_result,
)
from application_sdk.observability.events import PREFLIGHT_OUTCOME_EVENT
from application_sdk.observability.logger_adaptor import (
    CHECK_MATRIX_KEY,
    GATE_MODE_KEY,
    PREFLIGHT_SURFACE_KEY,
    _extract_exception_attributes,
)
from tests.unit.execution._preflight_gate_activity_support import (
    _outcome_event,
    _verdict_gate,
)


def _outcome_record(records: list[dict[str, Any]]) -> dict[str, Any]:
    """The one outcome row as the real logger wrote it, exception and all."""
    rows = [r for r in records if r["message"] == PREFLIGHT_OUTCOME_EVENT]
    assert len(rows) == 1, rows
    return rows[0]


class TestPreflightGateOutcomeEvent:
    """The activity emits the queryable 'Preflight gate outcome' event (connector-pulse)."""

    async def test_blocked_row_is_filed_under_the_runs_app_name(
        self, capture_preflight_outcomes
    ) -> None:
        """The run page reads a step's logs by its DAG node's ``app_name``, and
        a blocked run's ERROR outcome row is the only record carrying the reason
        at the default Error filter. Stamped with the gate's registered name
        (``myapp``) instead of the node's, it vanished from the run page while
        the WARN lifecycle lines stayed — "No error logs available" on a run
        that plainly said why it stopped."""
        from application_sdk.observability.context import (
            ExecutionContext,
            _execution_ctx,
        )

        out = PreflightOutput(
            status=PreflightStatus.NOT_READY,
            checks=[
                PreflightCheck(name="auth", passed=False, error=AuthError(message="x"))
            ],
        )
        token = _execution_ctx.set(ExecutionContext(app_name="myapp-crawler"))
        try:
            with pytest.raises(ApplicationError):
                await _verdict_gate(out)(PreflightGateInput(entrypoint="crawl"))
        finally:
            _execution_ctx.reset(token)
        assert capture_preflight_outcomes.level == "error"
        row = capture_preflight_outcomes.one
        assert row["outcome"] == "blocked"
        assert row["app_name"] == "myapp-crawler"

    async def test_proceeded_ready(self, capture_preflight_outcomes) -> None:
        out = PreflightOutput(
            status=PreflightStatus.READY,
            checks=[PreflightCheck(name="auth", passed=True)],
        )
        await _verdict_gate(out)(PreflightGateInput(entrypoint="crawl"))
        ev = _outcome_event(capture_preflight_outcomes)
        assert ev is not None
        assert ev["outcome"] == "proceeded"
        assert ev["reason"] == "ready"
        assert ev["entrypoint"] == "crawl"
        assert ev["checks"] == 1
        # status/typed/error_type are collapsed into reason
        assert not ({"status", "typed", "error_type"} & ev.keys())

    async def test_proceeded_partial(self, capture_preflight_outcomes) -> None:
        out = PreflightOutput(
            status=PreflightStatus.PARTIAL,
            checks=[
                PreflightCheck(name="auth", passed=True),
                PreflightCheck(name="tables", passed=False, message="advisory"),
            ],
        )
        await _verdict_gate(out)(PreflightGateInput())
        ev = _outcome_event(capture_preflight_outcomes)
        # The failed check has no typed error, so the reason is the same sentinel
        # an untyped block carries; a typed failure would carry its own code.
        assert ev["outcome"] == "proceeded"
        assert ev["reason"] == PREFLIGHT_FALLBACK_CODE
        assert ev["entrypoint"] == "<implicit>"
        # Advisory failure: WARNING is the one level semantically for it, and
        # F005 bans the handler from emitting it — so the gate must.
        assert capture_preflight_outcomes.level == "warning"

    async def test_ready_with_failed_advisory_check_warns(
        self, capture_preflight_outcomes, gate_records
    ) -> None:
        # Keyed on the checks, not PreflightStatus.PARTIAL: PARTIAL is
        # documented display-only, so READY with a failed advisory row is the
        # same advisory case and must not silently flatten to INFO.
        out = PreflightOutput(
            status=PreflightStatus.READY,
            checks=[
                PreflightCheck(name="auth", passed=True),
                PreflightCheck(name="tables", passed=False, message="advisory"),
            ],
        )
        await _verdict_gate(out)(PreflightGateInput())
        assert capture_preflight_outcomes.level == "warning"
        assert gate_records("ERROR") == []

    async def test_blocked_typed_reason_is_error_code(
        self, capture_preflight_outcomes
    ) -> None:
        out = PreflightOutput(
            status=PreflightStatus.NOT_READY,
            checks=[
                PreflightCheck(name="auth", passed=False, error=AuthError(message="x"))
            ],
        )
        with pytest.raises(ApplicationError):
            await _verdict_gate(out)(PreflightGateInput(entrypoint="crawl"))
        ev = _outcome_event(capture_preflight_outcomes)
        assert ev["outcome"] == "blocked"
        # typed block → reason is the handler error's own code
        assert ev["reason"] == "AUTH"
        assert not ({"status", "typed", "error_type"} & ev.keys())

    async def test_blocked_fallback_reason_is_sentinel(
        self, capture_preflight_outcomes
    ) -> None:
        out = PreflightOutput(
            status=PreflightStatus.NOT_READY,
            checks=[PreflightCheck(name="auth", passed=False, message="bad creds")],
        )
        with pytest.raises(ApplicationError) as excinfo:
            await _verdict_gate(out)(PreflightGateInput())
        ev = _outcome_event(capture_preflight_outcomes)
        assert ev["outcome"] == "blocked"
        # fallback block → reason is the sentinel code, distinguishing un-migrated
        assert ev["reason"] == "PREFLIGHT_CHECK_FAILED"
        # details[0] carries the sentinel code; category stays PRECONDITION
        details = excinfo.value.details[0]
        assert details.code == "PREFLIGHT_CHECK_FAILED"
        assert details.category is FailureCategory.PRECONDITION

    async def test_soft_not_ready_returns_and_emits_would_block(
        self, capture_preflight_outcomes
    ) -> None:
        # Soft gate: the verdict stays honest NOT_READY, the gate just doesn't
        # enforce it — no raise, the run proceeds, and the dodged block is the
        # queryable would_block row connector-pulse ranks smelly apps by.
        out = PreflightOutput(
            status=PreflightStatus.NOT_READY,
            checks=[
                PreflightCheck(
                    name="auth",
                    passed=False,
                    error=AuthError(message="x"),
                    duration_ms=312.0,
                )
            ],
        )
        result = await _verdict_gate(out, mode=PreflightGateMode.SOFT)(
            PreflightGateInput()
        )
        assert result is out
        assert result.status is PreflightStatus.NOT_READY  # verdict untouched
        ev = _outcome_event(capture_preflight_outcomes)
        assert ev["outcome"] == "would_block"
        assert ev[GATE_MODE_KEY] == "soft"
        # reason still carries the primary failure's code, same as a hard block
        assert ev["reason"] == "AUTH"
        # Pin the full row on the would_block path too, mirroring the block path,
        # so an error_code/duration_ms field drop is caught here as well.
        assert msgspec.json.decode(ev[CHECK_MATRIX_KEY]) == [
            {
                "name": "auth",
                "passed": False,
                "error_code": "AUTH",
                "duration_ms": 312.0,
            }
        ]

    async def test_hard_block_logs_at_error_with_user_audience(
        self, capture_preflight_outcomes, gate_records
    ) -> None:
        # FND-901: a block aborts the customer's run, and the customer-facing log
        # view filters at ERROR — so the outcome row itself is the ERROR record,
        # stamped with who must act (the primary check's typed audience).
        out = PreflightOutput(
            status=PreflightStatus.NOT_READY,
            checks=[
                PreflightCheck(name="auth", passed=False, error=AuthError(message="x"))
            ],
        )
        with pytest.raises(ApplicationError):
            await _verdict_gate(out)(PreflightGateInput())
        assert capture_preflight_outcomes.level == "error"
        ev = _outcome_event(capture_preflight_outcomes)
        assert ev[FAILURE_AUDIENCE_KEY] == "USER"
        assert len(gate_records("ERROR")) == 1

    async def test_hard_block_error_row_shows_the_reason_without_frames(
        self, loguru_capture: list[dict[str, Any]]
    ) -> None:
        """The run log panel lists ERROR records and shows each one's
        ``exception.message``. The block row's Body is the pinned event name, so
        the reason must arrive as the row's exception — as one line, not a crash.
        """
        reason = "The client secret has expired. Generate a new one in Azure."
        out = PreflightOutput(
            status=PreflightStatus.NOT_READY,
            checks=[
                PreflightCheck(
                    name="auth", passed=False, error=AuthError(message=reason)
                )
            ],
        )
        with pytest.raises(ApplicationError):
            await _verdict_gate(out)(PreflightGateInput())
        row = _outcome_record(loguru_capture)
        assert row["level"].name == "ERROR"
        attrs = _extract_exception_attributes(row["exception"])
        assert attrs["exception.message"] == f"Preflight failed: {reason}"
        assert "Traceback" not in attrs["exception.stacktrace"]

    async def test_soft_would_block_stays_info_with_audience(
        self, capture_preflight_outcomes, gate_records
    ) -> None:
        out = PreflightOutput(
            status=PreflightStatus.NOT_READY,
            checks=[
                PreflightCheck(name="auth", passed=False, error=AuthError(message="x"))
            ],
        )
        await _verdict_gate(out, mode=PreflightGateMode.SOFT)(PreflightGateInput())
        assert capture_preflight_outcomes.level == "info"
        assert (
            _outcome_event(capture_preflight_outcomes)[FAILURE_AUDIENCE_KEY] == "USER"
        )
        assert gate_records("ERROR") == []

    async def test_soft_would_block_row_carries_no_exception(
        self, loguru_capture: list[dict[str, Any]]
    ) -> None:
        """The run proceeds, so its INFO row must not read as a failure."""
        out = PreflightOutput(
            status=PreflightStatus.NOT_READY,
            checks=[
                PreflightCheck(name="auth", passed=False, error=AuthError(message="x"))
            ],
        )
        await _verdict_gate(out, mode=PreflightGateMode.SOFT)(PreflightGateInput())
        assert _outcome_record(loguru_capture)["exception"] is None

    async def test_proceeded_stays_info_without_audience(
        self, capture_preflight_outcomes, gate_records
    ) -> None:
        out = PreflightOutput(status=PreflightStatus.READY, checks=[])
        await _verdict_gate(out)(PreflightGateInput())
        assert capture_preflight_outcomes.level == "info"
        assert FAILURE_AUDIENCE_KEY not in _outcome_event(capture_preflight_outcomes)
        assert gate_records("ERROR") == []

    async def test_hard_block_emits_gate_mode_hard(
        self, capture_preflight_outcomes
    ) -> None:
        out = PreflightOutput(
            status=PreflightStatus.NOT_READY,
            checks=[PreflightCheck(name="auth", passed=False, message="bad creds")],
        )
        with pytest.raises(ApplicationError):
            await _verdict_gate(out)(PreflightGateInput())
        ev = _outcome_event(capture_preflight_outcomes)
        assert ev["outcome"] == "blocked"
        assert ev[GATE_MODE_KEY] == "hard"

    async def test_proceeded_carries_gate_mode_hard(
        self, capture_preflight_outcomes
    ) -> None:
        out = PreflightOutput(status=PreflightStatus.READY, checks=[])
        await _verdict_gate(out)(PreflightGateInput())
        assert _outcome_event(capture_preflight_outcomes)[GATE_MODE_KEY] == "hard"

    async def test_proceeded_carries_gate_mode_soft(
        self, capture_preflight_outcomes
    ) -> None:
        out = PreflightOutput(status=PreflightStatus.READY, checks=[])
        await _verdict_gate(out, mode=PreflightGateMode.SOFT)(PreflightGateInput())
        ev = _outcome_event(capture_preflight_outcomes)
        # a soft app's healthy runs proceed normally, still tagged soft
        assert ev["outcome"] == "proceeded"
        assert ev[GATE_MODE_KEY] == "soft"

    async def test_check_matrix_on_proceed(self, capture_preflight_outcomes) -> None:
        # The matrix is the pattern-analysis payload: small fixed fields only,
        # JSON-encoded so it lands as one LogAttributes value in ClickHouse.
        out = PreflightOutput(
            status=PreflightStatus.PARTIAL,
            checks=[
                PreflightCheck(
                    name="auth",
                    passed=False,
                    error=AuthError(message="x"),
                    duration_ms=312.0,
                ),
                PreflightCheck(name="tables", passed=True, duration_ms=95.0),
            ],
        )
        await _verdict_gate(out)(PreflightGateInput())
        ev = _outcome_event(capture_preflight_outcomes)
        assert isinstance(ev[CHECK_MATRIX_KEY], str)
        assert msgspec.json.decode(ev[CHECK_MATRIX_KEY]) == [
            {
                "name": "auth",
                "passed": False,
                "error_code": "AUTH",
                "duration_ms": 312.0,
            },
            {
                "name": "tables",
                "passed": True,
                "error_code": "",
                "duration_ms": 95.0,
            },
        ]

    async def test_check_matrix_on_block(self, capture_preflight_outcomes) -> None:
        out = PreflightOutput(
            status=PreflightStatus.NOT_READY,
            checks=[
                PreflightCheck(
                    name="auth",
                    passed=False,
                    error=AuthError(message="x"),
                    duration_ms=312.0,
                )
            ],
        )
        with pytest.raises(ApplicationError):
            await _verdict_gate(out)(PreflightGateInput())
        matrix = msgspec.json.decode(
            _outcome_event(capture_preflight_outcomes)[CHECK_MATRIX_KEY]
        )
        # Pin the full row on the block path too, so error_code/duration_ms drift
        # is caught here as well as on the proceed path.
        assert matrix == [
            {
                "name": "auth",
                "passed": False,
                "error_code": "AUTH",
                "duration_ms": 312.0,
            }
        ]

    async def test_check_matrix_implausible_duration_coerced_to_sentinel(
        self, capture_preflight_outcomes
    ) -> None:
        # nan/inf (msgspec would emit null) and negatives collapse to the -1.0
        # "not measured" sentinel so the ClickHouse row stays numeric and
        # garbage never reads as a real duration; never raised (a raise here
        # would fail the gate open and lose the whole event).
        out = PreflightOutput(
            status=PreflightStatus.PARTIAL,
            checks=[
                PreflightCheck(name="auth", passed=False, duration_ms=float("nan")),
                PreflightCheck(name="tables", passed=True, duration_ms=float("inf")),
                PreflightCheck(name="views", passed=True, duration_ms=-52.0),
                PreflightCheck(name="perms", passed=True),
            ],
        )
        await _verdict_gate(out)(PreflightGateInput())
        matrix = msgspec.json.decode(
            _outcome_event(capture_preflight_outcomes)[CHECK_MATRIX_KEY]
        )  # must parse
        assert [row["duration_ms"] for row in matrix] == [-1.0, -1.0, -1.0, -1.0]

    async def test_check_matrix_empty_checks(self, capture_preflight_outcomes) -> None:
        out = PreflightOutput(status=PreflightStatus.READY, checks=[])
        await _verdict_gate(out)(PreflightGateInput())
        assert _outcome_event(capture_preflight_outcomes)[CHECK_MATRIX_KEY] == "[]"

    async def test_check_matrix_carries_no_messages(
        self, capture_preflight_outcomes
    ) -> None:
        # Messages/evidence stay in the Temporal activity result — the event row
        # must stay small and free of user-facing text.
        out = PreflightOutput(
            status=PreflightStatus.PARTIAL,
            checks=[
                PreflightCheck(
                    name="auth",
                    passed=False,
                    message="human text",
                    error=AuthError(message="secret-adjacent detail"),
                )
            ],
        )
        await _verdict_gate(out)(PreflightGateInput())
        (row,) = msgspec.json.decode(
            _outcome_event(capture_preflight_outcomes)[CHECK_MATRIX_KEY]
        )
        assert set(row) == {"name", "passed", "error_code", "duration_ms"}

    async def test_verdict_log_replaced_by_outcome_event(
        self, capture_preflight_outcomes, gate_records
    ) -> None:
        out = PreflightOutput(status=PreflightStatus.READY, checks=[])
        await _verdict_gate(out)(PreflightGateInput())
        assert not any("Preflight gate verdict" in r["message"] for r in gate_records())
        assert _outcome_event(capture_preflight_outcomes) is not None


class TestEmitPreflightCheckOutcome:
    """The interactive-surface sibling row (FND-901): one schema, per-surface levels."""

    def _emit(self, result: PreflightOutput, **kwargs) -> mock.MagicMock:
        log = mock.MagicMock()
        emit_preflight_check_outcome(log, "myapp", result, **kwargs)
        return log

    def test_ready_row_shape(self) -> None:
        out = PreflightOutput(
            status=PreflightStatus.READY,
            checks=[PreflightCheck(name="auth", passed=True)],
        )
        log = self._emit(
            out, surface=PreflightSurface.HTTP, entrypoint="crawl", request_id="r-1"
        )
        log.info.assert_called_once()
        assert log.error.call_count == 0
        args, kwargs = log.info.call_args
        assert args[0] == PREFLIGHT_CHECK_EVENT
        assert kwargs["outcome"] == "ready"
        assert kwargs["reason"] == "ready"
        assert kwargs["app_name"] == "myapp"
        assert kwargs["entrypoint"] == "crawl"
        assert kwargs["checks"] == 1
        assert kwargs[PREFLIGHT_SURFACE_KEY] == "http"
        assert kwargs["request_id"] == "r-1"
        assert msgspec.json.decode(kwargs[CHECK_MATRIX_KEY])[0]["name"] == "auth"
        assert FAILURE_AUDIENCE_KEY not in kwargs

    def test_sdr_not_ready_is_error_with_reason_and_audience(self) -> None:
        # SDR mirrors the gate: the failure surfaces through a workflow run log
        # read at the default ERROR filter, so the row must be the ERROR record.
        out = PreflightOutput(
            status=PreflightStatus.NOT_READY,
            checks=[
                PreflightCheck(name="auth", passed=False, error=AuthError(message="x"))
            ],
        )
        log = self._emit(out, surface=PreflightSurface.SDR)
        log.error.assert_called_once()
        log.info.assert_not_called()
        kwargs = log.error.call_args.kwargs
        assert kwargs["outcome"] == "not_ready"
        assert kwargs["reason"] == "AUTH"
        assert kwargs[FAILURE_AUDIENCE_KEY] == "USER"
        assert kwargs[PREFLIGHT_SURFACE_KEY] == "sdr"

    def test_http_not_ready_stays_info(self) -> None:
        # HTTP: the verdict IS the response body rendered in the setup form —
        # the log is not the delivery channel, so no level escalation.
        out = PreflightOutput(
            status=PreflightStatus.NOT_READY,
            checks=[
                PreflightCheck(name="auth", passed=False, error=AuthError(message="x"))
            ],
        )
        log = self._emit(out, surface=PreflightSurface.HTTP)
        log.info.assert_called_once()
        log.error.assert_not_called()

    def test_sdr_advisory_failure_warns(self) -> None:
        out = PreflightOutput(
            status=PreflightStatus.PARTIAL,
            checks=[
                PreflightCheck(name="auth", passed=True),
                PreflightCheck(name="tables", passed=False, message="advisory"),
            ],
        )
        log = self._emit(out, surface=PreflightSurface.SDR)
        log.warning.assert_called_once()
        log.error.assert_not_called()

    def test_sdr_clean_stays_info(self) -> None:
        out = PreflightOutput(status=PreflightStatus.READY, checks=[])
        log = self._emit(out, surface=PreflightSurface.SDR)
        log.info.assert_called_once()
        log.error.assert_not_called()

    def test_aggregate_error_outranks_first_failed_check(self) -> None:
        # Mirrors _build_block_error: SDR inserts a non-fatal secret-store row
        # ahead of the real failure and pins the real one on result.error, so
        # first-failed must not steal the row's reason or audience.
        out = PreflightOutput(
            status=PreflightStatus.NOT_READY,
            error=AuthError(message="real failure").to_failure_details(),
            checks=[
                PreflightCheck(
                    name="Secret store",
                    passed=False,
                    error=DependencyUnavailableError(
                        message="store degraded", service="secret_store"
                    ).to_failure_details(),
                ),
                PreflightCheck(name="auth", passed=False),
            ],
        )
        kwargs = self._emit(out, surface=PreflightSurface.SDR).error.call_args.kwargs
        assert kwargs["reason"] == "AUTH"
        assert kwargs[FAILURE_AUDIENCE_KEY] == "USER"

    def test_not_ready_untyped_reason_is_sentinel(self) -> None:
        out = PreflightOutput(
            status=PreflightStatus.NOT_READY,
            checks=[PreflightCheck(name="auth", passed=False, message="bad creds")],
        )
        kwargs = self._emit(out, surface=PreflightSurface.HTTP).info.call_args.kwargs
        assert kwargs["reason"] == "PREFLIGHT_CHECK_FAILED"
        # An untyped block is attributed to the same synthesized fallback the
        # gate row's details[0] is, so it stamps that fallback's audience — the
        # two surfaces used to disagree here (gate stamped, interactive did not).
        assert (
            kwargs[FAILURE_AUDIENCE_KEY]
            == _primary_failure(out, "myapp").audience.value
        )

    def test_partial_reason_names_the_failed_check_and_stamps_audience(self) -> None:
        # This row used to report `partial` while the gate row reported the
        # failed check's code for the identical verdict. A reason of `partial`
        # says only what `outcome` on the same row already says, and hides which
        # check failed — the run a dashboard most needs to rank.
        out = PreflightOutput(
            status=PreflightStatus.PARTIAL,
            checks=[
                PreflightCheck(name="auth", passed=True),
                PreflightCheck(
                    name="tables", passed=False, error=AuthError(message="advisory")
                ),
            ],
        )
        kwargs = self._emit(out, surface=PreflightSurface.HTTP).info.call_args.kwargs
        assert kwargs["outcome"] == "partial"
        assert kwargs["reason"] == "AUTH"
        assert kwargs[FAILURE_AUDIENCE_KEY] == "USER"

    def test_a_clean_row_keeps_the_status_as_its_reason(self) -> None:
        # Nothing failed, so there is no primary to attribute to and the status
        # stands. The two new keys stay off the row entirely.
        out = PreflightOutput(
            status=PreflightStatus.READY,
            checks=[PreflightCheck(name="auth", passed=True)],
        )
        kwargs = self._emit(out, surface=PreflightSurface.HTTP).info.call_args.kwargs
        assert kwargs["reason"] == "ready"
        assert FAILURE_CHECK_KEY not in kwargs
        assert FAILURE_MESSAGE_KEY not in kwargs

    def test_defaults_omit_optional_attrs(self) -> None:
        out = PreflightOutput(status=PreflightStatus.READY, checks=[])
        kwargs = self._emit(out, surface=PreflightSurface.SDR).info.call_args.kwargs
        assert kwargs["entrypoint"] == "<implicit>"
        assert "request_id" not in kwargs

    def test_every_surface_has_a_level_policy(self) -> None:
        # The enforcing half of the enum: a new PreflightSurface member with no
        # entry in the policy table fails here. _log_row_is_only_channel
        # deliberately defaults a miss to loud instead of raising (losing the
        # row beats logging it loud), so nothing at runtime would otherwise
        # notice — and pyright only warns, since this repo sets
        # reportArgumentType = "warning".
        assert set(_LOG_ROW_IS_ONLY_CHANNEL) == set(PreflightSurface)

    def test_every_interactive_outcome_has_a_level_policy(self) -> None:
        # The same enforcing half for the *outcome* vocabulary. Adding a member
        # to INTERACTIVE_RAISE_OUTCOMES without routing it at both surfaces
        # fails here; _INTERACTIVE_ROW_IS_LOUD defaults a miss to loud, so
        # runtime would silently mis-level it instead.
        assert set(_INTERACTIVE_ROW_IS_LOUD) == {
            (outcome, only_channel)
            for outcome in INTERACTIVE_RAISE_OUTCOMES
            for only_channel in (False, True)
        }

    @pytest.mark.parametrize("surface", list(PreflightSurface))
    def test_every_surface_emits_one_row_carrying_its_wire_string(
        self, surface: PreflightSurface
    ) -> None:
        # Parametrized over the enum so a newly added member is exercised
        # rather than only routed: exactly one row, and the attribute is the
        # plain wire string dashboards filter on, not the enum object.
        out = PreflightOutput(
            status=PreflightStatus.NOT_READY,
            checks=[
                PreflightCheck(name="auth", passed=False, error=AuthError(message="x"))
            ],
        )
        log = self._emit(out, surface=surface)
        calls = log.info.call_count + log.warning.call_count + log.error.call_count
        assert calls == 1
        kwargs = (
            log.info.call_args or log.warning.call_args or log.error.call_args
        ).kwargs
        assert kwargs[PREFLIGHT_SURFACE_KEY] == surface.value
        assert type(kwargs[PREFLIGHT_SURFACE_KEY]) is str


class TestEmitPreflightCrashOutcome:
    """CONNECT-1170 gap 6: a handler crash still produces a crash-marked row."""

    def test_typed_error_crash_row_attributes(self) -> None:
        log = mock.MagicMock()
        exc = DependencyUnavailableError(message="x", service="warehouse")
        emit_preflight_crash_outcome(
            log,
            "myapp",
            exc,
            surface=PreflightSurface.HTTP,
            request_id="r-1",
        )
        log.error.assert_called_once()
        kwargs = log.error.call_args.kwargs
        assert log.error.call_args.args[0] == PREFLIGHT_CHECK_EVENT
        assert kwargs["outcome"] == "crashed"
        assert kwargs["reason"] == DependencyUnavailableError.code
        assert kwargs["checks"] == 0
        assert kwargs[CHECK_MATRIX_KEY] == EMPTY_CHECK_MATRIX
        assert kwargs[PREFLIGHT_SURFACE_KEY] == "http"
        assert kwargs[FAILURE_AUDIENCE_KEY] == DependencyUnavailableError.audience.value
        assert kwargs["request_id"] == "r-1"

    def test_client_fault_is_counted_but_not_a_crash(self) -> None:
        # A wrong password (AUTH -> 401) is the response working as designed,
        # not a handler crash; in the crash series it would let setup-form
        # typos dominate, but dropping it entirely would re-open the
        # denominator hole. So it gets its own outcome, at the surface's
        # level policy: INFO on HTTP (the response carries the failure),
        # ERROR on SDR (the row is the only channel).
        log = mock.MagicMock()
        emit_preflight_crash_outcome(
            log, "myapp", AuthError(message="x"), surface=PreflightSurface.HTTP
        )
        log.error.assert_not_called()
        row = log.info.call_args.kwargs
        assert row["outcome"] == "client_fault"
        assert row["reason"] == AuthError.code
        assert row[FAILURE_AUDIENCE_KEY] == AuthError.audience.value

        log = mock.MagicMock()
        emit_preflight_crash_outcome(
            log,
            "myapp",
            HandlerError("bad request", http_status=400),
            surface=PreflightSurface.SDR,
        )
        log.info.assert_not_called()
        assert log.error.call_args.kwargs["outcome"] == "client_fault"

    def test_untyped_error_crash_row_attributes(self) -> None:
        log = mock.MagicMock()
        exc = ValueError("boom")
        emit_preflight_crash_outcome(log, "myapp", exc, surface=PreflightSurface.SDR)
        log.error.assert_called_once()
        kwargs = log.error.call_args.kwargs
        assert kwargs["outcome"] == "crashed"
        assert kwargs["reason"] == "ValueError"
        assert kwargs[PREFLIGHT_SURFACE_KEY] == "sdr"
        assert FAILURE_AUDIENCE_KEY not in kwargs
        assert "request_id" not in kwargs


class TestOutcomeRowNamesTheFailure:
    """The outcome row answers "which check, and why" without a second record.

    ``reason`` is a code and ``check_matrix`` carries no message, so before
    these fields the human line existed only on the adjacent "Completing
    activity as failed" record under ``exception.message``. A production
    escalation was filed as log loss on exactly that gap.
    """

    async def test_block_row_names_the_failing_check_and_its_message(
        self, capture_preflight_outcomes
    ) -> None:
        out = PreflightOutput(
            status=PreflightStatus.NOT_READY,
            checks=[
                PreflightCheck(name="credentialScopes", passed=True),
                PreflightCheck(
                    name="scannerApiAvailability",
                    passed=False,
                    error=AppPermissionDeniedError(
                        message="The admin API returned 403.",
                        suggested_action="Grant read-only admin API access.",
                    ),
                ),
            ],
        )
        with pytest.raises(ApplicationError):
            await _verdict_gate(out)(PreflightGateInput())
        ev = _outcome_event(capture_preflight_outcomes)
        assert ev.get(FAILURE_CHECK_KEY) == "scannerApiAvailability"
        assert ev.get(FAILURE_MESSAGE_KEY) == "The admin API returned 403."

    async def test_the_lifecycle_body_and_the_row_carry_one_sentence(
        self, capture_preflight_outcomes
    ) -> None:
        # The interceptor's BLOCKED line and the row's failure.message both read
        # details[0], so a Body substring search and a JSONExtract land on the
        # same text. The block's *rendered* message is the builder's "Preflight
        # failed: <every failed check's line, joined>", which would repeat the
        # token the lifecycle line already carries and, here, drag in a check
        # the row deliberately does not name.
        out = PreflightOutput(
            status=PreflightStatus.NOT_READY,
            checks=[
                PreflightCheck(
                    name="secretStore",
                    passed=False,
                    message="Secret store lagged; retried.",
                ),
                PreflightCheck(
                    name="scannerApiAvailability",
                    passed=False,
                    error=AppPermissionDeniedError(
                        message="The admin API returned 403."
                    ),
                ),
            ],
        )
        with pytest.raises(ApplicationError) as raised:
            await _verdict_gate(out)(PreflightGateInput())
        body = preflight_block_message(raised.value)
        assert body == _outcome_event(capture_preflight_outcomes)[FAILURE_MESSAGE_KEY]
        assert body == "The admin API returned 403."
        assert "Secret store lagged" not in body
        assert not body.startswith("Preflight failed")

    async def test_a_block_without_details_still_yields_its_rendered_line(
        self,
    ) -> None:
        # The fallback: a producer whose details[0] this reader cannot parse
        # must cost the reader the prefix, not the sentence.
        block = ApplicationError(
            "Preflight failed: the scanner API denied the probe",
            {"not": "a FailureDetails"},
            type="PreflightFailed",
            non_retryable=True,
        )
        assert (
            preflight_block_message(block)
            == "Preflight failed: the scanner API denied the probe"
        )

    async def test_message_is_redacted_before_it_reaches_the_row(
        self, capture_preflight_outcomes
    ) -> None:
        # Scrubbed by the FailureDetails validator, so this holds whatever route
        # the message took to reach the row; the emit site's own redact_and_cap
        # is the cap plus defence in depth. A driver exception routinely carries
        # a connection string, and this pins that none of it lands as a log
        # attribute. The sibling below covers the one string the validator
        # genuinely never sees: a raw PreflightOutput.message.
        out = PreflightOutput(
            status=PreflightStatus.NOT_READY,
            checks=[
                PreflightCheck(
                    name="auth",
                    passed=False,
                    error=AuthError(
                        message="connect failed: postgres://u:pw@h/db?password=hunter2"
                    ),
                )
            ],
        )
        with pytest.raises(ApplicationError):
            await _verdict_gate(out)(PreflightGateInput())
        message = _outcome_event(capture_preflight_outcomes)[FAILURE_MESSAGE_KEY]
        assert "hunter2" not in message
        assert "u:pw@h" not in message
        assert "connect failed" in message

    async def test_overlong_message_is_capped_keeping_both_ends(
        self, capture_preflight_outcomes
    ) -> None:
        # A head-only cut would spend the budget on boilerplate and delete the
        # sentence naming what failed, which is always at the tail.
        message = "HEAD-MARKER" + ("x" * 4000) + "TAIL-MARKER"
        out = PreflightOutput(
            status=PreflightStatus.NOT_READY,
            checks=[
                PreflightCheck(
                    name="auth", passed=False, error=AuthError(message=message)
                ),
            ],
        )
        with pytest.raises(ApplicationError):
            await _verdict_gate(out)(PreflightGateInput())
        emitted = _outcome_event(capture_preflight_outcomes)[FAILURE_MESSAGE_KEY]
        assert len(emitted) < len(message)
        assert emitted.startswith("HEAD-MARKER")
        assert emitted.endswith("TAIL-MARKER")
        assert "chars elided" in emitted

    async def test_aggregate_error_wins_but_the_name_comes_from_the_check(
        self, capture_preflight_outcomes
    ) -> None:
        # SDR inserts a non-fatal row ahead of the real failure and pins the real
        # one on result.error, so first-failed would steal the banner. The
        # aggregate belongs to no single check, so the name still comes from the
        # failed check it describes.
        out = PreflightOutput(
            status=PreflightStatus.NOT_READY,
            error=AppPermissionDeniedError(
                message="Scanner API denied."
            ).to_failure_details(),
            checks=[
                PreflightCheck(
                    name="scannerApiAvailability",
                    passed=False,
                    error=AuthError(message="a per-check line that must not win"),
                ),
            ],
        )
        with pytest.raises(ApplicationError):
            await _verdict_gate(out)(PreflightGateInput())
        ev = _outcome_event(capture_preflight_outcomes)
        assert ev[FAILURE_CHECK_KEY] == "scannerApiAvailability"
        assert ev[FAILURE_MESSAGE_KEY] == "Scanner API denied."

    async def test_advisory_failure_on_a_proceeded_run_still_names_itself(
        self, capture_preflight_outcomes
    ) -> None:
        out = PreflightOutput(
            status=PreflightStatus.READY,
            checks=[
                PreflightCheck(name="conn", passed=True),
                PreflightCheck(
                    name="version", passed=False, message="Source is a minor behind."
                ),
            ],
        )
        await _verdict_gate(out)(PreflightGateInput())
        ev = _outcome_event(capture_preflight_outcomes)
        assert ev["outcome"] == "proceeded"
        assert ev[FAILURE_CHECK_KEY] == "version"
        assert ev[FAILURE_MESSAGE_KEY] == "Source is a minor behind."

    async def test_a_clean_run_carries_neither_key(
        self, capture_preflight_outcomes
    ) -> None:
        out = PreflightOutput(
            status=PreflightStatus.READY,
            checks=[PreflightCheck(name="conn", passed=True)],
        )
        await _verdict_gate(out)(PreflightGateInput())
        ev = _outcome_event(capture_preflight_outcomes)
        assert ev["outcome"] == "proceeded"
        assert FAILURE_CHECK_KEY not in ev
        assert FAILURE_MESSAGE_KEY not in ev

    def test_an_unverifiable_source_names_the_synthesized_check(self) -> None:
        # The no-verdict path shapes itself as a normal verdict with one failed
        # check, so it reports through these fields unchanged rather than
        # needing a parallel path.
        verdict = unverifiable_preflight_result(
            RuntimeError("handler blew up"), "myapp"
        )
        row = gate_outcome_row(
            app_name="myapp",
            entrypoint="crawl",
            outcome=PreflightRowOutcome.BLOCKED,
            reason="INTERNAL",
            checks=verdict.checks,
            mode=PreflightGateMode.HARD,
            classification=PreflightClassification.SOURCE_UNVERIFIABLE,
            duration_ms=1.0,
            budget_seconds=150,
            attempt=1,
            decision=None,
            primary=_primary_failure(verdict, "myapp"),
        )
        assert row[FAILURE_CHECK_KEY] == UNVERIFIABLE_CHECK_NAME
        assert "handler blew up" in row[FAILURE_MESSAGE_KEY]

    def test_the_interactive_row_carries_the_same_two_keys(self) -> None:
        # Same gap, same fix: the Config-tab surface is where support is sent
        # when the gate row does not explain itself.
        out = PreflightOutput(
            status=PreflightStatus.NOT_READY,
            checks=[
                PreflightCheck(
                    name="scannerApiAvailability",
                    passed=False,
                    error=AppPermissionDeniedError(
                        message="The admin API returned 403."
                    ),
                )
            ],
        )
        log = mock.MagicMock()
        emit_preflight_check_outcome(
            log, "myapp", out, surface=PreflightSurface.SDR, entrypoint="crawl"
        )
        kwargs = log.error.call_args.kwargs
        assert kwargs[FAILURE_CHECK_KEY] == "scannerApiAvailability"
        assert kwargs[FAILURE_MESSAGE_KEY] == "The admin API returned 403."

    async def test_both_surfaces_agree_on_the_same_verdict(
        self, capture_preflight_outcomes
    ) -> None:
        # One helper feeds both rows precisely so support reads the same answer
        # whichever surface they land on.
        def _verdict() -> PreflightOutput:
            return PreflightOutput(
                status=PreflightStatus.NOT_READY,
                checks=[
                    PreflightCheck(
                        name="scannerApiAvailability",
                        passed=False,
                        error=AppPermissionDeniedError(
                            message="The admin API returned 403."
                        ),
                    )
                ],
            )

        with pytest.raises(ApplicationError):
            await _verdict_gate(_verdict())(PreflightGateInput())
        gate = _outcome_event(capture_preflight_outcomes)

        log = mock.MagicMock()
        emit_preflight_check_outcome(
            log, "myapp", _verdict(), surface=PreflightSurface.SDR
        )
        interactive = log.error.call_args.kwargs

        keys = (FAILURE_CHECK_KEY, FAILURE_MESSAGE_KEY)
        assert {k: gate[k] for k in keys} == {k: interactive[k] for k in keys}

    async def test_the_same_error_on_aggregate_and_check_is_matched_by_value(
        self, capture_preflight_outcomes
    ) -> None:
        # A handler may hand the same AppError to both. PreflightOutput and
        # PreflightCheck each coerce it independently, so the row sees two
        # distinct FailureDetails objects describing one failure.
        blocking = AppPermissionDeniedError(message="The admin API returned 403.")
        out = PreflightOutput(
            status=PreflightStatus.NOT_READY,
            error=blocking,
            checks=[
                PreflightCheck(
                    name="advisoryFirst", passed=False, error=AuthError(message="noise")
                ),
                PreflightCheck(name="scannerApi", passed=False, error=blocking),
            ],
        )
        with pytest.raises(ApplicationError):
            await _verdict_gate(out)(PreflightGateInput())
        ev = _outcome_event(capture_preflight_outcomes)
        assert ev[FAILURE_CHECK_KEY] == "scannerApi"
        assert ev[FAILURE_MESSAGE_KEY] == "The admin API returned 403."

    async def test_an_unattributable_aggregate_omits_the_name_rather_than_guessing(
        self, capture_preflight_outcomes
    ) -> None:
        # Several checks failed and the aggregate matches none of them, so any
        # name would be a guess. Naming the wrong check is worse than naming
        # none: `reason` and `failure.check` would disagree and support would
        # chase the wrong one.
        out = PreflightOutput(
            status=PreflightStatus.NOT_READY,
            error=AppPermissionDeniedError(
                message="Aggregate that describes neither check."
            ).to_failure_details(),
            checks=[
                PreflightCheck(
                    name="first", passed=False, error=AuthError(message="a")
                ),
                PreflightCheck(
                    name="second", passed=False, error=AuthError(message="b")
                ),
            ],
        )
        with pytest.raises(ApplicationError):
            await _verdict_gate(out)(PreflightGateInput())
        ev = _outcome_event(capture_preflight_outcomes)
        assert FAILURE_CHECK_KEY not in ev
        assert ev[FAILURE_MESSAGE_KEY] == "Aggregate that describes neither check."

    async def test_same_code_on_two_checks_is_told_apart_by_message(
        self, capture_preflight_outcomes
    ) -> None:
        # Two checks fail the same way and only the message distinguishes them.
        # Matching on code alone would find both, and two matches is no answer —
        # the name would be dropped for a verdict that can be attributed exactly.
        blocking = AuthError(message="The second credential is the expired one.")
        out = PreflightOutput(
            status=PreflightStatus.NOT_READY,
            error=blocking,
            checks=[
                PreflightCheck(
                    name="primaryCredential",
                    passed=False,
                    error=AuthError(message="The first credential is fine, advisory."),
                ),
                PreflightCheck(
                    name="secondaryCredential", passed=False, error=blocking
                ),
            ],
        )
        with pytest.raises(ApplicationError):
            await _verdict_gate(out)(PreflightGateInput())
        ev = _outcome_event(capture_preflight_outcomes)
        assert ev[FAILURE_CHECK_KEY] == "secondaryCredential"
        assert ev[FAILURE_MESSAGE_KEY] == "The second credential is the expired one."

    async def test_proceeded_row_message_comes_from_the_same_check_as_reason(
        self, capture_preflight_outcomes
    ) -> None:
        # `reason` on a proceeded row is the first failed check's code. The
        # message must come from that same check — not from an aggregate the
        # handler happened to set — or the row contradicts itself.
        out = PreflightOutput(
            status=PreflightStatus.PARTIAL,
            error=AppPermissionDeniedError(message="aggregate the row must not use"),
            checks=[
                PreflightCheck(
                    name="version",
                    passed=False,
                    error=AuthError(message="Source is a minor behind."),
                ),
            ],
        )
        await _verdict_gate(out)(PreflightGateInput())
        ev = _outcome_event(capture_preflight_outcomes)
        assert ev["outcome"] == "proceeded"
        assert ev["reason"] == "AUTH"
        assert ev[FAILURE_CHECK_KEY] == "version"
        assert ev[FAILURE_MESSAGE_KEY] == "Source is a minor behind."

    def test_interactive_proceeded_row_agrees_with_the_gate_row(self) -> None:
        # Same verdict shape as above, on the interactive surface: the two rows
        # attribute a proceeded run identically, first failed check wins.
        out = PreflightOutput(
            status=PreflightStatus.PARTIAL,
            error=AppPermissionDeniedError(message="aggregate the row must not use"),
            checks=[
                PreflightCheck(
                    name="version",
                    passed=False,
                    error=AuthError(message="Source is a minor behind."),
                ),
            ],
        )
        log = mock.MagicMock()
        emit_preflight_check_outcome(log, "myapp", out, surface=PreflightSurface.SDR)
        kwargs = log.warning.call_args.kwargs
        assert kwargs[FAILURE_CHECK_KEY] == "version"
        assert kwargs[FAILURE_MESSAGE_KEY] == "Source is a minor behind."
        # reason comes off the same object as the other three, so the row cannot
        # name one cause and rank another. The gate row emits this same code for
        # this verdict; the two used to split here.
        assert kwargs["reason"] == "AUTH"
        assert kwargs[FAILURE_AUDIENCE_KEY] == "USER"

    async def test_row_and_raised_error_agree_when_only_the_aggregate_message_is_set(
        self, capture_preflight_outcomes
    ) -> None:
        # An un-migrated handler puts the sentence on result.message and marks a
        # check failed with no text of its own. details[0] and the row must
        # carry that sentence — the raised error's message already did, and the
        # Body line is built from it, so anything else contradicts Body.
        out = PreflightOutput(
            status=PreflightStatus.NOT_READY,
            message="The admin API (admin/workspaces/modified) returned 403.",
            checks=[PreflightCheck(name="scannerApiAvailability", passed=False)],
        )
        with pytest.raises(ApplicationError) as excinfo:
            await _verdict_gate(out)(PreflightGateInput())
        ev = _outcome_event(capture_preflight_outcomes)
        assert ev[FAILURE_MESSAGE_KEY] == (
            "The admin API (admin/workspaces/modified) returned 403."
        )
        assert ev[FAILURE_CHECK_KEY] == "scannerApiAvailability"
        # Same string, by construction: the error's message is the prefix plus
        # exactly what the row carries.
        assert excinfo.value.message == f"Preflight failed: {ev[FAILURE_MESSAGE_KEY]}"
        assert excinfo.value.details[0].message == ev[FAILURE_MESSAGE_KEY]

    async def test_untyped_message_is_redacted_in_the_raised_error_too(self) -> None:
        # The raised error's message becomes exception.message on the adjacent
        # record. It is built from raw PreflightOutput.message, which the
        # envelope validator never sees — so it must be redacted where built.
        out = PreflightOutput(
            status=PreflightStatus.NOT_READY,
            message="connect postgres://u:pw@h/db?password=hunter2 refused",
            checks=[PreflightCheck(name="conn", passed=False)],
        )
        with pytest.raises(ApplicationError) as excinfo:
            await _verdict_gate(out)(PreflightGateInput())
        assert "hunter2" not in excinfo.value.message
        assert "u:pw@" not in excinfo.value.message
        assert "refused" in excinfo.value.message

    async def test_an_untyped_check_is_named_when_its_line_is_the_attribution(
        self, capture_preflight_outcomes
    ) -> None:
        # Two un-migrated checks failed; only the first carries text, so the
        # fallback sentence is that check's own line. Naming it is not a guess.
        out = PreflightOutput(
            status=PreflightStatus.NOT_READY,
            checks=[
                PreflightCheck(
                    name="scannerApiAvailability",
                    passed=False,
                    message="The admin API returned 403.",
                ),
                PreflightCheck(name="workspaceSelection", passed=False),
            ],
        )
        with pytest.raises(ApplicationError):
            await _verdict_gate(out)(PreflightGateInput())
        ev = _outcome_event(capture_preflight_outcomes)
        assert ev[FAILURE_MESSAGE_KEY] == "The admin API returned 403."
        assert ev[FAILURE_CHECK_KEY] == "scannerApiAvailability"

    async def test_two_untyped_lines_joined_name_no_single_check(
        self, capture_preflight_outcomes
    ) -> None:
        # Both failed checks carry text, so the attribution is their lines
        # joined — a sentence that belongs to neither check alone.
        out = PreflightOutput(
            status=PreflightStatus.NOT_READY,
            checks=[
                PreflightCheck(name="first", passed=False, message="a"),
                PreflightCheck(name="second", passed=False, message="b"),
            ],
        )
        with pytest.raises(ApplicationError):
            await _verdict_gate(out)(PreflightGateInput())
        ev = _outcome_event(capture_preflight_outcomes)
        assert ev[FAILURE_MESSAGE_KEY] == "a; b"
        assert FAILURE_CHECK_KEY not in ev

    async def test_the_row_carries_the_remediation_when_the_handler_gave_one(
        self, capture_preflight_outcomes
    ) -> None:
        # The escalation's search included the remediation text. The envelope
        # already carries it as a distinct field; the row should too.
        out = PreflightOutput(
            status=PreflightStatus.NOT_READY,
            checks=[
                PreflightCheck(
                    name="scannerApiAvailability",
                    passed=False,
                    error=AppPermissionDeniedError(
                        message="The admin API returned 403.",
                        suggested_action="Enable read-only admin APIs for the principal.",
                    ),
                )
            ],
        )
        with pytest.raises(ApplicationError):
            await _verdict_gate(out)(PreflightGateInput())
        ev = _outcome_event(capture_preflight_outcomes)
        assert ev[FAILURE_SUGGESTED_ACTION_KEY] == (
            "Enable read-only admin APIs for the principal."
        )

    async def test_no_remediation_means_no_key(
        self, capture_preflight_outcomes
    ) -> None:
        out = PreflightOutput(
            status=PreflightStatus.NOT_READY,
            checks=[
                PreflightCheck(
                    name="auth", passed=False, error=AuthError(message="bad creds")
                )
            ],
        )
        with pytest.raises(ApplicationError):
            await _verdict_gate(out)(PreflightGateInput())
        assert FAILURE_SUGGESTED_ACTION_KEY not in _outcome_event(
            capture_preflight_outcomes
        )

    async def test_a_crashing_handler_puts_its_message_on_the_row(
        self, capture_preflight_outcomes
    ) -> None:
        # The source_unverifiable path, through the activity itself rather than
        # the row builder: a handler that raised instead of answering. An untyped
        # crash is INTERNAL, which a hard gate reports rather than blocks on
        # (FND-3040), so the message rides the would_block row.
        class _Crashing(DefaultHandler):
            async def preflight_check(self, input: PreflightInput) -> PreflightOutput:
                raise RuntimeError("driver blew up: connection reset by peer")

        gate = build_preflight_gate_activity(
            _Crashing(), app_name="myapp", mode=PreflightGateMode.HARD, attempts=1
        )
        result = await gate(PreflightGateInput())
        assert result.status is PreflightStatus.NOT_READY
        ev = _outcome_event(capture_preflight_outcomes)
        assert ev["outcome"] == "would_block"
        assert "driver blew up" in ev[FAILURE_MESSAGE_KEY]
        assert ev[FAILURE_CHECK_KEY] == UNVERIFIABLE_CHECK_NAME

    async def test_a_deprecated_fail_open_leaf_puts_its_message_on_the_row(
        self, capture_preflight_outcomes
    ) -> None:
        # The no_verdict row for a leaf still on the deprecated fail-open train
        # carries the leaf's own line, read off the rendered verdict — never
        # via leaf.to_failure_details(), which can raise for an unserialisable
        # leaf on a path that must not.
        class _Throttled(DefaultHandler):
            async def preflight_check(self, input: PreflightInput) -> PreflightOutput:
                raise DependencyUnavailableError(
                    message="Source API throttled: 429 after 3 retries",
                    service="source",
                )

        gate = build_preflight_gate_activity(
            _Throttled(), app_name="myapp", mode=PreflightGateMode.HARD, attempts=1
        )
        with (
            warnings.catch_warnings(),
        ):
            warnings.simplefilter("ignore", DeprecationWarning)
            result = await gate(PreflightGateInput())
        assert result.status is PreflightStatus.NOT_READY
        ev = _outcome_event(capture_preflight_outcomes)
        assert ev["outcome"] == "no_verdict"
        assert ev[FAILURE_MESSAGE_KEY] == "Source API throttled: 429 after 3 retries"
