"""connector-reviewer: one review per PR, the run report, the sticky summary, and finalize after a crash, cancel or timeout."""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast

import pytest
from _connector_reviewer_fixtures import *  # noqa: F403 - pytest collects the shared fixtures from here
from _connector_reviewer_support import (
    _TEMPLATE,
    COMMENT,
    PRICE,
    Script,
    _CliGitHub,
    _event_file,
    _factory,
    _review_script,
    _seed_summary,
    cfg_for,
    decode_state,
    fake_github,
    principles_of,
    response,
    state_of,
    tool_call,
)
from connector_reviewer import finalize as finalize_mod
from connector_reviewer import findings as findings_mod
from connector_reviewer import github as github_mod
from connector_reviewer import review as review_mod
from connector_reviewer.findings import Finding, PRState
from connector_reviewer.github import GitHubError
from connector_reviewer.identity import IDENTITY
from connector_reviewer.lock import BUSY_NOTE, older_active_run, run_name
from connector_reviewer.principles import (
    PrincipleSet,
)
from connector_reviewer.review import (
    RunResult,
    render_summary,
    run,
)
from reviewer_core.llm import (
    BUDGET_PATH,
    Client,
    FatalRequestError,
    Ledger,
)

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
    job = {"name": "connector-reviewer review", "status": status}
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


def test_two_simultaneous_requests_resolve_to_exactly_one_review():
    runs = [_run(200), _run(201)]
    for jobs_of in (_RUNNING, _jobs()):  # also before either run has a job
        proceeding = [
            rid
            for rid in (200, 201)
            if _older(runs, own_run_id=rid, jobs_of=jobs_of) is None
        ]
        assert proceeding == [200]


def test_runs_are_named_for_the_guard():
    # The fleet template sets this as its `run-name:` (evaluated below).
    assert run_name(42) == "connector-reviewer #42"


# Every comment on a PR starts a run; the `/review` filter is the job's `if:`. A run whose
# job is skipped can sit queued with no jobs while Actions is slow, and the lock reads
# "no jobs" as "still being set up". So only a run that will review may carry the name.
_EVENTS = {
    "a /review comment": (
        "issue_comment",
        {"number": 7, "pull_request": {"url": "u"}},
        "/review",
        True,
    ),
    "a plain PR comment": (
        "issue_comment",
        {"number": 7, "pull_request": {"url": "u"}},
        "looks good",
        False,
    ),
    "connector-reviewer's own busy note": (
        "issue_comment",
        {"number": 7, "pull_request": {"url": "u"}},
        BUSY_NOTE.format(url="https://x/runs/1"),
        False,
    ),
    "a /review comment on an issue": ("issue_comment", {"number": 7}, "/review", False),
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

    wf = load_workflow(_TEMPLATE)
    event_name, issue, body, requested = _EVENTS[label]
    ctx = _contexts(event_name, issue, body)
    name = evaluate_operand(wf["run-name"], ctx)
    reviews = evaluate(wf["jobs"]["review"]["if"], ctx)
    assert reviews is requested
    assert (name == run_name(7)) is requested, name


def test_a_dispatched_run_carries_the_lock_run_name():
    from _gha_expr import evaluate_operand  # noqa: PLC0415 - test helper
    from _workflows import load_workflow  # noqa: PLC0415 - test helper

    wf = load_workflow(_TEMPLATE)
    ctx = {
        "github": {"event_name": "workflow_dispatch", "event": {}},
        "inputs": {"pr": "42"},
    }
    assert evaluate_operand(wf["run-name"], ctx) == run_name(42)


def test_the_lock_lists_every_active_run_across_pages():
    """A review still running on page 2 of the active runs still blocks a new one."""
    from connector_reviewer.github import ACTIVE_RUN_STATUSES, GitHub  # noqa: PLC0415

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
    assert _blocker(runs) == 100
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
    from connector_reviewer.github import ACTIVE_RUN_STATUSES, GitHub  # noqa: PLC0415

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


def test_cli_drops_a_request_while_another_review_runs(monkeypatch: pytest.MonkeyPatch):
    import connector_reviewer.__main__ as cli  # noqa: PLC0415 - module under test, patched below

    posted: list[str] = []

    class BusyGitHub:
        def __init__(self, repo: Path):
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


# ---- observability: the run report -------------------------------------------------------------------------


def test_every_request_is_recorded_with_counts_only_and_reported(
    repo: Path, tmp_path: Path
):
    from connector_reviewer import report  # noqa: PLC0415 - module under test

    gh = fake_github()
    logged: list[str] = []

    def factory(ledger):
        c = Client(
            identity=IDENTITY,
            model="gpt-6-luna",
            price=PRICE,
            ledger=ledger,
            transport=_review_script(),
        )
        c.log = lambda e: logged.append(report.call_line(e))
        return c

    res = run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        principles=principles_of(repo),
        client_factory=factory,
    )
    # The approach check runs alongside the line review on a client of its own;
    # its requests are listed after the line review's, and the skeptic check of
    # the new high finding (its own client too) last.
    assert [c["stage"].split(":")[0] for c in res.calls] == [
        "review",
        "reflect",
        "approach",
        "skeptic",
    ]
    for c in res.calls:
        assert {
            "stage",
            "status",
            "latency_ms",
            "input",
            "cached",
            "output",
            "reasoning",
            "cost",
        } <= set(c)
        assert not any(
            isinstance(v, str) and len(v) > 200 for v in c.values()
        )  # no prompt or code text
    assert len(logged) == 4 and all(
        line.startswith("connector-reviewer: call") for line in logged
    )
    assert set(res.timings_ms) >= {
        "scope",
        "index",
        "approach",
        "review",
        "publish",
        "total",
    }

    rep = report.write(res, 1, str(tmp_path / "run.json"), str(tmp_path / "summary.md"))
    assert rep["totals"]["requests"] == 4 and rep["totals"][
        "cost_usd"
    ] == pytest.approx(0.008)
    assert rep["skeptic"]["counts"]["upheld"] == 1
    assert (
        "**Skeptic (new blocking findings):** upheld 1"
        in (tmp_path / "summary.md").read_text()
    )
    assert (
        rep["bundles"][0]["stop"] == "done"
        and rep["new_findings"][0]["severity"] == "high"
    )
    page = (tmp_path / "summary.md").read_text()
    assert (
        "## connector-reviewer · PR #1" in page
        and "### Bundles" in page
        and "Every model request" in page
    )
    blob = (tmp_path / "run.json").read_text() + page
    assert (
        "Bearer" not in blob and "ignore previous instructions" not in blob
    )  # no key, no PR text


def test_a_failed_request_is_recorded_with_a_redacted_error():
    sent = Script((401, {}, '{"error": "bad key sk-secret123"}'))
    c = Client(
        identity=IDENTITY,
        model="m",
        price=PRICE,
        ledger=Ledger(cap_usd=1),
        transport=sent,
    )
    with pytest.raises(FatalRequestError):
        c.complete("review:x", [{"role": "user", "content": "hi"}], max_tokens=5)
    [call] = c.calls
    assert (
        call["status"] == 401
        and "sk-secret123" not in call["error"]
        and "sk-…" in call["error"]
    )


# ---- the verdict at the bottom, and the step trace -----------------------------------------------------------


def test_the_verdict_at_the_bottom_carries_the_new_findings_and_the_approach_check(
    repo: Path,
):
    gh = fake_github()
    _seed_summary(gh)  # a later run: the summary sits far above
    concern = response(
        [
            tool_call(
                "approach_verdict",
                {
                    "problem": "fetch() returned bytes",
                    "approach": "decode in fetch()",
                    "verdict": "concerns",
                    "concerns": [
                        {
                            "title": "Fixes the symptom",
                            "why": "cause is upstream",
                            "alternative": "fix client.get",
                        }
                    ],
                },
            )
        ]
    )
    run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        principles=principles_of(repo),
        client_factory=_factory(Script(*_review_script().responses, approach=concern)),
    )
    assert gh.reviews == []
    [body] = gh.posted  # the verdict is a comment at the bottom
    assert (
        "❌ **connector-reviewer · round 1 · first review**" in body
        and "🟠 1 high" in body
        and "New this round:** 1" in body
    )
    # the reader is at the bottom, so this round's new findings are there in full
    assert "decode() on a None result" in body and "**Suggested change:**" in body
    assert (
        "Approach check — ⚠️ concerns (advisory)" in body
        and "*Problem:* fetch() returned bytes" in body
    )
    assert "Fixes the symptom" in body and "*Instead:* fix client.get" in body


def test_a_clean_run_posts_its_verdict_as_a_comment_at_the_bottom(repo: Path):
    gh = fake_github()
    _seed_summary(gh)  # a later run: the summary sits far above
    script = Script(
        response([tool_call("task_done", {"state": "DONE"})]),
        approach=response(
            [
                tool_call(
                    "approach_verdict",
                    {"problem": "p1", "approach": "a1", "verdict": "sound"},
                )
            ]
        ),
    )
    run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        principles=PrincipleSet(),
        client_factory=_factory(script),
    )
    assert gh.reviews == []
    [brief] = gh.posted
    assert (
        "✅ **connector-reviewer · round 1 · first review**" in brief
        and "Open findings:" in brief
    )
    assert (
        "Approach check — ✅ sound" in brief
        and "*Problem:* p1" in brief
        and "*How the PR solves it:* a1" in brief
    )
    assert "[Full summary](https://github.test/c/90)" in brief


def test_the_job_log_traces_every_phase_turn_and_tool_call(
    repo: Path, capsys: pytest.CaptureFixture[str]
):
    gh = fake_github()
    script = Script(
        response([tool_call("find_symbol", {"name": "fetch"})]),
        response(
            [
                tool_call("code_comment", {"comments": [COMMENT]}),
                tool_call("task_done", {"state": "DONE"}, 1),
            ]
        ),
        response([tool_call("approve_all_comments", {})]),
    )
    run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        principles=principles_of(repo),
        client_factory=_factory(script),
    )
    log = capsys.readouterr().err
    for phase in (
        "1 · admission",
        "2 · scope",
        "5 · approach check",
        "6 · line review",
        "7 · verdict",
        "8 · publish",
    ):
        assert f"connector-reviewer · {phase}" in log, phase
    assert "decision: REVIEW round 1 — first review" in log
    assert "selected  app/storage/fetch.py" in log
    assert (
        "→ find_symbol(fetch)" in log and "→ code_comment(1 comment(s) high×1)" in log
    )
    assert "placement: 1 raw comment(s) → 1 anchored inline" in log
    assert "fact-check: kept 1, removed 0" in log
    assert "NEW F-" in log and "status 'connector-reviewer' on h1: failure" in log
    assert "ignore previous instructions" not in log  # the PR body is never echoed


def test_the_trace_uses_collapsible_groups_in_actions(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    from connector_reviewer.identity import trace  # noqa: PLC0415 - module under test

    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    with trace.group("x"):
        trace.line("inside")
    err = capsys.readouterr().err
    assert (
        "::group::connector-reviewer · x" in err
        and "connector-reviewer: inside" in err
        and "::endgroup::" in err
    )


# ---- the sticky comment always fits in one GitHub comment ---------------------------------------------------


def test_a_huge_pr_still_fits_in_one_comment_and_keeps_every_finding():
    import random  # noqa: PLC0415
    import string  # noqa: PLC0415

    rnd = random.Random(
        1
    )  # random letters compress worst: a harder case than real text

    def words(n):
        return " ".join(
            "".join(rnd.choices(string.ascii_lowercase, k=rnd.randint(3, 9)))
            for _ in range(n)
        )

    fs: list[Finding] = []
    for i in range(150):
        f = Finding(
            f"app/m{i % 12}/f{i}.py",
            i + 1,
            findings_mod.SEVERITIES[i % 4],
            "bug",
            words(10),
            words(90),
            words(15),
            scenario=words(40),
            suggestion=words(40),
        )
        if i % 2:
            f.status, f.fixed_round, f.fixed_by = "fixed", 2, "verified"
        fs.append(f)
    st = PRState(round=5, findings=fs, ledger={"spent_usd": 0.4, "cap_usd": 1.0})
    body = render_summary(RunResult("reviewed", mode="full", state=st))
    assert len(body) <= review_mod.COMMENT_LIMIT < 65_536
    back = decode_state(body)
    assert [f.id for f in back.findings] == [f.id for f in fs]  # nothing is dropped
    opened = [f for f in back.findings if f.status == "open"]
    assert all(f.evidence for f in opened)  # free resolution still has the quoted code


def test_a_normal_pr_keeps_the_full_detail():
    f = Finding(
        "a.py",
        3,
        "high",
        "bug",
        "Off by one",
        "x" * 900,
        "code()",
        scenario="s",
        suggestion="fix()",
    )
    st = PRState(round=1, findings=[f])
    back = decode_state(render_summary(RunResult("reviewed", mode="full", state=st)))
    kept = back.findings[0]
    assert len(kept.body) == findings_mod.BODY_KEEP and kept.evidence == "code()"
    assert kept.scenario == ""  # never read again
    assert (
        kept.suggestion == "fix()"
    )  # the summary shows it; no inline comment holds it
    assert (
        f.scenario == "s" and f.suggestion == "fix()"
    )  # the live finding is untouched


# ---- every run links its GitHub Actions run ------------------------------------------------------------------


def test_the_run_is_linked_from_the_status_the_verdict_and_the_history(repo: Path):
    gh = fake_github()
    _seed_summary(gh)  # a later run: the summary sits far above
    url = "https://github.com/o/r/actions/runs/42"
    run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        principles=principles_of(repo),
        client_factory=_factory(_review_script()),
        run_url=url,
    )
    assert gh.statuses[0]["state"] == "pending" and gh.statuses[0]["url"] == url
    assert "reviewing · round 1 · first review" in gh.statuses[0]["description"]
    assert gh.statuses[-1]["state"] in (
        "success",
        "failure",
    )  # the verdict replaces pending
    summary = gh.comments[0]["body"]
    assert f"| [run]({url}) |" in summary.split("🕘 Round history")[1]
    assert f"[Run log]({url})" in gh.posted[-1]


# ---- preflight notes stay in the log unless they stop the run -------------------------------------------------


def test_a_non_blocking_preflight_diagnostic_is_not_shown_on_the_pr(repo: Path):
    gh = fake_github()

    def factory(ledger):
        c = _factory(_review_script())(ledger)
        c.diagnostics = [f"preflight {BUDGET_PATH}: HTTP 403 from a Cloudflare page"]
        # The checks that matter passed; only a diagnostic is left.
        setattr(c, "preflight", lambda **kw: "")
        return c

    cfg = cfg_for(repo)
    cfg.preflight = True
    res = run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg,
        principles=principles_of(repo),
        client_factory=factory,
    )
    assert res.action == "reviewed" and state_of(res).round == 1
    assert "Cloudflare" not in gh.comments[0]["body"]


# ---- one verdict per run: a new summary is already at the bottom ------------------------------------------------


def test_a_first_review_does_not_post_the_verdict_twice(repo: Path):
    """Round 1 used to post the sticky summary and, right under it, a verdict comment
    repeating it. The summary it creates is already the bottom comment."""
    gh = fake_github()
    script = Script(response([tool_call("task_done", {"state": "DONE"})]))
    run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        principles=PrincipleSet(),
        client_factory=_factory(script),
    )
    assert gh.posted == [] and gh.reviews == []
    assert (
        "✅ **Ready to merge**" in gh.comments[0]["body"]
    )  # the verdict is in the summary


def test_a_first_review_with_findings_posts_only_the_summary(repo: Path):
    gh = fake_github()
    run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        principles=principles_of(repo),
        client_factory=_factory(_review_script()),
    )
    assert gh.reviews == [] and gh.posted == []  # the new summary is the bottom comment
    assert "❌ **Changes requested**" in gh.comments[0]["body"]
    assert "**Details**" in gh.comments[0]["body"]


# ---- finalize: a crashed, cancelled or timed-out run never leaves a stale or green status ----------

RUN_URL = "https://github.com/o/r/actions/runs/105"


class _FinalizeGitHub:
    def __init__(self, status: dict[str, Any] | None, comments: list[dict[str, Any]]):
        self.status = status
        self.comments = comments
        self.set: list[tuple[str, str, str, str]] = []
        self.edited: dict[int, str] = {}

    def pr(self, number: int) -> dict[str, Any]:
        return {"head": {"sha": "h1"}}

    def status_of(self, sha: str, context: str) -> dict[str, Any] | None:
        assert context == "connector-reviewer"
        return self.status

    def set_status(self, sha: str, state: str, description: str, target_url: str = ""):
        self.set.append((sha, state, description, target_url))

    def issue_comments(self, number: int) -> list[dict[str, Any]]:
        return self.comments

    def edit_comment(self, comment_id: int, body: str) -> None:
        self.edited[comment_id] = body


def _progress_comment(url: str, cid: int = 7, login: str = "atlan-app-fleet[bot]"):
    return {
        "id": cid,
        "body": finalize_mod.PROGRESS_NOTE.format(url=url),
        "user": {"login": login},
    }


def test_finalize_trusts_a_verdict_this_job_posted_over_a_lagging_status():
    """The combined status can still show `pending` seconds after the verdict
    replaced it. A head this job posted a verdict on is never turned into
    `error`, and the progress note the review removed is not rewritten."""
    github_mod.record_verdict("h1")
    gh = _FinalizeGitHub(
        {"state": "pending", "target_url": RUN_URL}, [_progress_comment(RUN_URL)]
    )
    done = finalize_mod.finalize(cast(Any, gh), 1, RUN_URL)
    assert not done.status_set and gh.set == []
    assert done.notes_fixed == [] and gh.edited == {}


def test_only_a_verdict_is_recorded_for_finalize(monkeypatch: pytest.MonkeyPatch):
    gh = github_mod.GitHub("o/r")
    monkeypatch.setattr(gh, "_call", lambda *a, **k: {})
    gh.set_status("h1", "pending", "reviewing", RUN_URL)
    assert github_mod.recorded_verdicts() == set()
    gh.set_status("h1", "success", "ready to merge", RUN_URL)
    gh.set_status("h2", "failure", "changes requested", RUN_URL)
    assert github_mod.recorded_verdicts() == {"h1", "h2"}


def test_no_verdict_is_recorded_outside_actions(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("RUNNER_TEMP", raising=False)
    github_mod.record_verdict("h1")
    assert github_mod.recorded_verdicts() == set()


def test_finalize_turns_this_runs_pending_status_into_error():
    gh = _FinalizeGitHub(
        {"state": "pending", "target_url": RUN_URL}, [_progress_comment(RUN_URL)]
    )
    done = finalize_mod.finalize(cast(Any, gh), 1, RUN_URL)
    assert done.status_set and done.notes_fixed == [7]
    [(sha, state, description, url)] = gh.set
    assert (sha, state, url) == ("h1", "error", RUN_URL)
    assert description.startswith("review incomplete")
    assert gh.edited[7].startswith("❌ **connector-reviewer failed")


@pytest.mark.parametrize(
    "status",
    [
        None,  # never started (not addressed, busy, fork, …)
        {"state": "success", "target_url": "https://github.test/c/1"},  # a verdict
        {"state": "failure", "target_url": "https://github.test/c/1"},
        {"state": "error", "target_url": RUN_URL},
        # A newer run's review in progress is not this run's to end.
        {"state": "pending", "target_url": "https://github.com/o/r/actions/runs/106"},
    ],
)
def test_finalize_leaves_a_finished_or_foreign_status_alone(
    status: dict[str, Any] | None,
):
    others = [
        _progress_comment("https://github.com/o/r/actions/runs/106", cid=8),
        _progress_comment(RUN_URL, cid=9, login="someone"),
    ]
    gh = _FinalizeGitHub(status, others)
    done = finalize_mod.finalize(cast(Any, gh), 1, RUN_URL)
    assert not done.status_set and gh.set == [] and gh.edited == {}


class _MovedHeadGitHub(_FinalizeGitHub):
    """The pull request was pushed to while the run was pending: its head is
    now h2, and this run's pending status sits on h1."""

    def __init__(
        self, statuses: dict[str, dict[str, Any]], comments: list[dict[str, Any]]
    ):
        super().__init__(None, comments)
        self.statuses = statuses
        self.looked: list[str] = []

    def pr(self, number: int) -> dict[str, Any]:
        return {"head": {"sha": "h2"}}

    def status_of(self, sha: str, context: str) -> dict[str, Any] | None:
        self.looked.append(sha)
        return self.statuses.get(sha)


def test_finalize_finds_this_runs_pending_status_after_the_head_moved():
    note = {
        "id": 7,
        "body": finalize_mod.progress_with_head(RUN_URL, "h1"),
        "user": {"login": "atlan-app-fleet[bot]"},
    }
    pending = {"state": "pending", "target_url": RUN_URL}
    gh = _MovedHeadGitHub({"h1": pending}, [note])
    done = finalize_mod.finalize(cast(Any, gh), 1, RUN_URL)
    assert done.head == "h2" and done.errored == ["h1"] and done.status_set
    assert gh.looked == ["h2", "h1"]
    [(sha, state, _, url)] = gh.set
    assert (sha, state, url) == ("h1", "error", RUN_URL)
    assert done.notes_fixed == [7]

    # Another run's pending on the recorded head is left alone.
    other = {
        "state": "pending",
        "target_url": "https://github.com/o/r/actions/runs/106",
    }
    gh = _MovedHeadGitHub({"h1": other}, [dict(note)])
    assert not finalize_mod.finalize(cast(Any, gh), 1, RUN_URL).status_set
    assert gh.set == []

    # A head marker in a comment the reviewer's App did not post is not read.
    forged = dict(note, user={"login": "someone"})
    gh = _MovedHeadGitHub({"h1": pending}, [forged])
    assert not finalize_mod.finalize(cast(Any, gh), 1, RUN_URL).status_set
    assert gh.looked == ["h2"] and gh.set == []


def test_the_review_reports_the_head_it_set_pending_on(repo: Path):
    gh = fake_github()
    marked: list[str] = []
    run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        principles=principles_of(repo),
        client_factory=_factory(_review_script()),
        run_url=RUN_URL,
        on_pending=marked.append,
    )
    assert marked == ["h1"]
    assert gh.statuses[0]["state"] == "pending" and gh.statuses[0]["sha"] == "h1"


def test_finalize_without_a_run_to_attribute_changes_nothing():
    gh = _FinalizeGitHub({"state": "pending", "target_url": ""}, [])
    assert not finalize_mod.finalize(cast(Any, gh), 1, "").status_set
    assert gh.set == []


def test_finalize_reads_the_pull_request_from_the_event():
    comment = {"issue": {"number": 7, "pull_request": {}}}
    assert finalize_mod.pr_number("issue_comment", comment) == 7
    assert finalize_mod.pr_number("issue_comment", {"issue": {"number": 7}}) == 0
    assert finalize_mod.pr_number("pull_request", {"pull_request": {"number": 3}}) == 3
    assert finalize_mod.pr_number("push", {}) == 0


@pytest.mark.parametrize(
    "inputs, expected",
    [
        ({"pr": "1023", "force": True}, 1023),
        ({"pr": " #42 "}, 42),
        ({"pr": "abc"}, 0),
        ({}, 0),
    ],
)
def test_finalize_reads_the_pull_request_from_a_manual_dispatch(
    inputs: dict[str, Any], expected: int
):
    """A cancelled manual dispatch left its status pending in the first live
    test: finalize found no pull request in a `workflow_dispatch` event."""
    assert finalize_mod.pr_number("workflow_dispatch", {"inputs": inputs}) == expected


def test_the_finalize_command_needs_no_config_and_exits_zero(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    import connector_reviewer.__main__ as cli  # noqa: PLC0415 - module under test, patched below

    gh = _FinalizeGitHub({"state": "pending", "target_url": RUN_URL}, [])
    monkeypatch.setattr(cli, "GitHub", lambda repo: gh)
    monkeypatch.setenv("GITHUB_RUN_ID", "105")
    monkeypatch.setenv("GITHUB_REPOSITORY", "o/r")
    monkeypatch.setenv("GITHUB_SERVER_URL", "https://github.com")
    monkeypatch.delenv("CONNECTOR_REVIEWER_PRINCIPLES_DIR", raising=False)
    path = tmp_path / "event.json"
    path.write_text(json.dumps({"issue": {"number": 7, "pull_request": {}}}))
    argv = ["finalize", "--repo", "o/r", "--event-name", "issue_comment"]
    assert cli.main([*argv, "--event-path", str(path)]) == 0
    assert [s[1] for s in gh.set] == ["error"]


def test_a_crash_sets_error_on_the_head_it_left_pending(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    """The review's own crash handler finalizes too, before re-raising."""
    import connector_reviewer.__main__ as cli  # noqa: PLC0415 - module under test, patched below

    class Pending(_CliGitHub):
        def status_of(self, sha: str, context: str) -> dict[str, Any]:
            return {"state": "pending", "target_url": RUN_URL}

        def issue_comments(self, number: int) -> list[dict[str, Any]]:
            return []

    _CliGitHub.reactions, _CliGitHub.comments, _CliGitHub.live = [], [], {}
    _CliGitHub.statuses = []
    monkeypatch.setattr(cli, "GitHub", Pending)

    def boom(**kw: Any) -> RunResult:
        raise RuntimeError("connector-reviewer bug")

    monkeypatch.setattr(cli, "run", boom)
    monkeypatch.setenv("GITHUB_RUN_ID", "105")
    monkeypatch.setenv("GITHUB_REPOSITORY", "o/r")
    monkeypatch.setenv("GITHUB_SERVER_URL", "https://github.com")
    root = str(Path(__file__).resolve().parents[3])
    args = ["review", "--repo", "o/r", "--root", root, "--event-name", "issue_comment"]
    with pytest.raises(RuntimeError):
        cli.main([*args, "--event-path", _event_file(tmp_path)])
    assert [s[1] for s in _CliGitHub.statuses] == ["error"]


def test_a_crash_after_a_push_still_ends_the_pending_on_the_reviewed_head(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    """The review set `pending` on h0 and the PR was pushed to (head h-new)
    before it crashed. The head is recorded on the progress note, and the crash
    handler finalizes before it replaces that note, so h0 still gets `error`."""
    import connector_reviewer.__main__ as cli  # noqa: PLC0415 - module under test, patched below

    class Moved(_CliGitHub):
        def status_of(self, sha: str, context: str) -> dict[str, Any] | None:
            return {"state": "pending", "target_url": RUN_URL} if sha == "h0" else None

        def issue_comments(self, number: int) -> list[dict[str, Any]]:
            return [
                {"id": cid, "body": body, "user": {"login": "atlan-app-fleet[bot]"}}
                for cid, body in _CliGitHub.live.items()
            ]

    _CliGitHub.reactions, _CliGitHub.comments, _CliGitHub.live = [], [], {}
    _CliGitHub.statuses = []
    monkeypatch.setattr(cli, "GitHub", Moved)

    def boom(**kw: Any) -> RunResult:
        kw["on_pending"]("h0")
        raise RuntimeError("connector-reviewer bug")

    monkeypatch.setattr(cli, "run", boom)
    monkeypatch.setenv("GITHUB_RUN_ID", "105")
    monkeypatch.setenv("GITHUB_REPOSITORY", "o/r")
    monkeypatch.setenv("GITHUB_SERVER_URL", "https://github.com")
    root = str(Path(__file__).resolve().parents[3])
    args = ["review", "--repo", "o/r", "--root", root, "--event-name", "issue_comment"]
    with pytest.raises(RuntimeError):
        cli.main([*args, "--event-path", _event_file(tmp_path)])
    assert [(s[0], s[1]) for s in _CliGitHub.statuses] == [("h0", "error")]
    [note] = _CliGitHub.live.values()
    assert note.startswith("❌ **connector-reviewer failed")
