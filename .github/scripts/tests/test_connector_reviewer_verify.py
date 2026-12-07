"""connector-reviewer: verify: removed paths, compatibility against the base branch, and the output budget."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from _connector_reviewer_fixtures import *  # noqa: F403 - pytest collects the shared fixtures from here
from _connector_reviewer_support import (
    COMMENT,
    DIFF,
    MARKER,
    MARKER_V1,
    MARKER_V2,
    PRICE,
    REASONING,
    RENAME_DIFF,
    REPO,
    SAME_REPO_PR,
    SRC_V1,
    SRC_V2,
    SRC_V2_NEXT,
    TUPLE_CONTRACT,
    Script,
    _added_file_diff,
    _comment,
    _cut_off_reply,
    _factory,
    _fetch_pr_with_base,
    _first_round,
    _marker_pr,
    _responses_reply,
    _review_script,
    _round_two_elsewhere,
    _round_with,
    _ws,
    cfg_for,
    chained,
    decide,
    fake_github,
    principles_of,
    response,
    state_of,
    tool_call,
)
from connector_reviewer import findings as findings_mod
from connector_reviewer import review as review_mod
from connector_reviewer.config import load_config
from connector_reviewer.findings import Finding, PRState
from connector_reviewer.identity import IDENTITY
from connector_reviewer.review import (
    run,
    verdict_status,
)
from connector_reviewer.tools import (
    Workspace,
)
from reviewer_core.diff import (
    parse_unified_diff,
)
from reviewer_core.index import build_index
from reviewer_core.llm import (
    Client,
    Ledger,
)

# ---- verify sees the paths the PR removes ----------------------------------------


def test_removed_paths_lists_deletions_and_renames_but_not_add_backs():
    added_back = (
        "diff --git a/.github/workflows/old-name.yml b/.github/workflows/old-name.yml\n"
        "new file mode 100644\n--- /dev/null\n+++ b/.github/workflows/old-name.yml\n"
        "@@ -0,0 +1 @@\n+name: replacement\n"
    )
    gone = (
        "diff --git a/gone.py b/gone.py\ndeleted file mode 100644\n"
        "--- a/gone.py\n+++ /dev/null\n@@ -1 +0,0 @@\n-x\n"
    )
    assert review_mod.removed_paths(parse_unified_diff(RENAME_DIFF + gone)) == (
        "renamed: .github/workflows/old-name.yml -> .github/workflows/new-name.yml\n"
        "deleted: gone.py"
    )
    assert review_mod.removed_paths(parse_unified_diff(RENAME_DIFF + added_back)) == ""
    assert review_mod.removed_paths(parse_unified_diff(DIFF)) == ""


def test_verify_is_told_which_paths_no_longer_exist(repo: Path):
    """A finding saying "the old file is still present" could never be judged:
    verify sees the finding's site and this round's diff, never the repo. The
    removed paths lead the call, before the changes, so batches share a prefix."""
    ws, _ = _ws(repo)
    f = Finding(
        ".github/workflows/new-name.yml",
        1,
        "high",
        "bug",
        "Old workflow still present",
        "old-name.yml is still in the repo and still scheduled.",
        "name: new",
    )
    script = Script(
        response([tool_call("verdicts", {"items": [{"id": f.id, "status": "fixed"}]})])
    )
    client = Client(
        identity=IDENTITY,
        model="m",
        price=PRICE,
        ledger=Ledger(cap_usd=1),
        transport=script,
    )
    removed = review_mod.removed_paths(parse_unified_diff(RENAME_DIFF))

    assert review_mod._verify(client, ws, [f], "--- a.py", removed=removed).fixed == [
        f.id
    ]
    user = script.requests[0]["messages"][1]["content"]
    assert (
        "<paths_removed_by_this_pr>\n"
        "renamed: .github/workflows/old-name.yml -> .github/workflows/new-name.yml\n"
        "</paths_removed_by_this_pr>"
    ) in user
    assert user.index("<paths_removed_by_this_pr>") < user.index("<changes_this_round>")
    assert "paths_removed_by_this_pr" in script.requests[0]["messages"][0]["content"]


def test_verify_gets_no_removed_block_when_nothing_was_removed(repo: Path):
    ws, _ = _ws(repo)
    f = Finding("app/storage/fetch.py", 1, "low", "bug", "t", "b", "x")
    script = Script(response([tool_call("verdicts", {"items": []})]))
    client = Client(
        identity=IDENTITY,
        model="m",
        price=PRICE,
        ledger=Ledger(cap_usd=1),
        transport=script,
    )

    review_mod._verify(client, ws, [f], "--- a.py")

    assert (
        "<paths_removed_by_this_pr>" not in script.requests[0]["messages"][1]["content"]
    )


def test_a_round_two_verify_lists_a_rename_from_the_whole_pr(repo: Path):
    """End to end through `run`: the PR's diff renames a workflow, and the
    verify call for the open finding is told the old path is gone."""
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
    gh.diffs[("h1", "h2")] += RENAME_DIFF
    gh.diffs[("b0", "h2")] += RENAME_DIFF
    gh.files[(".github/workflows/new-name.yml", "h2")] = "name: new\non: push\n"
    script = Script(response([tool_call("verdicts", {"items": []})]))

    run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        principles=principles,
        client_factory=_factory(script),
    )

    verify = next(r for r in script.requests if "<changes_this_round>" in json.dumps(r))
    sent = json.dumps(verify)
    assert f'finding id=\\"{fid}\\"' in sent
    assert (
        "renamed: .github/workflows/old-name.yml -> .github/workflows/new-name.yml"
        in sent
    )


def test_a_rename_from_an_earlier_round_is_still_listed(repo: Path):
    """The list is the whole PR's, not the round's: round 2 touches another
    file, but the rename made in round 1 is still in effect at the head."""
    gh = fake_github()
    gh.diffs[("b0", "h1")] = DIFF + RENAME_DIFF
    gh.files[(".github/workflows/new-name.yml", "h1")] = "name: new\non: push\n"
    principles = principles_of(repo)
    first = run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        principles=principles,
        client_factory=_factory(_review_script()),
    )
    assert state_of(first).findings, "round 1 must leave a finding open to re-check"
    _round_two_elsewhere(gh)
    gh.files[(".github/workflows/new-name.yml", "h2")] = "name: new\non: push\n"
    script = Script(response([tool_call("verdicts", {"items": []})]))

    run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        principles=principles,
        client_factory=_factory(script),
    )

    verify = next(r for r in script.requests if "<changes_this_round>" in json.dumps(r))
    assert (
        "renamed: .github/workflows/old-name.yml -> .github/workflows/new-name.yml"
        in json.dumps(verify)
    )


def _review_context(script: Script) -> str:
    """The line review's user context (it opens with <background>)."""
    return next(
        m["content"]
        for r in script.requests
        for m in r["messages"]
        if isinstance(m.get("content"), str) and m["content"].startswith("<background>")
    )


# ---- compatibility is judged against the base branch (FND-3344) ------------------------


def _verify_user(ws: Workspace, f: Finding, verdicts: list[dict] | None = None):
    script = Script(response([tool_call("verdicts", {"items": verdicts or []})]))
    client = Client(
        identity=IDENTITY,
        model="m",
        price=PRICE,
        ledger=Ledger(cap_usd=1),
        transport=script,
    )
    got = review_mod._verify(client, ws, [f], "--- a.py")
    return script.requests[0]["messages"][1]["content"], got


def test_verify_sees_the_enclosing_symbol_as_it_is_on_the_base_branch(repo: Path):
    """The checkout is the base branch: `fetch` there has no decode. Verify sees
    that next to the PR-head site, so it can tell a break against what shipped
    from one against an earlier commit of this PR."""
    ws, _ = _ws(repo)
    f = Finding(
        "app/storage/fetch.py",
        4,
        "high",
        "compatibility",
        "Replay of a run started on an earlier commit fails",
        "A history recorded before decode() was added replays differently.",
        "return data.decode()",
    )

    user, _ = _verify_user(ws, f)

    block = user.split("<at_base_branch>\n", 1)[1].split("\n</at_base_branch>", 1)[0]
    assert block.splitlines()[0] == "app/storage/fetch.py: fetch"
    assert "def fetch(client, key):" in block
    assert "return client.get(key)" in block
    assert "decode" not in block  # the base copy, not the head's


def test_a_symbol_the_pr_adds_is_absent_on_base(repo: Path):
    files = parse_unified_diff(DIFF)
    head = {
        "app/storage/fetch.py": SRC_V2
        + "\n\ndef fetch_many(client, keys):\n    return list(map(fetch, keys))\n",
        "app/storage/new.py": "def brand_new():\n    return 1\n",
    }
    ws = Workspace(
        root=repo,
        head_text=head,
        diffs={f.path: f for f in files},
        index=build_index(repo, overrides=head),
    )
    in_new_symbol = Finding(
        "app/storage/fetch.py",
        12,
        "high",
        "bug",
        "t",
        "b",
        "return list(map(fetch, keys))",
    )
    in_new_file = Finding("app/storage/new.py", 2, "high", "bug", "t", "b", "return 1")

    user, _ = _verify_user(ws, in_new_symbol)
    assert (
        "<at_base_branch>\nabsent on base: fetch_many in "
        "app/storage/fetch.py\n</at_base_branch>"
    ) in user
    user, _ = _verify_user(ws, in_new_file)
    assert "<at_base_branch>\nabsent on base: app/storage/new.py" in user


def _base_and_head_ws(tmp_path: Path, rel: str, base: str, head: str) -> Workspace:
    (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
    (tmp_path / rel).write_text(base)
    overlay = {rel: head}
    return Workspace(
        root=tmp_path,
        head_text=overlay,
        diffs={},
        index=build_index(tmp_path, overrides=overlay),
    )


def test_a_module_level_finding_gets_the_base_lines_around_its_quote(tmp_path: Path):
    rel = "app/keys.py"
    ws = _base_and_head_ws(
        tmp_path,
        rel,
        "A = 1\nKEY = 'v1'\n\n\ndef f():\n    return KEY\n",
        "A = 1\nKEY = 'v2'\n\n\ndef f():\n    return KEY\n",
    )
    f = Finding(rel, 1, "medium", "compatibility", "t", "b", "A = 1")

    user, _ = _verify_user(ws, f)

    block = user.split("<at_base_branch>\n", 1)[1].split("\n</at_base_branch>", 1)[0]
    assert block.splitlines()[0] == f"{rel}: module level"
    assert "KEY = 'v1'" in block and "'v2'" not in block

    pr_only = Finding(rel, 2, "medium", "compatibility", "t", "b", "KEY = 'v2'")
    user, _ = _verify_user(ws, pr_only)
    assert f"absent on base: the quoted code is not in {rel}" in user


def test_a_pr_only_quote_in_a_long_base_symbol_gets_the_matching_window(
    tmp_path: Path,
):
    """The quote exists only at the head, so it cannot be found in the base
    copy; the window is taken at the same offset into the symbol, not its top."""
    rel = "app/long.py"
    body = "".join(f"    x_{i} = {i}\n" for i in range(200))
    base = f"def long():\n{body}    return 0\n"
    head = base.replace("    x_150 = 150\n", "    x_150 = 'new'\n")
    ws = _base_and_head_ws(tmp_path, rel, base, head)
    f = Finding(rel, 152, "medium", "compatibility", "t", "b", "x_150 = 'new'")

    user, _ = _verify_user(ws, f)

    block = user.split("<at_base_branch>\n", 1)[1].split("\n</at_base_branch>", 1)[0]
    assert "x_150 = 150" in block
    assert "def long():" not in block


def test_the_prompts_state_the_base_branch_rule():
    for prompt in (review_mod.prompts.REVIEW_SYSTEM, review_mod.prompts.VERIFY_SYSTEM):
        flat = " ".join(prompt.split())
        assert "Commits in an open PR are unreleased" in flat
        assert (
            "against the base branch, never against this PR's own earlier commits"
            in flat
        )
        assert "only an intermediate commit of this PR could have produced" in flat
    assert "<at_base_branch>" in review_mod.prompts.VERIFY_SYSTEM


def test_a_moot_verdict_closes_the_finding_and_is_not_a_spiral(repo: Path):
    ws, _ = _ws(repo)
    f = Finding(
        "app/storage/fetch.py",
        4,
        "high",
        "compatibility",
        "t",
        "b",
        "return data.decode()",
    )

    _, got = _verify_user(ws, f, [{"id": f.id, "status": "moot"}])

    assert got.fixed == [f.id] and got.moot == [f.id]
    assert f.status == "fixed"
    earlier = [
        Finding("d.py", r, "high", "bug", f"t{r}", "b", f"e{r}", round=r)
        for r in (1, 2)
    ]
    new = [Finding("d.py", 9, "high", "bug", "t3", "b", "e3", round=3)]
    st = PRState(round=3, findings=earlier + new)
    assert review_mod.spiral_paths(st, new, 3) == [("d.py", [1, 2, 3])]
    for e in earlier:
        e.status, e.fixed_by = "fixed", "pr-history"
    assert review_mod.spiral_paths(st, new, 3) == []


# ---- verify that runs out of output budget ------------------------------------------------------------------------


def test_a_verify_cut_off_is_not_read_as_nothing_fixed(repo: Path):
    """A verify reply with no verdict was taken as "none fixed", so findings the
    PR had fixed were reported open round after round, with nothing said."""
    ws, _ = _ws(repo)
    f = Finding("app/storage/fetch.py", 1, "low", "bug", "t", "b", "x")
    concern = ("A1", {"title": "skipped not refused", "why": "w"})
    script = Script(_cut_off_reply())
    client = Client(
        identity=IDENTITY,
        model="m",
        price=PRICE,
        ledger=Ledger(cap_usd=1),
        transport=script,
    )

    got = review_mod._verify(client, ws, [f], "--- a.py", [concern])

    assert got.fixed == [] and got.cut_off == [f.id, "A1"]
    assert f.status != "fixed"


def test_a_verdict_reply_at_the_cap_is_still_read(repo: Path):
    """Using every token is only a cut-off when no verdict came back."""
    ws, _ = _ws(repo)
    f = Finding("app/storage/fetch.py", 1, "low", "bug", "t", "b", "x")
    reply = response(
        [tool_call("verdicts", {"items": [{"id": f.id, "status": "fixed"}]})], out=8000
    )
    client = Client(
        identity=IDENTITY,
        model="m",
        price=PRICE,
        ledger=Ledger(cap_usd=1),
        transport=Script(reply),
    )

    got = review_mod._verify(client, ws, [f], "--- a.py")

    assert got.fixed == [f.id] and got.cut_off == []


def test_verify_keeps_its_budget_unless_opted_in(repo: Path):
    ws, _ = _ws(repo)
    f = Finding("app/storage/fetch.py", 1, "low", "bug", "t", "b", "x")
    script = Script(
        response([tool_call("verdicts", {"items": []})]),
        response([tool_call("verdicts", {"items": []})]),
    )
    client = Client(
        identity=IDENTITY,
        model="m",
        price=PRICE,
        ledger=Ledger(cap_usd=1),
        transport=script,
    )

    review_mod._verify(client, ws, [f], "--- a.py")
    review_mod._verify(client, ws, [f], "--- a.py", max_tokens=24000)

    assert [r["max_tokens"] for r in script.requests] == [8000, 24000]


def test_shipped_config_keeps_the_verify_default_and_names_the_opt_in():
    cfg = load_config(Path(__file__).resolve().parents[2] / "connector-reviewer")
    assert cfg.limits.verify_max_tokens == 8000
    assert cfg.limits.verify_max_tokens_opt_in > cfg.limits.verify_max_tokens


@pytest.mark.parametrize(
    ("body", "force", "verify_budget"),
    [
        ("/review", False, False),
        ("/review verify-budget", False, True),
        ("/review force verify-budget", True, True),
        ("/review force\nplease", True, False),
    ],
)
def test_verify_budget_is_parsed_from_the_comment(body, force, verify_budget):
    d = decide("issue_comment", _comment(body), REPO)
    assert d.run and (d.force, d.verify_budget) == (force, verify_budget)


def test_a_cut_off_round_says_so_and_names_the_opt_in(repo: Path):
    """End to end through `run`: round 2's verify is cut off. The finding stays
    open, and both the verdict and the summary say it was not re-judged and
    how to re-check it with the raised budget."""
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

    res = run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        principles=principles,
        client_factory=_factory(Script(_cut_off_reply())),
    )

    assert fid in res.verify_cut_off and fid not in res.resolved_verified
    assert res.verify_skipped == []  # verify ran; it was cut off, not skipped
    assert any(f.id == fid for f in state_of(res).open_findings())
    brief = review_mod.verdict_brief(res, "https://example.test/summary")
    summary = review_mod.render_summary(res)
    for body in (brief, summary):
        assert "Verify ran out of output budget" in body and fid in body
        assert "`/review force verify-budget`" in body
        # Without force, a merge-only push re-checks nothing: never offer that form.
        assert "`/review verify-budget`" not in body
    from connector_reviewer import report as report_mod  # noqa: PLC0415

    # Both JSON outputs carry the same cut-off, guidance included, not just the ids.
    rep = report_mod.build(res)
    for cut in (
        json.loads(review_mod.to_json(res))["verify_cut_off"],
        rep["verify_cut_off"],
    ):
        assert cut["items"] == res.verify_cut_off
        assert (cut["max_tokens"], cut["opted_in"]) == (8000, False)
        assert cut["opt_in_tokens"] == 24000
        assert "`/review force verify-budget`" in cut["message"]
    assert "Verify ran out of output budget" in report_mod.markdown(rep, 1)


def test_a_cut_off_with_the_opt_in_does_not_offer_it_again():
    res = review_mod.RunResult(
        "reviewed",
        verify_cut_off=["F-000001"],
        verify_max_tokens=24000,
        verify_opt_in_tokens=24000,
        verify_opted_in=True,
    )
    line = review_mod.verify_cut_off_line(res)
    assert "24,000" in line and "already the opt-in budget" in line
    assert "/review force verify-budget" not in line


def test_a_responses_api_cut_off_is_read_from_its_incomplete_status(repo: Path):
    """The shipped config uses Responses, which reports the cap as status
    `incomplete`. Fewer tokens than the cap, so only the status can flag it."""
    ws, _ = _ws(repo)
    f = Finding("app/storage/fetch.py", 1, "low", "bug", "t", "b", "x")
    status, headers, text = _responses_reply([REASONING], output=500, reasoning=500)
    body = json.loads(text)
    body["status"] = "incomplete"
    client = Client(
        identity=IDENTITY,
        model="gpt-6-luna",
        price=PRICE,
        ledger=Ledger(cap_usd=1),
        transport=Script((status, headers, json.dumps(body))),
        api="responses",
    )

    got = review_mod._verify(client, ws, [f], "--- a.py")

    assert got.fixed == [] and got.cut_off == [f.id]
    assert f.status != "fixed"


@pytest.mark.parametrize(
    ("argv", "verify_budget"),
    [([], False), (["--verify-budget"], True)],
)
def test_cli_forwards_verify_budget_to_the_review(
    monkeypatch: pytest.MonkeyPatch, argv, verify_budget
):
    import connector_reviewer.__main__ as cli  # noqa: PLC0415 - module under test, patched below

    seen: dict[str, Any] = {}

    def fake_run(**kwargs):
        seen.update(kwargs)
        return review_mod.RunResult("skipped", "test")

    class QuietGitHub:  # --dry-run posts nothing; only cleanup is looked up
        def __init__(self, repo: Path):
            pass

        def pr(self, number):
            return SAME_REPO_PR

        def delete_comment(self, comment_id):  # pragma: no cover - id is 0
            raise AssertionError("a dry run posts no progress note to delete")

    monkeypatch.setattr(cli, "GitHub", QuietGitHub)
    monkeypatch.setattr(cli, "run", fake_run)
    monkeypatch.delenv("GITHUB_RUN_ID", raising=False)
    monkeypatch.delenv("CONNECTOR_REVIEWER_REPORT_PATH", raising=False)
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    root = str(Path(__file__).resolve().parents[3])

    code = cli.main(
        ["review", "--repo", "o/r", "--pr", "7", "--root", root, "--dry-run", *argv]
    )

    assert code == 0 and seen["verify_budget"] is verify_budget


def _round_two_merge_only(gh: Any):
    """A second head that only merges the base branch: no PR file changes."""
    gh.head = "h2"
    gh.diffs[("h1", "h2")] = ""
    gh.diffs[("b0", "h2")] = gh.diffs[("b0", "h1")]
    gh.files[("app/storage/fetch.py", "h2")] = gh.files[("app/storage/fetch.py", "h1")]


def test_a_round_that_changes_no_pr_file_says_nothing_was_rechecked(repo: Path):
    """A merge-only push left 0 PR files in range, so verify was skipped and the
    open findings were shown again with nothing saying they were not re-checked."""
    from connector_reviewer import report as report_mod  # noqa: PLC0415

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
    _round_two_merge_only(gh)
    script = Script()

    res = run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        principles=principles,
        client_factory=_factory(script),
        verify_budget=True,
    )

    assert res.verify_skipped and fid in res.verify_skipped
    assert res.verify_cut_off == [] and fid not in res.resolved_verified
    assert not any("<changes_this_round>" in json.dumps(r) for r in script.requests)
    brief = review_mod.verdict_brief(res, "https://example.test/summary")
    summary = review_mod.render_summary(res)
    for body in (brief, summary):
        assert "Nothing was re-checked this round" in body and fid in body
        assert "`/review force`" in body
    rep = report_mod.build(res)
    for skipped in (
        json.loads(review_mod.to_json(res))["verify_skipped"],
        rep["verify_skipped"],
    ):
        assert skipped["items"] == res.verify_skipped
        assert "Nothing was re-checked" in skipped["message"]
    assert "Nothing was re-checked this round" in report_mod.markdown(rep, 1)


def test_a_round_that_rechecks_says_nothing_about_skipping(repo: Path):
    """Control: a round that touches a PR file runs verify and adds no notice."""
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
    _round_two_elsewhere(gh)

    res = run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        principles=principles,
        client_factory=_factory(
            Script(response([tool_call("verdicts", {"items": []})]))
        ),
    )

    assert res.verify_skipped == [] and res.verify_cut_off == []
    assert review_mod.verify_notice_line(res) == ""
    assert "Nothing was re-checked" not in review_mod.render_summary(res)


def test_force_rechecks_open_findings_after_a_merge_only_push(repo: Path):
    """The cut-off hint names `/review force verify-budget`. Followed on a new head that
    only merges the base branch, force must still re-check: it reviews the (empty) new
    commits incrementally, and verify used to be skipped, so the hint did nothing."""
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
    _round_two_merge_only(gh)
    script = Script(response([tool_call("verdicts", {"items": []})]))

    res = run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        principles=principles,
        client_factory=_factory(script),
        force=True,
        verify_budget=True,
    )

    assert res.mode == "incremental"  # a new head: force did not make it a full review
    assert res.verify_skipped == [] and res.verify_opted_in
    assert len(script.requests) == 1 and fid in json.dumps(script.requests[0])
    # Nothing in the round's own range, so verify is shown the whole PR's change.
    assert "<changes_this_round>" in json.dumps(script.requests[0])
    assert review_mod.verify_notice_line(res) == ""


# ---- compatibility claims on code this PR itself added (FND-4163) ------------------------


def test_a_compat_claim_on_a_module_this_pr_added_does_not_block(repo: Path):
    """The F-23084f shape: the incremental round sees only commit B, so the
    tuple version looks pre-existing. It is not on the merge base, so a claim
    that changing it breaks callers cannot block merge."""
    gh = _marker_pr(repo)
    res = _round_with(gh, repo, TUPLE_CONTRACT)
    assert res.mode == "incremental"
    assert state_of(res).open_findings(findings_mod.BLOCKING) == []
    assert (
        verdict_status(res)[0] != "failure" or "blocking" not in verdict_status(res)[1]
    )
    # Capped in code below high, so the later-round floor does not even admit it.
    assert not any(f.title.startswith("Keep the tuple") for f in res.new_findings)


def test_the_review_and_verify_are_told_what_the_pr_added(repo: Path):
    """Round 1 leaves a (non-compatibility) finding open on the added module;
    round 2's real verify request carries the block, as the review context does."""
    gh = fake_github(
        diffs={("b0", "h1"): _added_file_diff(MARKER, MARKER_V1)},
        files={(MARKER, "h1"): MARKER_V1},
    )
    first = _first_round(
        gh,
        repo,
        chained(
            {
                **TUPLE_CONTRACT,
                "existing_code": "    lo, hi = _bracket(path)",
                "compatibility": False,
                "title": "_bracket is unbounded",
            }
        ),
    )
    assert state_of(first).open_findings(), "round 1 must leave a finding to verify"
    gh.head = "h2"
    gh.diffs[("h1", "h2")] = (
        f"diff --git a/{MARKER} b/{MARKER}\n--- a/{MARKER}\n+++ b/{MARKER}\n"
        "@@ -1,3 +1,3 @@\n def hash_fingerprinted(path):\n     lo, hi = _bracket(path)\n"
        "-    return (lo, hi)\n+    return Bracketed(lo, hi)\n"
    )
    gh.diffs[("b0", "h2")] = _added_file_diff(MARKER, MARKER_V2)
    gh.files[(MARKER, "h2")] = MARKER_V2
    script = Script(response([tool_call("verdicts", {"items": []})]))
    run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        principles=principles_of(repo),
        client_factory=_factory(script),
    )
    block = f"<paths_added_by_this_pr>\n{MARKER}\n</paths_added_by_this_pr>"
    verify = next(r for r in script.requests if "<changes_this_round>" in json.dumps(r))
    assert block in verify["messages"][1]["content"]
    assert block in _review_context(script)


def test_a_compat_claim_on_a_symbol_that_exists_on_the_merge_base_still_blocks(
    repo: Path,
):
    """No over-correction: `fetch` shipped before this PR, so its callers can break."""
    gh = _fetch_pr_with_base()
    res = _first_round(gh, repo, {**COMMENT, "compatibility": True})
    [f] = state_of(res).findings
    assert (f.severity, f.compatibility) == ("high", True)
    assert verdict_status(res) == ("failure", f"1 blocking: {f.id}")


def test_a_compat_claim_on_a_symbol_added_to_an_existing_file_is_capped(repo: Path):
    """A new function in a file that existed: the file is not added, the symbol is."""
    diff = DIFF + (
        "@@ -7,0 +8,4 @@\n+\n+\n+def fetch_many(client, keys):\n"
        "+    return {k: fetch(client, k) for k in keys}\n"
    )
    gh = _fetch_pr_with_base(diff, SRC_V2_NEXT)
    claim = {
        **COMMENT,
        "existing_code": "    return {k: fetch(client, k) for k in keys}",
        "compatibility": True,
        "title": "fetch_many's dict result breaks callers expecting a list",
    }
    res = _first_round(gh, repo, claim)
    [f] = state_of(res).findings
    assert f.severity == "medium"
    assert state_of(res).open_findings(findings_mod.BLOCKING) == []


def test_a_non_compat_defect_in_added_code_still_blocks(repo: Path):
    """The cap is for compatibility claims only: a crash in new code is a crash."""
    gh = _marker_pr(repo)
    crash = {
        **TUPLE_CONTRACT,
        "compatibility": False,
        "title": "Bracketed is undefined",
    }
    res = _round_with(gh, repo, crash)
    assert [f.severity for f in state_of(res).open_findings(findings_mod.BLOCKING)] == [
        "high"
    ]


def test_pr_additions_reads_the_merge_base_and_fails_closed():
    pr_additions = review_mod.baseline.pr_additions
    files = parse_unified_diff(
        _added_file_diff(MARKER, MARKER_V1)
        + DIFF
        + "diff --git a/app/x.py b/app/x.py\n"
        "--- a/app/x.py\n+++ b/app/x.py\n@@ -1 +1 @@\n-a = 1\n+a = 2\n"
    )
    head = {
        MARKER: MARKER_V1,
        "app/storage/fetch.py": SRC_V2_NEXT,
        "app/x.py": "class A:\n    def m(self):\n        pass\n",
    }
    base = {"app/storage/fetch.py": SRC_V1}
    got = pr_additions(files, head.get, base.get)
    assert got.paths == [MARKER]
    # fetch.py: only the new function; x.py: its merge-base copy is unreadable, so nothing.
    assert got.symbols == {"app/storage/fetch.py": ["fetch_many"]}
    assert "absent on merge base" in got.added(MARKER, None)
    idx = build_index(Path("/nonexistent"), overrides=head)
    new_fn = idx.enclosing("app/storage/fetch.py", 11)
    old_fn = idx.enclosing("app/storage/fetch.py", 3)
    assert got.added("app/storage/fetch.py", new_fn).startswith(
        "absent on merge base: fetch_many"
    )
    assert got.added("app/storage/fetch.py", old_fn) == ""
