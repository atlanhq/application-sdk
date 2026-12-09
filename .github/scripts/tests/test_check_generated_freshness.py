"""Tests for .github/scripts/check_generated_freshness.py.

Covers the CI freshness gate's decision logic:

  * no Pkl contract (no app.pkl, no PklProject) -> na (exit 0)
  * PklProject without app.pkl -> eval_failed (exit 1, red)
  * --check-freshness false    -> opted out (exit 0), pkl never invoked
  * regenerate matches commit  -> clean (exit 0)
  * regenerate changes a file  -> drift (exit 1)
  * regenerate adds a new file -> drift (exit 1, untracked caught)
  * pkl eval fails (contract present) -> eval_failed (exit 1, red)
  * no contract / git failure  -> na (exit 0, genuinely inconclusive)

`pkl` and `uvx` are stubbed (regeneration is reused from renovate_pkl_sync);
`git` runs for real against a throwaway repo in tmp_path so the diff/untracked
detection is exercised end to end.
"""

from __future__ import annotations

import subprocess
import types
from pathlib import Path

import check_generated_freshness as mod
import pytest
import renovate_pkl_sync as sync

COMMITTED_MANIFEST = '{"app_name": "metabase"}\n'
COMMITTED_ATLAN = (
    "# AUTO-GENERATED from contract/app.pkl — DO NOT EDIT MANUALLY.\ndeploy: true\n"
)


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, text=True)


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A throwaway app repo with a contract and committed generated artifacts."""
    (tmp_path / "contract").mkdir()
    (tmp_path / "contract" / "app.pkl").write_text(
        'amends "@app-contract-toolkit/App.pkl"\n'
    )
    gen = tmp_path / "app" / "generated"
    gen.mkdir(parents=True)
    (gen / "manifest.json").write_text(COMMITTED_MANIFEST)
    (tmp_path / "atlan.yaml").write_text(COMMITTED_ATLAN)

    _git(tmp_path, "init", "-q")
    _git(tmp_path, "config", "user.email", "test@example.com")
    _git(tmp_path, "config", "user.name", "test")
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-qm", "init")
    monkeypatch.chdir(tmp_path)
    return tmp_path


def _fake_run(
    *,
    eval_rc: int = 0,
    manifest: str = COMMITTED_MANIFEST,
    atlan: str = COMMITTED_ATLAN,
):
    """Build a `run` replacement: `pkl eval` writes the given artifacts into the
    output dir; `uvx` (ruff) is a no-op; everything else (git) runs for real."""
    real_run = subprocess.run

    def fake_run(cmd, *, check=False):
        prog = cmd[0]
        if prog == "pkl" and cmd[1] == "eval":
            if eval_rc == 0:
                out_dir = Path(cmd[cmd.index("-m") + 1])
                gen = out_dir / "app" / "generated"
                gen.mkdir(parents=True, exist_ok=True)
                (gen / "manifest.json").write_text(manifest)
                (out_dir / "atlan.yaml").write_text(atlan)
            return types.SimpleNamespace(returncode=eval_rc)
        if prog == "uvx":
            return types.SimpleNamespace(returncode=0)
        return real_run(cmd, check=check, text=True, capture_output=True)

    return fake_run


def test_clean_when_regeneration_matches(repo, monkeypatch):
    monkeypatch.setattr(sync, "run", _fake_run())
    assert mod.main([]) == 0


def test_drift_when_regeneration_changes_a_file(repo, monkeypatch):
    monkeypatch.setattr(sync, "run", _fake_run(manifest='{"app_name": "CHANGED"}\n'))
    assert mod.main([]) == 1


def test_drift_when_regeneration_adds_untracked_file(repo, monkeypatch):
    # Committed tree has no _input.py; a fresh eval that emits one is drift.
    real = _fake_run()

    def fake_run(cmd, *, check=False):
        if cmd[0] == "pkl" and cmd[1] == "eval":
            out_dir = Path(cmd[cmd.index("-m") + 1])
            gen = out_dir / "app" / "generated"
            gen.mkdir(parents=True, exist_ok=True)
            (gen / "manifest.json").write_text(COMMITTED_MANIFEST)
            (gen / "_input.py").write_text("x = 1\n")  # new file
            (out_dir / "atlan.yaml").write_text(COMMITTED_ATLAN)
            return types.SimpleNamespace(returncode=0)
        return real(cmd, check=check)

    monkeypatch.setattr(sync, "run", fake_run)
    assert mod.main([]) == 1


def test_drift_when_caller_node_is_stale(repo, monkeypatch):
    """A system app's caller node (`contract/generated/**`, FND-3563) is
    generated output too: a fresh eval that changes it is drift."""
    caller = repo / "contract" / "generated" / "keifu" / "input.pkl"
    caller.parent.mkdir(parents=True)
    caller.write_text("stale\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "caller node")
    real = _fake_run()

    def fake_run(cmd, *, check=False):
        if cmd[0] == "pkl" and cmd[1] == "eval":
            out_dir = Path(cmd[cmd.index("-m") + 1])
            gen = out_dir / "app" / "generated"
            gen.mkdir(parents=True, exist_ok=True)
            (gen / "manifest.json").write_text(COMMITTED_MANIFEST)
            (out_dir / "atlan.yaml").write_text(COMMITTED_ATLAN)
            fresh = out_dir / "contract" / "generated" / "keifu" / "input.pkl"
            fresh.parent.mkdir(parents=True)
            fresh.write_text("fresh\n")
            return types.SimpleNamespace(returncode=0)
        return real(cmd, check=check)

    monkeypatch.setattr(sync, "run", fake_run)
    assert mod.main([]) == 1
    assert caller.read_text() == "fresh\n"


def test_drift_when_a_caller_node_is_no_longer_emitted(repo, monkeypatch):
    """A committed caller node for an entrypoint the contract dropped is stale.
    The fresh eval does not emit it, so regeneration removes it: drift."""
    caller = repo / "contract" / "generated" / "keifu" / "input.pkl"
    caller.parent.mkdir(parents=True)
    caller.write_text("stale\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "caller node")
    monkeypatch.setattr(sync, "run", _fake_run())

    assert mod.main([]) == 1
    assert not caller.exists()


def test_app_owned_files_beside_caller_nodes_are_not_drift(repo, monkeypatch):
    """Only caller nodes under `contract/generated/` are generated. An app-owned
    file there, edited or newly added, must not fail the gate."""
    callers = repo / "contract" / "generated"
    callers.mkdir(parents=True)
    (callers / "notes.md").write_text("v1\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "app notes")
    (callers / "notes.md").write_text("v2\n")
    (callers / "helper.pkl").write_text("new\n")
    monkeypatch.setattr(sync, "run", _fake_run())

    assert mod.main([]) == 0


def test_opt_out_skips_check(repo, monkeypatch):
    called = {"pkl": False}

    def fake_run(cmd, *, check=False):
        if cmd[0] == "pkl":
            called["pkl"] = True
        return subprocess.run(cmd, check=check, text=True, capture_output=True)

    monkeypatch.setattr(sync, "run", fake_run)
    assert mod.main(["--check-freshness", "false"]) == 0
    assert not called["pkl"], "pkl must not run when opted out"


def test_na_when_no_contract(tmp_path, monkeypatch):
    _git(tmp_path, "init", "-q")
    monkeypatch.chdir(tmp_path)
    assert mod.main([]) == 0


def test_eval_failure_with_contract_fails_red(repo, monkeypatch):
    monkeypatch.setattr(sync, "run", _fake_run(eval_rc=1))
    # contract/app.pkl exists but `pkl eval` fails → the contract does not
    # regenerate. This is the silent-degrade the gate must catch: fail red
    # (exit 1), not the old inconclusive exit 0.
    assert mod.main([]) == 1


def test_na_when_pkl_not_installed(repo, monkeypatch):
    # OSError from spawning pkl (binary absent) is an infra gap, not a broken
    # contract — stays inconclusive (exit 0), distinct from an eval failure.
    def raise_oserror(cmd, *, check=False):
        if cmd[0] == "pkl":
            raise OSError("pkl: command not found")
        return subprocess.run(cmd, check=check, text=True, capture_output=True)

    monkeypatch.setattr(sync, "run", raise_oserror)
    assert mod.main([]) == 0


def test_na_when_git_diff_fails(repo, monkeypatch):
    monkeypatch.setattr(sync, "run", _fake_run())
    real_run = subprocess.run

    def fake_subprocess_run(cmd, **kwargs):
        if cmd[:2] == ["git", "diff"]:
            return subprocess.CompletedProcess(
                cmd, returncode=128, stdout="", stderr="fatal: boom"
            )
        return real_run(cmd, **kwargs)

    monkeypatch.setattr(mod.subprocess, "run", fake_subprocess_run)
    # a broken git invocation is inconclusive, not silently "clean" — non-blocking.
    assert mod.main([]) == 0


def test_na_when_git_ls_files_fails(repo, monkeypatch):
    # Symmetric to test_na_when_git_diff_fails: the untracked-file lookup
    # (`git ls-files --others`) failing is also inconclusive, not "clean".
    monkeypatch.setattr(sync, "run", _fake_run())
    real_run = subprocess.run

    def fake_subprocess_run(cmd, **kwargs):
        if cmd[:2] == ["git", "ls-files"]:
            return subprocess.CompletedProcess(
                cmd, returncode=128, stdout="", stderr="fatal: boom"
            )
        return real_run(cmd, **kwargs)

    monkeypatch.setattr(mod.subprocess, "run", fake_subprocess_run)
    assert mod.main([]) == 0


def test_untracked_output_ignored_by_gitignore_still_caught(repo, monkeypatch):
    # A .gitignore rule covering the output path must not hide a brand-new
    # generated file from the freshness check (--exclude-standard is dropped).
    (repo / ".gitignore").write_text("app/generated/\n")

    def fake_run(cmd, *, check=False):
        if cmd[0] == "pkl" and cmd[1] == "eval":
            out_dir = Path(cmd[cmd.index("-m") + 1])
            gen = out_dir / "app" / "generated"
            gen.mkdir(parents=True, exist_ok=True)
            (gen / "manifest.json").write_text(COMMITTED_MANIFEST)
            (gen / "_input.py").write_text("x = 1\n")  # new, gitignored file
            (out_dir / "atlan.yaml").write_text(COMMITTED_ATLAN)
            return types.SimpleNamespace(returncode=0)
        if cmd[0] == "uvx":
            return types.SimpleNamespace(returncode=0)
        return subprocess.run(cmd, check=check, text=True, capture_output=True)

    monkeypatch.setattr(sync, "run", fake_run)
    assert mod.main([]) == 1


# ── a Pkl project without contract/app.pkl fails red ─────────────────────────


def test_pkl_project_without_app_pkl_fails_red(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A Pkl project with no app.pkl (the retired one-root-per-entrypoint
    shape) must not read as "nothing to check": the gate reaches the shared
    regeneration, which reports the missing root, and fails red (FND-5565)."""
    (repo / "contract" / "app.pkl").unlink()
    (repo / "contract" / "PklProject").write_text('amends "pkl:Project"\n')
    (repo / "contract" / "crawler.pkl").write_text(
        'amends "@app-contract-toolkit/NativeApp.pkl"\n'
    )

    def no_eval(
        cmd: list[str], *, check: bool = False
    ) -> subprocess.CompletedProcess[str]:
        if cmd[:2] == ["pkl", "eval"]:
            pytest.fail(f"nothing must be evaluated without app.pkl: {cmd}")
        return subprocess.run(cmd, check=check, text=True, capture_output=True)

    monkeypatch.setattr(sync, "run", no_eval)

    assert mod.check_freshness("contract") == ("eval_failed", [])
    assert "has no app.pkl (found: crawler.pkl)" in capsys.readouterr().out


def test_no_evaluable_root_is_still_na(repo, monkeypatch):
    """No app.pkl and no PklProject: not a Pkl contract, still a pass."""
    (repo / "contract" / "app.pkl").unlink()
    (repo / "contract" / "credentials.pkl").write_text('name = "creds"\n')
    monkeypatch.setattr(mod, "regenerate", lambda d: pytest.fail("must not regenerate"))
    assert mod.check_freshness("contract") == ("na", [])
