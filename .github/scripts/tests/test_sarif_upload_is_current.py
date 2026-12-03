"""Tests for .github/scripts/sarif_upload_is_current.py.

The script gates each Conformance SARIF upload on its commit still being
the branch tip, so an older upload that runs late cannot overwrite a
newer one. It runs in a workflow that must never fail, so every case
below also asserts exit status 0.
"""

from __future__ import annotations

import subprocess
from collections.abc import Callable
from pathlib import Path

import pytest
from sarif_upload_is_current import main

OLD = "a" * 40
NEW = "b" * 40

Calls = list[list[str]]
Install = Callable[["_Proc | Exception"], Calls]


class _Proc:
    def __init__(self, returncode: int = 0, stdout: str = "", stderr: str = "") -> None:
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


@pytest.fixture
def gh(monkeypatch: pytest.MonkeyPatch) -> Install:
    """Stub `gh api` with a caller-supplied result; record argv."""
    calls: Calls = []

    def install(proc: _Proc | Exception) -> Calls:
        def fake_run(argv: list[str], **_kwargs: object) -> _Proc:
            calls.append(list(argv))
            if isinstance(proc, Exception):
                raise proc
            return proc

        monkeypatch.setattr(subprocess, "run", fake_run)
        return calls

    return install


@pytest.fixture
def out(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    path = tmp_path / "gh-output"
    path.write_text("", encoding="utf-8")
    monkeypatch.setenv("GITHUB_OUTPUT", str(path))
    monkeypatch.setenv("GITHUB_REPOSITORY", "atlanhq/application-sdk")
    monkeypatch.setenv("HEAD_BRANCH", "main")
    monkeypatch.setenv("HEAD_SHA", OLD)
    return path


def test_run_at_branch_tip_uploads(gh: Install, out: Path) -> None:
    calls = gh(_Proc(stdout=f"{OLD}\n"))
    assert main() == 0
    assert out.read_text(encoding="utf-8") == "current=true\n"
    assert calls == [
        ["gh", "api", "repos/atlanhq/application-sdk/commits/main", "--jq", ".sha"]
    ]


def test_run_behind_branch_tip_is_skipped(
    gh: Install, out: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # The late-upload case: a newer commit landed, so its own run uploads.
    gh(_Proc(stdout=f"{NEW}\n"))
    assert main() == 0
    assert out.read_text(encoding="utf-8") == "current=false\n"
    assert "no longer the tip of main" in capsys.readouterr().out


@pytest.mark.parametrize(
    "proc",
    [
        _Proc(returncode=1, stderr="HTTP 502: Bad Gateway\n"),
        _Proc(stdout=""),
        FileNotFoundError("gh"),
    ],
    ids=["api-error", "empty-sha", "gh-missing"],
)
def test_unreadable_tip_fails_closed_with_notice(
    gh: Install, out: Path, capsys: pytest.CaptureFixture[str], proc: _Proc | Exception
) -> None:
    gh(proc)
    assert main() == 0
    assert out.read_text(encoding="utf-8") == "current=false\n"
    assert "::notice::Could not read the tip of main" in capsys.readouterr().out


@pytest.mark.parametrize("var", ["GITHUB_REPOSITORY", "HEAD_BRANCH", "HEAD_SHA"])
def test_missing_input_fails_closed_without_calling_api(
    gh: Install, out: Path, monkeypatch: pytest.MonkeyPatch, var: str
) -> None:
    calls = gh(_Proc(stdout=f"{OLD}\n"))
    monkeypatch.delenv(var)
    assert main() == 0
    assert out.read_text(encoding="utf-8") == "current=false\n"
    assert calls == []


def test_branch_name_is_path_quoted(
    gh: Install, out: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = gh(_Proc(stdout=f"{OLD}\n"))
    monkeypatch.setenv("HEAD_BRANCH", "release/1.0")
    main()
    assert calls[0][2] == "repos/atlanhq/application-sdk/commits/release%2F1.0"
