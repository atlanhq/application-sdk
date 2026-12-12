#!/usr/bin/env python3
"""Nightly mutation smoke: prove the unit suite fails when a seam breaks (FND-5484).

Why this exists
---------------
Coverage is the only test-strength number CI reports, and it cannot see an
argument that is computed and then not passed, or a test that asserts only a
mock's own return value. An audit applied 41 one-line mutations to
runtime-critical seams, every one on a line the unit suite executes, and 16
survived: the Temporal client's api_key, TLS and namespace in ``main.py``, the
IAM token arguments, the activity heartbeat timeout, four redaction branches
in the activity wrapper, the start memo and a workflow retry policy. Tests now
kill them; this keeps it that way. A refactor that drops one of those
arguments again turns this job red the next night.

What it does
------------
``mutation_smoke_seams.json`` lists ``(file, old, new, tests, killed_by)``
entries. For each one the script replaces the exact text ``old`` with ``new``
in the source file, runs pytest over that entry's test paths, and restores the
file. A mutation is *killed* when pytest exits 1 (a test failed). Anything else
fails the run:

* ``survived``: pytest exited 0, so no test noticed the change.
* ``error``: any other exit (collection error, no tests, timeout). The entry
  proves nothing until that is fixed.
* ``stale``: ``old`` no longer appears the expected number of times, a test
  path is gone, a ``killed_by`` test is gone or no longer under the entry's
  test paths, or the entry is malformed. The seam moved; update the entry.
  Stale entries are checked before anything runs, so a refactor that renames
  a line fails loudly instead of the entry silently testing nothing.

``tests`` entries are files, directories or globs (``tests/unit/test_main*.py``)
relative to the root; a glob that matches nothing is stale. ``killed_by`` names
the pytest node IDs (``path::Class::test``) known to kill the mutation. The
check that each one still exists and still lies under the entry's test paths
is static, needs no mutation run, and runs on every PR in
``test_checked_in_seams_match_the_tree``: a split test module that moves the
killing assertion into a file the entry does not run fails there, on the PR,
instead of surviving the next nightly (FND-5720).

Before the first mutation, the union of every entry's test paths runs once
unmutated. A red baseline would make every mutation look killed, so it aborts
the run.

Every listed mutation is must-kill. The entries the audit saw killed are kept
as controls: they hold the seams that are well guarded today to that standard.

Files are mutated in place and restored byte-for-byte, with their mtime, in a
``finally``. Only paths under ``--root`` are accepted, so a seams file cannot
point the in-place write anywhere else. One run per checkout at a time: an
exclusive lock (released by the OS when the process dies) refuses a second,
overlapping run. The restore writes the snapshot back only while the file
still holds this run's mutation, and the mutation is written only while
the file still holds the snapshot; if something else changed it in either
window, the file is left as found and the run errors, rather than discarding
that change. Each check and its write share one open file descriptor, so the
window left is the few microseconds between that read and that write. SIGTERM (a cancelled job, a ``kill``) is turned into ``SystemExit``
so that ``finally`` still runs; only SIGKILL can leave a file mutated, and
``git diff`` then shows the one line. Runs set ``PYTHONDONTWRITEBYTECODE`` so no bytecode of a mutated
file is cached; the restored file's mtime then matches the bytecode Python
already had for it.

Usage::

    uv run poe mutation-smoke                       # every entry
    uv run poe mutation-smoke --only main-api-key   # one or more entries
    python .github/scripts/mutation_smoke.py --list

Exit status: 0 when every mutation is killed, 1 when any survives or errors,
2 when an entry is stale, the baseline is red, or another run holds the lock.
"""

from __future__ import annotations

import argparse
import ast
import contextlib
import errno
import fcntl
import hashlib
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import cast

import _gha

REPO_ROOT = Path(__file__).resolve().parents[2]
SEAMS_FILE = Path(__file__).with_name("mutation_smoke_seams.json")

KILLED = "killed"
SURVIVED = "survived"
ERROR = "error"

#: pytest's exit status when at least one test failed. 0 is all passed; 2-5
#: are interrupted, internal error, usage error and no tests collected.
PYTEST_TESTS_FAILED = 1

#: Refused in ``pytest_args``. Under xdist, stopping at the first failure ends
#: the run as *interrupted* (status 2), so every killed mutation would read as
#: an error.
_STOP_EARLY_FLAGS = ("-x", "--exitfirst", "--maxfail", "--sw", "--stepwise")


class StaleSeamsError(Exception):
    """The seams file no longer matches the tree; each line is one problem."""

    def __init__(self, problems: Sequence[str]) -> None:
        super().__init__("\n".join(problems))
        self.problems = list(problems)


@dataclass(frozen=True)
class Mutation:
    """One exact-text replacement and the tests that must notice it."""

    id: str
    file: str
    old: str
    new: str
    tests: tuple[str, ...]
    killed_by: tuple[str, ...]
    occurrences: int
    why: str


@dataclass(frozen=True)
class Seams:
    """The parsed seams file."""

    pytest_args: tuple[str, ...]
    timeout_seconds: int
    mutations: tuple[Mutation, ...]


@dataclass(frozen=True)
class Outcome:
    """The verdict on one mutation."""

    id: str
    result: str
    detail: str
    seconds: float


#: Signature of the one subprocess seam: (argv, cwd, timeout) -> exit status,
#: or None when the run timed out.
Runner = Callable[[Sequence[str], Path, int], "int | None"]


def run_pytest(argv: Sequence[str], cwd: Path, timeout: int) -> int | None:
    """Run *argv* in *cwd*; return its exit status, or None on timeout."""
    env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
    try:
        completed = subprocess.run(
            list(argv),
            cwd=cwd,
            env=env,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return None
    return completed.returncode


def _require_str(entry: dict[str, object], key: str, where: str) -> str:
    value = entry.get(key)
    if not isinstance(value, str) or not value:
        raise StaleSeamsError([f"{where}: '{key}' must be a non-empty string"])
    return value


def _str_list(value: object) -> list[str] | None:
    """*value* as a list of non-empty strings, or None when it is not one."""
    if not isinstance(value, list):
        return None
    items = cast("list[object]", value)
    strings = [item for item in items if isinstance(item, str) and item]
    return strings if len(strings) == len(items) else None


def _parse_mutation(raw: object, index: int) -> Mutation:
    where = f"mutations[{index}]"
    if not isinstance(raw, dict):
        raise StaleSeamsError([f"{where}: must be an object"])
    entry = cast("dict[str, object]", raw)
    ident = _require_str(entry, "id", where)
    where = f"{where} ({ident})"
    new = entry.get("new")
    if not isinstance(new, str):
        raise StaleSeamsError([f"{where}: 'new' must be a string"])
    tests = _str_list(entry.get("tests"))
    if not tests:
        raise StaleSeamsError([f"{where}: 'tests' must be a non-empty list of paths"])
    killed_by = _str_list(entry.get("killed_by"))
    if not killed_by:
        raise StaleSeamsError(
            [f"{where}: 'killed_by' must be a non-empty list of pytest node IDs"]
        )
    occurrences = entry.get("occurrences", 1)
    if (
        not isinstance(occurrences, int)
        or isinstance(occurrences, bool)
        or occurrences < 1
    ):
        raise StaleSeamsError([f"{where}: 'occurrences' must be a positive integer"])
    return Mutation(
        id=ident,
        file=_require_str(entry, "file", where),
        old=_require_str(entry, "old", where),
        new=new,
        tests=tuple(tests),
        killed_by=tuple(killed_by),
        occurrences=occurrences,
        why=_require_str(entry, "why", where),
    )


def load_seams(path: Path) -> Seams:
    """Parse the seams file; raise StaleSeamsError on a malformed one."""
    data: object = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise StaleSeamsError([f"{path.name}: top level must be an object"])
    top = cast("dict[str, object]", data)
    pytest_args = _str_list(top.get("pytest_args"))
    if pytest_args is None:
        raise StaleSeamsError([f"{path.name}: 'pytest_args' must be a list of strings"])
    early = [a for a in pytest_args if a.split("=", 1)[0] in _STOP_EARLY_FLAGS]
    if early:
        raise StaleSeamsError(
            [f"{path.name}: 'pytest_args' must not stop early ({', '.join(early)})"]
        )
    timeout = top.get("timeout_seconds")
    if not isinstance(timeout, int) or isinstance(timeout, bool) or timeout < 1:
        raise StaleSeamsError(
            [f"{path.name}: 'timeout_seconds' must be a positive integer"]
        )
    raw_mutations = top.get("mutations")
    if not isinstance(raw_mutations, list) or not raw_mutations:
        raise StaleSeamsError([f"{path.name}: 'mutations' must be a non-empty list"])
    items = cast("list[object]", raw_mutations)
    mutations = tuple(_parse_mutation(raw, i) for i, raw in enumerate(items))
    return Seams(tuple(pytest_args), timeout, mutations)


def resolve_under(root: Path, relative: str) -> Path | None:
    """*relative* resolved against *root*, or None when it escapes *root*.

    An absolute path, a ``..`` component or a symlink that lands outside the
    checkout is refused, so a seams file can only make the script write under
    *root*.
    """
    base = root.resolve()
    target = (base / relative).resolve()
    return target if target.is_relative_to(base) else None


_GLOB_CHARS = frozenset("*?[")


def is_glob(pattern: str) -> bool:
    """Whether a ``tests`` entry is a glob rather than a literal path."""
    return any(c in _GLOB_CHARS for c in pattern)


def expand_tests(tests: Sequence[str], root: Path) -> list[str]:
    """*tests* with each glob replaced by its sorted matches under *root*.

    A literal path is kept as written; a match outside *root* is dropped, so
    a glob cannot widen what the script reads or runs beyond the checkout.
    """
    base = root.resolve()
    paths: list[str] = []
    for t in tests:
        if not is_glob(t):
            paths.append(t)
            continue
        for match in sorted(base.glob(t)):
            if resolve_under(base, str(match.relative_to(base))) is not None:
                paths.append(match.relative_to(base).as_posix())
    return list(dict.fromkeys(paths))


def _defines(source: str, names: Sequence[str]) -> bool:
    """Whether *source* defines test function *names[-1]* inside classes *names[:-1]*."""
    body: list[ast.stmt] = ast.parse(source).body
    for i, name in enumerate(names):
        last = i == len(names) - 1
        kinds: tuple[type[ast.stmt], ...] = (
            (ast.FunctionDef, ast.AsyncFunctionDef) if last else (ast.ClassDef,)
        )
        found = next((n for n in body if isinstance(n, kinds) and n.name == name), None)
        if found is None:
            return False
        body = found.body
    return True


def _not_collected(file_part: str, names: Sequence[str]) -> str | None:
    """Why pytest's default collection would skip this node, or None if it would not.

    The repo sets no ``python_files``/``python_classes``/``python_functions``,
    so pytest collects ``test_*.py``/``*_test.py`` files, ``Test*`` classes and
    ``test*`` functions. A helper that holds the assertion is not a killer.
    """
    name = Path(file_part).name
    if not (name.startswith("test_") or name.endswith("_test.py")):
        return f"{file_part} is not a test_*.py or *_test.py file"
    if not name.endswith(".py"):
        return f"{file_part} is not a Python file"
    if any(not c.startswith("Test") for c in names[:-1]):
        return "its classes must be named Test*"
    if not names[-1].startswith("test"):
        return f"{names[-1]} is not a test* function"
    return None


def _covered(path: Path, roots: Sequence[Path]) -> bool:
    return any(path == r or path.is_relative_to(r) for r in roots)


def check_killers(m: Mutation, root: Path) -> list[str]:
    """Every ``killed_by`` node of *m* that is gone or outside its test paths."""
    problems: list[str] = []
    resolved = [resolve_under(root, t) for t in expand_tests(m.tests, root)]
    roots = [r for r in resolved if r is not None]
    for node in m.killed_by:
        file_part, _, rest = node.partition("::")
        names = rest.split("::") if rest else []
        path = resolve_under(root, file_part)
        if "[" in node:
            # A parameter case cannot be checked without collecting, and its
            # ID may itself hold "::"; record the base test node instead.
            problems.append(
                f"{m.id}: killing test {node} names a parameter case; "
                "record the base test node, without [...]"
            )
        elif path is None:
            problems.append(f"{m.id}: killing test {node} is outside {root}")
        elif not names or not all(names):
            problems.append(
                f"{m.id}: killing test {node} must name a test (path::test)"
            )
        elif (why := _not_collected(file_part, names)) is not None:
            problems.append(
                f"{m.id}: killing test {node} is not collected by pytest: {why}"
            )
        elif not path.is_file():
            problems.append(f"{m.id}: killing test file {file_part} does not exist")
        elif not _defines(path.read_text(encoding="utf-8"), names):
            problems.append(
                f"{m.id}: killing test {node} is not defined in {file_part}; "
                "it was renamed or moved, update 'killed_by'"
            )
        elif not _covered(path, roots):
            problems.append(
                f"{m.id}: killing test {node} is not under the entry's test "
                f"paths {list(m.tests)}, so the nightly would not run it; "
                "add its file (or a glob over it) to 'tests'"
            )
    return problems


def check_seams(seams: Seams, root: Path) -> list[str]:
    """Every way the seams no longer match the tree under *root*; empty if none."""
    problems: list[str] = []
    seen: set[str] = set()
    for m in seams.mutations:
        if m.id in seen:
            problems.append(f"{m.id}: duplicate id")
        seen.add(m.id)
        if m.old == m.new:
            problems.append(f"{m.id}: 'new' equals 'old', so nothing is mutated")
        source = resolve_under(root, m.file)
        if source is None:
            problems.append(f"{m.id}: {m.file} is outside {root}")
        elif not source.is_file():
            problems.append(f"{m.id}: {m.file} does not exist")
        else:
            count = source.read_text(encoding="utf-8").count(m.old)
            if count != m.occurrences:
                problems.append(
                    f"{m.id}: expected {m.occurrences} occurrence(s) of 'old' in "
                    f"{m.file}, found {count}; the seam moved, update the entry"
                )
        for t in m.tests:
            if is_glob(t):
                if not expand_tests([t], root):
                    problems.append(f"{m.id}: test glob {t} matches nothing")
                continue
            test_path = resolve_under(root, t)
            if test_path is None:
                problems.append(f"{m.id}: test path {t} is outside {root}")
            elif not test_path.exists():
                problems.append(f"{m.id}: test path {t} does not exist")
        problems += check_killers(m, root)
    return problems


def pytest_argv(seams: Seams, tests: Sequence[str]) -> list[str]:
    """The pytest command for *tests*, with the seams file's arguments."""
    return [sys.executable, "-m", "pytest", *seams.pytest_args, *tests]


def apply_and_run(
    mutation: Mutation, seams: Seams, root: Path, runner: Runner
) -> Outcome:
    """Apply *mutation*, run its tests, restore the file, and classify."""
    source = resolve_under(root, mutation.file)
    if source is None:
        raise StaleSeamsError([f"{mutation.id}: {mutation.file} is outside {root}"])
    original = source.read_bytes()
    stat = source.stat()
    mutated = (
        original.decode("utf-8").replace(mutation.old, mutation.new).encode("utf-8")
    )
    started = time.monotonic()
    if not _replace_if_unchanged(source, original, mutated):
        return Outcome(
            mutation.id,
            ERROR,
            f"{mutation.file} changed before the mutation was written; "
            "left as found, not mutated",
            time.monotonic() - started,
        )
    restored = False
    try:
        status = runner(
            pytest_argv(seams, expand_tests(mutation.tests, root)),
            root,
            seams.timeout_seconds,
        )
    finally:
        restored = _restore(source, mutated, original, stat)
    seconds = time.monotonic() - started
    if not restored:
        return Outcome(
            mutation.id,
            ERROR,
            f"{mutation.file} changed during the run and was left as found; "
            "check it with git diff",
            seconds,
        )
    if status == PYTEST_TESTS_FAILED:
        return Outcome(mutation.id, KILLED, "a test failed", seconds)
    if status == 0:
        return Outcome(mutation.id, SURVIVED, "every test passed", seconds)
    detail = (
        f"timed out after {seams.timeout_seconds}s"
        if status is None
        else f"pytest exited {status}, not 1"
    )
    return Outcome(mutation.id, ERROR, detail, seconds)


def _restore(
    source: Path, mutated: bytes, original: bytes, stat: os.stat_result
) -> bool:
    """Write *original* back if *source* still holds *mutated*; report whether.

    Anything else in the file now is a change made during the run (an editor
    save, another tool): overwriting it with the snapshot would discard it.
    """
    if not _replace_if_unchanged(source, mutated, original):
        print(
            f"::error::{source} changed during the mutation run; not restoring it",
            file=sys.stderr,
        )
        return False
    os.utime(source, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    return True


def _replace_if_unchanged(source: Path, expected: bytes, replacement: bytes) -> bool:
    """Overwrite *source* with *replacement* only if it holds *expected*.

    The read and the write go through one file descriptor, so a save that
    lands before the read is seen and kept, and the window for one to slip in
    unseen is the gap between two syscalls rather than a whole pytest run. An
    editor that saves by renaming a new file over the path replaces the inode
    this descriptor points at, so such a save is never overwritten at all.
    """
    with open(source, "r+b") as handle:
        if handle.read() != expected:
            return False
        handle.seek(0)
        handle.write(replacement)
        handle.truncate()
    return True


class RunLockedError(Exception):
    """Another mutation run holds the lock for this checkout."""


def lock_path(root: Path) -> Path:
    """The lock file for *root*: in the temp dir, so the checkout stays clean."""
    digest = hashlib.sha256(str(root.resolve()).encode("utf-8")).hexdigest()[:16]
    return Path(tempfile.gettempdir()) / f"mutation_smoke-{digest}.lock"


@contextlib.contextmanager
def run_lock(root: Path) -> Iterator[None]:
    """Hold an exclusive, non-blocking lock on *root* for one run.

    ``flock`` is released by the kernel when the process exits, however it
    exits, so a killed run never leaves a stale lock behind.
    """
    path = lock_path(root)
    # No truncation, and no following a symlink: in a shared temp dir a
    # pre-planted link must not let this open clobber the file it points at.
    try:
        fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise RunLockedError(
                f"{path} is a symlink; refusing to use it as the lock"
            ) from exc
        raise
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise RunLockedError(
                f"another mutation run is using {root}; wait for it to finish"
            ) from exc
        try:
            yield
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


def union_tests(mutations: Sequence[Mutation], root: Path) -> list[str]:
    """Every test path the *mutations* name, globs expanded, once each, in order."""
    return expand_tests([t for m in mutations for t in m.tests], root)


def render_summary(outcomes: Sequence[Outcome]) -> str:
    """The step summary: one row per mutation, failures first."""
    order = {SURVIVED: 0, ERROR: 1, KILLED: 2}
    rows = sorted(outcomes, key=lambda o: order[o.result])
    killed = sum(o.result == KILLED for o in outcomes)
    lines = [
        "## Mutation smoke",
        "",
        f"{killed} of {len(outcomes)} mutations killed.",
        "",
        "| Mutation | Result | Detail | Seconds |",
        "|---|---|---|---|",
    ]
    lines += [f"| `{o.id}` | {o.result} | {o.detail} | {o.seconds:.0f} |" for o in rows]
    return "\n".join(lines) + "\n"


def select(mutations: Sequence[Mutation], only: Sequence[str]) -> list[Mutation]:
    """The mutations named in *only*, or all of them when it is empty."""
    if not only:
        return list(mutations)
    known = {m.id for m in mutations}
    unknown = [ident for ident in only if ident not in known]
    if unknown:
        raise StaleSeamsError([f"unknown mutation id: {ident}" for ident in unknown])
    wanted = set(only)
    return [m for m in mutations if m.id in wanted]


def run(
    seams_path: Path,
    root: Path,
    only: Sequence[str],
    *,
    runner: Runner = run_pytest,
) -> int:
    """Check, baseline and mutate under the run lock; return the exit status."""
    try:
        with run_lock(root):
            return _run_locked(seams_path, root, only, runner)
    except RunLockedError as exc:
        print(str(exc), file=sys.stderr)
        return 2


def _run_locked(
    seams_path: Path, root: Path, only: Sequence[str], runner: Runner
) -> int:
    try:
        seams = load_seams(seams_path)
        problems = check_seams(seams, root)
        if problems:
            raise StaleSeamsError(problems)
        chosen = select(seams.mutations, only)
    except StaleSeamsError as exc:
        print("Stale mutation seams:", file=sys.stderr)
        for problem in exc.problems:
            print(f"  {problem}", file=sys.stderr)
        return 2

    baseline_tests = union_tests(chosen, root)
    print(f"Baseline: running {len(baseline_tests)} test path(s) unmutated")
    baseline = runner(pytest_argv(seams, baseline_tests), root, seams.timeout_seconds)
    if baseline != 0:
        print(
            f"Baseline is red (pytest status {baseline}); a mutation verdict "
            "would mean nothing. Fix the suite first.",
            file=sys.stderr,
        )
        return 2

    outcomes: list[Outcome] = []
    for mutation in chosen:
        print(f"Mutation {mutation.id}: {mutation.file}", flush=True)
        outcome = apply_and_run(mutation, seams, root, runner)
        print(f"  {outcome.result}: {outcome.detail}", flush=True)
        outcomes.append(outcome)

    _gha.append_summary(render_summary(outcomes))
    failed = [o for o in outcomes if o.result != KILLED]
    for o in failed:
        print(f"::error::mutation {o.id} {o.result}: {o.detail}", file=sys.stderr)
    return 1 if failed else 0


def _exit_on_sigterm(signum: int, frame: object) -> None:
    """Raise SystemExit so the restoring ``finally`` runs on SIGTERM too."""
    raise SystemExit(128 + signum)


def install_sigterm_handler() -> None:
    """Make SIGTERM unwind the stack instead of ending the process at once."""
    signal.signal(signal.SIGTERM, _exit_on_sigterm)


def main(argv: Sequence[str] | None = None) -> int:
    install_sigterm_handler()
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n", 1)[0])
    parser.add_argument("--seams", type=Path, default=SEAMS_FILE)
    parser.add_argument("--root", type=Path, default=REPO_ROOT)
    parser.add_argument(
        "--only",
        action="append",
        default=[],
        metavar="ID",
        help="run only this mutation id (repeatable)",
    )
    parser.add_argument(
        "--list", action="store_true", help="print the mutation ids and exit"
    )
    args = parser.parse_args(argv)
    if args.list:
        for m in load_seams(args.seams).mutations:
            print(f"{m.id}\t{m.file}")
        return 0
    return run(args.seams, args.root, args.only)


if __name__ == "__main__":
    sys.exit(main())
