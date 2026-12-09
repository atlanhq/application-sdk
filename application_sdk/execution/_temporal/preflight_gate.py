"""Injected pre-extraction preflight gate (HYP-1883).

A core SDK extraction-lifecycle activity. Every generated workflow's ``_run``
dispatches ``{app}:preflight`` as its first step (see
:func:`application_sdk.app.base._run_preflight_gate`). ``READY`` and ``PARTIAL``
return normally.

The activity raises ``ApplicationError(type="PreflightFailed")`` — red in Temporal,
attributed to preflight — for anything it can attribute to the **source** while the
app is in hard mode: a ``NOT_READY`` verdict, anything the handler raises (a typed
leaf is its statement about the source, an untyped crash is an app fault), a probe
overrunning the budget, or a provably absent credential. Failures of the gate's own
**plumbing** — its credential-resolution frame and the secret-store lookups inside
it — propagate instead, so the workflow fails open in either mode; a platform blip
must never fail a healthy run. The line is drawn by *who raised*, never by the
error's category: a handler cannot declare its source to be plumbing. The opt-in
artifact-store verification (``preflight_verify_storage``) is *not* plumbing: a
store that refuses the probe is a verdict on the run, deferred once to the next
attempt and then blocking in hard mode, including when that retry is killed and
only the deferred evidence survives in the chain.

Enforcement lives here because the activity bounds the handler itself and so
usually survives to classify the failure. When it does not — a probe that stalls
the event loop outlives the cancel and Temporal kills the frame — the workflow
applies the mode from the failure chain instead (:func:`classify_gate_failure`),
so a dead frame is never a silent proceed. A killed frame that left no evidence
is classified ``frame_lost`` rather than ``source_unverifiable``, because the
chain cannot separate a stalled probe from a worker that died under it. The mode
still applies: a hard-mode app has asked that an uncertified source never run,
and a stalled probe is the common cause and the one its owner can fix, while a
lost worker is rare, retried by Temporal, and separable in the dashboards by the
classification. Credential resolution also happens *inside* the activity; the
deterministic workflow only forwards the secret-free :class:`PreflightGateInput`.
"""

from __future__ import annotations

import asyncio
import time
import warnings
from collections.abc import Awaitable, Callable, Iterable, Iterator, Mapping
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, NamedTuple

import orjson
from pydantic import BaseModel, Field, ValidationError
from temporalio import activity, workflow
from temporalio.common import RetryPolicy
from temporalio.exceptions import TimeoutType
from typing_extensions import deprecated

from application_sdk import _deprecation
from application_sdk.app.registry import get_activity_name
from application_sdk.infrastructure.credential_vault import (
    CredentialConfigNotFoundError,
)
from application_sdk.infrastructure.secrets import SecretNotFoundError

with workflow.unsafe.imports_passed_through():
    from application_sdk.common.published_workflows import (
        OtherPublishedWorkflows,
        WorkflowListContractError,
        other_published_workflows,
    )
    from application_sdk.constants import (
        APP_ID,
        APPLICATION_VERSION,
        PREFLIGHT_RESULTS_ENDPOINT,
        PREFLIGHT_RESULTS_TIMEOUT_SECONDS,
    )
    from application_sdk.contracts.base import SerializableEnum
    from application_sdk.contracts.types import (
        ConnectionRef,
        connection_qualified_name_defect,
    )
    from application_sdk.credentials.errors import (
        CredentialNotFoundError,
        CredentialRoutingError,
    )
    from application_sdk.credentials.ingress import normalize_agent_json
    from application_sdk.credentials.ref import CredentialRef, CredentialResolvable
    from application_sdk.credentials.resolver import CredentialResolver
    from application_sdk.credentials.routing import (
        _connection_credential_fallback_guid,
        find_prebuilt_credential_ref,
    )
    from application_sdk.credentials.spec import AgentCredentialSpec
    from application_sdk.errors.base import (
        AppError,
        redact_secrets,
        sanitize_cause_repr,
    )
    from application_sdk.errors.base import redact_and_cap as redact_and_cap
    from application_sdk.errors.categories import FailureCategory
    from application_sdk.errors.leaves import (
        AppTimeoutError,
        DependencyUnavailableError,
        InternalError,
        InvalidInputError,
        SourceUnavailableError,
        SourceWarmupExhaustedError,
    )
    from application_sdk.errors.leaves import PreconditionError as PreconditionError
    from application_sdk.errors.wire import FailureDetails
    from application_sdk.execution._temporal.preflight_persist import (
        persist_check_result,
        raw_connection_qualified_name,
    )

    # Handler-side since FND-3280 so ``/check`` can emit its row without
    # importing this module. The gate reads them through the module, so none is
    # bound here: the old ``X as X`` re-exports are served, deprecated, by
    # ``__getattr__`` at the end of this module (FND-4122). ``redact_and_cap``
    # and ``PreconditionError`` above stay ``X as X``: every release before
    # FND-3280 imported them here.
    from application_sdk.handler import _preflight_outcome as _outcome
    from application_sdk.handler._warmup import (
        WARMUP_PROBE_TIMEOUT_DEFAULT_SECONDS,
        WARMUP_TERMINAL_CATEGORIES,
        _abandon,
        bounded_warmup_probe,
        warmup_progress_line,
        warmup_unavailable_error,
    )
    from application_sdk.handler._warmup import (
        clamp_declared_int as _clamp_declared_int,
    )
    from application_sdk.handler.context import bind_invocation_context
    from application_sdk.handler.contracts import (
        ALL_CHECK_TIERS,
        BaseConnectionConfig,
        BaseMetadataConfig,
        CheckTier,
        HandlerCredential,
        PreflightCheck,
        PreflightGateMode,
        PreflightInput,
        PreflightOutput,
        PreflightStatus,
        WarmupInput,
        WarmupObservation,
        WarmupState,
        unverifiable_preflight_result,
    )
    from application_sdk.infrastructure.context import get_infrastructure

    # Stable log bodies for the gate's two events — the contract connector-pulse
    # queries on. They live in the shared event-name registry and their values are
    # **unchanged** by the move there, so every dashboard string keeps working.
    # The outcome event is the gate's per-run verdict row; the posture event fires
    # once per gate-registered app at worker build and is the *denominator* the
    # outcome events cannot supply — an app that never reaches a verdict emits no
    # outcome row carrying ``gate_mode``, so "which apps believe they are gated" is
    # unanswerable from outcomes alone, and that is exactly the app whose broken
    # guarantee we most need to find.
    from application_sdk.observability.events import (
        PREFLIGHT_CHECK_EVENT as PREFLIGHT_CHECK_EVENT,
    )
    from application_sdk.observability.events import (
        PREFLIGHT_OUTCOME_EVENT,
        PREFLIGHT_POSTURE_EVENT,
    )
    from application_sdk.observability.logger_adaptor import (
        CHECK_MATRIX_KEY,
        GATE_ATTEMPTS_KEY,
        GATE_CLASSIFICATION_KEY,
        GATE_DECISION_KEY,
        GATE_DECISION_REASON_KEY,
        GATE_DURATION_KEY,
        GATE_MODE_KEY,
        GATE_TIER_KEY,
        GATE_TIMEOUT_KEY,
        WARMUP_DURATION_KEY,
        WARMUP_OUTCOME_KEY,
        WARMUP_TRANSITIONS_KEY,
        get_logger,
    )
    from application_sdk.observability.logger_adaptor import (
        PREFLIGHT_SURFACE_KEY as PREFLIGHT_SURFACE_KEY,
    )
    from application_sdk.observability.logger_adaptor import (
        AtlanLoggerAdapter as AtlanLoggerAdapter,
    )
    from application_sdk.preflight import policy as _policy

logger = get_logger(__name__)

PREFLIGHT_FAILED_ERROR_TYPE = "PreflightFailed"


def _iter_chain(exc: BaseException | None) -> Iterator[BaseException]:
    """Walk an error and its causes, Temporal's ``cause`` first, then ``__cause__``.

    Temporal wraps an activity's error in an ``ActivityError`` whose ``cause`` is
    the converted ``ApplicationError``; a plain Python chain hangs off
    ``__cause__``. Both are followed, cycles are cut.
    """
    seen: set[int] = set()
    current = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        yield current
        nxt = getattr(current, "cause", None)
        current = nxt if nxt is not None else current.__cause__


def is_preflight_block(exc: BaseException | None) -> bool:
    """Whether ``exc`` (or any cause in its chain) is the deliberate gate block.

    The activity raises ``ApplicationError(type="PreflightFailed")``; Temporal
    wraps it in an ``ActivityError``, so the marker may sit on a cause rather
    than the top-level error.
    """
    return any(
        getattr(link, "type", None) == PREFLIGHT_FAILED_ERROR_TYPE
        for link in _iter_chain(exc)
    )


def preflight_block_message(exc: BaseException | None) -> str:
    """The sentence the block is attributed to, redacted; ``""`` when there is none.

    For the interceptor's ``BLOCKED (preflight gate)`` lifecycle lines. The
    block may sit on a cause under Temporal's wrapper, so this reads the
    marker, not the wrapper. Temporal's ``str()`` prefixes the type
    (``PreflightFailed: …``); the ``message`` attribute is the clean line.

    ``details[0]`` is preferred over that rendered message, because it is the
    ``FailureDetails`` primary — the very object the outcome row's
    ``failure.message`` comes off. Taking it here means the searchable ``Body``
    and the structured attribute carry one sentence rather than two: the
    rendered message is :func:`_gate_error`'s ``"Preflight failed: <every
    failed check's line, joined>"``, which both repeats the token this lifecycle
    line already carries and, when more than one check failed, says something
    the row does not.

    It falls back to the rendered line for a ``details[0]`` this reader cannot
    parse, on the same terms as :func:`_gate_failure_evidence` — a newer
    producer's shape is not worth costing the reader the sentence entirely —
    and for a block raised without details at all.

    Redacted here rather than left to the envelope, because that fallback is
    built from ``PreflightOutput.message`` / ``PreflightCheck.message``, plain
    strings the ``FailureDetails`` validator never sees. Pure string work —
    safe in the workflow sandbox.
    """
    for link in _iter_chain(exc):
        if getattr(link, "type", None) != PREFLIGHT_FAILED_ERROR_TYPE:
            continue
        text = _attributed_message(link) or str(getattr(link, "message", None) or link)
        first = (text.strip().splitlines() or [""])[0]
        return redact_secrets(first)
    return ""


def _attributed_message(link: BaseException) -> str:
    """``details[0].message`` off a gate error; ``""`` when it cannot be read.

    Tolerant on purpose: this runs on the workflow frame, where ``details[0]``
    has crossed a JSON boundary, and inside an ``except`` that must never raise.
    """
    details = _sequence(getattr(link, "details", None))
    if not details:
        return ""
    try:
        return FailureDetails.model_validate(details[0]).message
    except Exception:  # noqa: BLE001 — workflow-frame reader that must never raise; an unreadable details[0] degrades to no message on the row the caller emits
        return ""


class GateFailure(NamedTuple):
    """What the workflow learned from a gate activity that returned no verdict."""

    classification: PreflightClassification
    evidence: FailureDetails | None
    checks: list[PreflightCheck]
    attempt: int


def _gate_failure_evidence(
    exc: BaseException | None,
) -> tuple[FailureDetails, list[PreflightCheck]] | None:
    """The typed evidence a gate attempt left in the failure chain, if any.

    A non-final attempt that could not reach a verdict raises the
    ``PreflightNoVerdict`` marker carrying the same payload as a block. Two
    producers: the storage-probe deferral (a failed store check downgrades the
    verdict to ``NOT_READY``, and the gate defers it to the next attempt rather
    than fail a hard run on one flaky probe), and a hard gate's deferral of a
    ``SOURCE_UNAVAILABLE`` failure (:func:`_defers_to_retry`). When
    Temporal kills that retry, the marker is the last attempt's failure in the
    chain and its ``details[0]`` is the fault the gate had already classified.
    ``None`` when no attempt got that far, and ``None`` for a ``details[0]``
    this reader cannot parse: the workflow frame must never raise, and a newer
    producer's shape is the gate's problem to report, not the run's to fail on.

    ``details[0]`` and the checks are judged separately. The primary is the
    SDK's own typed failure; the checks are handler-authored rows that have
    crossed a JSON boundary, and one of them not fitting (a ``duration_ms`` the
    encoder wrote as ``null``) must not turn a real source block into a
    fail-open.
    """
    for link in _iter_chain(exc):
        if getattr(link, "type", None) != PREFLIGHT_NO_VERDICT_ERROR_TYPE:
            continue
        details = _sequence(getattr(link, "details", None))
        if not details:
            return None
        try:
            primary = FailureDetails.model_validate(details[0])
        except Exception:  # noqa: BLE001 — workflow-frame reader that must never raise; no evidence makes the caller emit the GATE_BROKEN row with the stack trace
            return None
        envelope = details[1] if len(details) > 1 else None
        return primary, _readable_checks(envelope)
    return None


def _readable_checks(envelope: object) -> list[PreflightCheck]:
    """Every wire check in ``envelope`` this reader can parse; the rest are dropped."""
    wire = envelope.get("checks") if isinstance(envelope, dict) else None
    parsed = (_readable_check(raw) for raw in _sequence(wire))
    return [check for check in parsed if check is not None]


def _readable_check(raw: object) -> PreflightCheck | None:
    try:
        return PreflightCheck.model_validate(raw)
    except Exception:  # noqa: BLE001 — workflow-frame reader that must never raise; a handler-authored check that does not parse is dropped from the row, not the verdict
        return None


def _sequence(value: object) -> list[Any]:
    return list(value) if isinstance(value, (list, tuple)) else []


def _gate_attempt(exc: BaseException | None) -> int:
    """The attempt the failure chain says ran last; ``0`` when none did.

    The gate stamps its attempt on every error it raises (``details[1]``) and on
    every heartbeat, so a killed frame reports it through Temporal's
    ``last_heartbeat_details``. An attempt no worker ever started leaves neither.
    Runs inside the workflow's ``except``, so it reads every field tolerantly.
    """
    for link in _iter_chain(exc):
        details = _sequence(getattr(link, "details", None))
        if len(details) > 1 and isinstance(details[1], dict):
            attempt = details[1].get("attempt")
            if isinstance(attempt, int):
                return attempt
        beats = _sequence(getattr(link, "last_heartbeat_details", None))
        if beats and isinstance(beats[0], int):
            return beats[0]
    return 0


def _frame_died(exc: BaseException | None) -> bool:
    return any(
        getattr(link, "type", None)
        in (TimeoutType.START_TO_CLOSE, TimeoutType.HEARTBEAT)
        for link in _iter_chain(exc)
    )


def classify_gate_failure(exc: BaseException) -> GateFailure:
    """Workflow-side classification of a gate activity that did not return a verdict.

    ``SOURCE_UNVERIFIABLE`` when an attempt left typed evidence in the chain.
    ``FRAME_LOST`` when Temporal ended a running attempt and nothing survived:
    ``START_TO_CLOSE`` and ``HEARTBEAT`` fire against a frame that was running,
    which is either a probe that held the loop past the gate's own cancel or a
    worker that died under it, and the chain cannot tell the two apart.
    ``GATE_BROKEN`` otherwise: no worker ran the attempt, or the gate's own
    plumbing raised. Never raises.
    """
    attempt = _gate_attempt(exc)
    evidence = _gate_failure_evidence(exc)
    if evidence is not None:
        return GateFailure(
            PreflightClassification.SOURCE_UNVERIFIABLE,
            evidence[0],
            evidence[1],
            attempt,
        )
    if _frame_died(exc):
        return GateFailure(PreflightClassification.FRAME_LOST, None, [], attempt)
    return GateFailure(
        PreflightClassification.GATE_BROKEN, _plumbing_evidence(exc), [], attempt
    )


def _plumbing_evidence(exc: BaseException | None) -> FailureDetails | None:
    """``details[0]`` of a gate-plumbing failure in the chain, when readable.

    :func:`_plumbing_error` leaves ``FailureDetails`` there precisely so a
    consumer has something to attribute; the workflow's ``gate_broken`` row is
    that consumer, and without this it was the one row with no sentence for
    the one case — the gate itself broke — a reader most needs it. The gate's
    own markers are skipped: those carry a verdict's evidence and belong to
    :func:`_gate_failure_evidence`. Never raises, and never influences the
    classification — a plumbing failure is ``gate_broken`` with or without a
    readable envelope.
    """
    for link in _iter_chain(exc):
        if getattr(link, "type", None) in (
            PREFLIGHT_FAILED_ERROR_TYPE,
            PREFLIGHT_NO_VERDICT_ERROR_TYPE,
        ):
            continue
        details = _sequence(getattr(link, "details", None))
        if not details:
            continue
        try:
            return FailureDetails.model_validate(details[0])
        except Exception:  # noqa: S112, BLE001 — an unreadable envelope on one link is not a reason to stop reading the chain; the row simply has no sentence; best-effort read of another link's envelope on a path that must never raise
            continue
    return None


def frame_death_details(
    exc: BaseException, app_name: str, budget_seconds: int
) -> FailureDetails:
    """The failure a lost gate frame is attributed to when it left no evidence.

    The gate's cancel fires at the budget and the block follows inside the
    headroom, so a frame Temporal had to end was held past both by something the
    gate could not interrupt, or its worker was gone. Attributed to the app owner
    because a probe parked on the loop is the common case and the one the owner
    can fix; the row's ``frame_lost`` classification keeps the worker-loss case
    separable in the dashboards.
    """
    return AppTimeoutError(
        message=(
            "Preflight gate attempt ended without a verdict at Temporal's deadline "
            f"({underlying_error_type(exc)}) after the {budget_seconds}s budget; "
            "the gate could not tell a stalled probe from a lost worker"
        ),
        app_name=app_name,
        operation="preflight_check",
        timeout_seconds=float(budget_seconds),
        retryable=False,
    ).to_failure_details()


def build_workflow_block(
    details: FailureDetails, checks: list[PreflightCheck], app_name: str, attempt: int
) -> ApplicationError:
    """The ``PreflightFailed`` block the workflow raises for a dead gate frame.

    Built by the same builder as the activity's block, from the evidence the
    chain kept, so the consumer reads one payload whichever frame decided.
    """
    verdict = PreflightOutput(
        status=PreflightStatus.NOT_READY, error=details, checks=checks
    )
    return _build_block_error(verdict, app_name, attempt)


def underlying_error_type(exc: BaseException) -> str:
    """The class name of the underlying fault, seen through Temporal's
    ActivityError/ApplicationError wrapping.

    Temporal's default failure converter records a raised error as an
    ``ApplicationError`` whose ``type`` is the original class name, then wraps
    it in an ``ActivityError``. On the workflow side ``type(exc).__name__`` is
    therefore the wrapper ("ActivityError"), not the fault. The first *string*
    ``type`` in the cause chain is the real reason — the same chain
    :func:`is_preflight_block` walks.

    A deadline overrun needs its own answer, because Temporal reports it with a
    ``TimeoutError`` whose ``type`` is a ``TimeoutType`` *enum*, not a string. A
    string ``type`` still wins outright when one exists anywhere in the chain: a
    ``schedule_to_close`` expiry hangs the last attempt's ``ApplicationError``
    off the ``TimeoutError``, and that attempt's real fault (e.g.
    ``DaprSidecarUnreachableError``) is a better reason than the deadline that
    finally ended it. Only when the chain carries no string ``type`` at all does
    the timeout answer: ``Timeout:<TIMEOUT_TYPE>`` (e.g.
    ``Timeout:START_TO_CLOSE``). Naming *which* deadline fired is the point —
    ``START_TO_CLOSE`` says one attempt outran its own budget, and per CONNECT-841
    that is what a Dapr cold-start wait wider than the gate's ``start_to_close``
    looks like from the workflow; ``SCHEDULE_TO_CLOSE`` says the retry window
    closed. Reporting the wrapper name ("ActivityError") for either — as this did
    before — is the same uninformative label this function exists to remove.

    Falls back to the innermost cause's class name only when the chain offers
    neither (e.g. a bare ``ApplicationError`` with no ``type`` set, a plain
    ``RuntimeError``, or a ``CancelledError`` under the ``ActivityError``
    wrapper). Every return is a ``str``: ``reason`` is a field every
    consumer reads as a string, so an enum object must never reach it.

    Used for the fail-open ``no_verdict`` outcome row's ``reason`` so a
    persistent platform fault reaches the dashboard as its real cause (e.g.
    ``DaprSidecarUnreachableError``) instead of an uninformative wrapper name.
    """
    timeout_reason: str | None = None
    innermost: BaseException = exc
    for link in _iter_chain(exc):
        found = getattr(link, "type", None)
        if isinstance(found, str) and found:
            return found
        if timeout_reason is None and isinstance(found, TimeoutType):
            timeout_reason = f"Timeout:{found.name}"
        innermost = link
    return timeout_reason or type(innermost).__name__


def input_type_supports_gate(input_type: type) -> bool:
    """Whether an entrypoint's input type is gate-eligible.

    Lifts the runtime ``isinstance(input, CredentialResolvable)`` guard (see
    ``_run_preflight_gate``) to the *type* level so the worker can warn once at
    boot instead of skipping silently on every run. Checks that the three
    protocol members are declared as top-level Pydantic ``model_fields`` —
    declaring them (rather than carrying them as Pydantic extras) is the
    portable way to satisfy the guard across supported Python versions.

    Multi-credential apps qualify through this same triple: ``preflight_credential_refs``
    is an additive opt-in resolved separately by the gate, not a replacement — an
    input declaring only the named refs and none of the triple is (correctly)
    gate-ineligible.
    """
    fields = getattr(input_type, "model_fields", None)
    if not fields:
        return False
    return all(name in fields for name in CredentialResolvable.__annotations__)


def _prebuilt_credential_ref(input_data: object) -> CredentialRef | None:
    """The pre-built ref the extraction tasks will use, found the same way they find it.

    Uses :func:`~application_sdk.credentials.routing.find_prebuilt_credential_ref`,
    so an app's ``<app>_credential`` field reaches the gate too — before, the gate
    read only ``credential_ref`` and could check a different credential from the
    one the tasks then used. Never raises: when several refs make the choice
    ambiguous, the gate keeps only the generic ``credential_ref``.
    """
    try:
        return find_prebuilt_credential_ref(input_data)
    except CredentialRoutingError:
        logger.warning(
            "Extraction input carries several credential refs; the gate checks "
            "only credential_ref",
            exc_info=True,
        )
        generic = getattr(input_data, "credential_ref", None)
        return generic if isinstance(generic, CredentialRef) else None


if TYPE_CHECKING:
    from application_sdk.app.base import App
    from application_sdk.execution._temporal.preflight_transport import (
        PreflightTransport,
    )
    from application_sdk.execution.errors import ApplicationError
    from application_sdk.infrastructure.secrets import SecretStore
    from application_sdk.storage.preflight import ObjectStoreCheckResult


class WarmupOutcome(SerializableEnum):
    """What the gate's warmup phase came to; the ``warmup_outcome`` wire values.

    Stamped only on the rows of a run whose first warmup probe was not
    ``READY`` (a run that was ready straight away writes the row it always
    did). ``WARMING`` is the ``preflight``-tier row's value: that row is written
    while the warmup is still in flight, so a run that ends there — cancelled,
    or its worker lost mid-wait — reads as still warming rather than as a
    missing verdict. The other values are what ended the wait: ``READY``,
    ``UNAVAILABLE`` (the source said so), ``FAILED`` (a typed AUTH / PERMISSION
    / NOT_FOUND raise), ``EXHAUSTED`` for the ceiling, and ``BROKEN`` for a
    warmup activity that itself failed (the gate's plumbing, which fails open).
    Values are shipped wire strings and must not be reworded: dashboards filter
    on them.
    """

    WARMING = "warming"
    READY = "ready"
    UNAVAILABLE = "unavailable"
    FAILED = "failed"
    EXHAUSTED = "exhausted"
    BROKEN = "broken"


class WarmupTransition(BaseModel):
    """One warmup state the workflow observed, and when, from gate start."""

    state: WarmupState
    at_ms: float


#: The most transitions a row records. A source that flaps between two states
#: for a whole ceiling would otherwise grow the row with every poll.
WARMUP_TRANSITIONS_MAX = 32


class WarmupWait(BaseModel):
    """What the workflow saw of the warmup wait, for the rows that report it.

    Built in the workflow off ``workflow.now()``, so every value is replay-safe,
    and handed to the ``warmup``-tier check dispatch on
    :attr:`PreflightGateInput.warmup` because that activity, not the workflow,
    writes the row its verdict produces.
    """

    outcome: WarmupOutcome
    duration_ms: float | None = None
    """Gate start to the state that ended the wait. ``None`` while warming."""

    transitions: list[WarmupTransition] = Field(default_factory=list)
    """Each state change the probes observed, first one included, oldest first,
    capped at :data:`WARMUP_TRANSITIONS_MAX`."""


class WarmupPoll(BaseModel):
    """What one ``{app}:preflight_warmup`` activity hands the workflow.

    ``error`` is the typed reason behind a probe that raised. One whose category
    is in :data:`WARMUP_TERMINAL_CATEGORIES` ends the wait (:attr:`is_terminal`);
    any other rides along on a ``WARMING`` observation, so a ceiling that
    arrives later can name the last thing the probe said.
    """

    observation: WarmupObservation
    error: FailureDetails | None = None

    @property
    def is_terminal(self) -> bool:
        """Whether the probe raised something no amount of waiting fixes."""
        return (
            self.error is not None and self.error.category in WARMUP_TERMINAL_CATEGORIES
        )


class PreflightGateInput(BaseModel):
    """Secret-free routing envelope threaded from the extraction input into the
    gate activity.

    Built deterministically inside the generated workflow ``_run`` from the
    extraction ``input_data`` (which satisfies
    :class:`~application_sdk.credentials.ref.CredentialResolvable`). Carries only
    references — resolution happens inside the gate activity, never in the
    deterministic workflow. Lives beside the gate (not in ``handler/contracts``)
    because handlers never see it — it is the workflow-to-activity envelope.
    """

    extraction_method: str = ""
    """Credential routing mode (e.g. ``agent`` / ``direct``)."""

    credential_guid: str = ""
    """Platform credential GUID for direct (vault) resolution."""

    agent_json: AgentCredentialSpec | None = None
    """Agent-shape credential spec for inline (secret-manager) resolution."""

    credential_ref: CredentialRef | None = None
    """Pre-built reference, when the extraction input already carries one."""

    entrypoint: str = ""
    """Bare entry-point name of the gated workflow (for per-entrypoint checks)."""

    tiers: frozenset[CheckTier] | None = None
    """The check tiers this dispatch runs. Set by the workflow, never read off
    the extraction input.

    ``None`` runs every tier in one handler call, exactly as before tiers:
    what the workflow sends when the warmup probe that precedes it reported
    ``READY``. ``{PREFLIGHT}`` when it did not; ``{WARMUP}`` once the wait
    reports ``READY``. The check activity never probes the warmup itself: that
    is ``{app}:preflight_warmup``, its own activity with its own timeout."""

    warmup: WarmupWait | None = None
    """What the workflow saw of the warmup, for the row this dispatch writes:
    ``WARMING`` / ``UNAVAILABLE`` on a ``{PREFLIGHT}`` dispatch, the wait's
    outcome on the ``{WARMUP}`` one, ``BROKEN`` on a ``None`` dispatch whose
    probe itself failed, and ``None`` when the probe reported ``READY``. Set by
    the workflow; never read by the handler."""

    workflow_slug: str = ""
    """AE's slug for the workflow being gated, copied from
    :attr:`~application_sdk.contracts.base.Input.workflow_slug`.

    Carried as its own field rather than read back out of
    :attr:`extraction_snapshot`, so the one reader that needs it does not depend
    on how the snapshot happens to be shaped. Empty when AE did not dispatch this
    run, which is what makes the verdict unattributable."""

    credential_ref_fields: dict[str, str] = Field(default_factory=dict)
    """Named credential refs to resolve on the gate path, ``{ref_name: guid_field}``
    — copied secret-free from the input's
    ``ExtractionInput.preflight_credential_refs`` (which documents the shape and
    when it applies). Resolved from :attr:`extraction_snapshot` in the activity."""

    extraction_snapshot: dict[str, Any] = Field(default_factory=dict)
    """Raw ``model_dump(mode='json')`` of the extraction input.

    Stored here (secret-free routing fields only carry refs, not creds) so the
    gate activity can build ``PreflightInput.metadata`` inside the activity frame
    rather than in the deterministic workflow — preventing app-authored field reads
    (e.g. filter config) from running in a non-deterministic context on replay.
    """

    @classmethod
    def from_extraction_input(
        cls, input_data: object, entrypoint: str
    ) -> PreflightGateInput:
        """Build the gate input from a workflow extraction input — never raises.

        Collects only secret-free credential routing fields plus the raw
        ``model_dump`` snapshot so the gate activity can derive form config in the
        activity frame. If a field does not fit (an oddly-shaped custom input),
        degrades to a minimal input — the gate must fail open *before* dispatch.

        When the input names no credential at all (no ``credential_guid``,
        ``credential_ref``, ``agent_json`` or declared named refs) and is not in
        agent mode, the GUID is taken from the connection's
        ``defaultCredentialGuid``. An explicit credential always wins, and an
        agent run is never sent to the vault on the connection's GUID. Only the
        gate envelope changes; the input the entrypoint body sees does not.
        """
        snapshot: dict[str, Any] = {}
        if hasattr(input_data, "model_dump"):
            try:
                snapshot = input_data.model_dump(mode="json")
            except Exception:  # never raise — the gate must fail open before dispatch
                # WARNING, not DEBUG: the gate then runs without the form config
                # the app's checks read, which changes what it can verify.
                logger.warning(
                    "Could not snapshot extraction input; gate proceeds without form config",
                    exc_info=True,
                )
        input_type = type(input_data)
        credential_ref_fields = dict(
            getattr(input_type, "preflight_credential_refs", {}) or {}
        )
        if not credential_ref_fields and "preflight_credential_refs" in getattr(
            input_type, "model_fields", {}
        ):
            # Declared as a pydantic field, not a ClassVar: the class-level read
            # above returns {}, so a real multi-credential app would silently fall
            # back to single-credential resolution and block healthy runs.
            logger.warning(
                "preflight_credential_refs is declared as a model field, not a "
                "ClassVar; the gate cannot read it and falls back to "
                "single-credential resolution — declare it as ClassVar[dict[str, str]]",
                input_type=input_type.__name__,
            )
        extraction_method = getattr(input_data, "extraction_method", "") or ""
        credential_guid = getattr(input_data, "credential_guid", "") or ""
        # Normalised, not passed through: a custom input may still carry the
        # raw wire value (a JSON string, or the marketplace-package
        # placeholder that fails typed validation). Before this, such a value
        # failed the construction below and cost the gate its
        # extraction_method and credential_guid too — degrading credential
        # resolution silently instead of just having no agent reference.
        agent_json = normalize_agent_json(getattr(input_data, "agent_json", None))
        credential_ref = _prebuilt_credential_ref(input_data)
        if not credential_guid:
            # The rule is shared with SqlApp.resolve_credential_ref, so the gate
            # checks the credential the tasks will use.
            credential_guid = _connection_credential_fallback_guid(input_data, snapshot)
        base_kw: dict[str, Any] = dict(
            extraction_method=extraction_method,
            credential_guid=credential_guid,
            agent_json=agent_json,
            credential_ref=credential_ref,
            entrypoint=entrypoint,
            workflow_slug=getattr(input_data, "workflow_slug", "") or "",
            credential_ref_fields=credential_ref_fields,
            extraction_snapshot=snapshot,
        )
        try:
            return cls(**base_kw)
        except ValidationError as exc:
            # Drop only the fields that actually failed, so one oddly-shaped
            # field cannot cost the gate its routing triple (extraction_method /
            # credential_guid / entrypoint) — without those the gate resolves the
            # wrong credential, or none, and reports a fail-open verdict nobody
            # can trace back to this line.
            rejected = {str(error["loc"][0]) for error in exc.errors() if error["loc"]}
            logger.warning(
                "Extraction input did not fit PreflightGateInput; dropping the "
                "rejected field(s) %s and keeping the rest",
                sorted(rejected),
                exc_info=True,
            )
            kept = {k: v for k, v in base_kw.items() if k not in rejected}
            try:
                return cls(**kept)
            except ValidationError:
                logger.warning(
                    "Extraction input still did not fit PreflightGateInput; using "
                    "a minimal gate input so the gate still runs",
                    exc_info=True,
                )
                return cls(entrypoint=entrypoint)


def preflight_gate_activity_name(app_name: str) -> str:
    """Activity name for the gate: ``{app}:preflight``.

    App-namespaced like the app's own ``{app}:<task>`` activities. The workflow's
    ``_run`` and the worker registration must derive the name from the same
    ``app_name``.
    """
    return get_activity_name(app_name, "preflight")


def preflight_warmup_activity_name(app_name: str) -> str:
    """Activity name for the gate's warmup poll: ``{app}:preflight_warmup``.

    Registered for every app, because which apps have a warmup is decided by
    the handler at run time, not declared; and reserved against its ``@task``
    names by the same worker guard as ``{app}:preflight``. Dispatched only when
    a run's first probe was not ``READY``.
    """
    return get_activity_name(app_name, "preflight_warmup")


# The handler's check budget, in seconds. Per-app via ``App.preflight_gate_timeout_seconds``
# and clamped by ``gate_budget_seconds`` — a slow source is an app-specific
# fact, so a fleet-wide bump is the wrong lever (it costs every app's
# time-to-first-activity). The ceiling keeps an app from stalling extraction start
# indefinitely; the floor keeps a typo from leaving no time to run any check.
# 150s, not 25s. The budget is a deadline, not a reservation: a handler that
# returns in 3s holds the slot for 3s whatever the budget says. Measured p95 across
# the fleet is under 14s for every app but one federated source (~124s), so raising
# it changes nothing on a healthy run. What it changes is the *pathological* run —
# it now has time to reach a real verdict instead of being cut at 25s, which is how
# a censored measurement became a fail-open. 150 covers the slowest observed p95
# with headroom while leaving the 300s ceiling meaningful for an app that needs
# more. Expected to come down once a few weeks of gate_duration_ms exist.
GATE_TIMEOUT_DEFAULT_SECONDS = 150
GATE_TIMEOUT_MIN_SECONDS = 5
# 300s ceiling: headroom above the slowest observed source, so an owner who needs
# more than the default can still declare it without an SDK change.
GATE_TIMEOUT_MAX_SECONDS = 300

# Retry attempts for the gate activity, per-app via ``App.preflight_gate_max_attempts``.
# A source fault is a verdict on the attempt it happens, so a retry never re-asks
# the handler. It retries the gate's own retryable plumbing (a store probe, a
# credential lookup) and sizes ``schedule_to_close``, which is why a large budget
# usually pairs with one attempt.
GATE_ATTEMPTS_DEFAULT = 2
GATE_ATTEMPTS_MIN = 1
GATE_ATTEMPTS_MAX = 3

# What a warmup poll activity adds to the app's probe timeout: credential
# resolution and slack, sharing one deadline (see
# build_preflight_warmup_activity). Not a budget anyone sizes to.
WARMUP_POLL_OVERHEAD_SECONDS = 5
WARMUP_ATTEMPTS = 2

# Slack between the budget the handler gets and Temporal's start_to_close, so the
# gate's own ``asyncio.wait_for`` always fires first. If Temporal won the race the
# activity would be killed before its ``except`` ran, losing both the classification
# and the mode decision — that is the CNCT-99 defect.
GATE_ACTIVITY_HEADROOM_SECONDS = 5

#: Cap on the heartbeat timeout, matching the SDK-wide default ratio
#: (``app/task.py``: 10s interval, 60s timeout). The effective values are
#: derived per attempt by :func:`gate_heartbeat_timings` so they fit inside
#: whatever ``start_to_close`` the app's budget produced — a fixed 60s against
#: a floor-budget 10s window would be server-capped to ``start_to_close`` and
#: could never fire first.
GATE_HEARTBEAT_TIMEOUT_SECONDS = 60

#: Skew allowance for the liveness deadline check: ``started_time`` is stamped
#: by the Temporal server, ``now`` by the worker, and the two clocks are not
#: guaranteed to agree to the second. Kept tighter than
#: ``GATE_ACTIVITY_HEADROOM_SECONDS`` on purpose: a healthy verdict emits
#: *before* the deadline (the headroom already reserves 5s for that), so the
#: grace only needs to absorb clock skew — and the incident that motivated the
#: guard emitted 3.2s past its deadline, which a 5s grace would have waved
#: through. 2s suppresses that geometry while tolerating realistic NTP drift.
GATE_LIVENESS_CLOCK_GRACE_SECONDS = 2

# The pre-3.35 raise idiom (a typed leaf raised from ``preflight_check`` in
# these categories) and its removal version: the gate's policy, defined in
# application_sdk/preflight/policy.py and re-exported here under the names
# callers import. Every member is in GATE_NEVER_BLOCKING_CATEGORIES, so after
# the removal version the raise still never blocks a hard gate.
DEPRECATED_FAIL_OPEN_CATEGORIES: frozenset[FailureCategory] = (
    _policy.DEPRECATED_FAIL_OPEN
)
DEPRECATED_FAIL_OPEN_REMOVED_IN = _policy.DEPRECATED_FAIL_OPEN_REMOVED_IN

# The set as 3.35 shipped it, for the deprecated aliases that promise to split
# errors exactly where 3.35 did (``_GATE_BROKEN_CATEGORIES``,
# :func:`_is_gate_broken`). Not policy: the gate itself reads only
# DEPRECATED_FAIL_OPEN_CATEGORIES.
_V3_35_FAIL_OPEN_CATEGORIES: frozenset[FailureCategory] = (
    DEPRECATED_FAIL_OPEN_CATEGORIES | {FailureCategory.RATE_LIMITED}
)

# What a hard gate blocks on: GATE_BLOCKING_CATEGORIES, defined beside
# _primary_failure (handler/_preflight_outcome.py) and re-exported above. Of
# those, GATE_RETRIED_CATEGORIES (an unreachable source, a rate limit) block only on the
# gate's final attempt; see _defers_to_retry.

# What a hard gate never blocks on, whoever reports it: the gate's policy
# (application_sdk/preflight/policy.py). SOURCE_UNAVAILABLE left this set in
# FND-3774: a source that is cold rather than unreachable says so through
# Handler.warmup, whose UNAVAILABLE and ceiling outcomes the warmup posture
# (App.preflight_warmup_mode) decides, so they never reach gate_blocks.
GATE_NEVER_BLOCKING_CATEGORIES: frozenset[FailureCategory] = _policy.NEVER_BLOCKING


def gate_decision(
    kind: _policy.VerdictKind,
    *,
    mode: PreflightGateMode,
    category: FailureCategory | None = None,
    warmup_mode: PreflightGateMode = PreflightGateMode.SOFT,
) -> _policy.GateAction:
    """The :func:`~application_sdk.preflight.policy.gate_action` a gate row records.

    Asked as the final attempt. A row is emitted only once the gate has stopped
    deferring: the activity raises ``PreflightNoVerdict``, with no row, on an
    attempt that defers, and the workflow frame decides after every attempt has
    run. So the answer here is the one the row's run was actually given, and
    the caller enforces this same object rather than asking twice. Stamped on
    the row as ``gate_decision`` and ``gate_decision_reason`` by
    :func:`gate_outcome_row`.
    """
    return _policy.gate_action(
        _policy.GateVerdict(kind, category),
        _policy.Posture(gate_mode=mode, warmup_mode=warmup_mode),
        _policy.Attempt(final=True),
    )


def gate_blocks(mode: PreflightGateMode, category: FailureCategory) -> bool:
    """Whether a gate in ``mode`` blocks the run on a failure in ``category``.

    The block decision for a verdict or an unverifiable source: both the posture
    and the attributed failure's category must say so. Soft never blocks; hard
    blocks only on :data:`GATE_BLOCKING_CATEGORIES`, and anything else is
    reported as ``would_block`` and the run proceeds. The final attempt's
    answer from :func:`~application_sdk.preflight.policy.gate_action`; a caller
    that also emits the row uses :func:`gate_decision`, so the row records the
    decision it enforced.
    """
    return (
        gate_decision(
            _policy.VerdictKind.NOT_READY, mode=mode, category=category
        ).action
        is _policy.GateActionKind.BLOCK
    )


# Floor on what's left after credential resolution. Below this there is no point
# calling the handler: resolution has eaten the budget, which is a plumbing
# problem, not evidence about the source. Without this floor a slow vault would
# hand the handler a sliver of budget, the handler would time out, and the
# resulting block would blame the source for the secret store being slow.
GATE_MIN_HANDLER_SECONDS = 1.0


def _min_handler_seconds(budget_seconds: float) -> float:
    """The floor, capped at half the budget.

    The floor exists to reject a *sliver* of remaining budget. It must never
    exceed half of what was granted, or it would reject budgets it was meant to
    accept and turn every run into a fail-open.
    """
    return min(GATE_MIN_HANDLER_SECONDS, budget_seconds / 2)


def _deadline_reached(elapsed: float, deadline: float) -> bool:
    """Whether ``elapsed`` reached ``deadline`` as the event loop sees it.

    asyncio fires a timer up to one clock resolution early, so a ``wait_for``
    that expired on the loop's clock can read a hair short on a fresh
    ``time.monotonic()`` reading. On Windows that resolution is about 15 ms,
    enough to misreport a budget the loop did spend as a socket timeout.
    """
    return elapsed >= deadline - time.get_clock_info("monotonic").resolution


def _resolution_exhausted_budget(budget_seconds: float) -> DependencyUnavailableError:
    """The plumbing fault for a credential resolution that left no time to probe.

    The secret store being slow says nothing about the source, so this fails
    open rather than calling the handler with no time and blaming it for the
    timeout.
    """
    return DependencyUnavailableError(
        message=(
            "Credential resolution consumed the entire preflight budget "
            f"({budget_seconds:.0f}s); no time left to verify the source"
        ),
        service="secret_store",
    )


class PreflightClassification(SerializableEnum):
    """Why a gate row reads the way it does; the ``gate_classification`` wire values.

    Only ``SOURCE_UNVERIFIABLE`` and ``FRAME_LOST`` are subject to the gate mode.
    ``GATE_BROKEN`` always fails open, ``DEPRECATED_FAIL_OPEN`` fails open until
    :data:`DEPRECATED_FAIL_OPEN_REMOVED_IN` and counts the apps still on the
    raise idiom, ``VERDICT`` is a real answer from the handler, and ``NOT_RUN``
    is a gate that never dispatched. Stamped explicitly on every row so a
    consumer keys on a value, never on a missing field.
    """

    VERDICT = "verdict"
    SOURCE_UNVERIFIABLE = "source_unverifiable"
    FRAME_LOST = "frame_lost"
    GATE_BROKEN = "gate_broken"
    DEPRECATED_FAIL_OPEN = "deprecated_fail_open"
    NOT_RUN = "not_run"


# Error type for a retryable no-verdict on a non-final attempt. Deliberately not
# PREFLIGHT_FAILED_ERROR_TYPE: the workflow must not treat it as the deliberate
# block and abort before the retry has had its turn.
PREFLIGHT_NO_VERDICT_ERROR_TYPE = "PreflightNoVerdict"


GATE_OUTCOME_ROW_KEYS: tuple[str, ...] = (
    "app_name",
    "entrypoint",
    "outcome",
    "reason",
    "checks",
    CHECK_MATRIX_KEY,
    GATE_MODE_KEY,
    GATE_CLASSIFICATION_KEY,
    GATE_DURATION_KEY,
    GATE_TIMEOUT_KEY,
    GATE_ATTEMPTS_KEY,
)
"""Every key a ``Preflight gate outcome`` row carries, whichever frame emits it."""

GATE_DECISION_ROW_KEYS: tuple[str, ...] = (GATE_DECISION_KEY, GATE_DECISION_REASON_KEY)
"""The keys every row the gate decided on carries: all but ``skipped``, which
ran no gate and so decided nothing."""


def gate_outcome_row(
    *,
    app_name: str,
    entrypoint: str,
    outcome: _outcome.PreflightRowOutcome,
    reason: str,
    checks: list[PreflightCheck],
    mode: PreflightGateMode,
    classification: PreflightClassification,
    duration_ms: float,
    budget_seconds: int,
    attempt: int,
    decision: _policy.GateAction | None,
    audience: str | None = None,
    primary: FailureDetails | None = None,
    tier: CheckTier | None = None,
    warmup: WarmupWait | None = None,
) -> dict[str, Any]:
    """The one ``Preflight gate outcome`` row shape, for the activity and the workflow.

    Both frames emit through this builder so a consumer parsing ``gate_mode`` or
    ``gate_duration_ms`` never finds a row missing the key it filters on.
    ``check_matrix`` is present on every row, ``[]`` where no check ran.
    ``gate_tier`` and ``warmup_outcome`` are conditional, like
    ``failure.audience``: only the rows of a run that waited on a warmup carry
    them. ``warmup_duration_ms`` and ``warmup_transitions`` follow once the wait
    has ended — a ``warming`` row has neither.

    ``decision`` is the :class:`~application_sdk.preflight.policy.GateAction`
    the caller enforced (:func:`gate_decision`), stamped as ``gate_decision``
    and ``gate_decision_reason`` so a reader can tell a stopped run from one
    that went on past a NOT_READY verdict without knowing the app's posture.
    Required, so no emit site can forget it; ``None`` only for a ``skipped``
    row, where no gate ran.
    """
    row: dict[str, Any] = {
        "app_name": app_name,
        "entrypoint": entrypoint,
        "outcome": outcome.value,
        "reason": reason,
        "checks": len(checks),
        CHECK_MATRIX_KEY: _outcome._check_matrix_json(checks),
        GATE_MODE_KEY: mode.value,
        GATE_CLASSIFICATION_KEY: classification.value,
        GATE_DURATION_KEY: duration_ms,
        GATE_TIMEOUT_KEY: int(budget_seconds),
        GATE_ATTEMPTS_KEY: attempt,
    }
    if decision is not None:
        row[GATE_DECISION_KEY] = decision.decision.value
        row[GATE_DECISION_REASON_KEY] = decision.reason.value
    if audience is not None:
        row[_outcome.FAILURE_AUDIENCE_KEY] = audience
    if tier is not None:
        row[GATE_TIER_KEY] = tier.value
    if warmup is not None:
        row.update(_warmup_fields(warmup))
    row.update(_outcome._failure_fields(checks, primary))
    return row


def _warmup_fields(warmup: WarmupWait) -> dict[str, Any]:
    """*warmup* as row attributes. ``warmup_transitions`` is one JSON string,
    like ``check_matrix``, so it lands as a single ``JSONExtract``-able value."""
    fields: dict[str, Any] = {WARMUP_OUTCOME_KEY: warmup.outcome.value}
    if warmup.duration_ms is not None:
        fields[WARMUP_DURATION_KEY] = warmup.duration_ms
        fields[WARMUP_TRANSITIONS_KEY] = orjson.dumps(
            [
                {"state": t.state.value, "at_ms": t.at_ms}
                for t in warmup.transitions[:WARMUP_TRANSITIONS_MAX]
            ]
        ).decode()
    return fields


def gate_outcome_level(
    outcome: _outcome.PreflightRowOutcome,
    classification: PreflightClassification,
    checks: list[PreflightCheck],
) -> str:
    """The log level an outcome row is emitted at (FND-901).

    The customer-facing log view filters at ERROR, so a run that was blocked, or
    whose source could not be verified in either mode, or whose gate could not
    run, must be the ERROR record itself. A run that proceeded past a failed
    advisory check is the case WARNING exists for. Everything else is INFO.
    """
    if outcome in (
        _outcome.PreflightRowOutcome.BLOCKED,
        _outcome.PreflightRowOutcome.NO_VERDICT,
    ):
        return "error"
    if classification in (
        PreflightClassification.SOURCE_UNVERIFIABLE,
        PreflightClassification.FRAME_LOST,
    ):
        return "error"
    if outcome is _outcome.PreflightRowOutcome.PROCEEDED and any(
        not c.passed for c in checks
    ):
        return "warning"
    return "info"


def log_gate_posture(
    app_name: str,
    *,
    mode: PreflightGateMode | None = None,
    budget_seconds: int,
    enforce: bool | None = None,
) -> None:
    """Emit the queryable boot-time posture row for one gate-registered app.

    ``enforce`` is the deprecated spelling of ``mode``; see
    :func:`_mode_from_deprecated_enforce`. ``mode`` is keyword-required in
    practice — it only carries a default so a caller still on ``enforce`` can
    omit it.

    Emitted for **every** gate app, soft included — the point is a complete
    denominator. Ranking hard-mode apps that never produce a verdict needs the set
    of apps declaring hard mode, and soft rows are what make adoption and posture
    drift measurable rather than a code-search artifact.

    Separate from the human-facing hard-mode boot warning by design: this body is a
    pinned contract string that must never be reworded, that one is prose an
    operator reads.
    """
    resolved = _mode_from_deprecated_enforce(
        callable_name="log_gate_posture", mode=mode, enforce=enforce, default=None
    )
    logger.info(
        PREFLIGHT_POSTURE_EVENT,
        app_name=app_name,
        **{
            GATE_MODE_KEY: resolved.value,
            GATE_TIMEOUT_KEY: budget_seconds,
        },
    )


def gate_budget_seconds(raw: object) -> tuple[int, str]:
    """Clamp a declared ``App.preflight_gate_timeout_seconds``. Never raises.

    Returns ``(budget, complaint)``. The worker logs the complaint once at boot;
    the workflow, running deterministic code, discards it.
    """
    return _clamp_declared_int(
        raw,
        low=GATE_TIMEOUT_MIN_SECONDS,
        high=GATE_TIMEOUT_MAX_SECONDS,
        default=GATE_TIMEOUT_DEFAULT_SECONDS,
        unit="s",
    )


def gate_attempts(raw: object) -> tuple[int, str]:
    """Clamp a declared ``App.preflight_gate_max_attempts``. Never raises."""
    return _clamp_declared_int(
        raw,
        low=GATE_ATTEMPTS_MIN,
        high=GATE_ATTEMPTS_MAX,
        default=GATE_ATTEMPTS_DEFAULT,
        unit="",
    )


def coerce_gate_mode(declared: object) -> PreflightGateMode:
    """The posture a declared ``App.preflight_gate_mode`` value resolves to.

    Only the enum member or the literal ``"hard"``, case and whitespace aside,
    enforces. Anything else resolves to soft: blocking is a deliberate opt-in and
    a typo must never abort a run. The rule lives in
    :func:`application_sdk.preflight.policy.coerce_gate_mode`, which the App
    class also uses to build its :class:`~application_sdk.preflight.policy.Posture`.
    """
    return _policy.coerce_gate_mode(declared)


def resolve_gate_mode(app_cls: type[App] | None) -> PreflightGateMode:
    """One app's gate posture, from its class alone.

    Read from ``App.preflight_posture``, which the class builds from the
    deprecated ``preflight_gate_mode`` when an app still declares that. There
    is no deploy-time override: the worker bakes this into the activity and the
    workflow reads the same class, so the two frames cannot disagree.
    """
    if app_cls is None:
        return PreflightGateMode.SOFT
    return app_cls.preflight_posture.gate_mode


def gate_retry_policy(attempts: int | str | None) -> RetryPolicy:
    """The gate's retry policy for one app, from its declared attempts."""
    resolved, _ = gate_attempts(attempts)
    return RetryPolicy(maximum_attempts=resolved, backoff_coefficient=2)


def gate_heartbeat_timings(start_to_close_seconds: float) -> tuple[float, float]:
    """``(heartbeat_timeout, interval)`` that fit inside ``start_to_close``.

    The timeout is at most half the attempt window, so it always fires
    meaningfully before Temporal's own deadline — at the 5s budget floor
    (``start_to_close`` 10s) that means 5s, not a server-capped 60s that could
    never fire first. The interval stays 1:6 with the timeout (floor 1s), so
    several slow ticks cannot kill a healthy attempt at any legal budget. At
    the default budget this reproduces the SDK-wide 10s/60s pair.
    """
    timeout = min(GATE_HEARTBEAT_TIMEOUT_SECONDS, start_to_close_seconds / 2)
    interval = max(1.0, timeout / 6)
    return timeout, interval


def gate_timeouts(
    budget_seconds: int | str | None, attempts: int | str | None = None
) -> tuple[timedelta, timedelta]:
    """Derive ``(start_to_close, schedule_to_close)`` from the budget and attempts.

    Clamps its own inputs so the workflow can size activity timeouts without
    re-warning on every run (the worker already complained once at boot) and
    still lands on the same numbers the activity was built with.

    Both timeouts must move together with the budget. ``start_to_close`` adds
    headroom so the activity's own timeout wins the race; ``schedule_to_close``
    fits every retry attempt, otherwise the retry policy is cosmetic — the second
    attempt could not start before the schedule cap fired. It also tracks
    ``attempts``: a one-attempt app must not reserve a two-attempt window, or it
    holds its slot for twice as long as its owner asked for.
    """
    budget, _ = gate_budget_seconds(budget_seconds)
    resolved_attempts, _ = gate_attempts(attempts)
    start_to_close = budget + GATE_ACTIVITY_HEADROOM_SECONDS
    # +10s absorbs the retry backoff between attempts.
    schedule_to_close = resolved_attempts * start_to_close + 10
    return timedelta(seconds=start_to_close), timedelta(seconds=schedule_to_close)


_ROUTING_KEYS: frozenset[str] = frozenset(
    {"extraction_method", "credential_guid", "agent_json", "credential_ref"}
)


_EMPTY_CONFIG_VALUES: tuple[Any, ...] = (None, "", (), [], {})


def _config_from_snapshot(
    snapshot: dict[str, Any], drop_keys: Iterable[str] = ()
) -> dict[str, Any]:
    """Extract preflight form config from a raw extraction-input snapshot.

    Called inside the gate activity (activity frame, not workflow) so any
    field reads by the app never run in a deterministic context on replay.
    Produces both the original field name and its hyphenated equivalent so
    handlers that use either naming convention work on the gate path.

    Drops credential-routing fields, any ``drop_keys`` (the named-credential
    guid fields, which are refs not form config), and *genuinely* empty values
    (None, empty string, empty container) — but preserves ``False`` and ``0`` so
    a handler reading a bool/int config field off ``PreflightInput.metadata``
    sees the real value, not a silent default.
    """
    dropped = _ROUTING_KEYS | set(drop_keys)
    config: dict[str, Any] = {}
    for k, v in snapshot.items():
        if k in dropped or v in _EMPTY_CONFIG_VALUES:
            continue
        config[k] = v
        if "_" in k:
            config[k.replace("_", "-")] = v
    return config


def _gate_payload(
    status: PreflightStatus | None, checks: list[PreflightCheck], attempt: int
) -> dict[str, Any]:
    """``details[1]`` of every error the gate raises; see cross-repo-contracts."""
    return {
        "status": status.value if status is not None else None,
        "checks": [c.to_wire() for c in checks],
        "attempt": attempt,
    }


def _gate_error(
    result: PreflightOutput,
    app_name: str,
    attempt: int,
    *,
    error_type: str,
    non_retryable: bool,
    message_prefix: str,
) -> ApplicationError:
    """Build the ``ApplicationError`` the gate raises for a NOT_READY-shaped verdict.

    ``details[0]`` is :func:`_primary_failure`; ``details[1]`` carries every check
    so the red activity pane shows them — a failed activity has no result
    payload. One builder for the block, the retry marker and the workflow's block
    for a dead frame, so the exits cannot drift apart in shape: whatever attempt
    Temporal ends up reporting, the consumer reads the same payload.
    """
    from application_sdk.execution.errors import (  # noqa: PLC0415 — execution/__init__ imports this module
        ApplicationError,
    )

    details = _outcome._primary_failure(result, app_name)
    # The same ladder details[0] falls back to, so for an untyped verdict the
    # raised message, exception.message and the row's failure.message are one
    # string. A typed verdict with several failed checks lists every line here
    # (the Temporal pane reads this) while details[0] carries the primary's —
    # the row's line is then a subset of Body's, never a different sentence.
    # Redacted here: this is built from raw handler strings the envelope
    # validator never sees.
    reason = redact_secrets(_outcome._fallback_message(result))
    return ApplicationError(
        f"{message_prefix}: {reason}",
        details,
        _gate_payload(result.status, result.checks, attempt),
        type=error_type,
        non_retryable=non_retryable,
    )


def _unidentifiable_connection(snapshot: dict[str, Any]) -> PreflightOutput | None:
    """The block verdict for a workflow whose Connection cannot be addressed.

    ``None`` when the snapshot names its connection by a well-formed qualified
    name in any shape :func:`raw_connection_qualified_name` reads, or names no
    connection at all. A name that is present but fails
    :func:`connection_qualified_name_defect` blocks like a missing one: pyatlan
    and atlan-publish-app both refuse it, only after every extraction activity.
    This is input validation, not a readiness opinion on the source, so the gate
    blocks on it in every mode (CONNECT-1738).
    """
    # Untrimmed: the stored row trims, but a padded first or last segment is
    # exactly what the run would carry into pyatlan, so it must reach the rule.
    qualified_name = raw_connection_qualified_name(snapshot)
    if qualified_name is not None:
        defect = connection_qualified_name_defect(qualified_name)
        if defect is None:
            return None
        message = (
            f"The workflow's Connection qualifiedName {qualified_name!r} is not "
            f"well-formed: {defect}. Re-create the workflow from the setup wizard."
        )
    else:
        try:
            ref = ConnectionRef.model_validate(snapshot.get("connection") or {})
        except ValidationError:
            return None
        if not ref.is_unidentifiable:
            return None
        message = (
            "The workflow's Connection has no qualifiedName, so nothing can be "
            "crawled into it. Re-create the workflow from the setup wizard."
        )
    error = InvalidInputError(message=message, field="connection").to_failure_details()
    return PreflightOutput(
        status=PreflightStatus.NOT_READY,
        checks=[
            PreflightCheck(
                name="connection_qualified_name",
                passed=False,
                message=error.message,
                error=error,
            )
        ],
        message=error.message,
        error=error,
    )


ONE_WORKFLOW_CHECK_NAME = "one_workflow_per_connection"


def _duplicate_workflow_error(
    others: OtherPublishedWorkflows, slug: str | None, ae_app_name: str
) -> AppError | None:
    """Why the walk's answer blocks the run, or ``None`` when it may proceed.

    The engine stamps the slug on every run it dispatches, so a run without one
    (local or manual) is no published workflow and any match is another one.
    The walk reads the whole list unless it finds two, so ``slugs`` holds every
    match short of that.
    """
    if others.has_overlap if slug else others.slugs:
        return PreconditionError(
            message=(
                "Another workflow of this app is published on this connection "
                f"({', '.join(others.slugs)}). They share the connection's saved "
                "state and corrupt it when they run together. Keep one and delete "
                "the others."
            ),
            resource="workflow",
        )
    if not others.complete:
        # The walk stops early only on an overlap, so a partial list with none
        # is an answer this gate cannot read as "no others".
        return WorkflowListContractError(
            message=(
                "The workflow list was not read to the end, so the check for "
                "another workflow cannot be trusted"
            ),
            invariant="a no-overlap answer reads the whole list",
        )
    if slug and others.self_seen and not others.self_matched:
        # This run's workflow is published, so a complete walk should match it.
        # One that does not cannot recognise this app's workflows (the engine's
        # record shape changed, or the app name or connection is wrong), and
        # its "no overlap" would let every duplicate through. A workflow with
        # no published version (a test run of a draft) is not on the list, so
        # only a real match blocks it, as for a run without a slug.
        return WorkflowListContractError(
            message=(
                f"The automation engine lists this run's own workflow ({slug}) "
                f"as published but not as a workflow of {ae_app_name} on this "
                "connection, so the check for another one cannot be trusted"
            ),
            invariant="a published workflow's own run matches it on the list",
        )
    return None


def _one_workflow_block(error: AppError) -> PreflightOutput:
    """The block verdict for ``App.one_workflow_per_connection``.

    Carries either the duplicate finding (:class:`PreconditionError`) or the
    failure to look (:class:`DependencyUnavailableError`) as the one failed
    check, the same shape :func:`_unidentifiable_connection` returns.
    """
    details = error.to_failure_details()
    return PreflightOutput(
        status=PreflightStatus.NOT_READY,
        checks=[
            PreflightCheck(
                name=ONE_WORKFLOW_CHECK_NAME,
                passed=False,
                message=details.message,
                error=details,
            )
        ],
        message=details.message,
        error=details,
    )


def _build_block_error(
    result: PreflightOutput, app_name: str, attempt: int
) -> ApplicationError:
    """The deliberate ``PreflightFailed`` block for a NOT_READY verdict."""
    return _gate_error(
        result,
        app_name,
        attempt,
        error_type=PREFLIGHT_FAILED_ERROR_TYPE,
        non_retryable=True,
        message_prefix="Preflight failed",
    )


def _build_no_verdict_error(
    result: PreflightOutput, app_name: str, attempt: int
) -> ApplicationError:
    """The retryable ``PreflightNoVerdict`` marker for a non-final attempt.

    Same payload as the block: a later attempt that Temporal kills leaves this
    attempt's typed evidence in the failure chain instead of a bare message.
    """
    return _gate_error(
        result,
        app_name,
        attempt,
        error_type=PREFLIGHT_NO_VERDICT_ERROR_TYPE,
        non_retryable=False,
        message_prefix="Preflight could not reach a verdict",
    )


def _plumbing_error(
    exc: BaseException, app_name: str, attempt: int
) -> ApplicationError:
    """Wrap a gate-plumbing failure so it leaves the activity with ``FailureDetails``.

    Temporal records a bare exception as a class name and a message, and the
    consumer reading ``details[0]`` then has nothing to attribute. The wire
    ``type`` stays the class name, so :func:`underlying_error_type` and the
    fail-open row's ``reason`` read exactly as before. A failure that is not
    already typed is the gate's own dependency misbehaving, hence
    ``DependencyUnavailableError``; so is a typed one whose evidence cannot be
    serialised, which is why ``details[0]`` is built here and never left empty.
    ``status`` is ``None``: no verdict was reached and the run proceeds.
    """
    from application_sdk.execution._temporal._failure_wire import (  # noqa: PLC0415 — keeps the gate's import list light at worker boot
        _to_application_error,
    )
    from application_sdk.execution.errors import ApplicationError  # noqa: PLC0415

    if not isinstance(exc, AppError):
        exc = DependencyUnavailableError(
            message=f"Preflight plumbing failed: {sanitize_cause_repr(exc)}",
            service="preflight_gate",
            cause=exc,
        )
    if exc.app_name is None:
        exc.app_name = app_name
    converted = _to_application_error(exc)
    primary = (
        converted.details[0]
        if converted.details
        else DependencyUnavailableError(
            message=f"Preflight plumbing failed: {sanitize_cause_repr(exc)}",
            service="preflight_gate",
            app_name=app_name,
        ).to_failure_details()
    )
    return ApplicationError(
        str(converted),
        primary,
        _gate_payload(None, [], attempt),
        type=converted.type,
        non_retryable=converted.non_retryable,
    )


def _activity_info() -> activity.Info | None:
    """``activity.info()``, or ``None`` when it cannot be read.

    The single tolerant read every gate helper routes through: no activity
    context (direct call, unit test) is expected and returns ``None``
    silently; anything unexpected degrades the same way with a DEBUG log —
    a helper that exists to stop telemetry reads from breaking a run must
    never become the thing that breaks one.
    """
    try:
        return activity.info()
    except RuntimeError:
        return None
    # conformance: ignore[E004] telemetry read that must never break a run; the traceback is kept at DEBUG
    except Exception:
        logger.debug("Could not read activity.info()", exc_info=True)
        return None


class _Beats:
    """When this attempt last sent a heartbeat, on the monotonic clock."""

    def __init__(self) -> None:
        self.last_sent = time.monotonic()


def _gate_heartbeat(beats: _Beats) -> None:
    """Beat with the attempt number, so a killed frame still reports which one ran."""
    try:
        activity.heartbeat(_current_attempt())
        beats.last_sent = time.monotonic()
    # conformance: ignore[E002] no activity context — nothing to beat and nothing to report
    except RuntimeError:
        pass


def _effective_budget(budget_seconds: float) -> float:
    """The handler budget, capped by the deadline Temporal actually enforces.

    The worker builds the activity with the app's budget while the workflow sizes
    ``start_to_close`` from the same ``ClassVar`` — two independent reads that can
    skew during a rolling deploy, or when the worker cannot resolve the app class
    and falls back to the default. If the workflow's deadline turns out to be the
    tighter one, Temporal would kill the activity before its own timeout fired and
    the classification would be lost. Reading the real deadline back off
    ``activity.info()`` makes "the gate's own timeout wins" true by construction.
    """
    start_to_close = getattr(_activity_info(), "start_to_close_timeout", None)
    if not isinstance(start_to_close, timedelta):
        return budget_seconds
    ceiling = start_to_close.total_seconds() - GATE_ACTIVITY_HEADROOM_SECONDS
    return min(budget_seconds, ceiling) if ceiling > 0 else budget_seconds


def _attempt_is_live(beats: _Beats | None = None) -> bool:
    """Whether this activity attempt is still the one Temporal is waiting on.

    Guards the outcome row and the store write only, never the hard-mode
    raise. A dead attempt's raise is rejected by Temporal exactly like its
    return, so raising is free; a live attempt misjudged as dead that skipped
    the raise would return ``NOT_READY`` as a successful completion and the
    run would proceed against a source the gate refused. The asymmetry is
    deliberate: a duplicate row is recoverable, a silent proceed is not.

    An abandoned attempt (its ``start_to_close`` window closed, the retry
    already scheduled) that emits a verdict row corrupts the outcome series
    the next attempt also writes to: both rows land under one
    ``workflow_run_id`` with *different* outcomes, so deduping on
    ``(workflow_run_id, gate_attempt)`` — see the emit site's note — is what
    keeps the highest attempt's verdict rather than an arbitrary one
    (CONNECT-1170 gap 1). Three signals. Temporal's cancellation flag is
    checked first but is rarely observable here: the worker delivers a cancel
    as ``CancelledError`` at the coroutine's next ``await``, so the gate
    usually dies before it can read the flag. The attempt's own heartbeats
    need no server round trip: ``heartbeat_timeout`` is measured by the server
    from the last beat it *received*, and a beat cannot arrive before it was
    sent, so an attempt silent for longer than that timeout has been timed out.
    This covers a worker frozen mid-attempt and resumed, whose probe can fail
    in the first second back before the heartbeat loop learns the attempt is
    gone. The deadline check compares a server-stamped ``started_time`` to the
    worker's clock. Both clock comparisons carry
    ``GATE_LIVENESS_CLOCK_GRACE_SECONDS``: the server's view trails the
    worker's by one-way latency plus its timeout sweep, and over-suppressing a
    *live* attempt's row is the worse failure. Tolerant of no activity context
    (direct calls, unit tests) and of missing fields, mirroring
    ``_effective_budget``.
    """
    try:
        cancelled = activity.is_cancelled()
    except RuntimeError:  # no activity context
        cancelled = False
    if cancelled:
        return False
    info = _activity_info()
    heartbeat_timeout = getattr(info, "heartbeat_timeout", None)
    if beats is not None and isinstance(heartbeat_timeout, timedelta):
        silent_for = time.monotonic() - beats.last_sent
        if (
            silent_for
            > heartbeat_timeout.total_seconds() + GATE_LIVENESS_CLOCK_GRACE_SECONDS
        ):
            return False
    started_time = getattr(info, "started_time", None)
    start_to_close = getattr(info, "start_to_close_timeout", None)
    if not isinstance(started_time, datetime) or not isinstance(
        start_to_close, timedelta
    ):
        return True
    if started_time.tzinfo is None:
        started_time = started_time.replace(tzinfo=UTC)
    deadline = (
        started_time
        + start_to_close
        + timedelta(seconds=GATE_LIVENESS_CLOCK_GRACE_SECONDS)
    )
    return datetime.now(UTC) < deadline


def _deprecated_fail_open_leaf(exc: BaseException) -> AppError | None:
    """The raised leaf when it is in the train, else ``None``.

    The row and the warning are attributed from the leaf's own class
    attributes, not from the rendered verdict: a leaf whose evidence cannot be
    serialised degrades to ``INTERNAL`` there, and the census this row feeds
    must still name the leaf the app raised.
    """
    if isinstance(exc, AppError) and exc.category in DEPRECATED_FAIL_OPEN_CATEGORIES:
        return exc
    return None


def _warn_deprecated_fail_open(app_name: str, leaf: str, code: str) -> None:
    # The literal must match DEPRECATED_FAIL_OPEN_REMOVED_IN: conformance
    # B002/B003 read a removal version only from a literal argument.
    message = _deprecation.warn_deprecated(
        "Raising a fail-open category from preflight_check",
        "a retryable SourceUnavailableError leaf",
        "3.40.0",
        note=f"{app_name}: preflight_check raised {leaf} ({code}). The gate "
        "reports that leaf as an unverifiable source, and a hard gate retries, "
        "blocking only if it persists to the final attempt. "
        "The fail-open treatment is removed in v3.40.0: from then this raise "
        "is reported as an unverifiable source; it never blocks a hard gate",
        stacklevel=2,
    )
    logger.warning("%s", message)


def _is_definitive_credential_absence(exc: BaseException) -> bool:
    """Whether ``exc`` proves the credential is genuinely not there.

    The resolver deliberately collapses *any* unexpected vault error into
    ``CredentialNotFoundError`` (see ``CredentialResolver.resolve_raw``) so the
    handler, not the resolver, decides what a missing credential means. That is
    fine when the gate fails open on everything, but under gate mode it would
    turn a transport blip into "your credential is missing" and abort a healthy
    run in hard mode.

    So a not-found is only source-attributable when it is *provably* an absence:
    no cause at all, or a cause that is itself a definitive
    ``SecretNotFoundError`` or ``CredentialConfigNotFoundError``. The latter is
    raised only after the object store's not-found re-read ladder is exhausted.
    Anything else is a collapsed plumbing failure and fails open.
    """
    if not isinstance(exc, CredentialNotFoundError):
        return False
    cause = exc.__cause__ or exc.cause
    return cause is None or isinstance(
        cause, (SecretNotFoundError, CredentialConfigNotFoundError)
    )


def _current_attempt() -> int:
    """This activity attempt, or 1 outside an activity context."""
    return getattr(_activity_info(), "attempt", 1)


def _is_final_attempt(attempts: int) -> bool:
    """Whether this is the gate activity's last retry attempt.

    Consulted by the storage probes and by :func:`_defers_to_retry`: one flaky
    probe, or one unreachable moment, must not block a hard-mode run on its
    first attempt, so either becomes a verdict once the app's attempts are
    exhausted. Every other source fault is a verdict on the attempt it happens.
    Outside an activity context (direct calls, unit tests) the answer is
    ``True``, so enforcement is never skipped because the attempt is unknown.
    """
    attempt = getattr(_activity_info(), "attempt", None)
    return True if attempt is None else attempt >= max(1, attempts)


def _defers_to_retry(
    mode: PreflightGateMode, category: FailureCategory, attempts: int
) -> bool:
    """Whether this attempt hands a would-be block to the next attempt (FND-3774).

    Hard mode only, on a failure in :data:`GATE_RETRIED_CATEGORIES`, on any
    attempt but the final one. The caller raises the retryable
    ``PreflightNoVerdict`` marker instead of the block, so a source that was
    unreachable, or rate-limited, for a moment gets the next attempt to answer
    READY. Soft mode
    never defers: it never blocks, so a retry would only cost time. Decided by
    :func:`~application_sdk.preflight.policy.gate_action`.
    """
    return (
        _policy.gate_action(
            _policy.GateVerdict(_policy.VerdictKind.NOT_READY, category),
            _policy.Posture(gate_mode=mode),
            _policy.Attempt(final=_is_final_attempt(attempts)),
        ).action
        is _policy.GateActionKind.DEFER
    )


def _storage_defers_to_retry(
    mode: PreflightGateMode, category: FailureCategory, attempts: int
) -> bool:
    """Whether this attempt hands a failed storage probe to the next attempt.

    Any attempt but the final one, in either posture: one flaky probe must not
    decide a run. On the final attempt the failure is a verdict like any other,
    decided by its category. Decided by
    :func:`~application_sdk.preflight.policy.gate_action`.
    """
    return (
        _policy.gate_action(
            _policy.GateVerdict(_policy.VerdictKind.STORAGE_FAILED, category),
            _policy.Posture(gate_mode=mode),
            _policy.Attempt(final=_is_final_attempt(attempts)),
        ).action
        is _policy.GateActionKind.DEFER
    )


# A hard gate proceeding on these is the intended outcome, not a gate that can
# never block: INTERNAL is the "classify, else fall back to InternalError"
# pattern, an unclassified failure that is the app's bug and not the
# customer's. Conformance F021 exempts the same set.
_INTENDED_HARD_PROCEED_CATEGORIES: frozenset[FailureCategory] = frozenset(
    {FailureCategory.INTERNAL}
)


def _warn_hard_gate_proceeds(
    warned: set[str],
    app_name: str,
    entrypoint: str,
    category: FailureCategory,
    code: str,
) -> None:
    """Log once per entrypoint that a hard gate proceeded on a NOT_READY verdict.

    The caller has already decided not to block: the posture is hard and the
    attributed failure's category is outside :data:`GATE_BLOCKING_CATEGORIES`.
    The ``would_block`` row records every such run; this warning tells the app
    owner, once per worker, that the check can never block (FND-4121, caught
    statically by conformance F021). ``warned`` is the activity's own set, so a
    worker hosting the app logs it once per entrypoint, not once per run.
    """
    if category in _INTENDED_HARD_PROCEED_CATEGORIES or entrypoint in warned:
        return
    warned.add(entrypoint)
    logger.warning(
        "Hard preflight gate proceeded on a NOT_READY verdict: its attributed "
        "failure %s is in category %s, which a hard gate never blocks on. Type "
        "the check with a blocking leaf if the customer can act on it, or accept "
        "that the gate warns and proceeds (conformance F021). Logged once per "
        "entrypoint; every such run records outcome=would_block. "
        "app_name=%s entrypoint=%s",
        code,
        category.value,
        app_name,
        entrypoint,
    )


# Floor below which the gate skips the storage probes rather than starting a
# check it has no time to finish. Skipping fails open on the storage dimension
# only — the handler's source verdict stands either way. 15s, not lower: a
# real cloud round-trip of write + HEAD + multipart initiate/part/complete
# against a cold pool can take several seconds per store, and a probe started
# with a sliver of budget would time out and report a healthy store as a
# connectivity failure — blocking a hard-mode run for its own starvation.
_STORAGE_CHECK_MIN_SECONDS = 15.0

# Name and sentinel ``code`` for the advisory row emitted when the opt-in was set
# but the probes did not run. Distinct from a probe *failure*: a consumer counting
# failed ``objectStoreAccess:*`` checks — the connector-pulse precision
# measurement soft mode exists for — must not read "never measured" as "the store
# rejected the write". The row stays ``passed=False`` (an owner who opted in has a
# real gap to close) and never downgrades the verdict, since nothing was measured
# and so nothing was disproved.
STORAGE_UNVERIFIED_CHECK_NAME = "objectStoreAccess:skipped"
OBJECT_STORE_UNVERIFIED_CODE = "OBJECT_STORE_NOT_VERIFIED"


def _unverified_storage_check(message: str, *, app_owner: bool) -> PreflightCheck:
    """Build the advisory row for storage the gate could not verify.

    Every path that leaves the opt-in unmeasured goes through here, so the three
    of them cannot drift into two visible and one silent: a budget too small to
    start the probes, no infrastructure context to probe, and the checker itself
    failing. ``app_owner`` picks the locus — a budget the app declared is the
    owner's to raise, while a missing context or a crashed checker is Atlan-side
    plumbing.
    """
    leaf = (
        AppTimeoutError(
            message=message,
            operation="preflight_storage_check",
            suggested_action=(
                "Raise preflight_gate_timeout_seconds, or shorten the handler's "
                "own checks, so the storage probes fit in the gate budget."
            ),
        )
        if app_owner
        else DependencyUnavailableError(message=message, service="object_store")
    )
    return PreflightCheck(
        name=STORAGE_UNVERIFIED_CHECK_NAME,
        passed=False,
        message=message,
        error=leaf.to_failure_details().model_copy(
            update={"code": OBJECT_STORE_UNVERIFIED_CODE}
        ),
    )


def _storage_failure_details(
    result: ObjectStoreCheckResult, *, sdr_mode: bool
) -> FailureDetails:
    """Map a failed storage probe onto typed ``FailureDetails`` for a gate check.

    In SDR mode the deployment store is the customer's own bucket, so the
    role-aware mapper the SDR surface already uses
    (``_object_store_failure`` in ``sdr.py``) owns attribution. In-cluster,
    every probed store is Atlan-side infrastructure — a failure there must
    never read as the customer's source being unready — so it maps to the
    PLATFORM-audience :class:`DependencyUnavailableError` unconditionally.

    A relocation-bucket failure gets ``StorageBucketRelocationError.code``
    stamped as its ``code`` in both modes, replacing the leaf's generic code
    the way ``PREFLIGHT_FALLBACK_CODE`` replaces PRECONDITION — one code for
    the gate block and the mid-run upload failure, read lazily from its single
    definition.
    """
    # Imported lazily (activity frame only) so the workflow-sandbox import set
    # never pulls the storage package (whose __init__ imports ops → obstore at
    # module load); the bucket name and the relocation code come from their
    # single definitions rather than copied literals, so a rename breaks
    # loudly here instead of silently dropping the code stamp.
    from application_sdk.storage._classify import (  # noqa: PLC0415 — activity frame only
        RELOCATION_BUCKET,
    )
    from application_sdk.storage.errors import (  # noqa: PLC0415 — activity frame only
        StorageBucketRelocationError,
    )

    if sdr_mode:
        from application_sdk.execution._temporal.sdr import (  # noqa: PLC0415 — sdr imports this module at load; runtime-only reverse import
            _object_store_failure,
        )

        details = _object_store_failure(
            label=result.label,
            error_class=result.error_class,
            binding_name=result.binding_name,
            message=result.message,
            hint=result.hint,
        ).to_failure_details()
    else:
        details = DependencyUnavailableError(
            message=result.message,
            suggested_action=result.hint,
            service="object_store",
            target=result.binding_name,
            network_error=result.error_class or "connectivity / unknown",
        ).to_failure_details()
    if result.error_class == RELOCATION_BUCKET:
        details = details.model_copy(update={"code": StorageBucketRelocationError.code})
    return details


async def _append_storage_checks(
    result: PreflightOutput, budget_seconds: float, started_monotonic: float
) -> bool:
    """Fold run-path object-store probes into the handler's verdict.

    The handler certifies the *source*; nothing certifies the stores the run
    will upload its artifacts to — and a run that cannot upload is doomed
    however healthy the source is (a production RCA traced multi-hour
    extractions dying at the final upload to a store condition detectable here
    in under a second). Appends one check per configured store and downgrades a
    ``READY`` or ``PARTIAL`` verdict to ``NOT_READY`` when any store fails, so
    the existing block/emit machinery applies unchanged and the mode decision
    stays where it lives today.

    Deliberate taxonomy note: the gate fails **open** when its own plumbing
    *raises* (see :func:`_plumbing_error`); this check instead returns a *verdict*
    that a confirmed storage failure — surviving the activity's retry policy —
    blocks a hard-mode run. A store that rejects every upload for hours is not
    the transient blip the fail-open exists to protect.

    Budget-bounded: runs only in the time left of the gate's own budget, so the
    activity's ``start_to_close`` (budget + headroom) still wins every race.
    Skipped entirely — storage unverified, verdict untouched — when the handler
    consumed too much of the budget, or when the handler already returned
    ``NOT_READY`` (the run is blocked or reported either way; spending more of
    the slot cannot change that). **Never raises**: any unexpected failure logs
    and leaves the handler's verdict as it was.

    Every path that leaves the opt-in unmeasured — too little budget, no
    infrastructure context, a crashed checker — appends the
    :func:`_unverified_storage_check` advisory row. Only the
    ``NOT_READY``-already case is silent, because the run is blocked or reported
    on the handler's verdict whatever storage would have said.

    Returns:
        ``True`` when at least one storage probe failed (the verdict was
        downgraded), so the caller can defer the block to the gate's retry
        policy on a non-final attempt — one flaky probe must not abort a
        hard-mode run on its first attempt.
    """
    try:
        if result.status is PreflightStatus.NOT_READY:
            return False
        remaining = budget_seconds - (time.monotonic() - started_monotonic)
        if remaining < _STORAGE_CHECK_MIN_SECONDS:
            logger.info(
                "Skipping run-path storage checks: %.1fs of the gate budget "
                "left (< %.1fs floor)",
                remaining,
                _STORAGE_CHECK_MIN_SECONDS,
            )
            # Visible, not a debug-level nothing: the owner opted in, so
            # 'storage verified clean' and 'storage never probed' must be
            # distinguishable in the check matrix (and to connector-pulse).
            result.checks.append(
                _unverified_storage_check(
                    "Storage was not verified: the handler left "
                    f"{remaining:.1f}s of the gate budget, under the "
                    f"{_STORAGE_CHECK_MIN_SECONDS:.0f}s the checks need",
                    app_owner=True,
                )
            )
            return False
        from application_sdk.constants import (  # noqa: PLC0415 — read at call time so tests and SDR toggles see the live value
            ENABLE_ATLAN_UPLOAD,
        )
        from application_sdk.storage.preflight import (  # noqa: PLC0415 — activity frame only; keep obstore out of the workflow-sandbox import set
            check_run_storage_access,
        )

        probes = await check_run_storage_access(
            get_infrastructure(), timeout_seconds=remaining - 1.0
        )
        if not probes:
            # No infrastructure context to probe. Same visibility rule as the
            # budget skip: an opted-in owner must never read an empty check
            # matrix as a clean bill of health.
            logger.info(
                "Run-path storage checks found no store to probe; storage "
                "is unverified for this run"
            )
            result.checks.append(
                _unverified_storage_check(
                    "Storage was not verified: no infrastructure context was "
                    "available to probe",
                    app_owner=False,
                )
            )
            return False
        first_failed_details = None
        for probe in probes:
            if probe.passed:
                result.checks.append(
                    PreflightCheck(
                        name=f"objectStoreAccess:{probe.label}",
                        passed=True,
                        message=probe.message,
                    )
                )
                continue
            details = _storage_failure_details(probe, sdr_mode=ENABLE_ATLAN_UPLOAD)
            if first_failed_details is None:
                first_failed_details = details
            result.checks.append(
                PreflightCheck(
                    name=f"objectStoreAccess:{probe.label}",
                    passed=False,
                    message=probe.message,
                    error=details,
                )
            )
        # READY *and* PARTIAL downgrade: both proceed today, and a run that
        # cannot upload its artifacts is doomed whichever of the two the
        # handler returned. Pin the aggregate ``result.error`` to the first
        # failed store (the same pinning the SDR downgrade does) — without it
        # ``_build_block_error`` would prefer a failed *advisory* handler
        # check's error, and the block would be attributed to the source
        # instead of storage.
        if first_failed_details is not None:
            if result.status is not PreflightStatus.NOT_READY:
                result.status = PreflightStatus.NOT_READY
            # Unconditional: this downgrade is why the verdict is NOT_READY,
            # and ``PreflightOutput.error`` is defined as exactly that reason.
            # A conditional pin would let a handler-set aggregate on a PARTIAL
            # verdict steal the block banner from the storage failure.
            result.error = first_failed_details
            return True
        return False
    except Exception as exc:
        logger.warning(
            "Run-path storage checks could not run; proceeding without "
            "storage verification",
            exc_info=True,
        )
        # Fails open on the verdict, but not on the record: the same advisory
        # row the other two unmeasured paths emit, so 'the checker broke' is
        # visible rather than indistinguishable from 'verified clean'. Appending
        # is itself guarded — a result object this cannot mutate must not turn
        # the fail-open into a raise.
        try:
            result.checks.append(
                _unverified_storage_check(
                    "Storage was not verified: the storage checker failed "
                    f"({sanitize_cause_repr(exc)})",
                    app_owner=False,
                )
            )
        # conformance: ignore[E004] the storage-checker failure was already logged at WARNING above; only the advisory row is lost
        except Exception:
            logger.debug("Could not append the unverified-storage row", exc_info=True)
        return False


def _require_secret_store() -> SecretStore:
    """Return the secret store, or raise so the gate fails open.

    A credential ref exists but there is no store to dereference it — an infra
    failure, not a valid empty-credential state. Raising routes to the workflow's
    fail-open path rather than calling the handler with empty creds and having a
    real block misattributed as AUTH.
    """
    infra = get_infrastructure()
    secret_store = infra.secret_store if infra is not None else None
    if secret_store is None:
        raise DependencyUnavailableError(
            message="No secret store available to resolve preflight credentials",
            service="secret_store",
        )
    return secret_store


async def _resolve_named_refs(
    input: PreflightGateInput,
) -> dict[str, list[HandlerCredential]]:
    """Resolve the app's named credential guids, grouped by ref name.

    One fail-open taxonomy, drawn from the resolver's own typed errors: a
    confirmed dependency outage (a ``CredentialVaultUnavailableError`` wrapping a
    ``ColdStartRaceError``, or a ``DependencyUnavailableError``) propagates so
    the workflow fails open — a Dapr blip must never read as a bad credential and
    block a healthy run. Every other resolver failure becomes an empty group so
    the handler — not the gate — decides whether a missing credential is
    ``NOT_READY``: a genuine ``CredentialNotFoundError``, a plain
    ``CredentialVaultUnavailableError``, or any unexpected vault error (the resolver
    collapses the latter two into ``CredentialNotFoundError``).
    """
    grouped: dict[str, list[HandlerCredential]] = {
        name: [] for name in input.credential_ref_fields
    }
    present = {
        name: guid
        for name, field in input.credential_ref_fields.items()
        if (guid := input.extraction_snapshot.get(field))
    }
    # A declared ref whose guid field is absent from the snapshot resolves to an
    # empty group — fail-open-safe. The log level distinguishes the two causes
    # (field names only, never secrets): some refs resolving and others absent is
    # most likely a typo in a guid field name (warn); every ref absent is almost
    # always a legitimate no-credential trigger, e.g. automation-trigger with
    # empty metadata (debug, so it doesn't warn on every such run).
    missing = {
        name: field
        for name, field in input.credential_ref_fields.items()
        if name not in present
    }
    if missing and present:
        logger.warning(
            "Some declared preflight credential ref(s) have no value in the "
            "extraction snapshot; verify the guid field names in "
            "preflight_credential_refs",
            missing_refs=missing,
        )
    elif missing:
        logger.debug(
            "All declared preflight credential refs are absent from the extraction "
            "snapshot; resolving to empty groups",
            missing_refs=missing,
        )
    if not present:
        return grouped

    resolver = CredentialResolver(_require_secret_store())
    for name, guid in present.items():
        ref = CredentialRef(name=name, credential_type="unknown", credential_guid=guid)
        try:
            raw = await resolver.resolve_raw(ref) or {}
        except CredentialNotFoundError:
            raw = {}
        grouped[name] = HandlerCredential.list_from_raw(raw)
    return grouped


async def _resolve_gate_credentials(
    input: PreflightGateInput,
) -> tuple[list[HandlerCredential], dict[str, list[HandlerCredential]]]:
    """Resolve credentials for the gate, in the activity frame.

    Returns ``(credentials, credentials_by_name)``. Apps that declare
    ``credential_ref_fields`` take the named path (``credentials`` stays empty,
    handlers read ``credentials_by_name``); every other app takes the unchanged
    single-triple path (any resolution error propagates → the workflow fails
    open, exactly as before this envelope carried named refs).
    """
    if input.credential_ref_fields:
        return [], await _resolve_named_refs(input)
    ref = CredentialRef.resolve_or_none(input)
    if ref is None:
        return [], {}
    raw = await CredentialResolver(_require_secret_store()).resolve_raw(ref) or {}
    return HandlerCredential.list_from_raw(raw), {}


def _gate_preflight_input(
    input: PreflightGateInput,
    credentials: list[HandlerCredential],
    credentials_by_name: dict[str, list[HandlerCredential]],
    timeout_seconds: int,
) -> tuple[PreflightInput, list[HandlerCredential]]:
    """The ``PreflightInput`` a gate activity hands the handler, and every secret in it.

    One builder for the check and the warmup probe, so ``warmup`` sees the
    same credentials and form config the checks it gates will see. Form config
    comes from the extraction-input snapshot here, in the activity frame, so app
    field reads stay outside the deterministic workflow. The second element is
    every resolved credential — the single-triple list and every named group —
    for the redaction context.
    """
    metadata_dump = _config_from_snapshot(
        input.extraction_snapshot, input.credential_ref_fields.values()
    )
    preflight_input = PreflightInput(
        credentials=credentials,
        credentials_by_name=credentials_by_name,
        entrypoint=input.entrypoint,
        metadata=BaseMetadataConfig(**metadata_dump),
        connection_config=BaseConnectionConfig(**metadata_dump),
        tiers=input.tiers or ALL_CHECK_TIERS,
        timeout_seconds=timeout_seconds,
    )
    all_creds = [
        *credentials,
        *(c for group in credentials_by_name.values() for c in group),
    ]
    return preflight_input, all_creds


def build_preflight_gate_activity(
    handler: PreflightTransport,
    app_name: str,
    *,
    mode: PreflightGateMode | None = None,
    budget_seconds: float = GATE_TIMEOUT_DEFAULT_SECONDS,
    attempts: int = GATE_ATTEMPTS_DEFAULT,
    verify_storage: bool = False,
    one_workflow_per_connection: Mapping[str, str] | None = None,
    enforce: bool | None = None,
) -> Callable[..., Awaitable[Any]]:
    """Build the injected preflight-gate activity (``{app}:preflight``).

    ``handler`` is how the activity reaches the app's handler — the only way
    it does (:class:`~application_sdk.execution._temporal.preflight_transport.PreflightTransport`).
    The worker passes :class:`~application_sdk.execution._temporal.preflight_transport.InProcessPreflightTransport`;
    a ``Handler`` satisfies the protocol too, so it may be passed directly. The
    parameter keeps the name ``handler`` it shipped with, so ``handler=``
    callers keep working; any ``PreflightTransport`` is accepted.

    ``verify_storage`` is the per-app opt-in (``App.preflight_verify_storage``)
    to also probe the run's artifact object store(s) after the handler's source
    verdict — see :func:`_append_storage_checks`.

    ``one_workflow_per_connection`` is ``App.one_workflow_per_connection``: the
    entrypoints that refuse a second published workflow of the same app on the
    run's connection, mapped to the automation engine's name for the app. Unlike
    ``mode`` it blocks in every posture, and a failed look at the engine blocks
    on the final attempt instead of failing open: the check guards the
    connection's saved state from corruption, not the source's readiness.

    Registered unconditionally by the worker (independent of the SDR opt-out)
    because the gate is mandatory. Binds the same per-invocation handler context
    the HTTP and SDR paths use (:func:`bind_invocation_context`).

    ``mode`` is the gate's posture for this app, resolved once at worker build by
    :func:`resolve_gate_mode`. Soft (the default) never raises: the verdict
    stays honest ``NOT_READY``, the run proceeds, and the dodged block is emitted
    as ``outcome="would_block"`` so connector-pulse can rank apps whose checks
    would have blocked real runs. Hard is the per-app opt-in: it raises and
    aborts the run, but only on a failure in :data:`GATE_BLOCKING_CATEGORIES`
    (see :func:`gate_blocks`), and on :data:`GATE_RETRIED_CATEGORIES` only on
    the final attempt (see :func:`_defers_to_retry`); anything else is a
    ``would_block`` row there too. The handler is never consulted about posture — verdict and
    enforcement are deliberately separate concerns.

    ``budget_seconds`` is the handler's check budget, already clamped by
    :func:`gate_budget_seconds`. The activity enforces it itself rather than
    trusting the handler to self-police: credential resolution runs under it,
    what remains is stamped on ``PreflightInput.timeout_seconds``, and the
    handler call is waited on with ``asyncio.wait`` for exactly that number and
    cancelled at the deadline without being awaited. Enforcing here is what
    makes mode applicable at all — if Temporal's timeout killed the activity
    first, there would be no frame left to classify the failure or consult the
    mode.

    Note the one case this cannot cover: cancellation lands at an await point,
    so a handler doing blocking synchronous I/O on the event loop is not
    interrupted. Temporal then ends the frame, and the workflow applies the mode
    to that from the failure chain (:func:`classify_gate_failure`). Handlers
    must keep their probes awaitable and bounded.

    **Tiers.** ``input.tiers`` is set by the workflow from the warmup probe
    that ran before this activity, as its own ``{app}:preflight_warmup``
    activity: ``None`` (every tier, exactly as before tiers), ``{PREFLIGHT}``
    or ``{WARMUP}``. This activity never calls ``Handler.warmup``, so the
    probe never spends this budget. After the handler call, a returned row
    outside the requested tiers is no verdict (the gate's own plumbing, which
    fails open), never a silent drop.

    ``enforce`` is the deprecated spelling of ``mode``; see
    :func:`_mode_from_deprecated_enforce`. ``mode`` defaults to ``None`` rather
    than to ``SOFT`` only so that "caller passed a posture" stays distinguishable
    from "caller passed nothing" — an omitted posture still resolves to soft.
    """
    mode = _mode_from_deprecated_enforce(
        callable_name="build_preflight_gate_activity",
        mode=mode,
        enforce=enforce,
        default=PreflightGateMode.SOFT,
    )

    # Entrypoints this activity has warned can never block a hard gate; see
    # _warn_hard_gate_proceeds. Per build, so per app on the worker.
    warned_hard_proceeds: set[str] = set()

    @activity.defn(name=preflight_gate_activity_name(app_name))
    async def preflight_gate(input: PreflightGateInput) -> PreflightOutput:
        entry = input.entrypoint or "<implicit>"

        def _emit_outcome(
            outcome: _outcome.PreflightRowOutcome,
            reason: str,
            verdict: PreflightOutput,
            classification: PreflightClassification,
            decision: _policy.GateAction,
            audience: str | None = None,
            primary: FailureDetails | None = None,
            exc_info: BaseException | None = None,
        ) -> None:
            """Emit the gate's one queryable row, and persist the same verdict.

            Single site for every activity-side outcome so the attribute set
            cannot drift between them — a consumer that finds ``gate_duration_ms``
            on ``proceeded`` but not on ``would_block`` cannot compute headroom
            for the runs that need it most.

            The row is also the level carrier (FND-901): the customer-facing log
            view filters at ERROR, so a ``blocked`` run — and an unverifiable
            source, whose failure is real in both modes — must be the ERROR
            record itself, not a WARN beside one. A ``proceeded`` run carrying a
            failed check is the advisory case WARNING is semantically for
            (F005 bans the handler from logging it, so the gate must). Keyed on
            the checks rather than ``PreflightStatus.PARTIAL`` because PARTIAL
            is documented display-only — a handler may return READY with a
            failed advisory row. Clean proceeds, skips and soft-mode verdict
            ``would_block`` stay INFO.

            A ``blocked`` verdict or unidentifiable-connection row passes its
            block error as ``exc_info``. Body is the pinned event name, and the
            run log panel shows the reason only from a record's
            ``exception.message``. The error is built, not raised, so it brings
            the message without stack frames. An unverifiable source passes the
            handler's own exception instead, in both modes.

            ``gate_duration_ms`` is measured here rather than summed from
            ``check_matrix``: per-check durations are handler-authored and a
            handler abandoned at ``start_to_close`` keeps running and reports a
            duration past the budget.

            Takes the whole ``verdict`` rather than its ``checks`` so
            :func:`_persist` runs here too, behind the same liveness guard.
            The store and the log are two views of one outcome; an abandoned
            attempt that skipped the row but still appended a stale verdict
            next to the live attempt's row would corrupt the store exactly the
            way CONNECT-1170 gap 1 corrupted the event series. Coupling them in
            one function is what makes "no row, no store write" unmissable at
            the three call sites instead of a rule each has to remember.
            """
            checks = verdict.checks
            if not _attempt_is_live(beats):
                # WARNING, not DEBUG: a handler outrunning its Temporal deadline
                # is a real anomaly, and at DEBUG a suppressed orphan would be
                # indistinguishable from a gate that never ran — in the series
                # whose whole point is fidelity.
                logger.warning(
                    "Attempt %s was abandoned by Temporal (cancelled or past "
                    "its deadline); suppressing its outcome row",
                    _current_attempt(),
                )
                return
            emit = getattr(logger, gate_outcome_level(outcome, classification, checks))
            row = gate_outcome_row(
                app_name=app_name,
                entrypoint=entry,
                outcome=outcome,
                reason=reason,
                checks=checks,
                mode=mode,
                classification=classification,
                duration_ms=round((time.monotonic() - started) * 1000, 1),
                budget_seconds=int(budget),
                attempt=_current_attempt(),
                decision=decision,
                audience=audience,
                primary=primary,
                tier=row_tier,
                warmup=row_warmup,
            )
            if exc_info is not None:
                row["exc_info"] = exc_info
            emit(PREFLIGHT_OUTCOME_EVENT, **row)
            _persist(verdict)

        def _persist(verdict: PreflightOutput) -> None:
            """Append this verdict to the tenant's preflight-results store.

            Called from :func:`_emit_outcome` only, so "an outcome row implies a
            store row" — and its converse, no row means no write — holds by
            construction rather than by three call sites remembering it.
            Scheduled and abandoned — it never blocks, and its response is not
            recorded (CONNECT-1142).

            ``persist_check_result`` already swallows its own failures. Caught
            again here on purpose: the rule is that a results store can never
            fail a customer's run, and a rule that holds only while another
            module keeps its promise is not enforced where it matters. The cost
            of the duplicate is one ``except`` that should never fire.
            """
            try:
                persist_check_result(
                    input,
                    verdict,
                    app_id=APP_ID,
                    app_version=APPLICATION_VERSION,
                    endpoint=PREFLIGHT_RESULTS_ENDPOINT,
                    timeout=PREFLIGHT_RESULTS_TIMEOUT_SECONDS,
                )
            except Exception:
                logger.warning(
                    "preflight result not persisted; the run is unaffected "
                    "app_name=%s entrypoint=%s",
                    app_name,
                    entry,
                    exc_info=True,
                )

        def _no_verdict(exc: BaseException) -> PreflightOutput:
            """Apply gate mode to a source we could not verify, on any attempt.

            Raises the deliberate block when :func:`gate_blocks` says so, else
            returns the honest ``NOT_READY``. Everything that escapes the handler lands
            here: a typed leaf is the handler's statement about the source, and
            an untyped crash is an app fault — neither is the gate's plumbing,
            so neither may fail open. Only the gate's own frames (credential
            resolution, the store probes) raise past this. The one exception is
            the deprecated fail-open train: a leaf in
            :data:`DEPRECATED_FAIL_OPEN_CATEGORIES` proceeds in both modes
            with its own row and a warning, until the removal version.
            """
            unverifiable = unverifiable_preflight_result(exc, app_name)
            leaf = _deprecated_fail_open_leaf(exc)
            if leaf is not None:
                _warn_deprecated_fail_open(app_name, type(leaf).__name__, leaf.code)
                _emit_outcome(
                    _outcome.PreflightRowOutcome.NO_VERDICT,
                    leaf.code,
                    unverifiable,
                    PreflightClassification.DEPRECATED_FAIL_OPEN,
                    gate_decision(_policy.VerdictKind.DEPRECATED_FAIL_OPEN, mode=mode),
                    audience=leaf.audience.value,
                    # The rendered verdict's primary, not leaf.to_failure_details():
                    # a leaf whose evidence cannot be serialised raises there, and
                    # this path must never raise. reason/audience still come off
                    # the leaf's own class attributes for the census; the message
                    # is the safe rendering (the leaf's own when it serialises).
                    primary=_outcome._primary_failure(unverifiable, app_name),
                    exc_info=exc,
                )
                return unverifiable
            block_error = _build_block_error(unverifiable, app_name, _current_attempt())
            if _defers_to_retry(mode, block_error.details[0].category, attempts):
                # No row: the retried attempt emits the one that counts, the
                # same as the storage-probe deferral.
                raise _build_no_verdict_error(
                    unverifiable, app_name, _current_attempt()
                )
            decision = gate_decision(
                _policy.VerdictKind.NOT_READY,
                mode=mode,
                category=block_error.details[0].category,
            )
            blocks = decision.action is _policy.GateActionKind.BLOCK
            _emit_outcome(
                _outcome.PreflightRowOutcome.BLOCKED
                if blocks
                else _outcome.PreflightRowOutcome.WOULD_BLOCK,
                block_error.details[0].code,
                unverifiable,
                PreflightClassification.SOURCE_UNVERIFIABLE,
                decision,
                audience=block_error.details[0].audience.value,
                primary=block_error.details[0],
                # The exception, not exc_info=True: on the budget-overrun path this
                # runs outside any ``except`` (the AppTimeoutError is constructed,
                # not caught), so sys.exc_info() is empty and True would attach
                # nothing — on the one path where the cause is the whole diagnostic.
                exc_info=exc,
            )
            if blocks:
                raise block_error
            return unverifiable

        started = time.monotonic()
        budget = _effective_budget(budget_seconds)

        async def _refuse_duplicate_workflow() -> None:
            """Block when another workflow of this app is published on the connection.

            Only for an entrypoint the app opted in, on a run that names a
            connection, off a self-deployed runtime (the automation engine is
            unreachable there). Blocks in every mode, like an unidentifiable
            connection. A failed look is retried and, on the final attempt,
            blocks too rather than failing open: two workflows saving the same
            state corrupt it, so "could not check" must not read as "no
            duplicates".
            """
            ae_app_name = (one_workflow_per_connection or {}).get(
                input.entrypoint or ""
            )
            if not ae_app_name:
                return
            qualified_name = raw_connection_qualified_name(input.extraction_snapshot)
            if not qualified_name:
                return
            infra = get_infrastructure()
            if infra is not None and not infra.single_store:
                logger.debug(
                    "one_workflow_per_connection skipped: self-deployed runtime "
                    "app_name=%s entrypoint=%s",
                    app_name,
                    entry,
                )
                return
            error: AppError
            slug = input.workflow_slug or None
            try:
                # Half the budget at most: a walk that outlives the activity's
                # start-to-close ends the frame, which soft mode fails open. The
                # walk has no deadline of its own, so this is its only bound. A
                # "no overlap" answer costs two full reads of the list; an app
                # that lowers the budget far below the 150s default can block
                # large tenants on a timed-out look.
                others = await asyncio.wait_for(
                    other_published_workflows(
                        qualified_name,
                        ae_app_name,
                        exclude_slug=slug,
                    ),
                    timeout=budget / 2,
                )
            except (DependencyUnavailableError, TimeoutError) as e:
                if not _is_final_attempt(attempts):
                    raise _plumbing_error(e, app_name, _current_attempt()) from e
                error = DependencyUnavailableError(
                    message=(
                        "Could not check whether another workflow of this app is "
                        "published on this connection, so the run cannot start "
                        "safely. Try again."
                    ),
                    service="automation_engine",
                    cause=e,
                )
            except WorkflowListContractError as e:
                # The engine answered in a form the walk cannot trust. Retrying
                # gets the same answer, so block now, on any attempt.
                error = e
            else:
                found = _duplicate_workflow_error(others, slug, ae_app_name)
                if found is None:
                    return
                error = found
            verdict = _one_workflow_block(error)
            block_error = _build_block_error(verdict, app_name, _current_attempt())
            _emit_outcome(
                _outcome.PreflightRowOutcome.BLOCKED,
                block_error.details[0].code,
                verdict,
                PreflightClassification.VERDICT,
                gate_decision(_policy.VerdictKind.DUPLICATE_WORKFLOW, mode=mode),
                primary=block_error.details[0],
                audience=block_error.details[0].audience.value,
                exc_info=block_error,
            )
            raise block_error

        # What the outcome row reports of tiers and the warmup, both decided by
        # the workflow. A run whose probe reported READY sends neither, so its
        # row is exactly the row it always was.
        run_tiers = input.tiers or ALL_CHECK_TIERS
        row_tier: CheckTier | None = (
            None
            if input.tiers is None
            else CheckTier.WARMUP
            if CheckTier.WARMUP in input.tiers
            else CheckTier.PREFLIGHT
        )
        row_warmup: WarmupWait | None = input.warmup

        from application_sdk.execution.heartbeat import (  # noqa: PLC0415 — lazy: preserves the auto_heartbeat_loop patch seam, same idiom as activities.py
            auto_heartbeat_loop,
            stop_heartbeat_task,
        )

        # Derive the beat interval from the real attempt window (same tolerant
        # read _effective_budget uses), so it matches the heartbeat_timeout the
        # workflow scheduled from the same geometry. Outside an activity
        # context, fall back to the default budget's geometry.
        real_s2c = getattr(_activity_info(), "start_to_close_timeout", None)
        s2c_seconds = (
            real_s2c.total_seconds()
            if isinstance(real_s2c, timedelta)
            else GATE_TIMEOUT_DEFAULT_SECONDS + GATE_ACTIVITY_HEADROOM_SECONDS
        )
        _, heartbeat_interval = gate_heartbeat_timings(s2c_seconds)
        heartbeat_stop = asyncio.Event()
        beats = _Beats()
        heartbeat_task = asyncio.ensure_future(
            auto_heartbeat_loop(
                interval_seconds=heartbeat_interval,
                heartbeat_fn=lambda: _gate_heartbeat(beats),
                stop_event=heartbeat_stop,
                task_name=preflight_gate_activity_name(app_name),
            )
        )
        try:
            unidentifiable = _unidentifiable_connection(input.extraction_snapshot)
            if unidentifiable is not None:
                block_error = _build_block_error(
                    unidentifiable, app_name, _current_attempt()
                )
                _emit_outcome(
                    _outcome.PreflightRowOutcome.BLOCKED,
                    block_error.details[0].code,
                    unidentifiable,
                    PreflightClassification.VERDICT,
                    gate_decision(
                        _policy.VerdictKind.UNIDENTIFIABLE_CONNECTION, mode=mode
                    ),
                    primary=block_error.details[0],
                    audience=block_error.details[0].audience.value,
                    exc_info=block_error,
                )
                raise block_error

            await _refuse_duplicate_workflow()

            # Resolve inside the activity (the workflow forwarded only references),
            # under the same deadline the handler gets: a hung vault must end at
            # the budget as the gate's own fault, not at Temporal's kill with no
            # classification at all.
            resolution_deadline = budget - _min_handler_seconds(budget)
            try:
                credentials, credentials_by_name = await asyncio.wait_for(
                    _resolve_gate_credentials(input), timeout=resolution_deadline
                )
            # conformance: ignore[E004] every path either returns the typed NO_VERDICT result or re-raises chained as a plumbing error
            except Exception as e:
                # Resolution is gate plumbing, so the default here is the opposite of
                # the handler path below: only a *provable* credential absence is a
                # config fact this run can be blamed for. Everything else — including
                # the resolver's collapsed "unexpected vault error" not-founds —
                # propagates and fails open. asyncio.TimeoutError is the builtin
                # TimeoutError, which a socket can raise too, so only the clock says
                # whether the budget was really spent.
                if _is_definitive_credential_absence(e):
                    return _no_verdict(e)
                if _deadline_reached(time.monotonic() - started, resolution_deadline):
                    raise _plumbing_error(
                        _resolution_exhausted_budget(budget),
                        app_name,
                        _current_attempt(),
                    ) from e
                raise _plumbing_error(e, app_name, _current_attempt()) from e

            remaining = budget - (time.monotonic() - started)

            # Floor of the remaining budget, and the one number the handler is told —
            # the timeout message quotes it too, so what we enforce, what we report,
            # and what we blame are all the same value. With storage verification
            # opted in, the storage floor is reserved out of the *advertised*
            # number: a handler that sizes its probes to this field — exactly what
            # the docs say to do — must still leave the storage check its floor,
            # or the opt-in silently degrades to a skip.
            #
            # Capped at half the remaining budget, the same shape as
            # :func:`_min_handler_seconds`: an uncapped reserve starves the source
            # check on a small declared budget (a 10s budget would hand the handler
            # 1s, then blame the source for the timeout — precisely what the
            # credential-resolution guard above exists to prevent), and the storage
            # dimension is the opt-in extra, never the thing that squeezes out the
            # check the gate exists for. When the cap bites, the storage check takes
            # its skip path and says so in a visible row.
            reserved = (
                min(_STORAGE_CHECK_MIN_SECONDS, remaining / 2)
                if verify_storage
                else 0.0
            )
            handler_budget = max(1, int(remaining - reserved))
            # What is actually left, not the nominal budget: resolution above has
            # already spent part of it. A handler sizing probes to this number is
            # sizing to the deadline the wait below really enforces.
            preflight_input, all_creds = _gate_preflight_input(
                input, credentials, credentials_by_name, handler_budget
            )
            # _no_verdict raises in hard mode, so it must never be called from inside
            # this try — the raise would be re-caught below and _no_verdict would run
            # a second time, double-emitting the outcome row and reclassifying the
            # failure. Hence the flag: the timeout is handled after the try closes.
            timed_out = False
            try:
                with bind_invocation_context(app_name, all_creds):
                    # Deliberately not asyncio.wait_for: it cancels the handler and
                    # then *awaits* it, so a handler that swallows CancelledError
                    # either returns a value (wait_for hands it back and the budget
                    # is never enforced) or keeps running past start_to_close (the
                    # activity is killed and the classification is lost — the very
                    # defect this gate exists to fix). Waiting on the task instead
                    # lets us classify *at* the deadline, whatever the handler does.
                    check = asyncio.ensure_future(
                        handler.preflight_check(preflight_input)
                    )
                    try:
                        done, _ = await asyncio.wait({check}, timeout=handler_budget)
                    except asyncio.CancelledError:
                        # The gate itself was cancelled (workflow cancel,
                        # heartbeat timeout, worker shutdown). asyncio.wait
                        # never cancels what it waits on, so without this the
                        # handler's probe of the source runs on in the
                        # background and the next attempt starts a second one
                        # beside it. Same rule as bounded_warmup_probe.
                        _abandon(check)
                        raise
                    if done:
                        result = check.result()
                        _outcome.warn_if_partial(result)
                    else:
                        # Ask it to stop, but never await it — an uncooperative
                        # handler must not be able to hold the activity open.
                        # check.cancel() still cannot interrupt a probe parked
                        # in run_in_executor: the gate classifies at the
                        # deadline, but the thread runs on until it returns.
                        # _abandon also consumes any exception it later raises,
                        # which asyncio would otherwise log on GC.
                        _abandon(check)
                        timed_out = True
            # conformance: ignore[E004] every path either re-raises the block or returns the typed NO_VERDICT result
            except Exception as e:
                # A handler that raises the deliberate block itself already carries a
                # verdict and its own emitted row; pass it straight through rather
                # than re-wrapping it as an unverifiable source.
                if is_preflight_block(e):
                    raise
                return _no_verdict(e)

            if not timed_out:
                outside = _outcome.rows_outside_tiers(result, run_tiers)
                if outside:
                    # Post-call tier check: the handler ran checks it was told
                    # not to (handlers do not reliably filter), so this is no
                    # verdict about the requested tiers. The gate's own
                    # plumbing, so it fails open; never a silent drop.
                    raise _plumbing_error(
                        InternalError(
                            message=(
                                "Preflight handler returned checks outside the "
                                f"requested tiers: {', '.join(sorted(outside))}"
                            ),
                            app_name=app_name,
                            retryable=False,
                            component="preflight_handler",
                        ),
                        app_name,
                        _current_attempt(),
                    )
            if timed_out:
                return _no_verdict(
                    AppTimeoutError(
                        message=(
                            "Preflight checks did not finish within the "
                            f"{handler_budget}s budget"
                        ),
                        app_name=app_name,
                        retryable=False,
                    )
                )
            # Per-app opt-in: the handler certified the source; now certify the
            # stores this run will upload artifacts to, in whatever budget is left.
            # Appends checks and may downgrade READY → NOT_READY, so it must run
            # before the verdict evaluation below. Never raises; see its docstring
            # for the fail-open/verdict taxonomy note.
            # Once per run: the first check dispatch (every tier, or PREFLIGHT)
            # probes storage; the WARMUP one does not.
            if (
                verify_storage
                and row_tier is not CheckTier.WARMUP
                and await _append_storage_checks(result, budget, started)
            ):
                # A failed probe only becomes a verdict once the app's retry
                # attempts are exhausted — one flaky probe must not block a
                # hard-mode run on its first attempt. Same deferral the handler
                # no-verdict path uses; the retried attempt re-runs everything.
                if _storage_defers_to_retry(
                    mode, _outcome._primary_failure(result, app_name).category, attempts
                ):
                    raise _build_no_verdict_error(result, app_name, _current_attempt())
            # The outcome event is the gate's queryable row (connector-pulse builds the
            # dashboard from it). The activity holds the verdict, so it emits the
            # proceeded/blocked rows and the deprecated fail-open no_verdict; the
            # workflow emits no_verdict only for a gate that never reached it.
            # ``reason`` is the status on proceed, the primary FailureDetails.code on a
            # block. Activity execution is at-least-once, so a retry after a lost
            # completion can re-emit — consumers dedupe on
            # (workflow_run_id, gate_attempt), highest attempt wins. Every row
            # carries gate_attempt (GATE_ATTEMPTS_KEY below); the old
            # (workflow_run_id, outcome) key kept both rows of an orphaned
            # attempt-1 + attempt-2 pair, which is CONNECT-1170 gap 1.
            if result.status is PreflightStatus.NOT_READY:
                block_error = _build_block_error(result, app_name, _current_attempt())
                if _defers_to_retry(mode, block_error.details[0].category, attempts):
                    # An unreachable source blocks only once the retry has had
                    # its turn; no row here, the retried attempt emits it.
                    raise _build_no_verdict_error(result, app_name, _current_attempt())
                # Decided on details[0], the failure the row's reason names, so
                # the row and the decision cannot point at different checks.
                decision = gate_decision(
                    _policy.VerdictKind.NOT_READY,
                    mode=mode,
                    category=block_error.details[0].category,
                )
                blocks = decision.action is _policy.GateActionKind.BLOCK
                _emit_outcome(
                    _outcome.PreflightRowOutcome.BLOCKED
                    if blocks
                    else _outcome.PreflightRowOutcome.WOULD_BLOCK,
                    block_error.details[0].code,
                    result,
                    PreflightClassification.VERDICT,
                    decision,
                    audience=block_error.details[0].audience.value,
                    primary=block_error.details[0],
                    exc_info=block_error if blocks else None,
                )
                if blocks:
                    raise block_error
                # Soft, or hard on a category it does not block on: the verdict
                # stays honest NOT_READY; the gate just does not enforce it. The
                # would_block row above is the loud record; a hard gate also
                # warns once per entrypoint that this check can never block.
                if mode.enforces:
                    _warn_hard_gate_proceeds(
                        warned_hard_proceeds,
                        app_name,
                        entry,
                        block_error.details[0].category,
                        block_error.details[0].code,
                    )
                return result
            proceeded = _outcome._proceeded_failure(result, app_name)
            _emit_outcome(
                _outcome.PreflightRowOutcome.PROCEEDED,
                proceeded.code if proceeded is not None else result.status.value,
                result,
                PreflightClassification.VERDICT,
                gate_decision(_policy.VerdictKind.READY, mode=mode),
                primary=proceeded,
            )
            return result
        finally:
            await stop_heartbeat_task(
                heartbeat_task, heartbeat_stop, preflight_gate_activity_name(app_name)
            )

    return preflight_gate


def warmup_activity_timeouts(
    probe_timeout_seconds: int,
) -> tuple[timedelta, timedelta]:
    """``(start_to_close, schedule_to_close)`` for one warmup poll activity.

    Same geometry as :func:`gate_timeouts`: headroom over the call's own
    deadline (the probe timeout plus :data:`WARMUP_POLL_OVERHEAD_SECONDS`) so
    the activity's wait fires before Temporal's, and a schedule window that
    fits every attempt plus backoff.
    """
    start_to_close = (
        probe_timeout_seconds
        + WARMUP_POLL_OVERHEAD_SECONDS
        + GATE_ACTIVITY_HEADROOM_SECONDS
    )
    return (
        timedelta(seconds=start_to_close),
        timedelta(seconds=WARMUP_ATTEMPTS * start_to_close + 10),
    )


def warmup_retry_policy() -> RetryPolicy:
    """Retries for a warmup poll activity: the gate's own plumbing only.

    A probe that raises never reaches this policy — the activity turns the
    raise into a :class:`WarmupPoll` — so a retry here is a lost worker or a
    refused credential lookup, the same faults the check activity retries.
    """
    return RetryPolicy(maximum_attempts=WARMUP_ATTEMPTS, backoff_coefficient=2)


async def _probe_warmup(
    transport: PreflightTransport,
    input: PreflightGateInput,
    credentials: list[HandlerCredential],
    credentials_by_name: dict[str, list[HandlerCredential]],
    timeout_seconds: float,
    app_name: str,
) -> WarmupObservation:
    """One ``Handler.warmup`` probe from the gate, bounded by *timeout_seconds*.

    A probe still running at the bound, or one that raised anything but a
    typed AUTH / PERMISSION / NOT_FOUND leaf, reads as ``WARMING``: the wait
    goes on, and only the ceiling turns it into a failure. Those terminal
    leaves propagate — no amount of waiting fixes them.
    """
    preflight_input, all_creds = _gate_preflight_input(
        input, credentials, credentials_by_name, max(1, int(timeout_seconds))
    )
    warmup_input = WarmupInput.model_validate(
        {
            **{
                name: getattr(preflight_input, name)
                for name in WarmupInput.model_fields
                if name in PreflightInput.model_fields
            },
            "probe_timeout_seconds": max(1, int(timeout_seconds)),
        }
    )
    with bind_invocation_context(app_name, all_creds):
        try:
            seen = await bounded_warmup_probe(
                transport.warmup(warmup_input), timeout_seconds
            )
        except AppError as e:
            if e.category in WARMUP_TERMINAL_CATEGORIES:
                raise
            logger.warning(
                "Preflight warmup probe raised for app %s; polling again: %s",
                app_name,
                sanitize_cause_repr(e),
            )
            raise _TransientWarmupRaise(e) from e
        except Exception as e:
            logger.warning(
                "Preflight warmup probe raised for app %s; polling again: %s",
                app_name,
                sanitize_cause_repr(e),
            )
            raise _TransientWarmupRaise(e) from e
    if seen is None:
        logger.info(
            "Preflight warmup probe overran its %ss timeout for app %s; reading "
            "it as warming",
            timeout_seconds,
            app_name,
        )
        return WarmupObservation(state=WarmupState.WARMING)
    # Only a source that is not ready is news: every app without a warmup
    # answers READY on every run, and a line per run would be noise.
    if seen.state is not WarmupState.READY:
        logger.info(
            "Preflight warmup: app=%s entrypoint=%s state=%s",
            app_name,
            input.entrypoint or "<implicit>",
            seen.state.value,
        )
    return seen


class _TransientWarmupRaise(Exception):
    """A probe raise the wait absorbs: carries the original for the record."""

    def __init__(self, cause: BaseException) -> None:
        super().__init__(sanitize_cause_repr(cause))
        self.cause = cause


def build_preflight_warmup_activity(
    transport: PreflightTransport,
    app_name: str,
    *,
    probe_timeout_seconds: int = WARMUP_PROBE_TIMEOUT_DEFAULT_SECONDS,
    has_warmup: bool = True,
) -> Callable[..., Awaitable[Any]]:
    """Build the gate's warmup poll activity (``{app}:preflight_warmup``).

    One ``Handler.warmup`` probe per call, with the ``PreflightInput`` the
    gate's checks get. The workflow owns the wait — durable timers between
    short polls, so a long warmup holds no worker slot — and this activity owns
    one probe. It returns a :class:`WarmupPoll` for everything the *probe* does:
    an observation, a terminal typed raise (``error``, :attr:`WarmupPoll.is_terminal`),
    any other raise (``WARMING`` with ``error``), an overrun (``WARMING``). So
    anything that leaves this activity as an error is the gate's own plumbing
    (credential resolution, a lost worker), and the workflow fails that open,
    exactly as it does for the check activity.

    Credential resolution and the probe share one deadline
    (``probe_timeout_seconds + WARMUP_POLL_OVERHEAD_SECONDS``), so together they
    always finish inside :func:`warmup_activity_timeouts`' ``start_to_close``.

    ``has_warmup=False`` is the worker's statement that the app's handler does
    not override ``Handler.warmup``, whose default answers ``READY``. The
    activity then answers ``READY`` itself, without resolving credentials or
    calling the handler, so an app without a warmup pays for the activity but
    not for a second secret-store read on every run.
    """

    @activity.defn(name=preflight_warmup_activity_name(app_name))
    async def preflight_warmup(input: PreflightGateInput) -> WarmupPoll:
        if not has_warmup:
            return WarmupPoll(observation=WarmupObservation(state=WarmupState.READY))
        loop = asyncio.get_running_loop()
        call_budget = float(probe_timeout_seconds + WARMUP_POLL_OVERHEAD_SECONDS)
        deadline = loop.time() + call_budget
        try:
            credentials, credentials_by_name = await asyncio.wait_for(
                _resolve_gate_credentials(input), timeout=call_budget
            )
        except Exception as e:
            raise _plumbing_error(e, app_name, _current_attempt()) from e
        probe_budget = max(0.0, min(probe_timeout_seconds, deadline - loop.time()))
        try:
            seen = await _probe_warmup(
                transport,
                input,
                credentials,
                credentials_by_name,
                probe_budget,
                app_name,
            )
        except _TransientWarmupRaise as e:
            return WarmupPoll(
                observation=WarmupObservation(state=WarmupState.WARMING),
                error=unverifiable_preflight_result(e.cause, app_name).checks[0].error,
            )
        except Exception as e:  # noqa: BLE001 — the failure is returned as the poll's typed error
            return WarmupPoll(
                observation=WarmupObservation(state=WarmupState.WARMING),
                error=unverifiable_preflight_result(e, app_name).checks[0].error,
            )
        return WarmupPoll(observation=seen)

    return preflight_warmup


#: The remediation a warmup failure gets when its evidence carries none, keyed
#: on ``code`` because that is what separates the two: a source the gate could
#: not reach is a network problem, a source that answered but never finished
#: starting is a sizing or queueing one, and the same advice for both sends the
#: customer to the wrong team. Both are ``audience=USER``.
WARMUP_SUGGESTED_ACTIONS: dict[str, str] = {
    SourceUnavailableError.code: (
        "Check that Atlan can reach the source: network access, firewall "
        "allowlists, and any private link or agent the connection goes through."
    ),
    SourceWarmupExhaustedError.code: (
        "The source answered but was still starting up. Check its size and "
        "queue (a warehouse that resumes slowly, jobs queued ahead of this "
        "one), or raise preflight_warmup_ceiling_seconds if it is known to take "
        "longer."
    ),
}


def human_duration(seconds: float) -> str:
    """*seconds* as a person reads it on a status line: ``40s``, ``30 min``,
    ``2 min 5s``. Whole seconds; pure, so the workflow can call it."""
    whole = max(0, int(seconds))
    minutes, rest = divmod(whole, 60)
    if minutes == 0:
        return f"{rest}s"
    return f"{minutes} min" if rest == 0 else f"{minutes} min {rest}s"


def warmup_waiting_details(
    observation: WarmupObservation, elapsed_seconds: float
) -> str:
    """The workflow's health line while the gate waits on a warmup.

    The warmup is the source getting ready, not the connector failing, so the
    line says what is being waited on and for how long — ``waiting for source
    warmup: RESUMING, 40s`` — in the source's own words where it gave some.
    """
    return (
        f"waiting for source warmup: {warmup_progress_line(observation)}, "
        f"{human_duration(elapsed_seconds)}"
    )


def _with_warmup_suggestion(details: FailureDetails) -> FailureDetails:
    """*details* with :data:`WARMUP_SUGGESTED_ACTIONS`' line when it has none."""
    if details.suggested_action is not None:
        return details
    suggested = WARMUP_SUGGESTED_ACTIONS.get(details.code)
    if suggested is None:
        return details
    return details.model_copy(update={"suggested_action": suggested})


def warmup_exhausted_details(
    observation: WarmupObservation,
    app_name: str,
    ceiling_seconds: int,
    last_error: FailureDetails | None = None,
) -> FailureDetails:
    """What a warmup still pending at the ceiling is attributed to.

    :class:`SourceWarmupExhaustedError` — the source was answering and simply
    did not get ready in time — naming the ceiling and the last thing the probe
    reported, plus the last transient raise when there was one (naming it beats
    a bare timeout). ``audience=USER``. Pure: runs in the workflow, so it builds
    and never raises.
    """
    raised = f" ({last_error.message})" if last_error is not None else ""
    return _with_warmup_suggestion(
        SourceWarmupExhaustedError(
            message=(
                f"Source wasn't ready within {human_duration(ceiling_seconds)}"
                f"; last reported: {warmup_progress_line(observation)}{raised}"
            ),
            app_name=app_name,
            retryable=False,
        ).to_failure_details()
    )


def warmup_unavailable_details(
    observation: WarmupObservation, app_name: str
) -> FailureDetails:
    """What an ``UNAVAILABLE`` observation is attributed to: the source, in the
    same words ``/check`` uses. Pure: runs in the workflow."""
    return warmup_unavailable_error(observation, app_name).to_failure_details()


# ---------------------------------------------------------------------------
# Deprecated compatibility surface — removed in v3.40.0
# ---------------------------------------------------------------------------
#
# #3685 renamed these in place and 3.36.0 shipped them gone, so every consumer
# that imported one broke on ``ImportError`` at the next lock refresh with no
# warning and no migration window. They are restored here on the same 3.40.0
# horizon :data:`DEPRECATED_FAIL_OPEN_REMOVED_IN` already uses, so the fleet
# migrates on a B001 nudge carrying this guidance instead of on a red CI run.
#
# The two underscore-prefixed names are not a public surface and are owed no
# compatibility. They are restored anyway because the fleet imports them from
# its test suites regardless, and a silent break teaches nothing a warned one
# does not. Their notices point at the public replacement rather than at a
# like-for-like private, so migrating off them is the only way forward.


@deprecated(
    "resolve_gate_budget_seconds is deprecated; use gate_budget_seconds, which "
    "returns (budget, complaint) and leaves the logging to its caller — will be "
    "removed in v3.40.0."
)
def resolve_gate_budget_seconds(raw: object) -> int:
    """Resolve an app's declared gate budget, warning once about a bad value.

    .. deprecated:: 3.37
        Use :func:`gate_budget_seconds` and log the complaint yourself. Will be
        removed in v3.40.0.
    """
    budget, complaint = gate_budget_seconds(raw)
    if complaint:
        logger.warning(
            "preflight_gate_timeout_seconds: %s; using %ds", complaint, budget
        )
    return budget


@deprecated(
    "resolve_gate_attempts is deprecated; use gate_attempts, which returns "
    "(attempts, complaint) and leaves the logging to its caller — will be "
    "removed in v3.40.0."
)
def resolve_gate_attempts(raw: object) -> int:
    """Resolve an app's declared gate attempts, warning once about a bad value.

    .. deprecated:: 3.37
        Use :func:`gate_attempts` and log the complaint yourself. Will be
        removed in v3.40.0.
    """
    attempts, complaint = gate_attempts(raw)
    if complaint:
        logger.warning("preflight_gate_max_attempts: %s; using %d", complaint, attempts)
    return attempts


@deprecated(
    "_is_gate_broken is deprecated; use classify_gate_failure, whose GateFailure "
    "separates a genuinely broken gate from the deprecated fail-open idiom this "
    "predicate conflated — will be removed in v3.40.0."
)
def _is_gate_broken(exc: BaseException) -> bool:
    """Whether ``exc`` is the gate's own plumbing failing, not source evidence.

    .. deprecated:: 3.37
        Use :func:`classify_gate_failure` and read
        :attr:`GateFailure.classification`. Will be removed in v3.40.0.

    Preserved exactly: the old predicate tested the raised leaf's
    ``FailureCategory`` against the four-member set 3.35 shipped, kept as
    ``_V3_35_FAIL_OPEN_CATEGORIES`` now that ``RATE_LIMITED`` has left
    :data:`DEPRECATED_FAIL_OPEN_CATEGORIES` (FND-3774).
    """
    return isinstance(exc, AppError) and exc.category in _V3_35_FAIL_OPEN_CATEGORIES


#: The log twin of the notice below, with the callable and the value the caller
#: passed. %-style rather than an f-string so both stay log fields.
_ENFORCE_KEYWORD_LOG = (
    "%s(enforce=%s) is deprecated; use mode=PreflightGateMode.HARD or "
    "mode=PreflightGateMode.SOFT instead — will be removed in v%s."
)


def _mode_from_deprecated_enforce(
    *,
    callable_name: str,
    mode: PreflightGateMode | None,
    enforce: bool | None,
    default: PreflightGateMode | None,
) -> PreflightGateMode:
    """Resolve a gate posture from ``mode``, or from the deprecated ``enforce``.

    #3685 replaced the ``enforce: bool`` keyword on :func:`log_gate_posture` and
    :func:`build_preflight_gate_activity` with ``mode: PreflightGateMode``. The
    enum is the right shape — a posture is a categorical, and a bool could not
    have carried ``FRAME_LOST`` handling — but on ``log_gate_posture`` ``enforce``
    was *keyword-required*, so every existing caller passed it and every one of
    them now raises ``TypeError``. That is the same undeprecated break as the
    renamed names, in a shape a name-level diff does not see.

    ``default`` is the posture for a caller that passed neither, or ``None`` to
    keep the keyword required. Passing both is a ``TypeError`` rather than a
    precedence rule: the two could disagree, and silently picking a winner would
    hide a half-finished migration.

    The notice is written **inline** rather than built into a local and passed by
    name, because conformance rule ``B002`` reads ``warnings.warn``'s first
    argument statically — a variable there reads as an empty notice and a
    compliant deprecation is reported as naming neither a replacement nor a
    removal version.
    """
    if enforce is None:
        if mode is not None:
            return mode
        if default is not None:
            return default
        # conformance: ignore[E012] Python calling-convention error, not a domain failure; the interpreter itself raises TypeError for a missing required keyword, and tests/unit/execution/test_preflight_gate_deprecations.py:228 asserts it
        raise TypeError(f"{callable_name}() missing required keyword argument: 'mode'")
    if mode is not None:
        # conformance: ignore[E012] Python calling-convention error, not a domain failure; passing two mutually exclusive keywords is a signature misuse, and tests/unit/execution/test_preflight_gate_deprecations.py:218 asserts TypeError
        raise TypeError(
            f"{callable_name}() received both 'mode' and the deprecated 'enforce'; "
            "pass 'mode' alone."
        )
    warnings.warn(
        f"{callable_name}'s enforce= is deprecated; use "
        "mode=PreflightGateMode.HARD or mode=PreflightGateMode.SOFT instead — "
        "will be removed in v3.40.0. A posture is a categorical, and a bool "
        "cannot carry the classifications the gate added since.",
        DeprecationWarning,
        stacklevel=3,
    )
    logger.warning(
        _ENFORCE_KEYWORD_LOG, callable_name, enforce, DEPRECATED_FAIL_OPEN_REMOVED_IN
    )
    return PreflightGateMode.HARD if enforce else PreflightGateMode.SOFT


# Module-level constants cannot carry ``@deprecated`` (it decorates a def or a
# class), and they are not enum members, so neither machine-readable marker
# applies. PEP 562 module ``__getattr__`` is the remaining vehicle: it fires on
# *access*, so an app that never touches one pays nothing, and the warning names
# the caller's own line rather than this module's import. The notice text is
# still subject to B002/B003 — the f-string's constant parts carry both the
# migration target and the removal version.
_DEPRECATED_CONSTANTS: dict[str, _deprecation.DeprecatedName] = {
    "_GATE_BROKEN_CATEGORIES": (
        "DEPRECATED_FAIL_OPEN_CATEGORIES",
        "the gate's fail-open set (RATE_LIMITED, which this alias still holds, left it in FND-3774)",
    ),
    "CLASSIFICATION_VERDICT": (
        "PreflightClassification.VERDICT",
        "the enum member carrying the same wire value",
    ),
    # The re-exports of ``handler._preflight_outcome`` (FND-4122). Each value is
    # one complete notice string, not a ``(replacement, why)`` tuple: the
    # factory's ``remove_in`` below is the older aliases' 3.40.0, and a
    # self-contained notice carries its own removal version, which
    # ``gen-deprecations`` keeps as written. The four names apps still use
    # stay until v4.0.0: the two category sets point at their public home,
    # ``preflight.policy``, which first ships in 3.64.0, and
    # ``_primary_failure`` and ``_attributed_check`` are the gate's attribution
    # rule, which an app has no reason to call: its test asserts on its own
    # handler output instead. The other 24 have no users and go in 3.65.0.
    "_CLIENT_FAULT_CATEGORIES": (
        "_CLIENT_FAULT_CATEGORIES is deprecated; use "
        "application_sdk.handler._preflight_outcome._CLIENT_FAULT_CATEGORIES instead — its home since "
        "FND-3280. Will be removed in v3.65.0."
    ),
    "_INTERACTIVE_ROW_IS_LOUD": (
        "_INTERACTIVE_ROW_IS_LOUD is deprecated; use "
        "application_sdk.handler._preflight_outcome._INTERACTIVE_ROW_IS_LOUD instead — its home since "
        "FND-3280. Will be removed in v3.65.0."
    ),
    "_LOG_ROW_IS_ONLY_CHANNEL": (
        "_LOG_ROW_IS_ONLY_CHANNEL is deprecated; use "
        "application_sdk.handler._preflight_outcome._LOG_ROW_IS_ONLY_CHANNEL instead — its home since "
        "FND-3280. Will be removed in v3.65.0."
    ),
    "EMPTY_CHECK_MATRIX": (
        "EMPTY_CHECK_MATRIX is deprecated; use "
        "application_sdk.handler._preflight_outcome.EMPTY_CHECK_MATRIX instead — its home since "
        "FND-3280. Will be removed in v3.65.0."
    ),
    "FAILURE_AUDIENCE_KEY": (
        "FAILURE_AUDIENCE_KEY is deprecated; use "
        "application_sdk.handler._preflight_outcome.FAILURE_AUDIENCE_KEY instead — its home since "
        "FND-3280. Will be removed in v3.65.0."
    ),
    "FAILURE_CHECK_KEY": (
        "FAILURE_CHECK_KEY is deprecated; use "
        "application_sdk.handler._preflight_outcome.FAILURE_CHECK_KEY instead — its home since "
        "FND-3280. Will be removed in v3.65.0."
    ),
    "FAILURE_MESSAGE_KEY": (
        "FAILURE_MESSAGE_KEY is deprecated; use "
        "application_sdk.handler._preflight_outcome.FAILURE_MESSAGE_KEY instead — its home since "
        "FND-3280. Will be removed in v3.65.0."
    ),
    "FAILURE_SUGGESTED_ACTION_KEY": (
        "FAILURE_SUGGESTED_ACTION_KEY is deprecated; use "
        "application_sdk.handler._preflight_outcome.FAILURE_SUGGESTED_ACTION_KEY instead — its home since "
        "FND-3280. Will be removed in v3.65.0."
    ),
    "GATE_BLOCKING_CATEGORIES": (
        "GATE_BLOCKING_CATEGORIES is deprecated; use "
        "application_sdk.preflight.policy.BLOCKING instead — the gate's published "
        "category policy (FND-4100). Will be removed in v4.0.0."
    ),
    "GATE_RETRIED_CATEGORIES": (
        "GATE_RETRIED_CATEGORIES is deprecated; use "
        "application_sdk.preflight.policy.RETRIED instead — the gate's published "
        "category policy (FND-4100). Will be removed in v4.0.0."
    ),
    "INTERACTIVE_RAISE_OUTCOMES": (
        "INTERACTIVE_RAISE_OUTCOMES is deprecated; use "
        "application_sdk.handler._preflight_outcome.INTERACTIVE_RAISE_OUTCOMES instead — its home since "
        "FND-3280. Will be removed in v3.65.0."
    ),
    "PREFLIGHT_FALLBACK_CODE": (
        "PREFLIGHT_FALLBACK_CODE is deprecated; use "
        "application_sdk.handler._preflight_outcome.PREFLIGHT_FALLBACK_CODE instead — its home since "
        "FND-3280. Will be removed in v3.65.0."
    ),
    "PreflightRowOutcome": (
        "PreflightRowOutcome is deprecated; use "
        "application_sdk.handler._preflight_outcome.PreflightRowOutcome instead — its home since "
        "FND-3280. Will be removed in v3.65.0."
    ),
    "PreflightSurface": (
        "PreflightSurface is deprecated; use "
        "application_sdk.handler._preflight_outcome.PreflightSurface instead — its home since "
        "FND-3280. Will be removed in v3.65.0."
    ),
    "_attributed_check": (
        "_attributed_check is deprecated; assert on your handler's own PreflightOutput "
        "instead — which check and error the gate blames is the gate's rule, "
        "tested in the SDK, and nothing public replaces it. Will be removed in "
        "v4.0.0."
    ),
    "_check_matrix_json": (
        "_check_matrix_json is deprecated; use "
        "application_sdk.handler._preflight_outcome._check_matrix_json instead — its home since "
        "FND-3280. Will be removed in v3.65.0."
    ),
    "_failure_fields": (
        "_failure_fields is deprecated; use "
        "application_sdk.handler._preflight_outcome._failure_fields instead — its home since "
        "FND-3280. Will be removed in v3.65.0."
    ),
    "_fallback_failure": (
        "_fallback_failure is deprecated; use "
        "application_sdk.handler._preflight_outcome._fallback_failure instead — its home since "
        "FND-3280. Will be removed in v3.65.0."
    ),
    "_fallback_message": (
        "_fallback_message is deprecated; use "
        "application_sdk.handler._preflight_outcome._fallback_message instead — its home since "
        "FND-3280. Will be removed in v3.65.0."
    ),
    "_is_client_fault": (
        "_is_client_fault is deprecated; use "
        "application_sdk.handler._preflight_outcome._is_client_fault instead — its home since "
        "FND-3280. Will be removed in v3.65.0."
    ),
    "_log_row_is_only_channel": (
        "_log_row_is_only_channel is deprecated; use "
        "application_sdk.handler._preflight_outcome._log_row_is_only_channel instead — its home since "
        "FND-3280. Will be removed in v3.65.0."
    ),
    "_primary_failure": (
        "_primary_failure is deprecated; assert on your handler's own PreflightOutput "
        "instead — which check and error the gate blames is the gate's rule, "
        "tested in the SDK, and nothing public replaces it. Will be removed in "
        "v4.0.0."
    ),
    "_proceeded_failure": (
        "_proceeded_failure is deprecated; use "
        "application_sdk.handler._preflight_outcome._proceeded_failure instead — its home since "
        "FND-3280. Will be removed in v3.65.0."
    ),
    "_stamped": (
        "_stamped is deprecated; use "
        "application_sdk.handler._preflight_outcome._stamped instead — its home since "
        "FND-3280. Will be removed in v3.65.0."
    ),
    "emit_preflight_check_outcome": (
        "emit_preflight_check_outcome is deprecated; use "
        "application_sdk.handler._preflight_outcome.emit_preflight_check_outcome instead — its home since "
        "FND-3280. Will be removed in v3.65.0."
    ),
    "emit_preflight_crash_outcome": (
        "emit_preflight_crash_outcome is deprecated; use "
        "application_sdk.handler._preflight_outcome.emit_preflight_crash_outcome instead — its home since "
        "FND-3280. Will be removed in v3.65.0."
    ),
    "rows_outside_tiers": (
        "rows_outside_tiers is deprecated; use "
        "application_sdk.handler._preflight_outcome.rows_outside_tiers instead — its home since "
        "FND-3280. Will be removed in v3.65.0."
    ),
    "warn_if_partial": (
        "warn_if_partial is deprecated; use "
        "application_sdk.handler._preflight_outcome.warn_if_partial instead — its home since "
        "FND-3280. Will be removed in v3.65.0."
    ),
}


#: name -> (defining module, attribute) for the deprecated re-exports above.
#: ``__getattr__`` fetches each from its home, so a patch or an ``isinstance``
#: check sees the one object, not a copy. The symbol gate reads this map too, to
#: follow each name to its definition.
_LAZY: dict[str, tuple[str, str]] = {
    "_CLIENT_FAULT_CATEGORIES": (
        "application_sdk.handler._preflight_outcome",
        "_CLIENT_FAULT_CATEGORIES",
    ),
    "_INTERACTIVE_ROW_IS_LOUD": (
        "application_sdk.handler._preflight_outcome",
        "_INTERACTIVE_ROW_IS_LOUD",
    ),
    "_LOG_ROW_IS_ONLY_CHANNEL": (
        "application_sdk.handler._preflight_outcome",
        "_LOG_ROW_IS_ONLY_CHANNEL",
    ),
    "EMPTY_CHECK_MATRIX": (
        "application_sdk.handler._preflight_outcome",
        "EMPTY_CHECK_MATRIX",
    ),
    "FAILURE_AUDIENCE_KEY": (
        "application_sdk.handler._preflight_outcome",
        "FAILURE_AUDIENCE_KEY",
    ),
    "FAILURE_CHECK_KEY": (
        "application_sdk.handler._preflight_outcome",
        "FAILURE_CHECK_KEY",
    ),
    "FAILURE_MESSAGE_KEY": (
        "application_sdk.handler._preflight_outcome",
        "FAILURE_MESSAGE_KEY",
    ),
    "FAILURE_SUGGESTED_ACTION_KEY": (
        "application_sdk.handler._preflight_outcome",
        "FAILURE_SUGGESTED_ACTION_KEY",
    ),
    "GATE_BLOCKING_CATEGORIES": ("application_sdk.preflight.policy", "BLOCKING"),
    "GATE_RETRIED_CATEGORIES": ("application_sdk.preflight.policy", "RETRIED"),
    "INTERACTIVE_RAISE_OUTCOMES": (
        "application_sdk.handler._preflight_outcome",
        "INTERACTIVE_RAISE_OUTCOMES",
    ),
    "PREFLIGHT_FALLBACK_CODE": (
        "application_sdk.handler._preflight_outcome",
        "PREFLIGHT_FALLBACK_CODE",
    ),
    "PreflightRowOutcome": (
        "application_sdk.handler._preflight_outcome",
        "PreflightRowOutcome",
    ),
    "PreflightSurface": (
        "application_sdk.handler._preflight_outcome",
        "PreflightSurface",
    ),
    "_attributed_check": (
        "application_sdk.handler._preflight_outcome",
        "_attributed_check",
    ),
    "_check_matrix_json": (
        "application_sdk.handler._preflight_outcome",
        "_check_matrix_json",
    ),
    "_failure_fields": (
        "application_sdk.handler._preflight_outcome",
        "_failure_fields",
    ),
    "_fallback_failure": (
        "application_sdk.handler._preflight_outcome",
        "_fallback_failure",
    ),
    "_fallback_message": (
        "application_sdk.handler._preflight_outcome",
        "_fallback_message",
    ),
    "_is_client_fault": (
        "application_sdk.handler._preflight_outcome",
        "_is_client_fault",
    ),
    "_log_row_is_only_channel": (
        "application_sdk.handler._preflight_outcome",
        "_log_row_is_only_channel",
    ),
    "_primary_failure": (
        "application_sdk.handler._preflight_outcome",
        "_primary_failure",
    ),
    "_proceeded_failure": (
        "application_sdk.handler._preflight_outcome",
        "_proceeded_failure",
    ),
    "_stamped": ("application_sdk.handler._preflight_outcome", "_stamped"),
    "emit_preflight_check_outcome": (
        "application_sdk.handler._preflight_outcome",
        "emit_preflight_check_outcome",
    ),
    "emit_preflight_crash_outcome": (
        "application_sdk.handler._preflight_outcome",
        "emit_preflight_crash_outcome",
    ),
    "rows_outside_tiers": (
        "application_sdk.handler._preflight_outcome",
        "rows_outside_tiers",
    ),
    "warn_if_partial": (
        "application_sdk.handler._preflight_outcome",
        "warn_if_partial",
    ),
}

_resolve_lazy = _deprecation.lazy_resolver(_LAZY)


def _deprecated_constant_value(name: str) -> object:
    """The live value behind a deprecated constant alias."""
    if name in _LAZY:
        return _resolve_lazy(name)
    if name == "_GATE_BROKEN_CATEGORIES":
        return _V3_35_FAIL_OPEN_CATEGORIES
    # CLASSIFICATION_VERDICT: the one other tuple entry in the table.
    return PreflightClassification.VERDICT.value


if TYPE_CHECKING:
    # PEP 562's ``__getattr__`` can only be typed ``-> object``, and that is all
    # a type checker infers for every name it serves. The erasure is not
    # cosmetic: ``category not in _GATE_BROKEN_CATEGORIES`` becomes
    # "Operator not in not supported for object" and a consumer's pyright hook
    # fails on code that runs correctly. That turns the deprecation window into
    # the same hard break the shim exists to prevent — the alias resolves, warns,
    # and returns the right value, yet the repo still cannot merge the upgrade.
    #
    # Declaring the names here restores their real types for static analysis
    # only. These statements never execute, so every runtime access still misses
    # the module globals, still reaches ``__getattr__``, and still warns.
    _GATE_BROKEN_CATEGORIES: frozenset[FailureCategory]
    CLASSIFICATION_VERDICT: str

    # A type-checking import, so each re-export keeps its real type (a class,
    # an enum or a function, not just ``object``). It binds nothing at runtime.
    from application_sdk.handler._preflight_outcome import (
        _CLIENT_FAULT_CATEGORIES as _CLIENT_FAULT_CATEGORIES,
    )
    from application_sdk.handler._preflight_outcome import (
        _INTERACTIVE_ROW_IS_LOUD as _INTERACTIVE_ROW_IS_LOUD,
    )
    from application_sdk.handler._preflight_outcome import (
        _LOG_ROW_IS_ONLY_CHANNEL as _LOG_ROW_IS_ONLY_CHANNEL,
    )
    from application_sdk.handler._preflight_outcome import (
        EMPTY_CHECK_MATRIX as EMPTY_CHECK_MATRIX,
    )
    from application_sdk.handler._preflight_outcome import (
        FAILURE_AUDIENCE_KEY as FAILURE_AUDIENCE_KEY,
    )
    from application_sdk.handler._preflight_outcome import (
        FAILURE_CHECK_KEY as FAILURE_CHECK_KEY,
    )
    from application_sdk.handler._preflight_outcome import (
        FAILURE_MESSAGE_KEY as FAILURE_MESSAGE_KEY,
    )
    from application_sdk.handler._preflight_outcome import (
        FAILURE_SUGGESTED_ACTION_KEY as FAILURE_SUGGESTED_ACTION_KEY,
    )
    from application_sdk.handler._preflight_outcome import (
        GATE_BLOCKING_CATEGORIES as GATE_BLOCKING_CATEGORIES,
    )
    from application_sdk.handler._preflight_outcome import (
        GATE_RETRIED_CATEGORIES as GATE_RETRIED_CATEGORIES,
    )
    from application_sdk.handler._preflight_outcome import (
        INTERACTIVE_RAISE_OUTCOMES as INTERACTIVE_RAISE_OUTCOMES,
    )
    from application_sdk.handler._preflight_outcome import (
        PREFLIGHT_FALLBACK_CODE as PREFLIGHT_FALLBACK_CODE,
    )
    from application_sdk.handler._preflight_outcome import (
        PreflightRowOutcome as PreflightRowOutcome,
    )
    from application_sdk.handler._preflight_outcome import (
        PreflightSurface as PreflightSurface,
    )
    from application_sdk.handler._preflight_outcome import (
        _attributed_check as _attributed_check,
    )
    from application_sdk.handler._preflight_outcome import (
        _check_matrix_json as _check_matrix_json,
    )
    from application_sdk.handler._preflight_outcome import (
        _failure_fields as _failure_fields,
    )
    from application_sdk.handler._preflight_outcome import (
        _fallback_failure as _fallback_failure,
    )
    from application_sdk.handler._preflight_outcome import (
        _fallback_message as _fallback_message,
    )
    from application_sdk.handler._preflight_outcome import (
        _is_client_fault as _is_client_fault,
    )
    from application_sdk.handler._preflight_outcome import (
        _log_row_is_only_channel as _log_row_is_only_channel,
    )
    from application_sdk.handler._preflight_outcome import (
        _primary_failure as _primary_failure,
    )
    from application_sdk.handler._preflight_outcome import (
        _proceeded_failure as _proceeded_failure,
    )
    from application_sdk.handler._preflight_outcome import (
        _stamped as _stamped,
    )
    from application_sdk.handler._preflight_outcome import (
        emit_preflight_check_outcome as emit_preflight_check_outcome,
    )
    from application_sdk.handler._preflight_outcome import (
        emit_preflight_crash_outcome as emit_preflight_crash_outcome,
    )
    from application_sdk.handler._preflight_outcome import (
        rows_outside_tiers as rows_outside_tiers,
    )
    from application_sdk.handler._preflight_outcome import (
        warn_if_partial as warn_if_partial,
    )


__getattr__ = _deprecation.deprecated_module_getattr(
    __name__,
    _DEPRECATED_CONSTANTS,
    remove_in="3.40.0",
    resolve=_deprecated_constant_value,
)
