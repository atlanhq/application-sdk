"""What the shrink-only baseline gates share: reading the base revision, running ruff.

``check_pyright_baseline``, ``check_ann401_baseline`` and
``check_complexity_baseline`` are required checks on ``main``. Each compares a
PR's committed baseline with the base revision's, and the part that reaches the
base (fetch it without re-shallowing a full clone, prove the commit exists,
tell "no baseline there" from "could not read it") lives here once, so a fix to
it reaches every gate (FND-5643). Each script keeps only its own parse and
compare rules, including how it carries an entry across a rename.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import TypeVar, cast

REPO_ROOT = Path(__file__).resolve().parents[2]
#: A stalled fetch of the base must not hold the job until its timeout.
GIT_TIMEOUT_S = 120
#: ruff over the package takes a few seconds; a hang must not hold the runner.
RUFF_TIMEOUT_S = 300

Runner = Callable[[Sequence[str]], "subprocess.CompletedProcess[str]"]
_T = TypeVar("_T")


class BaseRevisionError(RuntimeError):
    """The base revision's baseline could not be read."""


class RuffRunError(RuntimeError):
    """ruff could not be run, or its output could not be read."""


def _git(cmd: Sequence[str]) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            ["git", *cmd],
            capture_output=True,
            text=True,
            cwd=REPO_ROOT,
            timeout=GIT_TIMEOUT_S,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(["git", *cmd], 124, "", "timed out")


def _fetch_depth(git: Runner) -> list[str]:
    """``--depth=1`` in a shallow checkout (CI), nothing in a full clone.

    ``fetch --depth=1 <sha>`` in a full clone records ``<sha>`` in
    ``.git/shallow`` as a history cut-off, which every worktree of the clone
    shares (FND-4987). Only a clone that is already shallow may be kept so.

    Fails closed: when git cannot say, neither fetch is safe (one may
    re-shallow a full clone, the other may pull a shallow CI checkout's whole
    history), so this raises instead of guessing.
    """
    probe = git(["rev-parse", "--is-shallow-repository"])
    state = probe.stdout.strip() if probe.returncode == 0 else ""
    if state == "true":
        return ["--depth=1"]
    if state == "false":
        return []
    raise BaseRevisionError(
        f"could not tell whether this checkout is shallow: {probe.stderr.strip()}"
    )


def read_base_baseline(
    base_sha: str, rel: str, parse: Callable[[str], _T], git: Runner = _git
) -> _T | None:
    """The base revision's baseline at ``rel``, or None if the base has none.

    Fails closed: only a base commit that is present and provably lacks the file
    returns None. A missing SHA, a failed fetch, an unreadable tree or a file
    ``parse`` rejects (with ``ValueError``) raises ``BaseRevisionError``.
    """
    if not base_sha:
        raise BaseRevisionError("--base-sha was given but is empty")
    if git(["cat-file", "-e", f"{base_sha}^{{commit}}"]).returncode != 0:
        fetch = git(["fetch", "--no-tags", *_fetch_depth(git), "origin", base_sha])
        if fetch.returncode != 0:
            raise BaseRevisionError(
                f"could not fetch base {base_sha}: {fetch.stderr.strip()}"
            )
    if git(["cat-file", "-e", f"{base_sha}^{{commit}}"]).returncode != 0:
        raise BaseRevisionError(f"base {base_sha} is not a commit in this checkout")
    # ``cat-file -e <sha>:<path>`` cannot tell "no such path" from "tree
    # unreadable": both exit non-zero. ``ls-tree`` can: it exits 0 with no
    # output only when the base's (readable) tree has no entry at the path.
    listing = git(["ls-tree", "--full-tree", base_sha, "--", rel])
    if listing.returncode != 0:
        raise BaseRevisionError(
            f"could not list {rel} at {base_sha}: {listing.stderr.strip()}"
        )
    if not listing.stdout.strip():
        return None
    show = git(["show", f"{base_sha}:{rel}"])
    if show.returncode != 0:
        raise BaseRevisionError(f"could not read {rel} at {base_sha}")
    try:
        return parse(show.stdout)
    except ValueError as exc:
        raise BaseRevisionError(
            f"{rel} at {base_sha} is not a baseline: {exc}"
        ) from exc


def renamed_paths(base_sha: str, git: Runner, root: str) -> dict[str, str]:
    """``{base path: head path}`` for files under ``root`` renamed since base."""
    diff = git(["diff", "--name-status", "-M", base_sha, "HEAD", "--", root])
    if diff.returncode != 0:
        raise BaseRevisionError(f"could not diff against base {base_sha}")
    renames: dict[str, str] = {}
    for line in diff.stdout.splitlines():
        parts = line.split("\t")
        if len(parts) == 3 and parts[0].startswith("R"):
            renames[parts[1]] = parts[2]
    return renames


@contextmanager
def base_worktree(base_sha: str, git: Runner, prefix: str) -> Iterator[Path]:
    """The base revision checked out in a temporary ``git worktree``.

    For a base with no baseline: the gate measures the base's own tree instead.
    """
    with tempfile.TemporaryDirectory(prefix=prefix) as tmp:
        tree = Path(tmp) / "base"
        add = git(["worktree", "add", "--detach", str(tree), base_sha])
        if add.returncode != 0:
            raise BaseRevisionError(
                f"could not check out base {base_sha}: {add.stderr.strip()}"
            )
        try:
            yield tree
        finally:
            git(["worktree", "remove", "--force", str(tree)])


def _ruff_cmd() -> list[str]:
    exe = shutil.which("ruff")
    return [exe] if exe else [sys.executable, "-m", "ruff"]


def run_ruff(tree: Path, args: Sequence[str]) -> str:
    """ruff's JSON report for ``ruff check <args>`` run in ``tree``.

    Always ``--isolated`` and ``--ignore-noqa``: no config file and no ``# noqa``
    can suppress, exclude or re-scope a finding. ``--exit-zero`` makes any
    non-zero exit a failure to run, not a finding.
    """
    try:
        proc = subprocess.run(
            [
                *_ruff_cmd(),
                "check",
                "--no-cache",
                "--exit-zero",
                "--isolated",
                "--ignore-noqa",
                "--output-format=json",
                *args,
            ],
            cwd=tree,
            capture_output=True,
            text=True,
            timeout=RUFF_TIMEOUT_S,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise RuffRunError(f"could not run ruff: {exc}") from exc
    if proc.returncode != 0:
        raise RuffRunError(f"ruff exited {proc.returncode}: {proc.stderr.strip()}")
    return proc.stdout


def ruff_findings(stdout: str) -> list[dict[str, object]]:
    """The entries of ruff's ``--output-format=json`` report."""
    try:
        items = json.loads(stdout)
    except json.JSONDecodeError as exc:
        raise RuffRunError(f"ruff did not print JSON: {exc}") from exc
    if not isinstance(items, list):
        raise RuffRunError("ruff's JSON report is not a list")
    findings: list[dict[str, object]] = []
    for raw in cast("list[object]", items):
        if not isinstance(raw, dict):
            raise RuffRunError("ruff's JSON report has a non-object entry")
        findings.append(cast("dict[str, object]", raw))
    return findings
