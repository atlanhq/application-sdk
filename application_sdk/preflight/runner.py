"""The preflight runner: one way to run an app's handler checks, for every surface.

A surface (the Temporal gate, HTTP ``/check`` on the worker and on the API
host, and SDR test-connection) hands :func:`run_preflight` a transport, a
budget and its own steps. The runner owns what must behave the same on every surface:

- **Budget.** Credential resolution runs under the budget, the handler is told
  what is left (less any platform check's reserve), and the handler call is
  waited on with ``asyncio.wait`` for exactly that long and abandoned at the
  deadline, never awaited past it. A probe parked in a thread keeps running
  after the abandon; the per-app offload cap and the
  ``offload.stranded_threads`` gauge (:mod:`application_sdk._runtime.offload`)
  contain it, so the runner keeps no ledger of its own.
- **Cancellation.** Cancelling the caller cancels the handler's probe too
  (FND-5716), so a retry never starts a second probe beside a live one.
- **Tier filter.** A row outside the requested tiers is no verdict about them.
- **Typed output.** A handler that returns anything but a
  :class:`~application_sdk.handler.contracts.PreflightOutput` has given no
  verdict; the runner reports it as the handler's own fault.
- **Row text.** Free text on the handler's rows (``PreflightCheck.message``,
  ``PreflightOutput.message``, the typed errors' ``message``,
  ``suggested_action`` and ``cause_repr``, often a handler's ``str(exc)``) is
  pattern-redacted and length-capped at the runner's boundary. The value of
  every secret-named credential the run resolved is masked too: one of
  :data:`_MIN_MASKED_SECRET_LEN` characters or more wherever it appears, a
  shorter one wherever it stands as a token of its own (masking a one-letter
  password inside every word would destroy the message).
- **Platform checks.** Checks the platform adds after the handler's verdict
  append their own rows. Each surface registers its own: the worker surfaces
  an object-store check (``storage/preflight.py``), SDR its secret-store row
  too, and the API host none, since it has no app object store.

What differs between surfaces comes in as plugins, so the runner holds no
surface code: a :class:`CredentialSource` (the gate and SDR read the worker's
secret store, HTTP and the host take the request's own credentials), the
platform checks, and the :class:`~application_sdk.handler.context.AppIdentity`
the run is for. Nothing here reads the process's own app name, id or version.

The runner collects facts and decides nothing. Whether a verdict blocks,
proceeds or defers is :func:`application_sdk.preflight.policy.gate_action`'s
decision, made by the surface from the :data:`PreflightRun` this returns. Steps
that only one surface has (the gate's unidentifiable-connection block and its
one-workflow-per-connection lookup) come in as ``surface_steps``.

Nothing here imports Temporal, storage or worker code, so the api distribution
can import it.
"""

from __future__ import annotations

import asyncio
import re
import time
from collections.abc import Awaitable, Callable, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from typing import Protocol

from application_sdk.errors.base import is_secret_name, redact_and_cap
from application_sdk.errors.leaves import AppTimeoutError, InternalError
from application_sdk.errors.wire import FailureDetails
from application_sdk.handler._warmup import (
    _abandon,
    clamp_declared_int,
    rows_outside_tiers,
)
from application_sdk.handler.context import (
    AppIdentity,
    HandlerContext,
    bind_invocation_context,
)
from application_sdk.handler.contracts import (
    CheckTier,
    HandlerCredential,
    PreflightCheck,
    PreflightInput,
    PreflightOutput,
)
from application_sdk.preflight.transport import PreflightTransport

__all__ = [
    "CHECK_BUDGET_MAX_SECONDS",
    "CHECK_BUDGET_MIN_SECONDS",
    "MIN_HANDLER_SECONDS",
    "CredentialSource",
    "ContextBinder",
    "CredentialsFailed",
    "HandlerRaised",
    "OutsideTiers",
    "PlatformCheck",
    "PreflightRun",
    "RequestCredentials",
    "ResolvedCredentials",
    "RunBudget",
    "SurfaceStep",
    "TimedOut",
    "Verdict",
    "check_budget_seconds",
    "redact_rows",
    "run_preflight",
]

#: Floor on what is left for the handler after credential resolution. Below
#: this there is no point calling the handler: resolution has eaten the
#: budget, which is a plumbing problem, not evidence about the source. Without
#: the floor a slow vault would hand the handler a sliver of budget, the
#: handler would time out, and the result would blame the source for the
#: secret store being slow.
MIN_HANDLER_SECONDS = 1.0

#: The interactive surfaces' budget (HTTP ``/check`` on the worker and the
#: API host, SDR test-connection) is the request's own
#: ``PreflightInput.timeout_seconds`` (60 when omitted), clamped to the gate's
#: range: at least 5s, so a run always leaves the handler time to answer, and at
#: most 300s, so a caller cannot hold a check open longer than the slowest
#: budget the gate allows. A handler still running at the budget is abandoned
#: and reported as TIMEOUT. The gate keeps its own budget
#: (``App.preflight_posture.gate_timeout_seconds``).
CHECK_BUDGET_MIN_SECONDS = 5
CHECK_BUDGET_MAX_SECONDS = 300


def check_budget_seconds(requested: object) -> int:
    """An interactive run's budget, from the request's ``timeout_seconds``.

    Clamped into ``[CHECK_BUDGET_MIN_SECONDS, CHECK_BUDGET_MAX_SECONDS]``; a
    value that is not a number reads as the contract's default. Never raises.
    """
    budget, _ = clamp_declared_int(
        requested,
        low=CHECK_BUDGET_MIN_SECONDS,
        high=CHECK_BUDGET_MAX_SECONDS,
        default=PreflightInput.model_fields["timeout_seconds"].default,
        unit="s",
    )
    return budget


#: Shortest secret value masked wherever its text appears in a row. A shorter
#: one is masked only where it stands as a token of its own: masked as a
#: substring, a one-letter password would mask that letter in every word.
_MIN_MASKED_SECRET_LEN = 4
_MASK = "***"


def _min_handler_seconds(budget_seconds: float) -> float:
    """The floor, capped at half the budget.

    The floor exists to reject a *sliver* of remaining budget. It must never
    exceed half of what was granted, or it would reject budgets it was meant to
    accept and turn every run into a fail-open.
    """
    return min(MIN_HANDLER_SECONDS, budget_seconds / 2)


def _deadline_reached(elapsed: float, deadline: float) -> bool:
    """Whether ``elapsed`` reached ``deadline`` as the event loop sees it.

    asyncio fires a timer up to one clock resolution early, so a ``wait_for``
    that expired on the loop's clock can read a hair short on a fresh
    ``time.monotonic()`` reading. On Windows that resolution is about 15 ms,
    enough to misreport a budget the loop did spend as a socket timeout.
    """
    return elapsed >= deadline - time.get_clock_info("monotonic").resolution


@dataclass(frozen=True)
class RunBudget:
    """The run's whole budget, and the clock it is measured on.

    ``started`` is a reading of ``clock`` taken when the surface began the run,
    so the surface's own steps spend the same budget the handler does.
    """

    seconds: float
    started: float
    clock: Callable[[], float] = time.monotonic

    def elapsed(self) -> float:
        return self.clock() - self.started

    def remaining(self) -> float:
        return self.seconds - self.elapsed()


@dataclass(frozen=True)
class ResolvedCredentials:
    """The credentials one run hands the handler.

    ``credentials`` is the single-triple list every surface has had;
    ``by_name`` is the named groups an app with ``credential_ref_fields``
    reads instead (the gate fills it; the other surfaces leave it empty).
    """

    credentials: list[HandlerCredential] = field(default_factory=list)
    by_name: dict[str, list[HandlerCredential]] = field(default_factory=dict)

    def all(self) -> list[HandlerCredential]:
        """Every credential, the list then each named group.

        What the invocation context carries and what row redaction masks, so
        a secret in any group is masked, not only the ones in the list.
        """
        return [
            *self.credentials,
            *(c for group in self.by_name.values() for c in group),
        ]


class CredentialSource(Protocol):
    """Where one surface's credentials come from. One per surface.

    The runner awaits :meth:`resolve` under the run's budget, less the
    handler's floor, so a slow store ends the run as the surface's own fault
    and not the source's. A raise is reported as :class:`CredentialsFailed`;
    the surface decides what it means.
    """

    async def resolve(self) -> ResolvedCredentials: ...


class RequestCredentials:
    """The credentials a request carried, already resolved.

    The source for HTTP ``/check`` on the worker and on the API host. The host
    has no secret store, so a request's own credentials are all it has.
    """

    def __init__(
        self,
        credentials: Sequence[HandlerCredential],
        by_name: dict[str, list[HandlerCredential]] | None = None,
    ) -> None:
        self._resolved = ResolvedCredentials(
            credentials=list(credentials), by_name=dict(by_name or {})
        )

    async def resolve(self) -> ResolvedCredentials:
        return self._resolved


ContextBinder = Callable[
    [list[HandlerCredential]], AbstractContextManager[HandlerContext]
]
"""Binds the ``HandlerContext`` the handler call runs in, given its credentials.

The default is :func:`~application_sdk.handler.context.bind_invocation_context`
for the run's app. HTTP passes its own, so the handler sees the request's id and
the route's secret store (none on the API host), as every other route's
handler does.
"""


class SurfaceStep(Protocol):
    """A step one surface runs before the handler, in the run's budget.

    Returns to let the run go on. To stop it, the step records its own outcome
    and raises; the runner does not catch it.
    """

    def __call__(self, budget: RunBudget, /) -> Awaitable[None]: ...


class PlatformCheck(Protocol):
    """A check the platform adds to the handler's verdict, as rows of its own."""

    def reserve_seconds(self, remaining: float) -> float:
        """Seconds to hold back from the handler's advertised budget, given
        what is left of the run's budget once credentials resolved."""
        ...

    async def append(self, result: PreflightOutput, budget: RunBudget) -> bool:
        """Append this check's rows to *result* in what is left of *budget*.

        Returns ``True`` when a row failed and the check downgraded the
        verdict. Never raises: a check that cannot run says so in a row.
        """
        ...


@dataclass(frozen=True)
class Verdict:
    """The handler answered with a typed verdict about the requested tiers.

    ``output`` carries the redacted handler rows and every platform row.
    ``platform_failed`` is ``True`` when a platform check failed and
    downgraded the verdict.
    """

    output: PreflightOutput
    handler_budget: int
    platform_failed: bool = False


@dataclass(frozen=True)
class HandlerRaised:
    """The handler raised, or returned something that is not a verdict.

    ``exc`` is what it raised; for a non-``PreflightOutput`` return it is an
    :class:`~application_sdk.errors.leaves.InternalError` naming the type.
    Either is the handler's statement (or fault), never the surface's plumbing.
    """

    exc: Exception
    handler_budget: int


@dataclass(frozen=True)
class TimedOut:
    """The handler did not answer within its budget; the call was abandoned."""

    exc: AppTimeoutError
    handler_budget: int


@dataclass(frozen=True)
class OutsideTiers:
    """The handler returned rows outside the requested tiers.

    No verdict about those tiers. ``exc`` is the internal error that says so;
    the surface decides what that means for the run.
    """

    names: list[str]
    exc: InternalError
    output: PreflightOutput
    handler_budget: int


@dataclass(frozen=True)
class CredentialsFailed:
    """Credential resolution raised before the handler was called.

    ``deadline_reached`` is ``True`` when resolution spent the time it was
    allowed (the budget less the handler's floor). The surface decides which
    failures are a provable credential absence and which are plumbing.
    """

    exc: Exception
    deadline_reached: bool


PreflightRun = Verdict | HandlerRaised | TimedOut | OutsideTiers | CredentialsFailed
"""What one run found. The surface decides what each means for its caller."""


def _secret_values(credentials: Sequence[HandlerCredential]) -> list[str]:
    """Values of secret-named credentials, longest first.

    A value made only of the mask's own character is left out: masking it
    would rewrite the masks already in the text, and it carries nothing a
    reader could use.
    """
    values = {
        c.value
        for c in credentials
        if is_secret_name(c.key) and c.value.strip(_MASK[0])
    }
    return sorted(values, key=len, reverse=True)


def _mask(text: str, secrets: Sequence[str]) -> str:
    for secret in secrets:
        if len(secret) >= _MIN_MASKED_SECRET_LEN:
            text = text.replace(secret, _MASK)
        else:
            text = re.sub(rf"(?<!\w){re.escape(secret)}(?!\w)", _MASK, text)
    return text


def _redact_text(text: str, secrets: Sequence[str]) -> str:
    """The literal secret mask, then pattern redaction and the length cap.

    Masking comes first: the cap keeps the text's head and tail, so a secret
    that straddles the cut would leave a fragment the mask can no longer match.
    """
    return redact_and_cap(_mask(text, secrets)) if text else text


def _mask_details(details: FailureDetails, secrets: Sequence[str]) -> FailureDetails:
    """*details* with its free text capped and every literal secret masked.

    ``FailureDetails`` pattern-redacts its own ``message`` and
    ``suggested_action`` but does not cap them, and a pattern cannot see a
    bare password, which only the resolved credentials name. Returns *details*
    itself when nothing changed.
    """
    update = {
        name: masked
        for name in ("message", "suggested_action", "cause_repr")
        if isinstance(value := getattr(details, name), str)
        and (masked := _redact_text(value, secrets)) != value
    }
    return details.model_copy(update=update) if update else details


def _redact_row(check: PreflightCheck, secrets: Sequence[str]) -> PreflightCheck:
    update: dict[str, object] = {}
    message = _redact_text(check.message, secrets)
    if message != check.message:
        update["message"] = message
    if check.error is not None:
        error = _mask_details(check.error, secrets)
        if error is not check.error:
            update["error"] = error
    return check.model_copy(update=update) if update else check


def redact_rows(
    result: PreflightOutput, credentials: Sequence[HandlerCredential] = ()
) -> PreflightOutput:
    """Redact the handler-authored text on *result*, in place, and return it.

    Pattern-redacts and caps every free-text field on the rows and their typed
    errors, and masks the value of every secret-named credential in
    *credentials* across all of it (see :func:`_mask` for how a short value is
    matched). Idempotent.
    """
    secrets = _secret_values(credentials)
    result.message = _redact_text(result.message, secrets)
    result.checks = [_redact_row(check, secrets) for check in result.checks]
    if result.error is not None:
        result.error = _mask_details(result.error, secrets)
    return result


def _untyped_output(result: object, app_name: str) -> InternalError:
    return InternalError(
        message=(
            f"Preflight handler returned {type(result).__name__}, not a PreflightOutput"
        ),
        app_name=app_name,
        retryable=False,
        component="preflight_handler",
    )


def _outside_tiers_error(names: list[str], app_name: str) -> InternalError:
    return InternalError(
        message=(
            "Preflight handler returned checks outside the requested tiers: "
            f"{', '.join(sorted(names))}"
        ),
        app_name=app_name,
        retryable=False,
        component="preflight_handler",
    )


async def _call_within(
    transport: PreflightTransport, preflight_input: PreflightInput, seconds: int
) -> tuple[bool, object]:
    """Call the handler and wait at most *seconds* for it.

    Returns ``(True, result)`` when it answered, ``(False, None)`` when it did
    not. Raises what the handler raised.

    Deliberately not ``asyncio.wait_for``: it cancels the handler and then
    *awaits* it, so a handler that swallows ``CancelledError`` either returns
    a value (``wait_for`` hands it back and the budget is never enforced) or
    keeps running past the caller's own deadline. Waiting on the task instead
    lets the run classify *at* the deadline, whatever the handler does.
    """
    check = asyncio.ensure_future(transport.preflight_check(preflight_input))
    try:
        done, _ = await asyncio.wait({check}, timeout=seconds)
    except asyncio.CancelledError:
        # The caller itself was cancelled (a workflow cancel, a heartbeat
        # timeout, a worker shutdown, a client gone). asyncio.wait never
        # cancels what it waits on, so without this the handler's probe of
        # the source runs on in the background and the next attempt starts a
        # second one beside it. Same rule as bounded_warmup_probe.
        _abandon(check)
        raise
    if done:
        return True, check.result()
    # Ask it to stop, but never await it: an uncooperative handler must not be
    # able to hold the caller open. cancel() still cannot interrupt a probe
    # parked in a thread; that thread runs on until it returns, contained by
    # the per-app offload cap. _abandon also consumes any exception it later
    # raises, which asyncio would otherwise log on GC.
    _abandon(check)
    return False, None


async def run_preflight(
    transport: PreflightTransport,
    *,
    app: AppIdentity,
    budget: RunBudget,
    tiers: frozenset[CheckTier],
    credentials: CredentialSource,
    build_input: Callable[[ResolvedCredentials, int], PreflightInput],
    surface_steps: Sequence[SurfaceStep] = (),
    platform_checks: Sequence[PlatformCheck] = (),
    bind_context: ContextBinder | None = None,
) -> PreflightRun:
    """Run the handler's preflight checks once, in *budget*, and report what happened.

    In order:

    1. Each of ``surface_steps``, in the run's budget. A step that stops the
       run raises, and that raise leaves this function unchanged.
    2. ``credentials.resolve()``, waited on until the budget less the
       handler's floor (:func:`_min_handler_seconds`), measured from the run's
       start, so the steps' time counts. A raise, or no time left, is
       :class:`CredentialsFailed`.
    3. ``build_input(resolved, handler_budget)``, where ``handler_budget`` is
       what is left, less every platform check's reserve, floored to whole
       seconds and at least 1.
    4. The handler call through *transport*, bound to a per-invocation
       ``HandlerContext`` for *app* that carries every resolved credential
       (bound by ``bind_context`` when the surface passes one), and waited on for ``handler_budget`` seconds. A raise is
       :class:`HandlerRaised`, an overrun :class:`TimedOut`.
    5. The typed-output check, then row redaction, then the tier filter
       (:class:`OutsideTiers`).
    6. Each of ``platform_checks``, appending its rows.

    Cancelling the caller cancels the handler's call. Never decides what the
    run does next.
    """
    for step in surface_steps:
        await step(budget)

    # Measured from the run's start, so time the surface steps spent comes out
    # of it: a slow step must not stretch the run past its budget.
    resolution_deadline = budget.seconds - _min_handler_seconds(budget.seconds)
    resolution_left = resolution_deadline - budget.elapsed()
    if resolution_left <= 0:
        return CredentialsFailed(
            exc=TimeoutError(
                "The surface's own steps spent the time credential resolution "
                "was allowed"
            ),
            deadline_reached=True,
        )
    try:
        resolved = await asyncio.wait_for(
            credentials.resolve(), timeout=resolution_left
        )
    # conformance: ignore[E004] not swallowed: returned as a typed CredentialsFailed the surface attributes
    except Exception as e:  # noqa: BLE001 — returned as a typed fact the surface attributes
        # asyncio.TimeoutError is the builtin TimeoutError, which a socket can
        # raise too, so only the clock says whether the budget was spent.
        return CredentialsFailed(
            exc=e,
            deadline_reached=_deadline_reached(budget.elapsed(), resolution_deadline),
        )

    remaining = budget.remaining()
    # The one number the handler is told; the timeout message quotes it too,
    # so what is enforced, reported and blamed is the same value. A platform
    # check's reserve comes out of the *advertised* number: a handler that
    # sizes its probes to it, as the docs say to, must still leave the check
    # its floor.
    reserved = sum(check.reserve_seconds(remaining) for check in platform_checks)
    handler_budget = max(1, int(remaining - reserved))
    preflight_input = build_input(resolved, handler_budget)
    all_creds = resolved.all()
    app_name = app.name

    try:
        binder = bind_context or (lambda creds: bind_invocation_context(app, creds))
        with binder(all_creds):
            answered, result = await _call_within(
                transport, preflight_input, handler_budget
            )
    # conformance: ignore[E004] not swallowed: returned as a typed HandlerRaised the surface attributes
    except Exception as e:  # noqa: BLE001 — returned as a typed fact the surface attributes
        return HandlerRaised(exc=e, handler_budget=handler_budget)

    if not answered:
        return TimedOut(
            exc=AppTimeoutError(
                message=(
                    "Preflight checks did not finish within the "
                    f"{handler_budget}s budget"
                ),
                app_name=app_name,
                retryable=False,
            ),
            handler_budget=handler_budget,
        )
    if not isinstance(result, PreflightOutput):
        return HandlerRaised(
            exc=_untyped_output(result, app_name), handler_budget=handler_budget
        )
    # Before anything leaves the runner with the handler's rows on it.
    redact_rows(result, all_creds)
    # Post-call tier check: a handler that ran checks it was told not to (they
    # do not reliably filter) gave no verdict about the requested tiers. Never
    # a silent drop.
    outside = rows_outside_tiers(result, tiers)
    if outside:
        return OutsideTiers(
            names=outside,
            exc=_outside_tiers_error(outside, app_name),
            output=result,
            handler_budget=handler_budget,
        )

    platform_failed = False
    for check in platform_checks:
        platform_failed = await check.append(result, budget) or platform_failed
    return Verdict(
        output=result, handler_budget=handler_budget, platform_failed=platform_failed
    )
