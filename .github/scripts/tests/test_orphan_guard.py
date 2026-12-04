"""The guard that fails the session when a test leaves a process running.

See ``_orphan_guard.py`` and the hooks at the end of ``conftest.py`` (FND-5881).
"""

from __future__ import annotations

import os
import select
import signal
import subprocess
import sys
import textwrap
from collections.abc import Iterator
from pathlib import Path

import _orphan_guard
import pytest

TESTS_DIR = Path(__file__).parent

pytestmark = pytest.mark.skipif(
    sys.platform == "win32", reason="the guard reads /proc or BSD ps"
)

#: For the tests that scan THIS session. Under pytest-xdist conftest leaves the
#: guard off (workers are children by design), so there is no token to find.
#: The inner-session tests below start their own pytest and still run.
needs_guard = pytest.mark.skipif(
    bool(os.environ.get("PYTEST_XDIST_WORKER")),
    reason="the guard is off under pytest-xdist",
)

_SLEEP = [sys.executable, "-c", "import time; time.sleep(60)"]


@pytest.fixture
def reap() -> Iterator[list[subprocess.Popen[bytes]]]:
    """Kill and wait for every process a test appends here."""
    procs: list[subprocess.Popen[bytes]] = []
    yield procs
    for proc in procs:
        proc.kill()
        proc.wait(timeout=30)


def _kill_pid(pid: int) -> None:
    try:
        os.kill(pid, signal.SIGKILL)
    except ProcessLookupError:
        pass


def _alive(pid: int) -> bool:
    """Whether ``pid`` still runs, allowing init a few seconds to reap it.

    ``select`` waits instead of ``time.sleep``, which conftest stubs out.
    """
    for _ in range(100):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        select.select([], [], [], 0.05)
    return True


@needs_guard
def test_this_session_installed_the_marker() -> None:
    """Without the token the scan finds nothing, so the guard would be inert."""
    assert os.environ.get(_orphan_guard.MARKER)


@needs_guard
def test_a_running_child_is_found_and_a_reaped_one_is_not(
    reap: list[subprocess.Popen[bytes]],
) -> None:
    proc = subprocess.Popen(_SLEEP)
    reap.append(proc)
    assert proc.pid in _orphan_guard.leaked_pids()

    proc.kill()
    proc.wait(timeout=30)
    assert proc.pid not in _orphan_guard.leaked_pids()


@needs_guard
def test_a_child_started_with_an_explicit_env_is_found(
    reap: list[subprocess.Popen[bytes]],
) -> None:
    """``env=`` drops the token; the parent-pid walk still sees the child."""
    env = {k: v for k, v in os.environ.items() if k != _orphan_guard.MARKER}
    proc = subprocess.Popen(_SLEEP, env=env)
    reap.append(proc)
    assert proc.pid in _orphan_guard.leaked_pids()


@needs_guard
def test_a_grandchild_whose_parent_exited_is_found(tmp_path: Path) -> None:
    """The shape the runner's cleanup reports: a ``uv`` or ``python`` whose
    parent is gone, reparented to init and in its own session. Only the
    inherited token ties it to this run."""
    pid_file = tmp_path / "pid"
    launcher = textwrap.dedent(
        f"""
        import subprocess, sys
        p = subprocess.Popen({_SLEEP!r}, start_new_session=True)
        open({str(pid_file)!r}, "w").write(str(p.pid))
        """
    )
    subprocess.run([sys.executable, "-c", launcher], check=True, timeout=30)
    orphan = int(pid_file.read_text())
    try:
        assert orphan in _orphan_guard.leaked_pids()
    finally:
        _kill_pid(orphan)


class _FailedPs:
    """A ``ps`` that exits 1 having printed nothing."""

    pid = 0
    returncode = 1

    def __init__(self, *_a: object, **_k: object) -> None:
        pass

    def communicate(self) -> tuple[str, str]:
        return "", ""


def test_a_ps_that_fails_is_a_scan_error_not_an_empty_table(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An empty table would read as "nothing leaked". The scan fails closed."""
    monkeypatch.setattr(_orphan_guard.subprocess, "Popen", _FailedPs)
    with pytest.raises(_orphan_guard.ScanError, match="exited 1"):
        _orphan_guard._proc_table_ps()


def test_a_reused_pid_is_not_killed(reap: list[subprocess.Popen[bytes]]) -> None:
    """kill() signals a pid only while it is still the process the scan saw."""
    proc = subprocess.Popen(_SLEEP)
    reap.append(proc)
    ident = _orphan_guard.identity(proc.pid)
    assert ident is not None

    _orphan_guard.kill({proc.pid: f"not {ident}"})
    # A SIGKILL lands asynchronously; give one time to (wrongly) take effect.
    # ``select`` waits for real, where conftest's ``time.sleep`` would not.
    select.select([], [], [], 0.5)
    assert proc.poll() is None, "a pid whose start time changed was signalled"

    _orphan_guard.kill({proc.pid: ident})
    assert proc.wait(timeout=30) == -signal.SIGKILL


def _run_inner_session(tmp_path: Path, body: str) -> subprocess.CompletedProcess[str]:
    """Run a one-test pytest session that loads this suite's real conftest hooks."""
    (tmp_path / "conftest.py").write_text(
        textwrap.dedent(
            f"""
            import importlib.util, sys
            sys.path.insert(0, {str(TESTS_DIR)!r})
            spec = importlib.util.spec_from_file_location(
                "scripts_tests_conftest", {str(TESTS_DIR / "conftest.py")!r}
            )
            real = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(real)
            pytest_configure = real.pytest_configure
            pytest_runtest_protocol = real.pytest_runtest_protocol
            pytest_sessionfinish = real.pytest_sessionfinish
            """
        )
    )
    (tmp_path / "test_inner.py").write_text(textwrap.dedent(body))
    return subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-q",
            "-p",
            "no:cacheprovider",
            "-o",
            "addopts=",
            "--rootdir",
            str(tmp_path),
            str(tmp_path),
        ],
        capture_output=True,
        text=True,
        timeout=120,
        cwd=tmp_path,
        check=False,
    )


def test_a_session_that_leaks_a_child_fails_and_kills_it(tmp_path: Path) -> None:
    """Red-green for the hook itself: the leaking session's tests all pass,
    yet it exits 1, names the process, and leaves it dead."""
    pid_file = tmp_path / "leaked.pid"
    result = _run_inner_session(
        tmp_path,
        f"""
        import subprocess, sys
        def test_leaks():
            p = subprocess.Popen({_SLEEP!r})
            open({str(pid_file)!r}, "w").write(str(p.pid))
        """,
    )
    leaked = int(pid_file.read_text())
    try:
        assert result.returncode == pytest.ExitCode.TESTS_FAILED, result.stdout
        assert "1 passed" in result.stdout
        assert "leaked child processes" in result.stdout
        assert str(leaked) in result.stdout
        assert "first seen after test_inner.py" in result.stdout
        assert not _alive(leaked)
    finally:
        _kill_pid(leaked)


def test_a_session_that_reaps_its_children_passes(tmp_path: Path) -> None:
    result = _run_inner_session(
        tmp_path,
        f"""
        import subprocess
        def test_reaps():
            p = subprocess.Popen({_SLEEP!r})
            p.kill()
            p.wait(timeout=30)
        """,
    )
    assert result.returncode == pytest.ExitCode.OK, result.stdout
    assert "leaked child processes" not in result.stdout
