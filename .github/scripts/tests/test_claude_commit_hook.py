"""The tracked Claude ``git commit`` hook must never commit unstaged hunks.

The hook in ``.claude/settings.json`` runs ``uv run pre-commit run`` before every
agent ``git commit`` and, when an auto-fixing hook rewrote a staged file,
re-stages that file and tries again. pre-commit stashes unstaged hunks while its
hooks run and restores them afterwards, so re-adding a whole file that also had
unstaged edits stages those edits too. A session leaves edits unstaged to keep
them out of a commit, so the hook re-stages only files that had no unstaged
changes, and exits 2 naming the others.

These tests run the hook command exactly as ``settings.json`` holds it, in a
temp repo, with a stub ``uv`` that runs the real pre-commit against a local
trailing-whitespace fixer.
"""

from __future__ import annotations

import json
import os
import shlex
import stat
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
SETTINGS = REPO_ROOT / ".claude" / "settings.json"

FIXER = """\
import sys

changed = False
for name in sys.argv[1:]:
    with open(name, encoding="utf-8") as fh:
        text = fh.read()
    fixed = "".join(line.rstrip() + "\\n" for line in text.splitlines())
    if fixed != text:
        with open(name, "w", encoding="utf-8") as fh:
            fh.write(fixed)
        changed = True
sys.exit(1 if changed else 0)
"""

CLEAN_LINES = [f"line{i}" for i in range(1, 11)]


def _hook_command() -> str:
    settings = json.loads(SETTINGS.read_text(encoding="utf-8"))
    commands = [
        hook["command"]
        for entry in settings["hooks"]["PreToolUse"]
        for hook in entry["hooks"]
        if hook.get("if") == "Bash(git commit *)"
    ]
    assert len(commands) == 1, commands
    return commands[0]


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=repo, check=True, capture_output=True, text=True
    ).stdout


def _write(path: Path, lines: list[str]) -> None:
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _make_repo(tmp_path: Path) -> tuple[Path, dict[str, str]]:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    _git(repo, "config", "user.name", "test")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "commit.gpgsign", "false")

    tools = tmp_path / "tools"
    tools.mkdir()
    fixer = tools / "fix_whitespace.py"
    fixer.write_text(FIXER, encoding="utf-8")
    (repo / ".pre-commit-config.yaml").write_text(
        "repos:\n"
        "  - repo: local\n"
        "    hooks:\n"
        "      - id: trailing-whitespace\n"
        "        name: trailing-whitespace\n"
        f"        entry: {json.dumps(shlex.join([sys.executable, str(fixer)]))}\n"
        "        language: system\n"
        "        types: [text]\n",
        encoding="utf-8",
    )
    _write(repo / "a.txt", CLEAN_LINES)
    _write(repo / "b.txt", CLEAN_LINES)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "init")

    # Stub `uv`: the hook runs `uv run pre-commit run`; run this interpreter's
    # pre-commit instead, so the test needs no network and no project env.
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    uv = bin_dir / "uv"
    uv.write_text(
        f'#!/bin/sh\nshift 2\nexec "{sys.executable}" -m pre_commit "$@"\n',
        encoding="utf-8",
    )
    uv.chmod(uv.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    env = {
        **os.environ,
        "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
        "PRE_COMMIT_HOME": str(tmp_path / "pre-commit-cache"),
    }
    env.pop("GIT_DIR", None)
    env.pop("GIT_INDEX_FILE", None)
    return repo, env


def _run_hook(repo: Path, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["sh", "-c", _hook_command()],
        cwd=repo,
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=120,
    )


def test_unstaged_hunk_in_a_fixed_staged_file_is_not_committed(tmp_path: Path) -> None:
    repo, env = _make_repo(tmp_path)
    target = repo / "a.txt"
    # Staged hunk: trailing spaces on line 1, which the fixer rewrites.
    _write(target, ["line1   ", *CLEAN_LINES[1:]])
    _git(repo, "add", "a.txt")
    # Unstaged hunk in the same file: work in progress the session kept out.
    _write(
        target, ["line1   ", *CLEAN_LINES[1:7], "line8 UNSTAGED-WIP", *CLEAN_LINES[8:]]
    )

    result = _run_hook(repo, env)

    cached = _git(repo, "diff", "--cached")
    assert "UNSTAGED-WIP" not in cached, cached
    assert result.returncode == 2, result
    assert "a.txt" in result.stderr
    assert "unstaged changes" in result.stderr
    # pre-commit really ran the fixer, and the work in progress survived it.
    working = target.read_text(encoding="utf-8")
    assert working.startswith("line1\n"), working
    assert "line8 UNSTAGED-WIP" in working


def test_fully_staged_file_is_re_staged_after_a_fix(tmp_path: Path) -> None:
    repo, env = _make_repo(tmp_path)
    _write(repo / "a.txt", ["line1 changed   ", *CLEAN_LINES[1:]])
    _git(repo, "add", "a.txt")
    # An unrelated file's unstaged edits must not block or leak into the commit.
    _write(repo / "b.txt", [*CLEAN_LINES, "b UNSTAGED-WIP"])

    result = _run_hook(repo, env)

    assert result.returncode == 0, result
    cached = _git(repo, "diff", "--cached")
    assert "+line1 changed\n" in cached, cached
    assert "line1 changed   " not in cached
    assert "UNSTAGED-WIP" not in cached


def test_partially_staged_file_that_needs_no_fix_passes(tmp_path: Path) -> None:
    repo, env = _make_repo(tmp_path)
    target = repo / "a.txt"
    _write(target, ["line1 staged", *CLEAN_LINES[1:]])
    _git(repo, "add", "a.txt")
    _write(
        target,
        ["line1 staged", *CLEAN_LINES[1:7], "line8 UNSTAGED-WIP", *CLEAN_LINES[8:]],
    )

    result = _run_hook(repo, env)

    assert result.returncode == 0, result
    cached = _git(repo, "diff", "--cached")
    assert "+line1 staged" in cached
    assert "UNSTAGED-WIP" not in cached


def test_file_recreated_at_a_staged_deletion_is_not_committed(tmp_path: Path) -> None:
    repo, env = _make_repo(tmp_path)
    # A fixable staged file makes pre-commit fail once, so the hook re-stages.
    _write(repo / "a.txt", ["line1 changed   ", *CLEAN_LINES[1:]])
    _git(repo, "add", "a.txt")
    # Staged deletion, then an untracked file at the same path. `git diff`
    # does not list it, so only an explicit check keeps it out of the index.
    _git(repo, "rm", "-q", "b.txt")
    _write(repo / "b.txt", ["RECREATED-WIP"])

    result = _run_hook(repo, env)

    cached = _git(repo, "diff", "--cached")
    assert "RECREATED-WIP" not in cached, cached
    # a.txt's fix is re-staged and the retry passes: the deletion is what
    # gets committed, and the recreated file stays untracked.
    assert result.returncode == 0, result
    assert "b.txt" not in _git(repo, "ls-files")
    assert (repo / "b.txt").read_text(encoding="utf-8") == "RECREATED-WIP\n"
