"""The SDK's offload seam — four sanctioned primitives (ADR-0010, ADR-0017).

``run_in_thread`` offloads blocking calls so they don't starve the event loop
and the heartbeat that rides on it; ``submit_in_thread`` is its detached variant
for cleanup that cancellation must not be able to skip; ``run_fault_isolated``
runs work in a child process so a native fault can't kill the worker; and
``run_best_effort`` is the policy layer over it for non-essential work — it
isolates *and* swallows failures so best-effort work can never break the caller.

**Why this module lives in the substrate** (ADR-0019). Every layer offloads:
``storage/`` (writers, transfer loops, integrity hashing), ``clients/`` (SQL
drivers, Azure SDK), ``handler/``, ``observability/``, the SQL templates.
``run_in_thread`` is a *mandatory* seam per ADR-0010, so a layer that cannot
import it at module scope is a layer that cannot follow the rule cleanly. Under
``execution/`` ``storage/`` could not: importing any ``execution`` submodule runs
that package's ``__init__``, which reaches back into ``storage.ops``. The
app-facing path is still ``application_sdk.execution.heartbeat``, which
re-exports the four primitives; SDK-internal callers import this module.
"""

import asyncio
import concurrent.futures
import contextlib
import contextvars
import functools
import math
import multiprocessing
import os
import re
import threading
import time
from collections.abc import Callable, Iterator
from concurrent.futures.process import BrokenProcessPool
from typing import Any, Generic, ParamSpec, TypeVar

from application_sdk._env import env_float, env_int
from application_sdk._logging import get_logger
from application_sdk._runtime import run_holds
from application_sdk._runtime.cgroup import available_cpus
from application_sdk._runtime.progress import (
    DEFAULT_MAX_NO_PROGRESS_SECONDS,
    ProgressTracker,
    current_progress_tracker,
    declared_hold_active,
)
from application_sdk.errors import InvalidInputValueError, ResourceExhaustedError

logger = get_logger(__name__)

T = TypeVar("T")
P = ParamSpec("P")

# Dedicated executor for blocking operations dispatched via run_in_thread().
#
# Why not None (asyncio's default executor)?
#   Temporal's Python SDK uses the event loop's default executor for its own
#   internal scheduling.  Sharing that pool with long-running blocking calls
#   (database queries, metadata extractions) can exhaust it and deadlock the
#   worker, especially when multiple activities are running concurrently.
#
# Why not a per-call ThreadPoolExecutor?
#   Creating one per call and calling shutdown(wait=False) leaks threads:
#   the executor object is detached but live threads are not joined and
#   accumulate over the lifetime of a worker process.
#
# This single instance is created once at module import and intentionally
# outlives individual calls.  Named threads ("sdk-blocking-N") make it
# distinguishable from Temporal's "activity-pool-N" threads in stack traces.
#
# Width is the stdlib's own default formula, ``min(32, cpus + 4)``, with the
# CPU count taken from the container's limit (``available_cpus``) rather than
# ``os.cpu_count()``, and never below 16. Without the floor a 1-CPU pod would
# drop from 32 threads to 5. These threads mostly wait on a database or the
# network rather than use CPU, so a wide fan-out of blocking calls would queue
# where it ran in parallel before. The floor still halves what a small pod on
# a big node got.
#
# :data:`OFFLOAD_BLOCKING_POOL_WIDTH_ENV` replaces the formula with an exact
# width (FND-6222), so a process serving many apps can size the pool to the
# per-app cap: width >= cap x the apps that might hang at once. Unset, the
# formula applies and nothing changes.
_MAX_BLOCKING_POOL_WIDTH = 32
_MIN_BLOCKING_POOL_WIDTH = 16

#: Env var setting the exact width of the ``sdk-blocking-`` pool. Unset or
#: empty means the CPU-derived default. Read once, when the pool is built.
OFFLOAD_BLOCKING_POOL_WIDTH_ENV = "ATLAN_OFFLOAD_BLOCKING_POOL_WIDTH"


def _blocking_pool_width() -> int:
    """Threads in ``_BLOCKING_EXECUTOR``.

    :data:`OFFLOAD_BLOCKING_POOL_WIDTH_ENV` when it is a positive integer, else
    ``min(32, max(16, available_cpus() + 4))``. An invalid value warns and falls
    back to the formula rather than raising: the pool is built at import, so
    raising would make the SDK unimportable over a configuration typo.
    """
    configured = env_int(
        OFFLOAD_BLOCKING_POOL_WIDTH_ENV,
        None,
        minimum=1,
        report=_report_bad_pool_width,
    )
    if configured is not None:
        return configured
    return min(
        _MAX_BLOCKING_POOL_WIDTH,
        max(_MIN_BLOCKING_POOL_WIDTH, available_cpus() + 4),
    )


def _report_bad_pool_width(message: str) -> None:
    logger.warning(
        "Ignoring env var: %s; the blocking pool uses its CPU-derived width",
        message,
    )


def _warn_if_pool_narrower_than_cap(width: int) -> None:
    """Warn when the per-app cap lets one app take every thread in the pool.

    With the cap at or above the width, one app's hung calls can hold every
    slot before the cap stops them, and every other app's calls queue behind
    them.
    """
    cap = _per_app_cap()
    if cap is not None and width < cap:
        logger.warning(
            "Blocking pool width %d (%s) is below the per-app cap %d (%s): "
            "one app's hung run_in_thread calls can take the whole pool. "
            "Set the width to at least the cap times the apps that might hang "
            "at once.",
            width,
            OFFLOAD_BLOCKING_POOL_WIDTH_ENV,
            cap,
            OFFLOAD_MAX_THREADS_PER_APP_ENV,
        )


def _build_blocking_executor() -> concurrent.futures.ThreadPoolExecutor:
    """The ``sdk-blocking-`` pool, sized by :func:`_blocking_pool_width`."""
    width = _blocking_pool_width()
    _warn_if_pool_narrower_than_cap(width)
    return concurrent.futures.ThreadPoolExecutor(
        max_workers=width,
        thread_name_prefix="sdk-blocking-",
    )


# The pool ``run_in_thread`` uses instead of _BLOCKING_EXECUTOR in this context.
# The consolidated API host serves many apps from one process and gives each its
# own pool (``handler.asgi``), so one app's stuck blocking calls exhaust only
# that app's pool. Unset on the worker, which keeps the shared pool.
_BLOCKING_EXECUTOR_OVERRIDE: contextvars.ContextVar[
    concurrent.futures.Executor | None
] = contextvars.ContextVar("_BLOCKING_EXECUTOR_OVERRIDE", default=None)


@contextlib.contextmanager
def blocking_executor(executor: concurrent.futures.Executor) -> Iterator[None]:
    """Make ``run_in_thread`` use ``executor`` for the duration of the block."""
    token = _BLOCKING_EXECUTOR_OVERRIDE.set(executor)
    try:
        yield
    finally:
        _BLOCKING_EXECUTOR_OVERRIDE.reset(token)


# Executor for CancelHandle actions — a driver cancel (cursor.cancel(), a
# statement-cancel request) fired when the task awaiting a run_in_thread call is
# cancelled.
#
# Why not _BLOCKING_EXECUTOR?
#   The cancel matters most when that pool is saturated by the very calls being
#   abandoned. Queued behind them, the cancel would run only once one of them
#   finished on its own — which is what it exists to avoid.
#
# Why not the loop?
#   A driver cancel is a blocking network round trip.
#
# Small, because an action is one short call; created at import like the pool
# above, and for the same reason.
_CANCEL_EXECUTOR = concurrent.futures.ThreadPoolExecutor(
    max_workers=4,
    thread_name_prefix="sdk-cancel-",
)


class CancelHandle:
    """Cancel a blocking call at the driver when its awaiting task is cancelled.

    ``run_in_thread`` cannot stop its worker thread: Python has no way to kill
    one. Cancelling the awaiting task hands the loop back at once, but the
    thread runs on, holding a pool slot, a connection and server-side compute
    until the call returns by itself. A handle closes that gap for calls whose
    driver *can* be told to stop::

        handle = CancelHandle()

        def _query() -> list[Row]:
            cursor = connection.cursor()
            handle.set(cursor.cancel)  # from the worker thread, once it exists
            cursor.execute(sql)
            return cursor.fetchall()

        rows = await run_in_thread(handle.bind(_query))

    :meth:`bind` attaches the handle to the callable rather than to
    ``run_in_thread``'s own arguments, so every keyword still reaches ``func``.
    When the awaiting task is cancelled, ``run_in_thread`` calls
    :meth:`request`, which runs the registered action on a small dedicated
    ``sdk-cancel-`` pool — never on the event loop, and never on the
    ``sdk-blocking-`` pool, which is likely full of exactly the calls being
    abandoned. The driver call then fails or returns early in its own thread,
    and the thread and its pool slot are freed.

    **The action is set from the worker thread**, because that is usually the
    only place the driver handle exists, and often only part-way through the
    call (a query id known only after submit). If a cancel was requested before
    :meth:`set` is called, the action is fired as soon as it is set.

    Each action fires at most once. A failing action is logged at WARNING and
    never raised: by then the caller has already been cancelled.

    Thread-safe. One handle per call; it is not reusable across calls.

    **Never stop or suspend a warehouse from an action.** A cancel stops *this*
    statement. A warehouse that the statement started resuming keeps resuming,
    and stopping it would take it away from every other user of it.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._action: Callable[[], None] | None = None
        self._requested = False

    @property
    def requested(self) -> bool:
        """Whether a cancel has been requested.

        Worker code checks this between steps (a ``fetchmany`` loop, a batch of
        statements) to stop work nobody is waiting for.
        """
        return self._requested

    def bind(self, func: Callable[P, T]) -> Callable[P, T]:
        """*func*, carrying this handle to :func:`run_in_thread`.

        The returned callable calls *func* with whatever it is given, so
        ``run_in_thread(handle.bind(func), *args, **kwargs)`` passes every
        argument through unchanged; ``run_in_thread`` only reads the handle off
        it. Called directly, it behaves exactly like *func*.
        """
        return _BoundCall(func, self)

    def set(self, action: Callable[[], None]) -> None:
        """Register the driver-level cancel for the call in progress.

        Call this from the worker thread as soon as the driver handle exists.
        A later ``set`` replaces an action that has not fired. If a cancel was
        already requested, ``action`` is fired immediately instead of stored.

        Args:
            action: Zero-argument callable that tells the driver to stop, e.g.
                ``cursor.cancel``. Must not stop or suspend a warehouse.
        """
        with self._lock:
            if not self._requested:
                self._action = action
                return
        _fire_cancel_action(action)

    @contextlib.contextmanager
    def registered(self, action: Callable[[], None]) -> Iterator[None]:
        """Register *action* for the block, then put the previous action back.

        For nested scopes inside one call — a helper opening its own connection
        while the caller's is mid-query. A plain :meth:`set` would leave the
        handle pointing at the inner connection after it closed, and the outer
        query could no longer be cancelled. If a cancel lands inside the block,
        the inner action fires then and the outer one fires on the way out.

        Args:
            action: Zero-argument callable that tells the driver to stop.

        Yields:
            Nothing; the scoped work runs inside the block.
        """
        with self._lock:
            previous = self._action
        self.set(action)
        try:
            yield
        finally:
            with self._lock:
                fire_previous = self._requested and previous is not None
                if not self._requested and self._action is action:
                    self._action = previous
            if fire_previous:
                _fire_cancel_action(previous)  # pyright: ignore[reportArgumentType]

    def request(self) -> None:
        """Request a cancel: fire the registered action, if any, at most once.

        Called by ``run_in_thread`` when its awaiting task is cancelled. Returns
        without waiting for the action, which runs on the ``sdk-cancel-`` pool.
        """
        with self._lock:
            self._requested = True
            action, self._action = self._action, None
        if action is not None:
            _fire_cancel_action(action)


class _BoundCall(Generic[P, T]):
    """A callable carrying the :class:`CancelHandle` it was bound to."""

    __slots__ = ("func", "handle")

    def __init__(self, func: Callable[P, T], handle: CancelHandle) -> None:
        self.func = func
        self.handle = handle

    def __call__(self, *args: P.args, **kwargs: P.kwargs) -> T:
        return self.func(*args, **kwargs)


def _bound_handle(func: Callable[..., Any]) -> CancelHandle | None:
    """The handle *func* was bound to, looking through ``functools.partial``."""
    target: Any = func
    while isinstance(target, functools.partial):
        target = target.func
    return target.handle if isinstance(target, _BoundCall) else None


def _fire_cancel_action(action: Callable[[], None]) -> None:
    """Run a cancel action on the cancel pool; log, never raise, a failure."""
    try:
        _CANCEL_EXECUTOR.submit(_run_cancel_action, action)
    except RuntimeError:
        # Shut down at interpreter exit; the process is going, and its
        # connections with it.
        logger.debug("Cancel pool is shut down; skipped cancel action", exc_info=True)


def _run_cancel_action(action: Callable[[], None]) -> None:
    try:
        action()
    except Exception:
        logger.warning(
            "Cancel action %s failed; the blocking call it was meant to stop "
            "may run to completion",
            _offloaded_callable_name(action),
            exc_info=True,
        )


#: The :class:`CancelHandle` of the ``run_in_thread`` call whose thread is
#: running. Set only inside the copied context the thread runs in, so the event
#: loop, other tasks and other offloaded calls never see it: a cancel is scoped
#: to the one call whose caller stopped waiting.
_CURRENT_CANCEL_HANDLE: contextvars.ContextVar[CancelHandle | None] = (
    contextvars.ContextVar("_CURRENT_CANCEL_HANDLE", default=None)
)


def current_cancel_handle() -> CancelHandle | None:
    """The :class:`CancelHandle` of the ``run_in_thread`` call running on this thread.

    Every ``run_in_thread`` call has one — the handle bound with
    :meth:`CancelHandle.bind`, or a fresh one — so code deep inside the
    offloaded call can register a driver cancel without the handle being
    passed down to it::

        def _query() -> list[Row]:
            cursor = connection.cursor()
            handle = current_cancel_handle()
            if handle is not None:
                handle.set(cursor.cancel)
            cursor.execute(sql)
            return cursor.fetchall()

        rows = await run_in_thread(_query)

    Returns:
        The handle, or ``None`` outside a ``run_in_thread`` call (on the event
        loop, or in a thread the SDK did not start).
    """
    return _CURRENT_CANCEL_HANDLE.get()


def is_cancelled() -> bool:
    """Whether the work running here has been asked to stop.

    True when either:

    - the ``run_in_thread`` call this thread is running was abandoned — its
      awaiting task was cancelled, by Temporal or locally (``asyncio.timeout``,
      a ``TaskGroup`` sibling failing). Scoped to that one call: a caller that
      catches its own timeout and carries on does not see it, nor does any
      other offloaded call; or
    - the current Temporal activity has been asked to cancel.

    A cancel does not stop an offloaded thread — Python cannot kill one — so a
    long loop inside ``run_in_thread`` should check this every few seconds and
    return. Safe to call anywhere: outside an activity and outside an offload it
    returns ``False``.
    """
    handle = _CURRENT_CANCEL_HANDLE.get()
    if handle is not None and handle.requested:
        return True
    try:
        from temporalio import (  # noqa: PLC0415 — the api distribution ships this file without temporalio
            activity as _activity,
        )
    except ImportError:
        return False
    return _activity.in_activity() and _activity.is_cancelled()


def raise_if_cancelled() -> None:
    """Raise ``CancelledError`` if :func:`is_cancelled` is true; else return.

    For the step boundary of a long loop inside ``run_in_thread``: the thread
    unwinds through its ``with`` blocks and ``finally`` clauses, so files and
    connections close, instead of running on after its caller has gone.

    Raises ``asyncio.CancelledError``, a ``BaseException``, so the
    ``except Exception`` a per-record loop uses to skip bad records does not
    swallow it and keep the loop going.

    Raises:
        asyncio.CancelledError: The work was asked to stop.
    """
    if is_cancelled():
        raise asyncio.CancelledError


def raise_if_offload_abandoned() -> None:
    """Raise ``CancelledError`` if this ``run_in_thread`` call was abandoned.

    The SDK's own check. Unlike :func:`raise_if_cancelled` it ignores the
    Temporal activity's flag and reads only this call's handle, which a
    Temporal cancel also reaches (it arrives as the ``CancelledError`` that
    abandons the call). So an offload the SDK starts *after* a cancel and
    waits on to the end — a drain, a shielded finish, cleanup in an activity
    that caught its cancel — still runs to completion.

    Raises:
        asyncio.CancelledError: The call's caller stopped waiting. A
            ``BaseException``, so no ``except Exception`` on the way out
            swallows it.
    """
    handle = _CURRENT_CANCEL_HANDLE.get()
    if handle is not None and handle.requested:
        raise asyncio.CancelledError


#: Label prefixes for the auto-holds on the two offload seams (ADR-0018 →
#: *Feeding the tracker*, mechanism 2). The offloaded callable's own name is
#: appended, so warn mode ranks *sites* — "run_in_thread.Cursor.execute, p99
#: 40min, unbounded" is a work-list entry — instead of collapsing every blocking
#: call in an app into one bucket. Naming the seam is part of the signal: it
#: tells an operator which primitive to wrap in ``holding_progress()``.
_THREAD_HOLD_PREFIX = "run_in_thread."
_ISOLATED_HOLD_PREFIX = "run_fault_isolated."

#: What a dotted Python qualname can contain, and nothing else: identifier
#: characters, the dots joining them, and the angle brackets CPython puts around
#: ``<lambda>`` and ``<locals>``. A name carrying anything outside this — a
#: space, a quote, a path separator, a newline — is not a code identifier, so it
#: is not something this label may repeat.
_CALLABLE_NAME_PATTERN = re.compile(r"^[A-Za-z0-9_.<>]+$")

#: Longest callable name kept in a label. Real qualnames are short; the deepest
#: shape in the SDK's own tests (a lambda nested in a test method) is under 90.
_MAX_CALLABLE_NAME_LENGTH = 120

#: Stand-in for a callable whose name is unusable. A stable constant, so a name
#: this function refuses adds exactly one series to a metric rather than one per
#: distinct value.
_UNNAMEABLE_CALLABLE = "<callable>"


def _offloaded_callable_name(func: Callable[..., Any]) -> str:
    """Name the offloaded callable, for its auto-hold label.

    Reads the callable's own ``__qualname__`` rather than inspecting the caller's
    frame. All three ``run_in_thread`` entry points funnel into one
    implementation, so a frame walk would name an SDK wrapper on two of the
    three; and the callee is the half of the site an operator can act on anyway.

    Only ever a code identifier — never an argument — so no query, path,
    credential or customer value can reach a hold label.

    Each fallback exists because something real lacks a usable ``__qualname__``:
    ``functools.partial`` carries no name of its own (the wrapped callable
    does), a callable *instance* has one only on its class, and a ``Mock``
    fabricates a child mock for whatever attribute is asked of it, which would
    otherwise put a repr into a label.

    The name is then checked against what a qualname can actually look like, and
    replaced with :data:`_UNNAMEABLE_CALLABLE` if it is not. ``__qualname__`` is
    an ordinary writable attribute, so "it comes from code" is a convention
    rather than a guarantee — a decorator, a factory or a dynamically-built
    class can set it to anything, including a per-call value. That matters here
    and not at a normal call site: this string lands in the stall log and in the
    ``last_label`` *metric attribute*, where a per-call value is unbounded
    series cardinality and a long one is dead weight on every stall report. This
    is defence in depth, not a live threat — but the guarantee this function
    advertises is cheap to actually enforce.
    """
    target: Any = func
    while isinstance(target, (functools.partial, _BoundCall)):
        target = target.func
    for attribute in ("__qualname__", "__name__"):
        name = getattr(target, attribute, None)
        if isinstance(name, str) and _is_usable_callable_name(name):
            return name
    fallback = type(target).__name__
    return fallback if _is_usable_callable_name(fallback) else _UNNAMEABLE_CALLABLE


def _is_usable_callable_name(name: str) -> bool:
    """Whether ``name`` is short enough and shaped like a dotted qualname."""
    return (
        0 < len(name) <= _MAX_CALLABLE_NAME_LENGTH
        and _CALLABLE_NAME_PATTERN.match(name) is not None
    )


@contextlib.contextmanager
def _auto_hold(label: str, timeout: float | None) -> Iterator[None]:
    """Vouch for an offload — unless a human already vouched for it.

    The automatic half of ADR-0018's mechanism 2, shared by both offload seams so
    the precedence rule below cannot be right at one and wrong at the other.

    **An explicit allowance wins.** Inside a ``holding_progress`` block the auto-
    hold stands down entirely and the declared hold governs. It has to: the
    tracker's hold set is a union — ``held()`` and ``stalled_for()`` say
    "vouched" while *any* hold is unlapsed — so an unbounded auto-hold nested
    inside a bounded declared one keeps vouching after the declared allowance
    lapses. The author asked for a wedged call to be caught at
    ``timeout + budget``; adding a hold they did not ask for would silently hand
    the site back to the duration backstop, which is the exact outcome
    ``holding_progress`` exists to prevent. Standing down is also the honest
    reading: the operation *is* already vouched for, by someone who knows the
    number.

    That leaves exactly one hold around the offload rather than two, so the
    warn-mode work-list ranks the site an author can act on — the declared one —
    instead of double-counting the same wall-clock under a second label.

    The suppression is context-scoped (:func:`declared_hold_active`), never
    tracker-scoped: a concurrent offload in a task that never entered the block
    still gets its own hold. Suppressing on "some hold is open somewhere on this
    tracker" would leave real blocking work unvouched and re-introduce the
    false-kill this mechanism exists to remove.

    Args:
        label: Hold label — a site, never a value.
        timeout: Allowance for the hold, or ``None`` for an unbounded one.

    Yields:
        Nothing; the caller runs its offload inside the block.
    """
    if declared_hold_active():
        yield
        return
    # The tracker is read once and both calls go to that same object. Re-reading
    # for the release would pick up whatever tracker the context has by then,
    # which for a hold spanning a context change releases the wrong deadline.
    tracker = current_progress_tracker()
    hold = tracker.enter_hold(label, timeout)
    try:
        yield
    finally:
        # `finally`, not the success path: an offload that raises, and an
        # activity cancelled mid-offload, must still release *their own* token.
        # A leaked unbounded hold vouches for the rest of the attempt, which
        # turns one exception into a watchdog that never fires again.
        tracker.exit_hold(hold)


# ---------------------------------------------------------------------------
# Per-app containment of the blocking pool (FND-2973)
# ---------------------------------------------------------------------------
#
# A timeout frees the *caller* of a ``run_in_thread`` call but cannot stop its
# thread, so a driver call hung on a dead host keeps its pool slot until the
# driver returns on its own. On the worker (one app per pod, the process-wide
# ``_BLOCKING_EXECUTOR``) that damage stays inside the app that caused it. The
# consolidated API host gives each app its own pool (``blocking_executor``), so
# one app's hung calls cannot take another app's slots; within that app they
# can still take every slot and queue the app's other calls behind them.
#
# Two pieces contain it:
#
# * **A per-app cap**, opt-in through :data:`OFFLOAD_MAX_THREADS_PER_APP_ENV`.
#   A call that would take an app past its cap fails at once with a retryable
#   ``ResourceExhaustedError`` instead of queueing, so a misbehaving app
#   degrades only itself. On the host, keep the cap at or below the app's pool
#   width (``blocking_threads``): above it, hung calls fill the pool first and
#   the app's next calls queue behind them until the cap is reached. Unset (the
#   default), nothing changes: calls queue
#   exactly as before. A default cap would turn today's queueing into failures
#   for any fan-out wider than the cap. The pool width now follows the pod's
#   CPU limit, so a derived default would at least be sized right, but that
#   does not change the first reason.
# * **A per-app stranded count**: calls whose caller stopped waiting while the
#   thread kept running. Exported as the ``offload.stranded_threads`` gauge,
#   labelled by app only, and logged once per strand with the callable's name.
#
# A slot is held from submit until the *thread* finishes — released in the
# executor future's done callback, never when the awaiting coroutine returns.
# Releasing on the caller's side would let a hung thread hand back its quota
# while it still holds its pool slot, which is the one thing the cap exists to
# prevent. The done callback also fires for a queued call cancelled before it
# started, so that case does not leak a slot either.

#: Env var capping how many ``run_in_thread`` calls one app may have in flight
#: (running or queued) at once. Unset or empty means no cap.
OFFLOAD_MAX_THREADS_PER_APP_ENV = "ATLAN_OFFLOAD_MAX_THREADS_PER_APP"

#: The app a ``run_in_thread`` call is charged to. Bound by the handler layer
#: (``bind_handler_context``) for each handler invocation, and on the
#: consolidated host for every request to an app (``handler.asgi``); otherwise
#: the process's own ``ATLAN_APPLICATION_NAME``. On the host that fallback is
#: the host's name, which is correct for what reaches it: startup and background
#: work that belongs to no single app.
_OFFLOAD_OWNER: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "_OFFLOAD_OWNER", default=None
)

#: Read at call time, not through ``application_sdk.constants``: that module
#: loads ``.env`` and is not part of the api distribution's core.
_APPLICATION_NAME_ENV = "ATLAN_APPLICATION_NAME"

#: Owner used when neither a binding nor ``ATLAN_APPLICATION_NAME`` names the app.
_UNKNOWN_OWNER = "<unknown>"

#: Messages for cap values already reported as invalid, so a bad setting warns
#: once.
_REPORTED_BAD_CAPS: set[str] = set()


@contextlib.contextmanager
def offload_owner(app_name: str) -> Iterator[None]:
    """Charge every ``run_in_thread`` call made in this block to *app_name*.

    The binding is a ContextVar, so it is per task and is inherited by tasks
    created inside the block. An empty *app_name* leaves the fallback in place.
    """
    token = _OFFLOAD_OWNER.set(app_name or None)
    try:
        yield
    finally:
        _OFFLOAD_OWNER.reset(token)


def _current_offload_owner() -> str:
    """The app the current ``run_in_thread`` call is charged to."""
    bound = _OFFLOAD_OWNER.get()
    if bound:
        return bound
    return os.environ.get(_APPLICATION_NAME_ENV, "").strip() or _UNKNOWN_OWNER


def _per_app_cap() -> int | None:
    """The configured per-app cap, or ``None`` when no cap applies.

    Read on every call so a deployment can change it without a code path that
    caches a stale value. An unparseable or non-positive value is logged once
    and ignored rather than raised: raising here would fail every offload in
    the process over a configuration typo.
    """
    cap = env_int(OFFLOAD_MAX_THREADS_PER_APP_ENV, 0, minimum=1, report=_report_bad_cap)
    return cap if cap >= 1 else None


def _report_bad_cap(message: str) -> None:
    if message in _REPORTED_BAD_CAPS:
        return
    _REPORTED_BAD_CAPS.add(message)
    logger.warning("Ignoring env var: %s; offloads are not capped per app", message)


# The process-wide pool for run_in_thread (see the comment above
# ``_blocking_pool_width``). Built here rather than beside its sizing helpers
# because the startup warning reads the per-app cap, defined just above.
_BLOCKING_EXECUTOR = _build_blocking_executor()


class _OffloadSlot:
    """One ``run_in_thread`` call's claim on its app's share of the pool."""

    __slots__ = ("owner", "label", "stranded_at", "finished", "run")

    def __init__(self, owner: str, label: str) -> None:
        self.owner = owner
        self.label = label
        self.stranded_at: float | None = None
        self.finished = False
        #: The activity run this call holds until its thread is done
        #: (``run_holds``), so that run's local files are not swept from under
        #: a stranded thread. ``None`` outside an activity attempt.
        self.run: run_holds.RunKey | None = None


class _AppOffloadLedger:
    """Per-app in-flight and stranded counts for the blocking pool. Thread-safe.

    Mutated from the event loop (claim, strand) and from pool threads (the
    executor future's done callback), hence a ``threading.Lock`` rather than
    anything asyncio-side.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._in_flight: dict[str, int] = {}
        self._stranded: dict[str, int] = {}

    def claim(self, owner: str, label: str, cap: int | None) -> _OffloadSlot | None:
        """Take a slot for *owner*; ``None`` if that would exceed *cap*."""
        with self._lock:
            held = self._in_flight.get(owner, 0)
            if cap is not None and held >= cap:
                return None
            self._in_flight[owner] = held + 1
        return _OffloadSlot(owner, label)

    def strand(self, slot: _OffloadSlot) -> int | None:
        """Record that *slot*'s caller stopped waiting while its thread runs on.

        Returns the owner's stranded count after this one, or ``None`` if the
        thread had already finished (nothing is stranded).
        """
        with self._lock:
            if slot.finished or slot.stranded_at is not None:
                return None
            slot.stranded_at = time.monotonic()
            count = self._stranded.get(slot.owner, 0) + 1
            self._stranded[slot.owner] = count
            return count

    def release(self, slot: _OffloadSlot) -> float | None:
        """Give *slot* back once its thread is done.

        Returns how long the thread ran after being stranded, or ``None`` if it
        was never stranded.
        """
        with self._lock:
            if slot.finished:
                return None
            slot.finished = True
            self._in_flight[slot.owner] = self._in_flight.get(slot.owner, 1) - 1
            if self._in_flight[slot.owner] <= 0:
                del self._in_flight[slot.owner]
            if slot.stranded_at is None:
                return None
            self._stranded[slot.owner] = self._stranded.get(slot.owner, 1) - 1
            if self._stranded[slot.owner] <= 0:
                del self._stranded[slot.owner]
            return time.monotonic() - slot.stranded_at

    def in_flight(self, owner: str) -> int:
        with self._lock:
            return self._in_flight.get(owner, 0)

    def stranded(self) -> dict[str, int]:
        """A snapshot of every app's stranded count, omitting apps at zero."""
        with self._lock:
            return dict(self._stranded)


_LEDGER = _AppOffloadLedger()

#: Lazily-created OTel instruments, keyed by name.
_INSTRUMENTS: dict[str, Any] = {}
_INSTRUMENTS_LOCK = threading.Lock()


def _observe_stranded(_options: Any) -> Iterator[Any]:
    from opentelemetry.metrics import (  # noqa: PLC0415 — only reached from the OTel collection callback
        Observation,
    )

    for owner, count in _LEDGER.stranded().items():
        yield Observation(count, {"app.name": owner})


def _ensure_stranded_gauge() -> None:
    """Register the ``offload.stranded_threads`` gauge, once, on the first strand.

    Observable rather than pushed: the count only matters while it is non-zero,
    and a callback reads the ledger at collection time instead of every strand
    and release writing a sample. Never raises — telemetry must not turn a
    cancellation into a different failure.
    """
    if "stranded" in _INSTRUMENTS:
        return
    with _INSTRUMENTS_LOCK:
        if "stranded" in _INSTRUMENTS:
            return
        try:
            from opentelemetry import (  # noqa: PLC0415 — cold path: only reached on the first strand
                metrics as _otel_metrics,
            )

            _INSTRUMENTS["stranded"] = _otel_metrics.get_meter(
                "application_sdk.runtime"
            ).create_observable_gauge(
                "offload.stranded_threads",
                callbacks=[_observe_stranded],
                unit="1",
                description=(
                    "run_in_thread calls whose caller stopped waiting (timeout or "
                    "cancellation) while the thread is still running and holding a "
                    "blocking-pool slot. Labelled by app; a sustained non-zero value "
                    "names the app whose blocking calls ignore their own deadlines."
                ),
            )
        except Exception:
            _INSTRUMENTS["stranded"] = None
            logger.warning(
                "Could not register offload.stranded_threads; stranded "
                "run_in_thread calls will be logged but not gauged",
                exc_info=True,
            )


def _release_run_hold(slot: _OffloadSlot) -> None:
    """Give back the run hold *slot* took, once."""
    run, slot.run = slot.run, None
    if run is not None:
        run_holds.release(run)


def _on_offload_done(slot: _OffloadSlot) -> None:
    """Executor done callback: release *slot*, reporting a stranded thread's end."""
    _release_run_hold(slot)
    stranded_for = _LEDGER.release(slot)
    if stranded_for is not None:
        logger.info(
            "Stranded offloaded call %s for app %s finished %.1fs after its caller "
            "stopped waiting; its blocking-pool slot is free again",
            slot.label,
            slot.owner,
            stranded_for,
        )


def _abandon(slot: _OffloadSlot, future: "concurrent.futures.Future[Any]") -> None:
    """The caller of *future* stopped waiting: cancel it if queued, else record a strand."""
    if future.cancel():
        # Still queued: it will never start, and the done callback has already
        # given the slot back.
        return
    if future.done():
        return
    count = _LEDGER.strand(slot)
    if count is None:
        return
    _ensure_stranded_gauge()
    logger.warning(
        "Offloaded call %s for app %s outlived its caller; the thread keeps a "
        "blocking-pool slot until the call returns on its own (%d stranded for "
        "this app). Stop it when its caller gives up: check is_cancelled() "
        "between steps of a long loop, register the driver's cancel on "
        "current_cancel_handle() for a single long call, and give the call a "
        "driver-level timeout",
        slot.label,
        slot.owner,
        count,
    )


def _claim_slot(label: str) -> _OffloadSlot:
    """Claim a slot for the current app, or raise if that app is at its cap."""
    owner = _current_offload_owner()
    cap = _per_app_cap()
    slot = _LEDGER.claim(owner, label, cap)
    if slot is not None:
        return slot
    stranded = _LEDGER.stranded().get(owner, 0)
    raise ResourceExhaustedError(
        message=(
            f"App {owner!r} already has {cap} blocking calls in flight "
            f"({stranded} stranded past their caller); refusing {label} rather "
            "than queueing it behind them"
        ),
        resource="offload_threads",
        limit=str(cap),
        observed=str(_LEDGER.in_flight(owner)),
        suggested_action=(
            "Give this app's blocking calls driver-level timeouts so a hung call "
            f"returns its slot, or raise {OFFLOAD_MAX_THREADS_PER_APP_ENV}."
        ),
    )


async def run_in_thread(
    func: Callable[..., T],
    *args: Any,
    offload_timeout: float | None = None,
    **kwargs: Any,
) -> T:
    """Last-resort escape hatch: run a blocking function in a thread pool.

    .. warning::
        **Use only when no async-native alternative exists.** This is the
        bottom of the preference list, not the default tool for "I have I/O
        to do". Per ADR-0010 (async-first design), the SDK runs on Temporal's
        asyncio event loop; blocking the loop breaks auto-heartbeats and
        causes activities to be retried even though they are making progress.

    **Decision order for blocking work (apps and SDK alike):**

    1. **Prefer an async-native library.** If one exists, use it. No
       ``run_in_thread`` needed:

       =========================  ======================  ====================
       Need                       Use (async)             Avoid (blocking)
       =========================  ======================  ====================
       HTTP requests              ``httpx``               ``requests``
       AWS SDK                    ``aioboto3``,           ``boto3``
                                  ``aiobotocore``
       PostgreSQL                 ``asyncpg``             ``psycopg2``
       MySQL                      ``aiomysql``            ``pymysql``
       File I/O                   ``aiofiles``            ``open()``
       =========================  ======================  ====================

    2. **Then check the SDK.** Many helpers are already async — for example,
       ``self.context.storage`` (ObjectStore), ``self.context.state``
       (StateStore), and credential resolution all expose ``await``-able
       methods. Don't wrap them in ``run_in_thread``.
    3. **Only then** fall back to ``run_in_thread`` — and only after
       confirming there is no async-native alternative for the library
       you're calling.

    **Examples of incorrect use (do not do this):**

    .. code-block:: python

        # WRONG — boto3 has aioboto3; use that instead.
        await self.task_context.run_in_thread(s3_client.put_object, ...)

        # WRONG — requests has httpx; use that instead.
        await self.task_context.run_in_thread(requests.get, url, timeout=30)

    **Behavior:**

    - ContextVars (ObjectStore, logger context, correlation ID, infrastructure
      handles) are propagated to the worker thread via
      ``contextvars.copy_context()``. Mutations inside the thread stay
      isolated from the caller (copy semantics).
    - Threads run on a dedicated ``sdk-blocking-*`` pool, separate from
      Temporal's activity pool, to avoid deadlocking the worker.
    - Each call is charged to an app: the handler invocation's app when one is
      bound (see :func:`offload_owner`), else the process's
      ``ATLAN_APPLICATION_NAME``. When ``ATLAN_OFFLOAD_MAX_THREADS_PER_APP`` is set,
      a call that would take its app past that many calls in flight raises a
      retryable ``ResourceExhaustedError`` at once instead of queueing. Unset,
      calls queue as they always have. A call counts against its app until its
      **thread** finishes, not until its caller stops waiting.
    - A call whose caller stops waiting (timeout, cancellation) while its
      thread runs on is *stranded*: logged at WARNING with the callable's name
      and counted per app on the ``offload.stranded_threads`` gauge until the
      thread returns. A call still queued when its caller stops waiting is
      cancelled and never starts.
    - The offload is automatically wrapped in an **unbounded** progress hold
      (ADR-0018), so the stall watchdog never accuses a legitimately long
      blocking call of stalling. Nothing to do at the call site, and nothing
      about a long blocking call behaves differently than it did before the
      watchdog existed. The SDK does not invent a duration for somebody else's
      blocking call, so the watchdog is inactive for the call's whole duration
      and the activity's duration bound is the only thing still holding it.
      If you can say how long you would let this one call run before you would
      rather it failed, declare it — wrap the offload in
      ``holding_progress(label, timeout=...)``
      (:func:`application_sdk.execution.progress.holding_progress`) and a wedged
      call is caught at ``timeout`` + the no-progress budget instead of at the
      backstop. Inside such a block the automatic hold **stands down** and your
      declared allowance governs; the SDK never adds a vouch that would outlive
      the one you asked for.

    **A deadline for the caller: ``offload_timeout``.** Pass
    ``offload_timeout=seconds`` to stop waiting after that long. When it expires,
    the call is treated exactly as if its awaiting task had been cancelled —
    its :class:`CancelHandle` is requested (a registered driver cancel fires
    and :func:`is_cancelled` turns ``True`` inside the thread), a call still
    queued is cancelled and never starts, and a call already running is
    counted *stranded* — and then :class:`TimeoutError` is raised. A
    :class:`TimeoutError` that ``func`` raises itself (``socket.timeout`` is
    one) propagates unchanged. ``None``, the default, waits as long as the
    call runs. ``offload_timeout`` is the one keyword this function keeps for
    itself; every other keyword reaches ``func``, so a driver's own
    ``timeout=`` is never taken from it.

    **A deadline frees the caller, not the thread.** Python cannot stop a
    running thread, so a timed-out call keeps its blocking-pool slot, and its
    app's count against ``ATLAN_OFFLOAD_MAX_THREADS_PER_APP``, until the
    call returns on its own. ``offload_timeout`` is a bound on how long *you*
    wait; it never replaces the driver-level timeout below.

    **CRITICAL: your blocking code MUST have its own timeout.**
    Python threads cannot be forcibly killed. If the wrapped call hangs
    forever, the thread runs forever — this orphans state and consumes
    pool slots even after the activity is retried.

    **Cancelling at the driver.** Cancelling the awaiting task returns control
    at once, but the thread runs on. If the driver can stop the call from
    another thread, bind a :class:`CancelHandle` to ``func``
    (``run_in_thread(handle.bind(func), ...)``) and register the driver's
    cancel on it from inside ``func``; the handle is fired when the awaiting
    task is cancelled or its ``offload_timeout`` expires, and ``CancelledError``
    (or ``TimeoutError``) is raised as usual. The handle travels on the
    callable, never in ``**kwargs``, so every keyword argument other than
    ``offload_timeout`` still reaches ``func``.

    **Every call has a handle.** Without ``bind``, a fresh one is created, and
    code anywhere inside the call reaches it with :func:`current_cancel_handle`
    — so a driver cancel can be registered without passing the handle down.
    It is requested whenever the awaiting task is cancelled, by Temporal or
    locally (``asyncio.timeout``, a ``TaskGroup`` sibling failing), and that
    is what :func:`is_cancelled` reports inside the thread: a long loop checks
    it between steps and returns. It is scoped to this call; the caller, and
    every other offloaded call, still read ``False``.

    Args:
        func: Blocking function to run. MUST have internal timeout handling.
            A :meth:`CancelHandle.bind` result is cancelled at the driver too.
        *args: Positional arguments for ``func``.
        offload_timeout: Seconds to wait for the call before giving up on it, or
            ``None`` (the default) to wait as long as it runs. Bounds the
            caller's wait only; the thread runs on until ``func`` returns.
        **kwargs: Keyword arguments for ``func``, all passed through.

    Returns:
        Result of ``func(*args, **kwargs)``.

    Raises:
        TimeoutError: ``offload_timeout`` elapsed before the call returned. The
            call is cancelled if still queued, otherwise counted stranded.

    See Also:
        - ``docs/adr/0010-async-first-blocking-code.md`` — full rationale.
        - ``self.context.storage`` / ``self.context.state`` — already async.
    """
    if offload_timeout is not None:
        if not math.isfinite(offload_timeout):
            # NaN compares false with everything, so it would pass the spent-
            # budget check below and reach `asyncio.wait`, which may raise on
            # it after the thread has started. `inf` means "no deadline",
            # which is spelled `None`. Refused before anything is submitted.
            raise InvalidInputValueError(
                message=(
                    f"offload_timeout must be a finite number of seconds or None, "
                    f"got {offload_timeout!r}"
                ),
                field="offload_timeout",
                constraint="finite seconds, or None for no deadline",
                value_summary=repr(offload_timeout),
            )
        if offload_timeout <= 0:
            # The caller's budget is already spent: starting the call would only
            # strand a thread the caller will never wait for.
            raise TimeoutError(
                f"run_in_thread was given offload_timeout={offload_timeout}s for "
                f"{_offloaded_callable_name(func)}; the call was not started"
            )
    return await _offload(func, args, kwargs, offload_timeout)


async def _run_in_thread_passthrough(
    func: Callable[P, T], /, *args: P.args, **kwargs: P.kwargs
) -> T:
    """Run *func* exactly like :func:`run_in_thread`, but with no deadline keyword.

    For the ``App`` / ``TaskContext`` wrappers, whose ParamSpec signatures
    promise that every keyword reaches ``func``: through them,
    ``offload_timeout=`` is the callable's own argument, as it was before
    :func:`run_in_thread` gained the keyword, and as F011 assumes.
    """
    return await _offload(func, args, kwargs, None)


async def _offload(
    func: Callable[..., T],
    args: tuple[object, ...],
    kwargs: dict[str, object],
    offload_timeout: float | None,
) -> T:
    """The body of :func:`run_in_thread`; *offload_timeout* is already validated."""
    ctx = contextvars.copy_context()
    # Every call gets a handle, bound or fresh, and the thread can reach it
    # through `current_cancel_handle()` / `is_cancelled()`. Set in the copy, so
    # only this call's thread sees it.
    cancel_handle = _bound_handle(func) or CancelHandle()
    ctx.run(_CURRENT_CANCEL_HANDLE.set, cancel_handle)
    loop = asyncio.get_running_loop()
    # Auto-hold, unbounded (ADR-0018 → *Feeding the tracker*, mechanism 2).
    # `run_in_thread` is a mandatory seam, so this is the one place the SDK can
    # vouch for blocking work for free — and it must vouch without inventing a
    # duration. `func`'s own `timeout=` kwarg is not one: it is per-operation (a
    # `requests` read timeout bounds the gap between socket reads, a
    # `statement_timeout` bounds one statement of many), so a bound derived from
    # it is systematically *smaller* than the call's legitimate duration, and
    # the dominant shape — `run_in_thread(cursor.execute, sql)` — carries no
    # timeout at all. Any fallback tight enough to be useful would be tighter
    # than today's `start_to_close`, i.e. the upgrade would make legitimate long
    # blocking work fail sooner than before. So: unbounded, the watchdog is
    # inactive for the call's duration, the duration backstop owns it, and warn
    # mode reports every closed hold with its observed duration. That residual
    # is accepted and surfaced, not closed.
    call: Callable[[], T] = functools.partial(
        ctx.run, functools.partial(func, *args, **kwargs)
    )
    label = _offloaded_callable_name(func)
    scopes = _OFFLOAD_SCOPES.get()
    if scopes:
        call = _tracked_offload(call, scopes, label)
    # The app's own pool on the consolidated host (``blocking_executor``), else
    # the process-wide one.
    executor = _BLOCKING_EXECUTOR_OVERRIDE.get() or _BLOCKING_EXECUTOR
    # Claimed before the hold opens: an app at its cap fails here at once, with
    # nothing to unwind (FND-2973).
    slot = _claim_slot(label)
    with _auto_hold(_THREAD_HOLD_PREFIX + label, None):
        # Held until the thread is done, not until this caller stops waiting.
        slot.run = run_holds.acquire_current()
        try:
            future = executor.submit(call)
        except BaseException:
            # Never submitted (pool shut down at interpreter exit): no thread
            # will ever release the slot, so release it here.
            _release_run_hold(slot)
            _LEDGER.release(slot)
            raise
        # Released when the *thread* is done — see the containment notes above.
        future.add_done_callback(lambda _done: _on_offload_done(slot))
        if offload_timeout is not None:
            return await _wait_with_deadline(
                future, loop, offload_timeout, cancel_handle, slot
            )
        try:
            return await asyncio.wrap_future(future, loop=loop)
        except asyncio.CancelledError:
            # Non-blocking: any registered action goes to the cancel pool. Also
            # what flips `is_cancelled()` inside the thread, whoever cancelled.
            cancel_handle.request()
            _abandon(slot, future)
            raise


async def _wait_with_deadline(
    future: "concurrent.futures.Future[T]",
    loop: asyncio.AbstractEventLoop,
    offload_timeout: float,
    cancel_handle: CancelHandle,
    slot: _OffloadSlot,
) -> T:
    """Await *future* for at most *offload_timeout* seconds (FND-4109).

    Not ``asyncio.wait_for`` / ``asyncio.timeout``: both report expiry as a
    ``TimeoutError``, which a blocking call raises too (``socket.timeout``), so
    a caller could not tell the SDK's deadline from the driver's own. Waiting
    with ``asyncio.wait`` keeps the two apart: only a future that is not done
    when the wait returns is the deadline. Expiry then takes the same path as
    a cancelled caller, so a timed-out call is cancelled if queued and counted
    stranded if running, exactly as FND-2973 counts any other abandoned call.
    """
    wrapped = asyncio.wrap_future(future, loop=loop)
    try:
        done, _ = await asyncio.wait({wrapped}, timeout=offload_timeout)
    except BaseException:
        # Cancellation, or anything else that stops this wait before the call
        # returns: the caller is gone either way, so abandon the call.
        cancel_handle.request()
        _abandon(slot, future)
        _consume_abandoned(wrapped)
        raise
    if done:
        return wrapped.result()
    cancel_handle.request()
    _abandon(slot, future)
    _consume_abandoned(wrapped)
    raise TimeoutError(
        f"run_in_thread gave up waiting for {slot.label} after {offload_timeout}s; "
        "the thread runs on until the call returns, so give it a driver-level "
        "timeout"
    )


#: The open :func:`tracking_offloads` scopes, innermost last. A tuple rather
#: than one set so a nested scope does not hide its calls from an enclosing one:
#: each ``run_in_thread`` records its marker in every open scope. Tasks copy the
#: context when they are created, so a ``TaskGroup`` opened inside a scope hands
#: the same sets to every child.
_OFFLOAD_SCOPES: contextvars.ContextVar[tuple[set["_OffloadMarker"], ...]] = (
    contextvars.ContextVar("_OFFLOAD_SCOPES", default=())
)


class _OffloadMarker(concurrent.futures.Future[None]):
    """A tracked call's marker, carrying the callable's name for the drain's log."""

    def __init__(self, label: str) -> None:
        super().__init__()
        self.label = label


def _tracked_offload(
    call: Callable[[], T],
    scopes: tuple[set[_OffloadMarker], ...],
    label: str,
) -> Callable[[], T]:
    """Wrap *call* so the open scopes can see whether its thread is still running.

    The asyncio future ``run_in_executor`` returns cannot answer that: cancelling
    the awaiting task cancels it at once, while the thread it stood for runs on.
    The marker is a separate ``concurrent.futures.Future`` the thread itself
    drives — ``RUNNING`` for exactly as long as *call* is executing — so a drain
    waits on the work, not on the task that stopped waiting for it.
    """
    marker = _OffloadMarker(label)
    for pending in scopes:
        pending.add(marker)

    def _forget(done: "concurrent.futures.Future[None]") -> None:
        for pending in scopes:
            pending.discard(done)

    marker.add_done_callback(_forget)

    def _run() -> T:
        # A drain cancels markers still PENDING — calls queued behind a full
        # pool whose caller has already gone — so they never start, rather
        # than being waited on to run work nobody wants.
        if not marker.set_running_or_notify_cancel():
            raise concurrent.futures.CancelledError
        try:
            return call()
        finally:
            marker.set_result(None)

    return _run


@contextlib.contextmanager
def tracking_offloads() -> Iterator[set[_OffloadMarker]]:
    """Record every ``run_in_thread`` call made under this block, in any task.

    Yields the live set of markers for calls that have not finished; pass it to
    :func:`drain_offloads` to wait for them. Calls made in tasks created inside
    the block are recorded too, because a task inherits the context it was
    created in.
    """
    pending: set[_OffloadMarker] = set()
    token = _OFFLOAD_SCOPES.set((*_OFFLOAD_SCOPES.get(), pending))
    try:
        yield pending
    finally:
        _OFFLOAD_SCOPES.reset(token)


async def drain_offloads(
    pending: set[_OffloadMarker],
    *,
    max_no_progress_seconds: float | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> None:
    """Wait until no thread recorded in *pending* is still running, or none is progressing.

    For the unwind path of a fan-out that was cancelled or failed: its tasks
    have stopped awaiting their threads, but the threads have not stopped, and
    whatever they write can land after the caller has moved on — a retry
    included. Calls still queued are cancelled so they never start.

    A cancellation arriving *during* the drain does not cut it short — that
    would reopen the gap being closed — but it is not lost: it is re-raised once
    the drain ends.

    **The drain waits only while it is getting somewhere.** It keeps its own
    stall clock, re-armed each time one of its threads finishes, and gives up
    once that clock reaches the no-progress allowance — the attempt's resolved
    ``max_no_progress_seconds``, the number the stall watchdog applies, or
    :data:`DEFAULT_MAX_NO_PROGRESS_SECONDS` outside an activity. This is
    enforced whatever ``ATLAN_PROGRESS_WATCHDOG`` says, because the alternative
    is not "wait a little longer": the calls drained here (an ``fsync``, a file
    read) take no timeout, so one wedged volume would hold the drain, the
    cancellation it is holding back, and the worker's shutdown behind it
    forever.

    It is deliberately not the attempt's own tracker. That one is re-armed by
    any work in the attempt and vouched for by every other offload's unbounded
    hold, so it cannot say whether *these* threads are moving; only their
    finishing can.

    Giving up is logged at WARNING with the calls still running, and then the
    drain returns — or re-raises the cancellation it was holding — so the
    caller's own failure propagates unchanged. Those threads are not stopped
    (a thread cannot be); a call that later completes can still write.

    Args:
        pending: The live marker set from :func:`tracking_offloads`.
        max_no_progress_seconds: Override for the allowance; tests use it.
        clock: Monotonic time source for the drain's stall clock.
    """
    # list() snapshots under the GIL; worker threads discard as they finish.
    running = [
        marker for marker in list(pending) if not marker.cancel() and not marker.done()
    ]
    if not running:
        return
    budget = max_no_progress_seconds
    if budget is None:
        budget = current_progress_tracker().max_no_progress_seconds
    if budget is None:
        budget = DEFAULT_MAX_NO_PROGRESS_SECONDS

    # Only a drained thread finishing is progress here; see the docstring.
    progress = ProgressTracker(clock=clock)
    waiting = {asyncio.wrap_future(marker): marker for marker in running}
    for marker in running:
        marker.add_done_callback(
            lambda _done, label=marker.label: progress.mark_progress(label)
        )

    cancelled = False
    while True:
        remaining = [w for w, marker in waiting.items() if not marker.done()]
        if not remaining:
            break
        quiet = progress.stalled_for()
        if quiet >= budget:
            logger.warning(
                "Stopped waiting for %d offloaded call(s) that made no progress "
                "for %.0fs: %s. They are still running and may write after the "
                "caller has moved on",
                len(remaining),
                quiet,
                ", ".join(sorted(waiting[w].label for w in remaining)),
            )
            break
        try:
            # Not wait_for: asyncio.wait never cancels what it waits on, so a
            # timeout or a cancellation here leaves the markers untouched.
            await asyncio.wait(
                remaining,
                timeout=budget - quiet,
                return_when=asyncio.FIRST_COMPLETED,
            )
        except asyncio.CancelledError:
            cancelled = True
    if cancelled:
        raise asyncio.CancelledError


def submit_in_thread(
    func: Callable[..., Any], *args: Any, **kwargs: Any
) -> "concurrent.futures.Future[Any]":
    """Run a blocking *cleanup* call on the offload pool without awaiting it.

    ``run_in_thread`` is the primitive to reach for. This is its narrow
    companion for one specific problem: **cleanup that cancellation must not be
    able to skip.** An ``await`` inside a ``finally`` is itself a cancellation
    point, so a cancelled coroutine can be cut off before its own cleanup runs
    and leak whatever it was holding. Submitting instead of awaiting takes the
    event loop out of the path entirely: the call is handed to the pool and runs
    to completion whether or not the caller survives — and, because it is not on
    the loop, it may block on a lock held by an orphaned worker thread.

    Nothing awaits the result, so a failure has nowhere to surface. It is logged
    here rather than being swallowed by an unretrieved future.

    Use only for short, self-contained cleanup — closing a handle, releasing a
    lock — whose result no caller needs. Anything a caller must observe, or must
    know has finished before the next step, belongs in ``run_in_thread``.

    Args:
        func: Blocking cleanup callable.
        *args: Positional arguments for ``func``.
        **kwargs: Keyword arguments for ``func``.

    Returns:
        The pool future, for callers (in practice, tests) that want to wait on
        it. A cancelled future means the pool was already shut down and the call
        never ran. Ignoring the return value is the normal case.
    """
    ctx = contextvars.copy_context()
    # Cleanup submitted from inside an offloaded call must not inherit that
    # call's handle: it runs to completion whether or not its caller survives,
    # so `raise_if_offload_abandoned()` never stops it. (The Temporal activity
    # context still travels with the copy, so inside a cancelled activity the
    # public `is_cancelled()` does report that activity's cancel.)
    ctx.run(_CURRENT_CANCEL_HANDLE.set, None)
    executor = _BLOCKING_EXECUTOR_OVERRIDE.get() or _BLOCKING_EXECUTOR
    try:
        future = executor.submit(ctx.run, functools.partial(func, *args, **kwargs))
    except RuntimeError:
        # The pool refuses work only once it has been shut down, which happens
        # at interpreter exit. Nothing is left running to clean up after, and the
        # OS reclaims whatever the process was holding — so this is ordinary
        # shutdown ordering rather than a failure, and a caller unwinding in a
        # ``finally`` must not have an exception raised at it here.
        logger.debug(
            "Offload pool is shut down; skipped detached cleanup call to %r",
            getattr(func, "__qualname__", func),
            exc_info=True,
        )
        skipped: concurrent.futures.Future[Any] = concurrent.futures.Future()
        skipped.cancel()
        return skipped
    future.add_done_callback(_report_detached_failure)
    return future


def _report_detached_failure(future: "concurrent.futures.Future[Any]") -> None:
    """Log a detached cleanup failure, since no caller will ever await it."""
    if future.cancelled():
        return
    error = future.exception()
    if error is not None:
        logger.warning(
            "Detached cleanup call failed: %s: %s",
            type(error).__name__,
            error,
            exc_info=error,
        )


# Executor for work that must not be able to take the worker down with it.
#
# Why a process, not a thread?
#   A native fault (SIGSEGV in a C extension) is not a Python exception: it
#   bypasses every try/except and kills the whole process. In a thread that
#   means the Temporal worker dies mid-poll. In a child process the kernel
#   kills only the child, and the parent observes an ordinary, catchable
#   BrokenProcessPool.
#
# Why spawn, not fork?
#   fork() in a multi-threaded process (a Temporal worker always is) copies a
#   single thread but every lock, in whatever state the other threads left
#   them — a deadlock/corruption factory. spawn starts a clean interpreter.
#
# Lazy, keyed by width, and reaped when idle: callers passing the same
# max_workers share one ProcessPoolExecutor of that width, created on first use;
# distinct widths get distinct pools, so discarding one width's pool on a crash
# never disturbs another's. Processes that never need isolation never pay for a
# child.
#
# Why reaped (FND-4278)? Each spawn child re-imports the parent's main module
# and the decode stack — ~175 MiB apiece before it decodes a byte — and a pool
# never shut down keeps every child it ever started for the worker's lifetime:
# ~700 MiB of idle children sitting under the pod's memory limit after a single
# burst of uploads. So once a pool has had nothing in flight for
# FAULT_ISOLATION_IDLE_SECONDS it is shut down and its children exit; the next
# call spawns afresh. That spawn cost lands on best-effort work with a
# minutes-long timeout, which is the right side of the trade.
#
# Why not ``max_tasks_per_child=1``? CPython replaces a retired child eagerly,
# as soon as the old one exits, not when the next task arrives — so the pool
# still holds max_workers idle children between bursts. It only trades a warm
# child for a cold one; it does not give the memory back.
#
# Concurrency: the default pool runs several children so concurrent best-effort
# callers decode in PARALLEL, not serialised behind one child. Isolation here is
# purely fault containment. It was introduced while msgspec 0.20.0 could
# segfault on concurrent decode (CNCT-85); that bug was same-process and the
# lock now pins 0.21.1, which fixes it. Isolation stays the default anyway:
# ADR-0017's reason is that a native fault in *any* C extension on the decode
# path must not take the worker down, and that holds whatever the msgspec
# version. Now that the children exist only while there is work, keeping them
# costs spawn latency, not resident memory.
#
# Width: ``min(4, CPUs available to the container)`` — the CFS quota, not
# ``os.cpu_count()``, which reports the node's cores. A caller that wants to
# bound — or serialise (max_workers=1) — its own work passes an explicit width.
# (A crash in any one child breaks the whole ProcessPoolExecutor — inherent to
# the executor — so concurrent callers on that width then see BrokenProcessPool;
# for best-effort work that is a benign skip. A caller's timeout or cancel kills
# the whole pool the same way, but there the culprit is known, so each sibling it
# took down retries once on a fresh pool instead — FND-6144.)
_MAX_DEFAULT_PROCESS_POOL_WIDTH = 4

#: Env var: seconds a fault-isolation pool with nothing in flight keeps its
#: children before shutting down. ``0`` shuts it down as soon as it goes idle.
FAULT_ISOLATION_IDLE_SECONDS_ENV = "ATLAN_FAULT_ISOLATION_IDLE_SECONDS"
_DEFAULT_FAULT_ISOLATION_IDLE_SECONDS = 30.0
_REPORTED_BAD_IDLE_SECONDS: set[str] = set()


@functools.cache
def _default_process_pool_max_workers() -> int:
    """``min(4, CPUs the container may use)``, read once per process."""
    return min(_MAX_DEFAULT_PROCESS_POOL_WIDTH, available_cpus())


def _idle_seconds() -> float:
    """The configured idle period, read on every release so it can be retuned.

    An unparseable or negative value is logged once and replaced by the
    default rather than raised: raising here would fail isolated work over a
    configuration typo.
    """
    return env_float(
        FAULT_ISOLATION_IDLE_SECONDS_ENV,
        _DEFAULT_FAULT_ISOLATION_IDLE_SECONDS,
        minimum=0.0,
        report=_report_bad_idle_seconds,
    )


def _report_bad_idle_seconds(message: str) -> None:
    if message in _REPORTED_BAD_IDLE_SECONDS:
        return
    _REPORTED_BAD_IDLE_SECONDS.add(message)
    logger.warning("Ignoring env var: %s", message)


class _IsolationPool:
    """One width's executor and its in-flight count. Guarded by the pools lock.

    ``in_flight`` counts submitted calls until their *child* finishes, not until
    their caller stops waiting: a cancelled caller's child is killed, but
    until it has exited it still counts, so an idle reap never races the kill.
    ``idle_generation`` invalidates an idle timer the moment new work arrives,
    so a timer that fires late can never reap a pool that has been busy since.
    ``reaped`` is set once an idle shutdown has joined every child, so a reader
    can observe the children's exit without calling ``waitpid`` itself (a second
    ``waitpid`` racing the executor's own join can misreport a reaped child as
    still running).

    ``discarded_by`` names the caller whose cancel or timeout discarded the
    pool, set before its children are killed. A sibling whose child died in that
    kill reads it to tell the discard was not its own fault and retry; it stays
    ``None`` for a discard after a native crash, which cannot be pinned on one
    call.
    """

    __slots__ = (
        "executor",
        "in_flight",
        "idle_generation",
        "idle_timer",
        "reaped",
        "discarded_by",
    )

    def __init__(self, max_workers: int) -> None:
        self.executor = concurrent.futures.ProcessPoolExecutor(
            max_workers=max_workers,
            mp_context=multiprocessing.get_context("spawn"),
        )
        self.in_flight = 0
        self.idle_generation = 0
        self.idle_timer: threading.Timer | None = None
        self.reaped = threading.Event()
        self.discarded_by: object | None = None

    def stop_idle_timer(self) -> None:
        self.idle_generation += 1
        if self.idle_timer is not None:
            self.idle_timer.cancel()
            self.idle_timer = None


_PROCESS_POOLS: dict[int, _IsolationPool] = {}
_PROCESS_POOLS_LOCK = threading.Lock()


def _acquire_process_pool(max_workers: int) -> _IsolationPool:
    """The width-``max_workers`` pool, with one more call counted in flight."""
    with _PROCESS_POOLS_LOCK:
        pool = _PROCESS_POOLS.get(max_workers)
        if pool is None:
            pool = _IsolationPool(max_workers)
            _PROCESS_POOLS[max_workers] = pool
        pool.in_flight += 1
        pool.stop_idle_timer()
        return pool


def _release_process_pool(max_workers: int, pool: _IsolationPool) -> None:
    """Count one call out; start the idle timer when the pool has none left."""
    with _PROCESS_POOLS_LOCK:
        pool.in_flight -= 1
        if pool.in_flight or _PROCESS_POOLS.get(max_workers) is not pool:
            return
        pool.stop_idle_timer()
        timer = threading.Timer(
            _idle_seconds(),
            _reap_idle_pool,
            args=(max_workers, pool, pool.idle_generation),
        )
        timer.daemon = True
        timer.name = f"sdk-isolation-idle-{max_workers}"
        pool.idle_timer = timer
        timer.start()


def _reap_idle_pool(max_workers: int, pool: _IsolationPool, generation: int) -> None:
    """Shut the pool down if it is still the live, idle pool this timer was for."""
    with _PROCESS_POOLS_LOCK:
        if (
            pool.in_flight
            or pool.idle_generation != generation
            or _PROCESS_POOLS.get(max_workers) is not pool
        ):
            return
        del _PROCESS_POOLS[max_workers]
        pool.idle_timer = None
    # Outside the lock: a caller arriving now builds a fresh pool rather than
    # waiting for this one's children to exit. Nothing is queued or running, so
    # the children take the sentinel and exit, and joining them leaves no zombie.
    pool.executor.shutdown(wait=True)
    pool.reaped.set()


def _discard_process_pool(
    max_workers: int, pool: _IsolationPool, *, by: object | None = None
) -> None:
    """Drop ``pool`` (and kill its children) so the next call at this width
    starts fresh.

    ``by`` is the caller whose cancel or timeout forced the discard; ``None``
    after a native crash. It is recorded only by the discard that removes the
    live pool, before any child is killed, so every sibling that then sees the
    pool break can read it. A later discard of a pool already removed — say a
    timeout racing a crash another caller has already handled — records
    nothing, so a crash is never mistaken for a peer's discard and retried.
    """
    with _PROCESS_POOLS_LOCK:
        if _PROCESS_POOLS.get(max_workers) is pool:
            del _PROCESS_POOLS[max_workers]
            pool.discarded_by = by
        pool.stop_idle_timer()
    _kill_pool_children(pool.executor)


# Set once _kill_pool_children has warned that it found no way to kill a hung
# child, so a long-lived worker does not repeat the warning on every timeout.
_KILL_UNSUPPORTED_WARNED = threading.Event()


def _kill_pool_children(executor: concurrent.futures.ProcessPoolExecutor) -> None:
    """Kill every child of ``executor`` (a hung one included), then shut it down.

    ``shutdown()`` never kills a *running* child (e.g. one hung past a
    timeout), so this reaches for a kill:

    * ``kill_workers()`` (public since CPython 3.14). It cancels still-queued
      futures, which a foreign caller sees as ``CancelledError``;
      ``run_fault_isolated`` converts that back to ``BrokenProcessPool``, so
      the caller still gets the catchable exception the contract promises.
    * Otherwise the internal ``_processes`` table (``None`` once the pool is
      broken). Kill the children BEFORE ``shutdown()``: a dead child is the
      pool's well-trodden unwind path — the manager thread sees it, marks the
      pool broken, resolves every still-queued work item with
      ``BrokenProcessPool``, and every internal thread exits. The reverse
      order (shutdown, then kill) strands a manager/feeder thread on a lock
      and hangs interpreter exit. No ``cancel_futures=True``, for the same
      reason as above.

    If neither exists (a CPython that renamed the private table, before the
    public API), the hung child keeps running until it finishes — warned once
    rather than silent. ``test_isolation_pool_exposes_a_kill`` fails by name on
    such a Python.
    """
    kill_workers = getattr(executor, "kill_workers", None)
    if callable(kill_workers):
        kill_workers()
        return
    if hasattr(executor, "_processes"):
        for process in list((executor._processes or {}).values()):
            process.kill()
    elif not _KILL_UNSUPPORTED_WARNED.is_set():
        _KILL_UNSUPPORTED_WARNED.set()
        logger.warning(
            "ProcessPoolExecutor has neither kill_workers() nor _processes on "
            "this Python; a timed-out isolated child keeps running until it "
            "finishes"
        )
    executor.shutdown(wait=False)


def _retire_single_use_pool(pool: _IsolationPool) -> None:
    """Shut a ``fresh_child=True`` pool down once its one call's child is done.

    Runs from the child future's done callback, which fires on the executor's
    own manager thread — joining the children there would deadlock, so the
    join happens on a short-lived daemon thread. ``reaped`` is set once every
    child has exited, as for an idle-reaped pool.
    """

    def _join() -> None:
        pool.executor.shutdown(wait=True)
        pool.reaped.set()

    threading.Thread(
        target=_join, name="sdk-isolation-fresh-retire", daemon=True
    ).start()


async def run_fault_isolated(
    func: Callable[..., T],
    *args: Any,
    timeout: float | None = None,
    max_workers: int | None = None,
    fresh_child: bool = False,
    **kwargs: Any,
) -> T:
    """Run ``func`` in an isolated child process (native-crash containment).

    The mechanism layer. Unlike :func:`run_in_thread`, this survives faults that
    are not Python exceptions: if ``func`` segfaults a C extension, only the
    child dies and the caller gets a catchable :class:`BrokenProcessPool`. Use it
    for work whose native fault must never take the worker process down.

    This *raises* on failure (``BrokenProcessPool`` / ``TimeoutError``) — the
    caller decides what to do. For non-essential work that should be silently
    skipped on failure, prefer :func:`run_best_effort`, which wraps this and
    swallows failures. Essential work — where a failure should fail the activity
    — should not be isolated per-call at all; run it in-process or via
    :func:`run_in_thread` and let Temporal/k8s recover a crash.

    Constraints that :func:`run_in_thread` does not have:

    - ``func``, ``args``, ``kwargs`` and the return value must be picklable;
      ``func`` must be a module-level function (pickled by reference).
    - ContextVars do **not** propagate — the child is a fresh interpreter.
      Have the child return data and log from the parent.
    - The child imports ``func``'s module on first use. Children are pooled
      while calls keep arriving and exit once the pool has been idle for
      ``ATLAN_FAULT_ISOLATION_IDLE_SECONDS`` (default 30), so a call after a
      quiet spell pays a fresh spawn and import; idle children never hold
      memory for the worker's lifetime.

    Like :func:`run_in_thread`, the call is automatically wrapped in a progress
    hold (ADR-0018) so an isolated call — which emits nothing at all until the
    child returns — is never read as a stall. Here the hold is *bounded* by
    ``timeout`` when one is given, because that number is already a wall-clock
    kill enforced below; ``timeout=None`` gives an unbounded hold, matching its
    "wait forever" semantics.

    Args:
        func: Module-level function to run in the child.
        timeout: Seconds to wait before killing the child and raising
            ``TimeoutError``. ``None`` waits forever.
        max_workers: Width of the (width-keyed) process pool this call runs on.
            ``None`` (default) uses ``min(4, CPUs available to the container)``
            — the cgroup CPU limit, not the node's core count — so concurrent
            callers decode in parallel. Pass ``1`` to opt into sequential execution —
            all ``max_workers=1`` callers share a single child and queue behind
            one another; pass another integer to bound concurrency at a
            different width. Must be >= 1.
        fresh_child: Run on a single-use child that serves this call only and exits
            as soon as it finishes, instead of a pooled one. A pooled child
            serves every call that arrives within the idle period, and the
            peak heap one call leaves behind stays resident into the next. Use
            ``fresh_child=True`` for heavy calls made back to back — each step then
            starts on an empty heap, and the memory is returned the moment the
            call ends rather than after the idle period. Costs one spawn and
            import per call. Never shared, so no other caller can queue behind
            it or discard it. ``max_workers`` must be ``None`` or ``1``.

    A concurrent caller's timeout or cancellation discards the shared pool it
    ran on, killing every child in it. A call whose child dies that way is run
    once more on a fresh pool, within what is left of its own ``timeout``, so
    one activity's cancel does not fail its siblings' work. ``func`` may
    therefore start twice; it must be safe to re-run (a pure decode or scan
    is).

    Raises:
        BrokenProcessPool: The child died abnormally (native crash), or the
            pool was discarded by concurrent callers' timeouts or cancels twice
            in a row (or once with no ``timeout`` budget left to retry in).
            That pool is discarded; the next call at this width gets a fresh
            child.
        TimeoutError: ``timeout`` elapsed. The child is killed and the pool
            discarded.
        asyncio.CancelledError: The caller was cancelled. A call still queued
            is withdrawn; one already handed to a child is killed and its pool
            discarded, as on a timeout, so the child never runs on past its
            caller. Concurrent calls on that pool retry, as above.
        InvalidInputValueError: ``max_workers`` is < 1, or is neither ``None``
            nor ``1`` with ``fresh_child=True`` (also a ``ValueError``).
    """
    if fresh_child and max_workers not in (None, 1):
        raise InvalidInputValueError(
            message=f"fresh_child=True runs on a single-use width-1 child; got max_workers={max_workers}",
            field="max_workers",
            constraint="None or 1 when fresh_child=True",
            value_summary=str(max_workers),
        )
    if fresh_child:
        workers = 1
    else:
        workers = (
            _default_process_pool_max_workers() if max_workers is None else max_workers
        )
    if workers < 1:
        raise InvalidInputValueError(
            message=f"max_workers must be >= 1, got {workers}",
            field="max_workers",
            constraint=">= 1",
            value_summary=str(workers),
        )
    loop = asyncio.get_running_loop()
    # One deadline for the whole call, so a retry after a peer's discard (below)
    # spends what is left of `timeout` rather than a fresh one.
    deadline = None if timeout is None else loop.time() + timeout
    caller = _IsolatedCaller()
    # Auto-hold, bounded by this call's own `timeout` (ADR-0018 → *Feeding the
    # tracker*, mechanism 2 — the same treatment as `run_in_thread`, since this
    # is the SDK's other offload seam and an isolated call emits nothing at all
    # until the child returns; the SDK's own default `timeout` for the upload
    # validation scan is 600s, well past any plausible no-progress budget).
    #
    # Bounded rather than unbounded because unlike `run_in_thread` there is a
    # real wall-clock number here and it belongs to *this* function, not to
    # `func`: the attempt below enforces `timeout` by killing the child and
    # raising `TimeoutError`, so it means precisely what `enter_hold`'s allowance
    # means — how long the caller would let this one operation run before it
    # would rather it failed. What ADR-0018 rejects is deriving a bound from the
    # *callee's* per-operation kwargs, which is a different number.
    # `timeout=None` still means an unbounded hold, matching `None`'s "wait
    # forever" here.
    #
    # Inside a `holding_progress` block this stands down like `run_in_thread`'s
    # does — see `_auto_hold`. Harmless even when this call's own `timeout` is
    # tighter than the declared allowance: `timeout` is enforced here by killing
    # the child, so the call returns at its deadline whether or not a hold is
    # watching.
    with _auto_hold(_ISOLATED_HOLD_PREFIX + _offloaded_callable_name(func), timeout):
        call = functools.partial(func, *args, **kwargs)
        pool, release = _isolation_pool_for(workers, fresh_child)
        try:
            result = await _run_isolated_attempt(
                call, workers, pool, release, deadline, caller
            )
        except BrokenProcessPool:
            # Another caller's cancel or timeout killed this call's child (or
            # withdrew it from the queue) through no fault of its own (FND-6144):
            # run it once more on a fresh pool. Once only — a second discard
            # propagates — so a worker cancelling call after call cannot keep
            # this one going for ever. A native crash is never retried.
            if not _discarded_by_peer(pool, caller) or (
                deadline is not None and loop.time() >= deadline
            ):
                raise
            logger.info(
                "Isolated call %s was discarded by a concurrent caller's cancel "
                "or timeout; retrying it once on a fresh pool",
                _offloaded_callable_name(func),
            )
            pool, release = _isolation_pool_for(workers, fresh_child)
            result = await _run_isolated_attempt(
                call, workers, pool, release, deadline, caller
            )
        if isinstance(result, _TimedOut):
            raise TimeoutError(f"run_fault_isolated timed out after {timeout}s")
        return result


class _IsolatedCaller:
    """Identity of one ``run_fault_isolated`` call, kept across its retry.

    A pool records which caller discarded it, so a sibling whose child died in
    that discard can tell it was someone else's cancel or timeout, not its own
    crash.
    """

    __slots__ = ()


class _TimedOut:
    """An attempt's result when the call's deadline passed: its child is
    already killed, and ``run_fault_isolated`` raises ``TimeoutError``."""

    __slots__ = ()


_TIMED_OUT = _TimedOut()


def _discarded_by_peer(pool: _IsolationPool, caller: _IsolatedCaller) -> bool:
    """Whether another caller's cancel or timeout discarded ``pool``.

    False after a native crash, which cannot be pinned on one call: a sibling
    whose pool broke that way surfaces ``BrokenProcessPool`` without a retry.
    """
    return pool.discarded_by is not None and pool.discarded_by is not caller


async def _run_isolated_attempt(
    call: Callable[[], T],
    workers: int,
    pool: _IsolationPool,
    release: Callable[[], None],
    deadline: float | None,
    caller: _IsolatedCaller,
) -> T | _TimedOut:
    """Run ``call`` once on ``pool``; ``release`` counts it back out.

    Returns :data:`_TIMED_OUT` once ``deadline`` passes (the child is already
    killed). See ``run_fault_isolated`` for everything else.
    """
    loop = asyncio.get_running_loop()
    try:
        child_future = pool.executor.submit(call)
    except OSError as error:
        # Never submitted: nothing will release the in-flight count, so
        # release it here (as below).
        release()
        if not _executor_is_broken(pool.executor):
            raise
        # The pool broke under this submit (FND-6248). On CPython 3.11 the
        # manager thread marks the pool broken and closes the call queue's
        # reader without holding the lock submit() holds, so a submit already
        # past its broken check can still be spawning a child, which pickles
        # that closed reader and raises OSError('handle is closed'). That is a
        # broken pool, not this call's failure: surface the exception the
        # contract promises, and discard the pool as the await path does.
        # submit() never runs ``func``, so this can't hide an OSError of the
        # caller's own.
        _discard_process_pool(workers, pool)
        raise BrokenProcessPool(
            "process pool broke while this call was being submitted"
        ) from error
    except BaseException:
        # Never submitted (pool broken or shut down): nothing will release the
        # in-flight count, so release it here.
        release()
        raise
    # Released when the *child* is done, not when this caller stops waiting.
    child_future.add_done_callback(lambda _done: release())
    future = asyncio.wrap_future(child_future, loop=loop)
    try:
        return await _await_isolated_child(future, workers, pool, deadline, caller)
    except asyncio.CancelledError:
        # The caller was cancelled (activity cancel, heartbeat timeout, worker
        # drain) while its child was queued or running. Only foreign
        # cancellations are converted in _await_isolated_child, so this is the
        # caller's own. A running executor call cannot be cancelled, so left
        # alone the child would run on past ``timeout``, holding its memory and
        # the pool slot the retried attempt needs. A call still queued is
        # simply withdrawn; one already handed to a child gets the same kill as
        # a timeout. That kill takes down every child of a shared pool;
        # concurrent callers on this width see the discard is ours and retry
        # once (FND-6144).
        if not child_future.cancel() and not child_future.done():
            _discard_process_pool(workers, pool, by=caller)
        _consume_abandoned(future)
        raise


def _executor_is_broken(executor: concurrent.futures.ProcessPoolExecutor) -> bool:
    """Whether ``executor`` has marked itself broken (a child died abruptly).

    Reads the private ``_broken`` flag that ``submit()`` itself checks; there is
    no public equivalent. ``test_isolation_pool_exposes_a_broken_flag`` fails by
    name on a CPython that renames it. Until it does, a missing flag reads as
    not broken, so the OSError propagates unchanged.
    """
    return bool(getattr(executor, "_broken", False))


def _isolation_pool_for(
    workers: int, fresh_child: bool
) -> tuple[_IsolationPool, Callable[[], None]]:
    """The pool one isolated call runs on, and how to count it back out."""
    if fresh_child:
        # Never registered in _PROCESS_POOLS, so no other caller can reach it
        # or discard it; _discard_process_pool leaves the shared width-1 pool
        # alone for the same reason.
        single = _IsolationPool(1)
        return single, lambda: _retire_single_use_pool(single)
    shared = _acquire_process_pool(workers)
    return shared, lambda: _release_process_pool(workers, shared)


async def _await_isolated_child(
    future: asyncio.Future[T],
    workers: int,
    pool: _IsolationPool,
    deadline: float | None,
    caller: _IsolatedCaller,
) -> T | _TimedOut:
    """Wait for a submitted child, enforcing ``deadline``.

    Turns a foreign cancel into a broken pool. The caller's own cancellation
    propagates to ``_run_isolated_attempt``.
    """
    loop = asyncio.get_running_loop()
    if deadline is not None:
        # Not asyncio.wait_for: on timeout it cancels the future and then
        # waits for the cancellation to land — but a running executor call
        # cannot be cancelled, so wait_for would hang exactly when the child
        # hangs. asyncio.wait just stops waiting; we then kill the child
        # ourselves.
        remaining = max(0.0, deadline - loop.time())
        done, _ = await asyncio.wait({future}, timeout=remaining)
        if not done:
            _discard_process_pool(workers, pool, by=caller)
            _consume_abandoned(future)
            return _TIMED_OUT
    try:
        return await future
    except BrokenProcessPool:
        _discard_process_pool(workers, pool)
        raise
    except asyncio.CancelledError:
        task = asyncio.current_task()
        if task is not None and task.cancelling():
            raise  # the caller's own cancel: _run_isolated_attempt handles it
        # Foreign cancellation: a concurrent caller's discard
        # (kill_workers() withdraws still-queued futures) while this call
        # was still queued. From this caller's perspective that is exactly
        # a broken pool — surface it as the catchable exception the
        # contract promises, never CancelledError.
        raise BrokenProcessPool(
            "process pool was discarded while this call was queued"
        ) from None


def _consume_abandoned(future: asyncio.Future[Any]) -> None:
    """Retrieve an abandoned call's eventual outcome so asyncio never logs it.

    A killed child resolves the future with ``BrokenProcessPool`` after its
    caller stopped waiting; without this, asyncio logs "exception was never
    retrieved".
    """
    future.add_done_callback(lambda f: None if f.cancelled() else f.exception())


async def run_best_effort(
    func: Callable[..., T],
    *args: Any,
    label: str,
    logger: Any,
    timeout: float | None = None,
    max_workers: int | None = None,
    **kwargs: Any,
) -> T | None:
    """Run non-essential native work fault-isolated; never let it break the caller.

    The policy layer over :func:`run_fault_isolated`. Runs ``func`` in an
    isolated child process and, on *any* failure — a native crash
    (``BrokenProcessPool``), a ``timeout``, or an ordinary exception — logs a
    warning via ``logger`` and returns ``None`` rather than propagating. This is
    the SDK's sanctioned home for *best-effort* native work: work whose result is
    used when present and safely skipped when absent, and which must never crash
    or fail the worker (e.g. the warn-only upload validation scan). Essential
    work — where a failure *should* fail the activity — must not use this.

    A genuine caller cancellation (``asyncio.CancelledError`` from cooperative
    task cancellation) is deliberately **not** swallowed — it propagates.

    Args:
        func: Module-level function to run in the child. Same picklability /
            ContextVar constraints as :func:`run_fault_isolated`.
        label: Human label for the work, interpolated into the warning
            (e.g. ``"Transformed-asset validation"``).
        logger: The caller's logger, so the warning is attributed to the
            caller's module (OTel source) rather than this one.
        timeout: Seconds before the child is killed and the run is skipped.
        max_workers: Pool width, forwarded to :func:`run_fault_isolated`. ``None``
            uses the default ``min(4, CPUs available to the container)``; pass
            ``1`` to serialise this work.

    Returns:
        ``func``'s result, or ``None`` if the run crashed, timed out, or errored.
    """
    try:
        return await run_fault_isolated(
            func, *args, timeout=timeout, max_workers=max_workers, **kwargs
        )
    except BrokenProcessPool:
        logger.warning(
            "%s subprocess died or was discarded (a native fault in a "
            "dependency, or concurrent calls' timeouts or cancels twice in a "
            "row); continuing without it",
            label,
            exc_info=True,
        )
    except TimeoutError:
        logger.warning(
            "%s timed out after %ss; continuing without it",
            label,
            timeout,
            exc_info=True,
        )
    except Exception:  # best-effort work must never break the caller
        logger.warning("%s skipped due to an unexpected error", label, exc_info=True)
    return None


#: Names this module re-exported before it moved to the light logger; served on
#: first access (the worker's structured logger class — absent on an api-only
#: install, which never asks for it).
_LAZY: dict[str, tuple[str, str]] = {
    "AtlanLoggerAdapter": (
        "application_sdk.observability.logger_adaptor",
        "AtlanLoggerAdapter",
    ),
}


def __getattr__(name: str) -> Any:
    target = _LAZY.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    import importlib  # noqa: PLC0415 — only for the lazy names above

    value = getattr(importlib.import_module(target[0]), target[1])
    globals()[name] = value
    return value
