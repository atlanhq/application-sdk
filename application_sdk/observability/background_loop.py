"""The one background event loop that runs every periodic observability flush.

Before this module each sink started its own: the log adapter a
``new_event_loop`` + ``run_forever`` thread, the metrics and traces adapters a
task on whatever loop was running or else an ``asyncio.run`` thread, the sizing
sink a hand-made loop on a thread, and the Segment client a dedicated thread and
loop it waited up to 5 s to come up. Up to five loops, each with its own
cadence and its own (or no) shutdown, so no single bound covered the final
flushes at exit.

Now one daemon thread (``atlan-observability-loop``) runs one loop, started on
first use. Long-lived work is started with :meth:`ObservabilityLoop.start`,
which returns a :class:`BackgroundTask` handle. :meth:`ObservabilityLoop.shutdown`
runs once at interpreter exit (a threading-exit hook, see the end of this
module) and stops everything within one bound,
``OBSERVABILITY_SHUTDOWN_TIMEOUT_SECONDS``:

1. started tasks are cancelled once each, in ascending ``stop_order`` stages:
   a stage is cancelled only after the one before it has finished. The
   periodic flushes (stage 0) make their final flush in their
   ``CancelledError`` handler, which for metrics drains the Segment queue;
   the Segment worker (stage 1) then sends its last batch and closes the HTTP
   client those drains used;
2. every other task on the loop (a batch flush ``add_record`` started there) is
   awaited, never cancelled, because cancelling one deletes its half-written
   file and loses the batch;
3. the loop stops and the thread is joined with what is left of the bound.

After ``fork()`` the child gets a fresh lock and no loop; the next
:meth:`ObservabilityLoop.start` starts the child's own thread. Callbacks
registered with :func:`register_after_fork` (the sinks restart their
periodic flushes, the Segment client drops its worker) run in the child
after that reset.

Two pieces of background work deliberately stay off this loop. The console
writer (``console_sink``) is a plain thread because its whole job is a blocking
``write()`` to stdout; on this loop a stalled pipe would stall every flush. The
OTLP log exporter's batch thread belongs to the OpenTelemetry SDK.
"""

from __future__ import annotations

import asyncio
import atexit
import concurrent.futures

# Imported here, not left to ``concurrent.futures``' lazy loading: its
# threading-exit hook must be registered before ours (see the end of the module).
import concurrent.futures.thread  # noqa: F401
import contextvars
import logging
import os
import sys
import threading
import time
from collections.abc import Callable, Coroutine
from typing import Any

from application_sdk.constants import OBSERVABILITY_SHUTDOWN_TIMEOUT_SECONDS

__all__ = [
    "BackgroundTask",
    "observability_loop",
    "ObservabilityLoop",
    "register_after_fork",
    "THREAD_NAME",
]


THREAD_NAME = "atlan-observability-loop"

# How long the exit hook waits for other threads to leave a tracked loop's
# ``call_soon_threadsafe``. A call never blocks (the self-pipe write is
# non-blocking), so this only covers a thread the OS has not scheduled yet.
_THREADSAFE_CALLS_TIMEOUT_SECONDS = 1.0

_threadsafe_calls = 0
_threadsafe_calls_lock = threading.Lock()


if sys.platform == "win32":
    _DefaultEventLoop = asyncio.ProactorEventLoop
else:
    _DefaultEventLoop = asyncio.SelectorEventLoop


class _ExitSafeEventLoop(_DefaultEventLoop):
    """The default event loop, counting the threads inside ``call_soon_threadsafe``.

    obstore runs each ``*_async`` call on its own tokio threads and resolves
    the awaiting future from there with ``loop.call_soon_threadsafe``.
    Holding the GIL, that call queues the callback and then writes the loop's
    self-pipe, which releases the GIL. The awaiting coroutine can then resume
    and the process exit before the tokio thread takes the GIL back. On Python
    3.13 and earlier, a thread taking the GIL while the interpreter finalizes
    is ended with ``pthread_exit``, which cannot unwind through Rust frames:
    the process aborts (SIGABRT), printing nothing (FND-5618).

    A completed call is counted before its awaiter can resume, because the
    awaiter resumes only through the callback the call queues. Two waits use
    the count. :meth:`close` waits for the calls on this loop, so a temporary
    loop (the upload fallback after the observability loop has shut down, the
    logger's synchronous flush) never hands its thread back while one is in
    flight, however late at exit it ran. :func:`_run_exit_flushes` waits for
    the calls on every such loop, as a backstop for a loop not yet closed.
    """

    # Calls inside ``call_soon_threadsafe`` on this loop. A class default:
    # ``_new_event_loop`` retypes a loop the policy built, which skips __init__.
    _threadsafe_calls_here = 0

    def call_soon_threadsafe(
        self,
        callback: Callable[..., object],
        *args: object,
        context: contextvars.Context | None = None,
    ) -> asyncio.Handle:
        global _threadsafe_calls
        with _threadsafe_calls_lock:
            _threadsafe_calls += 1
            self._threadsafe_calls_here += 1
        try:
            return super().call_soon_threadsafe(callback, *args, context=context)
        finally:
            with _threadsafe_calls_lock:
                _threadsafe_calls -= 1
                self._threadsafe_calls_here -= 1

    def close(self) -> None:
        if not self.is_running():
            # A running loop refuses to close below; nothing to wait for then.
            _wait_for_threadsafe_calls(_THREADSAFE_CALLS_TIMEOUT_SECONDS, loop=self)
        super().close()


def _new_event_loop() -> asyncio.AbstractEventLoop:
    """A new event loop whose cross-thread wake-ups are waited for before exit.

    For every loop the SDK creates that may await obstore: an upload finishing
    on it right before interpreter exit must not abort the process (see
    :class:`_ExitSafeEventLoop`). Built by ``asyncio.new_event_loop``, so a
    configured event-loop policy still decides the loop. Only the stdlib
    default loop is tracked; a policy's own loop (uvloop, a custom subclass)
    is returned as built, untracked. SDK-internal.
    """
    loop = asyncio.new_event_loop()
    if type(loop) is _DefaultEventLoop:
        # Same layout, only methods added: retyping keeps the loop the policy
        # built rather than building a second one.
        loop.__class__ = _ExitSafeEventLoop
    return loop


def _wait_for_threadsafe_calls(
    timeout: float, *, loop: _ExitSafeEventLoop | None = None
) -> bool:
    """Wait up to *timeout* seconds until no thread is inside a tracked
    ``call_soon_threadsafe`` (on *loop* only, when given). Returns ``True``
    if none is.

    While waiting, the switch interval is raised. A thread that has just left
    the call still holds the GIL and has a little C to run before it lets the
    GIL go; with the default 5 ms interval this thread could take the GIL from
    it first, and finalize while it still needs the GIL back.
    """

    def busy() -> bool:
        with _threadsafe_calls_lock:
            if loop is None:
                return _threadsafe_calls > 0
            return loop._threadsafe_calls_here > 0

    if not busy():
        return True
    deadline = time.monotonic() + max(0.0, timeout)
    previous_interval = sys.getswitchinterval()
    sys.setswitchinterval(max(previous_interval, timeout))
    try:
        while busy():
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.001)
        return True
    finally:
        sys.setswitchinterval(previous_interval)


class BackgroundTask:
    """Handle to a long-lived coroutine running on the observability loop.

    Thread-safe. :meth:`cancel` may be called from any thread, any number of
    times: the task is cancelled at most once, on the loop's own thread, so a
    second cancel can never interrupt the final flush the first one started.
    """

    def __init__(
        self, name: str, loop: asyncio.AbstractEventLoop, stop_order: int = 0
    ) -> None:
        self.name = name
        self.loop = loop
        self.stop_order = stop_order
        self._task: asyncio.Task[Any] | None = None
        # Set by the task's first step. Until then a cancel is deferred: a task
        # cancelled before its first step never enters the coroutine, so its
        # ``CancelledError`` handler (the final flush) would never run.
        self._started = False
        self._cancel_requested = False
        self._cancel_sent = False
        self._done = threading.Event()

    def done(self) -> bool:
        """Whether the coroutine has finished, or will never run."""
        return self._done.is_set()

    def wait(self, timeout: float) -> bool:
        """Wait up to *timeout* seconds for the coroutine to finish.

        Returns ``True`` if it finished. Never call from the loop's thread.
        """
        return self._done.wait(timeout)

    def cancel(self) -> None:
        """Ask the coroutine to stop. Returns at once; use :meth:`wait` to wait."""
        self._cancel_requested = True
        try:
            self.loop.call_soon_threadsafe(self._cancel_on_loop)
        except RuntimeError:
            # The loop is closed, so the coroutine can never run again.
            self._done.set()

    async def _run(self, coro: Coroutine[Any, Any, Any]) -> Any:
        """The task body: mark the start, then run *coro*."""
        self._started = True
        return await coro

    def _attach(self, task: asyncio.Task[Any]) -> None:
        """Bind the running task. Runs on the loop's thread."""
        self._task = task
        task.add_done_callback(lambda _t: self._done.set())
        if self._cancel_requested:
            self._cancel_on_loop()

    def _cancel_on_loop(self) -> None:
        """Cancel the task once. Runs on the loop's thread only."""
        if self._task is None or self._cancel_sent:
            return
        if not self._started:
            # Retry after the task's first step, which is already scheduled.
            self.loop.call_soon(self._cancel_on_loop)
            return
        self._cancel_sent = True
        self._task.cancel()


class ObservabilityLoop:
    """A single daemon thread running a single asyncio event loop.

    Started lazily on the first :meth:`start` or :meth:`submit`, so importing
    the SDK does not start a thread. Fork-aware: a child process, which
    inherits this object but not the thread, starts its own on first use.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._init_state()

    def _init_state(self) -> None:
        self._pid = os.getpid()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._tasks: set[BackgroundTask] = set()
        self._closed = False

    @property
    def closed(self) -> bool:
        """Whether :meth:`shutdown` has run. A closed loop starts nothing."""
        return self._closed

    def in_loop_thread(self) -> bool:
        """Whether the caller is running on the observability loop's thread."""
        thread = self._thread
        return thread is not None and thread.ident == threading.get_ident()

    def _ensure_started_locked(self) -> asyncio.AbstractEventLoop | None:
        """The running loop, starting it if needed; ``None`` once shut down.

        Caller holds ``_lock``.
        """
        if self._pid != os.getpid():
            self._init_state()
        if self._closed:
            return None
        if self._loop is not None and self._thread is not None:
            if self._thread.is_alive():
                return self._loop
        loop = _new_event_loop()
        thread = threading.Thread(
            target=self._run, args=(loop,), name=THREAD_NAME, daemon=True
        )
        thread.start()
        self._loop, self._thread = loop, thread
        return loop

    @staticmethod
    def _run(loop: asyncio.AbstractEventLoop) -> None:
        asyncio.set_event_loop(loop)
        try:
            loop.run_forever()
        finally:
            loop.close()

    def submit(
        self, coro: Coroutine[Any, Any, Any]
    ) -> concurrent.futures.Future[Any] | None:
        """Schedule a one-off *coro* on the loop from any thread.

        Returns the ``concurrent.futures.Future`` for its result, or ``None``
        (and closes *coro*) when the loop has been shut down.
        """
        with self._lock:
            loop = self._ensure_started_locked()
        if loop is None:
            coro.close()
            return None
        try:
            return asyncio.run_coroutine_threadsafe(coro, loop)
        except RuntimeError:
            # The loop closed between the lock and the schedule.
            coro.close()
            return None

    def start(
        self, coro: Coroutine[Any, Any, Any], *, name: str, stop_order: int = 0
    ) -> BackgroundTask | None:
        """Run the long-lived *coro* on the loop until it ends or is cancelled.

        *coro* must handle ``asyncio.CancelledError`` as its signal to finish
        up (final flush, final batch): :meth:`shutdown` cancels it once and
        waits for it within the shutdown bound. Tasks with a higher
        *stop_order* are cancelled only after every lower one has finished,
        so a task other tasks' final work depends on (the Segment worker and
        its HTTP client) outlives them.

        Returns its handle, or ``None`` (and closes *coro*) when the loop has
        been shut down.
        """
        with self._lock:
            loop = self._ensure_started_locked()
            if loop is None:
                coro.close()
                return None
            handle = BackgroundTask(name, loop, stop_order)

            def _spawn() -> None:
                handle._attach(loop.create_task(handle._run(coro), name=name))

            # Scheduled under the lock: ``shutdown`` takes it to close, so its
            # drain is always scheduled after this spawn and finds the task.
            try:
                loop.call_soon_threadsafe(_spawn)
            except RuntimeError:
                coro.close()
                handle._done.set()
                return None
            self._tasks = {t for t in self._tasks if not t.done()}
            self._tasks.add(handle)
        return handle

    def call_soon_threadsafe(
        self, callback: Callable[..., object], *args: object
    ) -> bool:
        """Run ``callback(*args)`` on the loop soon, from any thread.

        Returns ``False``, without starting the loop, when it is not running:
        never started, shut down, or inherited from a forked parent. Scheduled
        under the lock, as :meth:`start` is: :meth:`shutdown` takes the lock to
        close, so its drain always runs after the callback and finds any task
        the callback creates.
        """
        with self._lock:
            if self._pid != os.getpid() or self._closed:
                return False
            loop, thread = self._loop, self._thread
            if loop is None or thread is None or not thread.is_alive():
                return False
            try:
                loop.call_soon_threadsafe(callback, *args)
            except RuntimeError:
                return False  # The loop closed.
        return True

    def shutdown(self, timeout: float = OBSERVABILITY_SHUTDOWN_TIMEOUT_SECONDS) -> bool:
        """Stop every task and the loop within *timeout* seconds. Idempotent.

        Returns ``True`` if everything finished inside the bound. Past it, the
        loop is stopped anyway and whatever was still running is abandoned:
        the thread is a daemon, so it cannot hold the process open.
        """
        with self._lock:
            if self._pid != os.getpid():
                self._init_state()
            if self._closed:
                return True
            self._closed = True
            loop, thread = self._loop, self._thread
            tasks = list(self._tasks)
        if loop is None or thread is None or not thread.is_alive():
            return True
        if self.in_loop_thread():
            # Cannot wait on our own thread; stop without waiting.
            loop.call_soon(loop.stop)
            return False

        deadline = time.monotonic() + max(0.0, timeout)
        clean = True
        try:
            drain = asyncio.run_coroutine_threadsafe(_drain(tasks), loop)
        except RuntimeError:
            return True  # Already closed.
        try:
            drain.result(timeout=max(0.0, deadline - time.monotonic()))
        except TimeoutError:
            clean = False
            drain.cancel()
            logging.warning(
                "Observability background loop did not finish its final flushes "
                "within %ss; abandoning the rest",
                timeout,
                exc_info=True,
            )
        # conformance: ignore[E004] shutdown path; a failed drain must not block exit
        except Exception:
            clean = False
            logging.warning("Error stopping observability tasks", exc_info=True)
        try:
            loop.call_soon_threadsafe(loop.stop)
        except RuntimeError:
            return clean  # Already closed.
        thread.join(max(0.0, deadline - time.monotonic()))
        return clean and not thread.is_alive()

    def _reset_after_fork(self) -> None:
        """Forget the parent's loop and thread in a forked child.

        The lock is replaced too: another parent thread may have held it at
        the moment of the fork, and the child would wait on it forever.
        """
        self._lock = threading.Lock()
        self._init_state()

    def _reset_for_testing(self, timeout: float = 5.0) -> None:
        """Shut down (bounded by *timeout*) and allow a fresh start.

        Test-only: production shuts down once, at exit.
        """
        self.shutdown(timeout)
        with self._lock:
            self._init_state()


async def _drain(tasks: list[BackgroundTask]) -> None:
    """Cancel each started task once, stage by stage, then wait for the rest.

    Runs on the loop. Started tasks are cancelled in ascending ``stop_order``;
    each stage is awaited before the next is cancelled. Tasks it did not start
    (a batch flush ``add_record`` began on this loop) are awaited, not
    cancelled. Re-checks until none are left, since a final flush can log and
    so start another batch flush.
    """
    current = asyncio.current_task()
    for order in sorted({handle.stop_order for handle in tasks}):
        stage = [handle for handle in tasks if handle.stop_order == order]
        for handle in stage:
            handle._cancel_requested = True
            handle._cancel_on_loop()
        await _await_all(
            [h._task for h in stage if h._task is not None and h._task is not current]
        )
    while True:
        pending = [t for t in asyncio.all_tasks() if t is not current]
        if not pending:
            return
        await _await_all(pending)


async def _await_all(pending: list[asyncio.Task[Any]]) -> None:
    """Wait for every task in *pending*, logging any that failed."""
    results = await asyncio.gather(*pending, return_exceptions=True)
    for result in results:
        if isinstance(result, Exception):
            logging.warning(
                "Observability background task failed at shutdown",
                exc_info=(type(result), result, result.__traceback__),
            )


_after_fork_resets: list[Callable[[], None]] = []
_after_fork_restarts: list[Callable[[], None]] = []


def register_after_fork(
    callback: Callable[[], None], *, restarts_work: bool = False
) -> None:
    """Run *callback* in a forked child, after the observability loop's reset.

    For state that belongs to the parent's loop: a sink's periodic flush, the
    Segment worker. Callbacks that only drop inherited state run first, in
    registration order; callbacks that start work on the child's loop
    (*restarts_work*) run after all of them, so new work never meets state
    still pointing at the parent's loop. Callbacks must not raise.
    """
    (_after_fork_restarts if restarts_work else _after_fork_resets).append(callback)


def _after_fork_in_child() -> None:
    global _exit_flushes_lock, _threadsafe_calls, _threadsafe_calls_lock
    observability_loop._reset_after_fork()
    # Another parent thread may have held them at the fork; the child's exit
    # hook would then wait on them forever. The parent's threads inside a
    # ``call_soon_threadsafe`` do not exist in the child.
    _exit_flushes_lock = threading.Lock()
    _threadsafe_calls_lock = threading.Lock()
    _threadsafe_calls = 0
    for callback in [*_after_fork_resets, *_after_fork_restarts]:
        try:
            callback()
        # conformance: ignore[E004] fork hook; one failing callback must not stop the rest or the child
        except Exception:
            logging.warning("Observability after-fork callback failed", exc_info=True)


#: The process-wide observability loop.
observability_loop = ObservabilityLoop()

# Exit-time flushes that upload, other than the loop's own (the OTel metric
# reader's last export). See ``_run_exit_flushes``.
_exit_flushes: list[Callable[[], object]] = []
_exit_flushes_lock = threading.Lock()


def _register_exit_flush(callback: Callable[[], object]) -> None:
    """Run *callback* at interpreter exit, while thread pools still accept work.

    For a final flush that uploads to the object store, which reads its file
    through ``run_in_thread``: plain ``atexit`` runs too late for it (see
    ``_run_exit_flushes``). Callbacks run in reverse registration order, before
    the observability loop shuts down; one registered while the exit flushes
    are already running (a sink first built inside a final flush) runs after
    the loop shutdown. Callbacks must not raise. SDK-internal.
    """
    with _exit_flushes_lock:
        _exit_flushes.append(callback)


def _drain_exit_flushes() -> None:
    while True:
        with _exit_flushes_lock:
            if not _exit_flushes:
                return
            callback = _exit_flushes.pop()
        try:
            callback()
        # conformance: ignore[E004] shutdown path; one failed final flush must not stop the rest or exit
        except Exception:
            logging.warning("Observability exit flush failed", exc_info=True)


def _run_exit_flushes() -> None:
    """Every final observability flush, then the loop shutdown. Idempotent.

    Registered with ``threading._register_atexit``, not ``atexit``: interpreter
    exit runs ``threading._shutdown`` before any ``atexit`` handler, and
    ``concurrent.futures.thread`` hooks into it to refuse every later
    ``ThreadPoolExecutor.submit`` ("cannot schedule new futures after
    interpreter shutdown"). From ``atexit``, the final flush's upload
    (``run_in_thread`` file reads) and OpenTelemetry's resource detection both
    failed, so a short-lived script ended on a traceback and lost its last
    batch (FND-5464). Threading-exit hooks run in reverse registration order,
    and ``concurrent.futures.thread`` is imported at the top of this module, so
    this hook runs before the pools close.

    Last, it waits for obstore's threads to finish resolving the uploads'
    futures, so none still needs the GIL once the interpreter finalizes
    (FND-5618, see :class:`_ExitSafeEventLoop`).
    """
    _drain_exit_flushes()
    observability_loop.shutdown()
    _drain_exit_flushes()
    if not _wait_for_threadsafe_calls(_THREADSAFE_CALLS_TIMEOUT_SECONDS):
        logging.warning(
            "A thread was still resolving an observability upload at exit "
            "after %ss; the interpreter may abort as it finalizes",
            _THREADSAFE_CALLS_TIMEOUT_SECONDS,
        )


# The background thread is a daemon, which interpreter exit stops where it
# stands; give the final flushes one bounded window first.
# ``threading._register_atexit`` is CPython-internal (3.9+), so ``atexit`` stays
# as the backstop; ``_run_exit_flushes`` is idempotent, so its second run is a
# no-op.
_register_threading_atexit: Callable[[Callable[[], object]], None] | None = getattr(
    threading, "_register_atexit", None
)
if _register_threading_atexit is not None:
    _register_threading_atexit(_run_exit_flushes)
atexit.register(_run_exit_flushes)

# ``os.register_at_fork`` does not exist on Windows, which has no fork.
if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_after_fork_in_child)
