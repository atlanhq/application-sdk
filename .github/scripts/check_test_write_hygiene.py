#!/usr/bin/env python3
"""Fail the unit-test leg if pytest wrote into the checkout or left the temp dir dirty.

Unit tests must write under ``tmp_path``. A default that resolves against the
working directory — ``./local/tmp/``, ``./components``'s object store root,
``./.hypothesis`` — puts every xdist worker on the same files at once, and the
repo's ``.gitignore`` covers all of them, so a plain ``git status --porcelain``
stays clean while it happens. This compares ``git status --porcelain
--ignored`` from before and after the run instead::

    python3 .github/scripts/check_test_write_hygiene.py snapshot "$SNAPSHOT"
    pytest ...
    python3 .github/scripts/check_test_write_hygiene.py check "$SNAPSHOT"

Every untracked and ignored *file* is listed (``--untracked-files=all``), not
the collapsed directory git shows by default: collapsed, a ``local/`` that
already existed at snapshot time reads ``!! local/`` before and after, and
anything a test adds beneath it goes unseen. That lists the virtualenv too —
tens of thousands of entries, under a second — which is the price of seeing a
file land in a directory that was already there. A tracked file a test
modified shows up as well.

Only what pytest itself is asked to produce is allowed: the coverage reports
and bytecode caches. Anything else fails the check, naming the paths
(FND-4237).

The checkout is half of it. A test, or an SDK default, can just as well write
to the system temp dir — a bare ``tempfile.mkstemp()``, or the ``.sha256``
sidecar the SDK writes beside a file a test then deletes on its own — and the
checkout check never sees it (FND-5664). So the step also runs pytest with
``TMPDIR`` pointed at a directory of its own, emptied by ``snapshot
--tmpdir``, and ``check --tmpdir`` fails on anything left in it but pytest's
basetemp root (``pytest-of-<user>``, where ``tmp_path`` lives and which pytest
prunes itself) and uv's run lock::

    python3 .github/scripts/check_test_write_hygiene.py snapshot "$SNAPSHOT" --tmpdir "$TMP"
    TMPDIR="$TMP" pytest ...
    python3 .github/scripts/check_test_write_hygiene.py check "$SNAPSHOT" --tmpdir "$TMP"

Python reads ``TMPDIR`` before ``TEMP`` and ``TMP`` on every OS, so the same
variable redirects ``tempfile`` on the Windows legs too.
"""

from __future__ import annotations

import argparse
import getpass
import re
import shutil
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

#: Files the test step writes on purpose, matched against the path git prints.
ALLOWED_PATHS = frozenset({"coverage.xml", ".coverage"})
#: Directories it writes on purpose; anything beneath them is allowed.
ALLOWED_DIRS = ("htmlcov/", ".pytest_cache/")

#: The lock ``uv run`` takes in ``TMPDIR`` before it starts pytest — the
#: runner's, not a test's. uv names it by a 16-hex-digit hash; anything else
#: spelled ``uv-*.lock`` is not uv's and fails the check.
UV_LOCK = re.compile(r"uv-[0-9a-f]{16}\.lock")

#: How many leaked paths to print before summarising the rest.
REPORT_LIMIT = 50

Runner = Callable[[], str]


def _git_status() -> str:
    """``git status`` with ignored entries, NUL-separated so no path is quoted.

    ``check=True``: a git failure must fail the step, not read as "no changes".
    """
    return subprocess.run(
        [
            "git",
            "status",
            "--porcelain=v1",
            "-z",
            "--ignored",
            "--untracked-files=all",
        ],
        check=True,
        capture_output=True,
        text=True,
    ).stdout


def parse_entries(status: str) -> set[str]:
    """Each ``XY path`` entry of a ``-z`` status, as one string.

    The status code is kept with the path, so a tracked file going from clean
    to modified, or an untracked one becoming ignored, counts as new.
    """
    return {entry for entry in status.split("\0") if entry}


def _path(entry: str) -> str:
    return entry[3:]


def is_allowed(entry: str) -> bool:
    path = _path(entry)
    if path in ALLOWED_PATHS or path.startswith(".coverage."):
        return True
    if path.startswith(ALLOWED_DIRS):
        return True
    return "__pycache__" in path.split("/")[:-1]


def new_entries(before: set[str], after: set[str]) -> list[str]:
    """Entries present after the run, absent before, and not allowed."""
    return sorted(entry for entry in after - before if not is_allowed(entry))


def prepare_tmpdir(tmpdir: Path) -> None:
    """Empty *tmpdir*, creating it if needed: what is in it after is the run's."""
    if tmpdir.exists():
        shutil.rmtree(tmpdir)
    tmpdir.mkdir(parents=True)


def pytest_root_name(user: str | None = None) -> str:
    """The basetemp root pytest makes in ``TMPDIR``: ``pytest-of-<user>``.

    Spelled the way ``_pytest.tmpdir`` spells it, for the user running this
    check — the same one that ran pytest. Only that one name is pytest's: a
    ``pytest-of-<anything else>`` is a test's leak and fails the check.
    """
    if user is None:
        try:
            user = getpass.getuser()
        except (ImportError, OSError, KeyError):
            user = None
    return f"pytest-of-{user or 'unknown'}"


def tmpdir_leftovers(tmpdir: Path, user: str | None = None) -> list[str]:
    """Entries directly in *tmpdir* that pytest and uv did not put there.

    Top level only: a leaked directory is reported once, by name, rather than
    file by file.
    """
    pytest_root = pytest_root_name(user)
    return sorted(
        child.name
        for child in tmpdir.iterdir()
        if child.name != pytest_root and not UV_LOCK.fullmatch(child.name)
    )


def _report(leaked: list[str]) -> None:
    for entry in leaked[:REPORT_LIMIT]:
        print(f"  {entry}")
    if len(leaked) > REPORT_LIMIT:
        print(f"  ... and {len(leaked) - REPORT_LIMIT} more")


def snapshot(
    out: Path, status: Runner = _git_status, tmpdir: Path | None = None
) -> int:
    out.write_text(status(), encoding="utf-8")
    if tmpdir is not None:
        prepare_tmpdir(tmpdir)
    return 0


def check(
    snapshot_file: Path, status: Runner = _git_status, tmpdir: Path | None = None
) -> int:
    before = parse_entries(snapshot_file.read_text(encoding="utf-8"))
    leaked = new_entries(before, parse_entries(status()))
    # snapshot created the tmpdir, so a missing one raises here rather than
    # reading as clean: something removed it, and with it any leak.
    left = tmpdir_leftovers(tmpdir) if tmpdir is not None else []
    if not leaked and not left:
        print("No test writes outside tmp_path.")
        return 0
    if leaked:
        print(
            "::error::Unit tests wrote into the checkout. Root these writes under "
            "tmp_path (see local_writes_stay_out_of_the_repo in tests/unit/conftest.py):"
        )
        _report(leaked)
    if left:
        print(
            f"::error::Unit tests left files in the temp dir ({tmpdir}). Write "
            "under tmp_path instead of tempfile.mkstemp()/mkdtemp(), or clean up "
            "everything the SDK writes beside a temp file:"
        )
        _report(left)
    return 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("snapshot", "check"):
        command = sub.add_parser(name)
        command.add_argument("file", type=Path)
        command.add_argument(
            "--tmpdir",
            type=Path,
            default=None,
            help="the TMPDIR pytest runs with: emptied by snapshot, checked by check",
        )
    args = parser.parse_args(argv)
    if args.command == "snapshot":
        return snapshot(args.file, tmpdir=args.tmpdir)
    return check(args.file, tmpdir=args.tmpdir)


if __name__ == "__main__":
    sys.exit(main())
