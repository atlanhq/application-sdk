"""``--dist loadgroup`` must keep an ``xdist_group`` on one worker (FND-5243).

The root ``addopts`` passes ``--dist loadgroup`` so the ``procpool`` tests,
which spawn ``run_fault_isolated``'s process-pool children, share one worker
instead of starving timing-sensitive tests of CPU on every worker (FND-4237).
pytest 9.2 with pytest-xdist 3.8 drops the grouping without an error: the
grouped tests spread across workers like plain ``load``. This runs a real
inner ``-n 2`` session, so a pytest or xdist bump that breaks grouping again
fails here instead of passing silently.
"""

from __future__ import annotations

import re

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
