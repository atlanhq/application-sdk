"""connector-reviewer: whole runs: findings and state, the round rules, the verdict, base merges and restorations."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import release_gate
from _connector_reviewer_fixtures import *  # noqa: F403 - pytest collects the shared fixtures from here
from _connector_reviewer_support import (
    BIG_DIFF,
    COMMENT,
    DIFF,
    FP01_COMMENT,
    LEAD_ID,
    OFF_DIFF,
    PRICE,
    REPO,
    SRC_V1,
    SRC_V2,
    SRC_V2_NEXT,
    Script,
    _comment,
    _factory,
    _review_script,
    _seed_summary,
    _verify_requests,
    _ws,
    cfg_for,
    decide,
    decode_state,
    fake_github,
    principles_of,
    response,
    state_of,
    tool_call,
)
from connector_reviewer import agent as agent_mod
from connector_reviewer import event as event_mod
from connector_reviewer import findings as findings_mod
from connector_reviewer import review as review_mod
from connector_reviewer.config import Config, load_config
from connector_reviewer.findings import Finding, PRState, merge_new
from connector_reviewer.github import STATUS_CONTEXT
from connector_reviewer.identity import IDENTITY
from connector_reviewer.principles import (
    PrincipleSet,
)
from connector_reviewer.review import (
    SUMMARY_MARKER,
    RunResult,
    plan_bundles,
    render_summary,
    run,
    verdict_status,
)
from reviewer_core.diff import (
    parse_unified_diff,
)
from reviewer_core.llm import (
    Client,
    Ledger,
)

# ---- findings & state ------------------------------------------------------------------------------


def test_fingerprint_is_stable_across_rewording_and_line_moves():
    a = Finding(
        "p.py", 10, "high", "bug", "Decode on None", "x", "return data.decode()"
    )
    b = Finding(
        "p.py", 42, "high", "bug", "A different title", "y", "  return   data.decode()"
    )
    assert a.id == b.id
    st = PRState(findings=[a])
    assert merge_new(st, [b], round_no=2) == [] and st.findings[0].line == 42


def _same_quote_pair() -> list[dict[str, Any]]:
    """Two different findings on the same quoted line of the same file, in the
    same category: the replayed case where both got one id and one vanished.
    The second rests on FP01 and meets its High case; the first is a plain bug."""
    plain = dict(COMMENT, severity="medium", title="decode() on a None result")
    graded = dict(
        FP01_COMMENT,
        category="bug",
        title="A missing key is published as an empty page",
    )
    return [plain, graded]


def _pair_script(*first: Any, comments: list[dict[str, Any]] | None = None) -> Script:
    return Script(
        *first,
        response(
            [
                tool_call(
                    "code_comment",
                    {
                        "comments": comments
                        if comments is not None
                        else _same_quote_pair()
                    },
                ),
                tool_call("task_done", {"state": "DONE"}, 1),
            ]
        ),
        response([tool_call("approve_all_comments", {})]),
    )


def test_two_findings_on_one_quote_keep_their_own_ids_and_grades(repo: Path):
    """FND-5316: the id is `sha1(category, path, quote)`, so two different
    findings on one quoted line got the same id, and `merge_new` dropped the
    second as a restatement. Each now has its own id, both are stored and in
    the summary, and each is graded from its own comment."""
    gh = fake_github()
    res = run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        principles=principles_of(repo),
        client_factory=_factory(_pair_script()),
    )
    st = state_of(res)
    by_title = {f.title: f for f in st.findings}
    plain = by_title["decode() on a None result"]
    graded = by_title["A missing key is published as an empty page"]
    assert plain.id != graded.id
    # The finding that would have won the id keeps the plain fingerprint, so an
    # open finding on a live pull request keeps matching its stored record.
    assert plain.id == plain.fingerprint()
    # Graded from its own comment: the FP01 High case raises only the second.
    assert (plain.severity, graded.severity) == ("medium", "high")
    body = gh.comments[0]["body"]
    assert f"| {plain.id} |" in body and f"| {graded.id} |" in body

    # Round 2 reports both again: neither is new, and both keep their ids.
    ids = {plain.id, graded.id}
    gh.head = "h2"
    gh.diffs[("h1", "h2")] = gh.diffs[("b0", "h1")]
    gh.diffs[("b0", "h2")] = gh.diffs[("b0", "h1")]
    gh.files[("app/storage/fetch.py", "h2")] = SRC_V2_NEXT
    again = run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        principles=principles_of(repo),
        client_factory=_factory(
            _pair_script(response([tool_call("verdicts", {"items": []})]))
        ),
    )
    assert again.new_findings == []
    assert {f.id for f in state_of(again).findings} == ids


def test_ids_on_one_quote_do_not_depend_on_severity_or_order(repo: Path):
    """The model's severity and the order it writes findings in change from
    round to round. When the more severe finding kept the plain id, round 2
    with the severities swapped gave each finding the other's id: one was
    folded into the other's record and the other came back as new."""
    gh = fake_github()
    first = run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        principles=principles_of(repo),
        client_factory=_factory(_pair_script()),
    )
    ids = {f.title: f.id for f in state_of(first).findings}
    plain, graded = _same_quote_pair()
    gh.head = "h2"
    gh.diffs[("h1", "h2")] = gh.diffs[("b0", "h1")]
    gh.diffs[("b0", "h2")] = gh.diffs[("b0", "h1")]
    gh.files[("app/storage/fetch.py", "h2")] = SRC_V2_NEXT
    swapped = [dict(graded, severity="critical"), dict(plain, severity="high")]
    again = run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        principles=principles_of(repo),
        client_factory=_factory(
            _pair_script(
                response([tool_call("verdicts", {"items": []})]), comments=swapped
            )
        ),
    )
    assert again.new_findings == []
    assert {f.title: f.id for f in state_of(again).findings} == ids


def test_a_literal_repeat_of_a_finding_is_one_finding():
    """Only a repeat (same quote, principle and title) collapses: that is the
    same finding reported twice, not two findings."""
    a = Finding("p.py", 1, "high", "bug", "Decode on None", "x", "return d()")
    b = Finding("p.py", 1, "high", "bug", "  decode on none ", "y", "return d()")
    c = Finding("p.py", 1, "medium", "bug", "Another defect", "z", "return d()")
    kept = findings_mod.unique_ids([a, b, c])
    # Same principle (none): the title decides which keeps the plain id.
    assert kept == [a, c] and a.id != c.id and c.id == c.fingerprint()


def test_same_principle_findings_on_one_quote_keep_their_ids_across_rounds():
    """lens F-871acd: two findings on one quote with the same principle and
    different titles took the plain id by severity, so a round that swapped
    their grades swapped their ids."""

    def pair(sev_a: str, sev_b: str) -> list[Finding]:
        return [
            Finding(
                "p.py", 1, sev_a, "bug", "Loses rows", "x", "ret()", rule_id="FP01"
            ),
            Finding(
                "p.py", 1, sev_b, "bug", "Skips pages", "y", "ret()", rule_id="FP01"
            ),
        ]

    first = {f.title: f.id for f in findings_mod.unique_ids(pair("high", "medium"))}
    again = {f.title: f.id for f in findings_mod.unique_ids(pair("medium", "critical"))}
    assert first == again and len(set(first.values())) == 2


def test_a_second_pass_over_salted_findings_keeps_their_ids_and_sees_repeats():
    """lens F-11333f: the round pass grouped by the current id, so a finding
    one bundle had salted was not recognised when another bundle reported it
    alone, and got a third id. Groups are formed by the plain fingerprint."""

    def mk(rule: str, title: str) -> Finding:
        return Finding("p.py", 1, "high", "bug", title, "b", "ret()", rule_id=rule)

    one = findings_mod.unique_ids(
        [mk("FP01", "Loses rows"), mk("FP02", "Logs a token")]
    )
    other = findings_mod.unique_ids([mk("FP02", "Logs a token")])
    ids = {f.id for f in one}
    merged = findings_mod.unique_ids(one + other)
    assert len(merged) == 2 and {f.id for f in merged} == ids


def test_state_round_trips_through_the_comment_marker():
    st = PRState(
        reviewed_head="abc",
        round=2,
        findings=[Finding("p.py", 1, "low", "style", "t", "b", "e")],
    )
    back = PRState.decode("text " + st.encode() + " more")
    assert back and back.reviewed_head == "abc" and back.findings[0].title == "t"
    assert PRState.decode("no marker") is None


# ---- whole runs: the round rules ------------------------------------------------------------------------


def test_first_round_puts_every_finding_in_the_summary_and_opens_no_thread(repo: Path):
    """connector-reviewer opens no inline review threads (they had to be resolved by hand to merge):
    each finding, its explanation and its suggested change are in the summary."""
    gh = fake_github()
    res = run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        principles=principles_of(repo),
        client_factory=_factory(_review_script()),
    )
    assert res.action == "reviewed" and res.mode == "full"
    assert gh.reviews == []  # no review, no inline comment, no thread
    [summary] = gh.comments
    body = summary["body"]
    assert SUMMARY_MARKER in body and "Changes requested" in body
    fid = state_of(res).findings[0].id
    details = body.split("**Details**")[1]
    assert f"{fid} · high · bug · " in details
    assert " — decode() on a None result" in details
    assert "client.get returns None for a missing key" in details
    assert "**Suggested change:**" in details and "```python" in details
    assert "data.decode() if data is not None else None" in details
    link = "https://github.com/o/r/blob/h1/app/storage/fetch.py#L4"
    assert f"[`app/storage/fetch.py:4`]({link})" in body
    st = decode_state(body)
    # review + reflect + approach + the skeptic check of the one new high finding,
    # each booked at the cost LiteLLM reported.
    assert st and st.round == 1 and st.ledger["calls"] == 4
    assert st.ledger["spent_usd"] == pytest.approx(0.008)
    assert st.findings[0].suggestion  # kept: the next round's summary still shows it


def test_unchanged_head_costs_zero_model_calls(repo: Path):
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
    idle = Script()
    res = run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        principles=principles,
        client_factory=_factory(idle),
    )
    assert res.action == "skipped" and "already reviewed" in res.reason
    assert idle.requests == []


def test_a_fix_that_removes_the_quoted_code_resolves_for_free(repo: Path):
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
    fixed = SRC_V2.replace(
        "    return data.decode()",
        "    return data.decode() if data is not None else None",
    )
    gh.head = "h2"
    gh.diffs[("h1", "h2")] = (
        "diff --git a/app/storage/fetch.py b/app/storage/fetch.py\n"
        "--- a/app/storage/fetch.py\n+++ b/app/storage/fetch.py\n"
        "@@ -4 +4 @@\n-    return data.decode()\n+    return data.decode() if data is not None else None\n"
    )
    gh.diffs[("b0", "h2")] = gh.diffs[("b0", "h1")]
    gh.files[("app/storage/fetch.py", "h2")] = fixed
    script = Script()  # round 2 reviews only the delta; the model finds nothing new
    res = run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        principles=principles,
        client_factory=_factory(script),
    )
    assert res.mode == "incremental"
    assert res.resolved_free == [COMMENT and state_of(res).findings[0].id]
    body = gh.comments[0]["body"]
    assert "✅ **Ready to merge** — every finding is resolved" in body
    # Editing the summary in place keeps the history: what was fixed, when and how, and every round.
    f = state_of(res).findings[0]
    assert (f.round, f.fixed_round, f.fixed_by) == (1, 2, "code-gone")
    resolved = body.split("✔️ Resolved (1)")[1].split("</details>")[0]
    assert f.id in resolved and f.title in resolved
    assert "| round 1 | round 2 | its code was removed or rewritten |" in resolved
    history = body.split("🕘 Round history (2)")[1].split("</details>")[0]
    assert "| 1 | first review | `b0..h1` | 1 | 0 | 1 |" in history
    assert "| 2 | re-review · only commits since h1 | `h1..h2` | 0 | 1 | 0 |" in history
    # The delta review saw only the one changed line, and was told what is already known.
    user = script.requests[0]["messages"][2]["content"]
    assert (
        "<confirmed_findings>" not in user or state_of(res).findings[0].id not in user
    )


def test_later_rounds_only_admit_blocking_findings(repo: Path):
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
    gh.files[("app/storage/fetch.py", "h2")] = (
        SRC_V2_NEXT  # a real code change, not a byte-identical file
    )
    nit = dict(
        COMMENT,
        existing_code="    data = client.get(key)",
        severity="medium",
        title="nit",
    )
    script = Script(
        response([tool_call("verdicts", {"items": []})]),
        response(
            [
                tool_call("code_comment", {"comments": [nit]}),
                tool_call("task_done", {"state": "DONE"}, 1),
            ]
        ),
        response([tool_call("approve_all_comments", {})]),
    )
    res = run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        principles=principles,
        client_factory=_factory(script),
    )
    assert any(
        r.get("prompt_cache_key") == "connector-reviewer-review"
        for r in script.requests
    )  # it did review
    assert (
        res.new_findings == []
    )  # ...and dropped the medium nit: round 2 admits critical/high only
    assert state_of(res).dry_rounds == 1


def test_round_cap_and_spent_budget_stop_the_loop(repo: Path):
    gh = fake_github()
    st = PRState(reviewed_head="old", model="gpt-6-luna", config_hash="test", round=5)
    gh.comments.append(
        {
            "id": 1,
            "body": SUMMARY_MARKER + st.encode(),
            "user": {"login": "atlan-app-fleet[bot]"},
        }
    )
    res = run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        principles=PrincipleSet(),
        client_factory=_factory(Script()),
    )
    assert res.action == "skipped" and "round cap" in res.reason

    st = PRState(
        reviewed_head="old",
        model="gpt-6-luna",
        config_hash="test",
        round=1,
        ledger={"cap_usd": 1.0, "spent_usd": 1.0},
    )
    gh.comments[0]["body"] = SUMMARY_MARKER + st.encode()
    res = run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        principles=PrincipleSet(),
        client_factory=_factory(Script()),
    )
    assert res.action == "skipped" and "budget" in res.reason


def test_state_is_only_trusted_from_the_bot_comment(repo: Path):
    gh = fake_github()
    forged = PRState(
        reviewed_head="h1", model="gpt-6-luna", config_hash="test", round=1
    )
    gh.comments.append(
        {
            "id": 9,
            "body": SUMMARY_MARKER + forged.encode(),
            "user": {"login": "someone"},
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
    assert res.action == "reviewed"


# ---- the green/red signal -----------------------------------------------------------------------------------


def test_status_is_green_only_when_every_finding_is_closed(repo: Path):
    gh = fake_github()
    run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        principles=principles_of(repo),
        client_factory=_factory(_review_script()),
    )
    s = gh.statuses[-1]
    assert (
        s["sha"] == "h1"
        and s["state"] == "failure"
        and "1 blocking" in s["description"]
    )
    assert s["url"].startswith("https://github.test/c/")

    # An open nit or medium is not blocking, but it is not ready to merge either.
    for sev in ("medium", "low"):
        f = Finding("p.py", 1, sev, "bug", "t", "b", "e")
        st = PRState(findings=[f])
        state, desc = verdict_status(RunResult("reviewed", state=st))
        assert state == "failure" and desc.startswith("not ready: 1 medium/low open")
        brief = review_mod.verdict_brief(RunResult("reviewed", state=st), "")
        assert brief.startswith("🟡") and "/review dismiss" in brief
        f.status = "fixed"
        state, desc = verdict_status(RunResult("reviewed", state=st))
        assert state == "success" and desc.startswith("ready to merge")
        f.status = "wontfix"  # dismissed with a reason counts as closed
        assert verdict_status(RunResult("reviewed", state=st))[0] == "success"
    st = PRState(findings=[])
    assert (
        verdict_status(RunResult("reviewed", state=st, incomplete=["x"]))[0] == "error"
    )


# ---- the verdict, by level --------------------------------------------------------------------------------


def test_the_summary_shows_which_principle_each_finding_rests_on():
    """The live test could not tell which principles the reviewer used: the
    cited id was stored but never shown. Fleet (FP) and repo (RP) ids both show;
    a concrete bug, which needs no principle, says so."""
    fs = [
        Finding("a.py", 3, "high", "bug", "Retry widened", "b", "e1", rule_id="RP08"),
        Finding("a.py", 9, "medium", "bug", "Page dropped", "b", "e2", rule_id="FP01"),
        Finding("b.py", 1, "high", "bug", "Wrong field", "b", "e3"),
    ]
    body = render_summary(
        RunResult("reviewed", mode="full", state=PRState(round=1, findings=fs))
    )
    assert "| id | where | principle | finding |" in body
    assert "| `RP08` | Retry widened |" in body
    assert "| `FP01` | Page dropped |" in body
    assert "| — (concrete bug) | Wrong field |" in body
    assert "· `RP08` — Retry widened</summary>" in body


def test_summary_counts_and_groups_every_level_including_nits():
    fs = [
        Finding("a.py", 3, "critical", "security", "Token logged", "b", "e1"),
        Finding("a.py", 9, "high", "bug", "Off by one", "b", "e2"),
        Finding("b.py", 1, "medium", "performance", "N+1 query", "b", "e3"),
        Finding("b.py", 2, "low", "style", "Clearer name", "b", "e4"),
        Finding("b.py", 4, "low", "style", "Fixed one", "b", "e5", status="fixed"),
    ]
    st = PRState(
        round=1, findings=fs, ledger={"spent_usd": 0.04, "cap_usd": 1.0, "calls": 5}
    )
    body = render_summary(RunResult("reviewed", mode="full", state=st))
    assert "❌ **Changes requested** — 2 blocking" in body
    assert "🔴 1 critical · 🟠 1 high · 🟡 1 medium · ⚪ 1 low (nit)" in body
    assert body.index("#### 🔴 Critical (1) — blocks merge") < body.index(
        "#### 🟠 High (1) — blocks merge"
    )
    assert body.index("#### 🟡 Medium (1)") < body.index("#### ⚪ Low (nit) (1)")
    assert "#### 🟡 Medium (1) — blocks" not in body  # advisory levels never block
    # A resolved finding moves out of the open tables but keeps what it was.
    assert "✔️ Resolved (1)" in body
    assert "Fixed one" in body.split("✔️ Resolved (1)")[1]
    assert "Fixed one" not in body.split("✔️ Resolved (1)")[0]


def test_nits_are_capped_in_code_and_higher_levels_are_all_kept(repo: Path):
    ws, bundle = _ws(repo)
    nits = [
        dict(
            COMMENT,
            severity="low",
            category="style",
            title=f"nit {i}",
            existing_code="    data = client.get(key)",
        )
        for i in range(8)
    ]
    script = Script(
        response(
            [
                tool_call("code_comment", {"comments": [COMMENT, *nits]}),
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
    res = agent_mod.review_bundle(
        client, ws, bundle, PrincipleSet(), {}, [], agent_mod.AgentLimits(max_nits=3)
    )
    assert [f.severity for f in res.findings].count("low") <= 3
    assert any(f.severity == "high" for f in res.findings)


# ---- re-review after merging the base branch into the PR ---------------------------------------------------

# The PR's own change (base...head): one line in fetch.py.
PR_DIFF = (
    "diff --git a/app/storage/fetch.py b/app/storage/fetch.py\n"
    "--- a/app/storage/fetch.py\n+++ b/app/storage/fetch.py\n"
    "@@ -1,3 +1,3 @@\n-def fetch(client, key):\n+def fetch(client, key, timeout=None):\n"
    '     """Fetch one object."""\n     return client.get(key)\n'
)
# reviewed_head..head after `git merge main`: the author's line, a line main added to the
# same file, and a file only main changed.
MERGED_DIFF = (
    "diff --git a/app/storage/fetch.py b/app/storage/fetch.py\n"
    "--- a/app/storage/fetch.py\n+++ b/app/storage/fetch.py\n"
    "@@ -1,3 +1,4 @@\n-def fetch(client, key):\n+def fetch(client, key, timeout=None):\n"
    '     """Fetch one object."""\n+    MAIN_ONLY = 1\n     return client.get(key)\n'
    "diff --git a/app/common/other.py b/app/common/other.py\n"
    "--- a/app/common/other.py\n+++ b/app/common/other.py\n"
    "@@ -1 +1 @@\n-x = 1\n+x = 2\n"
)


def test_after_a_merge_an_authors_pure_deletion_keeps_its_hunk():
    """lens F-bee981: after a base merge the range is filtered to the PR's own
    change. A hunk with only removed lines must survive when the PR's own diff
    removes them too (the author's deletion), and still drop when only the merge
    removed them."""
    pr = parse_unified_diff(
        "diff --git a/m.py b/m.py\n--- a/m.py\n+++ b/m.py\n"
        "@@ -1,4 +1,3 @@\n keep_a\n-    guard()\n keep_b\n keep_c\n"
    )
    merged_range = parse_unified_diff(
        "diff --git a/m.py b/m.py\n--- a/m.py\n+++ b/m.py\n"
        "@@ -1,4 +1,3 @@\n keep_a\n-    guard()\n keep_b\n keep_c\n"
        "@@ -20,3 +19,2 @@\n other\n-    base_only_removed()\n tail\n"
    )
    kept, dropped, _ = review_mod.only_pr_changes(merged_range, pr)
    assert dropped == []
    [fd] = kept
    removed = [ln.text for h in fd.hunks for ln in h.lines if ln.kind == "-"]
    assert removed == ["    guard()"], (
        "the author's deletion stays; the merge's does not"
    )


def _merge_main_into_round_two(
    gh: Any, range_diff: str = MERGED_DIFF, pr_diff: str = PR_DIFF
) -> None:
    """Round two's head merges main: main moved on to b1 and the PR's merge base
    moved with it (the last reviewed head forked from b0)."""
    gh.head, gh.base = "h2", "b1"
    gh.merge_bases[("b1", "h1")] = "b0"
    gh.diffs[("h1", "h2")] = range_diff
    gh.diffs[("b1", "h2")] = pr_diff


def test_only_the_prs_own_change_is_kept_after_a_base_merge():
    kept, dropped, demoted = review_mod.only_pr_changes(
        parse_unified_diff(MERGED_DIFF), parse_unified_diff(PR_DIFF)
    )
    assert [f.path for f in kept] == ["app/storage/fetch.py"]
    assert dropped == ["app/common/other.py"]  # only main changed it
    assert demoted == 1  # main's line in the PR's file is context now, not a change
    fd = kept[0]
    assert fd.added_lines == {1}  # just the author's line
    assert "    MAIN_ONLY = 1" in fd.render() and "+    MAIN_ONLY" not in fd.render()


def test_a_re_review_after_merging_main_reviews_only_the_authors_change(repo: Path):
    gh = fake_github()
    gh.diffs[("b0", "h1")] = PR_DIFF
    gh.files[("app/storage/fetch.py", "h1")] = SRC_V1.replace(
        "key):", "key, timeout=None):"
    )
    principles = PrincipleSet()
    run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        principles=principles,
        client_factory=_factory(Script()),
    )
    _merge_main_into_round_two(gh)
    gh.files[("app/storage/fetch.py", "h2")] = (
        gh.files[("app/storage/fetch.py", "h1")].replace(
            '    """Fetch one object."""\n',
            '    """Fetch one object."""\n    MAIN_ONLY = 1\n',
        )
        + "\n# changed again\n"
    )
    script = Script()
    res = run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        principles=principles,
        client_factory=_factory(script),
    )
    assert res.mode == "incremental"
    reviews = [
        r
        for r in script.requests
        if r.get("prompt_cache_key") == "connector-reviewer-review"
    ]
    for r in reviews:
        files_block = r["messages"][2]["content"].split("<review_files>", 1)[1]
        assert "app/common/other.py" not in files_block
        assert "+    MAIN_ONLY" not in files_block


# ---- a restoration of base lines is the author's change, not a base merge (FND-5314) ----------

# The base branch disposes the client before the fetch; the PR at h1 dropped those
# two lines, and h2 puts them back, so the file matches the base branch there again.
RESTORE_PR_DIFF_H1 = (
    "diff --git a/app/storage/fetch.py b/app/storage/fetch.py\n"
    "--- a/app/storage/fetch.py\n+++ b/app/storage/fetch.py\n"
    "@@ -1,5 +1,4 @@\n-def fetch(client, key):\n+def fetch(client, key, timeout=None):\n"
    '     """Fetch one object."""\n'
    "-    client.reset()\n-    client.dispose()\n"
    "-    return client.get(key)\n+    data = client.get(key)\n+    return data.decode()\n"
)
RESTORE_RANGE_DIFF = (
    "diff --git a/app/storage/fetch.py b/app/storage/fetch.py\n"
    "--- a/app/storage/fetch.py\n+++ b/app/storage/fetch.py\n"
    "@@ -1,4 +1,6 @@\n def fetch(client, key, timeout=None):\n"
    '     """Fetch one object."""\n'
    "+    client.reset()\n+    client.dispose()\n"
    "     data = client.get(key)\n     return data.decode()\n"
)
RESTORE_PR_DIFF_H2 = (
    "diff --git a/app/storage/fetch.py b/app/storage/fetch.py\n"
    "--- a/app/storage/fetch.py\n+++ b/app/storage/fetch.py\n"
    "@@ -1,5 +1,6 @@\n-def fetch(client, key):\n+def fetch(client, key, timeout=None):\n"
    '     """Fetch one object."""\n'
    "     client.reset()\n     client.dispose()\n"
    "-    return client.get(key)\n+    data = client.get(key)\n+    return data.decode()\n"
)
RESTORED_SRC = SRC_V2.replace(
    '    """Fetch one object."""\n',
    '    """Fetch one object."""\n    client.reset()\n    client.dispose()\n',
)
# What a merge of main brings in: a file the PR does not touch.
MAIN_ONLY_DIFF = (
    "diff --git a/app/common/other.py b/app/common/other.py\n"
    "--- a/app/common/other.py\n+++ b/app/common/other.py\n"
    "@@ -1 +1 @@\n-x = 1\n+x = 2\n"
)


def _round_one_on_restore_fixture(
    gh: Any, repo: Path, pr_diff: str = RESTORE_PR_DIFF_H1
) -> tuple[PrincipleSet, str]:
    """Round 1 at h1 raises one finding on fetch.py that stays quoted at h2."""
    gh.diffs[("b0", "h1")] = pr_diff
    principles = principles_of(repo)
    first = run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        principles=principles,
        client_factory=_factory(_review_script()),
    )
    return principles, state_of(first).findings[0].id


def _review_files_blocks(script: Script) -> list[str]:
    return [
        r["messages"][2]["content"].split("<review_files>", 1)[1]
        for r in script.requests
        if r.get("prompt_cache_key") == "connector-reviewer-review"
    ]


def test_restoring_base_lines_without_a_merge_is_rechecked(
    repo: Path, capsys: pytest.CaptureFixture[str]
):
    """The live case: round 2 restored two lines the base branch has. No merge is in
    the range, yet the restoration was taken for one, 0 files were in range and
    verify was skipped, so the fixed finding stayed blocking."""
    gh = fake_github()
    principles, fid = _round_one_on_restore_fixture(gh, repo)
    gh.head = "h2"
    gh.diffs[("h1", "h2")] = RESTORE_RANGE_DIFF
    gh.diffs[("b0", "h2")] = RESTORE_PR_DIFF_H2
    gh.files[("app/storage/fetch.py", "h2")] = RESTORED_SRC
    script = Script(
        response([tool_call("verdicts", {"items": [{"id": fid, "status": "fixed"}]})])
    )
    capsys.readouterr()

    res = run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        principles=principles,
        client_factory=_factory(script),
    )

    log = capsys.readouterr().err
    assert res.mode == "incremental"
    assert "excluded changes that came from merging" not in log
    assert "no base-branch merge since the last review" in log
    assert "1 file(s) in range" in log
    assert res.verify_skipped == [] and res.resolved_verified == [fid]
    (verify,) = _verify_requests(script)
    assert "+    client.dispose()" in verify


def test_an_unreadable_merge_base_reviews_the_whole_range(
    repo: Path, capsys: pytest.CaptureFixture[str]
):
    """A failed compare (e.g. a rate limit) returns no merge base. That must not be
    taken as proof of a merge, which could drop an author's restoration from
    review with nothing marking the run incomplete: the whole range is kept."""
    gh = fake_github()
    principles, fid = _round_one_on_restore_fixture(gh, repo)
    gh.head = "h2"
    gh.diffs[("h1", "h2")] = RESTORE_RANGE_DIFF
    gh.diffs[("b0", "h2")] = RESTORE_PR_DIFF_H2
    gh.files[("app/storage/fetch.py", "h2")] = RESTORED_SRC
    gh.merge_bases[("b0", "h2")] = ""  # the compare request failed
    script = Script(
        response([tool_call("verdicts", {"items": [{"id": fid, "status": "fixed"}]})])
    )
    capsys.readouterr()

    res = run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        principles=principles,
        client_factory=_factory(script),
    )

    log = capsys.readouterr().err
    assert "the merge base could not be read: reviewing the whole range" in log
    assert "excluded changes that came from merging" not in log
    assert "1 file(s) in range" in log
    assert res.verify_skipped == [] and res.resolved_verified == [fid]


def test_a_real_base_merge_is_still_excluded(
    repo: Path, capsys: pytest.CaptureFixture[str]
):
    """Control: a range that only merges main (a file the PR does not touch) still
    leaves main's change out of review, and verify has nothing new to judge."""
    gh = fake_github()
    principles, fid = _round_one_on_restore_fixture(gh, repo)
    _merge_main_into_round_two(gh, MAIN_ONLY_DIFF, RESTORE_PR_DIFF_H1)
    gh.files[("app/storage/fetch.py", "h2")] = gh.files[("app/storage/fetch.py", "h1")]
    script = Script()
    capsys.readouterr()

    res = run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        principles=principles,
        client_factory=_factory(script),
    )

    log = capsys.readouterr().err
    assert res.mode == "incremental"
    assert "the merge base moved from b0 to b1" in log
    assert "excluded changes that came from merging the base branch: 1 file(s)" in log
    assert "0 file(s) in range" in log
    assert res.verify_skipped and fid in res.verify_skipped
    assert _verify_requests(script) == []
    assert all("app/common/other.py" not in b for b in _review_files_blocks(script))


DELETE_RANGE_DIFF = (
    "diff --git a/app/storage/fetch.py b/app/storage/fetch.py\n"
    "--- a/app/storage/fetch.py\n+++ b/app/storage/fetch.py\n"
    "@@ -1,6 +1,4 @@\n def fetch(client, key, timeout=None):\n"
    '     """Fetch one object."""\n'
    "-    client.reset()\n-    client.dispose()\n"
    "     data = client.get(key)\n     return data.decode()\n"
)


def test_a_round_that_only_deletes_lines_is_rechecked(repo: Path):
    """A commit that only deletes (here, lines the base branch has) adds no line at
    all, so it was dropped as a base merge too and verify never ran."""
    gh = fake_github()
    gh.files[("app/storage/fetch.py", "h1")] = RESTORED_SRC
    principles, fid = _round_one_on_restore_fixture(gh, repo, RESTORE_PR_DIFF_H2)
    gh.head = "h2"
    gh.diffs[("h1", "h2")] = DELETE_RANGE_DIFF
    gh.diffs[("b0", "h2")] = RESTORE_PR_DIFF_H1
    gh.files[("app/storage/fetch.py", "h2")] = SRC_V2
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

    assert res.mode == "incremental"
    assert res.verify_skipped == [] and res.resolved_verified == [fid]
    (verify,) = _verify_requests(script)
    assert "-    client.dispose()" in verify
    # The deletion is line-reviewed too (FND-5314), and nothing is unread.
    (block,) = _review_files_blocks(script)
    assert "-    client.dispose()" in block
    assert state_of(res).unread == {} and not res.incomplete


def test_a_merge_and_a_restoration_in_one_range_still_rechecks(
    repo: Path, capsys: pytest.CaptureFixture[str]
):
    """A merge of main and the author's restoration land in the same range: main's
    change stays out of review, and verify still runs and sees the restoration."""
    gh = fake_github()
    principles, fid = _round_one_on_restore_fixture(gh, repo)
    _merge_main_into_round_two(
        gh, RESTORE_RANGE_DIFF + MAIN_ONLY_DIFF, RESTORE_PR_DIFF_H2
    )
    gh.files[("app/storage/fetch.py", "h2")] = RESTORED_SRC
    script = Script(
        response([tool_call("verdicts", {"items": [{"id": fid, "status": "fixed"}]})])
    )
    capsys.readouterr()

    res = run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        principles=principles,
        client_factory=_factory(script),
    )

    log = capsys.readouterr().err
    assert "the merge base moved from b0 to b1" in log
    assert "excluded changes that came from merging the base branch" in log
    assert all("app/common/other.py" not in b for b in _review_files_blocks(script))
    assert res.verify_skipped == [] and res.resolved_verified == [fid]
    (verify,) = _verify_requests(script)
    assert "+    client.dispose()" in verify
    assert "app/common/other.py" not in verify


# ---- a finding off the diff is still a finding -----------------------------------------------------------------


def test_a_finding_off_the_diff_is_counted_stored_and_can_block_readiness(repo: Path):
    """A prior run showed "0 low" in the tally while listing one low finding below it,
    and the finding was never stored, so later rounds could not track it."""
    gh = fake_github()
    _seed_summary(gh)  # a later run: the summary sits far above
    script = Script(
        response(
            [
                tool_call("code_comment", {"comments": [COMMENT, OFF_DIFF]}),
                tool_call("task_done", {"state": "DONE"}, 1),
            ]
        ),
        response([tool_call("approve_all_comments", {})]),
    )
    res = run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        principles=principles_of(repo),
        client_factory=_factory(script),
    )
    off = [f for f in state_of(res).findings if f.title == OFF_DIFF["title"]]
    assert len(off) == 1 and off[0].line == 0 and off[0].head_line == 8  # stored
    body = gh.comments[0]["body"]
    assert "⚪ 1 low (nit)" in body  # counted in the tally
    assert "#### ⚪ Low (nit) (1)" in body and off[0].id in body.split("#### ⚪ Low")[1]
    assert OFF_DIFF["title"] in body.split("**Details**")[1]  # its full text is shown
    assert gh.reviews == []
    # Once the blocking one is fixed, the open nit still keeps the PR from "ready to merge".
    for f in state_of(res).findings:
        if f.severity == "high":
            f.status = "fixed"
    assert verdict_status(RunResult("reviewed", state=res.state))[0] == "failure"


# ---- verdict rules that differ from lens (FND-5313) -----------------------------------------------


def _open(severity: str, i: int = 0) -> Finding:
    return Finding(
        path="app/storage/fetch.py",
        line=4,
        severity=severity,
        category="bug",
        title=f"finding {i}",
        body="b",
        evidence=f"    x{i} = 1",
    )


@pytest.mark.parametrize(
    "state, incomplete, expected, words",
    [
        (PRState(reviewed_head="h1"), [], "success", "ready to merge"),
        (
            PRState(reviewed_head="h1", findings=[_open("high")]),
            [],
            "failure",
            "blocking",
        ),
        (
            PRState(reviewed_head="h1", findings=[_open("medium")]),
            [],
            "failure",
            "not ready",
        ),
        # A nit still keeps the status red: green means every finding is closed.
        (
            PRState(reviewed_head="h1", findings=[_open("low")]),
            [],
            "failure",
            "not ready",
        ),
        (
            PRState(reviewed_head="h1"),
            ["storage: fatal — x"],
            "error",
            "review incomplete",
        ),
        (
            PRState(
                reviewed_head="h1", unread={"app/big.py": "over 1500 changed lines"}
            ),
            [],
            "error",
            "1 file(s) not read",
        ),
        (
            PRState(reviewed_head="h1", pending_files=["app/storage/fetch.py"]),
            [],
            "error",
            "could not be reviewed in the last run",
        ),
        (
            PRState(
                reviewed_head="h1",
                findings=[_open("high")],
                waiver={"by": "lead", "reason": "known", "head": "h1"},
            ),
            ["storage: fatal — x"],
            "success",
            "waived by @lead",
        ),
        (
            PRState(exempt={"class": "version bump", "why": "w", "head": "h1"}),
            [],
            "success",
            "exempt: version bump",
        ),
    ],
)
def test_the_status_table_holds_for_every_verdict(
    state: PRState, incomplete: list[str], expected: str, words: str
):
    """success: ready, exempt, waived. failure: changes requested, not ready.
    error: incomplete. Nothing else is green."""
    res = RunResult("reviewed", state=state, head="h1", incomplete=incomplete)
    got, description = verdict_status(res)
    assert got == expected and words in description


SMALL_BIG_DIFF = (
    "diff --git a/app/storage/big.py b/app/storage/big.py\n"
    "new file mode 100644\n--- /dev/null\n+++ b/app/storage/big.py\n"
    "@@ -0,0 +1,2 @@\n+def big():\n+    return 1\n"
)


def test_source_too_large_to_read_is_incomplete_until_it_is_read(repo: Path):
    """A file skipped for size can never give a green verdict: not this round, not
    after the last finding is dismissed, not on a later round that does not touch
    it. Only reading it (or a waive) clears it."""
    gh = fake_github(diffs={("b0", "h1"): DIFF + BIG_DIFF})
    gh.files[("app/storage/big.py", "h1")] = "".join(
        f"    x{i} = {i}\n" for i in range(1600)
    )
    principles = principles_of(repo)
    res = run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        principles=principles,
        client_factory=_factory(_review_script()),
    )
    st = state_of(res)
    assert st.unread == {"app/storage/big.py": "over 1500 changed lines"}
    assert gh.statuses[-1]["state"] == "error"
    body = gh.comments[0]["body"]
    assert "Review incomplete" in body and review_mod.UNREAD_HINT in body
    assert "Comment `/review` to retry" not in body  # a retry reads the same file
    assert st.pending_files == []  # nothing a retry could fix

    # Dismissing the only finding does not make it green.
    fid = st.findings[0].id
    review_mod.dismiss(gh, 1, [fid], "accepted", actor="lead")
    assert gh.statuses[-1]["state"] == "error"
    assert "not read" in gh.statuses[-1]["description"]

    # A later round that does not touch the file still cannot read it.
    gh.head = "h2"
    gh.diffs[("h1", "h2")] = DIFF
    gh.diffs[("b0", "h2")] = DIFF + BIG_DIFF
    gh.files[("app/storage/fetch.py", "h2")] = SRC_V2_NEXT
    gh.files[("app/storage/big.py", "h2")] = gh.files[("app/storage/big.py", "h1")]
    res = run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        principles=principles,
        client_factory=_factory(Script()),
    )
    assert res.mode == "incremental"
    assert "app/storage/big.py" in state_of(res).unread
    assert gh.statuses[-1]["state"] == "error"

    # Once the file can be read, it is: whole, not only the new commits' slice.
    gh.head = "h3"
    gh.diffs[("h2", "h3")] = SMALL_BIG_DIFF
    gh.diffs[("b0", "h3")] = DIFF + SMALL_BIG_DIFF
    gh.files[("app/storage/fetch.py", "h3")] = SRC_V2_NEXT
    gh.files[("app/storage/big.py", "h3")] = "def big():\n    return 1\n"
    script = Script()
    res = run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        principles=principles,
        client_factory=_factory(script),
    )
    assert state_of(res).unread == {}
    assert any(
        '<file path="app/storage/big.py">' in r["messages"][2]["content"]
        for r in script.requests
    )
    assert gh.statuses[-1]["state"] == "success"


def test_a_clean_review_with_a_file_too_large_to_read_is_not_green(repo: Path):
    """The FND-5647 probe: a new 1,600-line source file is never sent to the
    model, and the model finds nothing in the rest. Nobody read that file, so
    the verdict the app release gate reads is not green."""
    gh = fake_github(diffs={("b0", "h1"): DIFF + BIG_DIFF})
    gh.files[("app/storage/big.py", "h1")] = "".join(
        f"    x{i} = {i}\n" for i in range(1600)
    )
    res = run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        principles=principles_of(repo),
        client_factory=_factory(
            Script(response([tool_call("task_done", {"state": "DONE"})]))
        ),
    )
    st = state_of(res)
    assert st.open_findings() == []
    assert st.unread == {"app/storage/big.py": "over 1500 changed lines"}
    got, why = verdict_status(res)
    assert got == "error" and got != "success" and "not read" in why
    assert gh.statuses[-1]["state"] == "error"


@pytest.mark.parametrize(
    ("body", "force", "large_files"),
    [
        ("/review", False, False),
        ("/review large-files", False, True),
        ("/review large-files force", True, True),
        ("/review force verify-budget large-files", True, True),
        ("/review\nlarge-files", False, False),  # a note below is not an option
    ],
)
def test_large_files_is_only_ever_opted_into(body, force, large_files):
    d = decide("issue_comment", _comment(body), REPO)
    assert d.run and (d.force, d.large_files) == (force, large_files)
    assert "[large-files]" in event_mod.REVIEW_USAGE


def test_large_files_reads_the_file_left_unread_and_only_that(repo: Path):
    """The default run leaves a 1,600-line file unread and names the opt-in. The
    opt-in on the same head reads that file alone, in parts, and nothing else."""
    gh = fake_github(diffs={("b0", "h1"): DIFF + BIG_DIFF})
    gh.files[("app/storage/big.py", "h1")] = "".join(
        f"    x{i} = {i}\n" for i in range(1600)
    )
    principles = principles_of(repo)
    run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        principles=principles,
        client_factory=_factory(
            Script(response([tool_call("task_done", {"state": "DONE"})]))
        ),
    )
    assert "comment `/review large-files`" in gh.comments[0]["body"]
    assert gh.statuses[-1]["state"] == "error"

    script = Script(*[response([tool_call("task_done", {"state": "DONE"})])] * 4)
    res = run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        principles=principles,
        client_factory=_factory(script),
        large_files=True,
    )
    assert res.mode == "retry"
    sent = json.dumps(script.requests)
    assert "x1599 = 1599" in sent  # the large file was read, to its last line
    assert "data.decode()" not in sent  # the already-reviewed file was not redone
    assert state_of(res).unread == {}
    assert gh.statuses[-1]["state"] == "success"


def test_files_past_the_bundle_cap_are_unread(monkeypatch: pytest.MonkeyPatch):
    def fd(path: str) -> str:
        # ~5,000 tokens each: two files are too many for one 9,000-token bundle.
        body = "".join(f'+x{i} = "{"v" * 40}"\n' for i in range(400))
        return (
            f"diff --git a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n"
            f"@@ -0,0 +1,400 @@\n{body}"
        )

    files = parse_unified_diff(fd("app/a/one.py") + fd("docs/two.py"))
    cfg = Config(price=PRICE)
    cfg.max_bundles = 1
    # Each file alone fills a re-packed bundle.
    monkeypatch.setattr(review_mod, "MAX_REPACK_DIFF_TOKENS", 1000)
    res = RunResult("reviewed")
    bundles = plan_bundles(files, cfg, res)
    assert [b.paths for b in bundles] == [["app/a/one.py"]]
    assert review_mod.unread_skips(res.skipped_files) == [
        ("docs/two.py", "bundle cap: not reviewed, past the 1-bundle cap")
    ]
    # A state written before FND-5316 says it the old way, and is still unread.
    old = ("docs/two.py", "bundle cap (lowest-risk code, after re-packing)")
    assert review_mod.unread_skips([old]) == [old]
    # What is skipped on purpose is not unread source.
    assert (
        review_mod.unread_skips(
            [
                ("uv.lock", "excluded by pattern"),
                ("a.png", "binary"),
                (".env", "may hold secrets: not sent to the model"),
                ("app/x.py", "deletion only"),
            ]
        )
        == []
    )


def test_a_head_the_round_cap_or_the_budget_stops_is_never_left_without_a_verdict(
    repo: Path,
):
    gh = fake_github()
    st = PRState(reviewed_head="old", model="gpt-6-luna", config_hash="test", round=5)
    gh.comments.append(
        {
            "id": 1,
            "body": SUMMARY_MARKER + st.encode(),
            "user": {"login": "atlan-app-fleet[bot]"},
        }
    )
    res = run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        principles=PrincipleSet(),
        client_factory=_factory(Script()),
        run_url="https://github.test/run/1",
    )
    assert res.action == "skipped"
    assert gh.statuses[-1]["sha"] == "h1" and gh.statuses[-1]["state"] == "error"
    assert "round cap" in gh.statuses[-1]["description"]

    st.round, st.ledger = 1, {"cap_usd": 1.0, "spent_usd": 1.0}
    gh.comments[0]["body"] = SUMMARY_MARKER + st.encode()
    run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        principles=PrincipleSet(),
        client_factory=_factory(Script()),
    )
    assert gh.statuses[-1]["state"] == "error"
    assert "budget" in gh.statuses[-1]["description"]
    assert "waive" in gh.statuses[-1]["description"]


# ---- waive: never by the pull request's own author (FND-5706) ----------------------------------


def _reviewed_with_a_blocking_finding(repo: Path):
    gh = fake_github()
    res = run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        principles=principles_of(repo),
        client_factory=_factory(_review_script()),
    )
    assert gh.statuses[-1]["state"] == "failure"
    assert state_of(res).open_findings(review_mod.BLOCKING)
    return gh


def test_the_pr_author_cannot_waive_their_own_pr(repo: Path):
    """A waive turns the status (and the Release Gate) green over open blocking
    findings and over an incomplete review, without closing a finding, so a
    second person must agree. The author closes findings with `dismiss`
    instead (FND-6150)."""
    gh = _reviewed_with_a_blocking_finding(repo)
    statuses, summary = list(gh.statuses), gh.comments[0]["body"]
    res = review_mod.waive(gh, 1, "ship it", actor=gh.author, actor_id=gh.author_id)
    assert res.action == "skipped" and res.reason == review_mod.SELF_WAIVE_REFUSAL
    assert gh.statuses == statuses  # still red: nothing was set aside
    assert gh.comments[0]["body"] == summary  # no waiver in the state
    assert decode_state(summary).waiver == {}
    assert "nothing was waived" in gh.posted[-1]
    assert "/review waive" in gh.posted[-1]
    # Someone else may: the same head then turns green with their name on it,
    # and the waiver records their id for the Release Gate to check.
    ok = review_mod.waive(gh, 1, "accepted risk", actor="lead", actor_id=LEAD_ID)
    assert ok.action == "waived"
    assert gh.statuses[-1]["state"] == "success"
    assert gh.statuses[-1]["description"] == "waived by @lead: accepted risk"
    assert decode_state(gh.comments[0]["body"]).waiver["by_id"] == LEAD_ID


def test_a_renamed_author_still_cannot_waive(repo: Path):
    """Identity is the numeric user id: the author's comment under a login that
    no longer matches the pull request's (a rename between the comment and the
    lookup) is still the author's."""
    gh = _reviewed_with_a_blocking_finding(repo)
    statuses = list(gh.statuses)
    res = review_mod.waive(
        gh, 1, "ship it", actor="renamed-author", actor_id=gh.author_id, post=False
    )
    assert res.action == "skipped" and res.reason == review_mod.SELF_WAIVE_REFUSAL
    assert gh.statuses == statuses


@pytest.mark.parametrize("who", ["actor", "author"])
def test_a_waive_is_refused_when_an_id_cannot_be_read(repo: Path, who: str):
    gh = _reviewed_with_a_blocking_finding(repo)
    actor_id = 0 if who == "actor" else LEAD_ID
    if who == "author":
        gh.author_id = 0
    statuses = list(gh.statuses)
    res = review_mod.waive(
        gh, 1, "ship it", actor="lead", actor_id=actor_id, post=False
    )
    assert res.action == "skipped" and "could not be read" in res.reason
    assert gh.statuses == statuses


# ---- dismiss and waive: who may clear a blocking finding (FND-6150) ------------------


GATE_APP = "atlan-app-fleet[bot]"  # the reviewer App, as the gate trusts it
# The policy connector-reviewer runs with: the shipped config.toml's, not a default.
SHIPPED_DISMISS_POLICY = load_config(
    Path(__file__).resolve().parents[2] / "connector-reviewer"
).dismiss_blocking


def _release_gate(gh: Any) -> tuple[bool, str]:
    """What the Release Gate decides about `gh`'s head, read the way it reads a
    real pull request: the reviewer App's newest status and the state in its
    summary comment, with the pull request's author as `gh` holds them."""
    status = gh.statuses[-1]
    row = {
        "context": STATUS_CONTEXT,
        "state": status["state"],
        "creator": {"login": GATE_APP},
        "description": status.get("description", ""),
        "target_url": "",
    }
    facts = release_gate.review_facts(
        rows=[row],
        reviewer_login=GATE_APP,
        load_state=lambda: decode_state(gh.comments[0]["body"]),
        classify=lambda: None,
        pr_author=gh.author,
        pr_author_id=gh.author_id,
    )
    return release_gate.decide_review(facts, gh.head)


def test_the_author_dismisses_blocking_findings_but_cannot_waive_them(repo: Path):
    """The rule, end to end through the Release Gate: the PR author may close
    each blocking finding with `dismiss`, its reason on record (FND-5993), and
    the gate passes; the author's `waive` of the same findings is refused, and
    the gate keeps failing (FND-5706). The two differ on purpose: a waive sets
    the whole verdict aside, an incomplete review included (the next test)."""
    gh = _reviewed_with_a_blocking_finding(repo)
    blocking = decode_state(gh.comments[0]["body"]).open_findings(review_mod.BLOCKING)
    assert _release_gate(gh)[0] is False
    refused = review_mod.waive(
        gh, 1, "ship it", actor=gh.author, actor_id=gh.author_id, post=False
    )
    assert refused.action == "skipped"
    assert _release_gate(gh)[0] is False
    res = review_mod.dismiss(
        gh,
        1,
        [f.id for f in blocking],
        "accepted risk",
        actor=gh.author,
        pr_author=gh.author,
        policy=SHIPPED_DISMISS_POLICY,
    )
    assert res.action == "dismissed" and not res.reason
    assert gh.statuses[-1]["state"] == "success"
    assert _release_gate(gh) == (True, "The connector review is green on this commit.")
    # What the gate tells the author says the same.
    assert "author may dismiss" in release_gate.NEXT_STEPS
    assert "needs someone other than the author" in release_gate.NEXT_STEPS
    assert "never turns an incomplete review green" in release_gate.NEXT_STEPS


def test_an_author_dismiss_never_turns_an_incomplete_review_green(repo: Path):
    """What only a waive can do, and so why it needs a second person: with a
    file left unread, dismissing every finding leaves the review incomplete and
    the gate red; another person's waive passes it."""
    gh = _reviewed_with_a_blocking_finding(repo)
    st = decode_state(gh.comments[0]["body"])
    st.unread = {"app/huge.py": "over 1500 changed lines"}
    gh.comments[0]["body"] = SUMMARY_MARKER + st.encode()
    ids = [f.id for f in st.open_findings()]
    review_mod.dismiss(
        gh,
        1,
        ids,
        "accepted risk",
        actor=gh.author,
        pr_author=gh.author,
        policy=SHIPPED_DISMISS_POLICY,
    )
    assert not decode_state(gh.comments[0]["body"]).open_findings()
    assert gh.statuses[-1]["state"] == "error"
    assert _release_gate(gh)[0] is False
    ok = review_mod.waive(gh, 1, "read by hand", actor="lead", actor_id=LEAD_ID)
    assert ok.action == "waived"
    assert _release_gate(gh)[0] is True
