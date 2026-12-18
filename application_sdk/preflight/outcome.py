"""One preflight outcome row, for every surface that runs an app's checks.

:class:`OutcomeRow` is the schema. Every surface builds one: the Temporal gate
(``Preflight gate outcome``), the ``/workflows/v1/check`` route on the worker
and on the API host, and SDR test-connection (``Preflight check outcome``).
They differ only in the sink: the gate logs it at the level its classification
calls for and persists its verdict; HTTP hands it to its
:class:`~application_sdk.handler.routes.PreflightObserver`; SDR logs it.

The projections are views of the one row: :meth:`OutcomeRow.attributes` is the
log row, and :attr:`OutcomeRow.verdict` is what the persisted check result and
the ``/check`` response are built from. Gate-only fields (:class:`GateFields`)
are optional and unset on the interactive surfaces.

Also here, because the row needs them: the row vocabulary
(:class:`PreflightRowOutcome`, :class:`PreflightSurface`, the ``failure.*``
keys) and the attribution ladder that turns a verdict into the one
:class:`~application_sdk.errors.wire.FailureDetails` a row names
(:func:`_primary_failure`, :func:`_proceeded_failure`, :func:`_failure_fields`).
``application_sdk.handler._preflight_outcome`` re-exports them under the names
it always had.

Nothing here imports Temporal or ``application_sdk.observability``, so the api
distribution ships it and the API host builds the same row as the worker. The
attribute keys are therefore spelled here; a unit test pins them equal to the
constants in ``application_sdk.observability.logger_adaptor``, which the
worker's logger allowlists.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Final

import msgspec

from application_sdk.contracts.base import SerializableEnum
from application_sdk.errors.base import AppError, redact_and_cap, redact_secrets
from application_sdk.errors.categories import FailureCategory
from application_sdk.errors.leaves import PreconditionError
from application_sdk.errors.wire import FailureDetails
from application_sdk.handler.contracts import (
    CheckTier,
    PreflightCheck,
    PreflightGateMode,
    PreflightOutput,
    PreflightStatus,
)
from application_sdk.preflight import policy as _policy

__all__ = [
    "APP_NAME_KEY",
    "CHECKS_KEY",
    "CHECK_MATRIX_KEY",
    "EMPTY_CHECK_MATRIX",
    "ENTRYPOINT_KEY",
    "FAILURE_AUDIENCE_KEY",
    "FAILURE_CHECK_KEY",
    "FAILURE_MESSAGE_KEY",
    "FAILURE_SUGGESTED_ACTION_KEY",
    "GATE_ATTEMPTS_KEY",
    "GATE_CLASSIFICATION_KEY",
    "GATE_DECISION_KEY",
    "GATE_DECISION_REASON_KEY",
    "GATE_DURATION_KEY",
    "GATE_MODE_KEY",
    "GATE_TIER_KEY",
    "GATE_TIMEOUT_KEY",
    "GateFields",
    "INTERACTIVE_RAISE_OUTCOMES",
    "OUTCOME_KEY",
    "OutcomeRow",
    "PREFLIGHT_CHECK_EVENT",
    "PREFLIGHT_FALLBACK_CODE",
    "PREFLIGHT_SURFACE_KEY",
    "PreflightRowOutcome",
    "PreflightSurface",
    "REASON_KEY",
    "REQUEST_ID_KEY",
    "WARMUP_DURATION_KEY",
    "WARMUP_OUTCOME_KEY",
    "WARMUP_TRANSITIONS_KEY",
    "WarmupFields",
]

#: The body of the interactive surfaces' row. Same string as
#: ``application_sdk.observability.events.PREFLIGHT_CHECK_EVENT``.
PREFLIGHT_CHECK_EVENT: Final = "Preflight check outcome"

# The row's attribute keys. Wire strings: dashboards and connector-pulse query
# them, so none may be renamed (docs/standards/cross-repo-contracts.md).
APP_NAME_KEY: Final = "app_name"
ENTRYPOINT_KEY: Final = "entrypoint"
OUTCOME_KEY: Final = "outcome"
REASON_KEY: Final = "reason"
CHECKS_KEY: Final = "checks"
REQUEST_ID_KEY: Final = "request_id"
CHECK_MATRIX_KEY: Final = "check_matrix"
PREFLIGHT_SURFACE_KEY: Final = "preflight_surface"
GATE_MODE_KEY: Final = "gate_mode"
GATE_CLASSIFICATION_KEY: Final = "gate_classification"
GATE_TIMEOUT_KEY: Final = "gate_timeout_seconds"
GATE_DECISION_KEY: Final = "gate_decision"
GATE_DECISION_REASON_KEY: Final = "gate_decision_reason"
GATE_DURATION_KEY: Final = "gate_duration_ms"
GATE_ATTEMPTS_KEY: Final = "gate_attempt"
GATE_TIER_KEY: Final = "gate_tier"
WARMUP_OUTCOME_KEY: Final = "warmup_outcome"
WARMUP_DURATION_KEY: Final = "warmup_duration_ms"
WARMUP_TRANSITIONS_KEY: Final = "warmup_transitions"

# Contract sentinel stamped as the primary FailureDetails.code on a fallback block
# (a handler that returned NOT_READY without a typed check error). It replaces the
# generic PRECONDITION code so the outcome event's ``reason`` distinguishes an
# un-migrated block from a typed one (whose reason is the handler error's own code,
# e.g. AUTH). category/audience/retryable are unchanged.
PREFLIGHT_FALLBACK_CODE = "PREFLIGHT_CHECK_FAILED"

# The check matrix for an outcome where no check ran — a skipped gate, or a
# fail-open the workflow reports without ever seeing the activity's result.
# Emitted rather than omitted so ``check_matrix`` is present on *every* outcome:
# a consumer can then parse it unconditionally instead of branching on presence,
# and a branch mishandled in the dropping direction is how a gate that never
# reached a verdict vanishes from the numerator it belongs in.
EMPTY_CHECK_MATRIX = "[]"

# The order :func:`_primary_failure` ranks failed checks' errors in when the
# verdict has no aggregate: the gate's policy (``ATTRIBUTION_RANKS``).
_PRIMARY_CHECK_RANKS: tuple[frozenset[FailureCategory], ...] = _policy.ATTRIBUTION_RANKS


# Who must act, stamped on the outcome row (FND-901). Same key and values the log
# interceptor projects from raised AppErrors, riding the OTel ``failure.``
# passthrough — but stamped here explicitly, because the row is emitted before
# the block is raised and would otherwise carry no audience.
FAILURE_AUDIENCE_KEY = "failure.audience"

# The failing check's name and its human line. Conditional, like
# FAILURE_AUDIENCE_KEY and unlike GATE_OUTCOME_ROW_KEYS: a row with nothing
# failed carries neither. ``reason`` is a code so dashboards can separate fault
# classes, and ``check_matrix`` deliberately holds no messages, so without these
# a query on the row could not find the sentence: it lived only on the adjacent
# "Completing activity as failed" record. A blocked row also carries it as its
# own ``exception.message``, the field the run log panel shows.
# They use the ``failure.`` prefix the logger already passes through, so neither
# needs an entry in ``_KNOWN_EXTRA_KEYS``.
FAILURE_CHECK_KEY = "failure.check"
FAILURE_MESSAGE_KEY = "failure.message"
# The envelope's own remediation line, when the handler gave one. The
# escalation's search included the remediation text; keeping it a distinct
# key means "what happened" and "what to do" stay separately queryable.
FAILURE_SUGGESTED_ACTION_KEY = "failure.suggested_action"


def _check_matrix_json(checks: list[PreflightCheck]) -> str:
    """Compact per-check matrix for the outcome event, as one JSON string.

    Lands as a single ``LogAttributes`` value in ClickHouse, so connector-pulse
    can pattern-match verdicts against workflow outcomes (``JSONExtract``) with
    no schema change. Small fixed fields only — messages and evidence stay in
    the Temporal activity result. Blocking intent is not a per-check field: it
    is observable from the outcome itself (``would_block``/``blocked`` means
    the aggregate was NOT_READY; a failed check on a ``proceeded`` run is
    advisory by the handler's own choice).

    ``tier`` appears only on a ``WARMUP`` check, the same rule
    :meth:`PreflightCheck.to_wire` follows, so an app that never tiers its
    checks emits exactly the matrix it did before tiers existed.
    """
    rows = []
    for check in checks:
        row: dict[str, Any] = {
            "name": check.name,
            "passed": check.passed,
            "error_code": check.error.code if check.error else "",
            # Publish only a plausible elapsed time; nan/inf (msgspec would
            # emit null) and negatives collapse to the -1.0 "not measured"
            # sentinel so the ClickHouse row stays numeric for JSONExtract
            # and garbage never reads as a real duration. Never raise — a
            # raise here fails the gate open and loses the whole event.
            "duration_ms": check.duration_ms
            if math.isfinite(check.duration_ms) and check.duration_ms >= 0
            else -1.0,
        }
        if check.tier is not CheckTier.PREFLIGHT:
            row["tier"] = check.tier.value
        rows.append(row)
    return msgspec.json.encode(rows).decode()


def _primary_failure(result: PreflightOutput, app_name: str) -> FailureDetails:
    """The ``FailureDetails`` a NOT_READY-shaped verdict is attributed to.

    The handler's typed aggregate ``result.error`` when present. Otherwise the
    most decisive failed check's typed ``error``: the first in a blocking
    category the gate does not retry (AUTH, PERMISSION, ...), else the first in
    :data:`GATE_RETRIED_CATEGORIES` (SOURCE_UNAVAILABLE, RATE_LIMITED), else the
    first at all. With nothing typed,
    the first failed check's message wrapped in ``PreconditionError`` and
    stamped with the ``PREFLIGHT_FALLBACK_CODE`` sentinel ``code`` (so the
    outcome event's ``reason`` marks an un-migrated block).

    The aggregate wins outright because it is the reason the verdict is
    NOT_READY: it stays pinned to the real cause when a non-fatal row is
    inserted ahead of it (SDR), or when a READY verdict carrying a failed
    advisory row is downgraded by the storage probe. Ranking it against the
    rows would let that advisory row block a hard run. The rows are ranked
    because, with no aggregate, the gate decides on whichever row this picks
    (FND-3774): an unreachable or timed-out row listed ahead of a failed AUTH
    check must not let a run proceed on bad credentials, nor spend a retry on a
    fault waiting cannot fix. One function for every surface, so the row's
    ``reason``, the block decision, HTTP ``/check`` and SDR name the same
    failure.
    """
    errors = [c.error for c in result.checks if not c.passed and c.error is not None]
    primary_error = result.error or next(
        (e for rank in _PRIMARY_CHECK_RANKS for e in errors if e.category in rank),
        None,
    )
    if primary_error is not None:
        return _stamped(primary_error, app_name)
    return _fallback_failure(_fallback_message(result), app_name)


def _fallback_message(result: PreflightOutput) -> str:
    """The sentence an untyped ``NOT_READY`` verdict is attributed to.

    The aggregate's own line first — a handler that sets ``result.message`` is
    describing the verdict, and the docstring on :attr:`PreflightOutput.error`
    has always promised this rung; every failed check's line joined next, so a
    multi-failure verdict loses none of them; a fixed line last. One source for
    two consumers: the untyped ``details[0].message`` (via
    :func:`_fallback_failure`) and the raised error's message in
    :func:`_gate_error`, so for an untyped verdict the row, the wire envelope,
    ``exception.message`` and the interceptor's ``Body`` line carry one string
    by construction. Not redacted here — each consumer redacts where it lands
    (the envelope validator; ``_gate_error`` explicitly).
    """
    failed = [c for c in result.checks if not c.passed]
    joined = "; ".join(m for m in (c.resolved_message for c in failed) if m)
    return result.resolved_message or joined or "Preflight check failed"


def _stamped(details: FailureDetails, app_name: str) -> FailureDetails:
    """``details`` with ``app_name`` filled in if the producer left it empty."""
    if details.app_name is None:
        return details.model_copy(update={"app_name": app_name})
    return details


def _fallback_failure(message: str, app_name: str) -> FailureDetails:
    """The synthesized primary for a failure nobody typed.

    ``PreconditionError`` carrying the untyped check's own line, stamped with
    the ``PREFLIGHT_FALLBACK_CODE`` sentinel so the row's ``reason`` marks an
    un-migrated handler rather than passing off a guess as a real code.
    """
    return (
        PreconditionError(
            message=message or "Preflight check failed",
            app_name=app_name,
            retryable=False,
        )
        .to_failure_details()
        .model_copy(update={"code": PREFLIGHT_FALLBACK_CODE})
    )


def _attributed_check(
    failed: list[PreflightCheck], primary: FailureDetails
) -> PreflightCheck | None:
    """The failed check ``primary`` describes, or ``None`` when that is a guess.

    Never identity. The workflow frame recovers its evidence off the failure
    chain, so the object it holds crossed the wire and is not the one any check
    carries; a handler may also hand one ``AppError`` to both the aggregate and
    a check, which ``PreflightOutput`` and ``PreflightCheck`` coerce separately
    into two distinct ``FailureDetails``. ``==`` fails both times, because
    :func:`_primary_failure` stamps ``app_name`` on the copy it returns.

    ``(code, message)`` survives both round-trips. A lone failed check is
    unambiguous whether or not it matches. Anything else — several failed
    checks and no match, or several matching equally — has no answer, and a
    wrong name is worse than none: it would contradict ``reason`` on the same
    row and send a reader after the wrong check.
    """
    matched = [
        c
        for c in failed
        if (
            c.error is not None
            and c.error.code == primary.code
            and c.error.message == primary.message
        )
        or (
            # An un-migrated check: the fallback primary was built from the
            # failed lines, so a check whose own line is that sentence is the
            # one it describes. Compared redacted, as the envelope stored it.
            c.error is None
            and bool(c.resolved_message)
            and redact_secrets(c.resolved_message) == primary.message
        )
    ]
    if len(matched) == 1:
        return matched[0]
    if not matched and len(failed) == 1:
        return failed[0]
    return None


def _failure_fields(
    checks: list[PreflightCheck], primary: FailureDetails | None
) -> dict[str, str]:
    """The attributed failure's human line, and the check it belongs to.

    ``primary`` is whatever the caller derived ``reason`` from —
    :func:`_primary_failure` for a block, :func:`_proceeded_failure` for a run
    that went ahead, the recovered evidence for a dead frame — or ``None`` when
    ``reason`` is just the status. Nothing is re-derived here, so the row cannot
    name a cause its own ``reason`` disagrees with.

    ``failure.message`` follows ``primary`` whenever there is one, checks or no
    checks: a lost frame has an empty check list and a fully populated primary,
    and it is the case a reader most needs the sentence for. The message is
    capped and redacted (the envelope already redacts; this is the cap, and a
    second pass costs nothing). ``failure.check`` is best-effort and may be
    absent — see :func:`_attributed_check`.
    """
    if primary is None:
        return {}
    fields: dict[str, str] = {}
    if primary.message:
        fields[FAILURE_MESSAGE_KEY] = redact_and_cap(primary.message)
    if primary.suggested_action:
        fields[FAILURE_SUGGESTED_ACTION_KEY] = redact_and_cap(primary.suggested_action)
    failed = [c for c in checks if not c.passed]
    named = _attributed_check(failed, primary) if failed else None
    if named is not None:
        fields[FAILURE_CHECK_KEY] = named.name
    return fields


def _proceeded_failure(result: PreflightOutput, app_name: str) -> FailureDetails | None:
    """The failure a proceeded row is attributed to, or ``None`` when none failed.

    A run that proceeds past a failed advisory check is the one the dashboards
    need to rank, and a reason of ``PARTIAL`` hides which check failed. So the
    *first* failed check is the attribution — its typed error, or the same
    fallback an untyped block gets — and the row's ``reason``, ``failure.check``
    and ``failure.message`` all come off this one object. Unlike
    :func:`_primary_failure` this does not prefer ``result.error``: a proceeded
    verdict's aggregate, when a handler sets one, describes why it proceeded,
    not which check failed.
    """
    failed = next((c for c in result.checks if not c.passed), None)
    if failed is None:
        return None
    if failed.error is not None:
        return _stamped(failed.error, app_name)
    return _fallback_failure(failed.resolved_message, app_name)


class PreflightRowOutcome(SerializableEnum):
    """The ``outcome`` vocabulary the SDK's own machinery stamps on preflight rows.

    Enumerated for the same reason :class:`PreflightSurface` is — dashboards
    filter on these wire strings, so the set must be discoverable and pinned,
    not scattered literals. The gate row (``Preflight gate outcome``) uses the
    first five; the interactive row (``Preflight check outcome``) uses
    :class:`PreflightStatus` values for verdicts and ``CRASHED`` for a handler
    that raised. Values are shipped wire strings and must not be reworded.
    """

    PROCEEDED = "proceeded"
    BLOCKED = "blocked"
    WOULD_BLOCK = "would_block"
    NO_VERDICT = "no_verdict"
    SKIPPED = "skipped"
    CRASHED = "crashed"
    CLIENT_FAULT = "client_fault"
    WARMUP_EXHAUSTED = "warmup_exhausted"
    """Gate row only: the source was still warming at the app's warmup ceiling,
    so the ``WARMUP``-tier checks never ran. Whether the run stopped is the
    warmup posture's call, stamped as the row's ``gate_mode``. Connector-pulse
    buckets it as "warming", apart from ``no_verdict``."""


class PreflightSurface(SerializableEnum):
    """Which surface ran ``Handler.preflight_check`` outside a gated run.

    Stamped as ``preflight_surface`` on the interactive outcome row, and the
    input to the level policy below — so this is an enumerated vocabulary, not
    free text. Values are the wire strings already shipped in that attribute
    and must not be reworded: dashboards filter on them.
    """

    #: The ``/workflows/v1/check`` endpoint behind the setup form.
    HTTP = "http"
    #: The ``sdr:preflight_check`` Temporal activity (test-connection).
    SDR = "sdr"


#: Per surface: is the outcome row the customer's *only* sight of the verdict?
#:
#: The level policy turns on this, not on how expected the verdict is. HTTP
#: returns the verdict as the response body the setup form renders, so its row
#: is a duplicate and stays INFO. An SDR failure travels back through a workflow
#: whose run log the customer reads at the default ERROR filter, so that row
#: mirrors the gate's levels or the failure is invisible — the hole FND-901
#: exists to close.
#:
#: A table rather than a branch so the policy is *enumerable*:
#: ``test_every_surface_has_a_level_policy`` asserts these keys cover
#: ``PreflightSurface``, which fails CI for a new member nobody routed. An
#: exhaustive ``if``/``assert_never`` would only warn here — this repo sets
#: ``reportArgumentType = "warning"``, so pyright flags the gap without failing
#: on it.
_LOG_ROW_IS_ONLY_CHANNEL: dict[PreflightSurface, bool] = {
    PreflightSurface.HTTP: False,
    PreflightSurface.SDR: True,
}


def _log_row_is_only_channel(surface: PreflightSurface) -> bool:
    """Look up ``surface``'s level policy, defaulting an unrouted one to loud.

    Never raises on a miss: this is the emit path, and losing the row entirely
    is strictly worse than logging it one level too loud. The test above is what
    keeps the miss from happening.
    """
    return _LOG_ROW_IS_ONLY_CHANNEL.get(surface, True)


#: Categories the HTTP boundary answers with a 4xx (``service.py``'s
#: ``_CATEGORY_TO_HTTP``): the response working as designed, not a handler
#: crash. A wrong password (AUTH → 401) is the single most common preflight
#: failure; counting it as a crash would let setup-form typos dominate the
#: crash series and the metric would stop measuring handler health. A
#: consistency test pins this set against the HTTP mapping so the two
#: judgements cannot drift. Built on the gate's deterministic blocking set: a
#: failure a hard gate blocks on because the customer can act on it is, by the
#: same reasoning, the response working as designed, never a handler crash.
_CLIENT_FAULT_CATEGORIES: frozenset[FailureCategory] = (
    _policy.DETERMINISTIC_BLOCKING
    | {
        FailureCategory.ALREADY_EXISTS,
        FailureCategory.RATE_LIMITED,
        FailureCategory.CANCELLED,
    }
)


#: Per ``(outcome, row-is-only-channel)``: is the interactive row loud (ERROR)?
#:
#: A table rather than a branch for the same reason as
#: ``_LOG_ROW_IS_ONLY_CHANNEL`` above — the policy has to be *enumerable*, so
#: ``test_every_interactive_outcome_has_a_level_policy`` fails CI for an
#: outcome added to ``INTERACTIVE_RAISE_OUTCOMES`` without both surface
#: entries. A real crash is evidence about handler health and is
#: loud everywhere; a client fault is the response working as designed, so it
#: stays quiet where the response carries it (HTTP) and goes loud only where
#: the row is the customer's only sight of it (SDR).
_INTERACTIVE_ROW_IS_LOUD: dict[tuple[PreflightRowOutcome, bool], bool] = {
    (PreflightRowOutcome.CRASHED, False): True,
    (PreflightRowOutcome.CRASHED, True): True,
    (PreflightRowOutcome.CLIENT_FAULT, False): False,
    (PreflightRowOutcome.CLIENT_FAULT, True): True,
}

#: The outcomes :func:`emit_preflight_crash_outcome` can attribute a raise to.
#: The gate's own verdict values never reach that site.
INTERACTIVE_RAISE_OUTCOMES: tuple[PreflightRowOutcome, ...] = (
    PreflightRowOutcome.CRASHED,
    PreflightRowOutcome.CLIENT_FAULT,
)


def _is_client_fault(exc: BaseException) -> bool:
    """Whether ``exc`` is a client-facing input error, not a handler crash.

    An explicit sub-500 ``http_status`` (a ``HandlerError`` the caller already
    judged client-facing) or a typed category the HTTP boundary maps to a 4xx
    means the failure is the response working as designed.
    """
    status = getattr(exc, "http_status", None)
    if isinstance(status, int) and status < 500:
        return True
    return isinstance(exc, AppError) and type(exc).category in _CLIENT_FAULT_CATEGORIES


@dataclass(frozen=True, kw_only=True)
class WarmupFields:
    """A gate row's warmup wait, already in its wire form.

    ``outcome`` is the gate's ``WarmupOutcome``; ``duration_ms`` and
    ``transitions`` (one JSON string, like ``check_matrix``) are set once the
    wait has ended, so a ``warming`` row has neither.
    """

    outcome: SerializableEnum
    duration_ms: float | None = None
    transitions: str | None = None


@dataclass(frozen=True, kw_only=True)
class GateFields:
    """The fields only the Temporal gate's row carries.

    Every gate row carries ``mode`` through ``attempt``, whichever frame emits
    it, so a consumer filtering on ``gate_mode`` or ``gate_duration_ms`` never
    finds the key missing. ``decision`` is the
    :class:`~application_sdk.preflight.policy.GateAction` the gate enforced:
    ``None`` only on a ``skipped`` row, where no gate ran. ``tier`` and
    ``warmup`` are set only on the rows of a run that waited on a warmup.
    """

    mode: PreflightGateMode
    classification: SerializableEnum
    duration_ms: float
    budget_seconds: int
    attempt: int
    decision: _policy.GateAction | None
    tier: CheckTier | None = None
    warmup: WarmupFields | None = None

    def attributes(self) -> dict[str, Any]:
        """These fields as row attributes."""
        fields: dict[str, Any] = {
            GATE_MODE_KEY: self.mode.value,
            GATE_CLASSIFICATION_KEY: self.classification.value,
            GATE_DURATION_KEY: self.duration_ms,
            GATE_TIMEOUT_KEY: int(self.budget_seconds),
            GATE_ATTEMPTS_KEY: self.attempt,
        }
        if self.decision is not None:
            fields[GATE_DECISION_KEY] = self.decision.decision.value
            fields[GATE_DECISION_REASON_KEY] = self.decision.reason.value
        if self.tier is not None:
            fields[GATE_TIER_KEY] = self.tier.value
        if self.warmup is not None:
            fields[WARMUP_OUTCOME_KEY] = self.warmup.outcome.value
            if self.warmup.duration_ms is not None:
                fields[WARMUP_DURATION_KEY] = self.warmup.duration_ms
            if self.warmup.transitions is not None:
                fields[WARMUP_TRANSITIONS_KEY] = self.warmup.transitions
        return fields


@dataclass(frozen=True, kw_only=True)
class OutcomeRow:
    """One preflight outcome, as every surface records it.

    Built once per outcome, and every projection is read off it: the log row
    (:meth:`attributes`), and through :attr:`verdict` the persisted check
    result and the ``/check`` response. So the row's ``reason``, its
    ``failure.*`` fields and the verdict a caller sees cannot disagree.

    ``primary`` is whatever ``reason`` was derived from (``None`` when
    ``reason`` is just the status); ``failure.message``,
    ``failure.suggested_action`` and ``failure.check`` come off it and
    nothing is re-derived. ``surface`` and ``request_id`` are set by the
    interactive surfaces; ``gate`` only by the gate. An attempt the gate
    abandoned builds no row at all.
    """

    app_name: str
    entrypoint: str
    outcome: PreflightRowOutcome | PreflightStatus
    reason: str
    checks: list[PreflightCheck] = field(default_factory=list)
    primary: FailureDetails | None = None
    audience: str | None = None
    surface: PreflightSurface | None = None
    request_id: str | None = None
    gate: GateFields | None = None
    verdict: PreflightOutput | None = None

    @classmethod
    def for_verdict(
        cls,
        result: PreflightOutput,
        app_name: str,
        *,
        surface: PreflightSurface,
        entrypoint: str | None = None,
        request_id: str | None = None,
    ) -> OutcomeRow:
        """The row an interactive surface records for a verdict.

        Attributed with the same two ladders the gate uses: a ``NOT_READY``
        verdict to :func:`_primary_failure` (the aggregate wins, which SDR
        relies on when it inserts a non-fatal row ahead of the real failure),
        anything else to :func:`_proceeded_failure`. ``reason`` is that
        failure's code, or the status when no check failed.
        """
        primary: FailureDetails | None
        if result.status is PreflightStatus.NOT_READY:
            primary = _primary_failure(result, app_name)
        else:
            primary = _proceeded_failure(result, app_name)
        return cls(
            app_name=app_name,
            entrypoint=entrypoint or "<implicit>",
            outcome=result.status,
            reason=primary.code if primary is not None else result.status.value,
            checks=list(result.checks),
            primary=primary,
            audience=primary.audience.value if primary is not None else None,
            surface=surface,
            request_id=request_id,
            verdict=result,
        )

    @classmethod
    def for_crash(
        cls,
        exc: BaseException,
        app_name: str,
        *,
        surface: PreflightSurface,
        entrypoint: str | None = None,
        request_id: str | None = None,
    ) -> OutcomeRow:
        """The row an interactive surface records when the handler raised.

        ``outcome`` is ``client_fault`` for a client-input error
        (:func:`_is_client_fault`), ``crashed`` otherwise. ``reason`` is the
        typed wire code for an ``AppError``, the class name otherwise. No
        check ran, so the matrix is empty and there is no verdict.
        """
        return cls(
            app_name=app_name,
            entrypoint=entrypoint or "<implicit>",
            outcome=(
                PreflightRowOutcome.CLIENT_FAULT
                if _is_client_fault(exc)
                else PreflightRowOutcome.CRASHED
            ),
            reason=exc.code if isinstance(exc, AppError) else type(exc).__name__,
            audience=type(exc).audience.value if isinstance(exc, AppError) else None,
            surface=surface,
            request_id=request_id,
        )

    def attributes(self) -> dict[str, Any]:
        """The row as log attributes: the one log view, for every surface.

        ``check_matrix`` is present on every row (``[]`` where no check ran).
        ``failure.audience``, ``request_id``, ``preflight_surface``, the gate
        fields and the ``failure.*`` fields are present only when set.
        """
        row: dict[str, Any] = {
            APP_NAME_KEY: self.app_name,
            ENTRYPOINT_KEY: self.entrypoint,
            OUTCOME_KEY: self.outcome.value,
            REASON_KEY: self.reason,
            CHECKS_KEY: len(self.checks),
            CHECK_MATRIX_KEY: _check_matrix_json(self.checks),
        }
        if self.surface is not None:
            row[PREFLIGHT_SURFACE_KEY] = self.surface.value
        if self.gate is not None:
            row.update(self.gate.attributes())
        if self.audience is not None:
            row[FAILURE_AUDIENCE_KEY] = self.audience
        if self.request_id is not None:
            row[REQUEST_ID_KEY] = self.request_id
        row.update(_failure_fields(self.checks, self.primary))
        return row

    def interactive_level(self) -> str:
        """The log level an interactive surface records this row at.

        Follows whether the log is the delivery channel
        (:func:`_log_row_is_only_channel`). For a verdict: where the row is the
        only channel (SDR), ``not_ready`` is ERROR, a verdict carrying a failed
        check WARNING, a clean one INFO; elsewhere (HTTP) INFO throughout. For
        a raise: ``_INTERACTIVE_ROW_IS_LOUD``, default-loud on a miss. A
        surface-less row (the gate's) has its own level policy and is not
        asked.
        """
        only_channel = _log_row_is_only_channel(
            self.surface if self.surface is not None else PreflightSurface.SDR
        )
        if isinstance(self.outcome, PreflightRowOutcome):
            loud = _INTERACTIVE_ROW_IS_LOUD.get((self.outcome, only_channel), True)
            return "error" if loud else "info"
        if not only_channel:
            return "info"
        if self.outcome is PreflightStatus.NOT_READY:
            return "error"
        if any(not c.passed for c in self.checks):
            return "warning"
        return "info"
