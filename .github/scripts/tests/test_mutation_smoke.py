"""Tests for mutation_smoke.py (FND-5484).

The runner is stubbed through its one seam (``runner``) for the verdict and
restore logic; one end-to-end case runs real pytest in a throwaway repo. The
checked-in seams file is validated against the real tree here, so a refactor
that moves a seam fails on its own PR rather than on the next nightly run.
"""

from __future__ import annotations

import dataclasses
import json
import os
import signal
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path

import mutation_smoke
import pytest
from _workflows import REPO_ROOT, job, load_workflow, steps

#: The 16 mutations the FND-5484 audit saw survive. They must stay listed: a
#: survivor is fixed by strengthening a test, never by dropping its entry.
AUDIT_SURVIVORS = {
    "main-api-key",
    "main-tls-enabled",
    "main-tls-domain",
    "main-namespace",
    "main-data-converter",
    "aws-rds-token-host-user-swapped",
    "aws-iam-user-keys-dropped",
    "sql-iam-user-port-default",
    "task-heartbeat-timeout",
    "task-summary",
    "activity-stall-redaction",
    "activity-eviction-redaction",
    "activity-record-skipped-redaction",
    "activity-unwritable-oserror-redaction",
    "handler-start-memo",
    "backend-start-retry-policy",
}

SOURCE = "def flag():\n    return True\n"
KILLER = "class TestFlag:\n    def test_flag(self):\n        pass\n"


def _entry(**overrides: object) -> dict[str, object]:
    entry: dict[str, object] = {
        "id": "flag-false",
        "file": "pkg/mod.py",
        "old": "return True",
        "new": "return False",
        "tests": ["tests"],
        "killed_by": ["tests/test_mod.py::TestFlag::test_flag"],
        "why": "flag() must be True",
    }
    entry.update(overrides)
    return entry


def _write_seams(path: Path, entries: list[dict[str, object]], **top: object) -> Path:
    doc: dict[str, object] = {
        "pytest_args": ["-q", "-p", "no:cacheprovider"],
        "timeout_seconds": 60,
        "mutations": entries,
    }
    doc.update(top)
    path.write_text(json.dumps(doc), encoding="utf-8")
    return path


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """A tiny tree with one module and one test directory."""
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "mod.py").write_text(SOURCE, encoding="utf-8")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_mod.py").write_text(KILLER, encoding="utf-8")
    return tmp_path


class FakeRunner:
    """Records each call and the source text it saw; returns scripted statuses."""

    def __init__(self, repo: Path, statuses: Sequence[int | None]) -> None:
        self.repo = repo
        self.statuses = list(statuses)
        self.seen: list[str] = []
        self.argvs: list[list[str]] = []

    def __call__(self, argv: Sequence[str], cwd: Path, timeout: int) -> int | None:
        self.argvs.append(list(argv))
        self.seen.append((self.repo / "pkg" / "mod.py").read_text(encoding="utf-8"))
        return self.statuses.pop(0)


# --- load_seams ---------------------------------------------------------


@pytest.mark.parametrize(
    ("top", "message"),
    [
        ({"pytest_args": "-q"}, "'pytest_args' must be a list"),
        ({"pytest_args": ["-q", "-x"]}, "must not stop early"),
        ({"pytest_args": ["--maxfail=1"]}, "must not stop early"),
        ({"timeout_seconds": 0}, "'timeout_seconds' must be a positive"),
        ({"timeout_seconds": True}, "'timeout_seconds' must be a positive"),
        ({"mutations": []}, "'mutations' must be a non-empty list"),
    ],
)
def test_load_seams_rejects_a_malformed_top_level(
    tmp_path: Path, top: dict[str, object], message: str
) -> None:
    path = _write_seams(tmp_path / "s.json", [_entry()], **top)
    with pytest.raises(mutation_smoke.StaleSeamsError, match=message):
        mutation_smoke.load_seams(path)


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"id": ""}, "'id' must be a non-empty string"),
        ({"old": ""}, "'old' must be a non-empty string"),
        ({"new": 3}, "'new' must be a string"),
        ({"tests": []}, "'tests' must be a non-empty list"),
        ({"tests": ["ok", ""]}, "'tests' must be a non-empty list"),
        ({"killed_by": []}, "'killed_by' must be a non-empty list"),
        ({"killed_by": "tests/t.py::test"}, "'killed_by' must be a non-empty list"),
        ({"occurrences": 0}, "'occurrences' must be a positive integer"),
        ({"occurrences": True}, "'occurrences' must be a positive integer"),
        ({"why": ""}, "'why' must be a non-empty string"),
    ],
)
def test_load_seams_rejects_a_malformed_entry(
    tmp_path: Path, overrides: dict[str, object], message: str
) -> None:
    path = _write_seams(tmp_path / "s.json", [_entry(**overrides)])
    with pytest.raises(mutation_smoke.StaleSeamsError, match=message):
        mutation_smoke.load_seams(path)


def test_load_seams_allows_an_empty_replacement(tmp_path: Path) -> None:
    seams = mutation_smoke.load_seams(
        _write_seams(tmp_path / "s.json", [_entry(new="")])
    )
    assert seams.mutations[0].new == ""
    assert seams.mutations[0].occurrences == 1


# --- check_seams --------------------------------------------------------


def _check(repo: Path, mutations: list[dict[str, object]]) -> list[str]:
    seams = mutation_smoke.load_seams(_write_seams(repo / "s.json", mutations))
    return mutation_smoke.check_seams(seams, repo)


def test_check_seams_passes_a_matching_entry(repo: Path) -> None:
    assert _check(repo, [_entry()]) == []


@pytest.mark.parametrize(
    "node",
    [
        "tests/test_mod.py::TestFlag::test_flag[case-1]",
        # A parameter ID holding "::" must not be split into a bogus class chain.
        "tests/test_mod.py::TestFlag::test_flag[group::case]",
    ],
)
def test_check_seams_rejects_a_parameter_case_killer(repo: Path, node: str) -> None:
    problems = _check(repo, [_entry(killed_by=[node])])
    assert len(problems) == 1
    assert "names a parameter case" in problems[0]


@pytest.mark.parametrize(
    ("helpers", "node", "fragment"),
    [
        (
            "class TestHelpers:\n    def helper(self):\n        pass\n",
            "tests/test_helpers.py::TestHelpers::helper",
            "helper is not a test* function",
        ),
        (
            "class Helpers:\n    def test_x(self):\n        pass\n",
            "tests/test_helpers.py::Helpers::test_x",
            "classes must be named Test*",
        ),
        (
            "class TestFlag:\n    pass\n",
            "tests/test_helpers.py::TestFlag",
            "TestFlag is not a test* function",
        ),
        (
            "def test_x():\n    pass\n",
            "tests/helpers.py::test_x",
            "is not a test_*.py or *_test.py file",
        ),
    ],
)
def test_check_seams_rejects_a_killer_pytest_does_not_collect(
    repo: Path, helpers: str, node: str, fragment: str
) -> None:
    name = node.split("::", 1)[0]
    (repo / name).write_text(helpers, encoding="utf-8")
    problems = _check(repo, [_entry(killed_by=[node])])
    assert len(problems) == 1
    assert "is not collected by pytest" in problems[0]
    assert fragment in problems[0]


def test_glob_drops_a_match_that_links_out_of_the_root(
    repo: Path, tmp_path_factory: pytest.TempPathFactory
) -> None:
    outside = tmp_path_factory.mktemp("outside") / "test_victim.py"
    outside.write_text(KILLER, encoding="utf-8")
    (repo / "tests" / "test_link.py").symlink_to(outside)
    assert mutation_smoke.expand_tests(["tests/test_*.py"], repo) == [
        "tests/test_mod.py"
    ]
    problems = _check(repo, [_entry(tests=["tests", "tests/test_l*.py"])])
    assert problems == ["flag-false: test glob tests/test_l*.py matches nothing"]


def test_glob_test_paths_cover_the_killer_and_expand_for_pytest(repo: Path) -> None:
    (repo / "tests" / "test_other.py").write_text("", encoding="utf-8")
    entry = _entry(tests=["tests/test_*.py"])
    assert _check(repo, [entry]) == []
    _, runner = _run(repo, [entry], [0, 1])
    assert runner.argvs[1][-2:] == ["tests/test_mod.py", "tests/test_other.py"]


@pytest.mark.parametrize(
    ("overrides", "fragment"),
    [
        ({"file": "pkg/gone.py"}, "pkg/gone.py does not exist"),
        ({"old": "return None"}, "found 0; the seam moved"),
        ({"occurrences": 2}, "expected 2 occurrence(s)"),
        ({"tests": ["tests/missing"]}, "test path tests/missing does not exist"),
        ({"tests": ["tests", "tests/nope_*.py"]}, "test glob tests/nope_*.py matches"),
        (
            {"killed_by": ["tests/test_mod.py::TestFlag::test_gone"]},
            "is not defined in tests/test_mod.py",
        ),
        (
            {"killed_by": ["tests/test_mod.py::test_flag"]},
            "is not defined in tests/test_mod.py",
        ),
        (
            {"killed_by": ["tests/test_gone.py::test_flag"]},
            "test_gone.py does not exist",
        ),
        ({"killed_by": ["tests/test_mod.py"]}, "must name a test"),
        (
            {"tests": ["pkg"], "killed_by": ["tests/test_mod.py::TestFlag::test_flag"]},
            "is not under the entry's test paths",
        ),
        ({"new": "return True"}, "'new' equals 'old'"),
    ],
)
def test_check_seams_reports_a_stale_entry(
    repo: Path, overrides: dict[str, object], fragment: str
) -> None:
    problems = _check(repo, [_entry(**overrides)])
    # Dropping the killer's directory from 'tests' also uncovers the killer.
    assert any(fragment in p for p in problems), problems


@pytest.mark.parametrize("field", ["file", "tests"])
def test_check_seams_refuses_a_path_outside_the_root(
    repo: Path, tmp_path_factory: pytest.TempPathFactory, field: str
) -> None:
    outside = tmp_path_factory.mktemp("outside") / "victim.py"
    outside.write_text(SOURCE, encoding="utf-8")
    for escape in (str(outside), os.path.relpath(outside, repo)):
        value: object = escape if field == "file" else [escape]
        problems = _check(repo, [_entry(**{field: value})])
        assert any("is outside" in p for p in problems), problems
    assert outside.read_text(encoding="utf-8") == SOURCE


def test_check_seams_refuses_a_symlink_that_leaves_the_root(
    repo: Path, tmp_path_factory: pytest.TempPathFactory
) -> None:
    outside = tmp_path_factory.mktemp("outside") / "victim.py"
    outside.write_text(SOURCE, encoding="utf-8")
    (repo / "pkg" / "link.py").symlink_to(outside)
    problems = _check(repo, [_entry(file="pkg/link.py")])
    assert len(problems) == 1
    assert "is outside" in problems[0]


def test_apply_and_run_refuses_a_path_outside_the_root(
    repo: Path, tmp_path_factory: pytest.TempPathFactory
) -> None:
    outside = tmp_path_factory.mktemp("outside") / "victim.py"
    outside.write_text(SOURCE, encoding="utf-8")
    seams = mutation_smoke.load_seams(
        _write_seams(repo / "s.json", [_entry(file=str(outside))])
    )
    runner = FakeRunner(repo, [1])
    with pytest.raises(mutation_smoke.StaleSeamsError, match="is outside"):
        mutation_smoke.apply_and_run(seams.mutations[0], seams, repo, runner)
    assert runner.argvs == []
    assert outside.read_text(encoding="utf-8") == SOURCE


def test_check_seams_reports_a_duplicate_id(repo: Path) -> None:
    assert _check(repo, [_entry(), _entry()]) == ["flag-false: duplicate id"]


# --- apply_and_run ------------------------------------------------------


def test_sigterm_during_a_mutation_restores_the_file(repo: Path) -> None:
    source = repo / "pkg" / "mod.py"
    os.utime(source, ns=(1_000_000_000_000_000_000, 1_000_000_000_000_000_000))
    before = source.stat().st_mtime_ns
    seams = mutation_smoke.load_seams(_write_seams(repo / "s.json", [_entry()]))

    def terminated(argv: Sequence[str], cwd: Path, timeout: int) -> int | None:
        assert "return False" in source.read_text(encoding="utf-8")
        os.kill(os.getpid(), signal.SIGTERM)
        return 0  # not reached: the handler raises inside os.kill's return

    previous = signal.getsignal(signal.SIGTERM)
    try:
        mutation_smoke.install_sigterm_handler()
        with pytest.raises(SystemExit) as exc:
            mutation_smoke.apply_and_run(seams.mutations[0], seams, repo, terminated)
    finally:
        signal.signal(signal.SIGTERM, previous)

    assert exc.value.code == 128 + signal.SIGTERM
    assert source.read_text(encoding="utf-8") == SOURCE
    assert source.stat().st_mtime_ns == before


def test_main_installs_the_sigterm_handler() -> None:
    previous = signal.getsignal(signal.SIGTERM)
    try:
        signal.signal(signal.SIGTERM, signal.SIG_DFL)
        with pytest.raises(SystemExit):
            mutation_smoke.main(["--help"])
        assert signal.getsignal(signal.SIGTERM) is mutation_smoke._exit_on_sigterm
    finally:
        signal.signal(signal.SIGTERM, previous)


@pytest.mark.parametrize(
    ("status", "result", "detail"),
    [
        (1, mutation_smoke.KILLED, "a test failed"),
        (0, mutation_smoke.SURVIVED, "every test passed"),
        (None, mutation_smoke.ERROR, "timed out after 60s"),
        (2, mutation_smoke.ERROR, "pytest exited 2, not 1"),
        (5, mutation_smoke.ERROR, "pytest exited 5, not 1"),
    ],
)
def test_apply_and_run_classifies_the_pytest_status(
    repo: Path, status: int | None, result: str, detail: str
) -> None:
    seams = mutation_smoke.load_seams(_write_seams(repo / "s.json", [_entry()]))
    runner = FakeRunner(repo, [status])

    outcome = mutation_smoke.apply_and_run(seams.mutations[0], seams, repo, runner)

    assert (outcome.result, outcome.detail) == (result, detail)
    assert runner.seen == ["def flag():\n    return False\n"]
    assert runner.argvs[0][-1] == "tests"


def test_apply_and_run_replaces_every_expected_occurrence(repo: Path) -> None:
    (repo / "pkg" / "mod.py").write_text(SOURCE + SOURCE, encoding="utf-8")
    seams = mutation_smoke.load_seams(
        _write_seams(repo / "s.json", [_entry(occurrences=2)])
    )
    runner = FakeRunner(repo, [1])
    mutation_smoke.apply_and_run(seams.mutations[0], seams, repo, runner)
    assert runner.seen[0].count("return False") == 2


def test_apply_and_run_restores_bytes_and_mtime_even_when_the_run_raises(
    repo: Path,
) -> None:
    source = repo / "pkg" / "mod.py"
    os.utime(source, ns=(1_000_000_000_000_000_000, 1_000_000_000_000_000_000))
    before = source.stat().st_mtime_ns
    seams = mutation_smoke.load_seams(_write_seams(repo / "s.json", [_entry()]))

    def boom(argv: Sequence[str], cwd: Path, timeout: int) -> int | None:
        assert "return False" in source.read_text(encoding="utf-8")
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        mutation_smoke.apply_and_run(seams.mutations[0], seams, repo, boom)

    assert source.read_text(encoding="utf-8") == SOURCE
    assert source.stat().st_mtime_ns == before


def test_apply_and_run_keeps_a_change_made_during_the_run(repo: Path) -> None:
    source = repo / "pkg" / "mod.py"
    edited = "def flag():\n    return 'edited'\n"
    seams = mutation_smoke.load_seams(_write_seams(repo / "s.json", [_entry()]))

    def editor_saves(argv: Sequence[str], cwd: Path, timeout: int) -> int | None:
        source.write_text(edited, encoding="utf-8")
        return 1

    outcome = mutation_smoke.apply_and_run(
        seams.mutations[0], seams, repo, editor_saves
    )

    assert outcome.result == mutation_smoke.ERROR
    assert "changed during the run" in outcome.detail
    assert source.read_text(encoding="utf-8") == edited


def test_apply_and_run_keeps_a_change_saved_before_the_mutation_is_written(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = repo / "pkg" / "mod.py"
    edited = "def flag():\n    return 'edited'\n"
    seams = mutation_smoke.load_seams(_write_seams(repo / "s.json", [_entry()]))
    real = mutation_smoke._replace_if_unchanged

    def save_then_replace(path: Path, expected: bytes, replacement: bytes) -> bool:
        path.write_text(edited, encoding="utf-8")  # the save lands after the snapshot
        return real(path, expected, replacement)

    monkeypatch.setattr(mutation_smoke, "_replace_if_unchanged", save_then_replace)
    runner = FakeRunner(repo, [1])

    outcome = mutation_smoke.apply_and_run(seams.mutations[0], seams, repo, runner)

    assert outcome.result == mutation_smoke.ERROR
    assert "before the mutation was written" in outcome.detail
    assert runner.argvs == []
    assert source.read_text(encoding="utf-8") == edited


# --- run ----------------------------------------------------------------


def test_run_refuses_to_overlap_another_run_on_the_same_root(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with mutation_smoke.run_lock(repo):
        status, runner = _run(repo, [_entry()], [0, 1])
    assert status == 2
    assert runner.argvs == []
    assert "another mutation run" in capsys.readouterr().err
    status, _ = _run(repo, [_entry()], [0, 1])
    assert status == 0


def test_run_lock_refuses_a_symlink_and_leaves_its_target_alone(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    victim = tmp_path / "victim.txt"
    victim.write_text("keep me\n", encoding="utf-8")
    link = tmp_path / "planted.lock"
    link.symlink_to(victim)
    monkeypatch.setattr(mutation_smoke, "lock_path", lambda root: link)

    with pytest.raises(mutation_smoke.RunLockedError, match="symlink"):
        with mutation_smoke.run_lock(repo):
            pass

    assert victim.read_text(encoding="utf-8") == "keep me\n"


def test_run_lock_keeps_an_existing_lock_file_contents(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lock = tmp_path / "existing.lock"
    lock.write_text("left by an earlier run\n", encoding="utf-8")
    monkeypatch.setattr(mutation_smoke, "lock_path", lambda root: lock)

    with mutation_smoke.run_lock(repo):
        pass

    assert lock.read_text(encoding="utf-8") == "left by an earlier run\n"


def test_lock_path_is_outside_the_checkout(repo: Path) -> None:
    assert not mutation_smoke.lock_path(repo).is_relative_to(repo)
    assert mutation_smoke.lock_path(repo) == mutation_smoke.lock_path(repo / ".")


def _run(
    repo: Path,
    mutations: list[dict[str, object]],
    statuses: Sequence[int | None],
    only: Sequence[str] = (),
) -> tuple[int, FakeRunner]:
    runner = FakeRunner(repo, statuses)
    seams_path = _write_seams(repo / "s.json", mutations)
    return mutation_smoke.run(seams_path, repo, only, runner=runner), runner


def test_run_returns_0_when_every_mutation_is_killed(
    repo: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    status, runner = _run(repo, [_entry()], [0, 1])
    assert status == 0
    assert runner.seen == [SOURCE, "def flag():\n    return False\n"]
    out = capsys.readouterr().out
    assert "1 of 1 mutations killed." in out
    assert "| `flag-false` | killed |" in out


def test_run_returns_1_and_annotates_a_survivor(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    second = _entry(id="other", old="def flag", new="def flog")
    status, _ = _run(repo, [_entry(), second], [0, 0, 1])
    assert status == 1
    err = capsys.readouterr().err
    assert "::error::mutation flag-false survived" in err
    assert "other" not in err


def test_run_returns_1_on_an_errored_mutation(repo: Path) -> None:
    status, _ = _run(repo, [_entry()], [0, None])
    assert status == 1


def test_run_returns_2_on_a_red_baseline_without_mutating(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    status, runner = _run(repo, [_entry()], [1])
    assert status == 2
    assert runner.seen == [SOURCE]
    assert "Baseline is red" in capsys.readouterr().err


def test_run_returns_2_on_a_stale_seam_without_running_anything(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    status, runner = _run(repo, [_entry(old="return None")], [])
    assert status == 2
    assert runner.argvs == []
    assert "the seam moved" in capsys.readouterr().err


def test_run_only_selects_the_named_mutations(repo: Path) -> None:
    (repo / "pkg" / "test_pkg.py").write_text(
        "def test_flog():\n    pass\n", encoding="utf-8"
    )
    second = _entry(
        id="other",
        old="def flag",
        new="def flog",
        tests=["pkg"],
        killed_by=["pkg/test_pkg.py::test_flog"],
    )
    status, runner = _run(repo, [_entry(), second], [0, 1], only=["other"])
    assert status == 0
    assert runner.argvs[0][-1] == "pkg"
    assert runner.seen[1].startswith("def flog")


def test_run_rejects_an_unknown_only_id(repo: Path) -> None:
    status, runner = _run(repo, [_entry()], [], only=["nope"])
    assert status == 2
    assert runner.argvs == []


def test_baseline_runs_the_union_of_test_paths_once_each(repo: Path) -> None:
    second = _entry(id="other", old="def flag", new="def flog", tests=["tests", "pkg"])
    _, runner = _run(repo, [_entry(), second], [0, 1, 1])
    assert runner.argvs[0][-2:] == ["tests", "pkg"]


# --- end to end ---------------------------------------------------------


def test_real_pytest_kills_a_guarded_mutation_and_reports_an_unguarded_one(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (repo / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
    (repo / "tests" / "test_mod.py").write_text(
        "from pkg.mod import flag\n\ndef test_flag():\n    assert flag() is True\n",
        encoding="utf-8",
    )
    (repo / "pkg" / "__init__.py").write_text("", encoding="utf-8")
    monkeypatch.setenv("PYTHONPATH", str(repo))
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    killer = ["tests/test_mod.py::test_flag"]
    guarded = _entry(killed_by=killer)
    unguarded = _entry(
        id="docstring", old="def flag():", new="def flag():  # x", killed_by=killer
    )
    seams_path = _write_seams(repo / "s.json", [guarded, unguarded])

    status = mutation_smoke.run(seams_path, repo, ["flag-false"])
    assert status == 0
    status = mutation_smoke.run(seams_path, repo, ["docstring"])
    assert status == 1
    assert (repo / "pkg" / "mod.py").read_text(encoding="utf-8") == SOURCE


def test_run_pytest_reports_a_timeout_as_none(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def times_out(argv: Sequence[str], **kwargs: object) -> object:
        assert kwargs["timeout"] == 600
        env = kwargs["env"]
        assert isinstance(env, dict)
        assert env["PYTHONDONTWRITEBYTECODE"] == "1"
        raise subprocess.TimeoutExpired(list(argv), 600)

    monkeypatch.setattr(mutation_smoke.subprocess, "run", times_out)
    assert mutation_smoke.run_pytest(["pytest"], tmp_path, 600) is None


def test_run_pytest_returns_the_exit_status(tmp_path: Path) -> None:
    argv = [sys.executable, "-c", "raise SystemExit(3)"]
    assert mutation_smoke.run_pytest(argv, tmp_path, 60) == 3


# --- the checked-in seams and their wiring ------------------------------


def test_checked_in_seams_match_the_tree() -> None:
    """Runs on every PR (scripts-tests is not path-filtered).

    A PR that splits a test module so a seam's killing test leaves the
    entry's test paths fails here, not on the next nightly (FND-5720).
    """
    seams = mutation_smoke.load_seams(mutation_smoke.SEAMS_FILE)
    assert mutation_smoke.check_seams(seams, REPO_ROOT) == []


def test_seam_listing_the_pre_split_test_files_is_reported_stale() -> None:
    """Red-green on the FND-5242 layout that turned the nightly red.

    The test_main.py split moved the client-argument assertions into
    test_main_worker_mode.py and test_main_combined_mode.py. Listing only the
    pre-split files must fail the check; the checked-in glob must pass it.
    """
    seams = mutation_smoke.load_seams(mutation_smoke.SEAMS_FILE)
    entry = next(m for m in seams.mutations if m.id == "main-data-converter")
    assert mutation_smoke.check_killers(entry, REPO_ROOT) == []
    pre_split = dataclasses.replace(
        entry,
        tests=(
            "tests/unit/test_main.py",
            "tests/unit/test_main_binding_secrets.py",
            "tests/unit/execution",
        ),
    )
    problems = mutation_smoke.check_killers(pre_split, REPO_ROOT)
    assert problems
    assert all("is not under the entry's test paths" in p for p in problems)


def test_every_audit_survivor_stays_must_kill() -> None:
    seams = mutation_smoke.load_seams(mutation_smoke.SEAMS_FILE)
    assert AUDIT_SURVIVORS <= {m.id for m in seams.mutations}


def test_schedule_runs_the_smoke_nightly() -> None:
    smoke = job(load_workflow("schedule.yaml"), "mutation-smoke")
    assert 0 < smoke["timeout-minutes"] < 360
    assert smoke["permissions"] == {"contents": "read"}
    runs = [s.get("run", "") for s in steps(smoke)]
    assert any("mutation_smoke.py" in r for r in runs), runs
