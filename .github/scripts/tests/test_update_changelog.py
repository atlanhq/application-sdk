"""Tests for .github/scripts/update_changelog.py.

Coverage:
  1. get_commits_since_last_tag — tagged repos keep the compare API; untagged
     repos enumerate full history via the paginated commits API (never
     `git rev-list --max-parents=0 HEAD`, which emits one SHA per root and
     breaks the compare call on multi-root repos).
  2. Untagged failure modes fail loudly — a first release must never ship an
     empty changelog with a green workflow.
  3. _format_commits — author fallbacks and API-shape tolerance.
  4. update_changelog_file / archive_older_majors — the new section lands
     below the title and any preamble; on a major bump every older-major
     section moves, byte for byte, to <archive-dir>/v<major>.md (FND-4274).
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import ClassVar

import pytest
import update_changelog

# ---------------------------------------------------------------------------
# Real-git fixtures (same shapes as test_release.py)
# ---------------------------------------------------------------------------


@pytest.fixture
def passthrough_run(monkeypatch: pytest.MonkeyPatch):
    """Intercept only `gh api` calls; pass every other subprocess (git
    plumbing, the tag probe) through to the real subprocess.run."""
    real_run = update_changelog.subprocess.run

    def install(handler) -> list[list[str]]:
        calls: list[list[str]] = []

        def fake_run(cmd, *a, **k):
            if cmd[:2] == ["gh", "api"]:
                calls.append(cmd)
                return handler(cmd)
            return real_run(cmd, *a, **k)

        monkeypatch.setattr(update_changelog.subprocess, "run", fake_run)
        return calls

    return install


def _init_repo(path: Path) -> None:
    def git(*args: str) -> None:
        subprocess.check_call(
            ["git", *args],
            cwd=path,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

    git("init")
    git("config", "user.email", "test@example.com")
    git("config", "user.name", "Test")
    git("config", "commit.gpgsign", "false")


@pytest.fixture
def multi_root_untagged_repo(tmp_path: Path) -> Path:
    """A repo with no tags and two root commits — the shape that made the old
    `rev-list --max-parents=0 HEAD` fallback emit a multi-line value and break
    the compare API call."""
    _init_repo(tmp_path)

    def git(*args: str) -> None:
        subprocess.check_call(
            ["git", *args],
            cwd=tmp_path,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

    (tmp_path / "a.txt").write_text("a\n")
    git("add", ".")
    git("commit", "-m", "feat: first history")
    main_branch = (
        subprocess.check_output(
            ["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=tmp_path
        )
        .decode()
        .strip()
    )

    git("checkout", "--orphan", "second-root")
    git("rm", "-rf", ".")
    (tmp_path / "b.txt").write_text("b\n")
    git("add", ".")
    git("commit", "-m", "fix: second history")

    git("checkout", main_branch)
    git("merge", "--allow-unrelated-histories", "--no-edit", "second-root")
    return tmp_path


@pytest.fixture
def tagged_repo(tmp_path: Path) -> Path:
    """A repo with a v1.0.0 tag and one commit after it."""
    _init_repo(tmp_path)

    def git(*args: str) -> None:
        subprocess.check_call(
            ["git", *args],
            cwd=tmp_path,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

    (tmp_path / "a.txt").write_text("a\n")
    git("add", ".")
    git("commit", "-m", "chore: initial commit")
    git("tag", "v1.0.0")
    (tmp_path / "a.txt").write_text("a2\n")
    git("add", ".")
    git("commit", "-m", "feat: post-tag work")
    return tmp_path


# ---------------------------------------------------------------------------
# _gh_api_commits — API failure and pagination-shape handling
# ---------------------------------------------------------------------------


class TestGhApiCommits:
    def test_fails_loudly_without_token(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """No token must raise — never return [] and write an empty changelog."""
        monkeypatch.delenv("GH_TOKEN", raising=False)
        monkeypatch.delenv("GITHUB_TOKEN", raising=False)
        with pytest.raises(RuntimeError, match="GH_TOKEN"):
            update_changelog._gh_api_commits("repos/o/r/commits?sha=HEAD")

    def test_fails_loudly_on_api_error(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """A gh api failure must raise — never return [] (the old code caught
        the error and shipped the first release with an empty changelog)."""
        monkeypatch.setenv("GH_TOKEN", "test-token")
        monkeypatch.setattr(
            update_changelog.subprocess,
            "run",
            lambda *a, **k: subprocess.CompletedProcess(
                args=a[0], returncode=1, stdout="", stderr="HTTP 404: Not Found"
            ),
        )
        with pytest.raises(RuntimeError, match="gh api"):
            update_changelog._gh_api_commits("repos/o/r/commits?sha=HEAD")

    def test_parses_paginated_output(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """--paginate concatenates one JSON array per page — all pages merge."""
        monkeypatch.setenv("GH_TOKEN", "test-token")
        page1 = json.dumps([{"sha": "a" * 40, "commit": {"message": "one"}}])
        page2 = json.dumps([{"sha": "b" * 40, "commit": {"message": "two"}}])
        monkeypatch.setattr(
            update_changelog.subprocess,
            "run",
            lambda *a, **k: subprocess.CompletedProcess(
                args=a[0], returncode=0, stdout=f"{page1}\n{page2}\n", stderr=""
            ),
        )
        commits = update_changelog._gh_api_commits("repos/o/r/commits?sha=HEAD")
        assert [c["sha"] for c in commits] == ["a" * 40, "b" * 40]


# ---------------------------------------------------------------------------
# get_commits_since_last_tag — tagged vs untagged path selection
# ---------------------------------------------------------------------------


class TestGetCommitsSinceLastTag:
    def test_fixture_really_has_two_roots(self, multi_root_untagged_repo: Path) -> None:
        """Guard the fixture: without two roots the untagged tests are vacuous."""
        roots = subprocess.check_output(
            ["git", "rev-list", "--max-parents=0", "HEAD"], cwd=multi_root_untagged_repo
        )
        assert len(roots.decode().strip().split("\n")) == 2

    def test_untagged_enumerates_full_history_via_commits_api(
        self,
        multi_root_untagged_repo: Path,
        monkeypatch: pytest.MonkeyPatch,
        passthrough_run,
    ) -> None:
        """No tag must page repos/{o}/{r}/commits?sha=HEAD — never the compare
        API with a range derived from root commits."""
        monkeypatch.chdir(multi_root_untagged_repo)
        monkeypatch.setenv("GH_TOKEN", "test-token")
        monkeypatch.setenv("GITHUB_REPOSITORY", "octo/app")

        page = json.dumps(
            [
                {
                    "sha": "c" * 40,
                    "author": {"login": "atlan-ci"},
                    "commit": {"message": "feat: first history\n\nbody"},
                },
                {
                    "sha": "d" * 40,
                    "author": {"login": "vaibhavatlan"},
                    "commit": {"message": "fix: second history"},
                },
            ]
        )
        calls = passthrough_run(
            lambda cmd: subprocess.CompletedProcess(
                args=cmd, returncode=0, stdout=f"{page}\n", stderr=""
            )
        )

        commits = update_changelog.get_commits_since_last_tag("0.1.0")

        gh_calls = [c for c in calls if c[:2] == ["gh", "api"]]
        assert len(gh_calls) == 1
        assert "repos/octo/app/commits?sha=HEAD" in gh_calls[0]
        assert not any("compare" in arg for call in gh_calls for arg in call)
        # Oldest-first: the API returns newest first, changelog walks from the start.
        assert commits == [
            f"{'d' * 7}|vaibhavatlan|fix: second history",
            f"{'c' * 7}|atlan-ci|feat: first history",
        ]

    def test_tagged_repo_uses_compare_api(
        self,
        tagged_repo: Path,
        monkeypatch: pytest.MonkeyPatch,
        passthrough_run,
    ) -> None:
        """The tagged path is unchanged: compare v<current>...HEAD."""
        monkeypatch.chdir(tagged_repo)
        monkeypatch.setenv("GH_TOKEN", "test-token")
        monkeypatch.setenv("GITHUB_REPOSITORY", "octo/app")

        calls = passthrough_run(
            lambda cmd: subprocess.CompletedProcess(
                args=cmd,
                returncode=0,
                stdout="e5f6a7b|vaibhavatlan|feat: post-tag work\n",
                stderr="",
            )
        )

        commits = update_changelog.get_commits_since_last_tag("1.0.0")

        gh_calls = [c for c in calls if c[:2] == ["gh", "api"]]
        assert len(gh_calls) == 1
        assert "repos/octo/app/compare/v1.0.0...HEAD" in gh_calls[0]
        assert commits == ["e5f6a7b|vaibhavatlan|feat: post-tag work"]

    def test_tagged_compare_failure_raises(
        self,
        tagged_repo: Path,
        monkeypatch: pytest.MonkeyPatch,
        passthrough_run,
    ) -> None:
        """Even on the tagged path an API failure must not become an empty
        changelog with a green workflow."""
        monkeypatch.chdir(tagged_repo)
        monkeypatch.setenv("GH_TOKEN", "test-token")

        passthrough_run(
            lambda cmd: subprocess.CompletedProcess(
                args=cmd, returncode=1, stdout="", stderr="boom"
            )
        )

        with pytest.raises(RuntimeError, match="compare"):
            update_changelog.get_commits_since_last_tag("1.0.0")


# ---------------------------------------------------------------------------
# _format_commits
# ---------------------------------------------------------------------------


class TestFormatCommits:
    def test_prefers_github_login(self) -> None:
        commits = [
            {
                "sha": "1234567890abcdef",
                "author": {"login": "octocat"},
                "commit": {"message": "feat: thing", "author": {"name": "The Octocat"}},
            }
        ]
        assert update_changelog._format_commits(commits) == [
            "1234567|octocat|feat: thing"
        ]

    def test_falls_back_to_commit_author_name(self) -> None:
        """Commits by users outside the org have a null top-level author."""
        commits = [
            {
                "sha": "1234567890abcdef",
                "author": None,
                "commit": {"message": "fix: thing", "author": {"name": "External"}},
            }
        ]
        assert update_changelog._format_commits(commits) == [
            "1234567|External|fix: thing"
        ]

    def test_uses_first_message_line_and_reverses_order(self) -> None:
        commits = [
            {"sha": "a" * 40, "author": None, "commit": {"message": "newest\n\nbody"}},
            {"sha": "b" * 40, "author": None, "commit": {"message": "oldest"}},
        ]
        assert update_changelog._format_commits(commits) == [
            f"{'b' * 7}||oldest",
            f"{'a' * 7}||newest",
        ]


# ---------------------------------------------------------------------------
# categorize_commits / format_changelog_section — every type but `ci` renders
# ---------------------------------------------------------------------------


@pytest.fixture
def fixed_repo(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GITHUB_REPOSITORY", "testorg/testrepo")


def _line(subject: str, sha: str = "abc1234", author: str = "dev") -> str:
    return f"{sha}|{author}|{subject}"


@pytest.mark.usefixtures("fixed_repo")
class TestCategorizeCommits:
    @pytest.mark.parametrize(
        ("subject", "section", "msg"),
        [
            ("feat: add thing", "features", "add thing"),
            ("fix(io): repair thing", "fixes", "repair thing"),
            ("perf: rewrite hot loop", "performance", "rewrite hot loop"),
            ("refactor(core): split module", "refactors", "split module"),
            ("docs: explain thing", "docs", "explain thing"),
            ("chore(deps): update pyarrow", "chores", "update pyarrow"),
            ("build: pin base image", "chores", "pin base image"),
            ("test: cover edge case", "other", "test: cover edge case"),
            ("revert: undo thing", "other", "revert: undo thing"),
            (
                "Merge something unconventional",
                "other",
                "Merge something unconventional",
            ),
        ],
    )
    def test_every_non_ci_type_is_rendered(
        self, subject: str, section: str, msg: str
    ) -> None:
        cats = update_changelog.categorize_commits([_line(subject)])
        assert cats[section] == [
            ("https://github.com/testorg/testrepo/commit/abc1234", "dev", msg)
        ]
        assert sum(len(v) for v in cats.values()) == 1

    @pytest.mark.parametrize(
        "subject", ["ci: tweak workflow", "ci(release): pin action", "CI: shout"]
    )
    def test_ci_is_dropped(self, subject: str) -> None:
        cats = update_changelog.categorize_commits([_line(subject)])
        assert all(not v for v in cats.values())

    def test_breaking_marker_kept_in_its_section(self) -> None:
        """`feat!:` used to match no pattern and vanish from the notes."""
        cats = update_changelog.categorize_commits([_line("feat(api)!: drop v1")])
        assert cats["features"][0][2] == "**BREAKING:** drop v1"

    @pytest.mark.parametrize("subject", ["test!: drop fixture", "revert!: undo api"])
    def test_breaking_marker_kept_in_other(self, subject: str) -> None:
        cats = update_changelog.categorize_commits([_line(subject)])
        assert cats["other"][0][2] == f"**BREAKING:** {subject}"

    def test_breaking_marker_follows_the_release_bump_predicate(self) -> None:
        """A subject release.py prices as a major carries the marker even when
        it is not a conventional ``type!:`` subject (FND-4672)."""
        subject = 'Revert "feat(api)!: drop v1"'
        cats = update_changelog.categorize_commits([_line(subject)])
        assert cats["other"][0][2] == f"**BREAKING:** {subject}"

    @pytest.mark.parametrize(
        "subject", ["feat(conformance): new rule", "fix(contract-toolkit)!: x"]
    )
    def test_subpackage_commits_excluded(self, subject: str) -> None:
        cats = update_changelog.categorize_commits([_line(subject)])
        assert all(not v for v in cats.values())

    def test_perf_only_release_has_non_empty_notes(self) -> None:
        """The FND-3748 regression: a perf-only release rendered no entries."""
        cats = update_changelog.categorize_commits(
            [_line("perf: 5k-line rewrite"), _line("ci: bump action", sha="def5678")]
        )
        section = update_changelog.format_changelog_section(cats, "1.0.0", "1.0.1")
        assert "### Performance" in section
        assert "- 5k-line rewrite (by @dev in [abc1234](" in section
        assert "bump action" not in section

    def test_sections_render_in_declared_order(self) -> None:
        subjects = [
            "test: t",
            "chore: c",
            "docs: d",
            "refactor: r",
            "perf: p",
            "fix: f",
            "feat: x",
        ]
        cats = update_changelog.categorize_commits([_line(s) for s in subjects])
        section = update_changelog.format_changelog_section(cats, "1.0.0", "1.1.0")
        headings = [ln for ln in section.splitlines() if ln.startswith("### ")]
        assert headings == [f"### {h}" for _, h, _ in update_changelog.SECTIONS]


# ---------------------------------------------------------------------------
# Per-repo rollout: full notes only once the repo's bump-PR CI is gated
# ---------------------------------------------------------------------------

_REPO_ROOT = Path(__file__).resolve().parents[3]
_TEMPLATES = _REPO_ROOT / "packages/conformance/conformance/bootstrap/templates"


@pytest.mark.usefixtures("fixed_repo")
class TestLegacySections:
    SUBJECTS: ClassVar[list[str]] = [
        "feat: add thing",
        "chore(deps): update pyarrow",
        "docs: explain thing",
        "perf: rewrite hot loop",
        "fix(io): repair thing",
        "ci: tweak workflow",
        "Merge something unconventional",
    ]

    def test_renders_exactly_the_pre_fnd_3748_notes(self) -> None:
        """Same headings, entries and order the old generator produced, so the
        FND-3322 debounce sees no change in a repo that has not resynced."""
        lines = [_line(s, sha=f"{i:07d}") for i, s in enumerate(self.SUBJECTS)]
        sections = update_changelog.LEGACY_SECTIONS
        cats = update_changelog.categorize_commits(lines, sections)
        body = update_changelog.format_changelog_section(
            cats, "1.0.0", "1.1.0", sections
        )
        link = "https://github.com/testorg/testrepo/commit/"
        expected = (
            "### Features\n\n"
            f"- add thing (by @dev in [0000000]({link}0000000))\n"
            f"- explain thing (by @dev in [0000002]({link}0000002))\n\n"
            "### Bug Fixes\n\n"
            f"- repair thing (by @dev in [0000004]({link}0000004))\n\n"
        )
        assert body.endswith(expected)
        assert body.count("### ") == 2

    def test_a_renovate_merge_does_not_change_legacy_notes(self) -> None:
        sections = update_changelog.LEGACY_SECTIONS
        before = update_changelog.categorize_commits([_line("fix: a")], sections)
        after = update_changelog.categorize_commits(
            [_line("fix: a"), _line("chore(deps): bump x", sha="def5678")], sections
        )
        assert before == after


class TestSectionsForRepo:
    def _repo(self, tmp_path: Path, workflow: str | None) -> Path:
        if workflow is not None:
            wf = tmp_path / ".github" / "workflows"
            wf.mkdir(parents=True)
            (wf / "tests.yaml").write_text(workflow)
        return tmp_path

    def test_gated_repo_gets_full_notes(self, tmp_path: Path) -> None:
        root = self._repo(tmp_path, "if: contains(labels, 'gate-check')\n")
        assert update_changelog.sections_for_repo(root) is update_changelog.SECTIONS

    @pytest.mark.parametrize("workflow", ["on: push\n", None])
    def test_ungated_repo_keeps_legacy_notes(
        self, tmp_path: Path, workflow: str | None
    ) -> None:
        root = self._repo(tmp_path, workflow)
        assert (
            update_changelog.sections_for_repo(root) is update_changelog.LEGACY_SECTIONS
        )

    @pytest.mark.parametrize(
        "template",
        ["tests.yaml", "checks.yml", "conformance.yaml", "vulnerability-scan.yml"],
    )
    def test_every_gated_shim_carries_the_marker(self, template: str) -> None:
        """The coupling: the resync that gates a repo is what flips its notes."""
        text = (_TEMPLATES / template).read_text(encoding="utf-8")
        assert any(marker in text for marker in update_changelog.OPT_IN_MARKERS)


class TestSectionsWiring:
    def test_app_bump_workflow_passes_auto(self) -> None:
        text = (_REPO_ROOT / ".github/workflows/release-version-bump.yaml").read_text()
        assert "update_changelog.py" in text
        assert "--sections auto" in text

    def test_sdk_release_keeps_full_notes(self) -> None:
        """The SDK gates its own bump PRs from the moment this merges."""
        text = (_REPO_ROOT / ".github/workflows/release.yaml").read_text()
        assert "update_changelog.py" in text
        assert "--sections" not in text

    @pytest.mark.parametrize(
        ("flag", "expected"), [("all", "SECTIONS"), ("legacy", "LEGACY_SECTIONS")]
    )
    def test_main_selects_sections(
        self, monkeypatch: pytest.MonkeyPatch, flag: str, expected: str
    ) -> None:
        seen = {}
        monkeypatch.setattr(
            update_changelog, "get_commits_since_last_tag", lambda v: ["a|b|feat: x"]
        )
        monkeypatch.setattr(update_changelog, "update_changelog_file", lambda c: None)

        def capture(commits, sections):
            seen["sections"] = sections
            return {key: [] for key, _, _ in sections}

        monkeypatch.setattr(update_changelog, "categorize_commits", capture)
        update_changelog.main(["1.0.0", "1.0.1", "--sections", flag])
        assert seen["sections"] is getattr(update_changelog, expected)


# ---------------------------------------------------------------------------
# update_changelog_file and archive_older_majors (FND-4274)
# ---------------------------------------------------------------------------


def _section(version: str, bullet: str) -> str:
    return f"## v{version} (January 01, 2026)\n\n- {bullet} (#1)\n\n"


class TestUpdateChangelogFile:
    def test_inserts_below_title(self, tmp_path: Path) -> None:
        path = tmp_path / "CHANGELOG.md"
        path.write_text("# Changelog\n\n" + _section("1.0.0", "old"), "utf-8")
        update_changelog.update_changelog_file(_section("1.1.0", "new"), str(path))
        assert path.read_text("utf-8") == (
            "# Changelog\n\n"
            + _section("1.1.0", "new")
            + "\n"
            + _section("1.0.0", "old")
        )

    def test_keeps_preamble_above_the_new_section(self, tmp_path: Path) -> None:
        path = tmp_path / "CHANGELOG.md"
        path.write_text(
            "# Changelog\n\nArchive pointer.\n\n" + _section("1.0.0", "old"), "utf-8"
        )
        update_changelog.update_changelog_file(_section("1.1.0", "new"), str(path))
        text = path.read_text("utf-8")
        assert text.startswith("# Changelog\n\nArchive pointer.\n\n## v1.1.0")

    def test_creates_missing_file(self, tmp_path: Path) -> None:
        path = tmp_path / "CHANGELOG.md"
        update_changelog.update_changelog_file(_section("0.1.0", "first"), str(path))
        assert path.read_text("utf-8") == "# Changelog\n\n" + _section("0.1.0", "first")


class TestArchiveOlderMajors:
    SECTIONS: ClassVar[list[str]] = [
        _section("4.0.0", "four"),
        _section("3.1.0", "three-one"),
        _section("3.0.0", "three-dup"),
        _section("3.0.0", "three"),
        _section("2.8.1", "two"),
        _section("0.1.1rc2", "zero"),
    ]

    @pytest.fixture
    def repo(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
        monkeypatch.setenv("GITHUB_REPOSITORY", "o/r")
        (tmp_path / "CHANGELOG.md").write_text(
            "# Changelog\n\n" + "".join(self.SECTIONS), "utf-8"
        )
        return tmp_path

    def _archive(self, repo: Path, version: str) -> list[Path]:
        return update_changelog.archive_older_majors(
            version, repo / "docs/changelog", repo / "CHANGELOG.md"
        )

    def test_moves_every_older_major_byte_for_byte(self, repo: Path) -> None:
        written = self._archive(repo, "4.0.0")
        assert [p.name for p in written] == ["v3.md", "v2.md", "v0.md"]

        changelog = (repo / "CHANGELOG.md").read_text("utf-8")
        assert "## v4.0.0" in changelog
        assert "## v3." not in changelog and "## v2." not in changelog
        assert (
            "archived in [docs/changelog/](https://github.com/o/r/tree/main/docs/changelog)"
            in changelog
        )

        v3 = (repo / "docs/changelog/v3.md").read_text("utf-8")
        assert (
            v3
            == "# Changelog — v3.x (archived)\n\n"
            + "".join(self.SECTIONS[1:4]).rstrip("\n")
            + "\n"
        )
        # Nothing lost: every heading is in exactly one file.
        everything = changelog + "".join(
            p.read_text("utf-8") for p in (repo / "docs/changelog").iterdir()
        )
        for section in self.SECTIONS:
            assert everything.count(section.strip()) == self.SECTIONS.count(section)

    @pytest.mark.parametrize("version", ["", "next", "vX.1.0"])
    def test_rejects_a_version_without_a_major(self, repo: Path, version: str) -> None:
        before = (repo / "CHANGELOG.md").read_text("utf-8")
        with pytest.raises(ValueError, match="cannot read a major version"):
            self._archive(repo, version)
        assert (repo / "CHANGELOG.md").read_text("utf-8") == before
        assert not (repo / "docs/changelog").exists()

    def test_is_idempotent(self, repo: Path) -> None:
        self._archive(repo, "4.0.0")
        before = {p: p.read_text("utf-8") for p in repo.rglob("*.md")}
        assert self._archive(repo, "4.0.1") == []
        assert {p: p.read_text("utf-8") for p in repo.rglob("*.md")} == before

    def test_noop_within_the_oldest_major(self, repo: Path) -> None:
        before = (repo / "CHANGELOG.md").read_text("utf-8")
        assert self._archive(repo, "0.2.0") == []
        assert (repo / "CHANGELOG.md").read_text("utf-8") == before
        assert not (repo / "docs/changelog").exists()

    def test_next_major_prepends_and_new_section_lands_below_pointer(
        self, repo: Path
    ) -> None:
        self._archive(repo, "4.0.0")
        update_changelog.update_changelog_file(
            _section("5.0.0", "five"), str(repo / "CHANGELOG.md")
        )
        assert [p.name for p in self._archive(repo, "5.0.0")] == ["v4.md"]
        changelog = (repo / "CHANGELOG.md").read_text("utf-8")
        assert changelog.count("archived in") == 1
        pointer_end = changelog.index("one file per major.")
        assert pointer_end < changelog.index("## v5.0.0")
        assert "## v4.0.0" not in changelog

    def test_main_archives_only_with_the_flag(
        self, repo: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.chdir(repo)
        monkeypatch.setattr(
            update_changelog,
            "get_commits_since_last_tag",
            lambda v: ["abc1234|dev|feat!: big (#9)"],
        )
        update_changelog.main(["4.0.0", "5.0.0"])
        assert not (repo / "docs/changelog").exists()
        update_changelog.main(["4.0.0", "5.0.0", "--archive-dir", "docs/changelog"])
        assert (repo / "docs/changelog/v4.md").exists()

    def test_sdk_release_passes_archive_dir_and_commits_it(self) -> None:
        text = (_REPO_ROOT / ".github/workflows/release.yaml").read_text()
        assert "--archive-dir docs/changelog" in text
        assert "CHANGELOG.md docs/changelog" in text
        assert (_REPO_ROOT / "docs/changelog/index.md").is_file()

    def test_app_bump_workflow_does_not_archive(self) -> None:
        """The fleet hand-over copies CHANGELOG.md alone; archives would be lost."""
        text = (_REPO_ROOT / ".github/workflows/release-version-bump.yaml").read_text()
        assert "--archive-dir" not in text
