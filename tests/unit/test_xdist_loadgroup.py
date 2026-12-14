"""The root xdist options: ``--dist loadgroup`` must keep an ``xdist_group`` on
one worker (FND-5243), and a crashed worker must end the run (FND-5898).

The root ``addopts`` passes ``--dist loadgroup`` so the ``procpool`` tests,
which spawn ``run_fault_isolated``'s process-pool children, share one worker
instead of starving timing-sensitive tests of CPU on every worker (FND-4237).
pytest 9.2 with pytest-xdist 3.8 drops the grouping without an error: the
grouped tests spread across workers like plain ``load``. This runs a real
inner ``-n 2`` session, so a pytest or xdist bump that breaks grouping again
fails here instead of passing silently.

pytest-xdist 3.8.0's loadgroup scheduler hangs the run when a worker crashes
and is replaced, so the root ``addopts`` passes ``--max-worker-restart=0``.
The crash tests below run an inner session with the root ``addopts`` read from
``pyproject.toml``, so dropping that flag, or an xdist bump that changes how a
crash ends the run, fails here rather than as a 15-minute ``cancelled`` leg.

What they pin is that the run ends, fails, and names only the crashed test, not
how many times it is counted. pytest-xdist 3.9 requeues the crashed test's
unfinished work unit onto the surviving worker before
``--max-worker-restart=0`` shuts the session down, so that worker can run the
test again and crash too: one or two ``FAILED`` lines, both for the crashed
test, depending on timing (FND-6366).
"""

from __future__ import annotations

import re
import shlex
import tomllib
from pathlib import Path

import pytest

pytest_plugins = ["pytester"]

_TESTS = """
import pytest


@pytest.mark.xdist_group("g")
@pytest.mark.parametrize("i", range(4))
def test_grouped(i):
    pass
"""

_WORKER = re.compile(r"^\[(gw\d+)\] .*PASSED .*test_grouped\[")


def test_xdist_group_runs_on_one_worker(pytester: pytest.Pytester) -> None:
    pytester.makeini("[pytest]\nasyncio_default_fixture_loop_scope = function\n")
    pytester.makepyfile(test_inner=_TESTS)

    result = pytester.runpytest_subprocess(
        "-n", "2", "--dist", "loadgroup", "-v", "-p", "no:randomly"
    )

    result.assert_outcomes(passed=4)
    workers = {m.group(1) for line in result.outlines if (m := _WORKER.match(line))}
    # Plain `load` hands four items to two workers two apiece, so one worker
    # here means the group held.
    assert len(workers) == 1, workers


_ROOT_ADDOPTS = shlex.split(
    tomllib.loads(
        (Path(__file__).resolve().parents[2] / "pyproject.toml").read_text(
            encoding="utf-8"
        )
    )["tool"]["pytest"]["ini_options"]["addopts"]
)

# The crashing test sorts last, so the worker that runs it has already
# finished other work units: those are what 3.8.0 requeued to the replacement.
_CRASHING_TESTS = """
import os
import time

import pytest


@pytest.mark.parametrize("i", range(8))
def test_ok(i):
    pass


def test_zz_crash():
    {body}
"""

# A hang the inner session would sit in for good: the guard is the timeout.
_HANG_SECONDS = 600


@pytest.mark.parametrize(
    ("body", "extra_args"),
    [
        pytest.param("os._exit(1)", (), id="native-crash"),
        # The Windows unit leg's per-test guard (unit_test_command.py): the
        # thread method ends a hung test by killing its worker.
        pytest.param(
            f"time.sleep({_HANG_SECONDS})",
            ("--timeout=5", "--timeout-method=thread"),
            id="per-test-timeout",
        ),
    ],
)
def test_crashed_worker_fails_the_run_and_names_the_test(
    pytester: pytest.Pytester, body: str, extra_args: tuple[str, ...]
) -> None:
    pytester.makeini("[pytest]\nasyncio_default_fixture_loop_scope = function\n")
    pytester.makepyfile(test_inner=_CRASHING_TESTS.format(body=body))

    # Without the root options' fix the inner run never ends; the timeout
    # turns that into a failure here instead of a hung unit leg.
    result = pytester.runpytest_subprocess(
        *_ROOT_ADDOPTS, "-n", "2", "-q", "-p", "no:randomly", *extra_args, timeout=60
    )

    outcomes = result.parseoutcomes()
    assert outcomes.get("passed") == 8, outcomes
    assert outcomes.get("errors", 0) == 0, outcomes
    # pytest-xdist 3.9 may hand the crashed test to the surviving worker
    # before the session shuts down, so it crashes there too and is counted
    # twice. Any count is fine as long as every failure is that test.
    failed = outcomes.get("failed", 0)
    assert failed >= 1, outcomes
    failed_lines = [line for line in result.outlines if line.startswith("FAILED ")]
    assert len(failed_lines) == failed, failed_lines
    assert all(
        line.startswith("FAILED test_inner.py::test_zz_crash ") for line in failed_lines
    ), failed_lines
    result.stdout.fnmatch_lines(
        ["*worker 'gw*' crashed while running 'test_inner.py::test_zz_crash'*"]
    )
