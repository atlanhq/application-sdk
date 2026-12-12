"""Shared pytest fixtures for the .github/scripts test suite."""

from __future__ import annotations

import sys
import time
from collections.abc import Iterator

import _orphan_guard
import pytest


@pytest.fixture(autouse=True)
def _no_retry_sleep(monkeypatch: pytest.MonkeyPatch) -> None:
    """Skip real backoff, but let the skipped time still COUNT.

    ``renovate_pkl_sync.regenerate`` retries ``pkl eval`` with a real
    ``time.sleep`` backoff (``EVAL_RETRY_SLEEP_S``). Tests that stub eval to fail
    would otherwise block for the full backoff on every attempt. That is what
    this started as: a sleep that vanished.

    A vanishing sleep is only safe for a loop bounded by an ATTEMPT COUNT. Every
    wait in these scripts that is bounded by a DEADLINE instead — ``while
    time.monotonic() < deadline`` — reads the real clock, so removing the sleep
    from between the iterations does not shorten the wait by one second. It just
    converts a patient poll into a busy spin that runs the loop body as fast as
    the interpreter can, for the full wall-clock budget. With ``capsys``
    capturing a progress line per iteration, that also buffers the spin's output
    in memory: one such test held 2.4 GB and ran for its entire 300s budget.
    (pytest.ini's ``timeout`` now fails a test like that after 60 s, by name.)

    So the stub advances a clock instead of discarding the sleep. ``sleep(10)``
    costs nothing and moves ``monotonic`` forward ten seconds, which is what the
    deadline loops are actually asking about — a 300s budget polled every 10s
    now ends after 30 iterations, instantly, having exercised the real loop and
    the real bound. Attempt-counted loops are unaffected.

    Patched on the stdlib module, as the string form it replaces was: every
    script here does ``import time`` and reads the attribute at call time. Safe
    to do globally in THIS suite because nothing in ``.github/scripts`` runs an
    event loop — asyncio's timers read the same ``time.monotonic``, and a clock
    that jumps would fire them early. Check that still holds before copying this
    fixture somewhere that does.
    """
    offset = 0.0
    real_monotonic = time.monotonic

    def _sleep(seconds: float = 0.0, *_a: object, **_k: object) -> None:
        nonlocal offset
        offset += max(float(seconds), 0.0)

    def _monotonic() -> float:
        return real_monotonic() + offset

    monkeypatch.setattr(time, "sleep", _sleep)
    monkeypatch.setattr(time, "monotonic", _monotonic)


# --- processes a test leaves running (FND-5881) ------------------------------
#
# A child process that outlives this session keeps a CI job alive after its
# last step: the runner's post-job orphan cleanup has to find and kill it, and
# the job's timeout-minutes keeps counting meanwhile. So the session fails when
# a test leaves one behind, names it, and kills it itself. _orphan_guard.py says
# how a leaked process is recognised.
#
# Skipped under pytest-xdist: the workers are this session's children by design.
# The CI job runs the suite in a single process.


def _xdist_active(config: pytest.Config) -> bool:
    return hasattr(config, "workerinput") or bool(
        config.getoption("numprocesses", default=None)
    )


def pytest_configure(config: pytest.Config) -> None:
    if not _xdist_active(config):
        _orphan_guard.install_marker()


#: pid -> the test module after which the scan first saw it running.
_FIRST_SEEN: dict[int, str] = {}


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_protocol(
    item: pytest.Item, nextitem: pytest.Item | None
) -> Iterator[None]:
    """Scan once per module, so a leak names the module that started it.

    Only the session end decides failure. A process seen here that has exited
    by then is no leak.
    """
    yield
    if _xdist_active(item.config):
        return
    if nextitem is not None and nextitem.path == item.path:
        return
    for pid in _orphan_guard.leaked_pids():
        _FIRST_SEEN.setdefault(pid, item.nodeid.split("::")[0])


def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    if _xdist_active(session.config):
        return
    leaked = _orphan_guard.leaked_pids()
    if not leaked:
        return
    # Read identities first, so kill() can refuse a pid reused meanwhile.
    expected = _orphan_guard.identities(leaked)
    leaked = sorted(expected)
    if not leaked:
        return
    names = {int(line.split()[0]): line for line in _orphan_guard.describe(leaked)}
    _orphan_guard.kill(expected)
    reporter = session.config.pluginmanager.get_plugin("terminalreporter")
    lines = [
        f"{len(leaked)} process(es) started by this test session were still "
        "running at its end and have been killed. Reap every child a test "
        "starts (kill() then wait() in a finally, or a context manager):",
        *(
            f"  {names.get(pid, pid)}, first seen after "
            f"{_FIRST_SEEN.get(pid, 'the last test module')}"
            for pid in leaked
        ),
    ]
    if reporter is not None:
        reporter.write_sep("=", "leaked child processes", red=True)
        for line in lines:
            reporter.write_line(line)
    else:
        print("\n".join(lines), file=sys.stderr)
    session.exitstatus = pytest.ExitCode.TESTS_FAILED
