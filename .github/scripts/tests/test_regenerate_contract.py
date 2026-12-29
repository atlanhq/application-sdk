"""Tests for .github/scripts/regenerate_contract.py.

Covers the driver's conditional logic — the part that would otherwise be
inlined shell in the regenerate-contract composite action:

  * no Pkl contract in contract/        -> self-skip, exit 0, no pkl
  * PklProject but no app.pkl           -> error annotation; app-level
                                            exit 0, SDK-level exit 1
  * app-level, eval OK                   -> regenerate in place, no resolve
  * app-level, eval fails                -> warn, exit 0, artifacts untouched
  * app-level, committed artifacts stale -> warn-only drift annotation
  * app-level, committed artifacts fresh -> no drift annotation
  * SDK-level                            -> toolkit overridden + lock resolved,
                                            drift NOT checked
  * SDK-level, eval fails                -> fatal (exit 1)
  * SDK-level, no toolkit entry          -> fatal (SystemExit)

the formatting-insensitive drift comparison (FND-1777), which is what lets the
image-build path check drift at all:

  * generated *.py content differs, no ruff -> suppressed (formatting artefact)
  * same, with ruff available                -> reported
  * manifest.json differs, no ruff           -> reported (the missing signal)
  * generated *.py added / deleted, no ruff  -> reported

and the root-file emit-flag split (FND-1723):

  * opted out + committed                -> notice, never a finding
  * opted in + committed + not emitted   -> error in SDK-level, warning in
                                            app-level (the pre-existing tests)
  * one flag each way                    -> only the opted-in file is reported
  * probe fails (family without the flag)-> finding stays

`pkl` and `uvx` are stubbed; `git` runs for real against a throwaway repo in
tmp_path so the drift comparison is exercised end to end.
"""

from __future__ import annotations

import shutil
import subprocess
import types
from pathlib import Path

import pytest
import regenerate_contract as mod
import renovate_pkl_sync
from pkl_contract_layout import UVX_RUFF


@pytest.fixture(autouse=True)
def _no_retry_sleep(monkeypatch: pytest.MonkeyPatch) -> None:
    """The shared regeneration retries a failed eval; don't wait between tries."""
    monkeypatch.setattr(renovate_pkl_sync, "EVAL_RETRY_SLEEP_S", 0)


STALE_MANIFEST = '{"app_name": "{{app_name}}"}\n'
FRESH_MANIFEST = '{"app_name": "metabase"}\n'

REMOTE_PKLPROJECT = """\
amends "pkl:Project"

dependencies {
  ["app-contract-toolkit"] {
    uri = "package://atlanhq.github.io/application-sdk/contracts/app-contract-toolkit@0.16.0"
  }
}
"""


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, text=True)


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A throwaway connector repo: a contract, a committed lock, and a committed
    (stale) manifest — the state of a PR before regeneration."""
    contract = tmp_path / "contract"
    contract.mkdir()
    (contract / "app.pkl").write_text('amends "@app-contract-toolkit/App.pkl"\n')
    (contract / "PklProject").write_text(REMOTE_PKLPROJECT)
    (contract / "PklProject.deps.json").write_text('{"resolved": "0.16.0"}\n')
    gen = tmp_path / "app" / "generated"
    gen.mkdir(parents=True)
    (gen / "manifest.json").write_text(STALE_MANIFEST)
    (gen / "_input.py").write_text("import os\n")

    _git(tmp_path, "init", "-q")
    _git(tmp_path, "config", "user.email", "test@example.com")
    _git(tmp_path, "config", "user.name", "test")
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-qm", "init")
    monkeypatch.chdir(tmp_path)
    return tmp_path


def _make_fake_run(
    repo: Path,
    *,
    eval_rc: int = 0,
    fresh_manifest: str = FRESH_MANIFEST,
    calls: list | None = None,
    emit_output: bool = True,
):
    """Build a `run` replacement: simulate pkl/uvx, pass git through to real
    subprocess so the drift comparison is genuinely exercised. Records pkl
    invocations into `calls` when provided."""
    real_run = subprocess.run

    def fake_run(cmd, *, check=False):
        if calls is not None and cmd and cmd[0] == "pkl":
            calls.append(cmd)
        prog = cmd[0]
        if prog == "pkl" and cmd[1:3] == ["project", "resolve"]:
            return types.SimpleNamespace(returncode=0)
        if prog == "pkl" and cmd[1] == "eval":
            if eval_rc == 0 and emit_output:
                out_dir = Path(cmd[cmd.index("-m") + 1])
                gen = out_dir / "app" / "generated"
                gen.mkdir(parents=True, exist_ok=True)
                (gen / "manifest.json").write_text(fresh_manifest)
                (gen / "_input.py").write_text("import os\n")
            return types.SimpleNamespace(returncode=eval_rc)
        if prog in ("uvx", "ruff"):  # formatter — no-op in tests
            return types.SimpleNamespace(returncode=0)
        # Everything else (git) runs for real.
        return real_run(cmd, check=check, text=True, capture_output=True)

    return fake_run


def _make_fake_capture(flags: dict[str, str] | None = None, *, rc: int = 0):
    """Stub for `run_capture`, i.e. the `pkl eval -x <flag>` emit-flag probe.

    `flags` maps a flag name to what pkl prints for it; anything unnamed prints
    `true` (the toolkit default). `rc` non-zero simulates a contract family that
    has no such property, where pkl exits with "cannot find property". Probe
    invocations are recorded on `.cmds`."""
    flags = flags or {}
    cmds: list[list[str]] = []

    def fake_capture(cmd):
        cmds.append(cmd)
        flag = cmd[cmd.index("-x") + 1]
        return types.SimpleNamespace(
            returncode=rc, stdout=f"{flags.get(flag, 'true')}\n"
        )

    fake_capture.cmds = cmds
    return fake_capture


def _probed_flags(capture) -> list[str]:
    return sorted(cmd[cmd.index("-x") + 1] for cmd in capture.cmds)


@pytest.fixture(autouse=True)
def default_emit_flags(monkeypatch: pytest.MonkeyPatch):
    """Default every emit flag to the toolkit default (`true`) so no test
    reaches a real `pkl` binary. Tests about the flags override this."""
    monkeypatch.setattr(mod, "run_capture", _make_fake_capture())


def _sdk_toolkit(tmp_path: Path) -> Path:
    toolkit = tmp_path / "sdk" / "contract-toolkit" / "src"
    toolkit.mkdir(parents=True)
    (toolkit / "PklProject").write_text('amends "pkl:Project"\n')
    return toolkit


def test_no_pkl_contract_self_skips(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (repo / "contract" / "app.pkl").unlink()
    (repo / "contract" / "PklProject").unlink()
    calls: list = []
    monkeypatch.setattr(mod, "run", _make_fake_run(repo, calls=calls))

    assert mod.main([]) == 0

    assert calls == []  # no pkl invoked
    assert (repo / "app" / "generated" / "manifest.json").read_text() == STALE_MANIFEST


def test_pkl_project_without_app_pkl_is_reported_not_skipped(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A Pkl project with no app.pkl is reported as an error (FND-5565), but
    app-level pre-test regeneration still never fails the job: tests run
    against the committed manifest, as before."""
    (repo / "contract" / "app.pkl").unlink()
    calls: list = []
    monkeypatch.setattr(mod, "run", _make_fake_run(repo, calls=calls))

    assert mod.main([]) == 0

    assert calls == []  # no pkl invoked
    assert (repo / "app" / "generated" / "manifest.json").read_text() == STALE_MANIFEST
    out = capsys.readouterr().out
    assert "::error::contract/ is a Pkl project but has no app.pkl" in out
    assert "Committed contract artifacts left unchanged" in out


def test_pkl_project_without_app_pkl_fails_sdk_level(
    repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    (repo / "contract" / "app.pkl").unlink()
    toolkit = _sdk_toolkit(tmp_path)
    monkeypatch.setattr(mod, "run", _make_fake_run(repo))

    assert mod.main(["--sdk-toolkit-src", str(toolkit)]) == 1
    assert "produced no usable contract artifacts" in capsys.readouterr().out


def test_app_level_regenerates_in_place_without_resolve(repo, monkeypatch):
    calls: list = []
    monkeypatch.setattr(mod, "run", _make_fake_run(repo, calls=calls))

    assert mod.main([]) == 0

    # Fresh manifest written in place; no `pkl project resolve` in app-level mode.
    assert (repo / "app" / "generated" / "manifest.json").read_text() == FRESH_MANIFEST
    assert not any(c[1:3] == ["project", "resolve"] for c in calls)
    assert any(c[1] == "eval" for c in calls)


def test_app_level_eval_failure_warns_not_fatal(repo, monkeypatch, capsys):
    monkeypatch.setattr(mod, "run", _make_fake_run(repo, eval_rc=1))

    assert mod.main([]) == 0  # never fatal in app-level mode

    # Committed manifest left untouched (no half-regenerated state).
    assert (repo / "app" / "generated" / "manifest.json").read_text() == STALE_MANIFEST
    assert "::warning::pkl eval failed" in capsys.readouterr().out


def test_app_level_drift_warns_when_stale(repo, monkeypatch, capsys):
    # eval produces output different from the committed manifest -> drift.
    monkeypatch.setattr(mod, "run", _make_fake_run(repo))

    assert mod.main(["--check-drift", "true"]) == 0

    out = capsys.readouterr().out
    assert "::warning::Committed contract artifacts are stale" in out
    assert "app/generated" in out


def test_app_level_no_drift_when_fresh(repo, monkeypatch, capsys):
    # eval reproduces exactly the committed manifest -> no drift warning.
    monkeypatch.setattr(mod, "run", _make_fake_run(repo, fresh_manifest=STALE_MANIFEST))

    assert mod.main(["--check-drift", "true"]) == 0

    out = capsys.readouterr().out
    assert "::warning::Committed contract artifacts are stale" not in out
    assert "up to date" in out


def test_app_owned_files_beside_caller_nodes_are_not_drift(repo, monkeypatch, capsys):
    """FND-3563: only caller nodes under `contract/generated/` are generated, so
    an app-owned file there, edited or new, is not drift."""
    callers = repo / "contract" / "generated"
    callers.mkdir(parents=True)
    (callers / "notes.md").write_text("v1\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "app notes")
    (callers / "notes.md").write_text("v2\n")
    (callers / "helper.pkl").write_text("new\n")
    monkeypatch.setattr(mod, "run", _make_fake_run(repo, fresh_manifest=STALE_MANIFEST))

    assert mod.main(["--check-drift", "true"]) == 0

    out = capsys.readouterr().out
    assert "::warning::Committed contract artifacts are stale" not in out


def test_sdk_level_overrides_toolkit_and_resolves(repo, monkeypatch, tmp_path, capsys):
    toolkit = tmp_path / "sdk" / "contract-toolkit" / "src"
    toolkit.mkdir(parents=True)
    (toolkit / "PklProject").write_text('amends "pkl:Project"\n')
    calls: list = []
    monkeypatch.setattr(mod, "run", _make_fake_run(repo, calls=calls))

    assert mod.main(["--sdk-toolkit-src", str(toolkit)]) == 0

    # PklProject now points the dependency at the local toolkit checkout.
    pkl_project = (repo / "contract" / "PklProject").read_text()
    assert f'import("{toolkit.resolve()}/PklProject")' in pkl_project
    assert "package://" not in pkl_project
    # Lock re-resolved (override changed the dependency) and eval ran.
    assert any(c[1:3] == ["project", "resolve"] for c in calls)
    assert any(c[1] == "eval" for c in calls)
    # Drift is expected with the PR toolkit, so it is NOT checked.
    assert (
        "::warning::Committed contract artifacts are stale"
        not in capsys.readouterr().out
    )


def test_sdk_level_eval_failure_is_fatal(repo, monkeypatch, tmp_path, capsys):
    toolkit = tmp_path / "sdk" / "contract-toolkit" / "src"
    toolkit.mkdir(parents=True)
    (toolkit / "PklProject").write_text('amends "pkl:Project"\n')
    monkeypatch.setattr(mod, "run", _make_fake_run(repo, eval_rc=1))

    assert mod.main(["--sdk-toolkit-src", str(toolkit)]) == 1
    assert "::error::pkl eval failed" in capsys.readouterr().out


def test_sdk_level_no_toolkit_entry_is_fatal(repo, monkeypatch, tmp_path):
    (repo / "contract" / "PklProject").write_text('amends "pkl:Project"\n')
    toolkit = tmp_path / "sdk" / "contract-toolkit" / "src"
    toolkit.mkdir(parents=True)
    monkeypatch.setattr(mod, "run", _make_fake_run(repo))

    with pytest.raises(SystemExit):
        mod.main(["--sdk-toolkit-src", str(toolkit)])


def test_stale_residue_removed_on_regeneration(repo, monkeypatch):
    """Files the new contract/toolkit no longer emits must not linger: a
    removed entrypoint's manifest would otherwise be baked into the image and
    served as if current (mirrors regenerate-all.sh's rm-before-eval)."""
    residue = repo / "app" / "generated" / "old-ep" / "manifest.json"
    residue.parent.mkdir()
    residue.write_text("{}\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "residue")
    monkeypatch.setattr(mod, "run", _make_fake_run(repo))

    assert mod.main([]) == 0

    assert not residue.exists()
    assert (repo / "app" / "generated" / "manifest.json").read_text() == FRESH_MANIFEST


def test_app_level_empty_eval_output_leaves_committed(repo, monkeypatch, capsys):
    """Eval 'succeeding' without emitting anything must leave the committed
    artifacts alone — no manifest at all is strictly worse than a stale one.
    Eval runs into a temp dir, so 'leave alone' needs no restore step."""
    monkeypatch.setattr(mod, "run", _make_fake_run(repo, emit_output=False))

    assert mod.main([]) == 0

    assert (repo / "app" / "generated" / "manifest.json").read_text() == STALE_MANIFEST
    out = capsys.readouterr().out
    assert "::warning::pkl eval produced no generated contract artifacts" in out
    assert "::warning::Committed contract artifacts left unchanged" in out


def test_sdk_level_empty_eval_output_is_fatal(repo, monkeypatch, tmp_path, capsys):
    toolkit = tmp_path / "sdk" / "contract-toolkit" / "src"
    toolkit.mkdir(parents=True)
    (toolkit / "PklProject").write_text('amends "pkl:Project"\n')
    monkeypatch.setattr(mod, "run", _make_fake_run(repo, emit_output=False))

    assert mod.main(["--sdk-toolkit-src", str(toolkit)]) == 1
    assert "::error::pkl eval" in capsys.readouterr().out


def _commit_root_yamls(repo: Path) -> tuple[str, str]:
    """Commit root atlan.yaml/app.yaml (which the fixture omits) — mirrors a
    connector whose contract eval does not emit the root YAMLs. Returns their
    committed contents."""
    atlan_yaml = "version: 1\nname: metabase\n"
    app_yaml = "app: metabase\n"
    (repo / "atlan.yaml").write_text(atlan_yaml)
    (repo / "app.yaml").write_text(app_yaml)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "root yamls")
    return atlan_yaml, app_yaml


def test_app_level_keeps_root_yaml_when_not_reemitted(repo, monkeypatch, capsys):
    """Eval emits app/generated but not the committed root atlan.yaml/app.yaml:
    those must be left in place, not deleted (a later sdr-e2e step hard-errors on
    a missing root app.yaml). Temp-dir eval gives this for free — the warning is
    still emitted so the human knows the contract stopped emitting them."""
    atlan_yaml, app_yaml = _commit_root_yamls(repo)
    monkeypatch.setattr(mod, "run", _make_fake_run(repo))

    assert mod.main([]) == 0

    # app/generated regenerated, root YAMLs still at their committed content.
    assert (repo / "app" / "generated" / "manifest.json").read_text() == FRESH_MANIFEST
    assert (repo / "atlan.yaml").read_text() == atlan_yaml
    assert (repo / "app.yaml").read_text() == app_yaml
    out = capsys.readouterr().out
    assert "::warning::pkl eval did not re-emit" in out
    assert "atlan.yaml" in out and "app.yaml" in out


def test_sdk_level_missing_root_yaml_is_fatal(repo, monkeypatch, tmp_path, capsys):
    """SDK-level: a committed root YAML the toolkit under test does not emit is
    fatal, same policy split as the empty-output case."""
    _commit_root_yamls(repo)
    toolkit = tmp_path / "sdk" / "contract-toolkit" / "src"
    toolkit.mkdir(parents=True)
    (toolkit / "PklProject").write_text('amends "pkl:Project"\n')
    monkeypatch.setattr(mod, "run", _make_fake_run(repo))

    assert mod.main(["--sdk-toolkit-src", str(toolkit)]) == 1
    out = capsys.readouterr().out
    assert "::error::pkl eval with the SDK PR's contract-toolkit did not" in out


def test_sdk_level_opted_out_root_yamls_are_not_findings(
    repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """FND-1723: an app that sets `emitAtlanYaml`/`emitAppYaml` to false is
    using documented toolkit surface, so a committed copy of either file is
    hand-maintained — not an artifact the toolkit under test lost. Before the
    fix this was a hard error, and since SDK-level mode is switched on by the
    same input that pins the SDK, such an app could not be dispatched at all."""
    _commit_root_yamls(repo)
    toolkit = _sdk_toolkit(tmp_path)
    monkeypatch.setattr(mod, "run", _make_fake_run(repo))
    capture = _make_fake_capture({"emitAtlanYaml": "false", "emitAppYaml": "false"})
    monkeypatch.setattr(mod, "run_capture", capture)

    assert mod.main(["--sdk-toolkit-src", str(toolkit)]) == 0

    out = capsys.readouterr().out
    assert "::error::" not in out
    assert "atlan.yaml not emitted because this contract sets emitAtlanYaml" in out
    assert "app.yaml not emitted because this contract sets emitAppYaml" in out
    assert _probed_flags(capture) == ["emitAppYaml", "emitAtlanYaml"]


def test_emit_flag_probe_uses_the_contract_project_dir(
    repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The probe must read the flag off the same project — hence, in SDK-level
    mode, the same *overridden* toolkit — that produced the output being
    judged. A probe against anything else could answer for a different toolkit
    version than the one under test."""
    _commit_root_yamls(repo)
    toolkit = _sdk_toolkit(tmp_path)
    monkeypatch.setattr(mod, "run", _make_fake_run(repo))
    capture = _make_fake_capture({"emitAtlanYaml": "false", "emitAppYaml": "false"})
    monkeypatch.setattr(mod, "run_capture", capture)

    assert mod.main(["--sdk-toolkit-src", str(toolkit)]) == 0

    for cmd in capture.cmds:
        assert cmd[:2] == ["pkl", "eval"]
        assert cmd[cmd.index("--project-dir") + 1] == "contract"
        assert cmd[-1] == str(Path("contract") / "app.pkl")


def test_sdk_level_opted_in_root_yaml_still_fatal_beside_an_opted_out_one(
    repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """One flag each way: atlan.yaml is opted out, app.yaml is opted in and not
    emitted. The regression the check exists for is still caught, and only the
    opted-in file is named in the error."""
    _commit_root_yamls(repo)
    toolkit = _sdk_toolkit(tmp_path)
    monkeypatch.setattr(mod, "run", _make_fake_run(repo))
    monkeypatch.setattr(
        mod, "run_capture", _make_fake_capture({"emitAtlanYaml": "false"})
    )

    assert mod.main(["--sdk-toolkit-src", str(toolkit)]) == 1

    out = capsys.readouterr().out
    error = next(ln for ln in out.splitlines() if ln.startswith("::error::"))
    assert "app.yaml" in error
    assert "atlan.yaml" not in error


def test_app_level_opted_out_root_yaml_drops_the_warning(repo, monkeypatch, capsys):
    """App-level mode was only ever informational, but the message was still
    wrong — it claimed the toolkit stopped producing a file the app never asked
    it to produce."""
    _commit_root_yamls(repo)
    monkeypatch.setattr(mod, "run", _make_fake_run(repo))
    monkeypatch.setattr(
        mod,
        "run_capture",
        _make_fake_capture({"emitAtlanYaml": "false", "emitAppYaml": "false"}),
    )

    assert mod.main([]) == 0

    out = capsys.readouterr().out
    assert "::warning::pkl eval did not re-emit" not in out
    assert "hand-maintained" in out


def test_emit_flag_probe_failure_keeps_the_finding(repo, monkeypatch, tmp_path, capsys):
    """A toolkit without the property makes `pkl eval -x` exit
    non-zero. That must read as "not opted out" so the probe can only ever
    withdraw a finding an app explicitly asked for, never manufacture a green."""
    _commit_root_yamls(repo)
    toolkit = _sdk_toolkit(tmp_path)
    monkeypatch.setattr(mod, "run", _make_fake_run(repo))
    monkeypatch.setattr(
        mod,
        "run_capture",
        _make_fake_capture({"emitAtlanYaml": "false", "emitAppYaml": "false"}, rc=1),
    )

    assert mod.main(["--sdk-toolkit-src", str(toolkit)]) == 1
    assert "::error::pkl eval with the SDK PR's contract-toolkit did not" in (
        capsys.readouterr().out
    )


def test_emit_flags_not_probed_when_every_root_yaml_is_accounted_for(
    repo, monkeypatch, tmp_path
):
    """The probe costs two extra `pkl eval` runs, so it only runs when there is
    something to explain — the fixture commits no root YAMLs, so nothing is."""
    toolkit = _sdk_toolkit(tmp_path)
    monkeypatch.setattr(mod, "run", _make_fake_run(repo))
    capture = _make_fake_capture()
    monkeypatch.setattr(mod, "run_capture", capture)

    assert mod.main(["--sdk-toolkit-src", str(toolkit)]) == 0

    assert capture.cmds == []


def test_drift_warns_on_newly_emitted_untracked_file(repo, monkeypatch, capsys):
    """A file the contract newly emits (untracked, invisible to `git diff`)
    must still count as drift — `git status --porcelain` sees it."""
    real_fake = _make_fake_run(repo)

    def fake_run(cmd, *, check=False):
        result = real_fake(cmd, check=check)
        if cmd[0] == "pkl" and cmd[1] == "eval":
            extra = repo / "app" / "generated" / "new-ep" / "manifest.json"
            extra.parent.mkdir(exist_ok=True)
            extra.write_text("{}\n")
        return result

    monkeypatch.setattr(mod, "run", fake_run)

    assert mod.main(["--check-drift", "true"]) == 0

    out = capsys.readouterr().out
    assert "::warning::Committed contract artifacts are stale" in out


# ── formatting-insensitive drift (FND-1777) ──────────────────────────────────
#
# The image-build path has no uv/ruff, so generated *.py land unformatted and
# read as drift against a tree the app's pre-commit formatted. That false
# positive used to buy check-drift: "false" on the one path that bakes
# app/generated/ into the shipped image. Drop only the class formatting can
# fabricate — a content change to a generated *.py — and keep the rest.


def _fake_run_emitting_py(repo: Path, py_source: str, *, manifest: str):
    """`_make_fake_run`, but the eval's generated `_input.py` gets `py_source`."""
    inner = _make_fake_run(repo, fresh_manifest=manifest)

    def fake_run(cmd, *, check=False):
        result = inner(cmd, check=check)
        if cmd[0] == "pkl" and cmd[1] == "eval":
            out = Path(cmd[cmd.index("-m") + 1]) / "app" / "generated"
            (out / "_input.py").write_text(py_source)
        return result

    return fake_run


def test_drift_ignores_generated_py_content_when_formatting_skipped(
    repo, monkeypatch, capsys
):
    monkeypatch.setattr(shutil, "which", lambda name: None)  # no uvx, no ruff
    monkeypatch.setattr(
        mod,
        "run",
        _fake_run_emitting_py(repo, "import   os\n", manifest=STALE_MANIFEST),
    )

    assert mod.main(["--check-drift", "true"]) == 0

    out = capsys.readouterr().out
    assert "::warning::Committed contract artifacts are stale" not in out
    assert "generated-Python formatting was skipped" in out
    assert "up to date" in out


def test_drift_reports_generated_py_content_when_formatting_ran(
    repo, monkeypatch, capsys
):
    """Same difference, with ruff available: nothing is suppressed."""
    monkeypatch.setattr(shutil, "which", lambda name: "/usr/bin/uvx")
    monkeypatch.setattr(
        mod,
        "run",
        _fake_run_emitting_py(repo, "import   os\n", manifest=STALE_MANIFEST),
    )

    assert mod.main(["--check-drift", "true"]) == 0

    assert (
        "::warning::Committed contract artifacts are stale" in capsys.readouterr().out
    )


def test_drift_reports_manifest_when_formatting_skipped(repo, monkeypatch, capsys):
    """The signal that was missing on the image-build path: a stale manifest.json
    (what a dropped post-processing step produces) is reported even with no ruff."""
    monkeypatch.setattr(shutil, "which", lambda name: None)
    monkeypatch.setattr(
        mod,
        "run",
        _fake_run_emitting_py(repo, "import   os\n", manifest=FRESH_MANIFEST),
    )

    assert mod.main(["--check-drift", "true"]) == 0

    out = capsys.readouterr().out
    assert "::warning::Committed contract artifacts are stale" in out
    assert "app/generated" in out


def test_drift_reports_new_generated_py_when_formatting_skipped(
    repo, monkeypatch, capsys
):
    """Formatting rewrites existing files; it cannot create one. A newly emitted
    *.py is real drift on every path."""
    monkeypatch.setattr(shutil, "which", lambda name: None)
    inner = _make_fake_run(repo, fresh_manifest=STALE_MANIFEST)

    def fake_run(cmd, *, check=False):
        result = inner(cmd, check=check)
        if cmd[0] == "pkl" and cmd[1] == "eval":
            out = Path(cmd[cmd.index("-m") + 1]) / "app" / "generated"
            (out / "_e2e_base.py").write_text("import os\n")
        return result

    monkeypatch.setattr(mod, "run", fake_run)

    assert mod.main(["--check-drift", "true"]) == 0

    assert (
        "::warning::Committed contract artifacts are stale" in capsys.readouterr().out
    )


def test_drift_reports_deleted_generated_py_when_formatting_skipped(
    repo, monkeypatch, capsys
):
    """A generated *.py the contract stopped emitting is a deletion, which
    formatting also cannot produce."""
    monkeypatch.setattr(shutil, "which", lambda name: None)
    inner = _make_fake_run(repo, fresh_manifest=STALE_MANIFEST)

    def fake_run(cmd, *, check=False):
        result = inner(cmd, check=check)
        if cmd[0] == "pkl" and cmd[1] == "eval":
            (
                Path(cmd[cmd.index("-m") + 1]) / "app" / "generated" / "_input.py"
            ).unlink()
        return result

    monkeypatch.setattr(mod, "run", fake_run)

    assert mod.main(["--check-drift", "true"]) == 0

    assert (
        "::warning::Committed contract artifacts are stale" in capsys.readouterr().out
    )


def test_format_generated_reports_whether_it_formatted(tmp_path, monkeypatch):
    """`warn_on_drift` keys its narrowing off this return value, so it has to
    distinguish "skipped" from "nothing to do"."""
    gen = tmp_path / "app" / "generated"
    gen.mkdir(parents=True)
    (gen / "_input.py").write_text("import os\n")
    monkeypatch.setattr(mod, "run", lambda cmd, check=False: None)

    monkeypatch.setattr(shutil, "which", lambda name: None)
    assert mod._format_generated(tmp_path) is False

    monkeypatch.setattr(shutil, "which", lambda name: "/usr/bin/uvx")
    assert mod._format_generated(tmp_path) is True

    # No generated Python at all: formatting is vacuously complete, so drift
    # must NOT be narrowed.
    (gen / "_input.py").unlink()
    monkeypatch.setattr(shutil, "which", lambda name: None)
    assert mod._format_generated(tmp_path) is True


def test_override_toolkit_rewrites_block_form(tmp_path):
    pkl_project = tmp_path / "PklProject"
    pkl_project.write_text(REMOTE_PKLPROJECT)
    toolkit = tmp_path / "toolkit-src"
    toolkit.mkdir()

    mod.override_toolkit(str(tmp_path), str(toolkit))

    text = pkl_project.read_text()
    assert (
        f'["app-contract-toolkit"] = import("{toolkit.resolve()}/PklProject")' in text
    )
    assert "uri =" not in text


def test_resolve_failure_is_fatal(repo, monkeypatch, tmp_path):
    toolkit = tmp_path / "sdk" / "contract-toolkit" / "src"
    toolkit.mkdir(parents=True)
    (toolkit / "PklProject").write_text('amends "pkl:Project"\n')

    def fake_run(cmd, *, check=False):
        if cmd[0] == "pkl" and cmd[1:3] == ["project", "resolve"]:
            if check:
                raise subprocess.CalledProcessError(1, cmd)
            return types.SimpleNamespace(returncode=1)
        return subprocess.run(cmd, check=check, text=True, capture_output=True)

    monkeypatch.setattr(mod, "run", fake_run)

    with pytest.raises(subprocess.CalledProcessError):
        mod.main(["--sdk-toolkit-src", str(toolkit)])


def test_format_generated_covers_all_py(tmp_path, monkeypatch):
    """`_format_generated` must ruff-format every generated *.py (not just
    _input.py) so none lands unformatted and trips the consumer's pre-commit."""
    gen = tmp_path / "app" / "generated"
    nested = gen / "crawler"
    nested.mkdir(parents=True)
    (gen / "_input.py").write_text("import os\n")
    (gen / "_e2e_base.py").write_text("import os\n")
    (nested / "_e2e_substitutions.py").write_text("import os\n")

    formatted: list[str] = []

    def spy_run(cmd, *, check=False):
        if cmd[:2] == UVX_RUFF and cmd[2] == "format":
            formatted.extend(a for a in cmd[3:] if not a.startswith("-"))
        return types.SimpleNamespace(returncode=0)

    monkeypatch.setattr(shutil, "which", lambda name: "/usr/bin/uvx")
    monkeypatch.setattr(mod, "run", spy_run)
    mod._format_generated(tmp_path)

    assert {Path(p).name for p in formatted} == {
        "_input.py",
        "_e2e_base.py",
        "_e2e_substitutions.py",
    }


def test_post_generate_hook_leaves_committed_artifacts(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """FND-6586: a contract/post-generate.sh is an error, never run, so tests run
    against the committed manifest rather than output the app's own generate
    task would not produce."""
    committed = {
        p.relative_to(repo).as_posix(): p.read_bytes()
        for p in (repo / "app" / "generated").rglob("*")
        if p.is_file()
    }
    (repo / "contract" / "post-generate.sh").write_text("exit 4\n")
    monkeypatch.setattr(mod, "run", _make_fake_run(repo))

    assert mod.main(["--check-drift", "false"]) == 0

    after = {
        p.relative_to(repo).as_posix(): p.read_bytes()
        for p in (repo / "app" / "generated").rglob("*")
        if p.is_file()
    }
    assert after == committed
    out = capsys.readouterr().out
    assert "::error title=post-generate.sh is not supported::" in out
    assert "Nothing was regenerated" in out
