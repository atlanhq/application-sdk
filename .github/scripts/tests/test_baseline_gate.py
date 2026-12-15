"""The shrink-only baseline gates share one copy of their base-revision code (FND-5643).

``check_pyright_baseline``, ``check_ann401_baseline`` and
``check_complexity_baseline`` each once carried their own ``read_base_baseline``
(and the ruff gates their own ruff runner). A fix to one copy missed the others,
so these tests hold the shared part to a single definition in
``_baseline_gate.py`` and check that helper's fail-closed behaviour.
"""

from __future__ import annotations

import ast
import subprocess
from collections.abc import Sequence
from pathlib import Path

import _baseline_gate as bg
import pytest

SCRIPTS = Path(__file__).resolve().parents[1]
GATES = (
    "check_pyright_baseline.py",
    "check_ann401_baseline.py",
    "check_complexity_baseline.py",
)
#: Names that must be defined once, in ``_baseline_gate.py``, and nowhere else.
SHARED = (
    "read_base_baseline",
    "renamed_paths",
    "base_worktree",
    "_fetch_depth",
    "_git",
    "_ruff_cmd",
    "run_ruff",
    "ruff_findings",
    "BaseRevisionError",
    "RuffRunError",
)


def _top_level_definitions(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    return {
        node.name
        for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
    }


def test_read_base_baseline_has_one_definition() -> None:
    owners = [
        path.name
        for path in sorted(SCRIPTS.glob("*.py"))
        if "read_base_baseline" in _top_level_definitions(path)
    ]
    assert owners == ["_baseline_gate.py"]


def test_no_gate_redefines_a_shared_helper() -> None:
    # Scoped to the gates: ``_git`` is a common private name in unrelated scripts.
    owners: dict[str, list[str]] = {name: [] for name in SHARED}
    for name_of_file in ("_baseline_gate.py", *GATES):
        for name in _top_level_definitions(SCRIPTS / name_of_file) & set(SHARED):
            owners[name].append(name_of_file)
    assert owners == {name: ["_baseline_gate.py"] for name in SHARED}


@pytest.mark.parametrize("gate", GATES)
def test_each_gate_reads_its_base_through_the_shared_helper(gate: str) -> None:
    tree = ast.parse((SCRIPTS / gate).read_text(encoding="utf-8"))
    imported = {
        alias.name
        for node in tree.body
        if isinstance(node, ast.ImportFrom) and node.module == "_baseline_gate"
        for alias in node.names
    }
    assert {"read_base_baseline", "base_worktree"} <= imported


def _result(
    returncode: int = 0, stdout: str = "", stderr: str = ""
) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(["git"], returncode, stdout, stderr)


class _Git:
    """Answers by git subcommand; records every call."""

    def __init__(self, answers: dict[str, subprocess.CompletedProcess[str]]) -> None:
        self.answers = answers
        self.calls: list[list[str]] = []

    def __call__(self, cmd: Sequence[str]) -> subprocess.CompletedProcess[str]:
        self.calls.append(list(cmd))
        return self.answers.get(cmd[0], _result())


def _parse(text: str) -> int:
    return int(text)


class TestReadBaseBaseline:
    def test_hands_the_base_file_to_the_gates_parser(self) -> None:
        git = _Git(
            {
                "ls-tree": _result(stdout="100644 blob x\tpath\n"),
                "show": _result(stdout="7\n"),
            }
        )
        assert bg.read_base_baseline("abc", "b.json", _parse, git) == 7
        assert ["show", "abc:b.json"] in git.calls

    def test_absent_file_is_none(self) -> None:
        assert bg.read_base_baseline("abc", "b.json", _parse, _Git({})) is None

    def test_parser_rejection_fails_closed(self) -> None:
        git = _Git(
            {
                "ls-tree": _result(stdout="100644 blob x\tpath\n"),
                "show": _result(stdout="not a number"),
            }
        )
        with pytest.raises(bg.BaseRevisionError, match=r"b\.json at abc is not a"):
            bg.read_base_baseline("abc", "b.json", _parse, git)

    def test_full_clone_fetches_without_depth(self) -> None:
        git = _Git(
            {
                "cat-file": _result(returncode=1),
                "rev-parse": _result(stdout="false\n"),
                "fetch": _result(returncode=128, stderr="gone"),
            }
        )
        with pytest.raises(bg.BaseRevisionError, match="could not fetch"):
            bg.read_base_baseline("abc", "b.json", _parse, git)
        assert ["fetch", "--no-tags", "origin", "abc"] in git.calls


class TestBaseWorktree:
    def test_removes_the_worktree_when_the_body_raises(self) -> None:
        git = _Git({})
        with pytest.raises(RuntimeError, match="boom"):
            with bg.base_worktree("abc", git, "t-") as tree:
                raise RuntimeError("boom")
        assert ["worktree", "remove", "--force", str(tree)] in git.calls

    def test_failed_checkout_fails_closed(self) -> None:
        git = _Git({"worktree": _result(returncode=128, stderr="nope")})
        with pytest.raises(bg.BaseRevisionError, match="could not check out"):
            with bg.base_worktree("abc", git, "t-"):
                pytest.fail("the body must not run")


class TestRunRuff:
    """A ruff that cannot run must fail closed, never read as an empty report."""

    def test_returns_the_report(self, monkeypatch: pytest.MonkeyPatch) -> None:
        seen: list[list[str]] = []

        def run(cmd: list[str], **_: object) -> subprocess.CompletedProcess[str]:
            seen.append(cmd)
            return subprocess.CompletedProcess(cmd, 0, "[]", "")

        monkeypatch.setattr(bg.subprocess, "run", run)
        assert bg.run_ruff(Path("."), ["--select=X", "src"]) == "[]"
        assert {"--isolated", "--ignore-noqa", "--exit-zero"} <= set(seen[0])
        assert seen[0][-2:] == ["--select=X", "src"]

    @pytest.mark.parametrize(
        "error",
        [OSError("no ruff"), subprocess.TimeoutExpired(["ruff"], bg.RUFF_TIMEOUT_S)],
    )
    def test_ruff_that_cannot_run_raises(
        self, monkeypatch: pytest.MonkeyPatch, error: Exception
    ) -> None:
        def run(*_a: object, **_k: object) -> subprocess.CompletedProcess[str]:
            raise error

        monkeypatch.setattr(bg.subprocess, "run", run)
        with pytest.raises(bg.RuffRunError, match="could not run ruff"):
            bg.run_ruff(Path("."), [])

    def test_non_zero_exit_raises_even_with_an_empty_report(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def run(cmd: list[str], **_: object) -> subprocess.CompletedProcess[str]:
            return subprocess.CompletedProcess(cmd, 2, "[]", "bad flag")

        monkeypatch.setattr(bg.subprocess, "run", run)
        with pytest.raises(bg.RuffRunError, match="ruff exited 2: bad flag"):
            bg.run_ruff(Path("."), [])


class TestRuffFindings:
    def test_entries(self) -> None:
        assert bg.ruff_findings('[{"code": "X"}]') == [{"code": "X"}]

    @pytest.mark.parametrize("stdout", ["not json", "{}", "[1]"])
    def test_unreadable_report_raises(self, stdout: str) -> None:
        with pytest.raises(bg.RuffRunError):
            bg.ruff_findings(stdout)
