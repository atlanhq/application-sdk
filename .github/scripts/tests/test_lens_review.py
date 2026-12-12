"""lens: whole runs: findings and state, the round rules, the verdict, base merges, restorations and the approach check."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from _lens_fixtures import *  # noqa: F403 - pytest collects the shared fixtures from here
from _lens_support import (
    COMMENT,
    DIFF,
    OFF_DIFF,
    PRICE,
    SRC_V1,
    SRC_V2,
    SRC_V2_NEXT,
    FakeGitHub,
    Script,
    _any_github,
    _factory,
    _review_script,
    _round_two_elsewhere,
    _seed_summary,
    _verify_requests,
    _ws,
    cfg_for,
    decode_state,
    fake_github,
    response,
    state_of,
    tool_call,
)
from lens import agent as agent_mod
from lens import review as review_mod
from lens.findings import Finding, PRState, merge_new
from lens.identity import IDENTITY
from lens.review import (
    SUMMARY_MARKER,
    RunResult,
    render_summary,
    run,
    verdict_status,
)
from lens.rules import RuleSet, load_rules
from reviewer_core import context as lens_context
from reviewer_core import holistic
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


def test_state_round_trips_through_the_comment_marker():
    st = PRState(
        reviewed_head="abc",
        round=2,
        findings=[Finding("p.py", 1, "low", "style", "t", "b", "e")],
    )
    back = decode_state("text " + st.encode() + " more")
    assert back and back.reviewed_head == "abc" and back.findings[0].title == "t"
    assert PRState.decode("no marker") is None


# ---- whole runs: the round rules ------------------------------------------------------------------------


def test_first_round_puts_every_finding_in_the_summary_and_opens_no_thread(repo: Path):
    """lens opens no inline review threads (they had to be resolved by hand to merge):
    each finding, its explanation and its suggested change are in the summary."""
    gh = fake_github()
    res = run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        rules=load_rules(repo / ".github" / "lens"),
        client_factory=_factory(_review_script()),
    )
    assert res.action == "reviewed" and res.mode == "full"
    assert gh.reviews == []  # no review, no inline comment, no thread
    [summary] = gh.comments
    body = summary["body"]
    assert SUMMARY_MARKER in body and "Changes requested" in body
    fid = state_of(res).findings[0].id
    details = body.split("**Details**")[1]
    assert f"{fid} · high · bug — decode() on a None result" in details
    assert "client.get returns None for a missing key" in details
    assert "**Suggested change:**" in details and "```python" in details
    assert "data.decode() if data is not None else None" in details
    link = "https://github.com/o/r/blob/h1/application_sdk/storage/fetch.py#L4"
    assert f"[`application_sdk/storage/fetch.py:4`]({link})" in body
    st = decode_state(body)
    # review + reflect + approach, each booked at the cost LiteLLM reported.
    assert st and st.round == 1 and st.ledger["calls"] == 3
    assert st.ledger["spent_usd"] == pytest.approx(0.006)
    assert st.findings[0].suggestion  # kept: the next round's summary still shows it


def test_unchanged_head_costs_zero_model_calls(repo: Path):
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
    idle = Script()
    res = run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        rules=rules,
        client_factory=_factory(idle),
    )
    assert res.action == "skipped" and "already reviewed" in res.reason
    assert idle.requests == []


def test_a_fix_that_removes_the_quoted_code_resolves_for_free(repo: Path):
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
    fixed = SRC_V2.replace(
        "    return data.decode()",
        "    return data.decode() if data is not None else None",
    )
    gh.head = "h2"
    gh.diffs[("h1", "h2")] = (
        "diff --git a/application_sdk/storage/fetch.py b/application_sdk/storage/fetch.py\n"
        "--- a/application_sdk/storage/fetch.py\n+++ b/application_sdk/storage/fetch.py\n"
        "@@ -4 +4 @@\n-    return data.decode()\n+    return data.decode() if data is not None else None\n"
    )
    gh.diffs[("b0", "h2")] = gh.diffs[("b0", "h1")]
    gh.files[("application_sdk/storage/fetch.py", "h2")] = fixed
    script = Script()  # round 2 reviews only the delta; the model finds nothing new
    res = run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        rules=rules,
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
    gh.files[("application_sdk/storage/fetch.py", "h2")] = (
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
        rules=rules,
        client_factory=_factory(script),
    )
    assert any(
        r.get("prompt_cache_key") == "lens-review" for r in script.requests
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
        rules=RuleSet([], {}),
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
        rules=RuleSet([], {}),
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
        rules=RuleSet([], {}),
        client_factory=_factory(_review_script()),
    )
    assert res.action == "reviewed"


# ---- approach check ----------------------------------------------------------------------------------------


def test_approach_check_runs_once_per_pr_and_is_advisory(repo: Path):
    gh = fake_github()
    rules = load_rules(repo / ".github" / "lens")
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
        rules=rules,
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
    assert "lens reads this PR as" in body and "callers want text" in body
    # It ran FIRST: the line reviewer was told the PR's intent.
    change_msg = first.requests[0]["messages"][2]["content"]
    assert "<pr_understanding>" in change_msg and "Decode inside fetch()" in change_msg
    # Advisory: never a fingerprinted finding, so it can never block or drive a resolve loop.
    assert all("symptom" not in f.title for f in state_of(res).findings)

    gh.head = "h2"
    gh.diffs[("h1", "h2")] = gh.diffs[("b0", "h1")]
    gh.diffs[("b0", "h2")] = gh.diffs[("b0", "h1")]
    gh.files[("application_sdk/storage/fetch.py", "h2")] = (
        SRC_V2_NEXT  # a real code change, not a byte-identical file
    )
    second = Script()
    run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        rules=rules,
        client_factory=_factory(second),
    )
    assert second.approach_requests == []  # not re-litigated on later invocations
    assert "Fixes the symptom" in gh.comments[0]["body"]  # still shown
    # ...and the stored understanding still reaches the line reviewer, for free.
    reviews = [r for r in second.requests if r.get("prompt_cache_key") == "lens-review"]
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


# ---- the green/red signal -----------------------------------------------------------------------------------


def test_status_is_green_only_when_every_finding_is_closed(repo: Path):
    gh = fake_github()
    run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        rules=load_rules(repo / ".github" / "lens"),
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
        assert brief.startswith("🟡") and "/lens dismiss" in brief
        f.status = "fixed"
        state, desc = verdict_status(RunResult("reviewed", state=st))
        assert state == "success" and desc.startswith("ready to merge")
        f.status = "wontfix"  # dismissed with a reason counts as closed
        assert verdict_status(RunResult("reviewed", state=st))[0] == "success"
    st = PRState(findings=[])
    assert (
        verdict_status(RunResult("reviewed", state=st, incomplete=["x"]))[0] == "error"
    )


def test_workflow_can_write_the_status():
    wf = (Path(__file__).resolve().parents[2] / "workflows" / "lens.yml").read_text()
    assert "statuses: write" in wf


# ---- the verdict, by level --------------------------------------------------------------------------------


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
        client, ws, bundle, RuleSet([], {}), {}, [], agent_mod.AgentLimits(max_nits=3)
    )
    assert [f.severity for f in res.findings].count("low") <= 3
    assert any(f.severity == "high" for f in res.findings)


# ---- re-review after merging the base branch into the PR ---------------------------------------------------

# The PR's own change (base...head): one line in fetch.py.
PR_DIFF = (
    "diff --git a/application_sdk/storage/fetch.py b/application_sdk/storage/fetch.py\n"
    "--- a/application_sdk/storage/fetch.py\n+++ b/application_sdk/storage/fetch.py\n"
    "@@ -1,3 +1,3 @@\n-def fetch(client, key):\n+def fetch(client, key, timeout=None):\n"
    '     """Fetch one object."""\n     return client.get(key)\n'
)
# reviewed_head..head after `git merge main`: the author's line, a line main added to the
# same file, and a file only main changed.
MERGED_DIFF = (
    "diff --git a/application_sdk/storage/fetch.py b/application_sdk/storage/fetch.py\n"
    "--- a/application_sdk/storage/fetch.py\n+++ b/application_sdk/storage/fetch.py\n"
    "@@ -1,3 +1,4 @@\n-def fetch(client, key):\n+def fetch(client, key, timeout=None):\n"
    '     """Fetch one object."""\n+    MAIN_ONLY = 1\n     return client.get(key)\n'
    "diff --git a/application_sdk/common/other.py b/application_sdk/common/other.py\n"
    "--- a/application_sdk/common/other.py\n+++ b/application_sdk/common/other.py\n"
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
    gh: FakeGitHub, range_diff: str = MERGED_DIFF, pr_diff: str = PR_DIFF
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
    assert [f.path for f in kept] == ["application_sdk/storage/fetch.py"]
    assert dropped == ["application_sdk/common/other.py"]  # only main changed it
    assert demoted == 1  # main's line in the PR's file is context now, not a change
    fd = kept[0]
    assert fd.added_lines == {1}  # just the author's line
    assert "    MAIN_ONLY = 1" in fd.render() and "+    MAIN_ONLY" not in fd.render()


def test_a_re_review_after_merging_main_reviews_only_the_authors_change(repo: Path):
    gh = fake_github()
    gh.diffs[("b0", "h1")] = PR_DIFF
    gh.files[("application_sdk/storage/fetch.py", "h1")] = SRC_V1.replace(
        "key):", "key, timeout=None):"
    )
    rules = RuleSet([], {})
    run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        rules=rules,
        client_factory=_factory(Script()),
    )
    _merge_main_into_round_two(gh)
    gh.files[("application_sdk/storage/fetch.py", "h2")] = (
        gh.files[("application_sdk/storage/fetch.py", "h1")].replace(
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
        rules=rules,
        client_factory=_factory(script),
    )
    assert res.mode == "incremental"
    reviews = [r for r in script.requests if r.get("prompt_cache_key") == "lens-review"]
    for r in reviews:
        files_block = r["messages"][2]["content"].split("<review_files>", 1)[1]
        assert "application_sdk/common/other.py" not in files_block
        assert "+    MAIN_ONLY" not in files_block


# ---- a restoration of base lines is the author's change, not a base merge (FND-5314) ----------

# The base branch disposes the client before the fetch; the PR at h1 dropped those
# two lines, and h2 puts them back, so the file matches the base branch there again.
RESTORE_PR_DIFF_H1 = (
    "diff --git a/application_sdk/storage/fetch.py b/application_sdk/storage/fetch.py\n"
    "--- a/application_sdk/storage/fetch.py\n+++ b/application_sdk/storage/fetch.py\n"
    "@@ -1,5 +1,4 @@\n-def fetch(client, key):\n+def fetch(client, key, timeout=None):\n"
    '     """Fetch one object."""\n'
    "-    client.reset()\n-    client.dispose()\n"
    "-    return client.get(key)\n+    data = client.get(key)\n+    return data.decode()\n"
)
RESTORE_RANGE_DIFF = (
    "diff --git a/application_sdk/storage/fetch.py b/application_sdk/storage/fetch.py\n"
    "--- a/application_sdk/storage/fetch.py\n+++ b/application_sdk/storage/fetch.py\n"
    "@@ -1,4 +1,6 @@\n def fetch(client, key, timeout=None):\n"
    '     """Fetch one object."""\n'
    "+    client.reset()\n+    client.dispose()\n"
    "     data = client.get(key)\n     return data.decode()\n"
)
RESTORE_PR_DIFF_H2 = (
    "diff --git a/application_sdk/storage/fetch.py b/application_sdk/storage/fetch.py\n"
    "--- a/application_sdk/storage/fetch.py\n+++ b/application_sdk/storage/fetch.py\n"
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
    "diff --git a/application_sdk/common/other.py b/application_sdk/common/other.py\n"
    "--- a/application_sdk/common/other.py\n+++ b/application_sdk/common/other.py\n"
    "@@ -1 +1 @@\n-x = 1\n+x = 2\n"
)


def _round_one_on_restore_fixture(
    gh: Any, repo: Path, pr_diff: str = RESTORE_PR_DIFF_H1
) -> tuple[RuleSet, str]:
    """Round 1 at h1 raises one finding on fetch.py that stays quoted at h2."""
    gh.diffs[("b0", "h1")] = pr_diff
    rules = load_rules(repo / ".github" / "lens")
    first = run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        rules=rules,
        client_factory=_factory(_review_script()),
    )
    assert first.state is not None
    return rules, state_of(first).findings[0].id


def _review_files_blocks(script: Script) -> list[str]:
    return [
        r["messages"][2]["content"].split("<review_files>", 1)[1]
        for r in script.requests
        if r.get("prompt_cache_key") == "lens-review"
    ]


def test_restoring_base_lines_without_a_merge_is_rechecked(
    repo: Path, capsys: pytest.CaptureFixture[str]
):
    """The live case: round 2 restored two lines the base branch has. No merge is in
    the range, yet the restoration was taken for one, 0 files were in range and
    verify was skipped, so the fixed finding stayed blocking."""
    gh = _any_github()
    rules, fid = _round_one_on_restore_fixture(gh, repo)
    gh.head = "h2"
    gh.diffs[("h1", "h2")] = RESTORE_RANGE_DIFF
    gh.diffs[("b0", "h2")] = RESTORE_PR_DIFF_H2
    gh.files[("application_sdk/storage/fetch.py", "h2")] = RESTORED_SRC
    script = Script(
        response([tool_call("verdicts", {"items": [{"id": fid, "status": "fixed"}]})])
    )
    capsys.readouterr()

    res = run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        rules=rules,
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
    gh = _any_github()
    rules, fid = _round_one_on_restore_fixture(gh, repo)
    gh.head = "h2"
    gh.diffs[("h1", "h2")] = RESTORE_RANGE_DIFF
    gh.diffs[("b0", "h2")] = RESTORE_PR_DIFF_H2
    gh.files[("application_sdk/storage/fetch.py", "h2")] = RESTORED_SRC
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
        rules=rules,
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
    gh = _any_github()
    rules, fid = _round_one_on_restore_fixture(gh, repo)
    _merge_main_into_round_two(gh, MAIN_ONLY_DIFF, RESTORE_PR_DIFF_H1)
    gh.files[("application_sdk/storage/fetch.py", "h2")] = gh.files[
        ("application_sdk/storage/fetch.py", "h1")
    ]
    script = Script()
    capsys.readouterr()

    res = run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        rules=rules,
        client_factory=_factory(script),
    )

    log = capsys.readouterr().err
    assert res.mode == "incremental"
    assert "the merge base moved from b0 to b1" in log
    assert "excluded changes that came from merging the base branch: 1 file(s)" in log
    assert "0 file(s) in range" in log
    assert res.verify_skipped and fid in res.verify_skipped
    assert _verify_requests(script) == []
    assert all(
        "application_sdk/common/other.py" not in b for b in _review_files_blocks(script)
    )


DELETE_RANGE_DIFF = (
    "diff --git a/application_sdk/storage/fetch.py b/application_sdk/storage/fetch.py\n"
    "--- a/application_sdk/storage/fetch.py\n+++ b/application_sdk/storage/fetch.py\n"
    "@@ -1,6 +1,4 @@\n def fetch(client, key, timeout=None):\n"
    '     """Fetch one object."""\n'
    "-    client.reset()\n-    client.dispose()\n"
    "     data = client.get(key)\n     return data.decode()\n"
)


def test_a_round_that_only_deletes_lines_is_rechecked(repo: Path):
    """A commit that only deletes (here, lines the base branch has) adds no line at
    all, so it was dropped as a base merge too and verify never ran."""
    gh = _any_github()
    gh.files[("application_sdk/storage/fetch.py", "h1")] = RESTORED_SRC
    rules, fid = _round_one_on_restore_fixture(gh, repo, RESTORE_PR_DIFF_H2)
    gh.head = "h2"
    gh.diffs[("h1", "h2")] = DELETE_RANGE_DIFF
    gh.diffs[("b0", "h2")] = RESTORE_PR_DIFF_H1
    gh.files[("application_sdk/storage/fetch.py", "h2")] = SRC_V2
    script = Script(
        response([tool_call("verdicts", {"items": [{"id": fid, "status": "fixed"}]})])
    )

    res = run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        rules=rules,
        client_factory=_factory(script),
    )

    assert res.mode == "incremental"
    assert res.verify_skipped == [] and res.resolved_verified == [fid]
    (verify,) = _verify_requests(script)
    assert "-    client.dispose()" in verify
    # The deletion is line-reviewed too (FND-5314).
    (block,) = _review_files_blocks(script)
    assert "-    client.dispose()" in block


def test_a_merge_and_a_restoration_in_one_range_still_rechecks(
    repo: Path, capsys: pytest.CaptureFixture[str]
):
    """A merge of main and the author's restoration land in the same range: main's
    change stays out of review, and verify still runs and sees the restoration."""
    gh = _any_github()
    rules, fid = _round_one_on_restore_fixture(gh, repo)
    _merge_main_into_round_two(
        gh, RESTORE_RANGE_DIFF + MAIN_ONLY_DIFF, RESTORE_PR_DIFF_H2
    )
    gh.files[("application_sdk/storage/fetch.py", "h2")] = RESTORED_SRC
    script = Script(
        response([tool_call("verdicts", {"items": [{"id": fid, "status": "fixed"}]})])
    )
    capsys.readouterr()

    res = run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        rules=rules,
        client_factory=_factory(script),
    )

    log = capsys.readouterr().err
    assert "the merge base moved from b0 to b1" in log
    assert "excluded changes that came from merging the base branch" in log
    assert all(
        "application_sdk/common/other.py" not in b for b in _review_files_blocks(script)
    )
    assert res.verify_skipped == [] and res.resolved_verified == [fid]
    (verify,) = _verify_requests(script)
    assert "+    client.dispose()" in verify
    assert "application_sdk/common/other.py" not in verify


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
        rules=load_rules(repo / ".github" / "lens"),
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


# ---- the approach check gets an honest blast radius ------------------------------------------------------------


def test_shared_method_names_do_not_inflate_the_call_site_count():
    r = lens_context.Reach(
        via=["info", "error"], total=900, approximate=True, likely=40
    )
    text = r.count()
    assert text.startswith("40 likely")
    assert "860 calls only share the name(s) info/error with unrelated code" in text
    assert lens_context.Reach(total=7).count() == "7"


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
    rules = load_rules(repo / ".github" / "lens")
    first = run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        rules=rules,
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
        rules=rules,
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
