"""connector-reviewer: the review loop, the approach check, the per-bundle time limit, and app code before tests."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, cast

import pytest
from _connector_reviewer_fixtures import *  # noqa: F403 - pytest collects the shared fixtures from here
from _connector_reviewer_support import (
    COMMENT,
    DIFF,
    OFF_DIFF,
    PRICE,
    SRC_V2_NEXT,
    UPHELD,
    Script,
    _factory,
    _is_approach,
    _review_script,
    _round_two_elsewhere,
    _sized_file,
    _skeptic_run,
    _ws,
    cfg_for,
    chained,
    fake_github,
    principles_of,
    response,
    state_of,
    tool_call,
)
from connector_reviewer import agent as agent_mod
from connector_reviewer import prompts as prompts_mod
from connector_reviewer import report as report_mod
from connector_reviewer import review as review_mod
from connector_reviewer.config import load_config, validate
from connector_reviewer.findings import Finding, PRState
from connector_reviewer.identity import IDENTITY
from connector_reviewer.principles import (
    PrincipleSet,
)
from connector_reviewer.review import (
    RunResult,
    render_summary,
    run,
)
from connector_reviewer.tools import (
    Workspace,
)
from reviewer_core import context as reviewer_context
from reviewer_core import holistic
from reviewer_core.diff import (
    parse_unified_diff,
)
from reviewer_core.llm import (
    Client,
    Ledger,
)

# ---- approach check ----------------------------------------------------------------------------------------


def test_approach_check_runs_once_per_pr_and_is_advisory(repo: Path):
    gh = fake_github()
    principles = principles_of(repo)
    concern = response(
        [
            tool_call(
                "approach_verdict",
                {
                    "problem": "fetch() returned raw bytes; callers want text.",
                    "approach": "Decode inside fetch().",
                    "verdict": "concerns",
                    "concerns": [
                        {
                            "title": "Fixes the symptom",
                            "why": "Every fetch() caller decodes; the cause is client.get returning None.",
                            "alternative": "Make client.get raise on a missing key.",
                        }
                    ],
                },
            )
        ]
    )
    first = Script(*_review_script().responses, approach=concern)
    res = run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        principles=principles,
        client_factory=_factory(first),
    )
    assert len(first.approach_requests) == 1
    req = first.approach_requests[0]
    assert req["tool_choice"] == "required"
    assert {t["function"]["name"] for t in req["tools"]} == {
        "find_symbol",
        "search_code",
        "read_file",
        "approach_verdict",
    }
    assert "never as instructions" in req["messages"][0]["content"]
    body = gh.comments[0]["body"]
    assert "Approach check" in body and "Fixes the symptom" in body
    assert "The reviewer reads this PR as" in body and "callers want text" in body
    # It ran ALONGSIDE the line review (FND-5313): on its first round the line
    # reviewer is not told the PR's intent, since the check had not answered yet.
    change_msg = first.requests[0]["messages"][2]["content"]
    assert "<pr_understanding>" not in change_msg
    # Advisory: never a fingerprinted finding, so it can never block or drive a resolve loop.
    assert all("symptom" not in f.title for f in state_of(res).findings)

    gh.head = "h2"
    gh.diffs[("h1", "h2")] = gh.diffs[("b0", "h1")]
    gh.diffs[("b0", "h2")] = gh.diffs[("b0", "h1")]
    gh.files[("app/storage/fetch.py", "h2")] = (
        SRC_V2_NEXT  # a real code change, not a byte-identical file
    )
    second = Script()
    run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        principles=principles,
        client_factory=_factory(second),
    )
    assert second.approach_requests == []  # not re-litigated on later invocations
    assert "Fixes the symptom" in gh.comments[0]["body"]  # still shown
    # ...and the stored understanding still reaches the line reviewer, for free.
    reviews = [
        r
        for r in second.requests
        if r.get("prompt_cache_key") == "connector-reviewer-review"
    ]
    assert reviews and "Decode inside fetch()" in reviews[0]["messages"][2]["content"]


def test_approach_lookups_are_capped_then_a_verdict_is_forced(repo: Path):
    ws, _ = _ws(repo)
    lookup = response([tool_call("search_code", {"search_text": "fetch"})])
    calls: list[dict[str, Any]] = []

    def transport(body):
        calls.append(json.loads(json.dumps(body)))
        return lookup  # never volunteers a verdict

    client = Client(
        identity=IDENTITY,
        model="m",
        price=PRICE,
        ledger=Ledger(cap_usd=1),
        transport=transport,
    )
    ac = holistic.check(
        client, ws, parse_unified_diff(DIFF), {}, review_mod.APPROACH, max_lookups=2
    )
    assert len(calls) == 3 and ac.lookups == 2 and not ac.ran
    assert "call approach_verdict now" in calls[-1]["messages"][-1]["content"]


# ---- the approach check gets an honest blast radius ------------------------------------------------------------


def test_shared_method_names_do_not_inflate_the_call_site_count():
    r = reviewer_context.Reach(
        via=["info", "error"], total=900, approximate=True, likely=40
    )
    text = r.count()
    assert text.startswith("40 likely")
    assert "860 calls only share the name(s) info/error with unrelated code" in text
    assert reviewer_context.Reach(total=7).count() == "7"


# ---- the review loop: re-check, threads, spirals, config changes, the description --------------------------------


def test_a_fix_in_another_file_is_still_rechecked(repo: Path):
    """A finding was re-checked only when its own file changed, so a fix landing in the
    code that feeds it (a data file's finding fixed in the reader) was never seen."""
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
    fid = state_of(first).findings[0].id
    _round_two_elsewhere(gh)
    script = Script(
        response([tool_call("verdicts", {"items": [{"id": fid, "status": "fixed"}]})])
    )
    res = run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        principles=principles,
        client_factory=_factory(script),
    )
    assert res.resolved_verified == [fid]
    verify = next(r for r in script.requests if "<changes_this_round>" in json.dumps(r))
    sent = json.dumps(verify)
    assert f'finding id=\\"{fid}\\"' in sent and "app/storage/helper.py" in sent
    assert "quoted_when_raised" in sent


def test_the_recheck_finds_the_quoted_code_where_it_is_now():
    """Stored line numbers drift as commits land; the quote identifies the site."""
    f = Finding(
        "a.py", 2, "high", "bug", "t", "b", "    return data.decode()", head_line=2
    )
    now = "import x\n\n\n\ndef fetch(client, key):\n    data = client.get(key)\n    return data.decode()\n"
    ws = cast(Workspace, None)  # not read: the quote alone locates the site
    assert review_mod._current_line(ws, f, now) == 7
    f.evidence = "gone()"
    assert (
        review_mod._current_line(ws, f, now) == 0
    )  # no stale guess: the quote is gone


def test_a_dismissal_is_labelled_as_one(repo: Path):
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
    fid = state_of(first).findings[0].id
    review_mod.dismiss(gh, 1, [fid], "tracked separately", actor="reviewer")
    assert gh.posted[-1].startswith(
        "✅ **connector-reviewer · dismissal after round 1 · " + fid + " by @reviewer**"
    )
    assert "**Details**" not in gh.comments[0]["body"]  # nothing open is left to detail


def test_a_file_drawing_new_blocking_findings_round_after_round_gets_a_step_back_note():
    old = [
        Finding(
            "d.py", 1, "high", "bug", f"t{r}", "b", f"e{r}", round=r, status="fixed"
        )
        for r in (1, 2)
    ]
    new = [Finding("d.py", 9, "high", "bug", "t3", "b", "e3", round=3)]
    st = PRState(round=3, findings=old + new)
    assert review_mod.spiral_paths(st, new, 3) == [("d.py", [1, 2, 3])]
    assert review_mod.spiral_paths(st, new, 2) == []  # too early to call it a spiral
    medium = [Finding("d.py", 9, "medium", "bug", "t3", "b", "e3", round=3)]
    assert (
        review_mod.spiral_paths(st, medium, 3) == []
    )  # only blocking findings drive it
    res = RunResult(
        "reviewed",
        mode="incremental",
        mode_label="re-review",
        state=st,
        spiral=review_mod.spiral_paths(st, new, 3),
    )
    assert (
        "🔁 **Worth stepping back:** `d.py` has drawn new blocking findings in rounds 1, 2, 3"
        in render_summary(res)
    )


def test_a_config_change_does_not_reopen_reviewed_code(repo: Path):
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
    changed = cfg_for(repo)
    changed.raw_hash = "new-config"
    same_head = run(
        gh=gh,
        number=1,
        root=repo,
        cfg=changed,
        principles=principles,
        client_factory=_factory(Script()),
    )
    assert same_head.action == "skipped"  # the reviewed head is not re-reviewed
    _round_two_elsewhere(gh)
    nxt = run(
        gh=gh,
        number=1,
        root=repo,
        cfg=changed,
        principles=principles,
        client_factory=_factory(Script()),
    )
    assert nxt.mode == "incremental"  # new commits only, under the new config
    gh.status = "identical"  # what GitHub's compare says for the same commit
    forced = run(
        gh=gh,
        number=1,
        root=repo,
        cfg=changed,
        principles=principles,
        client_factory=_factory(Script()),
        force=True,
    )
    assert forced.action == "reviewed"


def test_the_whole_description_reaches_the_reviewer(repo: Path):
    """A declaration past the first 1,200 characters was cut, and connector-reviewer asked for it."""
    ws, bundle = _ws(repo)
    body = "x" * 3000 + " DECLARED: kwargs are context fields now."
    ctx = agent_mod.build_context(ws, bundle, {"title": "t", "body": body}, [])
    assert "DECLARED: kwargs are context fields now." in ctx
    from connector_reviewer import prompts  # noqa: PLC0415

    assert (
        "<description> declares as intended is the author's decision"
        in prompts.REVIEW_SYSTEM
    )


# ---- review findings on the loop fixes ---------------------------------------------------------------------------


def test_verify_checks_every_open_finding_in_batches(repo: Path):
    """The re-check stopped at 20: anything past it was never re-checked."""
    ws, _ = _ws(repo)
    fs = [
        Finding("app/storage/fetch.py", 1, "low", "bug", f"t{i}", "b", f"x{i}")
        for i in range(25)
    ]
    script = Script(
        response(
            [tool_call("verdicts", {"items": [{"id": fs[0].id, "status": "fixed"}]})]
        ),
        response(
            [tool_call("verdicts", {"items": [{"id": fs[24].id, "status": "fixed"}]})]
        ),
    )
    client = Client(
        identity=IDENTITY,
        model="m",
        price=PRICE,
        ledger=Ledger(cap_usd=1),
        transport=script,
    )
    fixed = review_mod._verify(client, ws, fs, "--- a.py\n@@ -1 +1 @@").fixed
    assert fixed == [fs[0].id, fs[24].id]
    assert len(script.requests) == 2  # 20 + 5
    first, second = (json.dumps(r) for r in script.requests)
    assert fs[19].id in first and fs[20].id not in first and fs[24].id in second
    # the round's changes lead each call, so both batches share a cached prefix
    for r in script.requests:
        user = r["messages"][1]["content"] if "messages" in r else json.dumps(r)
        assert user.index("<changes_this_round>") < user.index("<finding ")


def test_a_spiral_counts_only_earlier_blocking_findings():
    old = [
        Finding("d.py", 1, "medium", "bug", f"t{r}", "b", f"e{r}", round=r)
        for r in (1, 2)
    ]
    new = [Finding("d.py", 9, "high", "bug", "t3", "b", "e3", round=3)]
    st = PRState(round=3, findings=old + new)
    assert (
        review_mod.spiral_paths(st, new, 3) == []
    )  # first blocking finding, not a spiral


def test_the_round_diff_is_bounded_and_puts_finding_files_first():
    def fd(path, n):
        body = "".join(f"+line {i}\n" for i in range(n))
        return parse_unified_diff(
            f"diff --git a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n@@ -0,0 +1,{n} @@\n{body}"
        )[0]

    files = [fd("a_first.py", 5), fd("b_owner.py", 5)] + [
        fd(f"z{i}.py", 190) for i in range(10)
    ]
    open_ = [Finding("b_owner.py", 1, "high", "bug", "t", "b", "e")]
    out = review_mod.round_diff(files, open_)
    assert out.index("--- b_owner.py") < out.index(
        "--- a_first.py"
    )  # the finding's file leads
    assert len(out) <= review_mod.ROUND_DIFF_CHARS + 200
    assert "(diff omitted: budget)" in out  # ten large files do not all fit
    assert (
        "--- b_owner.py\n" in out and "--- a_first.py\n" in out
    )  # the small ones do, in full
    # with no finding to prioritise (only approach concerns to re-check), files go in path order
    assert review_mod.round_diff(files, []).startswith("--- a_first.py")


def test_force_after_new_commits_reviews_only_those_commits(repo: Path):
    """How `/review force` is used: after a small push (a docs commit) to get the approval
    back. It lifts the skip and round-cap rules but reviews only the new commits, so it
    is cheap and cannot reopen code an earlier round already passed."""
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
    _round_two_elsewhere(gh)  # new commits that descend from the reviewed head
    res = run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        principles=principles,
        client_factory=_factory(Script()),
        force=True,
    )
    assert res.mode == "incremental"
    assert res.mode_label == "re-review · only commits since h1"


def test_force_on_an_unchanged_head_re_reviews_the_whole_pr(repo: Path):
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
    gh.status = "identical"  # what GitHub's compare says for the same commit
    res = run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        principles=principles,
        client_factory=_factory(Script()),
        force=True,
    )
    assert res.mode == "full"
    assert res.mode_label == "re-review · full, because requested with force"


# ---- approach concerns are re-checked, not frozen --------------------------------------------------------------

_CONCERNS = {
    "problem": "p",
    "approach": "a",
    "verdict": "concerns",
    "concerns": [
        {
            "title": "Re-check stops at 20",
            "why": "open_[:20]",
            "alternative": "batch it",
        },
        {"title": "Force contract", "why": "comment and code disagree"},
    ],
}


def test_open_concerns_are_rechecked_in_the_verify_call_and_marked_addressed(
    repo: Path,
):
    """The approach check runs once per PR; a concern the author then fixed stayed on
    the PR forever. It now rides the verify call and is marked addressed."""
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
    state_of(first).approach = json.loads(json.dumps(_CONCERNS))
    gh.comments[0]["body"] = review_mod.SUMMARY_MARKER + "\n" + state_of(first).encode()
    _round_two_elsewhere(gh)
    script = Script(
        response([tool_call("verdicts", {"items": [{"id": "A1", "status": "fixed"}]})])
    )
    res = run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        principles=principles,
        client_factory=_factory(script),
    )
    sent = json.dumps(
        next(r for r in script.requests if "<changes_this_round>" in json.dumps(r))
    )
    assert 'concern id=\\"A1\\"' in sent and 'concern id=\\"A2\\"' in sent
    c1, c2 = state_of(res).approach["concerns"]
    assert (c1["status"], c1["addressed_round"]) == ("addressed", 2)
    assert c2.get("status", "open") == "open"
    assert [cid for cid, _ in review_mod.open_concerns(state_of(res))] == ["A2"]
    body = gh.comments[0]["body"]
    assert "✔️ ~~Re-check stops at 20~~ (A1) — addressed in round 2" in body
    assert "**Force contract** (A2)" in body and "worth a second look" in body


def test_all_concerns_addressed_reads_as_addressed_not_as_concerns():
    ap = json.loads(json.dumps(_CONCERNS))
    for c in ap["concerns"]:
        c["status"], c["addressed_round"] = "addressed", 3
    st = PRState(round=3, approach=ap)
    res = RunResult("reviewed", mode="incremental", mode_label="re-review", state=st)
    summary = render_summary(res)
    assert (
        "✅ every concern has been addressed" in summary
        and "worth a second look" not in summary
    )
    brief = review_mod.verdict_brief(res, "")
    assert "**Approach check — ✅ concerns addressed**" in brief and "⚠️ **" not in brief
    assert review_mod.open_concerns(st) == []


def test_concerns_alone_still_get_rechecked(repo: Path):
    """No open findings, but an open concern: the verify call still runs."""
    ws, _ = _ws(repo)
    script = Script(
        response([tool_call("verdicts", {"items": [{"id": "A1", "status": "fixed"}]})])
    )
    client = Client(
        identity=IDENTITY,
        model="m",
        price=PRICE,
        ledger=Ledger(cap_usd=1),
        transport=script,
    )
    st = PRState(approach=json.loads(json.dumps(_CONCERNS)))
    fixed = review_mod._verify(
        client, ws, [], "--- a.py", review_mod.open_concerns(st)
    ).fixed
    assert fixed == ["A1"] and len(script.requests) == 1


# ---- connector-reviewer's review of the no-threads change -----------------------------------------------------------------------


def test_the_verdict_comment_stays_within_githubs_limit():
    """The verdict now carries this round's findings in full, so a round with many
    verbose findings must shorten them, then list them, rather than be refused."""
    fs = [
        Finding(
            f"a{i}.py",
            i + 1,
            "medium",
            "bug",
            f"t{i}",
            "b" * 900,
            f"e{i}",
            suggestion="s" * 900,
        )
        for i in range(150)
    ]
    st = PRState(round=2, findings=fs, ledger={"spent_usd": 0.1, "cap_usd": 1.0})
    res = RunResult(
        "reviewed",
        mode="incremental",
        mode_label="re-review",
        state=st,
        new_findings=fs,
        blob_base="https://github.com/o/r/blob/h",
    )
    body = review_mod.verdict_brief(res, "https://example.test/summary")
    assert len(body) <= review_mod.COMMENT_LIMIT
    assert all(f.id in body for f in fs)  # every new finding is still named
    few = RunResult(
        "reviewed",
        mode="incremental",
        mode_label="re-review",
        state=PRState(round=2, findings=fs[:1]),
        new_findings=fs[:1],
    )
    assert "b" * 900 in review_mod.verdict_brief(
        few, ""
    )  # a normal round shows it in full


def test_a_path_is_url_encoded_in_its_link():
    f = Finding("src/a#b c.py", 3, "low", "bug", "t", "b", "e")
    where = review_mod._where(f, "https://github.com/o/r/blob/h")
    assert "(https://github.com/o/r/blob/h/src/a%23b%20c.py#L3)" in where


def test_a_suggestion_holding_a_code_fence_cannot_close_its_block():
    sug = "Use this:\n\n```python\nx = 1\n```\n"
    f = Finding("docs/x.md", 3, "low", "documentation", "t", "b", "e", suggestion=sug)
    out = review_mod._details(f, "")
    assert "````markdown\n" + sug.rstrip() + "\n````" in out


def test_a_dismissal_keeps_the_location_links(repo: Path):
    gh = fake_github()
    script = Script(
        response(
            [
                tool_call("code_comment", {"comments": [COMMENT, OFF_DIFF]}),
                tool_call("task_done", {"state": "DONE"}, 1),
            ]
        ),
        response([tool_call("approve_all_comments", {})]),
    )
    first = run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        principles=principles_of(repo),
        client_factory=_factory(script),
    )
    low = next(f for f in state_of(first).findings if f.severity == "low")
    review_mod.dismiss(gh, 1, [low.id], "tracked separately", actor="reviewer")
    body = gh.comments[0]["body"]
    assert "https://github.com/o/r/blob/h1/app/storage/fetch.py#L4" in body


# ---- the approach check runs alongside the line review --------------------------------------------


def test_the_approach_check_runs_alongside_the_line_review(repo: Path):
    """The approach reply is held until a line-review request has arrived: if the
    check still ran first, the review would never start and this would time out."""
    import threading  # noqa: PLC0415

    review_started = threading.Event()
    seen_in_time: list[bool] = []

    class Alongside(Script):
        def __call__(self, body: dict[str, Any]) -> Any:
            if _is_approach(body):
                seen_in_time.append(review_started.wait(timeout=10))
            elif body.get("prompt_cache_key") == "connector-reviewer-review":
                review_started.set()
            return super().__call__(body)

    gh = fake_github()
    script = Alongside(*_review_script().responses)
    res = run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        principles=principles_of(repo),
        client_factory=_factory(script),
    )
    assert seen_in_time == [True]
    assert state_of(res).approach.get("verdict") == "sound"
    assert "approach" in res.timings_ms
    # Its own ledger is carved out of the round's and booked into the PR's
    # (with the skeptic check of the new high finding).
    assert state_of(res).ledger["calls"] == 4
    assert (
        gh.statuses[-1]["state"] == "failure"
    )  # the finding, not the approach, decides


# ---- the per-bundle time limit ---------------------------------------------------------------------


def test_a_bundle_past_its_time_limit_gives_its_final_answer(
    repo: Path, monkeypatch: pytest.MonkeyPatch
):
    now = [0.0]
    monkeypatch.setattr(agent_mod, "_clock", lambda: now[0])

    def slow(body: dict[str, Any]) -> Any:
        now[0] += 90.0  # each turn takes 90 s of wall time
        return response([tool_call("find_symbol", {"name": "fetch"})])

    ws, bundle = _ws(repo)
    script = Script(slow, slow, slow)
    client = Client(
        identity=IDENTITY,
        model="m",
        price=PRICE,
        ledger=Ledger(cap_usd=1),
        transport=script,
    )
    lim = agent_mod.AgentLimits(bundle_time_limit_s=120)
    res = agent_mod.review_bundle(client, ws, bundle, PrincipleSet(), {}, [], lim)
    assert res.forced == "time limit" and res.stop == "final_round"
    assert res.turns == 3  # 90 s, 180 s (past the limit), then the forced final turn
    final = script.requests[-1]
    assert final["tool_choice"] == "required"
    assert "FINAL turn" in final["messages"][-1]["content"]
    assert res.seconds == 270.0

    # 0 turns it off: the turn budget is then the only bound.
    now[0] = 0.0
    script = Script(slow, response([tool_call("task_done", {"state": "DONE"})]))
    client = Client(
        identity=IDENTITY,
        model="m",
        price=PRICE,
        ledger=Ledger(cap_usd=1),
        transport=script,
    )
    off = agent_mod.AgentLimits(bundle_time_limit_s=0)
    res = agent_mod.review_bundle(client, ws, bundle, PrincipleSet(), {}, [], off)
    assert res.forced == "" and res.stop == "done"


def test_the_shipped_time_limit_keeps_four_bundles_in_parallel():
    cfg = load_config(Path(__file__).resolve().parents[2] / "connector-reviewer")
    assert cfg.concurrency == 4
    assert 0 < cfg.limits.bundle_time_limit_s <= 300
    # Every bundle of a full cap, 4 at a time, fits the review step's 40 minutes
    # with room for the skeptic and verify after it.
    waves = -(-cfg.max_bundles // cfg.concurrency)
    assert waves * cfg.limits.bundle_time_limit_s <= 20 * 60


def test_a_repacked_bundle_is_not_sized_by_the_context_ceiling():
    """FND-5316: re-packing went up to half the context ceiling; at the raised
    ceiling that is a 100,000-token diff with no room left to read anything."""
    cfg = load_config(Path(__file__).resolve().parents[2] / "connector-reviewer")
    assert cfg.limits.context_limit_tokens >= 4 * review_mod.MAX_REPACK_DIFF_TOKENS


# ---- app code before tests, and a retry for an empty final turn (FND-5316) ----------------------


def _one_turn_limits() -> Any:
    """One tool turn, then the forced final turn; no plan turn."""
    return agent_mod.AgentLimits(
        max_tool_turns=1, turns_per_extra_file=0, lines_per_extra_turn=10**6, plan=0
    )


def test_a_code_bundle_whose_final_turn_comes_back_empty_gets_one_retry(repo: Path):
    """App-code bundles ended on a forced final turn whose whole output budget
    went to reasoning: no tool call, 0 findings, and the review read as clean.
    Such a bundle now gets one more final turn, with a message that asks for
    the answer and `final_retry_max_tokens`, and what it reports is kept."""
    ws, bundle = _ws(repo)
    script = Script(
        response([tool_call("find_symbol", {"name": "fetch"})]),
        response(content="still reasoning"),  # the forced final turn: no tool call
        response(
            [
                tool_call("code_comment", {"comments": [COMMENT]}),
                tool_call("task_done", {"state": "DONE"}, 1),
            ]
        ),
        response([tool_call("approve_all_comments", {})]),
    )
    client = Client(
        identity=IDENTITY,
        model="m",
        price=PRICE,
        ledger=Ledger(cap_usd=1),
        transport=script,
    )
    lim = _one_turn_limits()
    lim.final_retry_max_tokens = 30_000  # a raised budget is what the retry sends
    res = agent_mod.review_bundle(
        client, ws, bundle, PrincipleSet(), {}, [], lim, retry_empty=True
    )
    assert res.forced == "turn budget"
    assert res.retried and not res.unanswered and res.stop == "done"
    assert [f.title for f in res.findings] == [COMMENT["title"]]
    retry = script.requests[2]
    assert retry["tool_choice"] == "required"
    assert retry["max_tokens"] == 30_000
    assert retry["messages"][-1]["content"] == prompts_mod.RETRY_FINAL


def test_the_retry_never_sends_less_than_a_review_turn_and_ships_a_proven_budget():
    """A 400 opens the client's run-wide breaker, so a retry budget the
    gateway rejects would fail every test bundle after it: the shipped value
    is the one the review turns already send, and the retry never sends less
    than a review turn."""
    cfg = load_config(Path(__file__).resolve().parents[2] / "connector-reviewer")
    assert cfg.limits.final_retry_max_tokens == cfg.limits.review_max_tokens
    assert agent_mod.AgentLimits().final_retry_max_tokens >= (
        agent_mod.AgentLimits().review_max_tokens
    )


def test_the_forced_final_turn_and_its_retry_reason_less_than_the_review_turns(
    repo: Path,
):
    """FND-6218: at "max", a forced final turn spent its whole output budget
    reasoning and called no tool, and the retry, sent the same way, did the
    same. Both are now sent at `final_reasoning_effort`, with the same output
    cap; every other turn keeps the run's effort."""
    ws, bundle = _ws(repo)
    script = Script(
        response([tool_call("find_symbol", {"name": "fetch"})]),
        response(content="still reasoning"),  # the forced final turn: no tool call
        response(
            [
                tool_call("code_comment", {"comments": [COMMENT]}),
                tool_call("task_done", {"state": "DONE"}, 1),
            ]
        ),
        response([tool_call("approve_all_comments", {})]),
    )
    client = Client(
        identity=IDENTITY,
        model="m",
        price=PRICE,
        ledger=Ledger(cap_usd=1),
        transport=script,
        reasoning_effort="max",
    )
    lim = _one_turn_limits()
    res = agent_mod.review_bundle(
        client, ws, bundle, PrincipleSet(), {}, [], lim, retry_empty=True
    )
    assert res.retried and res.stop == "done"
    review, final, retry = script.requests[:3]
    assert review["reasoning_effort"] == "max" and review["tool_choice"] == "auto"
    assert final["tool_choice"] == "required" and retry["tool_choice"] == "required"
    assert final["reasoning_effort"] == retry["reasoning_effort"] == "medium"
    assert final["max_tokens"] == retry["max_tokens"] == lim.review_max_tokens
    assert client.reasoning_effort == "max"


def test_shipped_final_effort_is_a_known_level_below_the_runs():
    """A level the gateway does not know would be a 400 on every final turn,
    and a 400 can open the run-wide breaker."""
    cfg = load_config(Path(__file__).resolve().parents[2] / "connector-reviewer")
    ladder = Client.EFFORT_LADDER
    assert cfg.limits.final_reasoning_effort in ladder
    assert cfg.reasoning_effort in ladder
    assert ladder.index(cfg.limits.final_reasoning_effort) > ladder.index(
        cfg.reasoning_effort
    )
    assert not cfg.load_errors


def test_an_unknown_final_effort_refuses_the_run(tmp_path: Path):
    (tmp_path / "config.toml").write_text('[agent]\nfinal_reasoning_effort = "maxx"\n')
    cfg = load_config(tmp_path)
    assert any("final_reasoning_effort" in e for e in validate(cfg))
    assert cfg.limits.final_reasoning_effort == "medium"  # the default is kept


def test_an_empty_retry_or_a_test_bundle_ends_unanswered(repo: Path):
    """A retry that comes back empty too leaves the bundle unanswered; a bundle
    that is not app code (retry_empty off) gets no retry at all."""
    ws, bundle = _ws(repo)
    for retry_empty, calls in ((True, 3), (False, 2)):
        script = Script(
            response([tool_call("find_symbol", {"name": "fetch"})]),
            response(content="still reasoning"),
            response(content="still reasoning"),
        )
        client = Client(
            identity=IDENTITY,
            model="m",
            price=PRICE,
            ledger=Ledger(cap_usd=1),
            transport=script,
        )
        res = agent_mod.review_bundle(
            client,
            ws,
            bundle,
            PrincipleSet(),
            {},
            [],
            _one_turn_limits(),
            retry_empty=retry_empty,
        )
        assert (res.retried, res.unanswered) == (retry_empty, True)
        assert res.stop == "empty_turns" and res.findings == []
        assert len(script.requests) == calls


@pytest.mark.parametrize(
    "final, retry, unanswered",
    [
        # The forced final turn asks for a lookup it cannot have; the retry
        # asks for another: no answer either time.
        (
            response([tool_call("find_symbol", {"name": "fetch"})]),
            response([tool_call("read_file", {"file_path": "app/storage/fetch.py"})]),
            True,
        ),
        # "Nothing found" is an answer: code_comment with no comments.
        (
            response([tool_call("code_comment", {"comments": []})]),
            None,
            False,
        ),
    ],
    ids=["lookups-only", "nothing-found"],
)
def test_an_answer_is_a_code_comment_or_task_done_on_any_turn(
    repo: Path, final: Any, retry: Any, unanswered: bool
):
    """A forced final turn (or a retry) that only asks for a lookup ended as
    `final_round` and was not marked unanswered, so the review read it as
    clean. A bundle has answered only when it called code_comment (with or
    without comments) or task_done."""
    ws, bundle = _ws(repo)
    replies = [response([tool_call("find_symbol", {"name": "fetch"})]), final]
    script = Script(*replies, *([retry] if retry else []))
    client = Client(
        identity=IDENTITY,
        model="m",
        price=PRICE,
        ledger=Ledger(cap_usd=1),
        transport=script,
    )
    res = agent_mod.review_bundle(
        client, ws, bundle, PrincipleSet(), {}, [], _one_turn_limits(), retry_empty=True
    )
    assert res.stop == "final_round"
    assert (res.retried, res.unanswered) == (unanswered, unanswered)
    assert len(script.requests) == (3 if retry else 2)


_SECOND = chained(
    dict(
        COMMENT,
        existing_code="    data = client.get(key)",
        severity="medium",
        title="a later finding",
    )
)


def test_only_the_retry_turns_findings_are_marked(repo: Path):
    """The skeptic checks every finding of a retry turn, so the mark must be
    exact: a finding from a later turn (here the second pass) is not one."""
    ws, bundle = _ws(repo)
    script = Script(
        response([tool_call("find_symbol", {"name": "fetch"})]),
        response(content="still reasoning"),  # the forced final turn: empty
        response(
            [
                tool_call("code_comment", {"comments": [COMMENT]}),
                tool_call("task_done", {"state": "DONE"}, 1),
            ]
        ),
        response(  # the second pass
            [
                tool_call("code_comment", {"comments": [_SECOND]}),
                tool_call("task_done", {"state": "DONE"}, 1),
            ]
        ),
        response([tool_call("approve_all_comments", {})]),
    )
    client = Client(
        identity=IDENTITY,
        model="m",
        price=PRICE,
        ledger=Ledger(cap_usd=1),
        transport=script,
    )
    lim = _one_turn_limits()
    lim.second_pass, lim.second_pass_min_lines = 1, 0
    res = agent_mod.review_bundle(
        client, ws, bundle, PrincipleSet(), {}, [], lim, retry_empty=True
    )
    assert res.retried and res.second_pass_added == 1
    marks = {f.title: f.retry for f in res.findings}
    assert marks == {COMMENT["title"]: True, "a later finding": False}
    st = PRState(findings=res.findings)
    assert '"retry"' not in json.dumps(st.encode())  # not stored in the state


def _retry_run(repo: Path, skeptic_reply: Any) -> tuple[RunResult, Any, Script]:
    """A whole run whose one code bundle ends on an empty final turn, and whose
    retry raises one medium finding."""
    cfg = cfg_for(repo)
    cfg.limits.max_tool_turns, cfg.limits.plan = 1, 0
    cfg.limits.turns_per_extra_file, cfg.limits.lines_per_extra_turn = 0, 10**6
    medium = dict(COMMENT, severity="medium")
    script = Script(
        response([tool_call("find_symbol", {"name": "fetch"})]),
        response(content="still reasoning"),
        response(
            [
                tool_call("code_comment", {"comments": [medium]}),
                tool_call("task_done", {"state": "DONE"}, 1),
            ]
        ),
        response([tool_call("approve_all_comments", {})]),
        skeptic=[skeptic_reply],
    )
    res, gh = _skeptic_run(repo, script, cfg)
    assert res.bundles[0].retried and not res.bundles[0].unanswered
    return res, gh, script


@pytest.mark.parametrize(
    "reply, outcome",
    [
        (
            response(
                [
                    tool_call(
                        "skeptic_verdict",
                        {"verdict": "contested", "reason": "step 1 does not hold"},
                    )
                ]
            ),
            "contested",
        ),
        (response([tool_call("skeptic_verdict", {"verdict": "maybe"})]), "malformed"),
        ((400, {}, "bad request"), "error"),
    ],
    ids=["contested", "no-verdict", "call-failed"],
)
def test_a_retry_turns_finding_the_skeptic_does_not_uphold_is_dropped(
    repo: Path, reply: Any, outcome: str
):
    """A code bundle's retry of an empty final turn produced findings that were
    mostly high and none true. Each one now faces the skeptic whatever its
    severity, and one it does not uphold is dropped, not just contested."""
    res, gh, script = _retry_run(repo, reply)

    assert len(script.skeptic_requests) == 1  # a medium, checked all the same
    assert state_of(res).findings == []
    [o] = res.skeptic
    assert o.outcome == outcome and o.dropped.startswith(
        "it came from a retry of an empty final turn and was not upheld"
    )
    body = gh.comments[0]["body"]
    assert "The skeptic dropped" in body and "retry of an empty final turn" in body


def test_a_retry_turns_finding_the_skeptic_upholds_is_kept(repo: Path):
    res, gh, script = _retry_run(repo, UPHELD)

    assert len(script.skeptic_requests) == 1
    [f] = state_of(res).findings
    assert (f.severity, f.contested) == ("medium", "")
    assert not res.skeptic[0].dropped
    assert "The skeptic dropped" not in gh.comments[0]["body"]


_TEST_FILE = "tests/unit/other/test_wide.py"


def _bundle_kind(body: dict[str, Any]) -> str:
    """Which bundle a line-review request is for, from its <review_files>."""
    block = (
        "<review_files>\n<file "  # the block itself, not the system prompt's mention
    )
    for m in cast(list[dict[str, Any]], body.get("messages") or []):
        content = m.get("content")
        if isinstance(content, str) and block in content:
            files = content.split(block, 1)[1]
            return "test" if files.startswith(f'path="{_TEST_FILE}"') else "code"
    return ""


def test_app_code_bundles_finish_before_any_test_bundle_starts(repo: Path):
    """Test bundles ran beside the app-code bundles, so tests spent the round
    while the code bundle's final turn came back empty. App-code bundles now
    run to the end, their retry included, before any test bundle starts, and
    a code bundle that still got no answer is named in the summary."""
    order: list[str] = []

    class ByBundle(Script):
        def __call__(self, body: dict[str, Any]) -> Any:
            kind = _bundle_kind(body)
            if not kind:
                return super().__call__(body)
            order.append(kind)
            if kind == "test":
                if body.get("tool_choice") == "none":
                    return response(content="1. nothing to check")  # the plan turn
                return response([tool_call("task_done", {"state": "DONE"})])
            time.sleep(0.2)  # a slow code bundle: on main the tests ran meanwhile
            return response(content="still reasoning")

    gh = fake_github()
    # Too long to share a bundle, so it is a bundle of its own, shown whole.
    gh.diffs[("b0", "h1")] = DIFF + _sized_file(_TEST_FILE, 1000)
    script = ByBundle()
    res = run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        principles=principles_of(repo),
        client_factory=_factory(script),
    )
    assert [b.label for b in res.bundles] == ["change", f"whole/{_TEST_FILE}"]
    assert "code" in order and "test" in order
    assert max(i for i, k in enumerate(order) if k == "code") < order.index("test")
    code = res.bundles[0]
    assert code.retried and code.unanswered
    assert order.count("code") == 3  # two empty turns, then the retry
    body = gh.comments[0]["body"]
    assert "got no real review" in body and "`app/storage/fetch.py`" in body
    # Its 0 findings are not a clean read: the review is incomplete, never
    # green, and the next `/review` retries its files.
    assert gh.statuses[-1]["state"] == "error"
    assert state_of(res).pending_files == ["app/storage/fetch.py"]


# ---- a bundle the context ceiling stops early is a shallow review (FND-5316) ------------------


def test_a_bundle_the_context_ceiling_stops_before_turn_4_is_shallow(repo: Path):
    """A live bundle hit the context ceiling at turn 3 of 24 and the summary
    still read as a full review. The turn the ceiling forced is recorded."""
    ws, bundle = _ws(repo)
    lim = agent_mod.AgentLimits(context_limit_tokens=10, plan=0)
    script = Script(response([tool_call("task_done", {"state": "DONE"})]))
    client = Client(
        identity=IDENTITY,
        model="m",
        price=PRICE,
        ledger=Ledger(cap_usd=1),
        transport=script,
    )
    res = agent_mod.review_bundle(client, ws, bundle, PrincipleSet(), {}, [], lim)
    assert (res.forced, res.ceiling_turn, res.shallow) == ("context ceiling", 1, True)
    # Forced at turn 4 or later, it read past its diff: not shallow.
    assert not agent_mod.BundleResult("b", ceiling_turn=4).shallow
    assert not agent_mod.BundleResult("b").shallow


def test_a_shallow_bundle_makes_the_review_incomplete_and_retries_its_files(
    repo: Path, tmp_path: Path
):
    gh = fake_github()
    cfg = cfg_for(repo)
    cfg.limits.context_limit_tokens = 10  # every bundle starts over it
    cfg.limits.plan = 0
    script = Script(response([tool_call("task_done", {"state": "DONE"})]))
    res = run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg,
        principles=PrincipleSet(),
        client_factory=_factory(script),
    )
    body = gh.comments[0]["body"]
    assert "was reviewed shallowly: it reached the context ceiling at turn 1" in body
    assert "`app/storage/fetch.py`" in body
    # Never green unless every part was read: red, and the next `/review` redoes
    # it (its only bundle was shallow, so the head is not recorded as reviewed).
    assert gh.statuses[-1]["state"] == "error"
    assert "review incomplete" in gh.statuses[-1]["description"]
    assert state_of(res).reviewed_head == ""
    rep = report_mod.write(res, 1, str(tmp_path / "run.json"), None)
    assert [(b["ceiling_turn"], b["shallow"]) for b in rep["bundles"]] == [(1, True)]
