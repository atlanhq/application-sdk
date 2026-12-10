"""lens: the diff, anchoring, file selection, bundling, the index and tools, rules, config, cards and routing, advisory notes, and the turn budget."""

from __future__ import annotations

import json
import re
import threading
from pathlib import Path
from typing import Any, cast

import pytest
from _lens_fixtures import *  # noqa: F403 - pytest collects the shared fixtures from here
from _lens_support import (
    _REPO,
    DIFF,
    PRICE,
    RENAME_DIFF,
    SRC_V1,
    SRC_V2,
    Script,
    _factory,
    _file_diff,
    _review_script,
    _round_two_elsewhere,
    _ws,
    cfg_for,
    decode_state,
    fake_github,
    response,
    state_of,
    tool_call,
)
from lens import (
    advisory,
)
from lens import agent as agent_mod
from lens import findings as findings_mod
from lens import review as review_mod
from lens.agent import BundleResult
from lens.config import Config, load_config, validate
from lens.findings import Finding, PRState
from lens.github import GitHub
from lens.identity import IDENTITY, LAYOUT
from lens.review import (
    RunResult,
    plan_bundles,
    render_summary,
    run,
)
from lens.rules import RuleSet, glob_match, load_rules
from lens.tools import (
    Workspace,
    find_symbol,
    read_file,
    search_code,
)
from reviewer_core.bundle import group
from reviewer_core.diff import (
    anchor,
    parse_unified_diff,
    snippet_in_text,
)
from reviewer_core.holistic import build_input
from reviewer_core.index import build_index
from reviewer_core.llm import (
    Client,
    Ledger,
)
from reviewer_core.select import select_files

# ---- diff & anchoring ------------------------------------------------------------


def test_parse_diff_numbers_right_side_lines():
    fd = parse_unified_diff(DIFF)[0]
    assert fd.path == "application_sdk/storage/fetch.py"
    assert fd.added_lines == {1, 3, 4}
    assert fd.commentable_lines == {1, 2, 3, 4}
    assert "    4 +    return data.decode()" in fd.render()


def test_anchor_uses_the_quoted_code_not_a_line_number():
    fd = parse_unified_diff(DIFF)[0]
    assert anchor(fd, "return data.decode()") == (4, 4)
    assert anchor(fd, "data = client.get(key)\n    return data.decode()") == (3, 4)
    # The model pasted the rendered line-number column and a diff marker: still found.
    assert anchor(fd, "    4 +    return data.decode()") == (4, 4)


def test_anchor_rejects_code_that_is_not_in_the_diff():
    fd = parse_unified_diff(DIFF)[0]
    assert anchor(fd, "return [fetch(client, k) for k in keys]") is None
    assert anchor(fd, "") is None


def test_snippet_in_text_detects_removed_code():
    assert snippet_in_text(SRC_V2, "return data.decode()")
    assert not snippet_in_text(SRC_V1, "return data.decode()")


# ---- selection & grouping ------------------------------------------------------------


def _renamed_workspace(tmp_path: Path, extra_diff: str = "", max_files: int = 50):
    """A base checkout that still has the old file, and the PR renaming it."""
    (tmp_path / ".github" / "workflows").mkdir(parents=True)
    (tmp_path / ".github/workflows/old-name.yml").write_text("name: old\non: push\n")
    gh = fake_github(
        files={(".github/workflows/new-name.yml", "h1"): "name: new\non: push\n"}
    )
    files = parse_unified_diff(RENAME_DIFF + extra_diff)
    head = review_mod.head_side_text(gh, files, "h1", max_files)
    return Workspace(
        root=tmp_path, head_text=head, diffs={}, index=cast(Any, None)
    ), head


def test_a_renamed_file_is_gone_from_its_old_path(tmp_path: Path):
    """The base checkout still has the old file. Without this, every lookup
    reads the base branch's copy, and a finding saying "the old file is still
    here" can never be verified fixed (seen on a PR that renamed a workflow)."""
    ws, _ = _renamed_workspace(tmp_path)

    assert ws.text(".github/workflows/old-name.yml") is None
    assert ws.text(".github/workflows/new-name.yml") == "name: new\non: push\n"
    assert ".github/workflows/old-name.yml" not in ws.files()
    assert ".github/workflows/new-name.yml" in ws.files()
    assert read_file(ws, ".github/workflows/old-name.yml").startswith(
        "ERROR: cannot read"
    )


def test_a_rename_past_the_changed_file_cap_still_hides_its_old_path(tmp_path: Path):
    """Old paths cost no request, so the cap on head-text reads does not
    apply to them."""
    ws, head = _renamed_workspace(tmp_path, max_files=0)

    assert head == {".github/workflows/old-name.yml": ""}
    assert ws.text(".github/workflows/old-name.yml") is None


def test_a_file_added_back_at_a_renamed_path_keeps_its_head_text(tmp_path: Path):
    added = (
        "diff --git a/.github/workflows/old-name.yml b/.github/workflows/old-name.yml\n"
        "new file mode 100644\n"
        "--- /dev/null\n"
        "+++ b/.github/workflows/old-name.yml\n"
        "@@ -0,0 +1 @@\n"
        "+name: replacement\n"
    )
    (tmp_path / ".github" / "workflows").mkdir(parents=True)
    gh = fake_github(
        files={
            (".github/workflows/new-name.yml", "h1"): "name: new\n",
            (".github/workflows/old-name.yml", "h1"): "name: replacement\n",
        }
    )
    head = review_mod.head_side_text(
        gh, parse_unified_diff(RENAME_DIFF + added), "h1", 50
    )

    assert head[".github/workflows/old-name.yml"] == "name: replacement\n"

    # F-1d0386: the add-back sits past the head-text cap. It is not read, and
    # it must not be marked removed either.
    capped = review_mod.head_side_text(
        gh, parse_unified_diff(RENAME_DIFF + added), "h1", 1
    )
    assert ".github/workflows/old-name.yml" not in capped


def test_select_skips_lockfiles_and_binaries_and_reviews_deletions():
    """A file deleted outright is a change under review now (FND-5314): it used
    to be skipped as "deletion only" and never seen."""
    d = DIFF + (
        "diff --git a/uv.lock b/uv.lock\n--- a/uv.lock\n+++ b/uv.lock\n@@ -1 +1 @@\n-a\n+b\n"
        "diff --git a/img.png b/img.png\nBinary files a/img.png and b/img.png differ\n"
        "diff --git a/gone.py b/gone.py\ndeleted file mode 100644\n--- a/gone.py\n+++ /dev/null\n@@ -1 +0,0 @@\n-x\n"
    )
    sel = select_files(parse_unified_diff(d))
    assert [f.path for f in sel.reviewed] == [
        "application_sdk/storage/fetch.py",
        "gone.py",
    ]
    assert {p for p, _ in sel.skipped} == {"uv.lock", "img.png"}


def test_small_change_is_one_bundle_and_large_change_clusters_with_its_tests():
    files = parse_unified_diff(DIFF)
    assert len(group(files, LAYOUT)) == 1

    def fd(path, n):
        body = "".join(f"+line{i}\n" for i in range(n))
        return f"diff --git a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n@@ -0,0 +1,{n} @@\n{body}"

    big = parse_unified_diff(
        fd("application_sdk/storage/a.py", 80)
        + fd("application_sdk/storage/b.py", 80)
        + fd("tests/unit/storage/test_a.py", 80)
        + fd("application_sdk/credentials/c.py", 80)
    )
    # Fits one bundle's budget: one bundle, whatever the file count.
    assert len(group(big, LAYOUT)) == 1
    # Over budget: module clusters, each test with its source.
    bundles = {b.label: b.paths for b in group(big, LAYOUT, max_diff_tokens=1000)}
    assert set(bundles["storage"]) == {
        "application_sdk/storage/a.py",
        "application_sdk/storage/b.py",
        "tests/unit/storage/test_a.py",
    }
    assert bundles["credentials"] == ["application_sdk/credentials/c.py"]


# ---- index & tools --------------------------------------------------------------------


def test_index_maps_new_and_src_layout_tests(repo: Path):
    pkg = repo / "packages" / "conformance" / "conformance"
    pkg.mkdir(parents=True)
    (pkg / "rules.py").write_text("def check():\n    return 1\n")
    new_test = "from conformance.rules import check\n\ndef test_check():\n    assert check() == 1\n"
    # The test exists only at the PR head (the PR adds it), not in the base checkout.
    idx = build_index(
        repo, overrides={"packages/conformance/tests/test_rules.py": new_test}
    )
    assert idx.tests_for["packages/conformance/conformance/rules.py"] == [
        "packages/conformance/tests/test_rules.py"
    ]
    # A file the PR deletes leaves the index.
    idx = build_index(repo, overrides={"application_sdk/storage/fetch.py": ""})
    assert not idx.definitions("fetch")


def test_index_answers_callers_and_tests_without_a_shell(repo: Path):
    idx = build_index(repo, overrides={"application_sdk/storage/fetch.py": SRC_V2})
    s = idx.enclosing("application_sdk/storage/fetch.py", 4)
    assert s and s.name == "fetch" and "timeout=None" in s.signature
    # test_fetch only references fetch (`assert fetch`), it never calls it: not a caller.
    assert [c.name for c in idx.callers_of("fetch")] == ["load_all"]
    assert idx.tests_for["application_sdk/storage/fetch.py"] == [
        "tests/unit/test_fetch.py"
    ]


def test_tools_are_bounded_and_refuse_secrets_and_traversal(repo: Path):
    (repo / ".env").write_text("TOKEN=not-a-real-value\n")
    ws = Workspace(root=repo, head_text={}, diffs={}, index=build_index(repo))
    assert "ERROR" in read_file(ws, ".env")
    assert "ERROR" in read_file(ws, "../outside.py")
    assert "application_sdk/storage/fetch.py:1:" in search_code(ws, "def fetch")
    assert "ERROR" in search_code(ws, "ab")
    out = find_symbol(ws, "fetch")
    assert "DEFINED application_sdk/storage/fetch.py:1-3" in out and "load_all" in out


# ---- rules ------------------------------------------------------------------------------


def test_first_matching_path_entry_decides_the_cards(repo: Path):
    rules = load_rules(repo / ".github" / "lens")
    assert rules.cards_for("application_sdk/storage/fetch.py") == [
        "security",
        "python-correctness",
    ]
    assert rules.cards_for("docs/x.md") == ["python-correctness"]
    text = rules.render_for(["application_sdk/storage/fetch.py", "docs/x.md"])
    assert (
        text.count('card="python-correctness"') == 1
    )  # rendered once, tagged with both files


def test_glob_semantics():
    assert glob_match("a/b/c.py", "a/**")
    assert glob_match("c.py", "**/*.py")
    assert not glob_match("a/b/c.py", "a/*.py")


# ---- config ------------------------------------------------------------------------------------------


# The model's window as the LiteLLM proxy reports it (max_input_tokens), and where
# the provider's long-context billing starts; see the comment on
# context_limit_tokens in config.toml.
LUNA_WINDOW = 922_000
LONG_CONTEXT_FROM = 272_000
GATEWAY_MAX_TOKENS = 24_000  # the largest max_output_tokens the route is known to take


def _large_pr(prefix: str) -> list[Any]:
    """100 files and 4,000 changed lines over 18 directories."""
    out = ""
    for i in range(100):
        p = f"application_sdk/d{i % 18}/f{i}.py"
        body = "".join(
            f"-    old_value_{j} = compute(argument_{j}, other)\n"
            f"+    new_value_{j} = compute_more(argument_{j}, other, more)\n"
            for j in range(20)
        )
        out += (
            f"diff --git a/{p} b/{p}\n--- a/{p}\n+++ b/{p}\n@@ -1,20 +1,20 @@\n{body}"
        )
    return parse_unified_diff(out)


def test_the_shipped_limits_let_a_100_file_pr_finish_without_a_cap():
    """FND-5316: a live 42-file review hit the context ceiling in 3 of 5 bundles,
    one at turn 3. Every limit is sized for 100 files and 4,000 changed lines."""
    cfg = load_config(Path(__file__).resolve().parents[2] / "lens")
    lim = cfg.limits
    # The ceiling: roomy, well under the window, under the long-context rate.
    assert 200_000 <= lim.context_limit_tokens <= 0.75 * LUNA_WINDOW
    assert lim.context_limit_tokens * 1.25 < LONG_CONTEXT_FROM
    # No max_tokens past what the gateway route is known to accept; the plan
    # turn no longer stops at 8,000.
    sent = [lim.review_max_tokens, lim.plan_max_tokens, lim.reflect_max_tokens]
    sent += [lim.verify_max_tokens, lim.verify_max_tokens_opt_in]
    assert max(sent) <= GATEWAY_MAX_TOKENS and lim.plan_max_tokens == GATEWAY_MAX_TOKENS
    # Twice the 12 turns the deepest live bundle used, before any size bonus.
    assert lim.turn_budget(1, 0) >= 24 and lim.turn_budget(8, 229) >= 32
    # Every file of the large PR is in a bundle.
    files = _large_pr("application_sdk")
    assert len(files) == 100 and sum(f.additions + f.deletions for f in files) == 4000
    assert cfg.max_changed_files >= 2 * len(files)
    res = RunResult("reviewed")
    bundles = plan_bundles(files, cfg, res)
    assert res.skipped_files == [] and sum(len(b.files) for b in bundles) == 100
    # Round 1's line-review ledger covers the estimated ~$1.00 of line review and
    # four calls in flight, each reserving its prompt's bytes at the cache-write rate.
    line_review = cfg.cap_usd_per_pr * cfg.first_round_share * (1 - 0.15 - 0.10)
    held = (
        cfg.concurrency
        * (lim.context_limit_tokens * 3.5 * 0.125 + lim.review_max_tokens * 0.5)
        / 1e6
    )
    assert line_review >= 1.00 + held


def test_shipped_config_and_rules_load_and_validate():
    cfg_dir = Path(__file__).resolve().parents[2] / "lens"
    cfg = load_config(cfg_dir)
    assert validate(cfg) == []
    # About 3x the estimated cost of a 100-file, 4,000-line PR (FND-5316).
    assert cfg.cap_usd_per_pr <= 4.0
    rules = load_rules(cfg_dir)
    missing = {c for _, cards in rules.entries for c in cards} - set(rules.cards)
    assert not missing, f"rules.toml names cards that do not exist: {missing}"


def test_config_without_prices_is_refused():
    assert validate(Config()) != []


# ---- plan & turn budget --------------------------------------------------------------------------------------


def test_turn_budget_scales_with_bundle_size_and_is_capped():
    lim = agent_mod.AgentLimits()
    assert lim.turn_budget(1, 40) == 8
    assert lim.turn_budget(4, 450) == 8 + 3 + 3
    assert lim.turn_budget(30, 5000) == lim.max_tool_turns_cap


def test_large_bundle_plans_first_in_the_same_cached_conversation(repo: Path):
    body = "".join(f"+    x{i} = {i}\n" for i in range(80))
    big = parse_unified_diff(
        "diff --git a/application_sdk/storage/big.py b/application_sdk/storage/big.py\n"
        "--- a/application_sdk/storage/big.py\n+++ b/application_sdk/storage/big.py\n"
        f"@@ -0,0 +1,80 @@\n{body}"
    )
    ws = Workspace(
        root=repo, head_text={}, diffs={f.path: f for f in big}, index=build_index(repo)
    )
    script = Script(
        response(content="1. [high] nothing risky → none"),
        response([tool_call("task_done", {"state": "DONE"})]),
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
        group(big, LAYOUT)[0],
        RuleSet([], {}),
        {},
        [],
        agent_mod.AgentLimits(),
    )
    plan, first = script.requests
    assert res.planned and plan["tool_choice"] == "none"
    assert plan["tools"] == first["tools"]  # same prefix: the plan turn is cached
    assert first["messages"][: len(plan["messages"])] == plan["messages"]
    assert any(
        "execute your plan" in (m.get("content") or "") for m in first["messages"]
    )


def test_small_bundle_skips_the_plan(repo: Path):
    ws, bundle = _ws(repo)
    script = Script(response([tool_call("task_done", {"state": "DONE"})]))
    client = Client(
        identity=IDENTITY,
        model="m",
        price=PRICE,
        ledger=Ledger(cap_usd=1),
        transport=script,
    )
    res = agent_mod.review_bundle(
        client, ws, bundle, RuleSet([], {}), {}, [], agent_mod.AgentLimits()
    )
    assert not res.planned and len(script.requests) == 1


def test_a_broken_model_never_becomes_a_silent_all_clear(repo: Path):
    """A bad alias fails fast with a 400 on every call. That run must say it
    is incomplete, go red, and leave the head unreviewed so the next run
    retries — not record a clean round the unchanged-head rule then skips."""
    gh = fake_github()
    rules = load_rules(repo / ".github" / "lens")

    def broken(body):
        return 400, {}, '{"error": "Invalid model name passed in model=gpt-6-luna"}'

    res = run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        rules=rules,
        client_factory=_factory(Script(broken, broken, approach=broken(None))),
    )
    assert res.failed and res.incomplete
    body = gh.comments[0]["body"]
    assert "Review incomplete" in body and "No blocking findings" not in body
    st = decode_state(body)
    assert st.reviewed_head == "" and st.round == 0 and st.dry_rounds == 0

    healthy = _review_script()
    again = run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        rules=rules,
        client_factory=_factory(healthy),
    )
    assert again.action == "reviewed" and not again.incomplete
    assert healthy.requests  # retried, not skipped as "already reviewed"


def test_cli_exits_nonzero_only_on_model_failure():
    assert RunResult("reviewed", bundles=[BundleResult("b", stop="llm_error")]).failed
    assert not RunResult("reviewed", bundles=[BundleResult("b", stop="budget")]).failed


def test_no_round_ever_opens_a_review_thread(repo: Path):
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
    run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        rules=rules,
        client_factory=_factory(Script()),
    )
    assert gh.reviews == []


def test_temperature_is_omitted_by_default():
    sent = Script(response())
    Client(
        identity=IDENTITY,
        model="m",
        price=PRICE,
        ledger=Ledger(cap_usd=1),
        transport=sent,
    ).complete("x", [{"role": "user", "content": "hi"}], max_tokens=5)
    assert "temperature" not in sent.requests[0]


def test_approach_input_is_capped(repo: Path):
    files = parse_unified_diff(DIFF)
    ws = Workspace(root=repo, head_text={}, diffs={}, index=build_index(repo))
    text = build_input(
        ws,
        files * 50,
        {"title": "t", "body": "b" * 50_000},
        max_input_tokens=3000,
        layout=LAYOUT,
    )
    assert len(text) < 3000 * 4


# ---- large PRs: order, packing, fair budget, partial failure --------------------------------------------------


def _bundle_files(prefix, n, lines=40):
    return "".join(
        _file_diff(
            f"{prefix}/f{i}.py",
            [f"    old{j}_{i}" for j in range(lines)],
            [f"    new{j}_{i} = compute({j})" for j in range(lines)],
        )
        for i in range(n)
    )


def test_riskiest_bundles_are_reviewed_first_and_packing_comes_before_skipping():
    files = parse_unified_diff(
        _bundle_files("tools/a", 3, lines=150)
        + _bundle_files("application_sdk/credentials", 2, lines=150)
        + _bundle_files("docs/x", 3, lines=150)
    )
    cfg = Config(price=PRICE)
    res = RunResult("reviewed")
    bundles = plan_bundles(files, cfg, res)
    assert bundles[0].paths[0].startswith("application_sdk/credentials/")
    cfg.max_bundles = 1
    res = RunResult("reviewed")
    bundles = plan_bundles(files, cfg, res)
    reviewed = {p for b in bundles for p in b.paths}
    # Re-packed larger first; whatever is still over the cap is the lowest-risk code, and named.
    assert any(p.startswith("application_sdk/credentials/") for p in reviewed)
    assert all("lowest-risk" in why for _, why in res.skipped_files)


def test_a_bundle_that_spends_its_share_wraps_up_instead_of_starving_others(repo: Path):
    ws, bundle = _ws(repo)
    looping = [
        response([tool_call("search_code", {"search_text": "fetch"}, i)])
        for i in range(10)
    ]
    script = Script(*looping)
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
        RuleSet([], {}),
        {},
        [],
        agent_mod.AgentLimits(),
        budget_usd=0.005,
    )
    # Each call books $0.002: after 3 it has spent its share and gets one comment-only turn.
    # That turn calls search_code again, which is no answer; the share is spent, so no
    # retry may take a sibling's headroom (FND-5646): the bundle ends unanswered.
    assert res.turns == 4 and script.requests[-1]["tool_choice"] == "required"
    assert len(script.requests) == 4
    assert (res.retried, res.unanswered) == (False, True)


def test_a_partly_failed_run_keeps_what_it_reviewed_and_retries_only_the_rest(
    repo: Path,
):
    gh = fake_github()
    gh.diffs[("b0", "h1")] = _bundle_files(
        "application_sdk/credentials", 1, lines=350
    ) + _bundle_files("docs/x", 1, lines=350)

    # The bundles run in parallel and share one consecutive-failure breaker: if
    # the docs bundle's 503s open it before the credentials bundle has sent its
    # request, that bundle is (correctly) never sent and nothing is reviewed.
    # Hold the failures until the credentials request is in, so the test pins
    # the partly-failed run it is about instead of a thread-scheduling race.
    credentials_sent = threading.Event()

    def by_bundle(body):
        user = body["messages"][2]["content"] if len(body["messages"]) > 2 else ""
        if '<file path="docs/x/f0.py">' in user:  # this bundle's own review set
            assert credentials_sent.wait(timeout=10)
            return 503, {}, "upstream down"
        if '<file path="application_sdk/credentials/f0.py">' in user:
            credentials_sent.set()
        return response([tool_call("task_done", {"state": "DONE"})])

    cfg = cfg_for(repo)
    cfg.limits.plan = 0
    first = Script(*([by_bundle] * 12))
    res = run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg,
        rules=RuleSet([], {}),
        client_factory=_factory(first),
    )
    st = state_of(res)
    assert len(res.bundles) == 2  # the fixture must really need two bundles
    assert st.reviewed_head == "h1" and st.pending_files == ["docs/x/f0.py"]
    assert gh.statuses[-1]["state"] == "error"  # incomplete is never green

    retry = Script()
    res = run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg,
        rules=RuleSet([], {}),
        client_factory=_factory(retry),
    )
    assert res.mode == "retry" and res.retried == ["docs/x/f0.py"]
    review_sets = [
        r["messages"][2]["content"]
        for r in retry.requests
        if r.get("prompt_cache_key") == "lens-review"
    ]
    assert review_sets and all('<file path="docs/x/f0.py">' in m for m in review_sets)
    # The file that WAS reviewed last time is not paid for again.
    assert all(
        '<file path="application_sdk/credentials/f0.py">' not in m for m in review_sets
    )
    assert state_of(res).pending_files == []


# ---- the shipped cards and routing stay true to the repo --------------------------------------------------------
# A card that cites a moved directory or a retired rule makes lens demand a change
# that cannot exist (a prior card asked every conformance rule PR for a "paired
# remediation/** change" long after remediation moved into packages/conformance).
_LENS = _REPO / ".github" / "lens"


def _tracked() -> list[str]:
    import subprocess  # noqa: PLC0415 - only these guards need git

    try:
        out = subprocess.run(
            ["git", "-C", str(_REPO), "ls-files"],
            capture_output=True,
            text=True,
            check=True,
            timeout=60,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        pytest.skip("not a git checkout")
    return [line for line in out.splitlines() if line]


def test_every_rules_glob_matches_a_tracked_file_and_wins_for_one():
    files = _tracked()
    rules = load_rules(_LENS)
    winners: dict[str, int] = {g: 0 for g, _ in rules.entries}
    for f in files:
        for glob, _ in rules.entries:
            if glob_match(f, glob):
                winners[glob] += 1
                break
    matching = {g for g, _ in rules.entries if any(glob_match(f, g) for f in files)}
    assert not [g for g, _ in rules.entries if g not in matching], (
        "globs that match no tracked file"
    )
    dead = [g for g, n in winners.items() if n == 0]
    assert not dead, (
        f"globs shadowed by earlier entries (never the first match): {dead}"
    )
    # A directory whose code moved away often keeps a README: that is not a live area.
    readme_only = [
        g
        for g, _ in rules.entries
        if g.endswith("/**")
        and not any(glob_match(f, g) and not f.endswith("README.md") for f in files)
    ]
    assert not readme_only, f"globs that only match a leftover README: {readme_only}"


def _card_paths(text: str) -> list[str]:
    """Backticked repo paths a card cites (`a/b/`, `a/b.py`, `a/**/*.pkl`)."""
    out: list[str] = []
    for tok in re.findall(r"`([^`\s]+)`", text):
        if (
            "/" not in tok
            or tok.startswith(("./", "artifacts/", "http"))
            or "{" in tok
            or "|" in tok
        ):
            continue
        out.append(
            re.sub(r"<[^>]+>", "*", tok.rstrip("/"))
        )  # `<area>` is a placeholder
    return out


def test_every_path_a_card_cites_exists():
    files = _tracked()
    top = {f.split("/", 1)[0] for f in files}
    missing: list[str] = []
    for name, text in load_rules(_LENS).cards.items():
        for ref in _card_paths(text):
            if ref.split("/", 1)[0] not in top:
                continue  # not a repo-root path (e.g. `suite/` prose, `x/y` ratios)
            if any(
                f == ref or f.startswith(ref + "/") or glob_match(f, ref) for f in files
            ):
                continue
            missing.append(f"{name}: {ref}")
    assert not missing, f"cards cite paths that do not exist: {missing}"


def _rule_tiers() -> dict[str, str]:
    """Rule id -> BLOCK/WARN, read from each `RuleDefinition(...)` in the catalog."""
    rules_dir = _REPO / "packages" / "conformance" / "conformance" / "suite" / "rules"
    tiers: dict[str, str] = {}
    for f in rules_dir.glob("*.py"):
        text = f.read_text(encoding="utf-8")
        starts = [m for m in re.finditer(r'id="([A-Z]\d{3})"', text)]
        for i, m in enumerate(starts):
            end = starts[i + 1].start() if i + 1 < len(starts) else len(text)
            tier = re.search(r"tier=EnforcementTier\.(\w+)", text[m.start() : end])
            tiers[m.group(1)] = tier.group(1) if tier else "?"
    return tiers


def test_every_conformance_rule_id_a_card_cites_exists():
    known = set(_rule_tiers())
    assert known, "conformance catalog not found"
    cited = []
    for name, text in load_rules(_LENS).cards.items():
        cited += [(name, i) for i in re.findall(r"\b([A-Z]\d{3})\b", text)]
    unknown = [f"{n}: {i}" for n, i in cited if i not in known]
    assert not unknown, f"cards cite conformance rules that do not exist: {unknown}"


def test_dont_flag_lines_cite_only_rules_that_fail_ci():
    """A WARN rule never fails CI on an SDK PR, so telling the reviewer not to flag it
    leaves the problem unenforced by anyone. Only BLOCK rules may appear there."""
    tiers = _rule_tiers()
    wrong = []
    for name, text in load_rules(_LENS).cards.items():
        for line in text.splitlines():
            if line.lstrip("- ").startswith("Don't flag"):
                wrong += [
                    f"{name}: {i} is {tiers.get(i)}"
                    for i in re.findall(r"\b([A-Z]\d{3})\b", line)
                    if tiers.get(i) != "BLOCK"
                ]
    assert not wrong, f"Don't-flag lines cite rules CI only warns on: {wrong}"


# ---- advisory notes: rules no code change can satisfy ------------------------------

PYPROJECT_DIFF = """\
diff --git a/pyproject.toml b/pyproject.toml
index 1111111..2222222 100644
--- a/pyproject.toml
+++ b/pyproject.toml
@@ -1,3 +1,3 @@
 [project]
 name = "x"
-dependencies = ["dnspython>=2.7"]
+dependencies = ["dnspython>=2.8"]
"""


def test_a_dependency_change_gets_a_scan_advisory_not_a_finding(repo: Path):
    """The trivy/grype scan rule asks for something only the PR description can
    show, and verify judges only code, so a finding for it could never close. A
    dependency-only diff with no scan in its description therefore draws no finding
    (the real build-config card no longer asks for one) and does carry a
    non-blocking advisory note in the summary, which survives a later re-render."""
    real_cfg = Path(__file__).resolve().parents[2] / "lens"
    (repo / "pyproject.toml").write_text(
        '[project]\nname = "x"\ndependencies = ["dnspython>=2.8"]\n'
    )
    gh = fake_github(
        diffs={("b0", "h1"): PYPROJECT_DIFF},
        files={
            ("pyproject.toml", "h1"): (repo / "pyproject.toml").read_text(),
        },
    )
    script = Script()  # the reviewer raises nothing and calls task_done
    res = run(
        gh=cast(GitHub, gh),
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        rules=load_rules(real_cfg),
        client_factory=_factory(script),
    )
    sent = json.dumps(script.requests)
    assert "build-config" in sent  # the card did reach the reviewer
    # No card line asks the reviewer to flag a missing scan.
    assert not re.search(r"- Flag:[^\n\\]*trivy", sent)
    assert res.state is not None and state_of(res).open_findings() == []
    [summary] = gh.comments
    body = summary["body"]
    assert "Ready to merge" in body
    assert "**Advisory** (does not block)" in body
    advisory = body.split("**Advisory** (does not block)")[1].split("\n")[0]
    assert (
        "trivy" in advisory and "grype" in advisory and "`pyproject.toml`" in advisory
    )
    # A later round, dismiss or recheck re-renders from stored state: the note stays.
    back = decode_state(body)
    assert back.advisories == state_of(res).advisories
    again = render_summary(RunResult("reviewed", mode="full", state=back))
    assert "**Advisory** (does not block)" in again


def test_a_code_only_change_gets_no_scan_advisory(repo: Path):
    gh = fake_github()
    res = run(
        gh=cast(GitHub, gh),
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        rules=load_rules(repo / ".github" / "lens"),
        client_factory=_factory(Script()),
    )
    assert res.state is not None and state_of(res).advisories == []
    assert "**Advisory**" not in gh.comments[0]["body"]


def test_state_from_a_newer_lens_with_unknown_fields_still_decodes():
    """A field added by a later lens (or dropped by a revert) must not make every
    PR's stored state unreadable."""
    st = PRState(
        round=2,
        findings=[Finding("a.py", 1, "low", "bug", "t", "b", "x = 1")],
    )
    body = st.encode()
    raw = json.loads(
        findings_mod.zlib.decompress(
            findings_mod.base64.b64decode(
                re.search(r"<!-- [^:]+:(\S+) -->", body).group(1)  # pyright: ignore[reportOptionalMemberAccess]
            )
        )
    )
    raw["some_future_field"] = [1]
    raw["findings"][0]["some_future_finding_field"] = "x"  # nested, too
    blob = findings_mod.base64.b64encode(
        findings_mod.zlib.compress(json.dumps(raw).encode())
    ).decode()
    back = decode_state(f"<!-- {findings_mod.STATE_MARKER}:{blob} -->")
    assert back.round == 2
    assert [f.title for f in back.findings] == ["t"]


DOCKERFILE_RENAME_DIFF = """\
diff --git a/Dockerfile b/container.build
similarity index 100%
rename from Dockerfile
rename to container.build
"""


def test_renaming_a_dockerfile_away_still_gets_the_scan_advisory(repo: Path):
    """A rename's diff entry carries its destination as the path; the Dockerfile it
    renames away still changed, so its former name must count."""
    gh = fake_github(
        diffs={("b0", "h1"): DOCKERFILE_RENAME_DIFF},
        files={("container.build", "h1"): "FROM scratch\n"},
    )
    res = run(
        gh=cast(GitHub, gh),
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        rules=load_rules(repo / ".github" / "lens"),
        client_factory=_factory(Script()),
    )
    assert res.state is not None
    [note] = state_of(res).advisories
    assert "`Dockerfile`" in note


def test_a_path_holding_backticks_cannot_break_out_of_its_code_span():
    """Paths come from the PR, so a backtick in one must not close the code span and
    let the rest render as Markdown in lens's own summary."""
    [note] = advisory.notes(["Dockerfile`**spoof**`x"])
    assert "`` Dockerfile`**spoof**`x ``" in note
    [note] = advisory.notes(["a/Dockerfile\n## heading"])
    assert "\n" not in note
