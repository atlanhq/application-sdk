"""Tests for .github/scripts/delete_stale_branches.py (FND-5676).

A fake GitHub answers every ``gh`` call through ``_gh.run``, so the real
pagination, retry and error handling run. Each check that keeps a branch has a
case where it is the only thing standing between the branch and deletion.
"""

from __future__ import annotations

import json
import shlex
import subprocess
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import unquote

import _gh
import delete_stale_branches as mod
import pytest

REPO = "atlanhq/application-sdk"
NOW = datetime(2026, 12, 1, 12, 0, 0, tzinfo=UTC)
OLD = NOW - timedelta(days=90)
NEW = NOW - timedelta(days=5)


def _ok(payload: object) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess([], 0, json.dumps(payload), "")


def _fail(status: int | None) -> subprocess.CompletedProcess[str]:
    """A gh failure; ``None`` is the status-less GraphQL error gh prints."""
    if status is None:
        return subprocess.CompletedProcess([], 1, "", "gh: Something went wrong")
    return subprocess.CompletedProcess([], 1, "", f"gh: Error (HTTP {status})")


@dataclass
class FakeGitHub:
    """Branches keyed by name: (sha, classic protection, commit date, deletion
    rule). ``ruleset_only`` names branches a ruleset targets without classic
    protection: the listing flags them ``protected`` all the same."""

    branches: dict[str, tuple[str, bool, datetime, bool]]
    ruleset_only: set[str] = field(default_factory=set)
    prs: list[dict[str, object]] = field(default_factory=list)
    default: str = "main"
    fail_paths: dict[str, int] = field(default_factory=dict)
    #: Branch -> the head it has moved to since the listing (a later push).
    moved: dict[str, str] = field(default_factory=dict)
    #: Deletes that land on GitHub but whose reply is lost.
    lost_replies: set[str] = field(default_factory=set)
    #: Branches whose read-back after a failed delete also fails.
    readback_fails: set[str] = field(default_factory=set)
    deleted: list[str] = field(default_factory=list)
    calls: list[list[str]] = field(default_factory=list)

    def _sha_date(self, sha: str) -> datetime:
        for s, _, when, _ in self.branches.values():
            if s == sha:
                return when
        raise KeyError(sha)

    def _update_refs(self, cmd: list[str]) -> subprocess.CompletedProcess[str]:
        fields = dict(a.split("=", 1) for a in cmd[3:] if a != "-f")
        assert fields["repo"] == "R_node", fields
        assert fields["after"] == "0" * 40, fields
        name = fields["ref"].removeprefix("refs/heads/")
        head = self.moved.get(name, self.branches[name][0])
        if fields["before"] != head:
            return _fail(None)  # GitHub refuses: the ref is not at beforeOid
        del self.branches[name]
        self.deleted.append(name)
        if name in self.lost_replies:
            return _fail(502)
        return _ok({"data": {"updateRefs": {"clientMutationId": None}}})

    def __call__(
        self, cmd: list[str], *, input: str | None, timeout: float
    ) -> subprocess.CompletedProcess[str]:
        self.calls.append(cmd)
        path = cmd[-1]
        for fragment, status in self.fail_paths.items():
            # A leading "=" matches the whole path, not a fragment of it.
            exact = fragment.startswith("=")
            if (path == fragment[1:]) if exact else (fragment in path):
                return _fail(status)
        if cmd[1:3] == ["api", "graphql"]:
            return self._update_refs(cmd)
        if path == f"repos/{REPO}":
            return _ok({"default_branch": self.default, "node_id": "R_node"})
        if path.startswith(f"repos/{REPO}/branches?"):
            page = [
                {
                    "name": n,
                    "commit": {"sha": s},
                    "protected": p or n in self.ruleset_only,
                }
                for n, (s, p, _, _) in self.branches.items()
            ]
            return _ok([page])
        if path.startswith(f"repos/{REPO}/branches/"):
            name = unquote(path.split("/branches/", 1)[1])
            if name in self.readback_fails:
                return _fail(502)
            if name not in self.branches:
                return _fail(404)
            return _ok({"protection": {"enabled": self.branches[name][1]}})
        if path.startswith(f"repos/{REPO}/pulls?state=open"):
            return _ok([self.prs])
        if path.startswith(f"repos/{REPO}/commits/"):
            sha = path.rsplit("/", 1)[1]
            date = self._sha_date(sha).isoformat().replace("+00:00", "Z")
            return _ok({"commit": {"committer": {"date": date}}})
        if path.startswith(f"repos/{REPO}/rules/branches/"):
            name = path.split("/rules/branches/", 1)[1].split("?", 1)[0]
            name = unquote(name)
            blocked = self.branches[name][3]
            rules = [{"type": "deletion"}] if blocked else [{"type": "creation"}]
            return _ok([rules])
        raise AssertionError(f"unexpected gh call: {cmd}")


def _pr(
    head: str, base: str = "main", head_repo: str | None = REPO
) -> dict[str, object]:
    repo = {"full_name": head_repo} if head_repo else None
    return {"head": {"ref": head, "repo": repo}, "base": {"ref": base}}


@pytest.fixture
def summary(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(path))
    return path


def _run(
    fake: FakeGitHub,
    monkeypatch: pytest.MonkeyPatch,
    *,
    dry_run: bool = False,
    cap: int = 50,
) -> int:
    monkeypatch.setattr(_gh, "run", fake)
    return mod.run(REPO, 60, cap, dry_run, NOW)


def test_deletes_only_branches_that_pass_every_check(
    monkeypatch: pytest.MonkeyPatch, summary: Path
) -> None:
    fake = FakeGitHub(
        branches={
            "main": ("s-main", False, OLD, False),
            "classic": ("s-classic", True, OLD, False),
            "pr-head": ("s-head", False, OLD, False),
            "pr-base": ("s-base", False, OLD, False),
            "recent": ("s-recent", False, NEW, False),
            "ruled": ("s-ruled", False, OLD, True),
            "stale": ("s-stale", False, OLD, False),
        },
        prs=[_pr("pr-head"), _pr("feature", base="pr-base")],
    )
    assert _run(fake, monkeypatch) == 0
    assert fake.deleted == ["stale"]
    text = summary.read_text()
    assert "<code>stale</code> | <code>s-stale</code>" in text
    assert "git push origin s-stale:refs/heads/stale" in text


def test_renovate_and_release_branches_are_kept_and_dependabot_ones_are_not(
    monkeypatch: pytest.MonkeyPatch, summary: Path
) -> None:
    """Both are ruleset-targeted (listed ``protected``) with no deletion rule;
    only the ``renovate/`` and ``release/`` prefixes keep a branch by name."""
    fake = FakeGitHub(
        branches={
            "renovate/lock-file-maintenance": ("s1", False, OLD, False),
            "dependabot/pip/foo-1.2": ("s2", False, OLD, False),
            "release/v3.27": ("s3", False, OLD, False),
            "fix/release-notes": ("s4", False, OLD, False),
        },
        ruleset_only={"renovate/lock-file-maintenance", "dependabot/pip/foo-1.2"},
    )
    _run(fake, monkeypatch)
    assert fake.deleted == ["dependabot/pip/foo-1.2", "fix/release-notes"]


def test_ruleset_flag_without_classic_protection_is_not_protected(
    monkeypatch: pytest.MonkeyPatch, summary: Path
) -> None:
    fake = FakeGitHub(
        branches={"feature/x": ("s1", False, OLD, False)},
        ruleset_only={"feature/x"},
    )
    _run(fake, monkeypatch)
    assert fake.deleted == ["feature/x"]


def test_dry_run_deletes_nothing(
    monkeypatch: pytest.MonkeyPatch, summary: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    fake = FakeGitHub(branches={"stale": ("s1", False, OLD, False)})
    assert _run(fake, monkeypatch, dry_run=True) == 0
    assert fake.deleted == []
    assert "would delete stale @ s1" in capsys.readouterr().out
    assert not any(c[1:3] == ["api", "graphql"] for c in fake.calls)


def test_fork_head_with_same_name_does_not_protect_our_branch(
    monkeypatch: pytest.MonkeyPatch, summary: Path
) -> None:
    fake = FakeGitHub(
        branches={"fix": ("s1", False, OLD, False)},
        prs=[_pr("fix", head_repo="someone/fork")],
    )
    _run(fake, monkeypatch)
    assert fake.deleted == ["fix"]


def test_head_from_deleted_fork_is_kept_to_be_safe(
    monkeypatch: pytest.MonkeyPatch, summary: Path
) -> None:
    fake = FakeGitHub(
        branches={"fix": ("s1", False, OLD, False)},
        prs=[_pr("fix", head_repo=None)],
    )
    _run(fake, monkeypatch)
    assert fake.deleted == []


def test_cap_deletes_oldest_first(
    monkeypatch: pytest.MonkeyPatch, summary: Path
) -> None:
    fake = FakeGitHub(
        branches={
            "younger": ("s1", False, OLD, False),
            "oldest": ("s2", False, OLD - timedelta(days=100), False),
            "older": ("s3", False, OLD - timedelta(days=10), False),
        }
    )
    _run(fake, monkeypatch, cap=2)
    assert fake.deleted == ["oldest", "older"]


def test_cutoff_is_inclusive_of_exactly_n_days(
    monkeypatch: pytest.MonkeyPatch, summary: Path
) -> None:
    fake = FakeGitHub(
        branches={
            "edge": ("s1", False, NOW - timedelta(days=60), False),
            "inside": (
                "s2",
                False,
                NOW - timedelta(days=60) + timedelta(seconds=1),
                False,
            ),
        }
    )
    _run(fake, monkeypatch)
    assert fake.deleted == ["edge"]


def test_branch_names_are_url_quoted(
    monkeypatch: pytest.MonkeyPatch, summary: Path
) -> None:
    fake = FakeGitHub(branches={"feat/a#b": ("s1", False, OLD, False)})
    _run(fake, monkeypatch)
    assert fake.deleted == ["feat/a#b"]


@pytest.mark.parametrize(
    "fragment",
    ["/commits/s1", "/rules/branches/bad", "=repos/" + REPO + "/branches/bad"],
)
def test_a_per_branch_check_error_skips_only_that_branch(
    fragment: str, monkeypatch: pytest.MonkeyPatch, summary: Path
) -> None:
    fake = FakeGitHub(
        branches={
            "bad": ("s1", False, OLD, False),
            "good": ("s2", False, OLD, False),
        },
        ruleset_only={"bad", "good"},
        fail_paths={fragment: 404},
    )
    assert _run(fake, monkeypatch) == 0
    assert fake.deleted == ["good"]


@pytest.mark.parametrize(
    "fragment", ["pulls?state=open", "branches?per_page", f"=repos/{REPO}"]
)
def test_a_listing_error_fails_the_run_and_deletes_nothing(
    fragment: str, monkeypatch: pytest.MonkeyPatch, summary: Path
) -> None:
    """Above all: a failed open-PR read must never read as 'no open PRs'."""
    fake = FakeGitHub(
        branches={"stale": ("s1", False, OLD, False)},
        fail_paths={fragment: 403},
    )
    monkeypatch.setattr(_gh, "run", fake)
    with pytest.raises(_gh.GhError):
        mod.run(REPO, 60, 50, False, NOW)
    assert fake.deleted == []


def test_missing_protection_enabled_counts_as_protected(
    monkeypatch: pytest.MonkeyPatch, summary: Path
) -> None:
    fake = FakeGitHub(branches={"stale": ("s1", False, OLD, False)})

    def no_enabled(
        cmd: list[str], *, input: str | None, timeout: float
    ) -> subprocess.CompletedProcess[str]:
        if cmd[-1].startswith(f"repos/{REPO}/branches?"):
            return _ok([[{"name": "stale", "commit": {"sha": "s1"}}]])
        if cmd[-1] == f"repos/{REPO}/branches/stale":
            return _ok({"protection": {}})
        return fake(cmd, input=input, timeout=timeout)

    monkeypatch.setattr(_gh, "run", no_enabled)
    mod.run(REPO, 60, 50, False, NOW)
    assert fake.deleted == []


def test_a_branch_pushed_to_after_the_checks_is_not_deleted(
    monkeypatch: pytest.MonkeyPatch, summary: Path
) -> None:
    """F-1ec40a: the delete is conditional on the SHA the checks saw, so a push
    in between leaves the branch (and its new commit) in place."""
    fake = FakeGitHub(
        branches={
            "a": ("s1", False, OLD - timedelta(days=1), False),
            "b": ("s2", False, OLD, False),
        },
        moved={"a": "s1-new"},
    )
    assert _run(fake, monkeypatch) == 1
    assert fake.deleted == ["b"]
    assert "a" in fake.branches
    text = summary.read_text()
    assert "<code>a @ s1 (not deleted)</code>" in text
    assert "<code>b</code> | <code>s2</code>" in text


def test_a_lost_reply_for_a_landed_delete_is_logged_with_its_sha(
    monkeypatch: pytest.MonkeyPatch, summary: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """F-49f467: the read-back finds the branch gone, so it counts as deleted
    and gets its restore command."""
    fake = FakeGitHub(branches={"a": ("s1", False, OLD, False)}, lost_replies={"a"})
    assert _run(fake, monkeypatch) == 0
    out = capsys.readouterr().out
    assert "restore: git push origin s1:refs/heads/a" in out
    assert "<code>a</code> | <code>s1</code>" in summary.read_text()


def test_an_unknown_outcome_still_logs_the_restore_command(
    monkeypatch: pytest.MonkeyPatch, summary: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    fake = FakeGitHub(
        branches={"a": ("s1", False, OLD, False)},
        lost_replies={"a"},
        readback_fails={"a"},
    )
    assert _run(fake, monkeypatch) == 1
    assert "restore: git push origin s1:refs/heads/a" in capsys.readouterr().out
    assert "<code>a @ s1 (outcome unknown)</code>" in summary.read_text()


def test_dry_run_reads_no_repository_id(
    monkeypatch: pytest.MonkeyPatch, summary: Path
) -> None:
    fake = FakeGitHub(branches={"stale": ("s1", False, OLD, False)})
    _run(fake, monkeypatch, dry_run=True)
    assert not any(c[1:3] == ["api", "graphql"] for c in fake.calls)


def test_restore_command_is_shell_quoted(
    monkeypatch: pytest.MonkeyPatch, summary: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """F-021209: a branch named to run a command must not run it when its
    logged restore command is pasted into a shell."""
    name = "x$(id)`a|b`"
    fake = FakeGitHub(branches={name: ("s1", False, OLD, False)})
    _run(fake, monkeypatch)
    out = capsys.readouterr().out
    command = out.split("restore: ", 1)[1].splitlines()[0]
    assert shlex.split(command) == ["git", "push", "origin", f"s1:refs/heads/{name}"]
    assert "'s1:refs/heads/x$(id)`a|b`'" in command
    text = summary.read_text()
    assert "<code>x$(id)`a&#124;b`</code>" in text


@pytest.mark.parametrize(
    "argv",
    [
        ["--days", "0", "--max-deletions", "5", "--dry-run", "true"],
        ["--days", "60", "--max-deletions", "-1", "--dry-run", "true"],
        ["--days", "60", "--max-deletions", "5", "--dry-run", "yes"],
    ],
)
def test_main_rejects_bad_arguments(argv: list[str]) -> None:
    with pytest.raises(SystemExit):
        mod.main(["--repo", REPO, *argv])
