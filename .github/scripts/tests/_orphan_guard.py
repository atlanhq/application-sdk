"""Find and kill processes that a test run started and left running.

A child process that outlives the pytest session keeps running after the CI
step that started it has finished. The runner then has to find and kill it in
its post-job "Cleaning up orphan processes" step, and the job's
``timeout-minutes`` still counts while it does (FND-5881). The guard in
``conftest.py`` uses this module to make such a leak fail the run loudly, and
to kill the leaked processes so the job never waits on them.

How a leaked process is recognised: the session puts a unique token in
``os.environ`` before any test runs. Every child that inherits the environment
carries it, and so do that child's own children, even after one of them is
reparented to init. A child started with an explicit ``env=`` does not inherit
the token, so the scan also walks the session's live descendants by parent pid.
Only a process that both drops the token and detaches from the tree is missed.

The scan never kills by process group. In CI the step's shell, and possibly the
runner itself, can share pytest's process group.
"""

from __future__ import annotations

import os
import secrets
import signal
import subprocess
import sys
from pathlib import Path

MARKER = "SCRIPTS_TESTS_SESSION_TOKEN"


class ScanError(RuntimeError):
    """The process table could not be read.

    Raised rather than returning "nothing leaked": a scan that saw nothing
    proves nothing, and the guard must fail closed.
    """


def install_marker() -> str:
    """Put a fresh session token in ``os.environ`` and return it."""
    token = f"{os.getpid()}-{secrets.token_hex(8)}"
    os.environ[MARKER] = token
    return token


def _proc_table_linux() -> tuple[dict[int, int], set[int], set[int]]:
    """Return (ppid by pid, zombie pids, pids whose environ holds the token)."""
    token = f"{MARKER}={os.environ.get(MARKER, '')}".encode()
    parents: dict[int, int] = {}
    zombies: set[int] = set()
    marked: set[int] = set()
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        pid = int(entry.name)
        try:
            stat = (entry / "stat").read_text()
            # The command name is in parentheses and may contain spaces, so the
            # fields after it are split from its closing parenthesis.
            fields = stat[stat.rindex(")") + 2 :].split()
            parents[pid] = int(fields[1])
            if fields[0] == "Z":
                zombies.add(pid)
            if token in (entry / "environ").read_bytes().split(b"\0"):
                marked.add(pid)
        except (OSError, ValueError, IndexError):
            # Exited mid-scan, or another user's process. Neither is ours.
            continue
    if os.getpid() not in parents:
        raise ScanError("/proc lists no processes, not even this one")
    return parents, zombies, marked


def _proc_table_ps() -> tuple[dict[int, int], set[int], set[int]]:
    """The same table from ``ps``, for macOS, which has no ``/proc``.

    ``ps -E`` appends each process's environment to its command line. Only the
    pid is read from those lines; the environment is never printed.

    macOS hides the environment of its own system binaries (``/bin/sleep``,
    ``/bin/sh``), so an orphaned one carries the token unseen and only the
    parent-pid walk can find it. The Linux scan, which is what CI runs, has no
    such gap. Locally a leak of that shape can pass; in CI it fails.
    """
    token = f"{MARKER}={os.environ.get(MARKER, '')}"
    listing = subprocess.Popen(
        ["ps", "-A", "-o", "pid=,ppid=,stat="],
        stdout=subprocess.PIPE,
        text=True,
    )
    table, _ = listing.communicate()
    if listing.returncode != 0:
        raise ScanError(f"`ps -A` exited {listing.returncode}")
    parents: dict[int, int] = {}
    zombies: set[int] = set()
    for line in table.splitlines():
        pid, ppid, stat = line.split()[:3]
        parents[int(pid)] = int(ppid)
        if stat.startswith("Z"):
            zombies.add(int(pid))
    if os.getpid() not in parents:
        raise ScanError("`ps -A` lists no processes, not even this one")
    # The listing names itself, as a child of this process.
    parents.pop(listing.pid, None)
    with_env = subprocess.Popen(
        ["ps", "-A", "-E", "-ww", "-o", "pid=,command="],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
    )
    out, _ = with_env.communicate()
    if with_env.returncode != 0 or not out.strip():
        raise ScanError(f"`ps -A -E` exited {with_env.returncode} or listed nothing")
    marked = {
        int(line.split(maxsplit=1)[0])
        for line in out.splitlines()
        if f" {token} " in f"{line} "
    }
    # The second ps is this scan's own child and carries the token. It has
    # exited by now.
    marked.discard(with_env.pid)
    return parents, zombies, marked


def leaked_pids() -> list[int]:
    """Live processes this session started, other than the session itself.

    Empty when no token was installed, or on a platform with neither ``/proc``
    nor a BSD ``ps`` (Windows), where the guard does not run.
    """
    if MARKER not in os.environ or sys.platform == "win32":
        return []
    if Path("/proc/self/stat").exists():
        parents, zombies, marked = _proc_table_linux()
    else:
        parents, zombies, marked = _proc_table_ps()
    me = os.getpid()
    children: dict[int, list[int]] = {}
    for pid, ppid in parents.items():
        children.setdefault(ppid, []).append(pid)
    descendants: set[int] = set()
    stack = list(children.get(me, []))
    while stack:
        pid = stack.pop()
        if pid not in descendants:
            descendants.add(pid)
            stack.extend(children.get(pid, []))
    # A zombie has already exited. It holds no resources a runner waits on and
    # vanishes with its parent, which is this process.
    found = (marked | descendants) - zombies - {me}
    return sorted(pid for pid in found if pid in parents)


def describe(pids: list[int]) -> list[str]:
    """``pid (command name)`` for each pid, without arguments or environment."""
    if not pids:
        return []
    out = subprocess.run(
        ["ps", "-o", "pid=,comm=", "-p", ",".join(map(str, pids))],
        capture_output=True,
        text=True,
        check=False,
    ).stdout
    return [line.strip() for line in out.splitlines() if line.strip()]


def identity(pid: int) -> str | None:
    """Something that changes when ``pid`` is reused: its start time.

    None when the process has exited. Linux reads the start time in clock ticks
    from ``/proc``; macOS reads ``ps``'s start time, to the second.
    """
    proc = Path(f"/proc/{pid}/stat")
    if Path("/proc/self/stat").exists():
        try:
            stat = proc.read_text()
        except OSError:
            return None
        # Field 22, counted from the field after the parenthesised name (3).
        return stat[stat.rindex(")") + 2 :].split()[19]
    out = subprocess.run(
        ["ps", "-o", "lstart=", "-p", str(pid)],
        capture_output=True,
        text=True,
        check=False,
    ).stdout.strip()
    return out or None


def identities(pids: list[int]) -> dict[int, str]:
    """``identity`` of each pid still running, read straight after the scan."""
    found = {pid: identity(pid) for pid in pids}
    return {pid: ident for pid, ident in found.items() if ident is not None}


def kill(expected: dict[int, str]) -> None:
    """SIGKILL each pid, but only while it is still the process the scan saw.

    Between the scan and this call a leaked process can exit and its pid be
    reused by an unrelated one, maybe the runner's. On Linux a pidfd pins the
    process before its identity is checked, so the check and the signal hit the
    same process. Elsewhere the check runs just before ``os.kill``, which
    narrows that window to a few microseconds.
    """
    for pid, ident in expected.items():
        if hasattr(os, "pidfd_open"):
            try:
                fd = os.pidfd_open(pid)
            except ProcessLookupError:
                continue
            try:
                if identity(pid) == ident:
                    signal.pidfd_send_signal(fd, signal.SIGKILL)
            except ProcessLookupError:
                pass
            finally:
                os.close(fd)
            continue
        if identity(pid) != ident:
            continue
        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            continue
