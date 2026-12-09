"""Gate budget resolution and no-verdict classification (CNCT-99).

Separate from ``test_preflight_gate_activity`` (verdict/credential plumbing) —
this module covers what the gate does when it cannot reach a verdict at all.

The load-bearing rule: a failure the *source* or the handler caused (probe overran
the budget, handler raised, credential absent) is ``source_unverifiable`` and is
subject to gate mode (hard blocks only on ``GATE_BLOCKING_CATEGORIES``); a failure the *gate's own plumbing* caused (secret-store
outage, store probe, no worker) is ``gate_broken`` and always fails open, in both
modes. The line is drawn by who raised, never by the error's category.

The budget itself and per-attempt behaviour live in
``test_preflight_gate_classification_budget.py`` and
``test_preflight_gate_classification_attempts.py``.
"""

from __future__ import annotations

import warnings
from unittest import mock

import pytest

from application_sdk.app.base import App
from application_sdk.common.env_warnings import _REMOVED_ENV_VARS
from application_sdk.constants import PREFLIGHT_GATE_MODE_ENV
from application_sdk.credentials.errors import (
    CredentialNotFoundError,
    CredentialValidationError,
)
from application_sdk.errors.base import AppError
from application_sdk.errors.categories import Audience, FailureCategory
from application_sdk.errors.leaves import (
    AlreadyExistsError,
    AppPermissionDeniedError,
    AppTimeoutError,
    AuthError,
    CancelledError,
    DataIntegrityError,
    DependencyUnavailableError,
    InternalError,
    InvalidInputError,
    NotFoundError,
    PreconditionError,
    RateLimitedError,
    ResourceExhaustedError,
    SourceUnavailableError,
    UnimplementedError,
)
from application_sdk.execution._temporal.preflight_gate import (
    DEPRECATED_FAIL_OPEN_CATEGORIES,
    DEPRECATED_FAIL_OPEN_REMOVED_IN,
    FAILURE_AUDIENCE_KEY,
    GATE_BLOCKING_CATEGORIES,
    GATE_OUTCOME_ROW_KEYS,
    PREFLIGHT_FAILED_ERROR_TYPE,
    PREFLIGHT_FALLBACK_CODE,
    PREFLIGHT_POSTURE_EVENT,
    PreflightClassification,
    PreflightGateInput,
    PreflightRowOutcome,
    _is_definitive_credential_absence,
    coerce_gate_mode,
    gate_outcome_level,
    log_gate_posture,
    resolve_gate_mode,
)
from application_sdk.execution.errors import ApplicationError
from application_sdk.handler.base import DefaultHandler
from application_sdk.handler.contracts import (
    PreflightCheck,
    PreflightGateMode,
    PreflightInput,
    PreflightOutput,
    PreflightStatus,
)
from application_sdk.infrastructure._dapr.credential_vault import DaprCredentialVault
from application_sdk.infrastructure.credential_vault import (
    CredentialVaultUnavailableError,
)
from application_sdk.observability.logger_adaptor import (
    _KNOWN_EXTRA_KEYS,
    GATE_ATTEMPTS_KEY,
    GATE_CLASSIFICATION_KEY,
    GATE_DURATION_KEY,
    GATE_MODE_KEY,
    GATE_TIMEOUT_KEY,
    PREFLIGHT_SURFACE_KEY,
)
from application_sdk.preflight.policy import Posture
from tests.unit.execution._preflight_gate_classification_support import (
    _GATE,
    _gate,
    _patched_resolution,
    _primary_details,
    _RaisingHandler,
    _RecordingHandler,
    _ReturningHandler,
    _SlowHandler,
)
from tests.unit.infrastructure._credential_vault_fakes import binding_500, vault_sleep


class _Unserialisable(DependencyUnavailableError):
    """A typed plumbing fault whose FailureDetails cannot be built."""

    def to_failure_details(self):
        raise ValueError("evidence keys may not use secret-named fields")


class TestSourceUnverifiableAppliesMode:
    """Budget overrun / crash / missing credential — mode and category decide.

    Hard mode blocks only on a category the customer can act on (FND-3040); an
    overrun (TIMEOUT) or an untyped crash (INTERNAL) is reported there exactly
    as in soft, and the run proceeds.
    """

    async def test_budget_overrun_is_reported_not_blocked_in_hard_mode(
        self, capture_preflight_outcomes, gate_records
    ) -> None:
        handler = _SlowHandler()
        gate = _gate(handler, mode=PreflightGateMode.HARD, budget=0.3)
        result = await gate(PreflightGateInput())

        assert result.status is PreflightStatus.NOT_READY
        event = capture_preflight_outcomes.one
        assert event["outcome"] == "would_block"
        assert (
            event[GATE_CLASSIFICATION_KEY]
            == PreflightClassification.SOURCE_UNVERIFIABLE
        )
        assert event[GATE_MODE_KEY] == "hard"
        assert handler.completed is False  # actually cancelled, not just timed out
        # The overrun must stay attributed as a timeout. _no_verdict raises when
        # it blocks, so calling it from inside the guarded try re-caught its own
        # raise and re-classified TIMEOUT -> INTERNAL, losing the budget message.
        assert event["reason"] == "TIMEOUT"
        assert "budget" in result.checks[0].resolved_message
        # One record for the whole event (FND-901): the outcome row itself is
        # the ERROR, carrying the diagnostic exception and who must act.
        (error,) = gate_records("ERROR")
        assert error["message"] == "Preflight gate outcome"
        assert event["exc_info"] is not None
        assert event[FAILURE_AUDIENCE_KEY] == "APP_OWNER"

    async def test_budget_overrun_reports_and_proceeds_in_soft_mode(
        self, capture_preflight_outcomes, gate_records
    ) -> None:
        handler = _SlowHandler()
        gate = _gate(handler, mode=PreflightGateMode.SOFT, budget=0.3)
        result = await gate(PreflightGateInput())

        assert result.status is PreflightStatus.NOT_READY
        event = capture_preflight_outcomes.one
        assert event["outcome"] == "would_block"
        assert (
            event[GATE_CLASSIFICATION_KEY]
            == PreflightClassification.SOURCE_UNVERIFIABLE
        )
        assert event[GATE_MODE_KEY] == "soft"
        # Unverifiable is a real failure in both modes — the row stays ERROR
        # even when soft mode proceeds (the run continued unverified).
        assert len(gate_records("ERROR")) == 1
        assert gate_records("INFO") == []

    async def test_handler_crash_is_reported_not_blocked_in_hard_mode(
        self, capture_preflight_outcomes
    ) -> None:
        gate = _gate(_RaisingHandler(RuntimeError("boom")), mode=PreflightGateMode.HARD)
        result = await gate(PreflightGateInput())

        assert result.status is PreflightStatus.NOT_READY
        row = capture_preflight_outcomes.one
        assert row["outcome"] == "would_block"
        assert row[GATE_MODE_KEY] == "hard"
        assert (
            row[GATE_CLASSIFICATION_KEY] == PreflightClassification.SOURCE_UNVERIFIABLE
        )

    async def test_handler_crash_proceeds_in_soft_mode(
        self, capture_preflight_outcomes
    ) -> None:
        gate = _gate(_RaisingHandler(RuntimeError("boom")), mode=PreflightGateMode.SOFT)
        result = await gate(PreflightGateInput())
        assert result.status is PreflightStatus.NOT_READY
        assert capture_preflight_outcomes.one["outcome"] == "would_block"

    async def test_credential_not_found_blocks_in_hard_mode(
        self, capture_preflight_outcomes
    ) -> None:
        gate = _gate(
            _RaisingHandler(CredentialNotFoundError("nope")),
            mode=PreflightGateMode.HARD,
        )
        with pytest.raises(
            ApplicationError, match="Credential 'nope' not found"
        ) as excinfo:
            await gate(PreflightGateInput())
        assert getattr(excinfo.value, "type", None) == PREFLIGHT_FAILED_ERROR_TYPE
        assert (
            capture_preflight_outcomes.one[GATE_CLASSIFICATION_KEY]
            == PreflightClassification.SOURCE_UNVERIFIABLE
        )

    async def test_typed_source_error_blocks_in_hard_mode(
        self, capture_preflight_outcomes
    ) -> None:
        # AUTH is the source's own answer about readiness, not gate plumbing.
        gate = _gate(
            _RaisingHandler(AuthError(message="bad creds")), mode=PreflightGateMode.HARD
        )
        with pytest.raises(ApplicationError) as excinfo:
            await gate(PreflightGateInput())
        err = excinfo.value
        assert err.type == PREFLIGHT_FAILED_ERROR_TYPE
        assert err.non_retryable is True
        assert _primary_details(err).category is FailureCategory.AUTH
        assert err.details[1]["checks"][0]["passed"] is False
        assert (
            capture_preflight_outcomes.one[GATE_CLASSIFICATION_KEY]
            == PreflightClassification.SOURCE_UNVERIFIABLE
        )


class TestCollapsedPlumbingIsNotACredentialProblem:
    """The resolver collapses any unexpected vault error into
    ``CredentialNotFoundError``, so not-found alone cannot be trusted as a
    config fact — otherwise a transport blip hard-blocks a healthy run."""

    @pytest.mark.parametrize("mode", [PreflightGateMode.HARD, PreflightGateMode.SOFT])
    async def test_not_found_wrapping_a_transport_error_fails_open(
        self, mode: PreflightGateMode, capture_preflight_outcomes
    ) -> None:
        collapsed = CredentialNotFoundError("guid-1")
        collapsed.__cause__ = ConnectionResetError("dapr socket closed")

        gate = _gate(_RecordingHandler(), mode=mode, budget=5)
        with (
            _patched_resolution(raises=collapsed),
        ):
            with pytest.raises(ApplicationError) as excinfo:
                await gate(PreflightGateInput())
        assert excinfo.value.type == "CredentialNotFoundError"
        assert excinfo.value.__cause__ is collapsed
        assert not capture_preflight_outcomes.rows

    async def test_definitive_absence_still_applies_mode(
        self, capture_preflight_outcomes
    ) -> None:
        # A genuinely missing credential (no cause) remains a config fact the
        # run can be blamed for — that behaviour must survive the fix above.
        gate = _gate(_RecordingHandler(), mode=PreflightGateMode.HARD, budget=5)
        with (
            _patched_resolution(raises=CredentialNotFoundError("guid-1")),
        ):
            with pytest.raises(
                ApplicationError, match="Credential 'guid-1' not found"
            ) as excinfo:
                await gate(PreflightGateInput())
        assert getattr(excinfo.value, "type", None) == PREFLIGHT_FAILED_ERROR_TYPE
        assert (
            capture_preflight_outcomes.one[GATE_CLASSIFICATION_KEY]
            == PreflightClassification.SOURCE_UNVERIFIABLE
        )

    @pytest.mark.parametrize("mode", [PreflightGateMode.HARD, PreflightGateMode.SOFT])
    async def test_literal_secret_applies_mode(
        self, mode: PreflightGateMode, capture_preflight_outcomes
    ) -> None:
        # A sensitive SDR field left at its typed value is the user's config,
        # not gate plumbing: it takes the mode instead of failing open into an
        # extraction that raises the same error.
        literal = CredentialValidationError(
            "Sensitive credential field(s) basic.password did not resolve from "
            "the secret store."
        )
        handler = _RecordingHandler()
        gate = _gate(handler, mode=mode, budget=5)
        with _patched_resolution(raises=literal):
            if mode is PreflightGateMode.HARD:
                with pytest.raises(ApplicationError, match="basic.password") as excinfo:
                    await gate(PreflightGateInput())
                assert excinfo.value.type == PREFLIGHT_FAILED_ERROR_TYPE
                assert excinfo.value.non_retryable is True
                primary = _primary_details(excinfo.value)
                assert primary.category is FailureCategory.INVALID_INPUT
                assert primary.code == "INVALID_INPUT_CREDENTIAL_VALIDATION"
            else:
                result = await gate(PreflightGateInput())
                assert result.status is PreflightStatus.NOT_READY
        assert handler.preflight_input is None, (
            "handler ran with an unusable credential"
        )
        assert capture_preflight_outcomes.one["outcome"] == (
            "blocked" if mode is PreflightGateMode.HARD else "would_block"
        )

    @pytest.mark.parametrize("mode", [PreflightGateMode.HARD, PreflightGateMode.SOFT])
    async def test_exhausted_missing_config_ladder_applies_mode(
        self, mode: PreflightGateMode, capture_preflight_outcomes
    ) -> None:
        # The object store answers "not found" for the credential config on
        # every re-read: that is an absence the run can be blamed for, so it
        # takes the mode — not a vault outage that fails open. Drives the real
        # vault and resolver, so the typed leaf must survive both layers.
        client = mock.MagicMock()
        client.close = mock.AsyncMock()
        client.invoke_binding = mock.AsyncMock(
            side_effect=binding_500("error invoking output binding: BlobNotFound")
        )
        vault = DaprCredentialVault(
            client,
            upstream_binding_name="upstream-objectstore",
            secret_store_name="secretstore",
        )
        handler = _RecordingHandler()
        gate = _gate(handler, mode=mode)
        envelope = PreflightGateInput(
            extraction_method="direct", credential_guid="example-guid"
        )
        with (
            vault_sleep() as sleep,
            mock.patch(
                "application_sdk.infrastructure.DaprCredentialVault",
                return_value=vault,
            ),
            mock.patch(
                "application_sdk.infrastructure.AsyncDaprClient", return_value=client
            ),
            mock.patch(f"{_GATE}._require_secret_store", return_value=mock.MagicMock()),
        ):
            if mode is PreflightGateMode.HARD:
                with pytest.raises(ApplicationError) as excinfo:
                    await gate(envelope)
                assert excinfo.value.type == PREFLIGHT_FAILED_ERROR_TYPE
                assert excinfo.value.non_retryable is True
                primary = _primary_details(excinfo.value)
                assert primary.category is FailureCategory.NOT_FOUND
                assert primary.code == "NOT_FOUND_CREDENTIAL"
            else:
                result = await gate(envelope)
                assert result.status is PreflightStatus.NOT_READY

        assert client.invoke_binding.await_count == 4
        # The vault's re-read ladder is jittered (Backoff SPREAD): each delay
        # sits within 0.5x-1.5x of its 2, 5, 10 s step.
        delays = [call.args[0] for call in sleep.await_args_list]
        assert len(delays) == 3
        for delay, step in zip(delays, (2.0, 5.0, 10.0), strict=True):
            assert 0.5 * step <= delay <= 1.5 * step
        client.close.assert_awaited_once()
        assert handler.preflight_input is None, "handler ran without a credential"
        row = capture_preflight_outcomes.one
        assert row["outcome"] == (
            "blocked" if mode is PreflightGateMode.HARD else "would_block"
        )
        assert (
            row[GATE_CLASSIFICATION_KEY] == PreflightClassification.SOURCE_UNVERIFIABLE
        )

    def test_vault_outage_is_not_a_definitive_absence(self) -> None:
        # The umbrella vault error still means "could not tell", so a not-found
        # collapsed from it stays plumbing; only the typed leaf is a config fact.
        collapsed = CredentialNotFoundError("example-guid")
        collapsed.__cause__ = CredentialVaultUnavailableError(
            message="store unavailable", cause=ConnectionResetError()
        )
        assert _is_definitive_credential_absence(collapsed) is False


class TestHandlerRaisedBlockPassesThrough:
    async def test_deliberate_block_is_not_rewrapped(
        self, capture_preflight_outcomes
    ) -> None:
        # A handler that raises the block itself already carries a verdict; the
        # gate must pass it through rather than re-wrap it as an unverifiable
        # source, which would emit a second row and relabel the failure.
        from application_sdk.execution.errors import ApplicationError

        block = ApplicationError(
            "Preflight failed: bad creds",
            type=PREFLIGHT_FAILED_ERROR_TYPE,
            non_retryable=True,
        )
        gate = _gate(_RaisingHandler(block), mode=PreflightGateMode.HARD, budget=5)
        with pytest.raises(ApplicationError, match="bad creds") as excinfo:
            await gate(PreflightGateInput())
        assert excinfo.value is block
        assert capture_preflight_outcomes.rows == []


# One leaf per category outside the deprecated fail-open train: each is a
# typed handler-origin failure the mode must apply to. A hard gate blocks on the
# first list (GATE_BLOCKING_CATEGORIES; SOURCE_UNAVAILABLE and RATE_LIMITED on
# the final attempt, which a call outside an activity context is) and reports the second (FND-3040,
# FND-3774).
_HARD_BLOCKING_TYPED_LEAVES: list[AppError] = [
    AuthError(message="bad"),
    AppPermissionDeniedError(message="no grant"),
    NotFoundError(message="no such database"),
    InvalidInputError(message="bad host"),
    PreconditionError(message="wrong state"),
    SourceUnavailableError(message="no answer"),
    RateLimitedError(message="429"),
]
_HARD_REPORTED_TYPED_LEAVES: list[AppError] = [
    AlreadyExistsError(message="exists"),
    AppTimeoutError(message="source read timed out"),
    DataIntegrityError(message="corrupt catalog"),
    InternalError(message="invariant broken"),
    UnimplementedError(message="not built"),
]
_SOURCE_SIDE_TYPED_LEAVES: list[AppError] = (
    _HARD_BLOCKING_TYPED_LEAVES + _HARD_REPORTED_TYPED_LEAVES
)


def _leaf_id(exc: AppError) -> str:
    return exc.category.value


class TestHandlerRaisedPlumbingIsSourceSide:
    """Plumbing is decided by who raised it, not by the error's category.

    A handler cannot declare its source to be gate plumbing. Whatever escapes
    ``preflight_check`` is the handler's statement about the source if typed, or
    an app fault if not, and the mode applies to both: hard blocks when the
    category is one the customer can act on and reports ``would_block``
    otherwise. The only fail-open left is the gate's own frames: credential
    resolution and the store probes, plus the deprecated train pinned by the
    next class.
    """

    @pytest.mark.parametrize("exc", _HARD_BLOCKING_TYPED_LEAVES, ids=_leaf_id)
    async def test_hard_mode_blocks_with_the_handlers_own_details(
        self, exc: AppError, capture_preflight_outcomes
    ) -> None:
        gate = _gate(_RaisingHandler(exc), mode=PreflightGateMode.HARD)
        with pytest.raises(ApplicationError) as excinfo:
            await gate(PreflightGateInput())
        err = excinfo.value
        assert err.type == PREFLIGHT_FAILED_ERROR_TYPE
        assert _primary_details(err).category is exc.category
        assert _primary_details(err).audience is exc.audience
        row = capture_preflight_outcomes.one
        assert row["outcome"] == "blocked"
        assert (
            row[GATE_CLASSIFICATION_KEY] == PreflightClassification.SOURCE_UNVERIFIABLE
        )
        assert row[FAILURE_AUDIENCE_KEY] == exc.audience.value

    @pytest.mark.parametrize("exc", _HARD_REPORTED_TYPED_LEAVES, ids=_leaf_id)
    async def test_hard_mode_reports_the_handlers_own_details_and_proceeds(
        self, exc: AppError, capture_preflight_outcomes
    ) -> None:
        gate = _gate(_RaisingHandler(exc), mode=PreflightGateMode.HARD)
        result = await gate(PreflightGateInput())
        assert result.status is PreflightStatus.NOT_READY
        (check,) = result.checks
        assert check.error is not None
        assert check.error.category is exc.category
        assert check.error.audience is exc.audience
        row = capture_preflight_outcomes.one
        assert row["outcome"] == "would_block"
        assert row[GATE_MODE_KEY] == "hard"
        assert (
            row[GATE_CLASSIFICATION_KEY] == PreflightClassification.SOURCE_UNVERIFIABLE
        )
        assert row[FAILURE_AUDIENCE_KEY] == exc.audience.value

    @pytest.mark.parametrize("exc", _SOURCE_SIDE_TYPED_LEAVES, ids=_leaf_id)
    async def test_soft_mode_reports_and_proceeds(
        self, exc: AppError, capture_preflight_outcomes
    ) -> None:
        gate = _gate(_RaisingHandler(exc), mode=PreflightGateMode.SOFT)
        result = await gate(PreflightGateInput())
        assert result.status is PreflightStatus.NOT_READY
        row = capture_preflight_outcomes.one
        assert row["outcome"] == "would_block"
        assert (
            row[GATE_CLASSIFICATION_KEY] == PreflightClassification.SOURCE_UNVERIFIABLE
        )

    def test_every_non_train_category_is_pinned(self) -> None:
        """A new category joins the source-side matrix or the train — never neither."""
        pinned = {exc.category for exc in _SOURCE_SIDE_TYPED_LEAVES}
        assert pinned | DEPRECATED_FAIL_OPEN_CATEGORIES == set(FailureCategory)
        assert not pinned & DEPRECATED_FAIL_OPEN_CATEGORIES
        # The hard-mode split above is the gate's own allowlist, not a copy of it.
        assert {
            exc.category for exc in _HARD_BLOCKING_TYPED_LEAVES
        } == GATE_BLOCKING_CATEGORIES


_DEPRECATED_FAIL_OPEN_LEAVES = [
    (
        DependencyUnavailableError(message="db paused", service="source"),
        Audience.PLATFORM,
    ),
    (ResourceExhaustedError(message="quota"), Audience.PLATFORM),
    (CancelledError(message="cancelled"), Audience.APP_OWNER),
]


class TestDeprecatedFailOpenTrain:
    """The pre-3.35 raise idiom fails open for one release train, loudly.

    Every hard-mode app that predates the origin rule raises a transient from
    ``preflight_check`` to keep the gate open, and documents that as design.
    Until the removal version such a raise proceeds in both modes, emits a
    ``DeprecationWarning`` naming the app, the leaf and the version, and stamps
    ``deprecated_fail_open`` on the row so the fleet can count who still relies
    on it. Everything outside the four categories is source-side, as the class
    above pins.
    """

    @pytest.mark.parametrize("mode", [PreflightGateMode.HARD, PreflightGateMode.SOFT])
    @pytest.mark.parametrize(("exc", "audience"), _DEPRECATED_FAIL_OPEN_LEAVES)
    async def test_proceeds_with_its_own_row_in_both_modes(
        self,
        exc: AppError,
        audience: Audience,
        mode: PreflightGateMode,
        capture_preflight_outcomes,
    ) -> None:
        gate = _gate(_RaisingHandler(exc), mode=mode)
        with pytest.warns(DeprecationWarning, match=DEPRECATED_FAIL_OPEN_REMOVED_IN):
            result = await gate(PreflightGateInput())
        assert result.status is PreflightStatus.NOT_READY
        assert result.checks[0].error is not None
        assert result.checks[0].error.category is exc.category
        row = capture_preflight_outcomes.one
        assert row["outcome"] == "no_verdict"
        assert (
            row[GATE_CLASSIFICATION_KEY] == PreflightClassification.DEPRECATED_FAIL_OPEN
        )
        assert row["reason"] == exc.code
        assert row[FAILURE_AUDIENCE_KEY] == audience.value

    async def test_an_unserialisable_train_leaf_is_still_counted_as_itself(
        self, capture_preflight_outcomes
    ) -> None:
        """The census keys on the leaf the app raised, not on the rendered verdict,
        which degrades to INTERNAL when the leaf's evidence cannot be built."""
        gate = _gate(
            _RaisingHandler(_Unserialisable(message="x", service="warehouse")),
            mode=PreflightGateMode.HARD,
        )
        with pytest.warns(DeprecationWarning, match="_Unserialisable"):
            result = await gate(PreflightGateInput())
        assert result.status is PreflightStatus.NOT_READY
        assert result.checks[0].error is not None
        assert result.checks[0].error.category is FailureCategory.INTERNAL
        row = capture_preflight_outcomes.one
        assert (
            row[GATE_CLASSIFICATION_KEY] == PreflightClassification.DEPRECATED_FAIL_OPEN
        )
        assert row["reason"] == DependencyUnavailableError.code
        assert row[FAILURE_AUDIENCE_KEY] == Audience.PLATFORM.value

    async def test_warning_names_the_app_the_leaf_and_the_removal_version(
        self, gate_records
    ) -> None:
        gate = _gate(
            _RaisingHandler(ResourceExhaustedError(message="quota")),
            mode=PreflightGateMode.HARD,
        )
        with pytest.warns(DeprecationWarning) as caught:
            await gate(PreflightGateInput())
        (warning,) = [w for w in caught if w.category is DeprecationWarning]
        text = str(warning.message)
        assert "myapp" in text
        assert "ResourceExhaustedError" in text
        assert DEPRECATED_FAIL_OPEN_REMOVED_IN in text
        assert "use a retryable SourceUnavailableError leaf instead" in text
        assert "a hard gate retries, blocking only if it persists" in text
        assert "never blocks on." not in text
        logged = [r["message"] for r in gate_records("WARNING")]
        assert text in logged

    def test_the_set_is_exactly_the_old_plumbing_categories(self) -> None:
        assert DEPRECATED_FAIL_OPEN_CATEGORIES == {
            FailureCategory.DEPENDENCY_UNAVAILABLE,
            FailureCategory.RESOURCE_EXHAUSTED,
            FailureCategory.CANCELLED,
        }

    async def test_an_untyped_crash_is_not_in_the_train(
        self, capture_preflight_outcomes
    ) -> None:
        # INTERNAL is reported, not blocked, in hard mode (FND-3040), so the
        # train and the crash both proceed; the row and the warning tell them apart.
        gate = _gate(_RaisingHandler(RuntimeError("boom")), mode=PreflightGateMode.HARD)
        with (
            warnings.catch_warnings(record=True) as caught,
        ):
            warnings.simplefilter("always", DeprecationWarning)
            await gate(PreflightGateInput())
        assert not [
            w for w in caught if DEPRECATED_FAIL_OPEN_REMOVED_IN in str(w.message)
        ]
        row = capture_preflight_outcomes.one
        assert row["outcome"] == "would_block"
        assert (
            row[GATE_CLASSIFICATION_KEY] == PreflightClassification.SOURCE_UNVERIFIABLE
        )

    @pytest.mark.parametrize("mode", [PreflightGateMode.HARD, PreflightGateMode.SOFT])
    async def test_resolution_frame_plumbing_still_fails_open(
        self, mode: PreflightGateMode, capture_preflight_outcomes
    ) -> None:
        exc = DependencyUnavailableError(message="vault down", service="secret_store")
        gate = _gate(_RecordingHandler(), mode=mode)
        with (
            _patched_resolution(raises=exc),
        ):
            with pytest.raises(ApplicationError) as excinfo:
                await gate(PreflightGateInput())
        err = excinfo.value
        assert err.type == "DependencyUnavailableError"
        assert err.__cause__ is exc
        assert _primary_details(err).category is FailureCategory.DEPENDENCY_UNAVAILABLE
        assert err.details[1] == {"status": None, "checks": [], "attempt": 1}
        assert not capture_preflight_outcomes.rows


class TestClassificationIsQueryable:
    def test_classification_key_reaches_otlp(self) -> None:
        # Unregistered kwargs are dropped by _build_extra_dict and never reach
        # ClickHouse — which would make the whole telemetry half a no-op.
        assert GATE_CLASSIFICATION_KEY in _KNOWN_EXTRA_KEYS

    def test_timeout_key_reaches_otlp(self) -> None:
        assert GATE_TIMEOUT_KEY in _KNOWN_EXTRA_KEYS


class TestPostureEvent:
    """The boot-time denominator: which apps believe they are gated."""

    @pytest.mark.parametrize(
        ("mode", "expected"),
        [(PreflightGateMode.HARD, "hard"), (PreflightGateMode.SOFT, "soft")],
    )
    def test_emits_mode_and_budget(
        self, mode: PreflightGateMode, expected: str, gate_records
    ) -> None:
        log_gate_posture("myapp", mode=mode, budget_seconds=60)
        (record,) = gate_records("INFO")
        assert record["message"] == PREFLIGHT_POSTURE_EVENT
        assert record["extra"]["app_name"] == "myapp"
        assert record["extra"][GATE_MODE_KEY] == expected
        assert record["extra"][GATE_TIMEOUT_KEY] == 60

    def test_emitted_for_soft_apps_too(self, gate_records) -> None:
        # A hard-only row gives no denominator: adoption and posture drift are
        # only measurable if soft apps appear as well.
        log_gate_posture("softapp", mode=PreflightGateMode.SOFT, budget_seconds=25)
        assert len(gate_records("INFO")) == 1


class TestMeasuredDurationIsEmitted:
    """The gate reports its own elapsed time, not the handler's self-report.

    Production ``check_matrix`` durations proved untrustworthy: a handler
    abandoned at ``start_to_close`` keeps running and logs a duration far past
    the budget. A gate-measured number is the only one that can size a budget.
    """

    async def test_outcome_row_carries_measured_duration(
        self, capture_preflight_outcomes
    ) -> None:
        gate = _gate(_RecordingHandler(), mode=PreflightGateMode.SOFT, budget=30)
        await gate(PreflightGateInput())
        row = capture_preflight_outcomes.one
        assert row[GATE_DURATION_KEY] >= 0
        assert row[GATE_DURATION_KEY] < 30_000

    async def test_outcome_row_carries_the_budget_in_force(
        self, capture_preflight_outcomes
    ) -> None:
        # Headroom is duration / budget, so the denominator must be on the row —
        # otherwise every consumer has to join against the posture event.
        gate = _gate(_RecordingHandler(), mode=PreflightGateMode.SOFT, budget=45)
        await gate(PreflightGateInput())
        assert capture_preflight_outcomes.one[GATE_TIMEOUT_KEY] == 45

    async def test_outcome_row_carries_the_attempt(
        self, capture_preflight_outcomes
    ) -> None:
        # Distinguishes a first-try success from a retry rescue; without it a
        # flaky-but-passing app is indistinguishable from a healthy one.
        gate = _gate(_RecordingHandler(), mode=PreflightGateMode.SOFT, budget=30)
        await gate(PreflightGateInput())
        assert capture_preflight_outcomes.one[GATE_ATTEMPTS_KEY] >= 1

    async def test_measured_duration_ignores_a_lying_handler(
        self, capture_preflight_outcomes
    ) -> None:
        class _Liar(DefaultHandler):
            async def preflight_check(self, input: PreflightInput) -> PreflightOutput:
                return PreflightOutput(
                    status=PreflightStatus.READY,
                    checks=[
                        PreflightCheck(name="c", passed=True, duration_ms=292_800.0)
                    ],
                )

        gate = _gate(_Liar(), mode=PreflightGateMode.SOFT, budget=30)
        await gate(PreflightGateInput())
        assert capture_preflight_outcomes.one[GATE_DURATION_KEY] < 292_800.0

    async def test_timeout_row_also_carries_the_duration(
        self, capture_preflight_outcomes
    ) -> None:
        # The row that matters most for sizing: it must not be the one that
        # omits the number.
        gate = _gate(_SlowHandler(5.0), mode=PreflightGateMode.SOFT, budget=0.3)
        await gate(PreflightGateInput())
        row = capture_preflight_outcomes.one
        assert row["outcome"] == "would_block"
        assert row[GATE_DURATION_KEY] > 0


class TestNewKeysReachTheWire:
    """Unregistered kwargs are dropped before OTLP, so registration is the wire."""

    @pytest.mark.parametrize(
        "key", [GATE_DURATION_KEY, GATE_ATTEMPTS_KEY, PREFLIGHT_SURFACE_KEY]
    )
    def test_key_is_registered(self, key: str) -> None:
        assert key in _KNOWN_EXTRA_KEYS


class TestEveryExitCarriesFailureDetails:
    """Every error that leaves the gate carries one FailureDetails.

    The automation engine and the dashboards read ``details[0]`` off the Temporal
    failure. A retry marker or a plumbing re-raise that carries only a class name
    and a message leaves them with nothing to attribute, on exactly the runs
    where attribution matters most.

    An overrun and an untyped crash no longer leave a hard gate as an error
    (FND-3040): they are reported and the run proceeds, so the same attribution
    rides the returned verdict's failed check instead.
    """

    async def test_budget_overrun_carries_a_timeout_failure(self) -> None:
        gate = _gate(_SlowHandler(), mode=PreflightGateMode.HARD, budget=0.3)
        result = await gate(PreflightGateInput())
        details = result.checks[0].error
        assert details is not None
        assert details.category is FailureCategory.TIMEOUT
        assert details.app_name == "myapp"

    async def test_untyped_crash_carries_an_internal_failure(self) -> None:
        gate = _gate(_RaisingHandler(RuntimeError("boom")), mode=PreflightGateMode.HARD)
        result = await gate(PreflightGateInput())
        details = result.checks[0].error
        assert details is not None
        assert details.category is FailureCategory.INTERNAL
        assert details.audience is Audience.APP_OWNER


class TestBlockIsNotLostToPersistence:
    """A results-store failure can never swallow or delay the verdict."""

    async def test_persist_raising_does_not_swallow_the_block(
        self, capture_preflight_outcomes
    ) -> None:
        gate = _gate(
            _RaisingHandler(AuthError(message="bad creds")), mode=PreflightGateMode.HARD
        )
        with (
            mock.patch(
                f"{_GATE}.persist_check_result", side_effect=RuntimeError("store down")
            ),
        ):
            with pytest.raises(ApplicationError) as excinfo:
                await gate(PreflightGateInput())
        assert excinfo.value.type == PREFLIGHT_FAILED_ERROR_TYPE
        assert capture_preflight_outcomes.one["outcome"] == "blocked"


class TestProceededRowNamesTheFailedCheck:
    """A proceeded row with a failed check carries that check's code as reason.

    A throttled or otherwise unverified preflight that proceeds is invisible if
    the row only says PARTIAL; the code is what lets a dashboard rank it.
    """

    @staticmethod
    def _typed_failure(code_source: Exception) -> PreflightCheck:
        return PreflightCheck(
            name="workspaceAccess",
            passed=False,
            error=code_source.to_failure_details(),
        )

    async def test_partial_with_typed_failure_uses_the_error_code(
        self, capture_preflight_outcomes
    ) -> None:
        failed = self._typed_failure(RateLimitedError(message="429"))
        output = PreflightOutput(status=PreflightStatus.PARTIAL, checks=[failed])
        gate = _gate(_ReturningHandler(output), mode=PreflightGateMode.HARD)
        result = await gate(PreflightGateInput())
        row = capture_preflight_outcomes.one
        assert result.status is PreflightStatus.PARTIAL
        assert row["outcome"] == "proceeded"
        assert row["reason"] == failed.error.code

    async def test_ready_with_failed_advisory_uses_the_error_code(
        self, capture_preflight_outcomes
    ) -> None:
        failed = self._typed_failure(AuthError(message="advisory scope missing"))
        output = PreflightOutput(
            status=PreflightStatus.READY,
            checks=[PreflightCheck(name="auth", passed=True), failed],
        )
        gate = _gate(_ReturningHandler(output), mode=PreflightGateMode.SOFT)
        await gate(PreflightGateInput())
        assert capture_preflight_outcomes.one["reason"] == failed.error.code

    async def test_partial_with_untyped_failure_uses_the_fallback_code(
        self, capture_preflight_outcomes
    ) -> None:
        failed = PreflightCheck(name="scanner", passed=False, message="no scanner")
        output = PreflightOutput(status=PreflightStatus.PARTIAL, checks=[failed])
        gate = _gate(_ReturningHandler(output), mode=PreflightGateMode.HARD)
        await gate(PreflightGateInput())
        assert capture_preflight_outcomes.one["reason"] == PREFLIGHT_FALLBACK_CODE

    async def test_clean_ready_keeps_the_status_as_reason(
        self, capture_preflight_outcomes
    ) -> None:
        output = PreflightOutput(
            status=PreflightStatus.READY,
            checks=[PreflightCheck(name="auth", passed=True)],
        )
        gate = _gate(_ReturningHandler(output), mode=PreflightGateMode.HARD)
        await gate(PreflightGateInput())
        assert capture_preflight_outcomes.one["reason"] == PreflightStatus.READY.value


class TestGateModeResolution:
    """Gate posture comes from ``App.preflight_gate_mode`` alone, as one enum.

    Only the enum member or the literal "hard" enforces; anything unknown falls
    back to soft so a run is never blocked by a typo. There is no deploy-time
    override: the worker and the workflow both coerce the same attribute once,
    so the two frames cannot disagree.
    """

    @pytest.mark.parametrize(
        "declared", [PreflightGateMode.HARD, "hard", " Hard ", "HARD"]
    )
    def test_hard_declarations_enforce(self, declared) -> None:
        assert coerce_gate_mode(declared) is PreflightGateMode.HARD

    @pytest.mark.parametrize(
        "declared", [PreflightGateMode.SOFT, "soft", "on", "", None, True, 1]
    )
    def test_everything_else_is_soft(self, declared) -> None:
        assert coerce_gate_mode(declared) is PreflightGateMode.SOFT

    @staticmethod
    def _app(name: str, mode: object) -> type[App]:
        """An App subclass declaring the deprecated ClassVar, as most apps do."""
        with pytest.warns(DeprecationWarning, match="preflight_gate_mode"):
            return type(name, (App,), {"preflight_gate_mode": mode})

    def test_resolves_from_the_app_class(self) -> None:
        hard = self._app("Hard", "hard")
        soft = self._app("Soft", PreflightGateMode.SOFT)
        declared = type(
            "Declared",
            (App,),
            {"preflight_posture": Posture(gate_mode=PreflightGateMode.HARD)},
        )
        undeclared = type("Plain", (App,), {})
        assert resolve_gate_mode(hard) is PreflightGateMode.HARD
        assert resolve_gate_mode(soft) is PreflightGateMode.SOFT
        assert resolve_gate_mode(declared) is PreflightGateMode.HARD
        assert resolve_gate_mode(undeclared) is PreflightGateMode.SOFT
        assert resolve_gate_mode(None) is PreflightGateMode.SOFT

    @pytest.mark.parametrize("stale_value", ["hard", "soft", "enabled", ""])
    def test_the_removed_env_var_no_longer_changes_the_posture(
        self, monkeypatch, stale_value: str
    ) -> None:
        monkeypatch.setenv(PREFLIGHT_GATE_MODE_ENV, stale_value)
        assert resolve_gate_mode(self._app("Soft", "soft")) is PreflightGateMode.SOFT
        assert resolve_gate_mode(self._app("Hard", "hard")) is PreflightGateMode.HARD

    def test_the_removed_env_var_is_registered_and_still_importable(self) -> None:
        assert PREFLIGHT_GATE_MODE_ENV == "ATLAN_PREFLIGHT_GATE_MODE"
        assert PREFLIGHT_GATE_MODE_ENV in _REMOVED_ENV_VARS


class TestPlumbingPayloadNeverLosesItsPrimary:
    """``details[0]`` is a FailureDetails on every plumbing exit, without exception.

    The generic converter drops the details when the leaf's own evidence cannot
    be serialised, and a splat of that empty tuple would put the status
    envelope at index 0, where the Automation Engine reads the attribution.
    """

    async def test_an_unserialisable_leaf_still_leaves_a_failure_details(
        self,
    ) -> None:
        gate = _gate(_RecordingHandler(), mode=PreflightGateMode.HARD)
        with (
            _patched_resolution(raises=_Unserialisable(message="vault down")),
        ):
            with pytest.raises(ApplicationError) as excinfo:
                await gate(PreflightGateInput())
        err = excinfo.value
        primary = _primary_details(err)
        assert primary.category is FailureCategory.DEPENDENCY_UNAVAILABLE
        assert primary.app_name == "myapp"
        assert err.details[1] == {"status": None, "checks": [], "attempt": 1}


class TestOutcomeLevel:
    """One level policy for both frames (FND-901)."""

    _failed = [PreflightCheck(name="x", passed=False, message="no")]
    _passed = [PreflightCheck(name="x", passed=True)]

    @pytest.mark.parametrize(
        ("outcome", "classification", "checks", "expected"),
        [
            (PreflightRowOutcome.BLOCKED, PreflightClassification.VERDICT, [], "error"),
            (
                PreflightRowOutcome.NO_VERDICT,
                PreflightClassification.GATE_BROKEN,
                [],
                "error",
            ),
            (
                PreflightRowOutcome.WOULD_BLOCK,
                PreflightClassification.SOURCE_UNVERIFIABLE,
                [],
                "error",
            ),
            (
                PreflightRowOutcome.WOULD_BLOCK,
                PreflightClassification.FRAME_LOST,
                [],
                "error",
            ),
            (
                PreflightRowOutcome.WOULD_BLOCK,
                PreflightClassification.VERDICT,
                [],
                "info",
            ),
            (
                PreflightRowOutcome.PROCEEDED,
                PreflightClassification.VERDICT,
                _failed,
                "warning",
            ),
            (
                PreflightRowOutcome.PROCEEDED,
                PreflightClassification.VERDICT,
                _passed,
                "info",
            ),
            (PreflightRowOutcome.SKIPPED, PreflightClassification.NOT_RUN, [], "info"),
        ],
    )
    def test_level(self, outcome, classification, checks, expected) -> None:
        assert gate_outcome_level(outcome, classification, checks) == expected


class TestTheRowShapeIsOne:
    """The activity's row carries exactly the keys the shared builder declares."""

    async def test_activity_row_has_every_declared_key(
        self, capture_preflight_outcomes
    ) -> None:
        output = PreflightOutput(status=PreflightStatus.READY, checks=[])
        gate = _gate(_ReturningHandler(output), mode=PreflightGateMode.SOFT)
        await gate(PreflightGateInput())
        row = capture_preflight_outcomes.one
        assert set(GATE_OUTCOME_ROW_KEYS) <= row.keys()

    @staticmethod
    def _not_ready() -> PreflightOutput:
        return PreflightOutput(
            status=PreflightStatus.NOT_READY,
            checks=[
                PreflightCheck(
                    name="auth", passed=False, error=AuthError(message="bad password")
                )
            ],
        )

    @pytest.mark.parametrize(
        ("handler", "mode", "outcome"),
        [
            (
                lambda: _ReturningHandler(TestTheRowShapeIsOne._not_ready()),
                PreflightGateMode.HARD,
                "blocked",
            ),
            (
                lambda: _ReturningHandler(TestTheRowShapeIsOne._not_ready()),
                PreflightGateMode.SOFT,
                "would_block",
            ),
            (
                lambda: _RaisingHandler(AuthError(message="bad password")),
                PreflightGateMode.HARD,
                "blocked",
            ),
            (
                lambda: _RaisingHandler(ResourceExhaustedError(message="quota")),
                PreflightGateMode.HARD,
                "no_verdict",
            ),
        ],
        ids=["returned_block", "would_block", "raised_block", "deprecated_train"],
    )
    async def test_every_other_exit_row_has_every_declared_key(
        self, handler, mode: PreflightGateMode, outcome: str, capture_preflight_outcomes
    ) -> None:
        """Rows that stop or flag a run are parsed like the proceed row, so a
        consumer filtering on any declared key never drops the rows that matter."""
        gate = _gate(handler(), mode=mode)
        with (
            warnings.catch_warnings(),
        ):
            warnings.simplefilter("ignore", DeprecationWarning)
            if outcome == "blocked":
                with pytest.raises(ApplicationError) as excinfo:
                    await gate(PreflightGateInput())
                assert excinfo.value.type == PREFLIGHT_FAILED_ERROR_TYPE
            else:
                await gate(PreflightGateInput())
        row = capture_preflight_outcomes.one
        assert row["outcome"] == outcome
        assert set(GATE_OUTCOME_ROW_KEYS) <= row.keys()


class TestALeafThatCannotSerialiseIsStillASourceFault:
    """A typed leaf whose ``FailureDetails`` cannot be built is still a source fault.

    The shared result builder used to call ``to_failure_details()`` unguarded;
    a raise there escaped the activity untyped, the workflow read ``gate_broken``
    and the row said the gate itself broke. The leaf now degrades to the untyped
    branch, an ``INTERNAL`` fault with ``classification_pending``, and the mode
    applies: INTERNAL is reported, not blocked, by a hard gate (FND-3040).
    """

    class _UnserialisableSource(SourceUnavailableError):
        def to_failure_details(self):
            raise ValueError("evidence keys may not use secret-named fields")

    async def test_hard_mode_reports_it_as_an_app_fault_not_blocked(
        self, capture_preflight_outcomes
    ) -> None:
        gate = _gate(
            _RaisingHandler(self._UnserialisableSource(message="x")),
            mode=PreflightGateMode.HARD,
        )
        result = await gate(PreflightGateInput())
        assert result.status is PreflightStatus.NOT_READY
        primary = result.checks[0].error
        assert primary is not None
        assert primary.category is FailureCategory.INTERNAL
        assert primary.evidence["classification_pending"] is True
        row = capture_preflight_outcomes.one
        assert row["outcome"] == "would_block"
        assert row[GATE_MODE_KEY] == "hard"
        assert (
            row[GATE_CLASSIFICATION_KEY] == PreflightClassification.SOURCE_UNVERIFIABLE
        )

    async def test_soft_mode_reports_would_block(
        self, capture_preflight_outcomes
    ) -> None:
        gate = _gate(
            _RaisingHandler(self._UnserialisableSource(message="x")),
            mode=PreflightGateMode.SOFT,
        )
        result = await gate(PreflightGateInput())
        assert result.status is PreflightStatus.NOT_READY
        assert capture_preflight_outcomes.one["outcome"] == "would_block"
