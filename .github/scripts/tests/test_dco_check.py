"""Tests for .github/scripts/dco_check.py."""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

import _gh
import dco_check as mod
import pytest
from _gh import JSON
from _workflows import Doc, job, load_workflow, step_named, triggers

REPO = "atlanhq/application-sdk"
FORK = "outside-dev/application-sdk"
_FORK_HEAD: dict[str, JSON] = {"repo": {"full_name": FORK}}
CONTRIBUTOR = "outside-dev"
MAINTAINER = "sdk-maintainer"


def _commit(
    sha: str,
    *,
    email: str = "dev@example.com",
    login: str | None = CONTRIBUTOR,
    user_type: str = "User",
    message: str = "fix: a change",
) -> dict[str, JSON]:
    return {
        "sha": sha,
        "commit": {"message": message, "author": {"email": email}},
        "author": None if login is None else {"login": login, "type": user_type},
    }


def _pr(
    association: str = "FIRST_TIME_CONTRIBUTOR",
    user_type: str = "User",
    head: JSON = _FORK_HEAD,
) -> dict[str, JSON]:
    return {
        "number": 42,
        "author_association": association,
        "user": {"login": CONTRIBUTOR, "type": user_type},
        "head": head,
    }


class FakeGh:
    """Stands in for `_gh.run`: serves the commit listing and permission lookups."""

    def __init__(
        self,
        commits: list[dict[str, JSON]],
        permissions: dict[str, str] | None = None,
        permission_error: bool = False,
    ) -> None:
        self.commits = commits
        self.permissions = permissions or {}
        self.permission_error = permission_error
        self.calls: list[list[str]] = []

    def __call__(
        self, cmd: list[str], **_kwargs: object
    ) -> subprocess.CompletedProcess[str]:
        self.calls.append(cmd)
        path = cmd[-1]
        if path.endswith("/commits"):
            return _ok(json.dumps([self.commits]))
        if "/collaborators/" in path:
            if self.permission_error:
                return subprocess.CompletedProcess(
                    cmd, 1, "", "HTTP 403: Resource not accessible by integration"
                )
            login = path.split("/collaborators/")[1].split("/")[0]
            return _ok(json.dumps({"permission": self.permissions.get(login, "none")}))
        raise AssertionError(f"unexpected gh call: {cmd}")

    @property
    def listed_commits(self) -> bool:
        return any(c[-1].endswith("/commits") for c in self.calls)


def _ok(stdout: str) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess([], 0, stdout, "")


@pytest.fixture
def summary(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(path))
    return path


def _run(
    monkeypatch: pytest.MonkeyPatch, fake: FakeGh, pr: dict[str, JSON], tmp_path: Path
) -> int:
    monkeypatch.setattr(_gh, "run", fake)
    event = tmp_path / "event.json"
    event.write_text(json.dumps({"pull_request": pr}), encoding="utf-8")
    return mod.main(
        ["--event-name", "pull_request", "--event-path", str(event), "--repo", REPO]
    )


# --- trailer parsing and email match ---------------------------------------


def test_signoff_emails_reads_every_trailer() -> None:
    message = (
        "fix: x\n\nbody\n\nSigned-off-by: A <a@example.com>\n"
        "signed-off-by: B <B@Example.com>\n"
    )
    assert mod.signoff_emails(message) == ("a@example.com", "B@Example.com")


def test_signoff_in_body_prose_is_not_a_trailer() -> None:
    assert (
        mod.signoff_emails("fix: x\n\nPlease add Signed-off-by: A <a@x.io> lines") == ()
    )


@pytest.mark.parametrize(
    ("author", "message", "passes"),
    [
        ("dev@example.com", "fix: x\n\nSigned-off-by: Dev <dev@example.com>", True),
        ("dev@example.com", "fix: x\n\nSigned-off-by: Dev <DEV@Example.COM>", True),
        ("Dev@Example.com", "fix: x\n\nSigned-off-by: Dev <dev@example.com>", True),
        ("dev@example.com", "fix: x\n\nSigned-off-by: O <other@example.com>", False),
        ("dev@example.com", "fix: x", False),
    ],
)
def test_violation_for_matches_author_email_case_insensitively(
    author: str, message: str, passes: bool
) -> None:
    commit = mod.parse_commit(_commit("a" * 40, email=author, message=message))
    assert (mod.violation_for(commit) is None) is passes


def test_mismatched_email_names_both_addresses() -> None:
    commit = mod.parse_commit(
        _commit("a" * 40, message="fix: x\n\nSigned-off-by: O <other@example.com>")
    )
    violation = mod.violation_for(commit)
    assert violation is not None
    assert "other@example.com" in violation.reason
    assert "dev@example.com" in violation.reason


# --- author-association exemption ------------------------------------------


@pytest.mark.parametrize("association", ["OWNER", "MEMBER", "COLLABORATOR"])
def test_member_pr_passes_without_listing_commits(
    association: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, summary: Path
) -> None:
    fake = FakeGh([_commit("a" * 40)])
    assert _run(monkeypatch, fake, _pr(association), tmp_path) == 0
    assert not fake.calls
    assert "not required" in summary.read_text()


def test_bot_pr_passes_even_as_contributor(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, summary: Path
) -> None:
    # renovate[bot] and atlan-app-fleet[bot] report CONTRIBUTOR, not MEMBER.
    fake = FakeGh([_commit("a" * 40)])
    assert _run(monkeypatch, fake, _pr("CONTRIBUTOR", "Bot"), tmp_path) == 0
    assert not fake.calls


@pytest.mark.parametrize(
    "association", ["CONTRIBUTOR", "FIRST_TIME_CONTRIBUTOR", "FIRST_TIMER", "NONE"]
)
def test_outside_associations_are_checked(
    association: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, summary: Path
) -> None:
    fake = FakeGh([_commit("a" * 40)])
    assert _run(monkeypatch, fake, _pr(association), tmp_path) == 1
    assert fake.listed_commits


# --- same-repository exemption ------------------------------------------------


def test_same_repo_pr_passes_for_a_private_member(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, summary: Path
) -> None:
    # An org member whose membership is private reports CONTRIBUTOR in the
    # payload. Their branch is in the base repo, which needs write access.
    fake = FakeGh([_commit("a" * 40)])
    pr = _pr("CONTRIBUTOR", head={"repo": {"full_name": REPO}})
    assert _run(monkeypatch, fake, pr, tmp_path) == 0
    assert not fake.calls
    assert f"branch in {REPO}" in summary.read_text()


@pytest.mark.parametrize(
    "head",
    [
        pytest.param(_FORK_HEAD, id="fork"),
        pytest.param({"repo": None}, id="deleted-fork"),
        pytest.param({}, id="no-head"),
        pytest.param({"repo": {"full_name": "atlanhq/other-repo"}}, id="other-repo"),
    ],
)
def test_pr_not_from_the_base_repo_is_checked(
    head: JSON, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, summary: Path
) -> None:
    fake = FakeGh([_commit("a" * 40)])
    assert _run(monkeypatch, fake, _pr("CONTRIBUTOR", head=head), tmp_path) == 1
    assert fake.listed_commits


# --- end to end over a PR's commits ------------------------------------------


def test_signed_off_fork_pr_passes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, summary: Path
) -> None:
    signed = "fix: x\n\nSigned-off-by: Dev <dev@example.com>"
    fake = FakeGh(
        [_commit("a" * 40, message=signed), _commit("b" * 40, message=signed)]
    )
    assert _run(monkeypatch, fake, _pr(), tmp_path) == 0
    assert "present on all 2 checked" in summary.read_text()


def test_motivating_pr_fails_contributor_and_skips_maintainer(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    summary: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    # The shape of the PR that motivated the check: an unsigned contributor
    # commit, then a maintainer's unsigned follow-up pushed onto the fork branch.
    fake = FakeGh(
        [
            _commit("7463f71" + "0" * 33, message="fix(testing): read as UTF-8"),
            _commit(
                "a6e401d" + "0" * 33,
                email="maintainer@example.com",
                login=MAINTAINER,
                message="fix: follow-up",
            ),
        ],
        permissions={MAINTAINER: "admin"},
    )
    assert _run(monkeypatch, fake, _pr(), tmp_path) == 1
    text = summary.read_text()
    assert "`7463f71`" in text
    assert "a6e401d" not in text
    # The repair range is the merge base with main, not HEAD~N: a PR with a
    # merge commit has more listed commits than first-parent steps to its base.
    assert "HEAD~" not in text
    assert f"git fetch {mod.UPSTREAM_URL} main" in text
    assert 'git rebase --signoff "$(git merge-base HEAD FETCH_HEAD)"' in text
    assert '--reset-author --signoff" "$(git merge-base HEAD FETCH_HEAD)"' in text
    assert mod.CONTRIBUTING_DCO_URL in text
    assert "git push --force-with-lease" in text
    assert "::error title=DCO sign-off missing::" in capsys.readouterr().out


def test_other_login_without_push_access_is_checked(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, summary: Path
) -> None:
    fake = FakeGh(
        [_commit("a" * 40, login="third-party")], permissions={"third-party": "read"}
    )
    assert _run(monkeypatch, fake, _pr(), tmp_path) == 1


def test_permission_lookup_failure_fails_closed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, summary: Path
) -> None:
    fake = FakeGh([_commit("a" * 40, login=MAINTAINER)], permission_error=True)
    assert _run(monkeypatch, fake, _pr(), tmp_path) == 1


def test_unlinked_author_email_is_checked(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, summary: Path
) -> None:
    fake = FakeGh([_commit("a" * 40, login=None)])
    assert _run(monkeypatch, fake, _pr(), tmp_path) == 1
    assert not any("/collaborators/" in c[-1] for c in fake.calls)


def test_bot_commit_on_fork_branch_is_skipped(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, summary: Path
) -> None:
    fake = FakeGh([_commit("a" * 40, login="pre-commit-ci[bot]", user_type="Bot")])
    assert _run(monkeypatch, fake, _pr(), tmp_path) == 0


def test_pr_at_listing_cap_fails_rather_than_checking_part(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, summary: Path
) -> None:
    signed = "fix: x\n\nSigned-off-by: Dev <dev@example.com>"
    commits = [
        _commit(f"{i:040x}", message=signed) for i in range(mod.COMMIT_LISTING_CAP)
    ]
    fake = FakeGh(commits)
    assert _run(monkeypatch, fake, _pr(), tmp_path) == 1
    assert "Squash" in summary.read_text()


def test_pipe_in_subject_does_not_break_the_table(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, summary: Path
) -> None:
    fake = FakeGh([_commit("a" * 40, message="fix: a | b")])
    assert _run(monkeypatch, fake, _pr(), tmp_path) == 1
    assert "fix: a \\| b" in summary.read_text()


def test_empty_commit_listing_fails(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, summary: Path
) -> None:
    # No commit seen is not the same as every commit signed off.
    fake = FakeGh([])
    assert _run(monkeypatch, fake, _pr(), tmp_path) == 1
    assert "no commits" in summary.read_text()


# --- events -------------------------------------------------------------------


@pytest.mark.parametrize("event", ["merge_group", "push"])
def test_non_pull_request_event_fails(
    event: str, tmp_path: Path, summary: Path
) -> None:
    # The workflow passes merge_group without the script; the script itself
    # only knows how to check a pull_request payload.
    code = mod.main(
        [
            "--event-name",
            event,
            "--event-path",
            str(tmp_path / "e.json"),
            "--repo",
            REPO,
        ]
    )
    assert code == 1


# --- workflow wiring ----------------------------------------------------------


def test_workflow_uses_pull_request_not_target_and_read_only_token() -> None:
    # Called only by sdk-gate.yaml (FND-5739), so the events are the gate's.
    workflow = load_workflow("dco.yaml")
    assert list(triggers(workflow)) == ["workflow_call"]
    assert set(workflow["permissions"].values()) == {"read"}
    gate = load_workflow("sdk-gate.yaml")
    events = triggers(gate)
    assert "pull_request" in events
    assert "merge_group" in events
    assert "pull_request_target" not in events
    caller = job(gate, "dco")
    assert caller["uses"] == "./.github/workflows/dco.yaml"
    assert set(caller["permissions"].values()) == {"read"}


def _dco_job() -> Doc:
    return job(load_workflow("dco.yaml"), "dco")


def test_workflow_runs_the_script_from_the_pr_base_commit() -> None:
    # The merge ref (checkout's default) would let a PR edit its own judge.
    checkout = step_named(_dco_job(), "Checkout scripts from the PR base")
    assert checkout["with"]["ref"] == "${{ github.event.pull_request.base.sha }}"
    assert checkout["with"]["persist-credentials"] is False


def test_workflow_exempt_associations_match_the_script() -> None:
    condition = _dco_job()["env"]["CHECK_COMMITS"]
    listed = re.search(r"fromJSON\('(\[[^']*\])'\)", condition)
    assert listed is not None, condition
    assert frozenset(json.loads(listed.group(1))) == mod.EXEMPT_ASSOCIATIONS
    assert "github.event.pull_request.user.type != 'Bot'" in condition
    assert (
        "github.event.pull_request.head.repo.full_name != github.repository"
        in condition
    )
    assert "github.event_name == 'pull_request'" in condition


def test_workflow_gates_checkout_and_script_on_the_same_condition() -> None:
    dco = _dco_job()
    gate = "env.CHECK_COMMITS == 'true'"
    assert step_named(dco, "Checkout scripts from the PR base")["if"] == gate
    assert step_named(dco, "Check commit sign-offs")["if"] == gate
    passing = step_named(dco, "Pass exempt author or merge queue")
    assert passing["if"] == "env.CHECK_COMMITS != 'true'"
    assert "dco_check.py" not in passing["run"]


def test_workflow_pass_step_names_the_head_repo() -> None:
    # A same-repo PR passes in this step, not the script, so the step's own
    # summary must show the head repo that exempted it.
    passing = step_named(_dco_job(), "Pass exempt author or merge queue")
    assert (
        passing["env"]["HEAD_REPO"]
        == "${{ github.event.pull_request.head.repo.full_name }}"
    )
    assert "${HEAD_REPO}" in passing["run"]
