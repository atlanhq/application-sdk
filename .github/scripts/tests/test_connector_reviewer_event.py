"""connector-reviewer: who may start a run and with which words: the event gate, permissions, admission, reactions, /review dismiss and /review waive."""

from __future__ import annotations

import http.client
import json
from pathlib import Path
from typing import Any
from urllib.error import URLError

import pytest
from _connector_reviewer_fixtures import *  # noqa: F403 - pytest collects the shared fixtures from here
from _connector_reviewer_support import (
    LEAD_ID,
    REPO,
    SAME_REPO_PR,
    SRC_V2_NEXT,
    Script,
    _CliGitHub,
    _comment,
    _dismiss_event,
    _event_file,
    _factory,
    _review_script,
    _round_two_elsewhere,
    cfg_for,
    decide,
    decode_state,
    fake_github,
    principles_of,
    response,
    state_of,
    tool_call,
)
from connector_reviewer import event as event_mod
from connector_reviewer import github as github_mod
from connector_reviewer import review as review_mod
from connector_reviewer.config import TRUSTED_APPS, Config, load_config
from connector_reviewer.findings import Finding, PRState
from connector_reviewer.github import GitHub, GitHubError, safe_body
from connector_reviewer.principles import (
    PrincipleSet,
)
from connector_reviewer.review import (
    SUMMARY_MARKER,
    RunResult,
    render_summary,
    run,
    verdict_status,
)

# ---- event gate ----------------------------------------------------------------------------------------------


def _pr_event(action="synchronize", draft=False, head_repo=REPO):
    return {
        "action": action,
        "pull_request": {
            "number": 7,
            "draft": draft,
            "head": {"repo": {"full_name": head_repo}},
        },
    }


@pytest.mark.parametrize("name", ["pull_request", "pull_request_target"])
@pytest.mark.parametrize(
    "action", ["opened", "synchronize", "reopened", "ready_for_review"]
)
def test_a_push_never_triggers_a_review(name, action):
    d = decide(name, _pr_event(action=action), REPO)
    assert not d.run and "only when invoked" in d.reason


def test_maintainer_comment_triggers_and_force_is_parsed():
    assert decide("issue_comment", _comment("/review"), REPO).run
    # A note goes on the next line: every word on the command's line is an
    # option, so a typo of one is never read as prose (lens F-b64eec).
    d = decide("issue_comment", _comment("/review force\nplease"), REPO)
    assert d.run and d.force


@pytest.mark.parametrize(
    "event",
    [
        _comment("/review", user_type="Bot"),
        _comment("please /review"),
        _comment("/review", on_pr=False),
        _comment("/reviewfoo"),
        _comment("@connector-reviewer"),
    ],
)
def test_untrusted_or_unaddressed_comments_do_not_trigger(event):
    d = decide("issue_comment", event, REPO)
    assert not d.run and not d.reply  # and nothing is said back


# ---- who may ask: live permission, trusted Apps, forks (FND-5310) ------------------


def _roles(**push: bool):
    """A `can_push` that knows the given logins and records who it was asked about."""
    asked: list[str] = []

    def can_push(login: str) -> bool:
        asked.append(login)
        return push[login]

    return can_push, asked


@pytest.mark.parametrize(
    "assoc", ["OWNER", "MEMBER", "COLLABORATOR", "CONTRIBUTOR", "NONE"]
)
def test_the_live_permission_decides_not_the_author_association(assoc):
    """`MEMBER` is any member of the organisation, even one with only Read here;
    the role on this repository is what counts, whatever the association says."""
    can_push, asked = _roles(writer=True, reader=False)
    ok = decide(
        "issue_comment",
        _comment("/review", assoc=assoc, login="writer"),
        REPO,
        can_push=can_push,
    )
    assert ok.run and ok.actor == "writer"
    no = decide(
        "issue_comment",
        _comment("/review", assoc=assoc, login="reader"),
        REPO,
        can_push=can_push,
    )
    assert not no.run and no.reason == event_mod.ROLE_REFUSAL
    assert no.reply and no.pr == 7 and no.comment_id == 555  # told why, once
    assert asked == ["writer", "reader"]


@pytest.mark.parametrize(
    "body",
    [
        "/review",
        "/review force",
        "/review dismiss F-1a2b3c fine",
        "/review recheck F-1a2b3c",
        "/review waive shipping the fix first",
    ],
)
def test_every_command_needs_write_access(body):
    can_push, _ = _roles(reader=False)
    d = decide("issue_comment", _comment(body, login="reader"), REPO, can_push=can_push)
    assert not d.run and d.reason == event_mod.ROLE_REFUSAL
    assert not (d.dismiss or d.recheck or d.waive or d.force)


def test_a_permission_lookup_that_fails_is_a_refusal_never_a_pass():
    def broken(login: str) -> bool:
        raise GitHubError("GET /collaborators/dev/permission: HTTP 502")

    d = decide("issue_comment", _comment("/review"), REPO, can_push=broken)
    assert not d.run and d.reason == event_mod.ROLE_UNKNOWN and d.reply
    # No lookup at all (nothing to ask) is a refusal too, as is a comment with no login.
    assert not event_mod.decide("issue_comment", _comment("/review"), REPO).run
    assert not decide("issue_comment", _comment("/review", login=""), REPO).run


@pytest.mark.parametrize(
    "error",
    [
        URLError("[Errno 8] nodename nor servname provided"),
        TimeoutError("The read operation timed out"),
        ConnectionResetError(54, "Connection reset by peer"),
        http.client.IncompleteRead(b"{"),
        json.JSONDecodeError("Expecting value", "<html>", 0),
    ],
)
def test_a_permission_lookup_that_cannot_reach_github_is_a_refusal(error: Exception):
    """urlopen raises DNS, reset and timeout failures as they are, not as
    GitHubError; a reply can also be cut short or not be JSON. Each is a
    refusal with a reply, never a crash of `decide`."""

    def transport(method: str, path: str, body: Any, accept: str):
        raise error

    gh = GitHub("o/r", token="t", transport=transport)
    d = decide("issue_comment", _comment("/review"), REPO, can_push=gh.can_push)
    assert not d.run and d.reason == event_mod.ROLE_UNKNOWN and d.reply


def test_the_status_lookup_reads_past_the_first_page():
    """The combined status lists 100 contexts a page; the reviewer's can sit
    on a later one."""
    seen: list[str] = []
    others = [{"context": f"ci/{i}", "state": "success"} for i in range(100)]
    ours = {"context": "connector-reviewer", "state": "pending", "target_url": "u"}

    def transport(method: str, path: str, body: Any, accept: str):
        seen.append(path)
        page = int(path.rsplit("page=", 1)[1])
        statuses = others if page == 1 else [ours]
        return 200, json.dumps({"total_count": 101, "statuses": statuses})

    gh = GitHub("o/r", token="t", transport=transport)
    assert gh.status_of("h1", "connector-reviewer") == ours
    assert seen == [
        "/repos/o/r/commits/h1/status?per_page=100&page=1",
        "/repos/o/r/commits/h1/status?per_page=100&page=2",
    ]
    # Not there: stops at total_count, and at a short page.
    seen.clear()
    assert gh.status_of("h1", "lint") is None and len(seen) == 2

    # A server that always answers a full page is read at most STATUS_PAGES times.
    seen.clear()

    def endless(method: str, path: str, body: Any, accept: str):
        seen.append(path)
        return 200, json.dumps({"statuses": others})

    gh = GitHub("o/r", token="t", transport=endless)
    assert gh.status_of("h1", "connector-reviewer") is None
    assert len(seen) == github_mod.STATUS_PAGES


def test_commit_messages_are_read_past_the_first_100():
    """A revert marker in commit 180 is seen; GitHub's 250-commit list is read
    in three pages and no more."""
    seen: list[str] = []
    messages = [f"change {i}" for i in range(250)]
    messages[179] = "Revert x\n\nThis reverts commit abc1234."

    def transport(method: str, path: str, body: Any, accept: str):
        seen.append(path)
        page = int(path.rsplit("page=", 1)[1])
        chunk = messages[(page - 1) * 100 : page * 100]
        return 200, json.dumps([{"commit": {"message": m}} for m in chunk])

    gh = GitHub("o/r", token="t", transport=transport)
    got = gh.pr_commit_messages(5)
    assert got == messages and len(seen) == 3
    assert seen[0] == "/repos/o/r/pulls/5/commits?per_page=100&page=1"


def test_the_client_reads_write_access_from_the_collaborator_permission_api():
    seen: list[str] = []

    def transport(method: str, path: str, body: Any, accept: str):
        seen.append(f"{method} {path}")
        role = {"writer": True, "reader": False}.get(path.split("/")[-2])
        if role is None:
            return 404, '{"message": "Not Found"}'
        perms = {"pull": True, "push": role, "admin": False}
        return 200, json.dumps({"permission": "x", "user": {"permissions": perms}})

    gh = GitHub("o/r", token="t", transport=transport)
    assert gh.can_push("writer") is True and gh.can_push("reader") is False
    assert seen[0] == "GET /repos/o/r/collaborators/writer/permission"
    with pytest.raises(GitHubError):  # not a collaborator: the caller refuses
        gh.can_push("stranger")
    # A reply without the field is no access.
    empty = GitHub("o/r", token="t", transport=lambda *a: (200, "{}"))
    assert empty.can_push("writer") is False


def test_the_client_reads_admin_from_the_collaborator_permission_api():
    """Only `user.permissions.admin` true is an admin: Maintain and Write are not."""

    def transport(method: str, path: str, body: Any, accept: str):
        login = path.split("/")[-2]
        perms = {
            "owner": {"pull": True, "push": True, "maintain": True, "admin": True},
            "maintainer": {
                "pull": True,
                "push": True,
                "maintain": True,
                "admin": False,
            },
            "writer": {"pull": True, "push": True, "admin": False},
        }.get(login)
        if perms is None:
            return 404, '{"message": "Not Found"}'
        return 200, json.dumps({"permission": "x", "user": {"permissions": perms}})

    gh = GitHub("o/r", token="t", transport=transport)
    assert gh.is_admin("owner") is True
    assert gh.is_admin("maintainer") is False and gh.is_admin("writer") is False
    with pytest.raises(GitHubError):  # not a collaborator: the caller refuses
        gh.is_admin("stranger")
    empty = GitHub("o/r", token="t", transport=lambda *a: (200, "{}"))
    assert empty.is_admin("owner") is False


@pytest.mark.parametrize("app", TRUSTED_APPS)
def test_a_trusted_app_may_ask_with_no_role_lookup(app):
    def never(login: str) -> bool:
        raise AssertionError("an App has no collaborator role to read")

    event = _comment("/review force", user_type="Bot", login=f"{app}[bot]", app=app)
    d = decide("issue_comment", event, REPO, can_push=never)
    assert d.run and d.force and d.actor == f"{app}[bot]"


@pytest.mark.parametrize(
    "event",
    [
        # A bot GitHub attributes to no App.
        _comment("/review", user_type="Bot", login="atlan-app-fleet[bot]"),
        # An App that is not on the list.
        _comment("/review", user_type="Bot", login="some-app[bot]", app="some-app"),
        # A listed App, but the comment's author is another account.
        _comment("/review", user_type="Bot", login="evil[bot]", app="atlan-app-fleet"),
        _comment(
            "/review", user_type="Bot", login="atlan-app-fleet", app="atlan-app-fleet"
        ),
        # A listed login, attributed to an App that is not listed.
        _comment("/review", user_type="Bot", login="atlan-app-fleet[bot]", app="evil"),
        # A person whose comment merely carries an App attribution is judged as a person.
        _comment("/review", login="reader", app="atlan-app-fleet"),
        _comment("/review", user_type="Bot", login="x[bot]", app="Not A Slug"),
    ],
)
def test_any_other_bot_is_refused_without_a_reply(event):
    can_push, _ = _roles(reader=False)
    d = decide("issue_comment", event, REPO, can_push=can_push)
    assert not d.run
    if event["comment"]["user"]["type"] == "Bot":
        assert d.reason == event_mod.BOT_REFUSAL and not d.reply  # no reply loop


def test_trusted_apps_come_from_the_config():
    shipped = load_config(Path(__file__).resolve().parents[2] / "connector-reviewer")
    assert (
        tuple(shipped.trusted_apps)
        == TRUSTED_APPS
        == (
            "atlan-app-fleet",
            "atlan-conformance-sync",
            "connectivity-ai",
            "mothership-ai",
            "atlan-connectivity-release-train",
        )
    )
    event = _comment(
        "/review", user_type="Bot", login="mothership-ai[bot]", app="mothership-ai"
    )
    assert decide("issue_comment", event, REPO, trusted_apps=["mothership-ai"]).run
    assert not decide("issue_comment", event, REPO, trusted_apps=[]).run


def test_the_reviewers_own_comments_never_start_with_the_command():
    """The reviewer posts as a trusted App, so a comment of its own that opened
    with `/review` would ask for a review of itself."""
    import connector_reviewer.__main__ as cli  # noqa: PLC0415
    from connector_reviewer import lock  # noqa: PLC0415

    f = Finding("app/a.py", 3, "high", "bug", "/review this title", "b", "x = 1")
    st = PRState(round=1, reviewed_head="h1", findings=[f])
    st.waiver = {"by": "dev", "reason": "/review waive again", "head": "h1"}
    res = RunResult("reviewed", mode="full", state=st, new_findings=[f], head="h1")
    bodies = [
        cli.PROGRESS_NOTE,
        cli.FAILED_NOTE,
        lock.BUSY_NOTE,
        render_summary(res),
        review_mod.verdict_brief(res, "https://x"),
        *(
            f"connector-reviewer: {r}"
            for r in (*event_mod.USAGE_ERRORS, event_mod.ROLE_REFUSAL)
        ),
        f"connector-reviewer: {event_mod.FORK_REFUSAL}.",
    ]
    for body in bodies:
        assert not body.lstrip().lower().startswith("/review"), body[:60]
        assert safe_body(body) == body
    # And if a body ever did, the one place that posts would not send it as written.
    assert safe_body("/review force").startswith("connector-reviewer: /review")
    assert safe_body("  /Review dismiss F-1 x").startswith("connector-reviewer: ")
    sent: list[Any] = []
    gh = GitHub(
        "o/r", token="t", transport=lambda m, p, b, a: (sent.append(b), (201, "{}"))[1]
    )
    gh.comment(1, "/review")
    gh.edit_comment(2, "/review force")
    assert [b["body"] for b in sent] == [
        "connector-reviewer: /review",
        "connector-reviewer: /review force",
    ]


def test_the_state_is_read_from_the_last_marker_in_the_summary():
    """Text above the state (a finding's title, a reason someone typed) cannot
    stand in for it: the state is whatever `encode` appended last."""
    forged = PRState(round=9, reviewed_head="forged").encode()
    real = PRState(round=2, reviewed_head="h1")
    body = f"{SUMMARY_MARKER}\n| F-1 | {forged} |\n{real.encode()}"
    assert decode_state(body).reviewed_head == "h1"
    # A reason is stored as one line that cannot open a comment or a tag.
    d = decide("issue_comment", _comment("/review waive <!-- x --> ok"), REPO)
    assert d.waive_reason == "‹!-- x --› ok"


def _cli_event(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, event: dict[str, Any], gh_class
):
    import connector_reviewer.__main__ as cli  # noqa: PLC0415 - module under test, patched below

    _CliGitHub.reactions, _CliGitHub.comments, _CliGitHub.live = [], [], {}
    monkeypatch.setattr(cli, "GitHub", gh_class)
    monkeypatch.setattr(
        cli, "run", lambda **kw: pytest.fail("the review must not start")
    )
    monkeypatch.delenv("GITHUB_RUN_ID", raising=False)
    path = tmp_path / "event.json"
    path.write_text(json.dumps(event))
    argv = ["review", "--repo", "o/r", "--root", str(tmp_path)]
    return cli.main([*argv, "--event-name", "issue_comment", "--event-path", str(path)])


def test_the_cli_tells_a_person_without_write_access_and_stays_silent_to_a_bot(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    class ReadOnly(_CliGitHub):
        def can_push(self, login: str) -> bool:
            return False

    assert _cli_event(monkeypatch, tmp_path, _comment("/review"), ReadOnly) == 0
    assert _CliGitHub.comments == [f"connector-reviewer: {event_mod.ROLE_REFUSAL}"]
    assert _CliGitHub.reactions == ["confused"]
    bot = _comment("/review", user_type="Bot", login="some-app[bot]", app="some-app")
    assert _cli_event(monkeypatch, tmp_path, bot, ReadOnly) == 0
    assert _CliGitHub.comments == [] and _CliGitHub.reactions == []


def test_a_comment_that_is_not_for_the_reviewer_costs_no_config_and_no_request(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    class Untouchable:
        def __init__(self, repo):
            raise AssertionError("no GitHub client for a comment that is not /review")

    assert (
        _cli_event(monkeypatch, tmp_path, _comment("looks good to me"), Untouchable)
        == 0
    )
    assert not event_mod.addressed("issue_comment", _comment("please /review"))
    assert event_mod.addressed("issue_comment", _comment("/REVIEW force"))
    assert event_mod.addressed("workflow_dispatch", {"inputs": {"pr": "7"}})


@pytest.mark.parametrize("body", ["/review", "/review force", "/review waive urgent"])
def test_a_pull_request_from_a_fork_is_refused_with_a_short_reply(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, body
):
    class Forked(_CliGitHub):
        def pr(self, number):
            return dict(
                SAME_REPO_PR, head={"sha": "abc", "repo": {"full_name": "someone/r"}}
            )

    assert _cli_event(monkeypatch, tmp_path, _comment(body), Forked) == 0
    assert _CliGitHub.comments == [f"connector-reviewer: {event_mod.FORK_REFUSAL}."]
    assert _CliGitHub.reactions == ["eyes", "confused"]


def test_a_head_repository_that_cannot_be_read_counts_as_a_fork():
    assert not event_mod.is_fork(SAME_REPO_PR, "o/r")
    assert event_mod.is_fork(dict(SAME_REPO_PR, head={"sha": "a", "repo": None}), "o/r")
    assert event_mod.is_fork(dict(SAME_REPO_PR, head={"sha": "a"}), "o/r")
    assert event_mod.is_fork(
        {"head": {"repo": {"full_name": "x/r"}}, "base": {}}, "o/r"
    )
    assert not event_mod.is_fork(
        {"head": {"repo": {"full_name": "o/r"}}, "base": {}}, "o/r"
    )


# ---- re-review admission -------------------------------------------------------------------------------------


def test_new_commits_are_reviewed_however_many_rounds_came_back_clean(repo: Path):
    gh = fake_github()
    st = PRState(
        reviewed_head="h0",
        model="gpt-6-luna",
        config_hash="test",
        round=2,
        dry_rounds=4,
    )
    gh.comments.append(
        {
            "id": 1,
            "body": SUMMARY_MARKER + st.encode(),
            "user": {"login": "atlan-app-fleet[bot]"},
        }
    )
    gh.status = "diverged"  # h0 is not an ancestor: full review of b0..h1
    res = run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        principles=PrincipleSet(),
        client_factory=_factory(Script()),
    )
    assert res.action == "reviewed"


def test_round_cap_defaults_to_five():
    assert Config().max_rounds == 5


# ---- invocation feedback: reactions and "nothing to do" -------------------------------------------------------


@pytest.mark.parametrize(
    "outcome, expected",
    [
        (RunResult("reviewed"), ["eyes", "rocket"]),
        (RunResult("skipped", reason="head abc already reviewed"), ["eyes", "+1"]),
        (RunResult("reviewed", incomplete=["b: fatal"]), ["eyes", "confused"]),
    ],
)
def test_the_author_sees_eyes_then_the_outcome(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, outcome: RunResult, expected
):
    import connector_reviewer.__main__ as cli  # noqa: PLC0415 - module under test, patched below

    _CliGitHub.reactions, _CliGitHub.comments, _CliGitHub.live = [], [], {}
    monkeypatch.setattr(cli, "GitHub", _CliGitHub)
    seen: dict[str, Any] = {}
    monkeypatch.setattr(cli, "run", lambda **kw: seen.update(kw) or outcome)
    monkeypatch.setenv("GITHUB_RUN_ID", "105")
    monkeypatch.setenv("GITHUB_REPOSITORY", "o/r")
    monkeypatch.setenv("GITHUB_SERVER_URL", "https://github.com")
    root = str(Path(__file__).resolve().parents[3])
    cli.main(
        [
            "review",
            "--repo",
            "o/r",
            "--root",
            root,
            "--event-name",
            "issue_comment",
            "--event-path",
            _event_file(tmp_path),
        ]
    )
    assert _CliGitHub.reactions == expected
    run_url = "https://github.com/o/r/actions/runs/105"
    assert (
        seen["run_url"] == run_url
    )  # the review links its verdict and history to this run
    # While it runs, a note links the live log; once connector-reviewer has answered, the note is gone.
    assert _CliGitHub.comments[0].startswith(
        "⏳ **connector-reviewer is reviewing this PR**"
    )
    assert run_url in _CliGitHub.comments[0]
    assert not any(b.startswith("⏳") for b in _CliGitHub.live.values())
    if outcome.action == "skipped":
        assert list(_CliGitHub.live.values()) == [
            "connector-reviewer: nothing to review — head abc already reviewed."
        ]


def test_a_crash_turns_the_running_note_into_a_failure_note(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    import connector_reviewer.__main__ as cli  # noqa: PLC0415 - module under test, patched below

    _CliGitHub.reactions, _CliGitHub.comments, _CliGitHub.live = [], [], {}
    monkeypatch.setattr(cli, "GitHub", _CliGitHub)

    def boom(**kw):
        raise RuntimeError("connector-reviewer bug")

    monkeypatch.setattr(cli, "run", boom)
    monkeypatch.setenv("GITHUB_RUN_ID", "105")
    monkeypatch.setenv("GITHUB_REPOSITORY", "o/r")
    root = str(Path(__file__).resolve().parents[3])
    args = ["review", "--repo", "o/r", "--root", root, "--event-name", "issue_comment"]
    with pytest.raises(RuntimeError):
        cli.main([*args, "--event-path", _event_file(tmp_path)])
    [note] = _CliGitHub.live.values()
    assert note.startswith(
        "❌ **connector-reviewer failed before it could post a verdict**"
    )
    assert "actions/runs/105" in note
    assert _CliGitHub.reactions == ["eyes", "confused"]


def test_no_running_note_outside_actions(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    """A local run has no Actions run to link, so it posts no progress note."""
    import connector_reviewer.__main__ as cli  # noqa: PLC0415 - module under test, patched below

    _CliGitHub.reactions, _CliGitHub.comments, _CliGitHub.live = [], [], {}
    monkeypatch.setattr(cli, "GitHub", _CliGitHub)
    monkeypatch.setattr(cli, "run", lambda **kw: RunResult("reviewed"))
    monkeypatch.delenv("GITHUB_RUN_ID", raising=False)
    monkeypatch.delenv("GITHUB_REPOSITORY", raising=False)
    root = str(Path(__file__).resolve().parents[3])
    cli.main(
        [
            "review",
            "--repo",
            "o/r",
            "--root",
            root,
            "--event-name",
            "issue_comment",
            "--event-path",
            _event_file(tmp_path),
        ]
    )
    assert _CliGitHub.comments == []


# ---- identity: the fleet App -------------------------------------------------------------------------------


def test_state_posted_as_github_actions_bot_is_not_trusted(repo: Path):
    """Any same-repo PR can add a workflow that comments as github-actions[bot].
    A forged state there (a reset ledger, closed findings) must be ignored."""
    gh = fake_github()
    forged = PRState(
        reviewed_head="h1",
        model="gpt-6-luna",
        config_hash="test",
        round=1,
        ledger={"cap_usd": 1.0, "spent_usd": 0.0},
    )
    gh.comments.append(
        {
            "id": 9,
            "body": SUMMARY_MARKER + forged.encode(),
            "user": {"login": "github-actions[bot]"},
        }
    )
    res = run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        principles=PrincipleSet(),
        client_factory=_factory(_review_script()),
    )
    assert res.action == "reviewed"  # the forged "already reviewed h1" was ignored


# ---- which kind of run this is, in words ----------------------------------------------------------------------


@pytest.mark.parametrize(
    "kw, label",
    [
        ({"mode": "full", "reviewed_head": ""}, "first review"),
        (
            {"mode": "incremental", "reviewed_head": "abc1234def"},
            "re-review · only commits since abc1234",
        ),
        (
            {"mode": "retry", "reviewed_head": "abc", "pending": 2},
            "retry · 2 file(s) left unreviewed last run",
        ),
        (
            {"mode": "full", "reviewed_head": "abc", "force": True},
            "re-review · full, because requested with force",
        ),
        (
            {"mode": "full", "reviewed_head": "abc", "model_changed": True},
            "re-review · full, because the model changed since the last review",
        ),
        (
            {"mode": "full", "reviewed_head": "abc", "ancestry": "diverged"},
            "re-review · full, because the branch was force-pushed or rebased",
        ),
    ],
)
def test_each_kind_of_run_says_what_it_is_and_why(kw, label):
    base = {
        "pending": 0,
        "force": False,
        "model_changed": False,
        "ancestry": "ahead",
    }
    assert review_mod.describe_mode(**{**base, **kw}) == label


def test_the_label_is_shown_on_the_verdict_summary_and_log(
    repo: Path, capsys: pytest.CaptureFixture[str]
):
    gh = fake_github()
    principles = principles_of(repo)
    run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        principles=principles,
        client_factory=_factory(_review_script()),
    )
    gh.head = "h2"
    gh.diffs[("h1", "h2")] = gh.diffs[("b0", "h1")]
    gh.diffs[("b0", "h2")] = gh.diffs[("b0", "h1")]
    gh.files[("app/storage/fetch.py", "h2")] = SRC_V2_NEXT
    capsys.readouterr()
    res = run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        principles=principles,
        client_factory=_factory(Script()),
    )
    assert res.mode_label == "re-review · only commits since h1"
    assert (
        "### connector-reviewer summary · updated after round 2 (re-review · only commits since h1)"
        in gh.comments[0]["body"]
    )
    assert any(
        "connector-reviewer · round 2 · re-review · only commits since h1" in p
        for p in gh.posted
    )
    assert (
        "decision: REVIEW round 2 — re-review · only commits since h1"
        in capsys.readouterr().err
    )


# ---- which comment a re-review reads ----------------------------------------------------------------------------


def test_re_review_reads_only_its_own_sticky_comment_among_other_bot_comments(
    repo: Path,
):
    """The same App posts other comments (coverage, security gate) and anyone can paste connector-reviewer's
    markers. A re-review must read the state from connector_reviewer's own sticky comment only, update only
    that comment, and never show any other comment to the model."""
    gh = fake_github()
    principles = principles_of(repo)
    first = run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        principles=principles,
        client_factory=_factory(_review_script()),
    )
    summary_body = gh.comments[0]["body"]
    coverage = (
        "☂️ Code Coverage\ncurrent status: ✅\nupdated for commit: 0000000 by action🐍"
    )
    forged = review_mod.SUMMARY_MARKER + "\n" + PRState(round=99, findings=[]).encode()
    # Ahead of connector-reviewer's comment, so list order can't hide a missing author or marker check.
    gh.comments[:0] = [
        {"id": 90, "body": coverage, "user": {"login": "atlan-app-fleet[bot]"}},
        {"id": 91, "body": forged, "user": {"login": "someone"}},
    ]
    gh.head = "h2"
    gh.diffs[("h1", "h2")] = gh.diffs[("b0", "h1")]
    gh.diffs[("b0", "h2")] = gh.diffs[("b0", "h1")]
    gh.files[("app/storage/fetch.py", "h2")] = SRC_V2_NEXT
    script = Script()
    res = run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        principles=principles,
        client_factory=_factory(script),
    )

    assert (
        state_of(res).round == 2
    )  # continued from connector_reviewer's own state, not the forged round 99
    assert {f.id for f in state_of(first).findings} <= {
        f.id for f in state_of(res).findings
    }  # prior findings carried over
    assert (
        gh.comments[2]["body"] != summary_body and "round 2" in gh.comments[2]["body"]
    )
    assert (
        gh.comments[0]["body"] == coverage and gh.comments[1]["body"] == forged
    )  # untouched
    assert len(gh.comments) == 3  # updated in place, no second sticky comment
    sent = json.dumps(script.requests + script.approach_requests)
    assert (
        "Code Coverage" not in sent
        and PRState(round=99, findings=[]).encode() not in sent
    )


def test_a_verified_fix_records_its_round_and_how(repo: Path):
    f = Finding("a.py", 3, "high", "bug", "Off by one", "b", "e1", round=1)
    st = PRState(round=2, findings=[f], history=[])
    f.status, f.fixed_round, f.fixed_by = "fixed", 2, "verified"
    body = render_summary(RunResult("reviewed", mode="incremental", state=st))
    assert "| round 1 | round 2 | verified fixed |" in body


def test_state_from_before_history_was_recorded_still_renders():
    """A PR reviewed by an older connector-reviewer has findings without fixed_round/fixed_by and history rows
    without label/base/blocking: it must decode and render, not crash."""
    old = PRState(
        round=1,
        findings=[
            Finding("a.py", 3, "high", "bug", "Off by one", "b", "e1", status="fixed")
        ],
        history=[
            {
                "round": 1,
                "head": "h1",
                "mode": "full",
                "new": 1,
                "resolved": 0,
                "usd": 0.01,
                "calls": 3,
            }
        ],
    )
    raw = json.loads(json.dumps(__import__("dataclasses").asdict(old)))
    for fd in raw["findings"]:
        del fd["fixed_round"], fd["fixed_by"]
    blob = (
        __import__("base64")
        .b64encode(__import__("zlib").compress(json.dumps(raw).encode()))
        .decode()
    )
    st = decode_state(f"<!-- connector-reviewer-state:{blob} -->")
    body = render_summary(RunResult("reviewed", mode="full", state=st))
    assert (
        "| round 1 | — | — |" in body
    )  # resolved, but when and how were never recorded
    assert "| 1 | full | `h1` | 1 | 0 | — | $0.010 |" in body


def test_round_history_is_bounded(repo: Path):
    gh = fake_github()
    principles = principles_of(repo)
    run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        principles=principles,
        client_factory=_factory(_review_script()),
    )
    st = decode_state(gh.comments[0]["body"])
    st.history = [dict(st.history[0], round=i) for i in range(1, 40)]
    gh.comments[0]["body"] = review_mod.SUMMARY_MARKER + "\n" + st.encode()
    gh.head = "h2"
    gh.diffs[("h1", "h2")] = gh.diffs[("b0", "h1")]
    gh.diffs[("b0", "h2")] = gh.diffs[("b0", "h1")]
    gh.files[("app/storage/fetch.py", "h2")] = SRC_V2_NEXT
    res = run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        principles=principles,
        client_factory=_factory(Script()),
        force=True,
    )
    assert len(state_of(res).history) == review_mod.MAX_HISTORY
    assert state_of(res).history[-1]["label"] == res.mode_label


# ---- /review dismiss ------------------------------------------------------------------------------------------------


def test_dismiss_is_parsed_with_ids_and_a_required_reason():
    d = decide(
        "issue_comment",
        _dismiss_event("/review dismiss F-1a2b3c F-00ff00 we log this upstream"),
        "o/r",
    )
    assert d.run and d.dismiss == ["F-1a2b3c", "F-00ff00"]
    assert d.dismiss_reason == "we log this upstream"
    assert (d.actor, d.pr_author) == ("reviewer", "author")
    for bad in ("/review dismiss F-1a2b3c", "/review dismiss because"):
        d = decide("issue_comment", _dismiss_event(bad), "o/r")
        assert not d.run and "usage" in d.reason


def _reviewed(repo: Path):
    gh = fake_github()
    res = run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        principles=principles_of(repo),
        client_factory=_factory(_review_script()),
    )
    return gh, state_of(res).findings[0]


def test_a_reviewer_can_dismiss_a_finding_and_the_pr_becomes_ready(repo: Path):
    gh, f = _reviewed(repo)
    calls_before = len(gh.statuses)
    res = review_mod.dismiss(
        gh,
        1,
        [f.id],
        "accepted risk, tracked separately",
        actor="reviewer",
    )
    assert res.action == "dismissed"
    st = decode_state(gh.comments[0]["body"])
    kept = {x.id: x for x in st.findings}[f.id]
    assert (kept.status, kept.fixed_by, kept.dismissed_by) == (
        "wontfix",
        "dismissed",
        "reviewer",
    )
    body = gh.comments[0]["body"]
    assert "✅ **Ready to merge**" in body
    assert "dismissed by @reviewer: accepted risk, tracked separately" in body
    assert "dismiss · " + f.id + " by @reviewer" in body.split("🕘 Round history")[1]
    assert (
        gh.statuses[-1]["state"] == "success" and len(gh.statuses) == calls_before + 1
    )
    assert gh.statuses[-1]["sha"] == "h1"  # the reviewed head, never an unreviewed one


def test_a_trusted_app_that_authored_the_pr_can_dismiss_its_own_blocking_finding(
    repo: Path,
):
    """The author may dismiss, an App as a person: the reason is on record."""
    gh, f = _reviewed(repo)
    bot = "atlan-app-fleet[bot]"
    d = decide(
        "issue_comment",
        _dismiss_event(f"/review dismiss {f.id} fine", actor=bot, author=bot)
        | {
            "comment": {
                "id": 7,
                "body": f"/review dismiss {f.id} fine",
                "user": {"type": "Bot", "login": bot},
                "performed_via_github_app": {"slug": "atlan-app-fleet"},
            }
        },
        "o/r",
    )
    assert d.run and (d.actor, d.pr_author) == (bot, bot)
    res = review_mod.dismiss(gh, 1, d.dismiss, d.dismiss_reason, actor=d.actor)
    assert res.action == "dismissed"


# ---- /review waive (FND-5310) ---------------------------------------------------------


def test_waive_is_parsed_and_needs_a_reason():
    d = decide(
        "issue_comment",
        _dismiss_event(
            "/review waive hotfix, findings tracked in FND-1", actor="author"
        ),
        "o/r",
    )
    assert d.run and d.waive and not (d.dismiss or d.recheck or d.force)
    assert d.waive_reason == "hotfix, findings tracked in FND-1"
    # The command parses for the author too: `review.waive` refuses them (FND-5706).
    assert (d.actor, d.pr_author) == ("author", "author")
    for bad in ("/review waive", "/review waive   "):
        no = decide("issue_comment", _dismiss_event(bad), "o/r")
        assert not no.run and no.reason == event_mod.WAIVE_USAGE and no.reply
    long = decide("issue_comment", _dismiss_event("/review waive " + "x" * 400), "o/r")
    assert len(long.waive_reason) == 300


def test_a_waive_turns_the_head_green_and_says_who_and_why(repo: Path):
    gh, f = _reviewed(repo)
    assert gh.statuses[-1]["state"] == "failure"
    res = review_mod.waive(
        gh, 1, "hotfix first, fix tracked", actor="lead", actor_id=LEAD_ID
    )
    assert res.action == "waived" and not res.calls  # no model call
    assert gh.statuses[-1] == {
        "sha": "h1",
        "state": "success",
        "description": "waived by @lead: hotfix first, fix tracked",
        "url": "https://github.test/c/1",
    }
    body = gh.comments[0]["body"]
    st = decode_state(body)
    assert st.waiver == {
        "by": "lead",
        "by_id": LEAD_ID,
        "reason": "hotfix first, fix tracked",
        "head": "h1",
    }
    assert st.history[-1]["mode"] == "waive" and st.history[-1]["head"] == "h1"
    assert "waive · by @lead" in body.split("🕘 Round history")[1]
    assert "✅ **Waived by @lead:** hotfix first, fix tracked (at `h1`)" in body
    assert "1 open finding(s) were **not resolved**" in body
    # The finding is still open and still shown: a waive resolves nothing.
    assert [x.status for x in st.findings] == ["open"] and f.id in body
    # The verdict it set aside is detail under the waive, not a second headline.
    assert "> Changes requested — 1 blocking" in body
    assert "❌ **Changes requested**" not in body
    assert "waive after round 1 · by @lead" in gh.posted[-1]
    assert "waived by @lead" in gh.posted[-1]


def test_the_summary_of_a_waived_incomplete_review_leads_with_the_waive(repo: Path):
    """The status turns green with the waive, so the summary must not open with
    "Review incomplete": the waive is the headline, the incomplete details stay
    below it, and the two can never disagree (one test decides both)."""
    gh, _ = _reviewed(repo)
    st = decode_state(gh.comments[0]["body"])
    st.unread = {"app/huge.py": "over 1500 changed lines"}
    gh.comments[0]["body"] = SUMMARY_MARKER + st.encode()
    review_mod.waive(gh, 1, "huge file read by hand", actor="lead", actor_id=LEAD_ID)
    body = gh.comments[0]["body"]
    assert gh.statuses[-1]["state"] == "success"
    head = body.split("**Open findings:**")[0]
    lead = head.index("✅ **Waived by @lead:** huge file read by hand (at `h1`)")
    assert "⚠️ **Review incomplete**" not in body
    detail = head.index("> Review incomplete — part of this change was not reviewed")
    assert lead < detail
    assert "> - 1 file(s) not read: `app/huge.py` (over 1500 changed lines)" in head
    # Without a waive on the head, the incomplete verdict is the headline again.
    res = RunResult("reviewed", state=st, head="h2")
    st.waiver = {"by": "lead", "reason": "r", "head": "h1"}
    later = render_summary(res)
    assert "⚠️ **Review incomplete**" in later and "✅ **Waived" not in later
    assert "🟣 **Waived by @lead:** r (at `h1`)" in later


def test_a_waive_before_any_review_creates_the_summary(repo: Path):
    gh = fake_github()
    res = review_mod.waive(gh, 1, "reviewer is down", actor="dev", actor_id=LEAD_ID)
    assert res.action == "waived" and len(gh.comments) == 1 and gh.posted == []
    assert gh.statuses[-1]["state"] == "success" and gh.statuses[-1]["sha"] == "h1"
    assert "There were no open findings." in gh.comments[0]["body"]


def test_a_long_reason_fits_githubs_status_description():
    sent: list[Any] = []
    gh = GitHub(
        "o/r", token="t", transport=lambda m, p, b, a: (sent.append(b), (201, "{}"))[1]
    )
    st = PRState(reviewed_head="h1")
    st.waiver = {"by": "dev", "reason": "r" * 300, "head": "h1"}
    gh.set_status("h1", *verdict_status(RunResult("waived", state=st, head="h1")))
    assert sent[0]["state"] == "success" and len(sent[0]["description"]) == 140
    assert sent[0]["description"].startswith("waived by @dev: rrr")


def test_a_waive_belongs_to_one_head_a_push_is_not_covered(repo: Path):
    gh, f = _reviewed(repo)
    review_mod.waive(gh, 1, "hotfix", actor="dev", actor_id=LEAD_ID)
    # A new commit: nothing sets a status on it until someone asks.
    _round_two_elsewhere(gh)
    assert [s["sha"] for s in gh.statuses if s["state"] == "success"] == ["h1"]
    st = decode_state(gh.comments[0]["body"])
    assert review_mod.active_waiver(st, "h1") and not review_mod.active_waiver(st, "h2")
    # Reviewing the new head puts the reviewer's verdict back and drops the waive.
    script = Script(
        response([tool_call("verdicts", {"items": [{"id": f.id, "status": "open"}]})]),
        response([tool_call("task_done", {"state": "DONE"})]),
    )
    res = run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        principles=principles_of(repo),
        client_factory=_factory(script),
    )
    assert res.action == "reviewed" and state_of(res).waiver == {}
    assert gh.statuses[-1]["sha"] == "h2" and gh.statuses[-1]["state"] == "failure"
    assert "Waived" not in gh.comments[0]["body"]


def test_a_waived_head_stays_green_until_force_reviews_it_again(repo: Path):
    gh, f = _reviewed(repo)
    review_mod.waive(gh, 1, "hotfix", actor="dev", actor_id=LEAD_ID)
    # Asking again without force: the head was reviewed, nothing changes.
    again = run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        principles=principles_of(repo),
        client_factory=_factory(Script()),
    )
    assert again.action == "skipped" and gh.statuses[-1]["state"] == "success"
    # A dismissal on the waived head keeps the waive: the status still says so.
    low = Finding("app/storage/fetch.py", 1, "low", "bug", "nit", "b", "def fetch")
    st = decode_state(gh.comments[0]["body"])
    st.findings.append(low)
    gh.comments[0]["body"] = SUMMARY_MARKER + "\n" + st.encode()
    review_mod.dismiss(gh, 1, [low.id], "noise", actor="dev")
    assert gh.statuses[-1]["description"].startswith("waived by @dev")
    # `/review force` reviews the same head: a real verdict replaces the waive.
    gh.status = "identical"  # what the compare API says for the same commit
    forced = run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        principles=principles_of(repo),
        client_factory=_factory(_review_script()),
        force=True,
    )
    assert forced.action == "reviewed" and state_of(forced).waiver == {}
    assert gh.statuses[-1]["sha"] == "h1" and gh.statuses[-1]["state"] == "failure"
    assert "Waived" not in gh.comments[0]["body"]


def test_the_cli_routes_waive_without_a_review_or_a_model_call(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    import connector_reviewer.__main__ as cli  # noqa: PLC0415 - module under test, patched below

    seen: dict[str, Any] = {}

    def fake_waive(gh, number, reason, **kw):
        seen.update(kw, number=number, reason=reason)
        return RunResult("waived")

    monkeypatch.setattr(cli, "waive", fake_waive)
    monkeypatch.delenv("CONNECTOR_REVIEWER_PRINCIPLES_DIR", raising=False)  # not needed
    event = _comment("/review waive the fix is urgent", login="author", uid=1001)
    assert _cli_event(monkeypatch, tmp_path, event, _CliGitHub) == 0
    # The commenter's numeric id reaches `waive`, which compares ids (FND-5706).
    assert (seen["number"], seen["reason"], seen["actor"], seen["actor_id"]) == (
        7,
        "the fix is urgent",
        "author",
        1001,
    )
    assert _CliGitHub.reactions == ["eyes", "rocket"]
    assert not any(c.startswith("⏳") for c in _CliGitHub.comments)  # no progress note
    # Without a reason: a usage reply, and nothing is waived.
    seen.clear()
    assert _cli_event(monkeypatch, tmp_path, _comment("/review waive"), _CliGitHub) == 0
    assert seen == {} and _CliGitHub.comments == [
        f"connector-reviewer: {event_mod.WAIVE_USAGE}"
    ]


def test_the_pr_author_can_dismiss_a_blocking_finding(repo: Path):
    gh, f = _reviewed(repo)
    assert f.severity == "high"
    res = review_mod.dismiss(gh, 1, [f.id], "not a problem", actor="author")
    assert res.action == "dismissed" and not res.reason
    kept = {x.id: x for x in decode_state(gh.comments[0]["body"]).findings}[f.id]
    assert (kept.status, kept.dismissed_by) == ("wontfix", "author")
    assert gh.statuses[-1]["state"] == "success"


def test_dismissing_an_unknown_id_changes_nothing(repo: Path):
    gh, _ = _reviewed(repo)
    before = gh.comments[0]["body"]
    res = review_mod.dismiss(gh, 1, ["F-000000"], "typo", actor="reviewer")
    assert res.action == "skipped" and gh.comments[0]["body"] == before
    assert "`F-000000` is not an open finding" in gh.posted[-1]


# ---- unknown /review words start nothing (FND-5314) ------------------------------------


@pytest.mark.parametrize(
    "body",
    [
        "/review frobnicate",
        "/review forse",
        "/review Forcee now",
        "/review please",
        # A typo after a valid option is still a typo (lens F-b64eec).
        "/review force forse",
        "/review verify-budget please",
    ],
)
def test_an_unknown_word_after_review_gets_a_usage_reply_and_no_review(body):
    d = decide("issue_comment", _comment(body), REPO)
    assert not d.run and not d.force and d.reply
    assert d.reason == event_mod.REVIEW_USAGE
    assert event_mod.REVIEW_USAGE in event_mod.USAGE_ERRORS
    assert (d.pr, d.comment_id) == (7, 555)


@pytest.mark.parametrize(
    ("body", "force", "verify_budget"),
    [
        ("/review", False, False),
        ("/review   ", False, False),
        ("/review\n\n", False, False),
        ("  /review \r\n", False, False),
        ("/review force", True, False),
        ("/REVIEW FORCE\n", True, False),
        ("/review force verify-budget", True, True),
        ("/review verify-budget force", True, True),
        ("/review verify-budget", False, True),
        # A note on the lines below the command is for people, not an option.
        ("/review\nplease look at the retry change", False, False),
        ("/review force\nthe base moved, so review it all again", True, False),
    ],
)
def test_review_and_its_options_still_start_a_review(body, force, verify_budget):
    d = decide("issue_comment", _comment(body), REPO)
    assert d.run and not d.reply
    assert (d.force, d.verify_budget) == (force, verify_budget)
    assert not (d.dismiss or d.recheck or d.waive)


def test_the_subcommands_are_unchanged_by_the_usage_reply():
    assert decide(
        "issue_comment", _comment("/review dismiss F-1a2b3c fine"), REPO
    ).dismiss
    assert decide("issue_comment", _comment("/review recheck F-1a2b3c"), REPO).recheck
    assert decide("issue_comment", _comment("/review waive urgent"), REPO).waive
    for bad, usage in (
        ("/review dismiss", event_mod.DISMISS_USAGE),
        ("/review recheck", event_mod.RECHECK_USAGE),
        ("/review waive", event_mod.WAIVE_USAGE),
    ):
        d = decide("issue_comment", _comment(bad), REPO)
        assert not d.run and d.reason == usage


@pytest.mark.parametrize(
    "body",
    [
        "/review\ndismiss F-1a2b3c once the retry lands",
        "/review\nrecheck F-1a2b3c after this push",
        "/review\nwaive this if CI is green",
        "/review force\ndismiss F-1a2b3c later",
    ],
)
def test_a_note_below_review_that_starts_with_a_subcommand_is_only_a_note(body: str):
    """The command's first line decides which command it is, as it decides the
    options: a later line starting `dismiss`, `recheck` or `waive` reviews."""
    d = decide("issue_comment", _comment(body), REPO)
    assert d.run and not d.reply
    assert not (d.dismiss or d.recheck or d.waive)
    assert d.force is body.startswith("/review force")


def test_a_subcommand_named_on_the_first_line_reads_ids_and_reason_below_it():
    d = decide(
        "issue_comment",
        _comment("/review dismiss F-1a2b3c\nF-00ff00 we log this upstream"),
        REPO,
    )
    assert d.run and d.dismiss == ["F-1a2b3c", "F-00ff00"]
    assert d.dismiss_reason == "we log this upstream"
    d = decide(
        "issue_comment",
        _comment("/review recheck verify-budget\nF-1a2b3c the module is new"),
        REPO,
    )
    assert d.run and d.recheck == ["F-1a2b3c"] and d.verify_budget
    assert d.recheck_reason == "the module is new"
    d = decide("issue_comment", _comment("/review waive\nurgent hotfix"), REPO)
    assert d.run and d.waive and d.waive_reason == "urgent hotfix"


def test_the_cli_answers_an_unknown_word_and_reviews_nothing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    # `_cli_event` fails the test if a review starts.
    assert _cli_event(monkeypatch, tmp_path, _comment("/review forse"), _CliGitHub) == 0
    assert _CliGitHub.comments == [f"connector-reviewer: {event_mod.REVIEW_USAGE}"]
    assert _CliGitHub.reactions[-1] == "confused"
