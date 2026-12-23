"""``run_in_thread(..., offload_timeout=...)`` gives the caller a deadline (FND-4109).

What is under test is the contract F011's fix guidance relies on: the deadline
frees the *caller* at once, the thread runs on and is counted stranded exactly
as FND-2973 counts any abandoned call, the call's cancel handle fires so a
driver that can stop does, and the ADR-0018 progress hold is unchanged.

Real threads throughout, for the reasons ``test_offload_containment`` gives.
Each test charges its calls to its own app name, so the process-wide ledger
never carries one test's counts into another, and every blocked call waits on
an event with a release deadline, so a regression fails instead of hanging.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import threading
import time
from collections.abc import Iterator
from typing import Any

import pytest

from application_sdk._runtime import offload
from application_sdk._runtime.offload import (
    OFFLOAD_MAX_THREADS_PER_APP_ENV,
    CancelHandle,
    blocking_executor,
    current_cancel_handle,
    is_cancelled,
    offload_owner,
    run_in_thread,
)
from application_sdk.app.context import AppContext, TaskExecutionContext
from application_sdk.errors import InvalidInputValueError, ResourceExhaustedError
from application_sdk.execution.heartbeat import NoopHeartbeatController
from application_sdk.execution.progress import bind_progress_tracker, holding_progress
from tests.unit.conftest import RecordingProgressTracker

#: How long a blocked call waits before releasing itself. Only a regression
#: ever waits this long.
_RELEASE_AFTER = 10.0

#: The deadline under test. Short, because every expiry test waits it out.
_DEADLINE = 0.2


class _Hang:
    """A blocking call that runs until released, like a driver stuck on a dead host."""

    def __init__(self) -> None:
        self.release = threading.Event()
        self.started = threading.Event()
        self.returned = threading.Event()
        self.saw_cancelled: bool | None = None

    def __call__(self) -> str:
        self.started.set()
        self.release.wait(_RELEASE_AFTER)
        self.saw_cancelled = is_cancelled()
        self.returned.set()
        return "released"


@pytest.fixture
def hangs() -> Iterator[list[_Hang]]:
    """Hung calls created by a test, all released when it ends."""
    created: list[_Hang] = []
    yield created
    for hang in created:
        hang.release.set()


def _hang(hangs: list[_Hang]) -> _Hang:
    hang = _Hang()
    hangs.append(hang)
    return hang


async def _wait_until(predicate: Any, what: str) -> None:
    deadline = time.monotonic() + _RELEASE_AFTER
    while not predicate():
        assert time.monotonic() < deadline, f"timed out waiting for {what}"
        await asyncio.sleep(0.01)


class TestWithinTheDeadline:
    async def test_a_prompt_call_returns_its_result(self) -> None:
        assert await run_in_thread(lambda: "done", offload_timeout=5) == "done"

    async def test_func_keeps_its_own_timeout_keyword(self) -> None:
        """``offload_timeout`` is the only reserved keyword: a driver's ``timeout=`` still reaches it.

        Taking ``timeout`` for the deadline would silently strip a driver's own
        socket timeout, the one bound that actually returns the thread.
        """

        def _driver(*, timeout: float) -> float:
            return timeout

        assert await run_in_thread(_driver, timeout=30, offload_timeout=5) == 30
        assert await run_in_thread(_driver, timeout=30) == 30

    async def test_func_raising_timeout_error_is_not_the_deadline(self) -> None:
        """A driver's own ``TimeoutError`` (``socket.timeout``) propagates unchanged."""

        def _driver_timed_out() -> None:
            raise TimeoutError("driver read timed out")

        with offload_owner("offload-timeout-driver-own"):
            with pytest.raises(TimeoutError, match="driver read timed out"):
                await run_in_thread(_driver_timed_out, offload_timeout=5)
        assert "offload-timeout-driver-own" not in offload._LEDGER.stranded()

    async def test_no_deadline_waits_as_long_as_the_call_runs(self) -> None:
        def _slower_than_a_deadline_would_be() -> str:
            time.sleep(_DEADLINE * 2)
            return "finished"

        assert await run_in_thread(_slower_than_a_deadline_would_be) == "finished"


class TestOnExpiry:
    async def test_the_caller_is_freed_while_the_thread_runs_on(
        self, hangs: list[_Hang]
    ) -> None:
        hang = _hang(hangs)
        with offload_owner("offload-timeout-freed"):
            with pytest.raises(TimeoutError) as expired:
                await run_in_thread(hang, offload_timeout=_DEADLINE)
        assert hang.started.is_set()
        # The property, not a timing: the caller is back while the thread is
        # still blocked, so it did not wait for the call.
        assert not hang.returned.is_set(), "the caller waited for the thread"
        message = str(expired.value)
        assert "_Hang" in message
        assert "driver-level timeout" in message

    async def test_a_timed_out_call_counts_as_stranded_until_its_thread_ends(
        self, hangs: list[_Hang]
    ) -> None:
        """The FND-2973 accounting: stranded on expiry, released when the thread returns."""
        app = "offload-timeout-stranded"
        hang = _hang(hangs)
        with offload_owner(app):
            with pytest.raises(TimeoutError):
                await run_in_thread(hang, offload_timeout=_DEADLINE)

        assert offload._LEDGER.stranded().get(app) == 1
        assert offload._LEDGER.in_flight(app) == 1

        hang.release.set()
        await _wait_until(lambda: offload._LEDGER.in_flight(app) == 0, "slot release")
        assert app not in offload._LEDGER.stranded()

    async def test_a_timed_out_call_still_counts_against_its_apps_cap(
        self, hangs: list[_Hang], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A deadline frees the caller, not the slot: the cap still sees the thread."""
        monkeypatch.setenv(OFFLOAD_MAX_THREADS_PER_APP_ENV, "1")
        app = "offload-timeout-capped"
        with offload_owner(app):
            with pytest.raises(TimeoutError):
                await run_in_thread(_hang(hangs), offload_timeout=_DEADLINE)
            with pytest.raises(ResourceExhaustedError):
                await run_in_thread(lambda: "never runs", offload_timeout=_DEADLINE)

    async def test_expiry_requests_the_calls_cancel_handle(
        self, hangs: list[_Hang]
    ) -> None:
        """A driver cancel registered on the handle fires, and ``is_cancelled()`` turns true."""
        hang = _hang(hangs)
        handle = CancelHandle()
        handle.set(hang.release.set)

        with offload_owner("offload-timeout-cancel-handle"):
            with pytest.raises(TimeoutError):
                await run_in_thread(handle.bind(hang), offload_timeout=_DEADLINE)

        await _wait_until(hang.returned.is_set, "the driver cancel to free the thread")
        assert handle.requested
        assert hang.saw_cancelled is True

    async def test_the_fresh_handle_is_requested_too(self, hangs: list[_Hang]) -> None:
        """Without ``bind``, the handle reachable from inside the call is the one requested."""
        seen: list[CancelHandle] = []
        hang = _hang(hangs)

        def _call() -> str:
            handle = current_cancel_handle()
            assert handle is not None
            seen.append(handle)
            return hang()

        with offload_owner("offload-timeout-fresh-handle"):
            with pytest.raises(TimeoutError):
                await run_in_thread(_call, offload_timeout=_DEADLINE)
        await _wait_until(lambda: bool(seen), "the call to start")
        assert seen[0].requested

    async def test_a_call_still_queued_at_expiry_never_starts(
        self, hangs: list[_Hang]
    ) -> None:
        app = "offload-timeout-queued"
        blocker = _hang(hangs)
        queued = _hang(hangs)
        pool = concurrent.futures.ThreadPoolExecutor(
            max_workers=1, thread_name_prefix="sdk-blocking-test"
        )
        try:
            with blocking_executor(pool), offload_owner(app):
                first = asyncio.create_task(run_in_thread(blocker))
                await _wait_until(blocker.started.is_set, "the blocker to start")
                with pytest.raises(TimeoutError):
                    await run_in_thread(queued, offload_timeout=_DEADLINE)
                # Cancelled in the queue, so nothing is stranded and its slot is back.
                assert app not in offload._LEDGER.stranded()
                assert offload._LEDGER.in_flight(app) == 1
                blocker.release.set()
                assert await first == "released"
            await asyncio.sleep(_DEADLINE)
            assert not queued.started.is_set(), "a cancelled queued call ran"
        finally:
            pool.shutdown(wait=True)

    @pytest.mark.parametrize("budget", [0, -1.5])
    async def test_a_spent_budget_never_starts_the_call(self, budget: float) -> None:
        """A remaining budget at or below zero fails at once instead of stranding a thread."""
        ran = threading.Event()
        app = "offload-timeout-spent"
        with offload_owner(app):
            with pytest.raises(TimeoutError, match="not started"):
                await run_in_thread(ran.set, offload_timeout=budget)
        assert not ran.is_set()
        assert offload._LEDGER.in_flight(app) == 0


class TestNonFiniteDeadlinesAreRefused:
    @pytest.mark.parametrize("budget", [float("nan"), float("inf"), float("-inf")])
    async def test_refused_before_the_call_starts(self, budget: float) -> None:
        """NaN slips past ``<= 0`` and ``inf`` is spelled ``None``: neither may reach the pool (lens F-240d59)."""
        ran = threading.Event()
        app = "offload-timeout-non-finite"
        with offload_owner(app):
            with pytest.raises(InvalidInputValueError) as refused:
                await run_in_thread(ran.set, offload_timeout=budget)
        assert isinstance(refused.value, ValueError)
        assert refused.value.field == "offload_timeout"
        assert not ran.is_set()
        assert offload._LEDGER.in_flight(app) == 0


class TestTheWrappersForwardTheKeyword:
    """``TaskExecutionContext.run_in_thread`` (and ``App.run_in_thread``, which delegates
    to it) promise every keyword reaches ``func`` — ``offload_timeout`` included, as
    before the module-level function gained it, and as F011 assumes (lens A1)."""

    async def test_offload_timeout_reaches_func_through_the_task_context(self) -> None:
        context = TaskExecutionContext(
            app_context=AppContext(app_name="_wrapper-app", app_version="0.0.0"),
            task_name="extract",
            heartbeat_controller=NoopHeartbeatController(),
        )

        def _driver(*, offload_timeout: float) -> float:
            return offload_timeout

        assert await context.run_in_thread(_driver, offload_timeout=0.001) == 0.001

    async def test_the_wrapper_sets_no_deadline(self) -> None:
        """A non-positive value would fail at once if the wrapper had consumed it."""
        context = TaskExecutionContext(
            app_context=AppContext(app_name="_wrapper-app", app_version="0.0.0"),
            task_name="extract",
            heartbeat_controller=NoopHeartbeatController(),
        )
        received: list[float] = []

        def _driver(*, offload_timeout: float) -> str:
            received.append(offload_timeout)
            return "ran"

        assert await context.run_in_thread(_driver, offload_timeout=-1) == "ran"
        assert received == [-1]


class TestCancellationDuringADeadline:
    async def test_cancelling_the_caller_still_abandons_the_call(
        self, hangs: list[_Hang]
    ) -> None:
        """An outer cancel inside the deadline takes the same path as without one."""
        app = "offload-timeout-outer-cancel"
        hang = _hang(hangs)
        handle = CancelHandle()
        with offload_owner(app):
            task = asyncio.create_task(
                run_in_thread(handle.bind(hang), offload_timeout=_RELEASE_AFTER)
            )
        await _wait_until(hang.started.is_set, "the call to start")
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert handle.requested
        assert offload._LEDGER.stranded().get(app) == 1


class TestTheProgressHoldIsUnchanged:
    """ADR-0018: one unbounded auto-hold per offload, standing down inside ``holding_progress``."""

    async def test_one_unbounded_hold_closed_when_the_caller_stops_waiting(
        self, hangs: list[_Hang]
    ) -> None:
        tracker = RecordingProgressTracker()
        hang = _hang(hangs)
        with bind_progress_tracker(tracker), offload_owner("offload-timeout-hold"):
            with pytest.raises(TimeoutError):
                await run_in_thread(hang, offload_timeout=_DEADLINE)
            assert tracker.held() is False, "the hold outlived the caller's wait"

        assert len(tracker.holds) == 1
        assert tracker.holds[0].label.startswith("run_in_thread.")
        assert tracker.holds[0].allowance_seconds is None

    async def test_the_auto_hold_stands_down_inside_a_declared_one(self) -> None:
        tracker = RecordingProgressTracker()
        with bind_progress_tracker(tracker):
            async with holding_progress("declared probe", timeout=30):
                assert await run_in_thread(lambda: "ok", offload_timeout=5) == "ok"

        assert [hold.label for hold in tracker.holds] == ["declared probe"]
