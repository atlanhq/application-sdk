"""SDK-internal: which runs still have work running in this process.

A run is *held* while an activity attempt of it runs here, and while any
thread that attempt offloaded through ``run_in_thread`` runs, including a
thread whose caller stopped waiting (a stranded thread outlives a cancelled or
timed-out attempt). The worker's run-state sweeper consults this before it
deletes a run's local files: Temporal reports a terminated or timed-out run as
closed while its attempt, or a thread it started, may still be reading or
writing them.

Each change bumps the run's generation, so a caller that checks "not held"
and then does slow work (a filesystem check off the loop) can confirm nothing
started or finished in between.

Thread-safe: holds are taken on the event loop and given back from pool
threads. Lives in ``_runtime`` so ``run_in_thread`` can take a hold without
importing the execution layer.
"""

from __future__ import annotations

import threading
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar

RunKey = tuple[str, str]
"""``(workflow_id, run_id)`` of a run."""

_lock = threading.Lock()
_holds: dict[RunKey, int] = {}
_generations: dict[RunKey, int] = {}

#: The run the current activity attempt belongs to, set for the extent of the
#: attempt. ``run_in_thread`` reads it to hold the run for its thread.
_CURRENT_RUN: ContextVar[RunKey | None] = ContextVar(
    "atlan_current_run_hold", default=None
)


def acquire(run: RunKey) -> None:
    """Hold *run*: something of it runs here until the matching :func:`release`."""
    with _lock:
        _holds[run] = _holds.get(run, 0) + 1
        _generations[run] = _generations.get(run, 0) + 1


def release(run: RunKey) -> None:
    """Give back one hold of *run*, taken by :func:`acquire`."""
    with _lock:
        left = _holds.get(run, 0) - 1
        if left > 0:
            _holds[run] = left
        else:
            _holds.pop(run, None)
        _generations[run] = _generations.get(run, 0) + 1


def snapshot(run: RunKey) -> tuple[int, int]:
    """``(holds, generation)`` of *run*: equal snapshots mean nothing changed."""
    with _lock:
        return _holds.get(run, 0), _generations.get(run, 0)


def forget(run: RunKey) -> None:
    """Drop *run*'s generation once nothing tracks the run any more.

    A run still held keeps its entry: the hold's release needs it.
    """
    with _lock:
        if run not in _holds:
            _generations.pop(run, None)


def acquire_current() -> RunKey | None:
    """Hold the current attempt's run, if there is one; return what was held."""
    run = _CURRENT_RUN.get()
    if run is not None:
        acquire(run)
    return run


@contextmanager
def holding_run(run: RunKey) -> Iterator[None]:
    """Hold *run* and make it the current run for the extent of the block."""
    acquire(run)
    token = _CURRENT_RUN.set(run)
    try:
        yield
    finally:
        _CURRENT_RUN.reset(token)
        release(run)
