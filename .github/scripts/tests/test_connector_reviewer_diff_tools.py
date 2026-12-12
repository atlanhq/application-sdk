"""connector-reviewer: the diff, anchoring, file selection, bundling, the index and tools, config, and the turn budget."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from _connector_reviewer_fixtures import *  # noqa: F403 - pytest collects the shared fixtures from here
from _connector_reviewer_support import (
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
    _sized_file,
    _wide_hunks_diff,
    _ws,
    cfg_for,
    decode_state,
    fake_github,
    principles_of,
    response,
    state_of,
    tool_call,
)
from connector_reviewer import agent as agent_mod
from connector_reviewer import review as review_mod
from connector_reviewer.agent import BundleResult
from connector_reviewer.config import Config, load_config, validate
from connector_reviewer.findings import PRState
from connector_reviewer.identity import IDENTITY, LAYOUT
from connector_reviewer.principles import (
    PrincipleSet,
)
from connector_reviewer.review import (
    RunResult,
    plan_bundles,
    render_summary,
    run,
)
from connector_reviewer.tools import (
    Workspace,
    find_symbol,
    read_file,
    search_code,
)
from reviewer_core import bundle as bundle_mod
from reviewer_core.bundle import group
from reviewer_core.diff import (
    anchor,
    parse_unified_diff,
    snippet_in_text,
)
from reviewer_core.holistic import build_input
from reviewer_core.index import Index, build_index
from reviewer_core.llm import (
    Client,
    Ledger,
)
from reviewer_core.select import select_files

# ---- diff & anchoring ------------------------------------------------------------


def test_parse_diff_numbers_right_side_lines():
    fd = parse_unified_diff(DIFF)[0]
    assert fd.path == "app/storage/fetch.py"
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
    index = Index(root=str(tmp_path))  # empty: these tests read no symbol
    return Workspace(root=tmp_path, head_text=head, diffs={}, index=index), head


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
    assert [f.path for f in sel.reviewed] == ["app/storage/fetch.py", "gone.py"]
    assert {p for p, _ in sel.skipped} == {"uv.lock", "img.png"}


def test_small_change_is_one_bundle_and_large_change_clusters_with_its_tests():
    files = parse_unified_diff(DIFF)
    assert len(group(files, LAYOUT)) == 1

    def fd(path, n):
        body = "".join(f"+line{i}\n" for i in range(n))
        return f"diff --git a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n@@ -0,0 +1,{n} @@\n{body}"

    big = parse_unified_diff(
        fd("app/storage/a.py", 80)
        + fd("app/storage/b.py", 80)
        + fd("tests/unit/storage/test_a.py", 80)
        + fd("app/credentials/c.py", 80)
    )
    # Fits one bundle's budget: one bundle, whatever the file count.
    assert len(group(big, LAYOUT)) == 1
    # Over budget: module clusters, each test with its source.
    bundles = {b.label: b.paths for b in group(big, LAYOUT, max_diff_tokens=1000)}
    assert set(bundles["storage"]) == {
        "app/storage/a.py",
        "app/storage/b.py",
        "tests/unit/storage/test_a.py",
    }
    assert bundles["credentials"] == ["app/credentials/c.py"]


@pytest.mark.parametrize(
    ("path", "key"),
    [
        ("app/extract/tables.py", "extract"),
        ("app/main.py", "main"),
        ("app/generated/models.py", "generated"),
        # A test joins the source it tests, whatever tier it is in, and whether
        # or not tests/ mirrors the `app/` root.
        ("tests/unit/extract/test_tables.py", "extract"),
        ("tests/integration/extract/test_tables.py", "extract"),
        ("tests/unit/app/extract/test_tables.py", "extract"),
        ("tests/unit/test_main.py", "main"),
        ("tests/e2e/test_crawl.py", "crawl"),
        # The contract is one cluster, and so are the root build files.
        ("contract/app.pkl", "contract"),
        ("contract/types/Credential.pkl", "contract"),
        ("Dockerfile", "build"),
        ("pyproject.toml", "build"),
        (".github/workflows/tests.yaml", ".github/workflows"),
        ("atlan.yaml", "atlan"),
        ("docs/setup/auth.md", "docs/setup"),
    ],
)
def test_module_keys_follow_the_connector_app_layout(path, key):
    assert bundle_mod._module_key(path, LAYOUT) == key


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
    idx = build_index(repo, overrides={"app/storage/fetch.py": ""})
    assert not idx.definitions("fetch")


def test_index_answers_callers_and_tests_without_a_shell(repo: Path):
    idx = build_index(repo, overrides={"app/storage/fetch.py": SRC_V2})
    s = idx.enclosing("app/storage/fetch.py", 4)
    assert s and s.name == "fetch" and "timeout=None" in s.signature
    # test_fetch only references fetch (`assert fetch`), it never calls it: not a caller.
    assert [c.name for c in idx.callers_of("fetch")] == ["load_all"]
    assert idx.tests_for["app/storage/fetch.py"] == ["tests/unit/test_fetch.py"]


def test_tools_are_bounded_and_refuse_secrets_and_traversal(repo: Path):
    (repo / ".env").write_text("TOKEN=not-a-real-value\n")
    ws = Workspace(root=repo, head_text={}, diffs={}, index=build_index(repo))
    assert "ERROR" in read_file(ws, ".env")
    assert "ERROR" in read_file(ws, "../outside.py")
    assert "app/storage/fetch.py:1:" in search_code(ws, "def fetch")
    assert "ERROR" in search_code(ws, "ab")
    out = find_symbol(ws, "fetch")
    assert "DEFINED app/storage/fetch.py:1-3" in out and "load_all" in out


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
        p = f"app/d{i % 18}/f{i}.py"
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
    cfg = load_config(Path(__file__).resolve().parents[2] / "connector-reviewer")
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
    files = _large_pr("app")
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


def test_shipped_config_loads_and_validates():
    cfg_dir = Path(__file__).resolve().parents[2] / "connector-reviewer"
    cfg = load_config(cfg_dir)
    assert validate(cfg) == []
    # About 3x the estimated cost of a 100-file, 4,000-line PR (FND-5316).
    assert cfg.cap_usd_per_pr <= 4.0


def test_shipped_config_excludes_what_an_app_repo_never_needs_reviewed():
    cfg = load_config(Path(__file__).resolve().parents[2] / "connector-reviewer")
    exclude = tuple(review_mod.DEFAULT_EXCLUDE) + tuple(cfg.exclude)

    def changed(path: str) -> str:
        return f"diff --git a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n@@ -1 +1 @@\n-a\n+b\n"

    skipped = [
        "uv.lock",
        "contract/PklProject.deps.json",
        "CHANGELOG.md",
        "app/generated/models.py",
        "app/generated/nested/inputs.py",
        "tests/unit/__snapshots__/test_x.ambr",
        "tests/unit/snapshots/out.json",
        "tests/integration/fixtures/source.json",
        "docs/images/setup.png",
        "docs/images/flow.jpeg",
        "docs/images/demo.gif",
    ]
    reviewed = [
        "app/extract/tables.py",
        "contract/app.pkl",
        "tests/unit/extract/test_tables.py",
        "Dockerfile",
        "pyproject.toml",
        "atlan.yaml",
        ".github/workflows/tests.yaml",
    ]
    sel = select_files(
        parse_unified_diff("".join(changed(p) for p in skipped + reviewed)),
        exclude=exclude,
    )
    assert [fd.path for fd in sel.reviewed] == reviewed
    assert sel.skipped == [(p, "excluded by pattern") for p in skipped]
    # Nothing here is keyed on application-sdk's own tree.
    assert not any("conformance" in p or "sdk" in p for p in exclude)


def test_the_prompts_describe_a_connector_app_and_what_a_bad_merge_costs():
    from connector_reviewer import prompts  # noqa: PLC0415

    for prompt in (prompts.REVIEW_SYSTEM, review_mod.APPROACH.system):
        flat = " ".join(prompt.split())
        assert "an Atlan connector app" in flat
        assert "built on the Atlan Application SDK v3" in flat
        assert "Temporal workflows and tasks, Dapr, async" in flat
        assert "publishes assets and lineage to Atlan" in flat
        assert "silent under-extraction turns into asset deletes downstream" in flat
        assert "a contract break corrupts in-flight workflows" in flat
        assert "grows with the customer's source size fails at scale" in flat
        assert "PR description" in flat or "<description>" in flat
    review = " ".join(prompts.REVIEW_SYSTEM.split())
    assert (
        "Review for regression risk, cost at customer scale, production failure and "
        "silent data loss, credential leaks, and test integrity." in review
    )
    assert (
        "Do not review style, naming, generic best practice, or anything conformance "
        "or another CI gate enforces." in review
    )
    for part in (
        "app/generated/",
        "contract/",
        "tests/unit",
        "tests/e2e",
        "atlan.yaml",
    ):
        assert part in review
    # The structural instructions lens gives are all still there.
    for kept in (
        "existing_code must be copied VERBATIM",
        "A finding that cannot name its scenario is not a finding",
        "- critical:",
        "- high:",
        "- medium:",
        "- low (nit):",
        "find_symbol / read_file",
        "Report findings with ONE code_comment call",
    ):
        assert kept in review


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
        "diff --git a/app/storage/big.py b/app/storage/big.py\n"
        "--- a/app/storage/big.py\n+++ b/app/storage/big.py\n"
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
        PrincipleSet(),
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
        client, ws, bundle, PrincipleSet(), {}, [], agent_mod.AgentLimits()
    )
    assert not res.planned and len(script.requests) == 1


def test_a_broken_model_never_becomes_a_silent_all_clear(repo: Path):
    """A bad alias fails fast with a 400 on every call. That run must say it
    is incomplete, go red, and leave the head unreviewed so the next run
    retries — not record a clean round the unchanged-head rule then skips."""
    gh = fake_github()
    principles = principles_of(repo)

    def broken(body):
        return 400, {}, '{"error": "Invalid model name passed in model=gpt-6-luna"}'

    res = run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        principles=principles,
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
        principles=principles,
        client_factory=_factory(healthy),
    )
    assert again.action == "reviewed" and not again.incomplete
    assert healthy.requests  # retried, not skipped as "already reviewed"


def test_cli_exits_nonzero_only_on_model_failure():
    assert RunResult("reviewed", bundles=[BundleResult("b", stop="llm_error")]).failed
    assert not RunResult("reviewed", bundles=[BundleResult("b", stop="budget")]).failed


def test_no_round_ever_opens_a_review_thread(repo: Path):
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
    run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        principles=principles,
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


@pytest.mark.parametrize(
    ("path", "rank"),
    [
        ("app/extract/tables.py", 0),
        ("app/main.py", 0),
        ("contract/app.pkl", 1),
        ("Dockerfile", 2),
        ("Dockerfile.dev", 2),
        ("pyproject.toml", 2),
        (".github/workflows/tests.yaml", 3),
        ("tests/unit/extract/test_tables.py", 4),
        # In no tier: generated code is not the connector's source, and a
        # nested pyproject.toml is not the app's.
        ("app/generated/models.py", 5),
        ("docs/pyproject.toml", 5),
        ("atlan.yaml", 5),
        ("README.md", 5),
    ],
)
def test_risk_tiers_follow_the_connector_app_layout(path, rank):
    assert review_mod.risk_rank(path) == rank


def test_bundles_are_reviewed_in_risk_order_app_first_tests_last():
    """Highest first: app/ (not generated), contract/, Dockerfile and
    pyproject.toml, .github/, then tests/; anything else after them."""
    prefixes = [
        "docs/x",
        "tests/unit/zz",
        ".github/workflows",
        "contract",
        "app/extract",
    ]
    files = parse_unified_diff(
        "".join(_bundle_files(prefix, 3, lines=150) for prefix in prefixes)
        # As large as the clusters around it, so it is not packed into one of them.
        + _file_diff(
            "Dockerfile",
            [f"    old{j}" for j in range(450)],
            [f"    new{j} = compute({j})" for j in range(450)],
        )
        + _bundle_files("app/generated", 3, lines=150)
    )
    cfg = Config(price=PRICE, max_bundles=50)
    order = [
        review_mod._risk(b)[0] for b in plan_bundles(files, cfg, RunResult("reviewed"))
    ]
    assert order == sorted(order) and set(order) == {0, 1, 2, 3, 4, 5}
    # A bundle ranks as its riskiest file: a test packed with its source is app.
    mixed = review_mod.Bundle(
        "extract",
        parse_unified_diff(
            _file_diff("tests/unit/extract/test_a.py", ["a"], ["b"])
            + _file_diff("app/extract/a.py", ["a"], ["b"])
        ),
    )
    assert review_mod._risk(mixed)[0] == 0


def test_riskiest_bundles_are_reviewed_first_and_packing_comes_before_skipping():
    files = parse_unified_diff(
        _bundle_files("tests/unit/a", 3, lines=150)
        + _bundle_files("app/credentials", 2, lines=150)
        + _bundle_files("docs/x", 3, lines=150)
    )
    cfg = Config(price=PRICE)
    res = RunResult("reviewed")
    bundles = plan_bundles(files, cfg, res)
    assert bundles[0].paths[0].startswith("app/credentials/")
    cfg.max_bundles = 1
    res = RunResult("reviewed")
    bundles = plan_bundles(files, cfg, res)
    reviewed = {p for b in bundles for p in b.paths}
    # Re-packed larger first; whatever is still over the cap is the lowest-risk code, and named.
    assert any(p.startswith("app/credentials/") for p in reviewed)
    assert all(why.startswith("bundle cap: ") for _, why in res.skipped_files)


def test_over_the_cap_tests_never_take_the_room_app_code_needs():
    """FND-5316: a large pull request's test files, packed with the source
    they test, made more bundles hold app code than the cap allows, so app code
    was cut while tests were read. Still over the cap after re-packing, the
    code the app ships and the tests are packed apart, app first: the cap cuts
    tests, and every app file is reviewed."""
    sizes = {  # lines; 300 lines is about half a re-packed bundle
        "app/a.py": 300,
        "tests/unit/test_a.py": 360,
        "app/b.py": 270,
        "tests/unit/test_b.py": 270,
        "app/c.py": 270,
        "tests/unit/test_c.py": 270,
        "app/d.py": 270,
    }
    files = parse_unified_diff("".join(_sized_file(p, n) for p, n in sizes.items()))
    half = next(f for f in files if f.path == "app/a.py").render()
    cfg = Config(price=PRICE, max_bundles=2)
    # A re-packed bundle holds about twice app/a.py.
    cfg.limits.context_limit_tokens = 4 * bundle_mod.estimate_tokens(half) + 400
    res = RunResult("reviewed")
    bundles = plan_bundles(files, cfg, res)
    reviewed = {p for b in bundles for p in b.paths}
    assert {p for p in sizes if p.startswith("app/")} <= reviewed
    assert res.skipped_files and all(
        p.startswith("tests/") for p, _ in res.skipped_files
    )
    # No bundle mixes the two pools once they are packed apart.
    for b in bundles:
        assert len({p.startswith("tests/") for p in b.paths}) == 1


def test_a_file_cut_by_the_cap_is_named_with_the_lines_left_unread():
    """The summary names exactly what was not reviewed: a file cut whole, and
    for a file reviewed in parts, the lines of the parts past the cap."""
    path = "tests/unit/test_huge.py"
    files = parse_unified_diff(_wide_hunks_diff(path, 120, width=600))
    cfg = Config(price=PRICE)
    cfg.max_bundles = 2
    res = RunResult("reviewed")
    bundles = plan_bundles(files, cfg, res)
    assert {p for b in bundles for p in b.paths} == {path}
    [(skipped, why)] = res.skipped_files
    assert skipped == path
    # `_wide_hunks_diff` puts hunk k at head lines 1 + 14k to 4 + 14k (a 10-line
    # gap, so no two merge). The unread ranges are exactly the hunks that are
    # in no kept bundle, in order: the first six named, the rest counted.
    every = [(1 + 14 * k, 4 + 14 * k) for k in range(120)]
    read = {h.new_start for b in bundles for f in b.files for h in f.hunks}
    unread = [f"{a}-{b}" for a, b in every if a not in read]
    assert read and unread  # the cap cut part of the file, not all of it
    expected = "lines " + ", ".join(unread[:6])
    if len(unread) > 6:
        expected += f" and {len(unread) - 6} more range(s)"
    assert why == f"bundle cap: {expected} not reviewed, the rest was"
    assert review_mod._line_ranges([(5, 9), (10, 12), (20, 20)]) == "lines 5-12, 20"
    assert review_mod._line_ranges([(7, 7)]) == "line 7"

    # A summary lists every file past the cap, says why once, and counts the rest.
    skipped = [
        (f"tests/unit/test_{i}.py", "bundle cap: not reviewed, past the 8-bundle cap")
        for i in range(52)
    ]
    res = RunResult("reviewed", state=PRState(round=1, unread=dict(skipped)))
    res.skipped_files = skipped
    body = render_summary(res)
    assert "- … and 2 more" in body
    assert body.count("Past the bundle cap: a run line-reviews") == 2  # reason and list
    reasons = review_mod.incomplete_reasons(res)
    assert reasons[0].startswith("52 file(s) not read: `tests/unit/test_0.py`")
    assert "`tests/unit/test_19.py`" in reasons[0]
    assert "`tests/unit/test_20.py`" not in reasons[0]
    assert '(+32 more, under "file(s) not reviewed")' in reasons[0]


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
        PrincipleSet(),
        {},
        [],
        agent_mod.AgentLimits(),
        budget_usd=0.005,
    )
    # Each call books $0.002: after 3 it has spent its share and gets one comment-only turn.
    assert res.turns == 4 and script.requests[-1]["tool_choice"] == "required"


def test_a_partly_failed_run_keeps_what_it_reviewed_and_retries_only_the_rest(
    repo: Path,
):
    gh = fake_github()
    gh.diffs[("b0", "h1")] = _bundle_files(
        "app/credentials", 1, lines=350
    ) + _bundle_files("docs/x", 1, lines=350)

    def by_bundle(body):
        user = body["messages"][2]["content"] if len(body["messages"]) > 2 else ""
        if '<file path="docs/x/f0.py">' in user:  # this bundle's own review set
            return 503, {}, "upstream down"
        return response([tool_call("task_done", {"state": "DONE"})])

    cfg = cfg_for(repo)
    cfg.limits.plan = 0
    first = Script(*([by_bundle] * 12))
    res = run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg,
        principles=PrincipleSet(),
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
        principles=PrincipleSet(),
        client_factory=_factory(retry),
    )
    assert res.mode == "retry" and res.retried == ["docs/x/f0.py"]
    review_sets = [
        r["messages"][2]["content"]
        for r in retry.requests
        if r.get("prompt_cache_key") == "connector-reviewer-review"
    ]
    assert review_sets and all('<file path="docs/x/f0.py">' in m for m in review_sets)
    # The file that WAS reviewed last time is not paid for again.
    assert all('<file path="app/credentials/f0.py">' not in m for m in review_sets)
    assert state_of(res).pending_files == []


# ---- a file too long for a shared bundle is shown whole, never cut at 600 lines ----


def _long_new_file(path: str, n: int) -> str:
    body = "".join(f"+    x{i} = {i}\n" for i in range(n))
    return (
        f"diff --git a/{path} b/{path}\n"
        f"new file mode 100644\n--- /dev/null\n+++ b/{path}\n"
        f"@@ -0,0 +1,{n} @@\n{body}"
    )


def test_a_long_file_gets_a_bundle_of_its_own_and_is_shown_whole():
    """A file over the 600 lines a shared bundle shows was cut there, the rest
    "omitted" while the file counted as read. Now it is a bundle of its own,
    rendered whole; files that fit still share one bundle, capped as before."""
    path = "app/storage/big.py"
    files = parse_unified_diff(DIFF + _long_new_file(path, 1000))
    bundles = group(files, LAYOUT)
    assert [(b.label, b.paths, b.whole) for b in bundles] == [
        ("change", ["app/storage/fetch.py"], False),
        (f"whole/{path}", [path], True),
    ]
    shown = bundles[1].render(bundles[1].files[0])
    assert "x999 = 999" in shown and "omitted" not in shown
    assert "omitted" in bundle_mod.Bundle("x", list(files)).render(bundles[1].files[0])


def test_a_default_run_sends_a_long_file_whole(repo: Path):
    gh = fake_github(
        diffs={("b0", "h1"): DIFF + _long_new_file("app/storage/big.py", 1000)}
    )
    script = Script(*[response([tool_call("task_done", {"state": "DONE"})])] * 6)
    res = run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        principles=principles_of(repo),
        client_factory=_factory(script),
    )
    sent = json.dumps(script.requests)
    assert "x999 = 999" in sent and "diff lines omitted" not in sent
    assert state_of(res).unread == {}
