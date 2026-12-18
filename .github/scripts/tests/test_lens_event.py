"""lens: who may start a run and with which words: the event gate, admission, reactions, /lens dismiss, and one review per PR."""

from __future__ import annotations

import http.client
import json
import re
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.error import URLError

import pytest
from _lens_fixtures import *  # noqa: F403 - pytest collects the shared fixtures from here
from _lens_support import (
    REPO,
    SRC_V2_NEXT,
    Script,
    _CliGitHub,
    _comment,
    _dismiss_event,
    _event_file,
    _factory,
    _numbered_comment,
    _review_script,
    cfg_for,
    decide,
    decode_state,
    fake_github,
    state_of,
)
from lens import event as event_mod
from lens import review as review_mod
from lens.config import Config
from lens.event import (
    DISMISS_USAGE,
    LENS_USAGE,
    RECHECK_USAGE,
    USAGE_ERRORS,
)
from lens.findings import Finding, PRState
from lens.github import GitHub, GitHubError
from lens.lock import BUSY_NOTE, JOB_TIMEOUT, older_active_run, run_name
from lens.review import (
    SUMMARY_MARKER,
    RunResult,
    render_summary,
    run,
)
from lens.rules import RuleSet, load_rules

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


def test_workflow_triggers_only_on_invocation():
    wf = (Path(__file__).resolve().parents[2] / "workflows" / "lens.yml").read_text()
    on_block = wf.split("\non:", 1)[1].split("\npermissions:", 1)[0]
    assert "issue_comment" in on_block and "workflow_dispatch" in on_block
    assert "pull_request" not in on_block


def test_maintainer_comment_triggers_and_force_is_parsed():
    assert decide("issue_comment", _comment("/lens"), REPO).run
    d = decide("issue_comment", _comment("/lens force\nplease"), REPO)
    assert d.run and d.force


@pytest.mark.parametrize(
    "event",
    [
        _comment("/lens", user_type="Bot"),
        _comment("please /lens"),
        _comment("/lens", on_pr=False),
        _comment("/lensfoo"),
        _comment("@lens"),
    ],
)
def test_untrusted_or_unaddressed_comments_do_not_trigger(event):
    d = decide("issue_comment", event, REPO)
    assert not d.run and not d.reply  # and nothing is said back


# ---- who may ask: the live permission, not author_association (FND-5709) ----------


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
        _comment("/lens", assoc=assoc, login="writer"),
        REPO,
        can_push=can_push,
    )
    assert ok.run and ok.actor == "writer"
    event = _numbered_comment("/lens")
    event["comment"]["author_association"] = assoc
    event["comment"]["user"]["login"] = "reader"
    no = decide("issue_comment", event, REPO, can_push=can_push)
    assert not no.run and no.reason == event_mod.ROLE_REFUSAL
    assert no.reply and no.pr == 7 and no.comment_id == 555  # told why, once
    assert asked == ["writer", "reader"]


@pytest.mark.parametrize(
    "body",
    [
        "/lens",
        "/lens force",
        "/lens dismiss F-1a2b3c we decided not to fix this",
        "/lens recheck F-1a2b3c",
    ],
)
def test_a_member_without_write_access_is_refused_every_command(body):
    """The audit's probe: a Read-only MEMBER's `/lens dismiss` on someone
    else's PR closed a blocking finding, and lens then approved as code owner."""
    can_push, _ = _roles(reader=False)
    event = _dismiss_event(body, actor="reader", author="author")
    assert event["comment"]["author_association"] == "MEMBER"
    d = decide("issue_comment", event, REPO, can_push=can_push)
    assert not d.run and d.reason == event_mod.ROLE_REFUSAL and d.reply
    assert not (d.dismiss or d.recheck or d.force)


def test_a_permission_lookup_that_fails_is_a_refusal_never_a_pass():
    def broken(login: str) -> bool:
        raise GitHubError("GET /collaborators/dev/permission: HTTP 502")

    d = decide("issue_comment", _comment("/lens"), REPO, can_push=broken)
    assert not d.run and d.reason == event_mod.ROLE_UNKNOWN and d.reply
    # No lookup at all (nothing to ask) is a refusal too, as is a comment with no login.
    assert not event_mod.decide("issue_comment", _comment("/lens"), REPO).run
    assert not decide("issue_comment", _comment("/lens", login=""), REPO).run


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
    d = decide("issue_comment", _comment("/lens"), REPO, can_push=gh.can_push)
    assert not d.run and d.reason == event_mod.ROLE_UNKNOWN and d.reply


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


@pytest.mark.parametrize(
    "reply",
    [
        '["unexpected"]',
        '"push"',
        '{"user": ["dev"]}',
        '{"user": {"permissions": ["push"]}}',
        '{"user": {"permissions": "admin"}}',
    ],
)
def test_a_permission_reply_of_the_wrong_shape_is_a_refusal_never_a_crash(reply):
    """Valid JSON that is not the documented object (lens F-259b35) refuses
    with the could-not-confirm reply, as a failed lookup does."""
    gh = GitHub("o/r", token="t", transport=lambda *a: (200, reply))
    with pytest.raises(GitHubError):
        gh.can_push("dev")
    d = decide("issue_comment", _comment("/lens"), REPO, can_push=gh.can_push)
    assert not d.run and d.reason == event_mod.ROLE_UNKNOWN and d.reply


def test_the_cli_tells_a_refused_commenter_why_and_reviews_nothing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    import lens.__main__ as cli  # noqa: PLC0415 - module under test, patched below

    class ReadOnly(_CliGitHub):
        def can_push(self, login: str) -> bool:
            return False

    _CliGitHub.reactions, _CliGitHub.comments, _CliGitHub.live = [], [], {}
    monkeypatch.setattr(cli, "GitHub", ReadOnly)
    monkeypatch.setattr(
        cli, "run", lambda **kw: pytest.fail("a reader bought a review")
    )
    monkeypatch.setattr(cli, "dismiss", lambda **kw: pytest.fail("a reader dismissed"))
    monkeypatch.delenv("GITHUB_RUN_ID", raising=False)
    root = str(Path(__file__).resolve().parents[3])
    argv = ["review", "--repo", "o/r", "--root", root, "--event-name", "issue_comment"]
    body = _event_file(tmp_path, "/lens dismiss F-1a2b3c not worth fixing")
    assert cli.main([*argv, "--event-path", body]) == 0
    assert _CliGitHub.comments == [f"lens: {event_mod.ROLE_REFUSAL}"]
    assert _CliGitHub.reactions == ["confused"]


# ---- the first line decides the command (FND-5709) ---------------------------------


@pytest.mark.parametrize(
    "body",
    [
        "/lens\ndismiss F-1a2b3c not worth fixing",
        "/lens\nrecheck F-1a2b3c",
        "/lens force\ndismiss F-1a2b3c not worth fixing",
    ],
)
def test_a_subcommand_on_a_later_line_is_a_note_and_the_comment_reviews(body):
    d = decide("issue_comment", _dismiss_event(body), REPO)
    assert d.run and not (d.dismiss or d.recheck)


def test_a_first_line_subcommand_may_continue_on_the_lines_below():
    d = decide(
        "issue_comment",
        _dismiss_event("/lens dismiss F-1a2b3c\nF-4d5e6f the base already guards this"),
        REPO,
    )
    assert d.run and d.dismiss == ["F-1a2b3c", "F-4d5e6f"]
    assert d.dismiss_reason == "the base already guards this"
    d = decide("issue_comment", _dismiss_event("/lens recheck\nF-1a2b3c"), REPO)
    assert d.run and d.recheck == ["F-1a2b3c"]


# ---- unknown /lens words start nothing (FND-5314) ----------------------------------------


@pytest.mark.parametrize(
    "body",
    [
        "/lens frobnicate",
        "/lens forse",
        "/lens Forcee now",
        "/lens please",
        # A typo after a valid option is still a typo.
        "/lens force forse",
        "/lens verify-budget please",
    ],
)
def test_an_unknown_word_after_lens_gets_a_usage_reply_and_no_review(body):
    d = decide("issue_comment", _numbered_comment(body), REPO)
    assert not d.run and not d.force and not d.verify_budget
    assert d.reason == LENS_USAGE and LENS_USAGE in USAGE_ERRORS
    assert (d.pr, d.comment_id) == (7, 555)


@pytest.mark.parametrize(
    ("body", "force", "verify_budget"),
    [
        ("/lens", False, False),
        ("/lens   ", False, False),
        ("/lens\n\n", False, False),
        ("  /lens \r\n", False, False),
        ("/lens force", True, False),
        ("/LENS FORCE\n", True, False),
        ("/lens force verify-budget", True, True),
        ("/lens verify-budget", False, True),
        # A note on the lines below the command is for people, not an option.
        ("/lens\nplease look at the retry change", False, False),
        ("/lens force\nthe base moved, so review it all again", True, False),
    ],
)
def test_lens_and_its_options_still_start_a_review(body, force, verify_budget):
    d = decide("issue_comment", _numbered_comment(body), REPO)
    assert d.run and d.reason == ""
    assert (d.force, d.verify_budget) == (force, verify_budget)
    assert not (d.dismiss or d.recheck)


def test_the_lens_subcommands_are_unchanged_by_the_usage_reply():
    assert decide(
        "issue_comment", _comment("/lens dismiss F-1a2b3c fine"), REPO
    ).dismiss
    assert decide("issue_comment", _comment("/lens recheck F-1a2b3c"), REPO).recheck
    for bad, usage in (
        ("/lens dismiss", DISMISS_USAGE),
        ("/lens recheck", RECHECK_USAGE),
    ):
        d = decide("issue_comment", _comment(bad), REPO)
        assert not d.run and d.reason == usage


def test_the_cli_answers_an_unknown_lens_word_and_reviews_nothing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    import lens.__main__ as cli  # noqa: PLC0415 - module under test, patched below

    _CliGitHub.reactions, _CliGitHub.comments, _CliGitHub.live = [], [], {}
    monkeypatch.setattr(cli, "GitHub", _CliGitHub)
    monkeypatch.setattr(cli, "run", lambda **kw: pytest.fail("a typo bought a review"))
    monkeypatch.setattr(cli, "recheck", lambda **kw: pytest.fail("not a recheck"))
    monkeypatch.delenv("GITHUB_RUN_ID", raising=False)
    root = str(Path(__file__).resolve().parents[3])
    argv = ["review", "--repo", "o/r", "--root", root, "--event-name", "issue_comment"]
    body = _event_file(tmp_path, "/lens forse")
    assert cli.main([*argv, "--event-path", body]) == 0
    assert _CliGitHub.comments == [f"lens: {LENS_USAGE}"]
    assert _CliGitHub.reactions == ["confused"]


def test_shipped_workflow_never_checks_out_pr_head():
    wf = (Path(__file__).resolve().parents[2] / "workflows" / "lens.yml").read_text()
    assert "pull_request.head" not in wf.split("jobs:", 1)[1]
    assert "persist-credentials: false" in wf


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
        rules=RuleSet([], {}),
        client_factory=_factory(Script()),
    )
    assert res.action == "reviewed"


def test_round_cap_defaults_to_five():
    assert Config().max_rounds == 5


# ---- one review per PR at a time -------------------------------------------------------------------------------


_NOW = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)


def _run(i, status="in_progress", pr=7):
    return {
        "id": i,
        "status": status,
        "display_title": run_name(pr),
        "html_url": f"https://x/runs/{i}",
    }


def _job(status, started_minutes_ago=1):
    job = {"name": "lens review", "status": status}
    if status != "queued":
        job["started_at"] = (_NOW - timedelta(minutes=started_minutes_ago)).isoformat()
    return job


def _jobs(*jobs):
    """A `jobs_of` returning the same jobs for every run."""
    return lambda run_id: [j if isinstance(j, dict) else _job(j) for j in jobs]


_RUNNING = _jobs("in_progress")


def _older(runs, own_run_id=105, jobs_of=_RUNNING):
    return older_active_run(
        runs, pr=7, own_run_id=own_run_id, jobs_of=jobs_of, now=_NOW
    )


def _blocker(runs, own_run_id=105, jobs_of=_RUNNING) -> int:
    """The id of the older run this one yields to; the test fails if there is none."""
    older = _older(runs, own_run_id, jobs_of)
    assert older is not None, "no older run blocks"
    return older["id"]


def test_a_newer_request_yields_to_an_older_active_review():
    assert _blocker([_run(100)]) == 100
    assert _older([_run(100, status="queued")])


@pytest.mark.parametrize(
    "runs",
    [
        [_run(110)],  # the other run is NEWER: it yields, this one proceeds
        [_run(100, status="completed")],  # finished
        [_run(100, pr=8)],  # another PR
        [_run(105)],  # this run itself
        [],
    ],
)
def test_a_review_proceeds_when_no_older_review_of_this_pr_is_active(runs):
    assert _older(runs) is None


def test_a_run_left_in_progress_after_its_jobs_finished_does_not_block():
    # GitHub can leave a run `in_progress` minutes after its only job ended.
    assert _older([_run(100)], jobs_of=_jobs("completed")) is None
    assert _older([_run(100)], jobs_of=_jobs("completed", "completed")) is None


@pytest.mark.parametrize(
    "jobs_of",
    [
        _jobs("in_progress"),
        _jobs("completed", "queued"),  # one job still to run
        _jobs(),  # no jobs yet: the run is still being set up
    ],
)
def test_an_older_run_with_work_left_blocks(jobs_of):
    assert _blocker([_run(100)], jobs_of=jobs_of) == 100


def test_jobs_are_only_listed_for_an_older_run_that_claims_to_be_active():
    asked: list[int] = []

    def jobs_of(run_id):
        asked.append(run_id)
        return [_job("in_progress")]

    runs = [_run(110), _run(104, status="completed"), _run(103, pr=8), _run(100)]
    assert _blocker(runs, jobs_of=jobs_of) == 100
    assert asked == [100]


def test_a_job_started_more_than_the_job_timeout_ago_never_blocks():
    assert _older([_run(100)], jobs_of=_jobs(_job("in_progress", 46))) is None
    assert _blocker([_run(100)], jobs_of=_jobs(_job("in_progress", 44))) == 100
    # A stale run does not hide a live one behind it.
    stale = {101: [_job("in_progress", 60)], 100: [_job("in_progress")]}
    assert _blocker([_run(101), _run(100)], jobs_of=stale.__getitem__) == 100


def test_a_job_still_queued_blocks_however_long_ago_the_run_was_created():
    # The job timeout bounds a started job; a queued one can still start and overlap.
    assert _blocker([_run(100)], jobs_of=_jobs("queued")) == 100
    no_start = {"status": "in_progress", "started_at": None}
    assert _blocker([_run(100)], jobs_of=_jobs(no_start)) == 100


def test_a_failed_jobs_lookup_yields_rather_than_risk_two_reviews():
    def jobs_of(run_id):
        raise GitHubError("GET /jobs: HTTP 403: rate limit exceeded")

    assert _blocker([_run(100)], jobs_of=jobs_of) == 100


def test_lock_timeout_matches_the_workflow_job_timeout():
    wf = (Path(__file__).resolve().parents[2] / "workflows" / "lens.yml").read_text()
    assert re.findall(r"timeout-minutes: (\d+)", wf) == [
        str(int(JOB_TIMEOUT.total_seconds() // 60))
    ]


# Every comment on a PR starts a run; the `/lens` filter is the job's `if:`. A run whose
# job is skipped can sit queued with no jobs while Actions is slow, and the lock reads
# "no jobs" as "still being set up". So only a run that will review may carry the name.
_EVENTS = {
    "a /lens comment": (
        "issue_comment",
        {"number": 7, "pull_request": {"url": "u"}},
        "/lens",
        True,
    ),
    "a plain PR comment": (
        "issue_comment",
        {"number": 7, "pull_request": {"url": "u"}},
        "looks good",
        False,
    ),
    "lens's own busy note": (
        "issue_comment",
        {"number": 7, "pull_request": {"url": "u"}},
        BUSY_NOTE.format(url="https://x/runs/1"),
        False,
    ),
    "a /lens comment on an issue": ("issue_comment", {"number": 7}, "/lens", False),
}


def _contexts(event_name, issue, body):
    return {
        "github": {
            "event_name": event_name,
            "event": {"issue": issue, "comment": {"body": body}},
        },
        "inputs": {},
    }


@pytest.mark.parametrize("label", list(_EVENTS))
def test_only_a_run_that_will_review_carries_the_lock_run_name(label):
    from _gha_expr import evaluate, evaluate_operand  # noqa: PLC0415 - test helper
    from _workflows import load_workflow  # noqa: PLC0415 - test helper

    wf = load_workflow("lens.yml")
    event_name, issue, body, requested = _EVENTS[label]
    ctx = _contexts(event_name, issue, body)
    name = evaluate_operand(wf["run-name"], ctx)
    reviews = evaluate(wf["jobs"]["review"]["if"], ctx)
    assert reviews is requested
    assert (name == run_name(7)) is requested, name


def test_a_dispatched_run_carries_the_lock_run_name():
    from _gha_expr import evaluate_operand  # noqa: PLC0415 - test helper
    from _workflows import load_workflow  # noqa: PLC0415 - test helper

    wf = load_workflow("lens.yml")
    ctx = {
        "github": {"event_name": "workflow_dispatch", "event": {}},
        "inputs": {"pr": "42"},
    }
    assert evaluate_operand(wf["run-name"], ctx) == run_name(42)


def test_the_lock_lists_every_active_run_across_pages():
    """A review still running on page 2 of the active runs still blocks a new one."""
    from lens.github import ACTIVE_RUN_STATUSES, GitHub  # noqa: PLC0415

    # Other PRs' runs fill page 1; the review in progress is on page 2.
    pages: dict[str, list[dict[str, Any]]] = {
        "1": [_run(300 + i, pr=8) for i in range(100)],
        "2": [_run(100)],
    }
    asked: list[str] = []

    def transport(method: str, path: str, body: object, accept: str) -> tuple[int, str]:
        asked.append(path)
        listing: list[dict[str, Any]] = []
        if "status=in_progress" in path:
            page = path.rsplit("&page=", 1)[1]
            listing = pages.get(page, [])
        return 200, json.dumps({"workflow_runs": listing, "total_count": 101})

    runs = GitHub("o/r", token="t", transport=transport).workflow_runs("wf.yml")
    older = _older(runs)
    assert older is not None, "the review on page 2 does not block"
    assert older["id"] == 100
    # Filtered by status, never the unfiltered newest-first page that every comment's run shares.
    assert all("status=" in p for p in asked)
    assert {p.split("status=")[1].split("&")[0] for p in asked} == set(
        ACTIVE_RUN_STATUSES
    )
    assert [r["id"] for r in runs] == sorted((r["id"] for r in runs), reverse=True)


def _monotone_timelines(n_queries: int, n_statuses: int) -> list[tuple[int, ...]]:
    """Every way a run can move forward through the statuses across the queries."""
    out: list[tuple[int, ...]] = [()]
    for _ in range(n_queries):
        out = [t + (s,) for t in out for s in range(t[-1] if t else 0, n_statuses)]
    return out


def test_a_run_changing_status_between_the_status_queries_is_never_missed():
    """The status queries are not one snapshot: a run can move on between two of
    them. It must still match one query, on every path it can take while active."""
    from lens.github import ACTIVE_RUN_STATUSES, GitHub  # noqa: PLC0415

    # The order GitHub moves a run through them, stated here, not read from the code.
    lifecycle = ["requested", "pending", "waiting", "queued", "in_progress"]
    assert sorted(ACTIVE_RUN_STATUSES) == sorted(lifecycle)
    for timeline in _monotone_timelines(len(lifecycle), len(lifecycle)):
        calls = iter(timeline)

        def transport(
            method: str,
            path: str,
            body: object,
            accept: str,
            calls: Iterator[int] = calls,
        ) -> tuple[int, str]:
            now = lifecycle[next(calls)]
            asked = path.split("status=")[1].split("&")[0]
            runs = [_run(100, status=now)] if asked == now else []
            return 200, json.dumps({"workflow_runs": runs})

        runs = GitHub("o/r", token="t", transport=transport).workflow_runs("wf.yml")
        assert [r["id"] for r in runs] == [100], [lifecycle[i] for i in timeline]


def test_two_simultaneous_requests_resolve_to_exactly_one_review():
    runs = [_run(200), _run(201)]
    for jobs_of in (_RUNNING, _jobs()):  # also before either run has a job
        proceeding = [
            rid
            for rid in (200, 201)
            if _older(runs, own_run_id=rid, jobs_of=jobs_of) is None
        ]
        assert proceeding == [200]


def test_workflow_names_runs_for_the_guard_and_has_no_queueing_concurrency():
    wf = (Path(__file__).resolve().parents[2] / "workflows" / "lens.yml").read_text()
    # The name itself is pinned by evaluating `run-name:` below; this pins the format.
    assert run_name(42) == "lens #42"
    assert (
        "\nconcurrency:" not in wf
    )  # GitHub would queue the new request instead of dropping it
    assert "actions: read" in wf


def test_cli_drops_a_request_while_another_review_runs(monkeypatch: pytest.MonkeyPatch):
    import lens.__main__ as cli  # noqa: PLC0415 - module under test, patched below

    posted: list[str] = []

    class BusyGitHub:
        def __init__(self, repo):
            pass

        def workflow_runs(self, workflow_file):
            return [_run(100)]

        def run_jobs(self, run_id):
            # The CLI reads the real clock, so the job must be fresh by it.
            return [
                {
                    "status": "in_progress",
                    "started_at": datetime.now(UTC).isoformat(),
                }
            ]

        def comment(self, number, body):
            posted.append(body)

        def pr(self, number):  # pragma: no cover - must not be reached
            raise AssertionError("a dropped request must not start a review")

    monkeypatch.setattr(cli, "GitHub", BusyGitHub)
    monkeypatch.setenv("GITHUB_RUN_ID", "105")
    root = str(Path(__file__).resolve().parents[3])
    assert cli.main(["review", "--repo", "o/r", "--pr", "7", "--root", root]) == 0
    assert posted == [BUSY_NOTE.format(url="https://x/runs/100")]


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
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    outcome: RunResult,
    expected: list[str],
):
    import lens.__main__ as cli  # noqa: PLC0415 - module under test, patched below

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
    # While it runs, a note links the live log; once lens has answered, the note is gone.
    assert _CliGitHub.comments[0].startswith("⏳ **lens is reviewing this PR**")
    assert run_url in _CliGitHub.comments[0]
    assert not any(b.startswith("⏳") for b in _CliGitHub.live.values())
    if outcome.action == "skipped":
        assert list(_CliGitHub.live.values()) == [
            "lens: nothing to review — head abc already reviewed."
        ]


def test_a_crash_turns_the_running_note_into_a_failure_note(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    import lens.__main__ as cli  # noqa: PLC0415 - module under test, patched below

    _CliGitHub.reactions, _CliGitHub.comments, _CliGitHub.live = [], [], {}
    monkeypatch.setattr(cli, "GitHub", _CliGitHub)

    def boom(**kw):
        raise RuntimeError("lens bug")

    monkeypatch.setattr(cli, "run", boom)
    monkeypatch.setenv("GITHUB_RUN_ID", "105")
    monkeypatch.setenv("GITHUB_REPOSITORY", "o/r")
    root = str(Path(__file__).resolve().parents[3])
    args = ["review", "--repo", "o/r", "--root", root, "--event-name", "issue_comment"]
    with pytest.raises(RuntimeError):
        cli.main([*args, "--event-path", _event_file(tmp_path)])
    [note] = _CliGitHub.live.values()
    assert note.startswith("❌ **lens failed before it could post a verdict**")
    assert "actions/runs/105" in note
    assert _CliGitHub.reactions == ["eyes", "confused"]


def test_no_running_note_outside_actions(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    """A local run has no Actions run to link, so it posts no progress note."""
    import lens.__main__ as cli  # noqa: PLC0415 - module under test, patched below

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
        rules=RuleSet([], {}),
        client_factory=_factory(_review_script()),
    )
    assert res.action == "reviewed"  # the forged "already reviewed h1" was ignored


def test_workflow_acts_as_the_fleet_app_with_a_scoped_token():
    wf = (Path(__file__).resolve().parents[2] / "workflows" / "lens.yml").read_text()
    job_perms = wf.split("\npermissions:", 1)[1].split("\n\n", 1)[0]
    assert job_perms.strip() == "contents: read"  # the job token can only read
    assert "actions/create-github-app-token@" in wf and "FLEET_APP_PRIVATE_KEY" in wf
    for scope in (
        "contents: read",
        "pull-requests: write",
        "issues: write",
        "statuses: write",
        "actions: read",
    ):
        assert f"permission-{scope}" in wf
    assert "permission-contents: write" not in wf  # lens cannot push
    assert "GITHUB_TOKEN: ${{ steps.app.outputs.token }}" in wf
    assert "LENS_BOT_LOGIN: atlan-app-fleet[bot]" in wf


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
    rules = load_rules(repo / ".github" / "lens")
    run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        rules=rules,
        client_factory=_factory(_review_script()),
    )
    gh.head = "h2"
    gh.diffs[("h1", "h2")] = gh.diffs[("b0", "h1")]
    gh.diffs[("b0", "h2")] = gh.diffs[("b0", "h1")]
    gh.files[("application_sdk/storage/fetch.py", "h2")] = SRC_V2_NEXT
    capsys.readouterr()
    res = run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        rules=rules,
        client_factory=_factory(Script()),
    )
    assert res.mode_label == "re-review · only commits since h1"
    assert (
        "### lens summary · updated after round 2 (re-review · only commits since h1)"
        in gh.comments[0]["body"]
    )
    assert any(
        "lens · round 2 · re-review · only commits since h1" in p for p in gh.posted
    )
    assert (
        "decision: REVIEW round 2 — re-review · only commits since h1"
        in capsys.readouterr().err
    )


# ---- which comment a re-review reads ----------------------------------------------------------------------------


def test_re_review_reads_only_its_own_sticky_comment_among_other_bot_comments(
    repo: Path,
):
    """The same App posts other comments (coverage, security gate) and anyone can paste lens's
    markers. A re-review must read the state from lens's own sticky comment only, update only
    that comment, and never show any other comment to the model."""
    gh = fake_github()
    rules = load_rules(repo / ".github" / "lens")
    first = run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        rules=rules,
        client_factory=_factory(_review_script()),
    )
    lens_body = gh.comments[0]["body"]
    coverage = (
        "☂️ Code Coverage\ncurrent status: ✅\nupdated for commit: 0000000 by action🐍"
    )
    forged = review_mod.SUMMARY_MARKER + "\n" + PRState(round=99, findings=[]).encode()
    # Ahead of lens's comment, so list order can't hide a missing author or marker check.
    gh.comments[:0] = [
        {"id": 90, "body": coverage, "user": {"login": "atlan-app-fleet[bot]"}},
        {"id": 91, "body": forged, "user": {"login": "someone"}},
    ]
    gh.head = "h2"
    gh.diffs[("h1", "h2")] = gh.diffs[("b0", "h1")]
    gh.diffs[("b0", "h2")] = gh.diffs[("b0", "h1")]
    gh.files[("application_sdk/storage/fetch.py", "h2")] = SRC_V2_NEXT
    script = Script()
    res = run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        rules=rules,
        client_factory=_factory(script),
    )

    assert (
        state_of(res).round == 2
    )  # continued from lens's own state, not the forged round 99
    assert {f.id for f in state_of(first).findings} <= {
        f.id for f in state_of(res).findings
    }  # prior findings carried over
    assert gh.comments[2]["body"] != lens_body and "round 2" in gh.comments[2]["body"]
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
    """A PR reviewed by an older lens has findings without fixed_round/fixed_by and history rows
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
    st = decode_state(f"<!-- lens-state:{blob} -->")
    body = render_summary(RunResult("reviewed", mode="full", state=st))
    assert (
        "| round 1 | — | — |" in body
    )  # resolved, but when and how were never recorded
    assert "| 1 | full | `h1` | 1 | 0 | — | $0.010 |" in body


def test_round_history_is_bounded(repo: Path):
    gh = fake_github()
    rules = load_rules(repo / ".github" / "lens")
    run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        rules=rules,
        client_factory=_factory(_review_script()),
    )
    st = decode_state(gh.comments[0]["body"])
    st.history = [dict(st.history[0], round=i) for i in range(1, 40)]
    gh.comments[0]["body"] = review_mod.SUMMARY_MARKER + "\n" + st.encode()
    gh.head = "h2"
    gh.diffs[("h1", "h2")] = gh.diffs[("b0", "h1")]
    gh.diffs[("b0", "h2")] = gh.diffs[("b0", "h1")]
    gh.files[("application_sdk/storage/fetch.py", "h2")] = SRC_V2_NEXT
    res = run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        rules=rules,
        client_factory=_factory(Script()),
        force=True,
    )
    assert len(state_of(res).history) == review_mod.MAX_HISTORY
    assert state_of(res).history[-1]["label"] == res.mode_label


# ---- /lens dismiss ------------------------------------------------------------------------------------------------


def test_dismiss_is_parsed_with_ids_and_a_required_reason():
    d = decide(
        "issue_comment",
        _dismiss_event("/lens dismiss F-1a2b3c F-00ff00 we log this upstream"),
        "o/r",
    )
    assert d.run and d.dismiss == ["F-1a2b3c", "F-00ff00"]
    assert d.dismiss_reason == "we log this upstream"
    assert (d.actor, d.pr_author) == ("reviewer", "author")
    for bad in ("/lens dismiss F-1a2b3c", "/lens dismiss because"):
        d = decide("issue_comment", _dismiss_event(bad), "o/r")
        assert not d.run and "usage" in d.reason


def _reviewed(repo: Path):
    gh = fake_github()
    res = run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        rules=load_rules(repo / ".github" / "lens"),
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
        pr_author="author",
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


def test_the_pr_author_cannot_dismiss_a_blocking_finding(repo: Path):
    gh, f = _reviewed(repo)
    assert f.severity == "high"
    before = gh.comments[0]["body"]
    res = review_mod.dismiss(
        gh, 1, [f.id], "not a problem", actor="author", pr_author="author"
    )
    assert res.action == "skipped"
    assert gh.comments[0]["body"] == before  # nothing changed
    assert "the PR author can't dismiss a blocking finding" in gh.posted[-1]


def test_dismissing_an_unknown_id_changes_nothing(repo: Path):
    gh, _ = _reviewed(repo)
    before = gh.comments[0]["body"]
    res = review_mod.dismiss(
        gh, 1, ["F-000000"], "typo", actor="reviewer", pr_author="author"
    )
    assert res.action == "skipped" and gh.comments[0]["body"] == before
    assert "`F-000000` is not an open finding" in gh.posted[-1]
