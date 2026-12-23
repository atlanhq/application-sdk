#!/usr/bin/env python3
"""Spread the Twingate connects out, then wait for the client before probing.

Called by ``.github/actions/twingate-connect/action.yml`` (FND-6539).

A full connector e2e run starts up to 19 legs at the same moment, and all of
them use one shared service account. Twingate's controller throttles the burst:
each client logs ``failed to get SD: local throttling, code 500``, backs off on
its own and reports ``online`` some seconds later (about 14s in the run that
prompted this). The action used to probe the target right after ``twingate
start``, six times 3s apart. While the client is still authenticating, a probe
leaves through the runner's public address and gets a fast 403 from the
tenant's edge, so the six attempts were spent in about 18s and the leg failed
even though the tunnel came up seconds later.

Two subcommands:

``jitter``
    Sleep a random 0..``--max-seconds`` before the client starts, so legs that
    begin together do not all reach the controller in the same second.

``await``
    Poll ``twingate status`` until it reports ``online`` (``ONLINE_BUDGET_S``).
    Then probe ``<url>/health`` until it answers 200 (``PROBE_BUDGET_S``). If
    the client never reports ``online``, the probe still runs: the status text
    is the client's to change, and probing anyway is never worse than the old
    behaviour. Sets the ``connected`` step output and exits 0 on a 200. On
    no 200 it prints the client's status and its last journal lines, then
    exits 1; the action tears the tunnel down on 1, as it does when setup or
    start fail.

Each wait stops on a deadline: no new call starts once it has passed, so a
wait ends at most one call limit after its budget. ``WORST_CASE_S`` is the sum
of both waits, the jitter and the diagnostics; the step-limit test in
``tests/test_dataforge_lifecycle_wiring.py`` counts it against every caller's
``timeout-minutes``.

Usage:
    python3 twingate_await_online.py jitter [--max-seconds N]
    python3 twingate_await_online.py await --url https://host
"""

from __future__ import annotations

import argparse
import random
import subprocess
import sys
import time
from collections.abc import Sequence

import _gha

JITTER_MAX_S = 15

ONLINE_BUDGET_S = 60
STATUS_POLL_S = 2
# `twingate status` answers locally; 10s is a hung client, not a slow one.
STATUS_CALL_LIMIT_S = 10

PROBE_BUDGET_S = 45
PROBE_POLL_S = 3
CURL_MAX_TIME_S = 10
# What subprocess.run allows on top of curl's own --max-time.
_GRACE_S = 5
PROBE_CALL_LIMIT_S = CURL_MAX_TIME_S + _GRACE_S

# Printed when no probe answered 200.
DIAGNOSTICS = (
    ("twingate", "status"),
    ("sudo", "journalctl", "-u", "twingate", "--no-pager", "-n", "50"),
)
DIAGNOSTIC_CALL_LIMIT_S = 10

WORST_CASE_S = (
    JITTER_MAX_S
    + ONLINE_BUDGET_S
    + STATUS_CALL_LIMIT_S
    + len(DIAGNOSTICS) * DIAGNOSTIC_CALL_LIMIT_S
    + PROBE_BUDGET_S
    + PROBE_CALL_LIMIT_S
)


def run(args: Sequence[str], limit_s: int) -> str:
    """Run *args* and return its stdout; empty on a failure or a timeout.

    The one subprocess seam: tests replace it.
    """
    try:
        done = subprocess.run(
            list(args),
            capture_output=True,
            text=True,
            timeout=limit_s,
            check=False,
        )
    except (subprocess.TimeoutExpired, OSError):
        return ""
    return done.stdout


def client_state() -> str:
    """The client's state as ``twingate status`` prints it, lower-cased."""
    lines = run(["twingate", "status"], STATUS_CALL_LIMIT_S).strip().splitlines()
    return lines[-1].strip().lower() if lines else ""


def probe(url: str) -> str:
    """The HTTP status of ``<url>/health``, or ``000`` when nothing answered."""
    code = run(
        [
            "curl",
            "-s",
            "-o",
            "/dev/null",
            "-w",
            "%{http_code}",
            "--max-time",
            str(CURL_MAX_TIME_S),
            f"{url.rstrip('/')}/health",
        ],
        PROBE_CALL_LIMIT_S,
    ).strip()
    return code or "000"


def wait_online() -> bool:
    """Poll the client until it reports ``online`` or the budget runs out."""
    start = time.monotonic()
    deadline = start + ONLINE_BUDGET_S
    while True:
        state = client_state()
        waited = time.monotonic() - start
        if state == "online":
            print(f"Twingate client online after {waited:.0f}s.")
            return True
        if time.monotonic() + STATUS_POLL_S >= deadline:
            print(
                f"::warning::Twingate client still '{state or 'unknown'}' after "
                f"{waited:.0f}s; probing anyway."
            )
            return False
        time.sleep(STATUS_POLL_S)


def wait_reachable(url: str) -> bool:
    """Probe *url* until it answers 200 or the budget runs out."""
    print(f"Probing {url}/health")
    deadline = time.monotonic() + PROBE_BUDGET_S
    attempt = 0
    while True:
        attempt += 1
        code = probe(url)
        if code == "200":
            print(f"Tunnel up and {url} reachable (attempt {attempt}).")
            return True
        print(f"  attempt {attempt}: HTTP {code}")
        if time.monotonic() + PROBE_POLL_S >= deadline:
            return False
        time.sleep(PROBE_POLL_S)


def await_connected(url: str) -> int:
    wait_online()
    if wait_reachable(url):
        _gha.set_output("connected", "true")
        return 0
    _gha.set_output("connected", "false")
    print(
        f"::error::Twingate started but {url}/health never returned 200 "
        f"within {PROBE_BUDGET_S}s."
    )
    print("::group::Diagnostics")
    for command in DIAGNOSTICS:
        print(run(command, DIAGNOSTIC_CALL_LIMIT_S), end="")
    print("::endgroup::")
    return 1


def jitter(max_s: float) -> None:
    delay = random.uniform(0, max(0.0, max_s))
    print(f"Spreading Twingate connects: waiting {delay:.1f}s.")
    time.sleep(delay)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Spread Twingate connects, then wait for the client before probing."
    )
    sub = parser.add_subparsers(dest="command", required=True)
    j = sub.add_parser("jitter")
    j.add_argument("--max-seconds", type=float, default=JITTER_MAX_S)
    a = sub.add_parser("await")
    a.add_argument("--url", required=True)
    args = parser.parse_args(argv)
    if args.command == "jitter":
        jitter(min(args.max_seconds, JITTER_MAX_S))
        return 0
    return await_connected(args.url)


if __name__ == "__main__":
    sys.exit(main())
