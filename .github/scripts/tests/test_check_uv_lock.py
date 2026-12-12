"""The lock check rejects a refused Renovate lock (FND-3328, FND-3404).

It runs in two required jobs: checks-reusable.yaml's Pre-commit and
conformance-reusable.yaml's Conformance Gate, the one context every repo
requires.

Red-green against the real `uv` and the real refusal writer
(`renovate_uv_lock_bounded.withhold`), so a change to either the tripwire's
shape or uv's validation shows up here rather than as a refused lock PR that
auto-merges.
"""

from __future__ import annotations

import shutil
import subprocess
from collections.abc import Sequence
from pathlib import Path

import check_uv_lock
import pytest
import renovate_uv_lock_bounded as bounded
import yaml

REPO_ROOT = Path(__file__).resolve().parents[3]
UV = shutil.which("uv")
needs_uv = pytest.mark.skipif(UV is None, reason="uv not on PATH")

PYPROJECT = """\
[project]
name = "lock-check-demo"
version = "0.1.0"
requires-python = ">=3.11"
dependencies = []
"""


def _project(tmp_path: Path) -> Path:
    (tmp_path / "pyproject.toml").write_text(PYPROJECT)
    subprocess.run(["uv", "lock", "-q"], cwd=tmp_path, check=True)
    return tmp_path


def _uv_in(root: Path):
    def run(cmd: Sequence[str]) -> int:
        return subprocess.run(list(cmd), cwd=root, check=False).returncode

    return run


def _changed(cmd: Sequence[str]) -> int:
    # fetch ok, diff says "differs"
    return 1 if cmd[:2] == ["git", "diff"] else 0


@needs_uv
def test_valid_lock_passes(tmp_path: Path) -> None:
    root = _project(tmp_path)
    assert check_uv_lock.main(root, {"BASE_SHA": ""}, _uv_in(root), _changed) == 0


@needs_uv
@pytest.mark.parametrize(
    "reason", [bounded.REFUSAL_WINDOW_EMPTY, bounded.REFUSAL_ROLLBACK]
)
def test_refused_lock_fails(tmp_path: Path, reason: str) -> None:
    root = _project(tmp_path)
    lock = root / "uv.lock"
    assert bounded.withhold(lock, lock.read_text(), "P7D", reason=reason)
    assert "[options]" in lock.read_text()
    assert check_uv_lock.main(root, {"BASE_SHA": "abc"}, _uv_in(root), _changed) == 1


def _member(root: Path, name: str, version: str, deps: str = "") -> None:
    (root / name).mkdir()
    (root / name / "pyproject.toml").write_text(
        f'[project]\nname = "{name}"\nversion = "{version}"\n'
        f'requires-python = ">=3.11"\ndependencies = [{deps}]\n'
    )


@needs_uv
def test_an_unresolvable_pyproject_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]
) -> None:
    """The shape that reddened ~15 SDK Gate jobs per Renovate rebase (FND-4240):
    a bumped range in pyproject.toml that nothing can satisfy. Local path
    packages, so the resolver conflict needs no index."""
    root = _project(tmp_path)
    _member(root, "dep-a", "1.0.0", '"dep-b>=2"')
    _member(root, "dep-b", "1.0.0")
    (root / "pyproject.toml").write_text(
        PYPROJECT.replace("dependencies = []", 'dependencies = ["dep-a", "dep-b"]')
        + '\n[tool.uv.sources]\ndep-a = { path = "dep-a" }\ndep-b = { path = "dep-b" }\n'
    )
    monkeypatch.setenv("UV_OFFLINE", "1")

    assert check_uv_lock.main(root, {"BASE_SHA": "abc"}, _uv_in(root), _changed) == 1
    out, err = capfd.readouterr()
    assert "No solution found" in err
    assert "cannot be satisfied" in out


def test_no_lock_passes_without_running_uv(tmp_path: Path) -> None:
    def run(cmd: Sequence[str]) -> int:
        raise AssertionError("uv must not run")

    assert check_uv_lock.main(tmp_path, {}, run, _changed) == 0


def test_unchanged_lock_is_not_rechecked(tmp_path: Path) -> None:
    (tmp_path / "uv.lock").write_text("version = 1\n")

    def run(cmd: Sequence[str]) -> int:
        raise AssertionError("uv must not run on an unchanged lock")

    assert check_uv_lock.main(tmp_path, {"BASE_SHA": "abc"}, run, lambda cmd: 0) == 0


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=cwd, check=True, capture_output=True, text=True
    ).stdout.strip()


@pytest.mark.parametrize(
    ("path", "changed"),
    [
        ("pyproject.toml", True),
        ("packages/member/pyproject.toml", True),
        ("app/main.py", False),
    ],
)
def test_a_manifest_change_counts_as_a_lock_change(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, path: str, changed: bool
) -> None:
    """A dependency added to pyproject.toml without relocking leaves uv.lock
    byte-identical, and is exactly what `uv lock --check` exists to catch."""
    _git(tmp_path, "init", "-q", "-b", "main")
    _git(tmp_path, "config", "user.email", "ci@example.com")
    _git(tmp_path, "config", "user.name", "ci")
    files = [
        "uv.lock",
        "pyproject.toml",
        "packages/member/pyproject.toml",
        "app/main.py",
    ]
    for name in files:
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text("a\n")
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-q", "-m", "base")
    base = _git(tmp_path, "rev-parse", "HEAD")
    (tmp_path / path).write_text("b\n")
    _git(tmp_path, "commit", "-q", "-am", "pr")
    monkeypatch.chdir(tmp_path)

    def quiet(cmd: Sequence[str]) -> int:
        if cmd[1] == "fetch":
            return 0
        return subprocess.run(list(cmd), check=False).returncode

    assert check_uv_lock.lock_changed(base, quiet) is changed


def test_a_stalled_git_reads_as_a_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    def stall(*_a, **_k):
        raise subprocess.TimeoutExpired(["git", "fetch"], check_uv_lock.FETCH_TIMEOUT_S)

    monkeypatch.setattr(check_uv_lock.subprocess, "run", stall)
    assert check_uv_lock._quiet(["git", "fetch", "origin", "abc"]) != 0
    assert check_uv_lock.lock_changed("abc") is True


@pytest.mark.parametrize(
    ("base", "present", "fetch", "diff", "changed"),
    [
        ("", 0, 0, 0, True),  # no base: check
        ("abc", 1, 128, 0, True),  # missing, fetch failed: check
        ("abc", 1, 0, 128, True),  # diff errored: check
        ("abc", 1, 0, 1, True),
        ("abc", 1, 0, 0, False),
        ("abc", 0, 128, 0, False),  # already present: no fetch to fail
        ("abc", 0, 0, 128, True),
    ],
)
def test_lock_changed_fails_towards_checking(
    base: str, present: int, fetch: int, diff: int, changed: bool
) -> None:
    codes = {"cat-file": present, "fetch": fetch, "diff": diff}

    def quiet(cmd: Sequence[str]) -> int:
        return codes[cmd[1]]

    assert check_uv_lock.lock_changed(base, quiet, lambda: True) is changed


def test_pre_commit_job_runs_the_lock_check_on_every_pr() -> None:
    workflow = yaml.safe_load(
        (REPO_ROOT / ".github/workflows/checks-reusable.yaml").read_text()
    )
    job = workflow["jobs"]["pre-commit"]
    assert job["name"] == "Pre-commit"
    (step,) = [s for s in job["steps"] if "check_uv_lock.py" in str(s.get("run", ""))]
    assert "if" not in step
    assert step["env"]["BASE_SHA"] == (
        "${{ github.event.pull_request.base.sha || github.event.merge_group.base_sha }}"
    )


def test_conformance_gate_runs_the_lock_check_on_every_pr() -> None:
    """`suite / Conformance Gate` is required in every repo; `pre-commit /
    Pre-commit` is not (FND-3404). Same script, same base-diff env, no
    condition, and the fetched copy is gone before any series walks the tree."""
    workflow = yaml.safe_load(
        (REPO_ROOT / ".github/workflows/conformance-reusable.yaml").read_text()
    )
    job = workflow["jobs"]["suite"]
    assert job["name"] == "Conformance Gate"
    steps = job["steps"]
    names = [s.get("name") for s in steps]

    fetch = steps[names.index("Fetch check_uv_lock.py from SDK")]
    # git_auth.py too: the check runs through it (FND-4740). And the D
    # series' apt install script, kept past the cleanup (FND-4908).
    assert fetch["with"]["sparse-checkout"].split() == [
        ".github/scripts/check_uv_lock.py",
        ".github/scripts/git_auth.py",
        ".github/scripts/install_apt_packages.py",
    ]
    assert fetch["with"]["ref"] == "${{ job.workflow_sha }}"
    assert fetch["with"]["path"] == ".sdk-lock-check"

    (check_at,) = [
        i for i, s in enumerate(steps) if "check_uv_lock.py" in str(s.get("run", ""))
    ]
    check = steps[check_at]
    assert "if" not in check
    # Through git_auth.py, which hands a private-git-deps token to the check
    # alone and runs it unchanged without one (FND-4740).
    assert check["run"] == (
        "python3 .sdk-lock-check/.github/scripts/git_auth.py run -- "
        "python3 .sdk-lock-check/.github/scripts/check_uv_lock.py"
    )
    assert check["env"]["BASE_SHA"] == (
        "${{ github.event.pull_request.base.sha || github.event.merge_group.base_sha }}"
    )

    remove_at = names.index("Remove the fetched SDK script")
    assert steps[remove_at]["run"] == "rm -rf .sdk-lock-check"
    assert steps[remove_at]["if"] == "!cancelled()"
    first_series = min(
        i
        for i, s in enumerate(steps)
        if s.get("uses") == "./.github/actions/run-conformance-detect"
    )
    assert names.index("Mint read-only token for private git dependencies") < check_at
    assert check_at < remove_at < first_series


def test_sdk_gate_detection_fails_on_an_unresolvable_lock() -> None:
    """FND-4240: the check sits in `changes`, which every area needs, so a lock
    that cannot resolve fails one job and skips the whole matrix instead of
    failing every leg's `setup-deps` on the same resolver error."""
    workflow = yaml.safe_load(
        (REPO_ROOT / ".github/workflows/sdk-gate.yaml").read_text()
    )
    jobs = workflow["jobs"]
    steps = jobs["changes"]["steps"]
    (check_at,) = [
        i for i, s in enumerate(steps) if "check_uv_lock.py" in str(s.get("run", ""))
    ]
    check = steps[check_at]
    assert "if" not in check
    assert check["run"] == "python3 .github/scripts/check_uv_lock.py"
    assert check["env"]["BASE_SHA"] == (
        "${{ github.event.pull_request.base.sha || github.event.merge_group.base_sha }}"
    )
    setup_uv = [
        i
        for i, s in enumerate(steps)
        if str(s.get("uses", "")).startswith("astral-sh/setup-uv@")
    ]
    assert setup_uv and setup_uv[0] < check_at
    assert "continue-on-error" not in check
    # The PR-wide checks (FND-5739) run whatever changed, so they do not wait
    # on detection; the gate still fails closed when detection fails.
    # test_required_contexts.py holds them to that.
    pr_wide = ("symbol-removal-check", "scripts-tests", "dco")
    areas = [name for name in jobs if name not in ("changes", "gate", *pr_wide)]
    assert areas
    for name in areas:
        needs = jobs[name]["needs"]
        assert needs == "changes" or "changes" in needs, name
