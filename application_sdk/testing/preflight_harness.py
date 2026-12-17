"""Run the standard preflight scenarios against an app's handler, through the real runner.

One call runs every scenario on both surfaces that put an app's preflight in
front of a customer, and fails with one message naming each cell that
misbehaved::

    from application_sdk.testing.preflight import run_preflight_scenarios

    async def test_preflight_scenarios(integration_handler):
        await run_preflight_scenarios(
            integration_handler,
            app_name="mysql",
            credentials={"username": "app", "password": "s3cret", "host": host, "port": port},
            unreachable_credentials={..., "host": "127.0.0.1", "port": 1},
        )

``integration_handler`` is the integration kit's fixture
(:mod:`application_sdk.testing.integration.fixtures`): the App's Handler found
the way a deployed worker finds it. Any ``Handler`` works, and ``None`` means
``DefaultHandler``, as on the worker.

**The surfaces.** Nothing here calls ``run_preflight`` directly, and nothing
is mocked between a surface and the handler:

* ``gate`` builds the worker's preflight gate activity
  (``build_preflight_gate_activity``) and runs it in a real Temporal activity
  context, on its final attempt and in the hard posture, so every decision the
  gate can make is made. Credentials reach the handler the way they do on a
  worker: by reference, resolved from a secret store inside the activity.
* ``hosted`` builds the API host's ASGI app (``build_asgi_app``) and POSTs
  ``/workflows/v1/check`` to it, with the credentials in the body as the UI
  sends them.

**The faults.** Two kinds:

* Faults the app's own handler must classify run the app's real handler:
  ``none`` (the healthy run, with ``credentials``), ``auth_failure`` (the same
  credentials with every secret-named value replaced) and
  ``unreachable_source`` (``unreachable_credentials``, pointing at an address
  nothing answers on).
* Faults the SDK owns are injected at the transport seam, in place of the
  handler: ``hung_probe`` (a probe that never answers), ``budget_overrun`` (one
  that ignores the runner's cancellation and runs on), ``cancellation`` (the
  caller is cancelled mid-probe) and ``malformed_output`` (the handler returns
  something that is not a ``PreflightOutput``). What these prove is the
  runner's and the surface's behaviour, the same for every app, so the SDK's
  own suite runs them against a stand-in handler too.

Every cell also checks the result is safe to show: no secret value from the
credentials it ran with appears in the verdict, the HTTP body or the gate's
outcome row.
"""

from __future__ import annotations

import asyncio
import dataclasses
import re
import threading
import time
import uuid
from collections.abc import (
    AsyncIterator,
    Callable,
    Coroutine,
    Iterable,
    Iterator,
    Mapping,
)
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import TYPE_CHECKING, Any, cast

import msgspec

from application_sdk.credentials.extra import parse_credentials_extra
from application_sdk.credentials.ref import CredentialRef
from application_sdk.errors.base import is_secret_name
from application_sdk.handler.base import DefaultHandler, Handler
from application_sdk.handler.context import AppIdentity
from application_sdk.handler.contracts import (
    PreflightGateMode,
    PreflightInput,
    PreflightOutput,
    PreflightStatus,
    WarmupInput,
    WarmupObservation,
    WarmupState,
    flatten_credentials_to_pairs,
)
from application_sdk.infrastructure.context import (
    InfrastructureContext,
    clear_infrastructure,
    get_infrastructure,
    set_infrastructure,
)
from application_sdk.preflight.runner import check_budget_seconds
from application_sdk.preflight.transport import InProcessPreflightTransport
from application_sdk.testing._preflight_capture import outcome_row_capture
from application_sdk.testing.mocks import MockSecretStore

if TYPE_CHECKING:
    from temporalio.testing import ActivityEnvironment

    from application_sdk.errors.wire import FailureDetails

__all__ = [
    "DEFAULT_TOLERANCE_SECONDS",
    "HARNESS_SECRET_KEY",
    "PreflightFault",
    "PreflightScenarioReport",
    "PreflightScenarioResult",
    "PreflightSurface",
    "run_preflight_scenarios",
]


class PreflightFault(StrEnum):
    """One fault a scenario injects. ``NONE`` is the healthy run."""

    NONE = "none"
    """The app's handler with the working credentials. The verdict is READY or
    PARTIAL and the gate proceeds."""

    AUTH_FAILURE = "auth_failure"
    """The app's handler with every secret-named credential replaced. The
    verdict is NOT_READY with an ``AUTH`` failure, and the gate blocks."""

    UNREACHABLE_SOURCE = "unreachable_source"
    """The app's handler with ``unreachable_credentials``. The verdict is
    NOT_READY with a ``SOURCE_UNAVAILABLE`` failure, and the gate blocks."""

    HUNG_PROBE = "hung_probe"
    """A probe that never answers. The surface answers ``TIMEOUT`` within the
    budget, and the probe is cancelled."""

    BUDGET_OVERRUN = "budget_overrun"
    """A probe that swallows the runner's cancellation and keeps running. The
    surface still answers ``TIMEOUT`` within the budget, and does not wait for
    it."""

    CANCELLATION = "cancellation"
    """The caller is cancelled while the probe runs. The cancellation reaches
    the caller, the probe is cancelled with it, and the gate writes no row."""

    MALFORMED_OUTPUT = "malformed_output"
    """The handler returns something that is not a ``PreflightOutput``. The
    surface reports an ``INTERNAL`` failure, never a verdict."""


class PreflightSurface(StrEnum):
    """Where a scenario runs the app's preflight."""

    GATE = "gate"
    """The worker's preflight gate activity, in a Temporal activity context."""

    HOSTED = "hosted"
    """``POST /workflows/v1/check`` on the API host's ASGI app."""


#: Faults that run the app's own handler, as opposed to an injected probe.
_REAL_HANDLER_FAULTS = frozenset(
    {
        PreflightFault.NONE,
        PreflightFault.AUTH_FAILURE,
        PreflightFault.UNREACHABLE_SOURCE,
    }
)

#: How late a surface may answer past its budget, for event-loop scheduling.
DEFAULT_TOLERANCE_SECONDS = 1.0

#: Secret-store key the gate surface's credential reference names.
HARNESS_SECRET_KEY = "preflight-harness-credential"

#: Value every secret-named credential gets in the ``auth_failure`` scenario.
#: Long enough that the runner masks it wherever it appears.
_WRONG_SECRET = "preflight-harness-wrong-secret"

#: Shortest secret the leak check looks for anywhere in a string. A shorter one
#: counts only where it stands as a token of its own, the rule the runner masks
#: by: as a substring, a one-letter password is in every other word.
_MIN_LEAK_CHECKED_LEN = 4


@dataclass(frozen=True)
class PreflightScenarioResult:
    """What one fault did on one surface, and what was wrong with it."""

    fault: PreflightFault
    surface: PreflightSurface
    status: str | None = None
    """The verdict's status (``ready``, ``partial``, ``not_ready``), or
    ``None`` when the surface gave none (a cancelled call)."""

    category: str | None = None
    """The primary failure's ``FailureCategory`` value, or ``None``."""

    outcome: str | None = None
    """The gate's outcome row's ``outcome`` (``proceeded``, ``blocked``,
    ``would_block``); ``None`` on the hosted surface or when no row was written."""

    http_status: int | None = None
    """The hosted surface's HTTP status; ``None`` on the gate."""

    elapsed_seconds: float = 0.0
    cancelled: bool = False
    problems: tuple[str, ...] = ()
    """Each way the cell differed from the scenario's expectation. Empty when it passed."""

    @property
    def passed(self) -> bool:
        return not self.problems

    def describe(self) -> str:
        head = f"{self.fault.value} on {self.surface.value}"
        seen = (
            f"status={self.status} category={self.category} outcome={self.outcome} "
            f"http={self.http_status} elapsed={self.elapsed_seconds:.2f}s "
            f"cancelled={self.cancelled}"
        )
        if self.passed:
            return f"{head}: ok ({seen})"
        return f"{head}: " + "; ".join(self.problems) + f" ({seen})"


@dataclass(frozen=True)
class PreflightScenarioReport:
    """Every cell :func:`run_preflight_scenarios` ran."""

    results: tuple[PreflightScenarioResult, ...]

    @property
    def failures(self) -> tuple[PreflightScenarioResult, ...]:
        return tuple(r for r in self.results if not r.passed)

    @property
    def passed(self) -> bool:
        return not self.failures

    def result(
        self, fault: PreflightFault, surface: PreflightSurface
    ) -> PreflightScenarioResult:
        """The one cell for *fault* on *surface*."""
        for r in self.results:
            if r.fault is fault and r.surface is surface:
                return r
        raise KeyError(f"{fault.value} on {surface.value} was not run")

    def assert_passed(self) -> None:
        """Raise ``AssertionError`` naming every cell that failed."""
        failures = self.failures
        if failures:
            lines = "\n".join(f"  - {r.describe()}" for r in failures)
            raise AssertionError(
                f"{len(failures)} of {len(self.results)} preflight scenario "
                f"cell(s) failed:\n{lines}"
            )


# ---------------------------------------------------------------------------
# Injected probes
# ---------------------------------------------------------------------------


@dataclass
class _ProbeTrace:
    """What an injected probe saw, read by the scenario after the surface answered."""

    started: asyncio.Event = field(default_factory=asyncio.Event)
    finished: asyncio.Event = field(default_factory=asyncio.Event)
    release: asyncio.Event = field(default_factory=asyncio.Event)
    #: Set when the runner first asks the probe to stop.
    cancel_requested: asyncio.Event = field(default_factory=asyncio.Event)


class _InjectedProbe:
    """A stand-in handler whose ``preflight_check`` is the scenario's fault.

    Satisfies :class:`~application_sdk.preflight.transport.PreflightTransport`
    for the gate, and is wrapped in a ``DefaultHandler`` for the hosted app.
    """

    def __init__(self, fault: PreflightFault, trace: _ProbeTrace) -> None:
        self.fault = fault
        self.trace = trace

    async def preflight_check(self, input: PreflightInput) -> PreflightOutput:
        trace = self.trace
        trace.started.set()
        try:
            if self.fault is PreflightFault.MALFORMED_OUTPUT:
                # Deliberately not a PreflightOutput: the fault under test.
                return cast("PreflightOutput", {"status": "ready", "checks": []})
            if self.fault is PreflightFault.BUDGET_OVERRUN:
                return await self._ignore_cancellation()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                trace.cancel_requested.set()
                raise
            raise AssertionError("unreachable: the event is never set")
        finally:
            trace.finished.set()

    async def _ignore_cancellation(self) -> PreflightOutput:

        trace = self.trace
        while not trace.release.is_set():
            try:
                await asyncio.sleep(0.05)
            except asyncio.CancelledError:  # conformance: ignore[E002] deliberately uncooperative: this is the fault under test
                trace.cancel_requested.set()
        # A late "ready" the surface must not have waited for.
        return PreflightOutput(status=PreflightStatus.READY)

    async def warmup(self, input: WarmupInput) -> WarmupObservation:

        return WarmupObservation(state=WarmupState.READY)


def _probe_handler(probe: _InjectedProbe) -> Handler:
    """A ``DefaultHandler`` whose ``preflight_check`` is *probe*'s, for the hosted app."""

    class _InjectedHandler(DefaultHandler):
        async def preflight_check(self, input: PreflightInput) -> PreflightOutput:
            return await probe.preflight_check(input)

    return _InjectedHandler()


# ---------------------------------------------------------------------------
# Credentials
# ---------------------------------------------------------------------------


def _wrong_secrets(credentials: Mapping[str, Any]) -> dict[str, Any]:
    """*credentials* with every secret-named value, top level or under ``extra``, replaced.

    ``extra`` keeps the shape it came in: a nested object, or that object as a
    JSON string (both are legal; see :func:`parse_credentials_extra`).
    """

    replaced = 0

    def _swap(raw: Mapping[str, Any]) -> dict[str, Any]:
        nonlocal replaced
        out: dict[str, Any] = {}
        for key, value in raw.items():
            if is_secret_name(key) and isinstance(value, str) and value:
                out[key] = _WRONG_SECRET
                replaced += 1
            else:
                out[key] = value
        return out

    wrong = _swap(credentials)
    if "extra" in credentials:
        extra = _swap(parse_credentials_extra(dict(credentials), strict=False))
        raw_extra = credentials["extra"]
        wrong["extra"] = (
            msgspec.json.encode(extra).decode() if isinstance(raw_extra, str) else extra
        )
    if not replaced:
        raise ValueError(
            "auth_failure needs a credential to get wrong, and credentials has "
            "no secret-named value to replace; pass bad_credentials"
        )
    return wrong


def _secret_values(credentials: Mapping[str, Any]) -> set[str]:
    """Every non-empty secret-named value in *credentials*, ``extra`` included."""

    return {
        pair["value"]
        for pair in flatten_credentials_to_pairs(dict(credentials))
        if is_secret_name(pair["key"].rsplit(".", 1)[-1]) and pair["value"]
    }


def _appears(secret: str, text: str) -> bool:
    """Whether *secret* appears in *text*, by the runner's own masking rule.

    One of :data:`_MIN_LEAK_CHECKED_LEN` characters or more anywhere; a
    shorter one only as a token of its own, since a one-letter password is in
    every other word.
    """
    if len(secret) >= _MIN_LEAK_CHECKED_LEN:
        return secret in text
    return re.search(rf"(?<!\w){re.escape(secret)}(?!\w)", text) is not None


def _strings(value: object) -> Iterator[str]:
    """Every string in *value*, decoded: nested containers walked, and a string
    holding JSON (a row's check matrix) parsed and walked too.

    The leak check reads decoded values, not serialized text: JSON escapes a
    quote or backslash in a secret, so ``a"bcd`` reaches a client as itself
    but appears in the serialized body as ``a\\"bcd``.
    """
    if isinstance(value, str):
        yield value
        if value[:1] in ("{", "["):
            try:
                decoded = msgspec.json.decode(value)
            except ValueError:
                return
            yield from _strings(decoded)
    elif isinstance(value, Mapping):
        for key, item in value.items():
            yield from _strings(key)
            yield from _strings(item)
    elif isinstance(value, (list, tuple, set, frozenset)):
        for item in value:
            yield from _strings(item)
    elif value is not None and not isinstance(value, (bool, int, float)):
        yield str(value)


# ---------------------------------------------------------------------------
# Observations
# ---------------------------------------------------------------------------


@dataclass
class _Observed:
    """What one surface call produced, before it is judged."""

    status: str | None = None
    category: str | None = None
    failed_without_error: list[str] = field(default_factory=list)
    outcome_rows: list[dict[str, Any]] = field(default_factory=list)
    http_status: int | None = None
    cancelled: bool = False
    raised: BaseException | None = None
    elapsed: float = 0.0
    seen: list[object] = field(default_factory=list)
    """Everything the caller and the log could see, decoded, for the leak check."""


def _primary_category(details: FailureDetails | None) -> str | None:
    return details.category.value if details is not None else None


def _observe_output(observed: _Observed, output: PreflightOutput) -> None:
    observed.status = output.status.value
    failed = [c for c in output.checks if not c.passed]
    observed.failed_without_error = [c.name for c in failed if c.error is None]
    primary = output.error or next(
        (c.error for c in failed if c.error is not None), None
    )
    observed.category = _primary_category(primary)
    observed.seen.append(output.model_dump(mode="json"))


def _observe_body(observed: _Observed, body: Mapping[str, Any]) -> None:
    verdict = body.get("preflight") or {}
    observed.status = verdict.get("status")
    checks = [c for c in verdict.get("checks") or [] if isinstance(c, Mapping)]
    failed = [c for c in checks if not c.get("passed", True)]
    observed.failed_without_error = [
        str(c.get("name")) for c in failed if not c.get("error")
    ]
    error = body.get("error") or next(
        (c["error"] for c in failed if c.get("error")), None
    )
    observed.category = (
        str(error.get("category")) if isinstance(error, Mapping) else None
    )


# ---------------------------------------------------------------------------
# Surfaces
# ---------------------------------------------------------------------------


#: One gate run at a time per process. The secret store the gate resolves from
#: is the process-wide infrastructure singleton, so two overlapping runs would
#: each save the other's store as the one to put back. A thread lock, polled,
#: rather than an asyncio one: it holds across event loops and threads too.
_GATE_LOCK = threading.Lock()


@asynccontextmanager
async def _gate_turn() -> AsyncIterator[None]:
    """Wait for, then hold, this process's one gate-run slot."""
    while not _GATE_LOCK.acquire(blocking=False):  # noqa: ASYNC110 — polls a threading.Lock on purpose: it must hold across event loops and threads, which an asyncio primitive cannot
        await asyncio.sleep(0.01)
    try:
        yield
    finally:
        _GATE_LOCK.release()


@contextmanager
def _secret_store_holding(credentials: Mapping[str, Any]) -> Iterator[None]:
    """Install a secret store holding *credentials* under :data:`HARNESS_SECRET_KEY`.

    Replaces only the secret store of whatever infrastructure is installed (the
    integration kit's, in a kit suite), and puts it back afterwards.
    """

    previous = get_infrastructure()
    store = MockSecretStore(
        {HARNESS_SECRET_KEY: msgspec.json.encode(dict(credentials)).decode()}
    )
    set_infrastructure(
        dataclasses.replace(previous or InfrastructureContext(), secret_store=store)
    )
    try:
        yield
    finally:
        if previous is None:
            clear_infrastructure()
        else:
            set_infrastructure(previous)


@dataclass(frozen=True)
class _Cell:
    """Everything one surface call needs."""

    fault: PreflightFault
    app_name: str
    app_package: str
    entrypoint: str
    budget_seconds: int
    credentials: Mapping[str, Any]
    connection_config: Mapping[str, Any]
    handler: Handler
    probe: _InjectedProbe | None


async def _cancel_once_started(
    call: Coroutine[Any, Any, None], probe: _InjectedProbe, observed: _Observed
) -> None:
    """Run *call*, cancel it as soon as the probe starts, and record the result."""
    task = asyncio.ensure_future(call)
    started = asyncio.ensure_future(probe.trace.started.wait())
    await asyncio.wait({task, started}, return_when=asyncio.FIRST_COMPLETED)
    started.cancel()
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        observed.cancelled = True


async def _run_gate(cell: _Cell) -> _Observed:
    from temporalio.testing import (  # noqa: PLC0415 — deferred: keeps temporalio off an app's conftest import path
        ActivityEnvironment,
    )

    from application_sdk.execution._temporal.preflight_gate import (  # noqa: PLC0415 — deferred: the gate module pulls in temporalio
        GATE_ACTIVITY_HEADROOM_SECONDS,
        PreflightGateInput,
        build_preflight_gate_activity,
        preflight_gate_activity_name,
    )
    from application_sdk.execution.errors import ApplicationError  # noqa: PLC0415 — deferred with the gate, whose error it is

    transport = (
        cell.probe
        if cell.probe is not None
        else InProcessPreflightTransport(cell.handler, app_package=cell.app_package)
    )
    # Hard, with one attempt so the first is final: every decision the gate can
    # make is made here rather than deferred to a retry the harness never runs.
    gate = build_preflight_gate_activity(
        transport,
        cell.app_name,
        mode=PreflightGateMode.HARD,
        budget_seconds=cell.budget_seconds,
        attempts=1,
        identity=AppIdentity(cell.app_name),
    )
    env = ActivityEnvironment()
    env.info = dataclasses.replace(
        env.info,
        activity_type=preflight_gate_activity_name(cell.app_name),
        attempt=1,
        start_to_close_timeout=timedelta(
            seconds=cell.budget_seconds + GATE_ACTIVITY_HEADROOM_SECONDS
        ),
        workflow_run_id=f"preflight-harness-{uuid.uuid4()}",
        # Now, as a server would stamp it: the gate reads its own deadline off
        # it, and a stale one makes it suppress the row as an abandoned attempt.
        started_time=datetime.now(UTC),
        current_attempt_scheduled_time=datetime.now(UTC),
    )
    gate_input = PreflightGateInput(
        credential_ref=CredentialRef(name=HARNESS_SECRET_KEY),
        entrypoint=cell.entrypoint if cell.probe is None else "",
        extraction_snapshot=dict(cell.connection_config),
    )
    observed = _Observed()

    async def _call() -> None:
        try:
            result = await env.run(gate, gate_input)
        except ApplicationError as e:
            observed.raised = e
            details = e.details[0] if e.details else None
            observed.status = "not_ready"
            observed.category = _primary_category(
                details if hasattr(details, "category") else None
            )
            observed.seen.append(str(e))
            observed.seen.extend(
                d.model_dump(mode="json") if hasattr(d, "model_dump") else d
                for d in e.details or ()
            )
            return
        if isinstance(result, PreflightOutput):
            _observe_output(observed, result)

    async with _gate_turn():
        with (
            _secret_store_holding(cell.credentials),
            outcome_row_capture(scoped=True) as capture,
        ):
            await _drive_gate(cell, env, _call, observed)
    observed.outcome_rows = capture.rows
    observed.seen.append(capture.rows)
    return observed


async def _drive_gate(
    cell: _Cell,
    env: ActivityEnvironment,
    call: Callable[[], Coroutine[Any, Any, None]],
    observed: _Observed,
) -> None:
    """Run the gate call, cancelling it through *env* for the cancellation fault."""
    started = time.monotonic()
    probe = cell.probe
    if cell.fault is PreflightFault.CANCELLATION and probe is not None:
        started_event = probe.trace.started

        # Temporal's own activity cancel, which is what a workflow cancel or a
        # lost heartbeat delivers to the gate.
        async def _cancel_when_started() -> None:
            await started_event.wait()
            env.cancel()

        canceller = asyncio.ensure_future(_cancel_when_started())
        try:
            await call()
        except asyncio.CancelledError:
            observed.cancelled = True
        finally:
            canceller.cancel()
    else:
        await call()
    observed.elapsed = time.monotonic() - started


async def _run_hosted(cell: _Cell) -> _Observed:
    import httpx  # noqa: PLC0415 — deferred: only the hosted surface needs it

    from application_sdk.handler.asgi import build_asgi_app  # noqa: PLC0415 — deferred: pulls in FastAPI, which only the hosted surface needs

    handler = _probe_handler(cell.probe) if cell.probe is not None else cell.handler
    app = build_asgi_app(
        handler,
        app_name=cell.app_name,
        app_package=cell.app_package,
        object_store=None,
    )
    body = {
        "credentials": flatten_credentials_to_pairs(dict(cell.credentials)),
        "connection_config": dict(cell.connection_config),
        "entrypoint": cell.entrypoint if cell.probe is None else "",
        "timeout_seconds": cell.budget_seconds,
    }
    observed = _Observed()

    async def _call() -> None:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://harness"
        ) as client:
            response = await client.post("/workflows/v1/check", json=body)
        observed.http_status = response.status_code
        try:
            payload = response.json()
        except ValueError:
            observed.seen.append(response.text)
            return
        observed.seen.append(payload)
        if isinstance(payload, Mapping):
            _observe_body(observed, payload)

    started = time.monotonic()
    try:
        if cell.fault is PreflightFault.CANCELLATION and cell.probe is not None:
            await _cancel_once_started(_call(), cell.probe, observed)
        else:
            await _call()
    finally:
        observed.elapsed = time.monotonic() - started
        app.state.blocking_executor.shutdown(wait=False, cancel_futures=True)
    return observed


# ---------------------------------------------------------------------------
# Expectations
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class _Expect:
    statuses: frozenset[str] | None = None
    category: str | None = None
    gate_outcome: str | None = None
    http_status: int | None = None
    within_budget: bool = False
    cancelled: bool = False


_EXPECTATIONS: dict[PreflightFault, _Expect] = {
    PreflightFault.NONE: _Expect(
        statuses=frozenset({"ready", "partial"}), gate_outcome="proceeded"
    ),
    PreflightFault.AUTH_FAILURE: _Expect(
        statuses=frozenset({"not_ready"}), category="AUTH", gate_outcome="blocked"
    ),
    PreflightFault.UNREACHABLE_SOURCE: _Expect(
        statuses=frozenset({"not_ready"}),
        category="SOURCE_UNAVAILABLE",
        gate_outcome="blocked",
    ),
    # TIMEOUT and INTERNAL are not categories a hard gate blocks on: the run
    # proceeds with the would_block row as its record.
    PreflightFault.HUNG_PROBE: _Expect(
        statuses=frozenset({"not_ready"}),
        category="TIMEOUT",
        gate_outcome="would_block",
        http_status=504,
        within_budget=True,
    ),
    PreflightFault.BUDGET_OVERRUN: _Expect(
        statuses=frozenset({"not_ready"}),
        category="TIMEOUT",
        gate_outcome="would_block",
        http_status=504,
        within_budget=True,
    ),
    PreflightFault.MALFORMED_OUTPUT: _Expect(
        statuses=frozenset({"not_ready"}),
        category="INTERNAL",
        gate_outcome="would_block",
        http_status=500,
    ),
    PreflightFault.CANCELLATION: _Expect(cancelled=True),
}


async def _event_set_within(event: asyncio.Event, tolerance: float) -> bool:
    """Whether *event* is set, or becomes set within *tolerance* seconds.

    Checked before waiting: with a zero or negative timeout ``wait_for``
    cancels ``event.wait()`` before it runs, so an event already set would
    read as never set.
    """
    if event.is_set():
        return True
    try:
        await asyncio.wait_for(event.wait(), timeout=tolerance)
    except TimeoutError:
        return False
    return True


async def _probe_stopped(probe: _InjectedProbe, tolerance: float) -> bool:
    """Whether the injected probe has ended, giving it *tolerance* to finish."""
    return await _event_set_within(probe.trace.finished, tolerance)


async def _cancel_requested(probe: _InjectedProbe, tolerance: float) -> bool:
    """Whether the runner asked the probe to stop, giving the request *tolerance* to land.

    The runner cancels without awaiting, so the request reaches the probe at
    the loop's next turn, which can come after the surface has answered.
    """
    return await _event_set_within(probe.trace.cancel_requested, tolerance)


def _cancellation_problems(observed: _Observed, gate: bool) -> list[str]:
    problems: list[str] = []
    if not observed.cancelled:
        problems.append("the caller's cancellation did not reach the caller")
    if gate and observed.outcome_rows:
        problems.append(
            f"a cancelled gate wrote {len(observed.outcome_rows)} outcome row(s)"
        )
    return problems


def _verdict_problems(expect: _Expect, observed: _Observed) -> list[str]:
    problems: list[str] = []
    if observed.cancelled:
        problems.append("the call was cancelled")
    if expect.statuses and observed.status not in expect.statuses:
        problems.append(
            f"status {observed.status!r}, expected one of {sorted(expect.statuses)}"
        )
    if expect.category and observed.category != expect.category:
        problems.append(
            f"primary failure category {observed.category!r}, expected "
            f"{expect.category!r}"
        )
    if observed.failed_without_error:
        problems.append(
            "failed check(s) without a typed error: "
            + ", ".join(observed.failed_without_error)
        )
    return problems


def _surface_problems(expect: _Expect, observed: _Observed, gate: bool) -> list[str]:
    rows = observed.outcome_rows
    if gate:
        if len(rows) != 1:
            return [f"{len(rows)} outcome rows, expected exactly 1"]
        if rows[0].get("outcome") != expect.gate_outcome:
            return [
                f"gate outcome {rows[0].get('outcome')!r}, expected "
                f"{expect.gate_outcome!r}"
            ]
        return []
    if expect.http_status is not None and observed.http_status != expect.http_status:
        return [f"HTTP {observed.http_status}, expected {expect.http_status}"]
    return []


async def _probe_problems(cell: _Cell, tolerance: float) -> list[str]:
    """What the injected probe says about how the surface treated it."""
    probe = cell.probe
    if probe is None:
        return []
    if cell.fault is PreflightFault.BUDGET_OVERRUN:
        asked = await _cancel_requested(probe, tolerance)
        # Let it end either way, so the cell leaves nothing running behind it.
        probe.trace.release.set()
        await _probe_stopped(probe, tolerance)
        if asked:
            return []
        return ["the runner never asked the overrunning probe to stop"]
    if cell.fault in (PreflightFault.HUNG_PROBE, PreflightFault.CANCELLATION):
        if not await _probe_stopped(probe, tolerance):
            return ["the probe was still running after the surface answered"]
    return []


def _leak_problems(cell: _Cell, observed: _Observed) -> list[str]:
    secrets = _secret_values(cell.credentials)
    texts = list(_strings(observed.seen))
    if any(_appears(secret, text) for secret in secrets for text in texts):
        return ["a credential's secret value reached the output"]
    return []


async def _judge(
    cell: _Cell,
    surface: PreflightSurface,
    observed: _Observed,
    tolerance: float,
) -> PreflightScenarioResult:
    expect = _EXPECTATIONS[cell.fault]
    gate = surface is PreflightSurface.GATE
    rows = observed.outcome_rows
    if expect.cancelled:
        problems = _cancellation_problems(observed, gate)
    else:
        problems = _verdict_problems(expect, observed)
        problems += _surface_problems(expect, observed, gate)
    if expect.within_budget and observed.elapsed > cell.budget_seconds + tolerance:
        problems.append(
            f"answered after {observed.elapsed:.2f}s, past the "
            f"{cell.budget_seconds}s budget"
        )
    problems += await _probe_problems(cell, tolerance)
    problems += _leak_problems(cell, observed)
    return PreflightScenarioResult(
        fault=cell.fault,
        surface=surface,
        status=observed.status,
        category=observed.category,
        outcome=rows[0].get("outcome") if gate and rows else None,
        http_status=observed.http_status,
        elapsed_seconds=observed.elapsed,
        cancelled=observed.cancelled,
        problems=tuple(problems),
    )


_SURFACES: dict[PreflightSurface, Callable[[_Cell], Coroutine[Any, Any, _Observed]]] = {
    PreflightSurface.GATE: _run_gate,
    PreflightSurface.HOSTED: _run_hosted,
}


async def run_preflight_scenarios(
    handler: Handler | None,
    *,
    app_name: str,
    credentials: Mapping[str, Any],
    unreachable_credentials: Mapping[str, Any] | None = None,
    bad_credentials: Mapping[str, Any] | None = None,
    connection_config: Mapping[str, Any] | None = None,
    entrypoint: str = "",
    app_package: str = "app",
    faults: Iterable[PreflightFault] | None = None,
    surfaces: Iterable[PreflightSurface] | None = None,
    budget_seconds: int = 5,
    tolerance_seconds: float = DEFAULT_TOLERANCE_SECONDS,
    check: bool = True,
) -> PreflightScenarioReport:
    """Run each fault on each surface against *handler* and judge the result.

    Args:
        handler: The app's Handler, or ``None`` for ``DefaultHandler``.
        app_name: The app's name, as the worker and the host register it.
        credentials: The working credential, as the vault returns it (a flat
            dict; nested ``extra`` is allowed). The healthy run uses it.
        unreachable_credentials: The same credential pointed at an address
            nothing answers on (a closed local port, say). Required when
            ``unreachable_source`` runs.
        bad_credentials: The credential the ``auth_failure`` run uses. By
            default, *credentials* with every secret-named value replaced.
        connection_config: The workflow's connection config, as the gate's
            extraction-input snapshot and the request's ``connection_config``.
        entrypoint: The entry point the app's handler runs for.
        app_package: The package that holds the app's per-entrypoint hooks.
        faults: The faults to run; every :class:`PreflightFault` by default.
        surfaces: The surfaces to run them on; both by default.
        budget_seconds: The preflight budget on both surfaces. Each clamps it
            to at least 5 seconds, so the hung and overrun runs take that long.
        tolerance_seconds: How late past the budget a surface may answer, and
            how long an abandoned probe gets to stop.
        check: Raise ``AssertionError`` naming every failed cell (the default),
            rather than only returning the report.

    Returns:
        The report, one :class:`PreflightScenarioResult` per fault and surface.
    """
    from application_sdk.execution._temporal.preflight_gate import (  # noqa: PLC0415 — deferred: the gate module pulls in temporalio
        gate_budget_seconds,
    )

    chosen_faults = tuple(PreflightFault) if faults is None else tuple(faults)
    chosen_surfaces = tuple(PreflightSurface) if surfaces is None else tuple(surfaces)
    if (
        PreflightFault.UNREACHABLE_SOURCE in chosen_faults
        and unreachable_credentials is None
    ):
        raise ValueError(
            "unreachable_source needs unreachable_credentials: the working "
            "credential pointed at an address nothing answers on. Pass it, or "
            "leave the fault out of faults"
        )
    wrong = (
        dict(bad_credentials)
        if bad_credentials is not None
        else _wrong_secrets(credentials)
        if PreflightFault.AUTH_FAILURE in chosen_faults
        else {}
    )
    by_fault: dict[PreflightFault, Mapping[str, Any]] = {
        PreflightFault.AUTH_FAILURE: wrong,
        PreflightFault.UNREACHABLE_SOURCE: unreachable_credentials or {},
    }
    # Both surfaces clamp the same way; the hosted one through the request's
    # timeout_seconds. One number, so the within-budget check means the same
    # on both.
    budget = min(
        gate_budget_seconds(budget_seconds)[0], check_budget_seconds(budget_seconds)
    )
    resolved_handler = handler if handler is not None else DefaultHandler()

    results: list[PreflightScenarioResult] = []
    for fault in chosen_faults:
        for surface in chosen_surfaces:
            probe = (
                None
                if fault in _REAL_HANDLER_FAULTS
                else _InjectedProbe(fault, _ProbeTrace())
            )
            cell = _Cell(
                fault=fault,
                app_name=app_name,
                app_package=app_package,
                entrypoint=entrypoint,
                budget_seconds=budget,
                credentials=by_fault.get(fault, credentials),
                connection_config=connection_config or {},
                handler=resolved_handler,
                probe=probe,
            )
            observed = await _SURFACES[surface](cell)
            results.append(await _judge(cell, surface, observed, tolerance_seconds))

    report = PreflightScenarioReport(results=tuple(results))
    if check:
        report.assert_passed()
    return report
