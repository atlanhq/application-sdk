"""The unit leg's write check fails on a write into the checkout (FND-4237).

Red-green against a real git repository, because the property that matters is
how *git* reports a write under an ignored directory — that is exactly what a
plain ``git status --porcelain`` misses.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

import check_test_write_hygiene as hygiene
import pytest

needs_git = pytest.mark.skipif(shutil.which("git") is None, reason="git not on PATH")


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A committed repo ignoring what the SDK's ``.gitignore`` ignores."""
    root = tmp_path / "repo"
    root.mkdir()
    (root / ".gitignore").write_text(
        "local/\n.hypothesis/\n__pycache__/\n.venv/\ncoverage.xml\nhtmlcov/\n"
        ".coverage\n.coverage.*\n.pytest_cache/\n",
        encoding="utf-8",
    )
    (root / "tracked.py").write_text("x = 1\n", encoding="utf-8")
    (root / "pkg").mkdir()
    (root / "pkg" / "mod.py").write_text("", encoding="utf-8")
    (root / ".venv").mkdir()
    (root / ".venv" / "pyvenv.cfg").write_text("", encoding="utf-8")
    for args in (
        ["init", "-q"],
        ["add", "-A"],
        [
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@example.com",
            "commit",
            "-q",
            "-m",
            "init",
        ],
    ):
        subprocess.run(["git", *args], cwd=root, check=True)
    monkeypatch.chdir(root)
    return root


def _round_trip(repo: Path, write) -> int:
    snap = repo.parent / "snapshot.txt"
    assert hygiene.main(["snapshot", str(snap)]) == 0
    write(repo)
    return hygiene.main(["check", str(snap)])


@needs_git
def test_clean_run_passes(repo: Path) -> None:
    assert _round_trip(repo, lambda _: None) == 0


@needs_git
@pytest.mark.parametrize(
    "relative",
    [
        "local/tmp/artifacts/apps/default/x.json",
        ".hypothesis/examples/abc",
        "stray.txt",
    ],
)
def test_a_write_into_the_checkout_fails(
    repo: Path, relative: str, capsys: pytest.CaptureFixture[str]
) -> None:
    """Ignored or not, a new path fails — the ignored ones are the point."""

    def write(root: Path) -> None:
        target = root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("{}", encoding="utf-8")

    assert _round_trip(repo, write) == 1
    assert relative in capsys.readouterr().out


@needs_git
@pytest.mark.parametrize("root", ["local", ".hypothesis"])
def test_a_write_under_an_ignored_dir_that_already_existed_fails(
    repo: Path, root: str, capsys: pytest.CaptureFixture[str]
) -> None:
    """Collapsed, git would print ``!! local/`` both before and after."""
    (repo / root / "old").mkdir(parents=True)
    (repo / root / "old" / "seed.json").write_text("{}", encoding="utf-8")

    def write(root_dir: Path) -> None:
        (root_dir / root / "old" / "new.json").write_text("{}", encoding="utf-8")

    assert _round_trip(repo, write) == 1
    assert f"{root}/old/new.json" in capsys.readouterr().out


@needs_git
def test_a_modified_tracked_file_fails(repo: Path) -> None:
    def write(root: Path) -> None:
        (root / "tracked.py").write_text("x = 2\n", encoding="utf-8")

    assert _round_trip(repo, write) == 1


@needs_git
def test_pytest_outputs_and_bytecode_pass(
    repo: Path,
) -> None:
    def write(root: Path) -> None:
        for relative in (
            "coverage.xml",
            ".coverage",
            ".coverage.host.123",
            "htmlcov/index.html",
            ".pytest_cache/v/cache/nodeids",
            "pkg/__pycache__/mod.cpython-312.pyc",
            ".venv/lib/site-packages/pkg/__pycache__/mod.cpython-312.pyc",
        ):
            target = root / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text("", encoding="utf-8")

    assert _round_trip(repo, write) == 0


def test_git_failure_fails_the_check(tmp_path: Path) -> None:
    """A git error must not read as an empty status — that would pass."""
    snap = tmp_path / "snapshot.txt"
    snap.write_text("", encoding="utf-8")

    def broken() -> str:
        raise subprocess.CalledProcessError(128, ["git", "status"])

    with pytest.raises(subprocess.CalledProcessError):
        hygiene.check(snap, status=broken)


def test_a_long_leak_list_is_truncated(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    snap = tmp_path / "snapshot.txt"
    snap.write_text("", encoding="utf-8")
    leaked = "".join(f"!! local/f{i}.json\0" for i in range(hygiene.REPORT_LIMIT + 3))

    assert hygiene.check(snap, status=lambda: leaked) == 1
    out = capsys.readouterr().out
    assert out.count("!! local/") == hygiene.REPORT_LIMIT
    assert "... and 3 more" in out


def test_entries_keep_their_status_code() -> None:
    before = hygiene.parse_entries(" M a.py\0!! local/\0")
    after = hygiene.parse_entries(" M a.py\0!! local/\0?? b.txt\0")
    assert hygiene.new_entries(before, after) == ["?? b.txt"]


# ---------------------------------------------------------------------------
# The temp dir (FND-5664)
# ---------------------------------------------------------------------------


def _tmpdir_round_trip(tmp_path: Path, write: Callable[[Path], object]) -> int:
    """snapshot → *write* into the tmpdir → check, with a clean checkout."""
    snap = tmp_path / "snapshot.txt"
    tmpdir = tmp_path / "unit-test-tmpdir"
    assert hygiene.snapshot(snap, status=lambda: "", tmpdir=tmpdir) == 0
    write(tmpdir)
    return hygiene.check(snap, status=lambda: "", tmpdir=tmpdir)


def test_a_planted_mkstemp_leak_fails(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A bare ``tempfile.mkstemp()`` in a process run with the step's TMPDIR.

    In a subprocess, as pytest runs in the step, so this exercises the same
    ``TMPDIR`` lookup ``tempfile`` makes there rather than passing ``dir=``.
    """

    def write(tmpdir: Path) -> None:
        subprocess.run(
            [
                sys.executable,
                "-c",
                "import os, tempfile; fd, _ = tempfile.mkstemp(); os.close(fd)",
            ],
            env={**os.environ, "TMPDIR": str(tmpdir)},
            check=True,
        )

    assert _tmpdir_round_trip(tmp_path, write) == 1
    out = capsys.readouterr().out
    assert "left files in the temp dir" in out
    assert "  tmp" in out


@pytest.mark.parametrize(
    "relative", ["tmpabc.sha256", ".sdk-partial/x.part", "atlan-dapr-x1y2"]
)
def test_anything_outside_pytest_of_fails(
    tmp_path: Path, relative: str, capsys: pytest.CaptureFixture[str]
) -> None:
    """The three leaks a whole unit run left before FND-5664, by top-level name."""

    def write(tmpdir: Path) -> None:
        target = tmpdir / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("", encoding="utf-8")

    assert _tmpdir_round_trip(tmp_path, write) == 1
    assert f"  {relative.split('/')[0]}\n" in capsys.readouterr().out


def test_an_empty_leaked_dir_fails(tmp_path: Path) -> None:
    """Unlike git, the tmpdir check sees a directory with nothing in it."""
    assert _tmpdir_round_trip(tmp_path, lambda d: (d / ".sdk-partial").mkdir()) == 1


def test_pytest_basetemp_and_uv_lock_pass(tmp_path: Path) -> None:
    def write(tmpdir: Path) -> None:
        basetemp = tmpdir / hygiene.pytest_root_name() / "pytest-0" / "test_x0"
        basetemp.mkdir(parents=True)
        (basetemp / "file.sha256").write_text("", encoding="utf-8")
        (tmpdir / "uv-0123456789abcdef.lock").write_text("", encoding="utf-8")

    assert _tmpdir_round_trip(tmp_path, write) == 0


@pytest.mark.parametrize(
    "name", ["pytest-of-someone-else", "uv-test.lock", "uv-0123456789ABCDEF.lock"]
)
def test_lookalikes_of_pytest_and_uv_entries_fail(
    tmp_path: Path, name: str, capsys: pytest.CaptureFixture[str]
) -> None:
    """Only this user's pytest root and uv's hash-named lock are exempt.

    A glob would let a test hide a leak behind a pytest- or uv-shaped name.
    """

    def write(tmpdir: Path) -> None:
        (tmpdir / hygiene.pytest_root_name()).mkdir()
        (tmpdir / name).write_text("", encoding="utf-8")

    assert _tmpdir_round_trip(tmp_path, write) == 1
    assert f"  {name}\n" in capsys.readouterr().out


def test_a_real_pytest_run_leaves_only_what_is_allowed(tmp_path: Path) -> None:
    """The root the check allows is the one pytest really makes in ``TMPDIR``."""
    project = tmp_path / "project"
    project.mkdir()
    (project / "test_one.py").write_text(
        "def test_it(tmp_path):\n    (tmp_path / 'x').write_text('')\n",
        encoding="utf-8",
    )
    tmpdir = tmp_path / "unit-test-tmpdir"
    tmpdir.mkdir()
    env = {k: v for k, v in os.environ.items() if k != "PYTEST_DEBUG_TEMPROOT"}
    subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-q",
            "-p",
            "no:cacheprovider",
            "-p",
            "no:randomly",
        ],
        cwd=project,
        env={**env, "TMPDIR": str(tmpdir), "PYTEST_ADDOPTS": ""},
        check=True,
        capture_output=True,
    )

    assert [p.name for p in tmpdir.iterdir()] == [hygiene.pytest_root_name()]
    assert hygiene.tmpdir_leftovers(tmpdir) == []


def test_pytest_root_name_falls_back_like_pytest() -> None:
    assert hygiene.pytest_root_name("ci") == "pytest-of-ci"
    assert hygiene.pytest_root_name("") == "pytest-of-unknown"


def test_snapshot_empties_a_reused_tmpdir(tmp_path: Path) -> None:
    """A leftover from an earlier run on the same runner is not this run's leak."""
    tmpdir = tmp_path / "unit-test-tmpdir"
    tmpdir.mkdir()
    (tmpdir / "stale.txt").write_text("", encoding="utf-8")

    assert _tmpdir_round_trip(tmp_path, lambda _: None) == 0


def test_a_missing_tmpdir_fails_the_check(tmp_path: Path) -> None:
    """Reading a vanished tmpdir as clean would hide whatever was in it."""
    snap = tmp_path / "snapshot.txt"
    snap.write_text("", encoding="utf-8")

    with pytest.raises(FileNotFoundError):
        hygiene.check(snap, status=lambda: "", tmpdir=tmp_path / "absent")


@needs_git
def test_the_cli_passes_tmpdir_through(repo: Path) -> None:
    """``--tmpdir`` reaches both subcommands; without it only git is checked."""
    snap = repo.parent / "snapshot.txt"
    tmpdir = repo.parent / "unit-test-tmpdir"

    assert hygiene.main(["snapshot", str(snap), "--tmpdir", str(tmpdir)]) == 0
    assert tmpdir.is_dir()
    (tmpdir / "leak.txt").write_text("", encoding="utf-8")
    assert hygiene.main(["check", str(snap)]) == 0
    assert hygiene.main(["check", str(snap), "--tmpdir", str(tmpdir)]) == 1
