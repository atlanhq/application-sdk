"""Tests for .github/scripts/check_generated_freshness.py.

Covers the CI freshness gate's decision logic:

  * no Pkl contract (no app.pkl, no PklProject) -> na (exit 0)
  * PklProject without app.pkl -> not-regenerated (exit 1, red)
  * contract/post-generate.sh  -> not-regenerated (exit 1), never run
  * regenerate matches commit  -> clean (exit 0)
  * regenerate changes a file  -> drift (exit 1)
  * regenerate adds a new file -> drift (exit 1, untracked caught)
  * a committed file the contract no longer produces -> drift, named as leftover
  * app/generated/frontend     -> ignored
  * pkl eval fails (contract present) -> not-regenerated (exit 1, red)
  * pkl, git or the pinned ruff cannot run -> cannot-check (exit 1, red)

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
from _workflows import job, load_workflow, steps, triggers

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


def test_fails_when_pkl_not_installed(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # OSError from spawning pkl (binary absent): nothing was checked, so a
    # required gate must not go green. The message blames the tool.
    def raise_oserror(cmd, *, check=False):
        if cmd[0] == "pkl":
            raise OSError("pkl: command not found")
        return subprocess.run(cmd, check=check, text=True, capture_output=True)

    monkeypatch.setattr(sync, "run", raise_oserror)
    assert mod.main([]) == 1
    out = capsys.readouterr().out
    assert "Freshness check could not run" in out
    assert "out of date" not in out


def test_fails_when_git_diff_fails(repo, monkeypatch):
    monkeypatch.setattr(sync, "run", _fake_run())
    real_run = subprocess.run

    def fake_subprocess_run(cmd, **kwargs):
        if cmd[:2] == ["git", "diff"]:
            return subprocess.CompletedProcess(
                cmd, returncode=128, stdout="", stderr="fatal: boom"
            )
        return real_run(cmd, **kwargs)

    monkeypatch.setattr(mod.subprocess, "run", fake_subprocess_run)
    # a broken git invocation must never read as "no changes".
    assert mod.main([]) == 1


def test_fails_when_git_ls_files_fails(repo, monkeypatch):
    # Symmetric to test_fails_when_git_diff_fails, for the untracked-file lookup
    # (`git ls-files --others`).
    monkeypatch.setattr(sync, "run", _fake_run())
    real_run = subprocess.run

    def fake_subprocess_run(cmd, **kwargs):
        if cmd[:2] == ["git", "ls-files"]:
            return subprocess.CompletedProcess(
                cmd, returncode=128, stdout="", stderr="fatal: boom"
            )
        return real_run(cmd, **kwargs)

    monkeypatch.setattr(mod.subprocess, "run", fake_subprocess_run)
    assert mod.main([]) == 1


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

    result = mod.check_freshness("contract")
    assert (result.status, result.regeneration) == ("not-regenerated", "no-app-pkl")
    assert "has no app.pkl (found: crawler.pkl)" in capsys.readouterr().out


def test_no_evaluable_root_is_still_na(repo, monkeypatch):
    """No app.pkl and no PklProject: not a Pkl contract, still a pass."""
    (repo / "contract" / "app.pkl").unlink()
    (repo / "contract" / "credentials.pkl").write_text('name = "creds"\n')
    monkeypatch.setattr(
        mod, "regenerate_tree", lambda d: pytest.fail("must not regenerate")
    )
    assert mod.check_freshness("contract").status == "na"


# ── files the contract no longer produces (FND-6533) ─────────────────────────


def _commit(repo: Path, files: dict[str, str]) -> None:
    for name, content in files.items():
        target = repo / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "more files")


def _errors(out: str) -> list[str]:
    return [line for line in out.splitlines() if line.startswith("::error")]


def test_removed_entry_point_folder_fails_and_is_named(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """An entry point was removed from the contract but its generated folder is
    still committed. `poe generate` leaves it there, so the failure has to name
    the files and say to delete them."""
    leftover = ("app/generated/miner/_input.py", "app/generated/miner/manifest.json")
    _commit(repo, dict.fromkeys(leftover, "{}\n"))
    monkeypatch.setattr(sync, "run", _fake_run())

    result = mod.check_freshness("contract")
    assert result.status == "drift"
    assert result.drift == mod.Drift(leftover=leftover)

    _git(repo, "checkout", "-q", "--", ".")
    assert mod.main([]) == 1
    (error,) = _errors(capsys.readouterr().out)
    assert "Leftover generated files" in error
    assert all(path in error for path in leftover)
    assert "Delete them" in error


def test_leftover_files_of_a_root_only_contract_are_named(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A contract that emits only root files places nothing over app/generated/,
    so there is no diff: the refusal carries the files instead."""

    def fake_run(
        cmd: list[str], *, check: bool = False
    ) -> subprocess.CompletedProcess[str]:
        if cmd[:2] == ["pkl", "eval"]:
            (Path(cmd[cmd.index("-m") + 1]) / "atlan.yaml").write_text(COMMITTED_ATLAN)
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(sync, "run", fake_run)
    assert mod.main([]) == 1
    (error,) = _errors(capsys.readouterr().out)
    assert "Leftover generated files" in error
    assert "app/generated/manifest.json" in error


@pytest.mark.parametrize(
    ("opted_out", "expected"), [(set(), "drift"), ({"app.yaml"}, "clean")]
)
def test_root_file_the_contract_does_not_emit(
    repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    opted_out: set[str],
    expected: str,
) -> None:
    """Root files are only ever copied, so a committed one that is not emitted
    shows no diff. It is leftover, unless the contract asks the toolkit not to
    emit it (`emitAppYaml = false`)."""
    _commit(repo, {"app.yaml": "name: demo\n"})
    monkeypatch.setattr(sync, "run", _fake_run())
    monkeypatch.setattr(mod, "opted_out_root_files", lambda _dir, _names: opted_out)

    result = mod.check_freshness("contract")
    assert result.status == expected
    assert result.drift.leftover == (("app.yaml",) if expected == "drift" else ())


def test_edited_uncommitted_and_leftover_files_are_told_apart(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _commit(repo, {"app/generated/old.json": "{}\n"})
    (repo / "app/generated/manifest.json").unlink()
    _git(repo, "rm", "-q", "--cached", "app/generated/manifest.json")
    _git(repo, "commit", "-qm", "drop manifest")
    monkeypatch.setattr(sync, "run", _fake_run(atlan="deploy: false\n"))

    assert mod.check_freshness("contract").drift == mod.Drift(
        differs=("atlan.yaml",),
        uncommitted=("app/generated/manifest.json",),
        leftover=("app/generated/old.json",),
    )


def test_frontend_is_ignored(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """app/generated/frontend is built by the playground CLI, not the contract:
    committed, edited or new files there are never drift."""
    _commit(repo, {"app/generated/frontend/static/a.js": "1\n"})
    (repo / "app/generated/frontend/static/a.js").write_text("2\n")
    (repo / "app/generated/frontend/static/b.js").write_text("new\n")
    monkeypatch.setattr(sync, "run", _fake_run())
    assert mod.check_freshness("contract").status == "clean"


def test_drift_without_the_pinned_ruff_is_a_tooling_failure(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Formatting is best-effort, so a ruff that cannot be fetched makes fresh
    Python look stale. Do not tell the author to regenerate for that."""
    fake = _fake_run(manifest="changed\n")

    def no_ruff(
        cmd: list[str], *, check: bool = False
    ) -> subprocess.CompletedProcess[str] | types.SimpleNamespace:
        if cmd[0] == "uvx":
            return types.SimpleNamespace(returncode=2)
        return fake(cmd, check=check)

    monkeypatch.setattr(sync, "run", no_ruff)
    assert mod.main([]) == 1
    (error,) = _errors(capsys.readouterr().out)
    assert "could not run" in error and "ruff==" in error


def test_post_generate_hook_fails_and_is_never_run(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The committed files match the contract, so only the hook can fail this."""
    _commit(repo, {"contract/post-generate.sh": "echo ran > ran.txt\n"})
    monkeypatch.setattr(sync, "run", _fake_run())

    assert mod.main([]) == 1

    assert not (repo / "ran.txt").exists()
    errors = _errors(capsys.readouterr().out)
    assert all("contract/post-generate.sh" in e for e in errors) and errors
    assert "pkl eval' failed" not in "".join(errors)


def test_the_retired_opt_out_is_ignored_but_still_accepted() -> None:
    """`check-freshness` no longer switches the check off. The input stays
    declared: a caller passing an undeclared one fails at startup, and the shim in
    every app repo still shows it as a commented-out example."""
    workflow = load_workflow("generated-freshness.yaml")
    declared = triggers(workflow)["workflow_call"]["inputs"]["check-freshness"]
    assert declared["type"] == "boolean" and declared["default"] is True

    job_steps = steps(job(workflow, "freshness"))
    (check,) = [s for s in job_steps if s.get("id") == "freshness"]
    assert "if" not in check
    assert "check-freshness" not in str(check)
    (warning,) = [s for s in job_steps if "check-freshness" in str(s.get("if", ""))]
    assert "::warning" in warning["run"]
    with pytest.raises(SystemExit):
        mod.main(["--check-freshness", "false"])
