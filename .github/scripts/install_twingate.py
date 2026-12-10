#!/usr/bin/env python3
"""Install the Twingate client, riding out a few minutes of package-host outage.

Called by ``.github/actions/twingate-connect/action.yml``. The install makes
three requests to ``packages.twingate.com``: the signing key, ``apt-get
update`` on the Twingate list, and ``apt-get install twingate``. A short outage
on that host used to fail the connect, and with it an app's Publish to
Marketplace job, because each request had about a minute of retries at most
(FND-6223).

All three requests share one retry loop. When a request fails, the loop waits
(``DELAYS_S``: 15s, 30s, 60s, 60s, 60s) and resumes from the request that
failed; requests that already succeeded are not repeated. No new attempt starts
once ``RETRY_WINDOW_S`` has passed, so the whole install is bounded by
``WORST_CASE_S``, which the step-limit test in
``tests/test_dataforge_lifecycle_wiring.py`` counts against every caller's
``timeout-minutes``.

Why retry rather than cache: caching only the key does nothing, because the
next two requests fail during the same outage, and an ``actions/cache`` of the
``.deb`` is per caller repo and starts empty.

The key is still verified: the source list uses ``signed-by``, never
``trusted=yes``. The package runs as root and creates network interfaces on the
runner, so skipping signature verification to get past an outage is not an
option.

Every failed attempt prints a ``::warning::`` naming the attempt and the
request, so the Actions log shows the outage. Once the window runs out, the
script prints the ``::error::`` for the request that failed and exits 1; the
action then runs its teardown.

Usage:
    python3 install_twingate.py
"""

from __future__ import annotations

import subprocess
import sys
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass

KEY_URL = "https://packages.twingate.com/apt/gpg.key"
KEYRING = "/usr/share/keyrings/twingate-client-keyring.gpg"
SOURCE_LIST = "/etc/apt/sources.list.d/twingate.list"
SOURCE_LINE = f"deb [signed-by={KEYRING}] https://packages.twingate.com/apt/ * *\n"

# Waits between attempts. One more attempt than delays.
DELAYS_S = (15, 30, 60, 60, 60)
# No attempt starts after this many seconds from the first one.
RETRY_WINDOW_S = 240

# Per-command limits. Each `timeout -k K N` command can run for N + K seconds.
CURL_MAX_TIME_S = 15
GPG_TIMEOUT_S, GPG_KILL_S = 15, 5
UPDATE_TIMEOUT_S, UPDATE_KILL_S = 45, 10
INSTALL_TIMEOUT_S, INSTALL_KILL_S = 60, 10
# What subprocess.run is allowed on top of the command's own limit, so a hung
# `sudo` still returns.
_GRACE_S = 5


@dataclass(frozen=True)
class Request:
    """One request to the package host: commands piped in order."""

    name: str
    commands: tuple[tuple[str, ...], ...]
    error: str
    bound_s: int


REQUESTS = (
    Request(
        name="signing key",
        commands=(
            ("curl", "-fsSL", "--max-time", str(CURL_MAX_TIME_S), KEY_URL),
            (
                "sudo",
                "timeout",
                "-k",
                str(GPG_KILL_S),
                str(GPG_TIMEOUT_S),
                "gpg",
                "--batch",
                "--yes",
                "--dearmor",
                "-o",
                KEYRING,
            ),
        ),
        error="could not fetch the Twingate signing key.",
        bound_s=CURL_MAX_TIME_S + GPG_TIMEOUT_S + GPG_KILL_S,
    ),
    Request(
        name="apt-get update",
        # Refresh only the Twingate list. A full `apt-get update` pulls every
        # repo the runner image ships and fails if any one of them is having a
        # bad day, which has nothing to do with Twingate.
        commands=(
            (
                "sudo",
                "timeout",
                "-k",
                str(UPDATE_KILL_S),
                str(UPDATE_TIMEOUT_S),
                "apt-get",
                "update",
                "-yq",
                "-o",
                "Dir::Etc::sourcelist=sources.list.d/twingate.list",
                "-o",
                "Dir::Etc::sourceparts=-",
                "-o",
                "APT::Get::List-Cleanup=0",
            ),
        ),
        error="apt-get update failed for the Twingate repo.",
        bound_s=UPDATE_TIMEOUT_S + UPDATE_KILL_S,
    ),
    Request(
        name="apt-get install",
        commands=(
            (
                "sudo",
                "timeout",
                "-k",
                str(INSTALL_KILL_S),
                str(INSTALL_TIMEOUT_S),
                "apt-get",
                "install",
                "-yq",
                "twingate",
            ),
        ),
        error="twingate package failed to install.",
        bound_s=INSTALL_TIMEOUT_S + INSTALL_KILL_S,
    ),
)

# The longest the install can take: the last attempt starts no later than
# RETRY_WINDOW_S and runs every request at its limit.
WORST_CASE_S = RETRY_WINDOW_S + sum(r.bound_s for r in REQUESTS) + 10

# (argv, stdin, limit in seconds) -> (exit code, stdout)
Runner = Callable[[Sequence[str], bytes | None, int], tuple[int, bytes]]


def _run(argv: Sequence[str], stdin: bytes | None, limit_s: int) -> tuple[int, bytes]:
    try:
        done = subprocess.run(
            list(argv),
            input=stdin,
            stdout=subprocess.PIPE,
            check=False,
            timeout=limit_s + _GRACE_S,
        )
    except subprocess.TimeoutExpired:
        return 124, b""
    return done.returncode, done.stdout


def _attempt(request: Request, run: Runner) -> int:
    """Run *request*'s commands as a pipe. Returns the first non-zero code."""
    data: bytes | None = None
    for argv in request.commands:
        code, data = run(argv, data, request.bound_s)
        if code != 0:
            return code
    return 0


def write_source_list(run: Runner = _run) -> bool:
    code, _ = run(("sudo", "tee", SOURCE_LIST), SOURCE_LINE.encode(), 10)
    return code == 0


def install(
    run: Runner = _run,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> int:
    """Run every request, retrying a failed one inside the retry window."""
    start = clock()
    pending = list(REQUESTS)
    attempt = 1
    max_attempts = len(DELAYS_S) + 1
    while pending:
        request = pending[0]
        code = _attempt(request, run)
        if code == 0:
            pending.pop(0)
            continue
        elapsed = clock() - start
        delay = DELAYS_S[attempt - 1] if attempt <= len(DELAYS_S) else None
        if delay is None or elapsed + delay > RETRY_WINDOW_S:
            print(
                f"::warning::Twingate install attempt {attempt}/{max_attempts}: "
                f"{request.name} failed (exit {code}) after {elapsed:.0f}s; "
                f"retry window of {RETRY_WINDOW_S}s used up.",
                flush=True,
            )
            print(f"::error::{request.error}", flush=True)
            return 1
        print(
            f"::warning::Twingate install attempt {attempt}/{max_attempts}: "
            f"{request.name} failed (exit {code}) after {elapsed:.0f}s; "
            f"retrying in {delay}s.",
            flush=True,
        )
        sleep(delay)
        attempt += 1
    return 0


def main(
    run: Runner = _run,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> int:
    if not write_source_list(run):
        print("::error::could not write the Twingate apt source list.", flush=True)
        return 1
    return install(run, sleep, clock)


if __name__ == "__main__":
    sys.exit(main())
