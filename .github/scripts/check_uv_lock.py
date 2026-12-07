#!/usr/bin/env python3
"""Fail a PR whose ``uv.lock`` is not the lock ``pyproject.toml`` resolves to.

Why this exists (FND-3328)
--------------------------
When ``renovate_uv_lock_bounded.py`` refuses a lock bump, it cannot stop
Renovate committing. It withholds the PR another way: it writes a lock carrying
an ``[options]`` table that ``pyproject.toml`` does not declare, which no
``--locked`` / ``--check`` consumer accepts. Until FND-3328 the consumer that
caught it was the image build's ``uv sync --locked`` behind the required
``scan / Build Image``. That job now skips on every PR except the bump-version
PR, and a skipped required check passes, so the refused lock PR would
auto-merge.

This check takes over. It runs ``uv lock --check`` in two shared workflows
every caller pins at ``@main``, so it goes live fleet-wide in the same merge as
the scan skip:

* the Pre-commit job of ``checks-reusable.yaml`` (``pre-commit / Pre-commit``,
  FND-3328), which some repos do not require or never call; and
* the Conformance Gate job of ``conformance-reusable.yaml``
  (``suite / Conformance Gate``, FND-3404), which every repo requires.

Verified on uv
0.12.23: ``uv lock --check`` exits 1 on a lock carrying the refusal's
``[options]`` table and 0 on the valid lock (red-green in
tests/test_check_uv_lock.py, which runs the real ``uv``).

When it runs
------------
Only when the lock or what it resolves from could have changed: a repo with no
``uv.lock`` passes, and a PR or queue entry whose ``uv.lock`` and every
``pyproject.toml`` are byte-identical to its base's passes without running
``uv``. That keeps a repo whose base already carries a stale lock from going red
on every unrelated PR; a refused lock PR always changes ``uv.lock``, and a PR
that edits dependencies in ``pyproject.toml`` without relocking is checked too.
Anything the comparison cannot establish (no base SHA, a failed or stalled
fetch) runs the check: the only direction an error may push is towards it.

Environment:
    BASE_SHA   the PR's / queue entry's base commit; empty outside those events.
"""

from __future__ import annotations

import os
import subprocess
import sys
from collections.abc import Callable, Sequence
from pathlib import Path

LOCK = "uv.lock"
#: What the lock is resolved from: the root and any workspace member manifests.
LOCK_INPUTS = (LOCK, ":(glob)**/pyproject.toml")
#: A stalled fetch must not hold the required gate open until the runner limit.
FETCH_TIMEOUT_S = 120

Runner = Callable[[Sequence[str]], int]


def _run(cmd: Sequence[str]) -> int:
    return subprocess.run(list(cmd), check=False).returncode


def _quiet(cmd: Sequence[str]) -> int:
    try:
        return subprocess.run(
            list(cmd),
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=FETCH_TIMEOUT_S,
        ).returncode
    except subprocess.TimeoutExpired:
        print(f"::warning::{' '.join(cmd[:2])} timed out after {FETCH_TIMEOUT_S}s")
        return 124


def _is_shallow() -> bool | None:
    """Whether this checkout is shallow; None when git cannot say."""
    try:
        probe = subprocess.run(
            ["git", "rev-parse", "--is-shallow-repository"],
            check=False,
            capture_output=True,
            text=True,
            timeout=FETCH_TIMEOUT_S,
        )
    except subprocess.TimeoutExpired:
        return None
    if probe.returncode != 0:
        return None
    return {"true": True, "false": False}.get(probe.stdout.strip())


def lock_changed(
    base_sha: str,
    quiet: Runner = _quiet,
    is_shallow: Callable[[], bool | None] = _is_shallow,
) -> bool:
    """True unless git proves ``uv.lock`` and its manifests match the base's.

    The base is fetched only when it is missing, and one commit deep only in a
    checkout that is already shallow (CI): ``fetch --depth=1 <sha>`` in a full
    clone records ``<sha>`` in ``.git/shallow`` as a history cut-off, which
    every worktree of that clone shares (FND-4987). When git cannot say which
    the checkout is, neither fetch is safe, so nothing is fetched and the lock
    is checked.
    """
    if not base_sha:
        return True
    if quiet(["git", "cat-file", "-e", f"{base_sha}^{{commit}}"]) != 0:
        shallow = is_shallow()
        if shallow is None:
            return True
        depth = ["--depth=1"] if shallow else []
        if quiet(["git", "fetch", "--no-tags", *depth, "origin", base_sha]) != 0:
            return True
    # exit 0: no difference; 1: differs; anything else: unknown -> check.
    return quiet(["git", "diff", "--quiet", base_sha, "HEAD", "--", *LOCK_INPUTS]) != 0


def main(
    root: Path = Path("."),
    env: dict[str, str] | None = None,
    run: Runner = _run,
    quiet: Runner = _quiet,
) -> int:
    env = dict(os.environ) if env is None else env
    if not (root / LOCK).is_file():
        print(f"No {LOCK}: nothing to check.", flush=True)
        return 0
    if not lock_changed(env.get("BASE_SHA", "").strip(), quiet):
        print(
            f"{LOCK} and pyproject.toml are unchanged from the base: not re-checked.",
            flush=True,
        )
        return 0
    code = run(["uv", "lock", "--check"])
    if code != 0:
        print(
            f"::error file={LOCK}::{LOCK} is not the lock pyproject.toml resolves "
            "to (`uv lock --check` failed). If uv reported `No solution found`, "
            "the dependency ranges in pyproject.toml cannot be satisfied — "
            "the resolver output above names the conflict. Otherwise, if "
            "Renovate opened this PR, its bounded lock step refused the bump on "
            "purpose (see the `[options]` table's `# refusal:` comment); do not "
            "merge it as-is.",
            flush=True,
        )
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
