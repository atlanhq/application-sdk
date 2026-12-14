"""How a preflight verdict is attributed and logged, for the worker's surfaces.

Handler-side, so the ``/workflows/v1/check`` route can emit its outcome row
without importing worker code (FND-3280: imports run worker → handler only).
The injected gate (``execution/_temporal/preflight_gate.py``) and the SDR
activity import these from here; the gate re-exports them under their old names.

The row itself — :class:`~application_sdk.preflight.outcome.OutcomeRow`, its
vocabulary and the attribution ladder — lives in
:mod:`application_sdk.preflight.outcome`, which the api distribution ships so
the API host records the same row (FND-4115). It is re-exported here under the
names it always had. What stays here is the worker's sink: the two emitters
that log a row through the structured logger. Nothing here touches Temporal.
"""

from __future__ import annotations

# Bound here by every earlier release, where the row was built; kept so an
# importer of any of them still resolves (FND-4115 moved the row to
# application_sdk.preflight.outcome).
from application_sdk._deprecation import deprecated
from application_sdk.contracts.base import SerializableEnum as SerializableEnum
from application_sdk.errors.base import AppError as AppError
from application_sdk.errors.base import redact_and_cap as redact_and_cap
from application_sdk.errors.base import redact_secrets as redact_secrets
from application_sdk.errors.categories import FailureCategory
from application_sdk.errors.leaves import PreconditionError as PreconditionError
from application_sdk.errors.wire import FailureDetails as FailureDetails
from application_sdk.handler._warmup import (  # noqa: F401 — re-exported; lives in the api distribution
    rows_outside_tiers,
)
from application_sdk.handler.contracts import CheckTier as CheckTier
from application_sdk.handler.contracts import PreflightCheck as PreflightCheck
from application_sdk.handler.contracts import PreflightOutput
from application_sdk.handler.contracts import PreflightStatus as PreflightStatus
from application_sdk.observability.events import PREFLIGHT_CHECK_EVENT
from application_sdk.observability.logger_adaptor import (
    CHECK_MATRIX_KEY as CHECK_MATRIX_KEY,
)
from application_sdk.observability.logger_adaptor import (
    PREFLIGHT_SURFACE_KEY as PREFLIGHT_SURFACE_KEY,
)
from application_sdk.observability.logger_adaptor import AtlanLoggerAdapter
from application_sdk.preflight import policy as _policy

# Re-exported: the row, its vocabulary and the attribution ladder moved to the
# api slice (FND-4115). Every name importers used here is still bound here, to
# the same object.
from application_sdk.preflight.outcome import (  # noqa: F401 — re-exported
    _CLIENT_FAULT_CATEGORIES,
    _INTERACTIVE_ROW_IS_LOUD,
    _LOG_ROW_IS_ONLY_CHANNEL,
    _PRIMARY_CHECK_RANKS,
    EMPTY_CHECK_MATRIX,
    FAILURE_AUDIENCE_KEY,
    FAILURE_CHECK_KEY,
    FAILURE_MESSAGE_KEY,
    FAILURE_SUGGESTED_ACTION_KEY,
    INTERACTIVE_RAISE_OUTCOMES,
    PREFLIGHT_FALLBACK_CODE,
    OutcomeRow,
    PreflightRowOutcome,
    PreflightSurface,
    _attributed_check,
    _check_matrix_json,
    _failure_fields,
    _fallback_failure,
    _fallback_message,
    _is_client_fault,
    _log_row_is_only_channel,
    _primary_failure,
    _proceeded_failure,
    _stamped,
)

# What a hard gate blocks on, and which of those it retries first: the gate's
# category policy, defined in application_sdk/preflight/policy.py and re-exported
# here under the names the gate and its tests import. :func:`_primary_failure`
# ranks by them on every surface.
GATE_BLOCKING_CATEGORIES: frozenset[FailureCategory] = _policy.BLOCKING
GATE_RETRIED_CATEGORIES: frozenset[FailureCategory] = _policy.RETRIED


@deprecated(
    "warn_if_partial is deprecated and does nothing; delete the call instead "
    "— PreflightStatus.PARTIAL is removed, so no verdict needs the warning. "
    "Will be removed in v4.0.0."
)
def warn_if_partial(result: PreflightOutput) -> None:
    """Do nothing: kept only so an importer still resolves.

    It warned when a handler returned ``PreflightStatus.PARTIAL``. That member
    is removed, so no verdict can trigger it.
    """


def _log_row(log: AtlanLoggerAdapter, row: OutcomeRow) -> None:
    """Log an interactive row through the worker's logger, at its own level."""
    getattr(log, row.interactive_level())(PREFLIGHT_CHECK_EVENT, **row.attributes())


def emit_preflight_check_outcome(
    log: AtlanLoggerAdapter,
    app_name: str,
    result: PreflightOutput,
    *,
    surface: PreflightSurface,
    entrypoint: str | None = None,
    request_id: str | None = None,
) -> None:
    """Emit the interactive-surface sibling of the gate's outcome row (FND-901).

    One schema, :class:`~application_sdk.preflight.outcome.OutcomeRow`, for
    every surface that runs ``Handler.preflight_check``, so the setup funnel
    (HTTP form check, SDR test-connection) is queryable next to run-time gate
    verdicts. Built by :meth:`OutcomeRow.for_verdict`, which attributes the
    verdict with the gate's own two ladders. The level follows whether the
    log is the delivery channel (:meth:`OutcomeRow.interactive_level`): a
    surface whose row is the only channel mirrors the gate's map
    (``not_ready`` at ERROR, a verdict carrying a failed advisory check at
    WARNING, clean at INFO); one that returns the verdict by another route
    stays INFO throughout. Handler crashes additionally emit a crash-marked
    row via :func:`emit_preflight_crash_outcome`. Callers pass their module
    logger so the row keeps the surface's source.
    """
    _log_row(
        log,
        OutcomeRow.for_verdict(
            result,
            app_name,
            surface=surface,
            entrypoint=entrypoint,
            request_id=request_id,
        ),
    )


def emit_preflight_crash_outcome(
    log: AtlanLoggerAdapter,
    app_name: str,
    exc: BaseException,
    *,
    surface: PreflightSurface,
    entrypoint: str | None = None,
    request_id: str | None = None,
) -> None:
    """Emit the outcome row for a raise on an interactive surface.

    A raise (HTTP form check, SDR test connection) produces no verdict body
    anywhere, so without this row the failure is invisible to the setup-funnel
    metrics built on the event — the case drops out of the denominator. Every
    raise is therefore *counted*, but attribution is split so the crash series
    keeps measuring handler health:

    - a real crash (untyped, or a 5xx-class typed error) emits
      ``outcome="crashed"`` at ERROR on every surface;
    - a client-input error (:func:`_is_client_fault` — an explicit sub-500
      ``http_status`` or a typed 4xx-class category, e.g. a wrong password)
      emits ``outcome="client_fault"`` instead, at the level
      ``_INTERACTIVE_ROW_IS_LOUD`` routes it to: ERROR where the row is the
      only channel (SDR), INFO where the response already carries the failure
      (HTTP). Dropping these entirely would
      re-open the denominator hole for the boundary steps (secret-store probe,
      credential resolution) the SDR surface wraps.

    Emitted in addition to (never instead of) each surface's own boundary
    error handling. The row is :meth:`OutcomeRow.for_crash`, so the split
    lives in one place and every surface, the API host included, applies the
    same judgement.
    """
    _log_row(
        log,
        OutcomeRow.for_crash(
            exc,
            app_name,
            surface=surface,
            entrypoint=entrypoint,
            request_id=request_id,
        ),
    )
