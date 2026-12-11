"""Tests for run_fault_isolated (mechanism) and run_best_effort (policy) — CNCT-85.

The functions submitted to the pool are module-level: the spawn child pickles
them by reference and re-imports this module, so anything they need must be
importable — no closures, no mocks.
"""

import asyncio
import faulthandler
import multiprocessing.connection
import multiprocessing.process
import threading
import time
from concurrent.futures import ProcessPoolExecutor
from concurrent.futures.process import BrokenProcessPool
from unittest.mock import MagicMock

import pytest

from application_sdk._runtime import cgroup as runtime_cgroup
from application_sdk._runtime import offload
from application_sdk._runtime.offload import run_best_effort, run_fault_isolated

# Every test here spawns pool children; see addopts in pyproject.toml.
pytestmark = pytest.mark.xdist_group("procpool")


def _echo(value: str) -> str:
    return f"echo:{value}"


def _segfault() -> None:
    # Not ctypes.string_at(0): on Windows ctypes converts the access violation
    # to OSError instead of dying. faulthandler's test hook faults for real on
    # every platform.
    faulthandler._sigsegv()


def _sleep_forever() -> None:
    time.sleep(3600)


def _sleep_for(seconds: float) -> float:
    time.sleep(seconds)
    return seconds


def _raise_value_error() -> None:
    raise ValueError("boom")


def _pid() -> int:
    import os

    return os.getpid()


# ---------------------------------------------------------------------------
# run_fault_isolated — the mechanism: isolates, and RAISES on failure
# ---------------------------------------------------------------------------


async def test_returns_result_across_process_boundary():
    assert await run_fault_isolated(_echo, "hi") == "echo:hi"


async def test_native_crash_surfaces_as_broken_pool_and_parent_survives():
    """A segfault in the child must become a catchable Python exception here."""
    with pytest.raises(BrokenProcessPool):
        await run_fault_isolated(_segfault)


async def test_pool_recycles_after_native_crash():
    with pytest.raises(BrokenProcessPool):
        await run_fault_isolated(_segfault)
    assert await run_fault_isolated(_echo, "recovered") == "echo:recovered"


async def test_timeout_kills_hung_child_and_pool_recycles(
    monkeypatch: pytest.MonkeyPatch,
):
    # Capture the hung child as the discard path sees it, so the test proves
    # the child died rather than only that a new pool works.
    children: list[multiprocessing.process.BaseProcess] = []
    real_kill = offload._kill_pool_children

    def _capturing_kill(executor: ProcessPoolExecutor) -> None:
        children.extend((executor._processes or {}).values())
        real_kill(executor)

    monkeypatch.setattr(offload, "_kill_pool_children", _capturing_kill)
    with pytest.raises(TimeoutError):
        await run_fault_isolated(_sleep_forever, timeout=0.5, max_workers=1)
    assert children
    # Wait on each child's sentinel, not join()/exitcode: the executor's manager
    # thread reaps the killed child itself, and a second waitpid racing that reap
    # gets ECHILD, which multiprocessing reports as "still running" (exitcode
    # None) until the manager stores the return code. A sentinel is ready once
    # the child has exited, whoever reaps it.
    pending = {child.sentinel for child in children}
    deadline = time.monotonic() + 10
    while pending and time.monotonic() < deadline:
        ready = multiprocessing.connection.wait(
            list(pending), timeout=deadline - time.monotonic()
        )
        pending.difference_update(ready)
    assert not pending, "hung child outlived its timeout"
    assert await run_fault_isolated(_echo, "recovered") == "echo:recovered"


def test_isolation_pool_exposes_a_kill():
    """Every supported Python must offer a way to kill a hung child: the public
    ``kill_workers()`` (3.14+) or the private ``_processes`` table. A CPython
    that drops both fails here by name instead of leaking children silently."""
    with ProcessPoolExecutor(max_workers=1) as executor:
        assert callable(getattr(executor, "kill_workers", None)) or hasattr(
            executor, "_processes"
        )


class _FakeChild:
    def __init__(self) -> None:
        self.killed = False

    def kill(self) -> None:
        self.killed = True


def test_kill_prefers_public_kill_workers():
    executor = MagicMock(spec=["kill_workers", "shutdown", "_processes"])
    offload._kill_pool_children(executor)
    executor.kill_workers.assert_called_once_with()
    executor.shutdown.assert_not_called()


def test_kill_falls_back_to_private_process_table():
    child = _FakeChild()
    executor = MagicMock(spec=["shutdown", "_processes"])
    executor._processes = {1: child}
    offload._kill_pool_children(executor)
    assert child.killed
    executor.shutdown.assert_called_once_with(wait=False)


def test_kill_unsupported_warns_once_and_still_shuts_down(
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setattr(offload, "_KILL_UNSUPPORTED_WARNED", threading.Event())
    mock_logger = MagicMock()
    monkeypatch.setattr(offload, "logger", mock_logger)
    for _ in range(2):
        executor = MagicMock(spec=["shutdown"])
        offload._kill_pool_children(executor)
        executor.shutdown.assert_called_once_with(wait=False)
    mock_logger.warning.assert_called_once()


async def test_a_sibling_cancel_does_not_fail_a_concurrent_call():
    """FND-6144: cancelling one call must not fail another on the same width.

    The cancel kills every child of the shared pool (a running executor call
    cannot be cancelled any other way), so the sibling's child dies too. The
    sibling used to surface ``BrokenProcessPool``, which ``run_best_effort``
    turned into ``None`` — a hard validation gate then passed unvalidated. Now
    the sibling sees the discard was another caller's and runs again on a fresh
    pool, so it returns its value.
    """
    width = 2
    victim = asyncio.ensure_future(
        run_fault_isolated(_sleep_forever, timeout=60, max_workers=width)
    )
    sibling = asyncio.ensure_future(
        run_fault_isolated(_sleep_for, 1.0, timeout=60, max_workers=width)
    )
    # Long enough for both children to be running (or, on a cold pool, for the
    # sibling to be queued behind the spawn): either way the cancel's kill
    # reaches it.
    await asyncio.sleep(0.8)
    victim.cancel()
    with pytest.raises(asyncio.CancelledError):
        await victim
    assert await asyncio.wait_for(sibling, timeout=30) == 1.0


async def test_a_sibling_timeout_does_not_fail_a_concurrent_call():
    """A peer's timeout discards the pool the same way; the sibling retries."""
    width = 2
    hung, sibling = await asyncio.gather(
        run_fault_isolated(_sleep_forever, timeout=0.8, max_workers=width),
        run_fault_isolated(_sleep_for, 1.0, timeout=60, max_workers=width),
        return_exceptions=True,
    )
    assert isinstance(hung, TimeoutError)
    assert sibling == 1.0


async def test_a_second_foreign_discard_surfaces_as_broken_pool():
    """The retry is once only, and still never surfaces CancelledError.

    Two hung peers time out one after the other: the first discard sends the
    sibling (and the second peer) to a fresh pool, the second peer's timeout
    then discards that one too. The sibling must surface the catchable
    ``BrokenProcessPool`` — never ``CancelledError``, a BaseException that
    would escape a warn-only ``except Exception`` guard — and must not retry
    again (its own 60 s timeout never fires).
    """
    width = 3
    first, second, sibling = await asyncio.gather(
        run_fault_isolated(_sleep_forever, timeout=0.8, max_workers=width),
        run_fault_isolated(_sleep_forever, timeout=2.5, max_workers=width),
        run_fault_isolated(_sleep_for, 20.0, timeout=60, max_workers=width),
        return_exceptions=True,
    )
    assert isinstance(first, TimeoutError)
    assert isinstance(second, TimeoutError)
    assert not isinstance(sibling, asyncio.CancelledError)
    assert type(sibling) is BrokenProcessPool


async def test_a_sibling_native_crash_is_not_retried():
    """A native crash cannot be pinned on one call, so nobody retries it."""
    width = 2
    crashed, sibling = await asyncio.gather(
        run_fault_isolated(_segfault, max_workers=width),
        run_fault_isolated(_sleep_for, 20.0, timeout=60, max_workers=width),
        return_exceptions=True,
    )
    assert isinstance(crashed, BrokenProcessPool)
    assert type(sibling) is BrokenProcessPool


def test_only_the_discard_that_removes_the_pool_names_its_caller():
    """A late discard of an already-removed pool must not claim it.

    After a native crash one caller removes the pool with no culprit. A
    sibling's timeout firing afterwards discards the same pool again; if that
    stamped it, a later failure on it would read as a peer's discard and the
    crash would be retried.
    """
    width = 11  # a width no other test uses, so the pool is this test's own
    crashed = offload._acquire_process_pool(width)
    offload._discard_process_pool(width, crashed)
    offload._discard_process_pool(width, crashed, by=object())
    assert crashed.discarded_by is None

    live = offload._acquire_process_pool(width)
    peer = object()
    offload._discard_process_pool(width, live, by=peer)
    offload._discard_process_pool(width, live, by=object())
    assert live.discarded_by is peer


def test_isolation_pool_exposes_a_broken_flag():
    """``run_fault_isolated`` reads the executor's private ``_broken`` flag to
    tell a broken pool's IPC failure from any other ``OSError`` on submit. A
    CPython that renames it fails here by name rather than letting a crashed
    peer's pool leak a raw ``OSError`` again."""
    with ProcessPoolExecutor(max_workers=1) as executor:
        assert executor._broken is False


def _pool_whose_submit_raises(
    monkeypatch: pytest.MonkeyPatch, width: int, *, breaks_pool: bool
) -> "offload._IsolationPool":
    """The live width-``width`` pool, with a submit that fails the way CPython
    3.11's does when a crash breaks the pool while it is spawning a child: it
    marks the pool broken, then pickling the closed call-queue reader raises
    ``OSError('handle is closed')`` (FND-6248). Spawns no child."""
    pool = offload._acquire_process_pool(width)
    offload._release_process_pool(width, pool)

    def submit(*_args: object, **_kwargs: object) -> None:
        if breaks_pool:
            pool.executor._broken = "A child process terminated abruptly"
        raise OSError("handle is closed")

    monkeypatch.setattr(pool.executor, "submit", submit)
    return pool


async def test_a_pool_broken_during_submit_surfaces_as_broken_pool(
    monkeypatch: pytest.MonkeyPatch,
):
    """A sibling whose submit lost the race with a peer's native crash gets
    ``BrokenProcessPool``, not the ``OSError`` CPython raised. The pool is
    discarded with no culprit, so the crash is not retried."""
    width = 12  # a width no other test uses, so the pool is this test's own
    pool = _pool_whose_submit_raises(monkeypatch, width, breaks_pool=True)

    with pytest.raises(BrokenProcessPool) as caught:
        await run_fault_isolated(_echo, "x", max_workers=width)

    assert type(caught.value.__cause__) is OSError
    assert offload._PROCESS_POOLS.get(width) is not pool
    assert pool.discarded_by is None
    assert pool.in_flight == 0


async def test_an_os_error_from_submit_on_a_healthy_pool_propagates(
    monkeypatch: pytest.MonkeyPatch,
):
    """Only a broken pool's ``OSError`` is converted; any other passes through."""
    width = 13  # a width no other test uses, so the pool is this test's own
    pool = _pool_whose_submit_raises(monkeypatch, width, breaks_pool=False)
    try:
        with pytest.raises(OSError, match="handle is closed") as caught:
            await run_fault_isolated(_echo, "x", max_workers=width)
        assert not isinstance(caught.value, BrokenProcessPool)
        assert offload._PROCESS_POOLS.get(width) is pool
        assert pool.in_flight == 0
    finally:
        offload._discard_process_pool(width, pool)


def _raise_os_error() -> None:
    raise OSError("handle is closed")


async def test_an_os_error_raised_by_func_passes_through():
    """The caller's own ``OSError`` is never mistaken for a broken pool."""
    with pytest.raises(OSError, match="handle is closed") as caught:
        await run_fault_isolated(_raise_os_error)
    assert not isinstance(caught.value, BrokenProcessPool)


# ---------------------------------------------------------------------------
# max_workers — the concurrency lever (default parallel; opt-in serialise)
# ---------------------------------------------------------------------------


async def test_max_workers_1_serialises_into_a_single_child():
    # Opt-in sequentialisation: a width-1 pool has exactly one child, so
    # concurrent max_workers=1 callers all run in that same child (serialised),
    # provably the same PID — no parallel decode.
    pids = await asyncio.gather(
        *(run_fault_isolated(_pid, max_workers=1) for _ in range(4))
    )
    assert len(set(pids)) == 1


async def test_max_workers_below_one_is_rejected():
    with pytest.raises(ValueError, match="max_workers must be >= 1"):
        await run_fault_isolated(_pid, max_workers=0)


# ---------------------------------------------------------------------------
# run_best_effort — the policy: isolates, and SWALLOWS failure (logs + None)
# ---------------------------------------------------------------------------


async def test_best_effort_returns_result_and_does_not_warn():
    logger = MagicMock()
    assert await run_best_effort(_echo, "hi", label="Echo", logger=logger) == "echo:hi"
    logger.warning.assert_not_called()


async def test_best_effort_swallows_native_crash():
    logger = MagicMock()
    assert await run_best_effort(_segfault, label="Decode", logger=logger) is None
    logger.warning.assert_called_once()
    assert "subprocess died" in logger.warning.call_args.args[0]
    assert "Decode" in logger.warning.call_args.args  # label interpolated


async def test_best_effort_swallows_timeout():
    logger = MagicMock()
    result = await run_best_effort(
        _sleep_forever, label="Scan", logger=logger, timeout=0.5
    )
    assert result is None
    logger.warning.assert_called_once()
    assert "timed out" in logger.warning.call_args.args[0]


async def test_best_effort_swallows_ordinary_exception_with_traceback():
    logger = MagicMock()
    assert (
        await run_best_effort(_raise_value_error, label="Scan", logger=logger) is None
    )
    logger.warning.assert_called_once()
    # WARNING with a traceback (exc_info=True), not logger.exception.
    assert logger.warning.call_args.kwargs.get("exc_info") is True


# ---------------------------------------------------------------------------
# Idle reaping (FND-4278): children exist only while there is work
# ---------------------------------------------------------------------------
#
# Each test uses a width no other test in this module uses, so the pool it
# inspects is the one it created.

_REAP_DEADLINE_SECONDS = 15.0


async def _wait_until_reaped(pool: offload._IsolationPool) -> None:
    """Wait until ``pool``'s idle shutdown has joined every child.

    Takes the pool object, not its width: the reaper drops the pool from the
    registry *before* joining the children, so "no longer registered" is not yet
    "reaped". Waits on ``reaped`` rather than joining the children here, because
    the reaper's ``shutdown(wait=True)`` already reaps them, and a second
    ``waitpid`` racing it gets ``ECHILD``, which ``multiprocessing`` reads as
    "still running".
    """
    deadline = time.monotonic() + _REAP_DEADLINE_SECONDS
    while not pool.reaped.is_set():
        assert time.monotonic() < deadline, "the idle pool was never reaped"
        await asyncio.sleep(0.05)
    assert all(p is not pool for p in offload._PROCESS_POOLS.values())


async def test_an_idle_pool_shuts_down_and_its_children_exit(monkeypatch):
    """The FND-4278 leak: before, the pool and its children lived forever."""
    monkeypatch.setenv(offload.FAULT_ISOLATION_IDLE_SECONDS_ENV, "0.1")
    width = 7
    await asyncio.gather(
        *(run_fault_isolated(_sleep_for, 0.2, max_workers=width) for _ in range(3))
    )
    pool = offload._PROCESS_POOLS[width]
    children = list(pool.executor._processes.values())
    assert children

    await _wait_until_reaped(pool)

    # Every child has exited: the reaper's join recorded each exit code.
    assert all(child.exitcode is not None for child in children)
    # The next call at that width gets a fresh pool and still works.
    assert await run_fault_isolated(_echo, "again", max_workers=width) == "echo:again"


async def test_a_pool_is_reused_while_calls_keep_arriving(monkeypatch):
    monkeypatch.setenv(offload.FAULT_ISOLATION_IDLE_SECONDS_ENV, "30")
    width = 6
    await run_fault_isolated(_echo, "one", max_workers=width)
    pool = offload._PROCESS_POOLS[width]
    await run_fault_isolated(_echo, "two", max_workers=width)
    assert offload._PROCESS_POOLS[width] is pool
    offload._discard_process_pool(width, pool)


async def test_a_call_still_in_flight_keeps_the_pool_alive(monkeypatch):
    """Going idle is "no child working", not "no caller waiting" on one call."""
    monkeypatch.setenv(offload.FAULT_ISOLATION_IDLE_SECONDS_ENV, "0.05")
    width = 5
    long_call = asyncio.ensure_future(
        run_fault_isolated(_sleep_for, 1.5, max_workers=width)
    )
    assert await run_fault_isolated(_echo, "short", max_workers=width) == "echo:short"
    pool = offload._PROCESS_POOLS[width]

    await asyncio.sleep(0.5)  # ten idle periods, with the long call still running
    assert offload._PROCESS_POOLS.get(width) is pool

    assert await long_call == 1.5
    await _wait_until_reaped(pool)


@pytest.mark.parametrize("timeout", [60.0, None], ids=["timed", "untimed"])
async def test_a_cancelled_caller_kills_its_running_child(timeout):
    """FND-5717: cancelling the caller must not leave its child running.

    A running executor call cannot be cancelled, so the child used to run on
    past its caller (and past its own ``timeout``), holding the width-1 slot:
    the next call on that width queued behind it. Now the cancel kills it, as a
    timeout does, and the next call starts on a fresh child. Both waits are
    covered: ``asyncio.wait`` (a ``timeout``) and the bare ``await`` (none).
    """
    child_seconds = 30.0
    call = asyncio.ensure_future(
        run_fault_isolated(_sleep_for, child_seconds, timeout=timeout, max_workers=1)
    )
    await asyncio.sleep(0.2)
    call.cancel()
    with pytest.raises(asyncio.CancelledError):
        await call

    # The bound only decides how long a regression takes to fail: well under
    # the child's 30 s, so a surviving child holding the slot times this out,
    # and well over a cold spawn.
    assert (
        await asyncio.wait_for(
            run_fault_isolated(_echo, "next", max_workers=1), timeout=15
        )
        == "echo:next"
    )


async def test_a_cancelled_fresh_child_call_leaves_the_shared_pool_alone():
    """A ``fresh_child`` call's kill on cancel reaches only its own child."""
    assert await run_fault_isolated(_echo, "warm", max_workers=1) == "echo:warm"
    shared = offload._PROCESS_POOLS[1]
    call = asyncio.ensure_future(run_fault_isolated(_sleep_for, 30.0, fresh_child=True))
    await asyncio.sleep(0.2)
    call.cancel()
    with pytest.raises(asyncio.CancelledError):
        await call
    assert offload._PROCESS_POOLS.get(1) is shared
    assert await run_fault_isolated(_echo, "still", max_workers=1) == "echo:still"


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("", 30.0),
        ("0", 0.0),
        ("12.5", 12.5),
        ("-1", 30.0),
        ("soon", 30.0),
        ("inf", 30.0),
    ],
)
def test_idle_seconds_parsing(monkeypatch, raw, expected):
    monkeypatch.setenv(offload.FAULT_ISOLATION_IDLE_SECONDS_ENV, raw)
    assert offload._idle_seconds() == expected


# ---------------------------------------------------------------------------
# Default width follows the container's CPU limit, not the node's cores
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(("cpus", "expected"), [(1, 1), (2, 2), (4, 4), (64, 4)])
def test_default_width_is_capped_by_available_cpus(monkeypatch, cpus, expected):
    monkeypatch.setattr(offload, "available_cpus", lambda: cpus)
    assert offload._default_process_pool_max_workers.__wrapped__() == expected


@pytest.mark.parametrize(
    ("cpus", "expected"), [(1, 16), (4, 16), (12, 16), (13, 17), (28, 32), (64, 32)]
)
def test_blocking_pool_width_follows_available_cpus(monkeypatch, cpus, expected):
    """``sdk-blocking-`` is ``min(32, max(16, cpus + 4))`` of the pod's CPUs, not the node's.

    Before FND-4646 a 1-CPU pod on a 64-core node got 32 threads; it now gets 16.
    """
    monkeypatch.setattr(offload, "available_cpus", lambda: cpus)
    assert offload._blocking_pool_width() == expected


def _write(tmp_path, name: str, contents: str) -> str:
    path = tmp_path / name
    path.write_text(contents)
    return str(path)


@pytest.mark.parametrize(
    ("cpu_max", "expected"),
    [("150000 100000", 1), ("50000 100000", 1), ("300000 100000", 3)],
)
def test_available_cpus_floors_the_quota(tmp_path, monkeypatch, cpu_max, expected):
    monkeypatch.setattr(
        runtime_cgroup, "CPU_MAX_V2", _write(tmp_path, "cpu.max", cpu_max)
    )
    monkeypatch.setattr(runtime_cgroup, "_affinity_count", lambda: 64)
    assert runtime_cgroup.available_cpus() == expected


def test_available_cpus_without_a_quota_is_the_affinity_count(tmp_path, monkeypatch):
    monkeypatch.setattr(
        runtime_cgroup, "CPU_MAX_V2", _write(tmp_path, "cpu.max", "max 100000")
    )
    monkeypatch.setattr(runtime_cgroup, "CPU_QUOTA_V1", str(tmp_path / "absent"))
    monkeypatch.setattr(runtime_cgroup, "_affinity_count", lambda: 3)
    assert runtime_cgroup.available_cpus() == 3


def test_available_cpus_never_exceeds_affinity(tmp_path, monkeypatch):
    monkeypatch.setattr(
        runtime_cgroup, "CPU_MAX_V2", _write(tmp_path, "cpu.max", "800000 100000")
    )
    monkeypatch.setattr(runtime_cgroup, "_affinity_count", lambda: 2)
    assert runtime_cgroup.available_cpus() == 2


# ---------------------------------------------------------------------------
# fresh_child=True: a single-use child per call, never shared
# ---------------------------------------------------------------------------


def _pid_after(seconds: float) -> int:
    import os

    time.sleep(seconds)
    return os.getpid()


async def test_fresh_calls_back_to_back_each_get_a_new_child(monkeypatch):
    """The point of fresh_child=True: a pooled child would serve all three calls,
    carrying each one's peak heap into the next (the idle period never elapses
    between back-to-back steps)."""
    monkeypatch.setenv(offload.FAULT_ISOLATION_IDLE_SECONDS_ENV, "30")
    pids = [await run_fault_isolated(_pid, fresh_child=True) for _ in range(3)]
    assert len(set(pids)) == 3


async def test_fresh_child_exits_as_soon_as_its_call_ends(monkeypatch):
    """The single-use pool is shut down and its child joined once the call ends.

    Keeps a reference to the pool: an unreferenced ProcessPoolExecutor stops
    its workers when it is garbage-collected, which would let this pass even
    if fresh_child never retired the pool itself. ``reaped`` is set only by that
    retirement. Checked through the pool rather than by probing the PID,
    because ``os.kill(pid, 0)`` is ``TerminateProcess`` on Windows.
    """
    # An idle period far longer than the deadline: only fresh_child's own retirement
    # can shut the pool down in time.
    monkeypatch.setenv(offload.FAULT_ISOLATION_IDLE_SECONDS_ENV, "3600")
    created: list[offload._IsolationPool] = []

    class _RecordingPool(offload._IsolationPool):
        def __init__(self, max_workers: int) -> None:
            super().__init__(max_workers)
            created.append(self)

    monkeypatch.setattr(offload, "_IsolationPool", _RecordingPool)

    assert await run_fault_isolated(_echo, "once", fresh_child=True) == "echo:once"

    # reaped is set only after shutdown(wait=True) has joined every child.
    (pool,) = created
    await _wait_until_reaped(pool)


async def test_fresh_never_touches_the_shared_width_one_pool(monkeypatch):
    monkeypatch.setenv(offload.FAULT_ISOLATION_IDLE_SECONDS_ENV, "30")
    shared_pid = await run_fault_isolated(_pid, max_workers=1)
    shared = offload._PROCESS_POOLS[1]

    fresh_pid = await run_fault_isolated(_pid, fresh_child=True, max_workers=1)
    with pytest.raises(TimeoutError):
        await run_fault_isolated(_sleep_forever, timeout=0.5, fresh_child=True)

    assert fresh_pid != shared_pid
    assert offload._PROCESS_POOLS.get(1) is shared
    assert await run_fault_isolated(_pid, max_workers=1) == shared_pid
    offload._discard_process_pool(1, shared)


async def test_fresh_calls_run_concurrently_on_separate_children():
    a, b = await asyncio.gather(
        run_fault_isolated(_pid_after, 0.5, fresh_child=True),
        run_fault_isolated(_pid_after, 0.5, fresh_child=True),
    )
    assert a != b


async def test_fresh_native_crash_surfaces_as_broken_pool():
    with pytest.raises(BrokenProcessPool):
        await run_fault_isolated(_segfault, fresh_child=True)
    assert await run_fault_isolated(_echo, "next", fresh_child=True) == "echo:next"


async def test_fresh_propagates_ordinary_exceptions():
    with pytest.raises(ValueError, match="boom"):
        await run_fault_isolated(_raise_value_error, fresh_child=True)


@pytest.mark.parametrize("width", [0, 2, 4])
async def test_fresh_rejects_a_width_other_than_one(width):
    with pytest.raises(ValueError, match="max_workers"):
        await run_fault_isolated(_echo, "x", fresh_child=True, max_workers=width)


def _echo_fresh(*, fresh: str) -> str:
    return f"fresh:{fresh}"


async def test_a_workers_own_fresh_kwarg_is_still_forwarded():
    """The option is named fresh_child so it never captures a ``fresh`` kwarg
    that callers forward to ``func``, as they could before it existed."""
    assert await run_fault_isolated(_echo_fresh, fresh="yes") == "fresh:yes"
