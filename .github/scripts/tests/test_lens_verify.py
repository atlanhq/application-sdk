"""lens: verify: removed paths, removals against the last release, compatibility against the base branch, and the output budget."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest
from _lens_fixtures import *  # noqa: F403 - pytest collects the shared fixtures from here
from _lens_support import (
    COMMENT,
    DIFF,
    MARKER,
    MARKER_V1,
    MARKER_V2,
    PRICE,
    REASONING,
    RENAME_DIFF,
    REPO,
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
    decide,
    fake_github,
    response,
    state_of,
    tool_call,
)
from lens import findings as findings_mod
from lens import review as review_mod
from lens.config import load_config
from lens.findings import Finding, PRState
from lens.identity import IDENTITY
from lens.review import (
    run,
    verdict_status,
)
from lens.rules import load_rules
from lens.tools import (
    Workspace,
)
from reviewer_core.diff import (
    FileDiff,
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
    f = Finding("application_sdk/storage/fetch.py", 1, "low", "bug", "t", "b", "x")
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
    rules = load_rules(repo / ".github" / "lens")
    first = run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        rules=rules,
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
        rules=rules,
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
    rules = load_rules(repo / ".github" / "lens")
    first = run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        rules=rules,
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
        rules=rules,
        client_factory=_factory(script),
    )

    verify = next(r for r in script.requests if "<changes_this_round>" in json.dumps(r))
    assert (
        "renamed: .github/workflows/old-name.yml -> .github/workflows/new-name.yml"
        in json.dumps(verify)
    )


# ---- removals judged against the last release (FND-3340) -----------------------------


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True)


RELEASED_THING = "def shipped(): ...\n\ndef call(a, b=1): ...\n"


@pytest.fixture
def released_checkout(tmp_path: Path) -> Path:
    """lens's checkout, as the workflow makes it: the base branch at depth 1 with
    no tags. `origin` has released v1.0.0 (with `shipped`), a later rc, and moved
    on; the checkout must fetch the stable tag itself to have a baseline."""
    origin = tmp_path / "origin"
    (origin / "application_sdk").mkdir(parents=True)
    _git(tmp_path, "init", "-q", "-b", "main", "origin")
    _git(origin, "config", "user.email", "t@example.com")
    _git(origin, "config", "user.name", "t")
    (origin / "application_sdk" / "__init__.py").write_text("")
    (origin / "application_sdk" / "thing.py").write_text(RELEASED_THING)
    _git(origin, "add", "-A")
    _git(origin, "commit", "-qm", "release")
    _git(origin, "tag", "v1.0.0")
    (origin / "application_sdk" / "later.py").write_text("def unreleased(): ...\n")
    _git(origin, "add", "-A")
    _git(origin, "commit", "-qm", "next")
    _git(origin, "tag", "v1.1.0-rc1")
    _git(tmp_path, "clone", "-q", "--depth=1", "--no-tags", origin.as_uri(), "root")
    root = tmp_path / "root"
    assert not subprocess.run(
        ["git", "tag"], cwd=root, capture_output=True, text=True
    ).stdout, "the checkout must start tagless, as in the workflow"
    return root


def _released(root: Path, files: list[FileDiff], head: dict[str, str]) -> str:
    return review_mod.surface.released_surface_removals(root, files, head, head.get)


def _removal_finding() -> Finding:
    return Finding(
        "application_sdk/testing/warming.py",
        1,
        "critical",
        "compatibility",
        "Public name WarmingSource removed without deprecation",
        "WarmingSource was public and is gone with no deprecated alias.",
        "class SourceState: ...",
    )


def _verify_input(repo: Path, f: Finding, released: str) -> str:
    ws, _ = _ws(repo)
    script = Script(response([tool_call("verdicts", {"items": []})]))
    client = Client(
        identity=IDENTITY,
        model="m",
        price=PRICE,
        ledger=Ledger(cap_usd=1),
        transport=script,
    )
    review_mod._verify(client, ws, [f], "--- a.py", released=released)
    return script.requests[0]["messages"][1]["content"]


def test_a_name_added_and_reshaped_within_the_pr_is_not_a_released_removal(
    released_checkout: Path, repo: Path
):
    """The incident shape: a module new in this PR whose names were reshaped
    between commits. Nothing in it shipped, so the block lists nothing, and the
    verify call is told so and can close the removal finding."""
    files = [FileDiff(path="application_sdk/testing/warming.py", status="added")]
    head = {"application_sdk/testing/warming.py": "class SourceState: ...\n"}

    released = _released(released_checkout, files, head)

    assert released == (
        "baseline v1.0.0: none (no public name that shipped in v1.0.0 and is still "
        "on the base branch is removed or narrowed by this PR)"
    )
    user = _verify_input(repo, _removal_finding(), released)
    assert f"<released_surface_removals>\n{released}\n</released_surface_removals>" in (
        user
    )
    assert user.index("<released_surface_removals>") < user.index(
        "<changes_this_round>"
    )
    assert "released_surface_removals" in review_mod.prompts.VERIFY_SYSTEM


def test_a_released_name_removed_without_deprecation_is_listed(
    released_checkout: Path, repo: Path
):
    files = [FileDiff(path="application_sdk/thing.py", status="modified")]
    head = {
        "application_sdk/thing.py": "def renamed(): ...\n\ndef call(a, *, b=1): ...\n"
    }

    released = _released(released_checkout, files, head)

    lines = released.splitlines()
    assert lines[0] == "baseline v1.0.0"
    assert "removed: application_sdk.thing:shipped" in lines
    assert any(
        line.startswith("narrowed: application_sdk.thing:call — parameter(s) hardened")
        for line in lines
    )
    assert "renamed" not in released  # added, not removed
    user = _verify_input(repo, _removal_finding(), released)
    assert "removed: application_sdk.thing:shipped" in user


def test_a_released_name_kept_as_a_deprecated_alias_is_not_listed(
    released_checkout: Path,
):
    files = [FileDiff(path="application_sdk/thing.py", status="modified")]
    head = {
        "application_sdk/thing.py": RELEASED_THING.replace(
            "def shipped", "@deprecated('use renamed; removed in v2.0.0')\ndef shipped"
        )
    }
    assert "none" in _released(released_checkout, files, head)


def test_deleting_or_renaming_away_a_released_module_lists_its_names(
    released_checkout: Path,
):
    deleted = [FileDiff(path="application_sdk/thing.py", status="deleted")]
    assert "removed: application_sdk.thing:shipped" in _released(
        released_checkout, deleted, {"application_sdk/thing.py": ""}
    )
    moved = [
        FileDiff(
            path="application_sdk/things.py",
            old_path="application_sdk/thing.py",
            status="renamed",
        )
    ]
    released = _released(
        released_checkout, moved, {"application_sdk/things.py": RELEASED_THING}
    )
    assert "removed: application_sdk.thing:shipped" in released


def test_base_branch_drift_in_a_module_the_pr_does_not_touch_is_not_listed(
    released_checkout: Path,
):
    """The checkout is the base branch, not the release: a name the base branch
    removed since the release is not this PR's removal."""
    (released_checkout / "application_sdk" / "thing.py").write_text("")
    files = [FileDiff(path="application_sdk/testing/warming.py", status="added")]
    released = _released(
        released_checkout, files, {"application_sdk/testing/warming.py": "X = 1\n"}
    )
    assert "application_sdk.thing:shipped" not in released


def _base_branch_removes_shipped(root: Path) -> None:
    """A commit on the base branch after the tag: `shipped` is gone there."""
    (root / "application_sdk" / "thing.py").write_text("def call(a, b=1): ...\n")
    _git(
        root,
        "-c",
        "user.email=t@example.com",
        "-c",
        "user.name=t",
        "commit",
        "-qam",
        "drop",
    )


def test_a_removal_the_base_branch_made_is_not_the_prs_in_a_module_it_edits(
    released_checkout: Path,
):
    """Release has thing.shipped; the base branch removed it after the tag; the
    PR edits thing.py for an unrelated reason. The name is gone at the head, but
    not by this PR, so nothing is listed."""
    _base_branch_removes_shipped(released_checkout)
    files = [FileDiff(path="application_sdk/thing.py", status="modified")]
    head = {"application_sdk/thing.py": "def call(a, b=1): ...\n\nX = 1\n"}

    released = _released(released_checkout, files, head)

    assert released.startswith("baseline v1.0.0: none"), released


def test_a_released_name_still_on_the_base_branch_removed_by_the_pr_is_listed(
    released_checkout: Path,
):
    """The converse: the base branch still has `shipped`; the PR removes it."""
    files = [FileDiff(path="application_sdk/thing.py", status="modified")]
    head = {"application_sdk/thing.py": "def call(a, b=1): ...\n\nX = 1\n"}

    released = _released(released_checkout, files, head)

    assert released.splitlines() == [
        "baseline v1.0.0",
        "removed: application_sdk.thing:shipped",
    ]


def test_a_pr_that_changes_no_package_module_gets_no_block(tmp_path: Path):
    files = parse_unified_diff(RENAME_DIFF)
    assert (
        review_mod.surface.released_surface_removals(
            tmp_path, files, {}, lambda p: None
        )
        == ""
    )


@pytest.mark.parametrize(
    ("head", "reason"),
    [
        ({"application_sdk/thing.py": "def broken(:\n"}, "cannot parse"),
        ({}, "could not read application_sdk/thing.py"),  # head text unreadable
    ],
)
def test_a_snapshot_failure_falls_back_without_raising(
    released_checkout: Path, head: dict[str, str], reason: str
):
    files = [FileDiff(path="application_sdk/thing.py", status="modified")]
    released = _released(released_checkout, files, head)
    assert released.startswith(f"{review_mod.surface.UNAVAILABLE}: ")
    assert reason in released


def test_no_release_tag_falls_back_without_raising(repo: Path):
    """`repo` is not a git checkout: no tag, no origin to list one from."""
    files = parse_unified_diff(DIFF)
    released = review_mod.surface.released_surface_removals(
        repo, files, {"application_sdk/storage/fetch.py": SRC_V2}, lambda p: None
    )
    assert released.startswith(f"{review_mod.surface.UNAVAILABLE}: ")


def _review_context(script: Script) -> str:
    """The line review's user context (it opens with <background>)."""
    return next(
        m["content"]
        for r in script.requests
        for m in r["messages"]
        if isinstance(m.get("content"), str) and m["content"].startswith("<background>")
    )


def test_run_gives_the_block_to_every_bundle_and_to_verify(
    repo: Path, monkeypatch: pytest.MonkeyPatch
):
    """Through `run`: computed once per round, then threaded into the line
    review's context and the verify call, as `<paths_removed_by_this_pr>` is."""
    calls: list[str] = []

    def fake(root, files, head_text, fetch):
        calls.append(fetch("application_sdk/storage/fetch.py") or "")
        return "baseline v9.9.9\nremoved: application_sdk.storage.fetch:gone"

    monkeypatch.setattr(review_mod.surface, "released_surface_removals", fake)
    gh = fake_github()
    rules = load_rules(repo / ".github" / "lens")
    first_script = _review_script()
    first = run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        rules=rules,
        client_factory=_factory(first_script),
    )
    block = (
        "<released_surface_removals>\nbaseline v9.9.9\n"
        "removed: application_sdk.storage.fetch:gone\n</released_surface_removals>"
    )
    assert block in _review_context(first_script)
    assert calls == [SRC_V2], "head text is read at the PR head, once per round"

    assert state_of(first).findings, "round 1 must leave a finding open to re-check"
    _round_two_elsewhere(gh)
    script = Script(response([tool_call("verdicts", {"items": []})]))
    run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        rules=rules,
        client_factory=_factory(script),
    )
    verify = next(r for r in script.requests if "<changes_this_round>" in json.dumps(r))
    assert block in verify["messages"][1]["content"]
    assert len(calls) == 2


def test_run_survives_a_checkout_with_no_release(repo: Path):
    """The real computation over a non-git root: the review still runs, and the
    reviewer is told the baseline is unavailable rather than nothing."""
    gh = fake_github()
    script = _review_script()
    res = run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        rules=load_rules(repo / ".github" / "lens"),
        client_factory=_factory(script),
    )
    assert res.action == "reviewed"
    assert f"<released_surface_removals>\n{review_mod.surface.UNAVAILABLE}: " in (
        _review_context(script)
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
        "application_sdk/storage/fetch.py",
        4,
        "high",
        "compatibility",
        "Replay of a run started on an earlier commit fails",
        "A history recorded before decode() was added replays differently.",
        "return data.decode()",
    )

    user, _ = _verify_user(ws, f)

    block = user.split("<at_base_branch>\n", 1)[1].split("\n</at_base_branch>", 1)[0]
    assert block.splitlines()[0] == "application_sdk/storage/fetch.py: fetch"
    assert "def fetch(client, key):" in block
    assert "return client.get(key)" in block
    assert "decode" not in block  # the base copy, not the head's


def test_a_symbol_the_pr_adds_is_absent_on_base(repo: Path):
    files = parse_unified_diff(DIFF)
    head = {
        "application_sdk/storage/fetch.py": SRC_V2
        + "\n\ndef fetch_many(client, keys):\n    return list(map(fetch, keys))\n",
        "application_sdk/storage/new.py": "def brand_new():\n    return 1\n",
    }
    ws = Workspace(
        root=repo,
        head_text=head,
        diffs={f.path: f for f in files},
        index=build_index(repo, overrides=head),
    )
    in_new_symbol = Finding(
        "application_sdk/storage/fetch.py",
        12,
        "high",
        "bug",
        "t",
        "b",
        "return list(map(fetch, keys))",
    )
    in_new_file = Finding(
        "application_sdk/storage/new.py", 2, "high", "bug", "t", "b", "return 1"
    )

    user, _ = _verify_user(ws, in_new_symbol)
    assert (
        "<at_base_branch>\nabsent on base: fetch_many in "
        "application_sdk/storage/fetch.py\n</at_base_branch>"
    ) in user
    user, _ = _verify_user(ws, in_new_file)
    assert "<at_base_branch>\nabsent on base: application_sdk/storage/new.py" in user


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
    rel = "application_sdk/keys.py"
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
    rel = "application_sdk/long.py"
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
        assert "against the base branch and the last release" in flat
        assert "only an intermediate commit of this PR could have produced" in flat
    assert "<at_base_branch>" in review_mod.prompts.VERIFY_SYSTEM
    card = (
        Path(__file__).resolve().parents[2] / "lens" / "cards" / "v3-architecture.md"
    ).read_text()
    assert "only an earlier commit of this PR could have produced" in card


def test_a_moot_verdict_closes_the_finding_and_is_not_a_spiral(repo: Path):
    ws, _ = _ws(repo)
    f = Finding(
        "application_sdk/storage/fetch.py",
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
    f = Finding("application_sdk/storage/fetch.py", 1, "low", "bug", "t", "b", "x")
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
    f = Finding("application_sdk/storage/fetch.py", 1, "low", "bug", "t", "b", "x")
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
    f = Finding("application_sdk/storage/fetch.py", 1, "low", "bug", "t", "b", "x")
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
    cfg = load_config(Path(__file__).resolve().parents[2] / "lens")
    assert cfg.limits.verify_max_tokens == 8000
    assert cfg.limits.verify_max_tokens_opt_in > cfg.limits.verify_max_tokens


@pytest.mark.parametrize(
    ("body", "force", "verify_budget"),
    [
        ("/lens", False, False),
        ("/lens verify-budget", False, True),
        ("/lens force verify-budget", True, True),
        ("/lens force\nplease", True, False),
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
    rules = load_rules(repo / ".github" / "lens")
    first = run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        rules=rules,
        client_factory=_factory(_review_script()),
    )
    fid = state_of(first).findings[0].id
    _round_two_elsewhere(gh)

    res = run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        rules=rules,
        client_factory=_factory(Script(_cut_off_reply())),
    )

    assert fid in res.verify_cut_off and fid not in res.resolved_verified
    assert res.verify_skipped == []  # verify ran; it was cut off, not skipped
    assert any(f.id == fid for f in state_of(res).open_findings())
    brief = review_mod.verdict_brief(res, "https://example.test/summary")
    summary = review_mod.render_summary(res)
    for body in (brief, summary):
        assert "Verify ran out of output budget" in body and fid in body
        assert "`/lens force verify-budget`" in body
        # Without force, a merge-only push re-checks nothing: never offer that form.
        assert "`/lens verify-budget`" not in body
    from lens import report as report_mod  # noqa: PLC0415

    # Both JSON outputs carry the same cut-off, guidance included, not just the ids.
    rep = report_mod.build(res)
    for cut in (
        json.loads(review_mod.to_json(res))["verify_cut_off"],
        rep["verify_cut_off"],
    ):
        assert cut["items"] == res.verify_cut_off
        assert (cut["max_tokens"], cut["opted_in"]) == (8000, False)
        assert cut["opt_in_tokens"] == 24000
        assert "`/lens force verify-budget`" in cut["message"]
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
    assert "/lens force verify-budget" not in line


def test_a_responses_api_cut_off_is_read_from_its_incomplete_status(repo: Path):
    """The shipped config uses Responses, which reports the cap as status
    `incomplete`. Fewer tokens than the cap, so only the status can flag it."""
    ws, _ = _ws(repo)
    f = Finding("application_sdk/storage/fetch.py", 1, "low", "bug", "t", "b", "x")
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
    import lens.__main__ as cli  # noqa: PLC0415 - module under test, patched below

    seen: dict[str, Any] = {}

    def fake_run(**kwargs):
        seen.update(kwargs)
        return review_mod.RunResult("skipped", "test")

    class QuietGitHub:  # --dry-run posts nothing; only cleanup is looked up
        def __init__(self, repo):
            pass

        def delete_comment(self, comment_id):  # pragma: no cover - id is 0
            raise AssertionError("a dry run posts no progress note to delete")

    monkeypatch.setattr(cli, "GitHub", QuietGitHub)
    monkeypatch.setattr(cli, "run", fake_run)
    monkeypatch.delenv("GITHUB_RUN_ID", raising=False)
    monkeypatch.delenv("LENS_REPORT_PATH", raising=False)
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
    gh.files[("application_sdk/storage/fetch.py", "h2")] = gh.files[
        ("application_sdk/storage/fetch.py", "h1")
    ]


def test_a_round_that_changes_no_pr_file_says_nothing_was_rechecked(repo: Path):
    """A merge-only push left 0 PR files in range, so verify was skipped and the
    open findings were shown again with nothing saying they were not re-checked."""
    from lens import report as report_mod  # noqa: PLC0415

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
    fid = state_of(first).findings[0].id
    _round_two_merge_only(gh)
    script = Script()

    res = run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        rules=rules,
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
        assert "`/lens force`" in body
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
    rules = load_rules(repo / ".github" / "lens")
    run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        rules=rules,
        client_factory=_factory(_review_script()),
    )
    _round_two_elsewhere(gh)

    res = run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        rules=rules,
        client_factory=_factory(
            Script(response([tool_call("verdicts", {"items": []})]))
        ),
    )

    assert res.verify_skipped == [] and res.verify_cut_off == []
    assert review_mod.verify_notice_line(res) == ""
    assert "Nothing was re-checked" not in review_mod.render_summary(res)


def test_force_rechecks_open_findings_after_a_merge_only_push(repo: Path):
    """The cut-off hint names `/lens force verify-budget`. Followed on a new head that
    only merges the base branch, force must still re-check: it reviews the (empty) new
    commits incrementally, and verify used to be skipped, so the hint did nothing."""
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
    fid = state_of(first).findings[0].id
    _round_two_merge_only(gh)
    script = Script(response([tool_call("verdicts", {"items": []})]))

    res = run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        rules=rules,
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
        {
            **TUPLE_CONTRACT,
            "existing_code": "    lo, hi = _bracket(path)",
            "compatibility": False,
            "title": "_bracket is unbounded",
        },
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
        rules=load_rules(repo / ".github" / "lens"),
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
        + "diff --git a/application_sdk/x.py b/application_sdk/x.py\n"
        "--- a/application_sdk/x.py\n+++ b/application_sdk/x.py\n@@ -1 +1 @@\n-a = 1\n+a = 2\n"
    )
    head = {
        MARKER: MARKER_V1,
        "application_sdk/storage/fetch.py": SRC_V2_NEXT,
        "application_sdk/x.py": "class A:\n    def m(self):\n        pass\n",
    }
    base = {"application_sdk/storage/fetch.py": SRC_V1}
    got = pr_additions(files, head.get, base.get)
    assert got.paths == [MARKER]
    # fetch.py: only the new function; x.py: its merge-base copy is unreadable, so nothing.
    assert got.symbols == {"application_sdk/storage/fetch.py": ["fetch_many"]}
    assert "absent on merge base" in got.added(MARKER, None)
    idx = build_index(Path("/nonexistent"), overrides=head)
    new_fn = idx.enclosing("application_sdk/storage/fetch.py", 11)
    old_fn = idx.enclosing("application_sdk/storage/fetch.py", 3)
    assert got.added("application_sdk/storage/fetch.py", new_fn).startswith(
        "absent on merge base: fetch_many"
    )
    assert got.added("application_sdk/storage/fetch.py", old_fn) == ""


# ---- verify can look up a fix made in another file (FND-6376) ------------------------------------

_CALLER = "app/reader.py"
_HELPER = "app/anchor.py"
_CALLER_SRC = "from app.anchor import source\n\n\ndef read():\n    return source()\n"
_HELPER_SRC = 'def source():\n    return load_contract()  # was: open("atlan.yaml")\n'


def _two_file_ws(tmp_path: Path, diff: str = "") -> Workspace:
    head = {_CALLER: _CALLER_SRC, _HELPER: _HELPER_SRC}
    files = parse_unified_diff(diff)
    return Workspace(
        root=tmp_path,
        head_text=head,
        diffs={f.path: f for f in files},
        index=build_index(tmp_path, overrides=head),
    )


def _client(script: Script) -> Client:
    return Client(
        identity=IDENTITY,
        model="m",
        price=PRICE,
        ledger=Ledger(cap_usd=1),
        transport=script,
    )


def _big_diff(path: str, n: int) -> str:
    body = "".join(f"+line {i} {'x' * 60}\n" for i in range(n))
    return (
        f"diff --git a/{path} b/{path}\nnew file mode 100644\n--- /dev/null\n+++ b/{path}\n"
        f"@@ -0,0 +1,{n} @@\n{body}"
    )


def test_verify_follows_a_claim_to_a_fix_outside_the_round_diff_budget(
    tmp_path: Path,
):
    """The fix lands in `_HELPER`, which the round diff omits for budget; the
    finding sits in `_CALLER`, unchanged. Verify looks the helper up, sees the
    fix and judges the finding fixed."""
    helper_diff = (
        f"diff --git a/{_HELPER} b/{_HELPER}\n--- a/{_HELPER}\n+++ b/{_HELPER}\n"
        "@@ -1,2 +1,102 @@\n def source():\n"
        '-    return open("atlan.yaml")\n'
        '+    return load_contract()  # was: open("atlan.yaml")\n'
        + "".join(f"+# note {i} {'z' * 60}\n" for i in range(100))
    )
    # A doc ahead of the helper alphabetically spends most of the budget first.
    diff = _big_diff("aaa/docs.md", 100) + helper_diff
    ws = _two_file_ws(tmp_path, diff)
    f = Finding(_CALLER, 5, "high", "bug", "reads atlan.yaml", "b", "return source()")
    changes = review_mod.round_diff(parse_unified_diff(diff), [f])
    assert f"--- {_HELPER} (diff omitted: budget)" in changes
    script = Script(
        response([tool_call("read_file", {"file_path": _HELPER})]),
        response(
            [tool_call("verdicts", {"items": [{"id": f.id, "status": "fixed"}]}, 1)]
        ),
    )

    got = review_mod._verify(_client(script), ws, [f], changes)

    assert got.fixed == [f.id] and got.lookups == 1
    tool_reply = script.requests[1]["messages"][-1]
    assert tool_reply["role"] == "tool" and "load_contract()" in tool_reply["content"]
    assert f.status == "fixed"


def test_verify_offers_the_lookups_and_the_same_tools_every_turn(tmp_path: Path):
    ws = _two_file_ws(tmp_path)
    f = Finding(_CALLER, 5, "high", "bug", "t", "b", "return source()")
    script = Script(
        response([tool_call("find_symbol", {"name": "source"})]),
        response([tool_call("verdicts", {"items": [{"id": f.id, "status": "open"}]})]),
    )

    got = review_mod._verify(_client(script), ws, [f], "")

    names = [[t["function"]["name"] for t in r["tools"]] for r in script.requests]
    assert names[0] == names[1]
    assert set(names[0]) == {"find_symbol", "search_code", "read_file", "verdicts"}
    assert all(r.get("tool_choice") == "required" for r in script.requests)
    assert "DEFINED app/anchor.py" in script.requests[1]["messages"][-1]["content"]
    assert got.judged == [f.id] and got.fixed == []


def test_verify_lookups_are_bounded_and_the_last_turn_asks_for_verdicts(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
):
    """A model that only ever looks things up gets `max_lookups` lookups, then
    one last turn told to answer; its finding keeps its status."""
    ws = _two_file_ws(tmp_path)
    f = Finding(_CALLER, 5, "high", "bug", "t", "b", "return source()")
    ask = response(
        [
            tool_call("search_code", {"search_text": "atlan.yaml"}, 0),
            tool_call("search_code", {"search_text": "load_contract"}, 1),
        ]
    )
    script = Script(*[ask] * 10)

    got = review_mod._verify_batch(_client(script), ws, [f], "", max_lookups=3)

    # Turn 1 makes 2 lookups, turn 2 one more and one refused, turn 3 must answer.
    assert len(script.requests) == 3 and got.lookups == 3
    assert script.requests[-1]["messages"][-1]["content"].startswith(
        "Lookups are exhausted"
    )
    refused = [
        m
        for m in script.requests[-1]["messages"]
        if m["role"] == "tool" and m["content"].startswith("Unavailable")
    ]
    assert len(refused) == 1
    assert got.fixed == [] and got.judged == [] and f.status != "fixed"
    assert "verify call: 3 turn(s), 3/3 lookup(s), $" in capsys.readouterr().err


def test_verify_answering_at_once_makes_one_call(tmp_path: Path):
    ws = _two_file_ws(tmp_path)
    f = Finding(_CALLER, 5, "high", "bug", "t", "b", "return source()")
    script = Script(
        response([tool_call("verdicts", {"items": [{"id": f.id, "status": "fixed"}]})])
    )

    got = review_mod._verify(_client(script), ws, [f], "")

    assert len(script.requests) == 1 and got.fixed == [f.id] and got.lookups == 0


def test_round_diff_gives_a_deleted_file_one_line_not_its_body():
    gone = (
        "diff --git a/old/big.py b/old/big.py\ndeleted file mode 100644\n"
        "--- a/old/big.py\n+++ /dev/null\n@@ -1,300 +0,0 @@\n"
        + "".join(f"-line {i} {'y' * 60}\n" for i in range(300))
    )
    kept = _big_diff("zzz/fix.py", 3)
    f = Finding("old/big.py", 1, "high", "bug", "t", "b", "line 0")

    out = review_mod.round_diff(parse_unified_diff(gone + kept), [f])

    assert "--- old/big.py (deleted by this PR)" in out
    assert "yyyy" not in out
    assert "--- zzz/fix.py\n" in out and "budget" not in out


def test_verdicts_given_beside_a_lookup_are_kept_and_the_lookup_runs(tmp_path: Path):
    """A reply can judge one finding and ask a lookup for another: both count."""
    ws = _two_file_ws(tmp_path)
    sure = Finding(_CALLER, 4, "high", "bug", "t1", "b", "def read():")
    unsure = Finding(_CALLER, 5, "high", "bug", "t2", "b", "return source()")
    script = Script(
        response(
            [
                tool_call(
                    "verdicts", {"items": [{"id": sure.id, "status": "open"}]}, 0
                ),
                tool_call("read_file", {"file_path": _HELPER}, 1),
            ]
        ),
        response(
            [
                tool_call(
                    "verdicts", {"items": [{"id": unsure.id, "status": "fixed"}]}, 2
                )
            ]
        ),
    )

    got = review_mod._verify(_client(script), ws, [sure, unsure], "")

    assert len(script.requests) == 2 and got.lookups == 1
    replies = [m for m in script.requests[1]["messages"] if m["role"] == "tool"]
    assert [r["tool_call_id"] for r in replies] == [
        "call_verdicts_0",
        "call_read_file_1",
    ]
    assert "load_contract()" in replies[1]["content"]
    assert sorted(got.judged) == sorted([sure.id, unsure.id])
    assert got.fixed == [unsure.id] and sure.status != "fixed"


def test_a_later_verdict_for_the_same_id_replaces_the_earlier_one(tmp_path: Path):
    ws = _two_file_ws(tmp_path)
    f = Finding(_CALLER, 5, "high", "bug", "t", "b", "return source()")
    script = Script(
        response(
            [
                tool_call("verdicts", {"items": [{"id": f.id, "status": "open"}]}, 0),
                tool_call("find_symbol", {"name": "source"}, 1),
            ]
        ),
        response(
            [tool_call("verdicts", {"items": [{"id": f.id, "status": "fixed"}]}, 2)]
        ),
    )

    got = review_mod._verify(_client(script), ws, [f], "")

    assert got.judged == [f.id] and got.fixed == [f.id]


def test_verify_lookup_trace_never_logs_the_lookup_arguments(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
):
    """A search term can be a literal copied from code, a credential included."""
    ws = _two_file_ws(tmp_path)
    f = Finding(_CALLER, 5, "high", "bug", "t", "b", "return source()")
    literal = "sk-live-0123456789abcdef"
    script = Script(
        response([tool_call("search_code", {"search_text": literal})]),
        response(
            [tool_call("verdicts", {"items": [{"id": f.id, "status": "open"}]}, 1)]
        ),
    )

    review_mod._verify(_client(script), ws, [f], "")

    err = capsys.readouterr().err
    assert "verify lookup 1: search_code ← " in err
    assert literal not in err
