"""lens: the run report, the sticky summary, and the code-owner approval (lens/approve.py)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, cast

import pytest
from _lens_fixtures import *  # noqa: F403 - pytest collects the shared fixtures from here
from _lens_support import (
    _REPO,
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
    response,
    state_of,
    tool_call,
)
from lens import approve as approve_mod
from lens import findings as findings_mod
from lens import review as review_mod
from lens.findings import Finding, PRState
from lens.github import GitHubError
from lens.identity import IDENTITY
from lens.review import (
    RunResult,
    render_summary,
    run,
)
from lens.rules import RuleSet, load_rules
from reviewer_core.llm import (
    BUDGET_PATH,
    Client,
    FatalRequestError,
    Ledger,
)

# ---- observability: the run report -------------------------------------------------------------------------


def test_every_request_is_recorded_with_counts_only_and_reported(
    repo: Path, tmp_path: Path
):
    from lens import report  # noqa: PLC0415 - module under test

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
        rules=load_rules(repo / ".github" / "lens"),
        client_factory=factory,
    )
    assert [c["stage"].split(":")[0] for c in res.calls] == [
        "approach",
        "review",
        "reflect",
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
    assert len(logged) == 3 and all(line.startswith("lens: call") for line in logged)
    assert set(res.timings_ms) >= {
        "scope",
        "index",
        "approach",
        "review",
        "publish",
        "total",
    }

    rep = report.write(res, 1, str(tmp_path / "run.json"), str(tmp_path / "summary.md"))
    assert rep["totals"]["requests"] == 3 and rep["totals"][
        "cost_usd"
    ] == pytest.approx(0.006)
    assert (
        rep["bundles"][0]["stop"] == "done"
        and rep["new_findings"][0]["severity"] == "high"
    )
    page = (tmp_path / "summary.md").read_text()
    assert (
        "## lens · PR #1" in page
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


def test_workflow_uploads_the_run_report_even_on_failure():
    wf = (Path(__file__).resolve().parents[2] / "workflows" / "lens.yml").read_text()
    upload = wf.split("- name: Upload the run report", 1)[1]
    assert "if: always()" in upload and "/actions/upload-artifact-retry@" in upload
    assert "LENS_REPORT_PATH: ${{ runner.temp }}/lens-run.json" in wf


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
        rules=load_rules(repo / ".github" / "lens"),
        client_factory=_factory(Script(*_review_script().responses, approach=concern)),
    )
    assert gh.reviews == []
    [body] = gh.posted  # the verdict is a comment at the bottom
    assert (
        "❌ **lens · round 1 · first review**" in body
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
        rules=RuleSet([], {}),
        client_factory=_factory(script),
    )
    assert gh.reviews == []
    [brief] = gh.posted
    assert "✅ **lens · round 1 · first review**" in brief and "Open findings:" in brief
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
        rules=load_rules(repo / ".github" / "lens"),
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
        assert f"lens · {phase}" in log, phase
    assert "decision: REVIEW round 1 — first review" in log
    assert "selected  application_sdk/storage/fetch.py" in log
    assert (
        "→ find_symbol(fetch)" in log and "→ code_comment(1 comment(s) high×1)" in log
    )
    assert "placement: 1 raw comment(s) → 1 anchored inline" in log
    assert "fact-check: kept 1, removed 0" in log
    assert "NEW F-" in log and "status 'lens' on h1: failure" in log
    assert "ignore previous instructions" not in log  # the PR body is never echoed


def test_the_trace_uses_collapsible_groups_in_actions(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    from lens.identity import trace  # noqa: PLC0415 - module under test

    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    with trace.group("x"):
        trace.line("inside")
    err = capsys.readouterr().err
    assert (
        "::group::lens · x" in err and "lens: inside" in err and "::endgroup::" in err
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
            f"application_sdk/m{i % 12}/f{i}.py",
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
        rules=load_rules(repo / ".github" / "lens"),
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


# ---- the code-owner approval (lens/approve.py, the workflow's last step) ------------------------------------------


class _ApproveGH:
    """The App-token client: reads and dismissals only. It must never approve."""

    def __init__(
        self, *, head="h1", state="open", draft=False, author="someone", reviews=()
    ):
        self._pr: dict[str, Any] = {
            "head": {"sha": head},
            "state": state,
            "draft": draft,
            "user": {"login": author},
        }
        self._reviews: list[dict[str, Any]] = list(reviews)
        self.dismissed: list[int] = []

    def pr(self, n):
        return self._pr

    def reviews(self, n):
        return self._reviews

    def dismiss_review(self, n, review_id, message):
        self.dismissed.append(review_id)

    def approve(self, *a):  # pragma: no cover - must not be reached
        raise AssertionError("the App token must never post the approval")


class _Approver:
    """The code owner's client: used for the APPROVE call only."""

    def __init__(self):
        self.approved: list[tuple[str, str]] = []

    def approve(self, n, head, body):
        self.approved.append((head, body))

    def __getattr__(
        self, name
    ):  # pragma: no cover - any other call is a leak of the PAT's quota
        raise AssertionError(f"the approver token was used for {name}")


def _lens_approval(i, head, login="atlan-ci"):
    return {
        "id": i,
        "user": {"login": login},
        "state": "APPROVED",
        "commit_id": head,
        "body": approve_mod.SIGNATURE + " — every finding …",
    }


def _res(findings=(), *, action="reviewed", incomplete=(), pending=(), failed=False):
    st = PRState(
        reviewed_head="h1",
        round=2,
        findings=list(findings),
        pending_files=list(pending),
    )
    return RunResult(
        action,
        state=st,
        incomplete=list(incomplete),
        preflight_error="down" if failed else "",
    )


def test_approval_is_decided_only_when_every_finding_at_every_level_is_closed():
    nit = Finding("a.py", 1, "low", "style", "t", "b", "e")
    assert approve_mod.decision_for(_res()) == {
        "action": "approve",
        "head": "h1",
        "round": 2,
    }
    assert approve_mod.decision_for(_res([nit]))["action"] == "withdraw"  # an open nit
    nit.status = "fixed"
    assert approve_mod.decision_for(_res([nit]))["action"] == "approve"
    assert (
        approve_mod.decision_for(_res(incomplete=["b: fatal"]))["action"] == "withdraw"
    )
    assert approve_mod.decision_for(_res(pending=["x.py"]))["action"] == "withdraw"
    # a failed review sets the status to error: an earlier approval must not survive it
    assert approve_mod.decision_for(_res(failed=True))["action"] == "withdraw"
    assert approve_mod.decision_for(_res(action="skipped"))["action"] == "none"
    # a /lens dismiss that closes the last finding makes the reviewed head ready
    assert approve_mod.decision_for(_res(action="dismissed"))["action"] == "approve"


def test_a_ready_head_is_approved_by_the_code_owner_token_only():
    gh, owner = _ApproveGH(), _Approver()
    out = approve_mod.apply(
        cast(Any, gh),
        cast(Any, owner),
        {"pr": 1, "action": "approve", "head": "h1", "round": 2},
    )
    assert out == "approved h1 as atlan-ci"
    [(head, body)] = owner.approved
    assert head == "h1" and body.startswith(approve_mod.SIGNATURE) and "round 2" in body


@pytest.mark.parametrize(
    "gh, why",
    [
        (_ApproveGH(head="h2"), "head moved"),
        (_ApproveGH(draft=True), "closed or a draft"),
        (_ApproveGH(state="closed"), "closed or a draft"),
        (_ApproveGH(author="atlan-ci"), "authored this PR"),
        (_ApproveGH(reviews=[_lens_approval(5, "h1")]), "already approved"),
    ],
)
def test_no_approval_unless_every_condition_holds(gh, why):
    owner = _Approver()
    out = approve_mod.apply(
        cast(Any, gh),
        cast(Any, owner),
        {"pr": 1, "action": "approve", "head": "h1", "round": 2},
    )
    assert why in out and owner.approved == []


def test_withdraw_dismisses_only_lens_approvals_by_the_code_owner():
    human = {
        "id": 7,
        "user": {"login": "a-reviewer"},
        "state": "APPROVED",
        "commit_id": "h1",
        "body": "LGTM",
    }
    other_bot = dict(_lens_approval(8, "h1"), body="**SDK reviewer's verdict:** ready")
    gh = _ApproveGH(
        reviews=[_lens_approval(5, "h0"), _lens_approval(6, "h1"), human, other_bot]
    )
    out = approve_mod.apply(
        cast(Any, gh),
        cast(Any, _Approver()),
        {"pr": 1, "action": "withdraw", "head": "h1"},
    )
    assert gh.dismissed == [5, 6] and "withdrew 2" in out


def test_the_step_never_fails_a_finished_review(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    p = tmp_path / "d.json"
    assert approve_mod.run_step("o/r", str(p)) == 0  # no decision file
    approve_mod.write_decision(
        str(p), 1, {"action": "approve", "head": "h1", "round": 1}
    )
    monkeypatch.delenv("APPROVER_TOKEN", raising=False)
    assert approve_mod.run_step("o/r", str(p)) == 0
    assert "no APPROVER_TOKEN" in capsys.readouterr().out

    class Boom(GitHubError):
        pass

    def raising(*a, **k):
        raise Boom("403")

    monkeypatch.setenv("APPROVER_TOKEN", "t")
    monkeypatch.setattr(approve_mod, "apply", raising)
    assert approve_mod.run_step("o/r", str(p)) == 0
    assert "::warning::lens approve: could not act" in capsys.readouterr().out


def test_the_review_writes_the_decision_for_the_last_step(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    import lens.__main__ as cli  # noqa: PLC0415 - module under test, patched below

    _CliGitHub.reactions, _CliGitHub.comments, _CliGitHub.live = [], [], {}
    monkeypatch.setattr(cli, "GitHub", _CliGitHub)
    monkeypatch.setattr(cli, "run", lambda **kw: _res())
    out = tmp_path / "approval.json"
    monkeypatch.setenv("LENS_APPROVAL_PATH", str(out))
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
    assert json.loads(out.read_text()) == {
        "pr": 7,
        "action": "approve",
        "head": "h1",
        "round": 2,
    }


def test_only_the_approval_step_holds_the_code_owner_token():
    import yaml  # noqa: PLC0415

    wf = yaml.safe_load((_REPO / ".github" / "workflows" / "lens.yml").read_text())
    steps = wf["jobs"]["review"]["steps"]
    holders = [st.get("name") for st in steps if "ORG_PAT_GITHUB" in json.dumps(st)]
    assert holders == ["Approve as code owner (ready to merge only)"]
    review = next(st for st in steps if st.get("id") == "review")
    assert "APPROVER_TOKEN" not in json.dumps(review)
    step = next(st for st in steps if st.get("name") == holders[0])
    # A failed review exits 1 yet still decides "withdraw"; the step must run to act on it.
    assert step["if"] == "always()"
    assert "lens approve" in step["run"]


# ---- preflight notes stay in the log unless they stop the run -------------------------------------------------


def test_a_non_blocking_preflight_diagnostic_is_not_shown_on_the_pr(repo: Path):
    gh = fake_github()

    def factory(ledger):
        c: Any = _factory(_review_script())(ledger)
        c.diagnostics = [f"preflight {BUDGET_PATH}: HTTP 403 from a Cloudflare page"]
        c.preflight = lambda **kw: (
            ""
        )  # the checks that matter passed; only a diagnostic is left
        return c

    cfg = cfg_for(repo)
    cfg.preflight = True
    res = run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg,
        rules=load_rules(repo / ".github" / "lens"),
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
        rules=RuleSet([], {}),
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
        rules=load_rules(repo / ".github" / "lens"),
        client_factory=_factory(_review_script()),
    )
    assert gh.reviews == [] and gh.posted == []  # the new summary is the bottom comment
    assert "❌ **Changes requested**" in gh.comments[0]["body"]
    assert "**Details**" in gh.comments[0]["body"]


def test_a_failed_review_still_leaves_a_withdraw_decision(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    """The review step exits 1 on a model/transport failure; the decision is written
    first, so the always() approval step withdraws an approval the error status contradicts."""
    import lens.__main__ as cli  # noqa: PLC0415 - module under test, patched below

    _CliGitHub.reactions, _CliGitHub.comments, _CliGitHub.live = [], [], {}
    monkeypatch.setattr(cli, "GitHub", _CliGitHub)
    monkeypatch.setattr(cli, "run", lambda **kw: _res(failed=True))
    out = tmp_path / "approval.json"
    monkeypatch.setenv("LENS_APPROVAL_PATH", str(out))
    root = str(Path(__file__).resolve().parents[3])
    code = cli.main(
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
    assert code == 1
    assert json.loads(out.read_text())["action"] == "withdraw"
