"""lens: the review loop and what the reviewer is shown."""

from __future__ import annotations

import json
from pathlib import Path
from typing import cast

import pytest
from _lens_fixtures import *  # noqa: F403 - pytest collects the shared fixtures from here
from _lens_support import (
    COMMENT,
    OFF_DIFF,
    PRICE,
    FakeGitHub,
    Script,
    _factory,
    _review_script,
    _round_two_elsewhere,
    _ws,
    cfg_for,
    fake_github,
    response,
    state_of,
    tool_call,
)
from lens import agent as agent_mod
from lens import approve as approve_mod
from lens import review as review_mod
from lens.config import load_config
from lens.findings import Finding, PRState
from lens.github import GitHub
from lens.identity import IDENTITY, LAYOUT
from lens.review import (
    SUMMARY_MARKER,
    RunResult,
    render_summary,
    run,
)
from lens.rules import RuleSet, load_rules
from lens.tools import (
    Workspace,
)
from reviewer_core import context as lens_context
from reviewer_core import select as select_mod
from reviewer_core.bundle import group
from reviewer_core.diff import (
    parse_unified_diff,
)
from reviewer_core.holistic import build_input
from reviewer_core.index import build_index
from reviewer_core.llm import (
    Client,
    Ledger,
)

# ---- context: what the reviewer is shown (the #3987 audit) ---------------------------------------------------

LOGGER_V1 = """\
class SafeLogger:
    def _log(self, level, message, **kwargs):
        try:
            ctx = probe()
        except Exception:
            self._backend().debug("probe failed", exc_info=True)
        pad_a = 1
        pad_b = 2
        pad_c = 3
        pad_d = 4
        pad_e = 5
        pad_f = 6
        pad_g = 7
        pad_h = 8
        pad_i = 9
        pad_j = 10
        getattr(self._backend(), level)(message, **kwargs)

    def info(self, message, **kwargs):
        self._log("info", message, **kwargs)

    def error(self, message, **kwargs):
        self._log("error", message, **kwargs)
"""

LOGGER_V2 = LOGGER_V1.replace(
    "        getattr(self._backend(), level)(message, **kwargs)\n",
    '        exc_info = kwargs.pop("exc_info", False)\n'
    "        getattr(self._backend().opt(exception=exc_info), level)(message)\n",
)

LOGGER_DIFF = (
    "diff --git a/application_sdk/app/safelog.py b/application_sdk/app/safelog.py\n"
    "--- a/application_sdk/app/safelog.py\n+++ b/application_sdk/app/safelog.py\n"
    "@@ -17,1 +17,2 @@\n"
    "-        getattr(self._backend(), level)(message, **kwargs)\n"
    '+        exc_info = kwargs.pop("exc_info", False)\n'
    "+        getattr(self._backend().opt(exception=exc_info), level)(message)\n"
)


@pytest.fixture
def logger_repo(repo: Path) -> Path:
    app = repo / "application_sdk" / "app"
    app.mkdir(parents=True, exist_ok=True)
    (app / "safelog.py").write_text(LOGGER_V1)
    (app / "adaptor.py").write_text(
        'class PatternAdapter:\n    """The adapter the PR says it copies."""\n'
        "    def process(self, msg, kwargs):\n        return msg, kwargs\n"
    )
    (repo / "application_sdk" / "storage" / "user.py").write_text(
        "from application_sdk.app.safelog import SafeLogger\n\n"
        'def upload(log):\n    log.info("uploading {name}", name="x")\n'
    )
    (repo / "tests" / "integration").mkdir(parents=True, exist_ok=True)
    (repo / "tests" / "integration" / "test_a_int.py").write_text(
        "from application_sdk.app.safelog import SafeLogger\n"
    )
    (repo / "tests" / "unit" / "app").mkdir(parents=True, exist_ok=True)
    (repo / "tests" / "unit" / "app" / "test_safelog.py").write_text(
        "from application_sdk.app.safelog import SafeLogger\n\ndef test_log():\n    SafeLogger()._log\n"
    )
    return repo


def _logger_ws(root: Path) -> tuple[Workspace, list]:
    files = parse_unified_diff(LOGGER_DIFF)
    head = {"application_sdk/app/safelog.py": LOGGER_V2}
    ws = Workspace(
        root=root,
        head_text=head,
        diffs={f.path: f for f in files},
        index=build_index(root, overrides=head),
    )
    return ws, files


def test_the_whole_changed_function_is_shown_with_changed_lines_marked(
    logger_repo: Path,
):
    ws, files = _logger_ws(logger_repo)
    block = lens_context.build(ws, files, "", LAYOUT)
    fn = block.split("<changed_functions>", 1)[1]
    # The leftover same-pattern line (unchanged, outside the hunk) is now in view...
    assert 'self._backend().debug("probe failed", exc_info=True)' in fn
    # ...and the changed lines are marked.
    assert '+         exc_info = kwargs.pop("exc_info", False)' in fn


def test_calls_are_followed_through_thin_wrappers_and_flag_the_public_api(
    logger_repo: Path,
):
    ws, files = _logger_ws(logger_repo)
    block = lens_context.build(ws, files, "", LAYOUT)
    assert "via info/error" in block
    assert (
        'application_sdk/storage/user.py:4  log.info("uploading {name}", name="x")'
        in block
    )
    [api] = [ln for ln in block.splitlines() if "PUBLIC API" in ln]
    assert api.startswith("  ⚠ PUBLIC API behaviour change: info/error (via _log)")
    assert "Consumers in other repositories were NOT checked" in api


def test_tests_are_ranked_unit_before_integration(logger_repo: Path):
    ws, files = _logger_ws(logger_repo)
    fd = files[0]
    ranked = lens_context.ranked_tests(ws, fd, ["_log"])
    assert ranked.index("tests/unit/app/test_safelog.py") < ranked.index(
        "tests/integration/test_a_int.py"
    )


def test_code_the_pr_says_it_follows_is_included(logger_repo: Path):
    ws, files = _logger_ws(logger_repo)
    block = lens_context.build(
        ws, files, "This matches the existing PatternAdapter behaviour.", LAYOUT
    )
    assert (
        '<pattern name="PatternAdapter" path="application_sdk/app/adaptor.py"' in block
    )
    assert "def process(self, msg, kwargs)" in block


def test_an_incomplete_fix_on_unchanged_code_is_a_capped_low_suggestion(
    logger_repo: Path,
):
    ws, files = _logger_ws(logger_repo)
    bundle = group(files, LAYOUT)[0]
    leftover = {
        "path": "application_sdk/app/safelog.py",
        "existing_code": '            self._backend().debug("probe failed", exc_info=True)',
        "severity": "high",
        "category": "bug",
        "title": "exc_info still passed straight through",
        "content": "The same bug class this PR fixes remains on the probe-failure path: the traceback is lost.",
    }
    f = agent_mod.place(ws, bundle, leftover)
    assert (
        f and f.scope == "unchanged" and f.line == 0 and f.head_line == 6
    )  # summary-only, points at the line
    more = [
        agent_mod.place(
            ws,
            bundle,
            dict(leftover, title=f"x{i}", existing_code="        pad_a = 1"),
        )
        for i in range(3)
    ]
    assert None not in more
    kept, notes = agent_mod.calibrate(
        [f, *[m for m in more if m is not None]],
        agent_mod.AgentLimits(max_unchanged=2),
    )
    assert kept[0].severity == "low" and any("unchanged code" in n for n in notes)
    assert sum(1 for k in kept if k.scope == "unchanged") <= 2


def test_test_only_findings_are_capped_at_low_unless_security():
    lim = agent_mod.AgentLimits()
    a = Finding(
        "tests/unit/x/test_y.py", 3, "medium", "test", "fixture leaks", "b", "e1"
    )
    b = Finding(
        "tests/unit/x/test_y.py",
        4,
        "critical",
        "security",
        "real token in fixture",
        "b",
        "e2",
    )
    kept, _ = agent_mod.calibrate([a, b], lim)
    assert [k.severity for k in kept] == ["low", "critical"]


def test_the_approach_check_is_told_about_public_api_changes(logger_repo: Path):
    ws, files = _logger_ws(logger_repo)
    text = build_input(
        ws, files, {"title": "t", "body": "b"}, max_input_tokens=6000, layout=LAYOUT
    )
    assert "<public_api>" in text and "info/error (via _log)" in text


# ---- the review loop: re-check, threads, spirals, config changes, the description --------------------------------


def _round_two_with_exclude(
    repo: Path, exclude: list[str]
) -> tuple[str, RunResult, PRState]:
    """Round one raises a finding in fetch.py; round two runs with `exclude`."""
    gh = fake_github()
    rules = load_rules(repo / ".github" / "lens")
    first = run(
        gh=cast(GitHub, gh),
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        rules=rules,
        client_factory=_factory(_review_script()),
    )
    assert first.state is not None
    fid = state_of(first).findings[0].id
    _round_two_elsewhere(gh)
    cfg = cfg_for(repo)
    cfg.exclude = exclude
    second = run(
        gh=cast(GitHub, gh),
        number=1,
        root=repo,
        cfg=cfg,
        rules=rules,
        client_factory=_factory(
            Script(response([tool_call("verdicts", {"items": []})]))
        ),
    )
    assert second.state is not None
    return fid, second, second.state


def test_a_finding_in_a_file_now_excluded_is_closed(repo: Path):
    """PR #5096 F-8f8879: a finding raised before its file was excluded. Every
    diff verify sees drops an excluded file's, so verify could never judge it
    fixed, and a blocking one would hold the PR for good."""
    fid, second, state = _round_two_with_exclude(repo, ["application_sdk/storage/*.py"])
    [f] = [x for x in state.findings if x.id == fid]
    assert (f.status, f.fixed_by, f.fixed_round) == ("fixed", "excluded", 2)
    assert fid in second.resolved_free
    assert state.open_findings() == []
    assert "closed: its file is now excluded from review" in render_summary(second)


def test_a_finding_in_a_file_still_reviewed_stays_open(repo: Path):
    fid, _, state = _round_two_with_exclude(repo, ["application_sdk/common/**"])
    assert [f.id for f in state.open_findings()] == [fid]


def _rerun_unchanged_head(
    repo: Path, exclude: list[str], *, round_cap: int | None = None
) -> tuple[str, FakeGitHub, Script, RunResult]:
    """Round one raises a finding in fetch.py at h1; a plain `/lens` then runs
    again on the SAME head (the skip path) with `exclude` in the config."""
    gh = fake_github()
    rules = load_rules(repo / ".github" / "lens")
    first = run(
        gh=cast(GitHub, gh),
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        rules=rules,
        client_factory=_factory(_review_script()),
    )
    assert first.state is not None
    fid = state_of(first).findings[0].id
    cfg = cfg_for(repo)
    cfg.exclude = exclude
    if round_cap is not None:
        cfg.max_rounds = round_cap
    script = Script()
    again = run(
        gh=cast(GitHub, gh),
        number=1,
        root=repo,
        cfg=cfg,
        rules=rules,
        client_factory=_factory(script),
    )
    return fid, gh, script, again


@pytest.mark.parametrize("round_cap", [None, 1], ids=["unchanged-head", "round-cap"])
def test_a_plain_rerun_with_nothing_new_closes_a_finding_in_a_now_excluded_file(
    repo: Path, round_cap: int | None
):
    """lens F-dd33b2: an already-reviewed PR (#5096) re-asked with `/lens` on the
    same head, or past the round cap, returns before any review. The closure
    must happen there too, or the finding still blocks the PR."""
    fid, gh, script, again = _rerun_unchanged_head(
        repo, ["application_sdk/storage/*.py"], round_cap=round_cap
    )
    assert again.action == "dismissed" and again.mode == "excluded"
    assert again.state is not None and state_of(again).open_findings() == []
    assert script.requests == [] and script.approach_requests == []  # no model call
    summary = next(c["body"] for c in gh.comments if SUMMARY_MARKER in c["body"])
    assert "closed: its file is now excluded from review" in summary
    assert f"closure after round 1 · {fid}" in gh.posted[-1]
    assert gh.statuses[-1]["state"] == "success"
    assert approve_mod.decision_for(again)["action"] == "approve"


def test_a_plain_rerun_with_nothing_excluded_still_skips(repo: Path):
    fid, _, script, again = _rerun_unchanged_head(repo, ["application_sdk/common/**"])
    assert again.action == "skipped"
    assert again.state is not None
    assert [f.id for f in state_of(again).open_findings()] == [fid]
    assert script.requests == []


def test_generated_baselines_are_excluded_from_review():
    """Their consistency is proven by check_pyright_baseline.py,
    check_ann401_baseline.py and check_complexity_baseline.py on every PR; a line
    review of their counts after a base merge sees a totals line move without the
    per-file counts that moved it."""
    cfg = load_config(Path(__file__).resolve().parents[2] / "lens")
    patterns = review_mod.exclude_patterns(cfg)
    for path in (
        ".github/scripts/pyright_baseline.json",
        ".github/scripts/ann401_baseline.json",
        ".github/scripts/complexity_baseline.json",
    ):
        assert select_mod.excluded(path, patterns), path
    assert not select_mod.excluded(
        ".github/scripts/check_pyright_baseline.py", patterns
    )


def test_a_fix_in_another_file_is_still_rechecked(repo: Path):
    """A finding was re-checked only when its own file changed, so a fix landing in the
    code that feeds it (a data file's finding fixed in the reader) was never seen."""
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
    assert res.resolved_verified == [fid]
    verify = next(r for r in script.requests if "<changes_this_round>" in json.dumps(r))
    sent = json.dumps(verify)
    assert (
        f'finding id=\\"{fid}\\"' in sent
        and "application_sdk/storage/helper.py" in sent
    )
    assert "quoted_when_raised" in sent


def test_the_recheck_finds_the_quoted_code_where_it_is_now():
    """Stored line numbers drift as commits land; the quote identifies the site."""
    f = Finding(
        "a.py", 2, "high", "bug", "t", "b", "    return data.decode()", head_line=2
    )
    now = "import x\n\n\n\ndef fetch(client, key):\n    data = client.get(key)\n    return data.decode()\n"
    assert review_mod._current_line(cast(Workspace, None), f, now) == 7
    f.evidence = "gone()"
    assert (
        review_mod._current_line(cast(Workspace, None), f, now) == 0
    )  # no stale guess: the quote is gone


def test_a_dismissal_is_labelled_as_one(repo: Path):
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
    review_mod.dismiss(
        gh, 1, [fid], "tracked separately", actor="reviewer", pr_author="author"
    )
    assert gh.posted[-1].startswith(
        "✅ **lens · dismissal after round 1 · " + fid + " by @reviewer**"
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
    rules = load_rules(repo / ".github" / "lens")
    run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        rules=rules,
        client_factory=_factory(_review_script()),
    )
    changed = cfg_for(repo)
    changed.raw_hash = "new-cards"
    same_head = run(
        gh=gh,
        number=1,
        root=repo,
        cfg=changed,
        rules=rules,
        client_factory=_factory(Script()),
    )
    assert same_head.action == "skipped"  # the reviewed head is not re-reviewed
    _round_two_elsewhere(gh)
    nxt = run(
        gh=gh,
        number=1,
        root=repo,
        cfg=changed,
        rules=rules,
        client_factory=_factory(Script()),
    )
    assert nxt.mode == "incremental"  # new commits only, under the new config
    gh.status = "identical"  # what GitHub's compare says for the same commit
    forced = run(
        gh=gh,
        number=1,
        root=repo,
        cfg=changed,
        rules=rules,
        client_factory=_factory(Script()),
        force=True,
    )
    assert forced.action == "reviewed"


def test_the_whole_description_reaches_the_reviewer(repo: Path):
    """A declaration past the first 1,200 characters was cut, and lens asked for it."""
    ws, bundle = _ws(repo)
    body = "x" * 3000 + " DECLARED: kwargs are context fields now."
    ctx = agent_mod.build_context(
        ws, bundle, RuleSet([], {}), {"title": "t", "body": body}, []
    )
    assert "DECLARED: kwargs are context fields now." in ctx
    from lens import prompts  # noqa: PLC0415

    assert "unless <description> declares it as intended" in prompts.REVIEW_SYSTEM


# ---- review findings on the loop fixes ---------------------------------------------------------------------------


def test_verify_checks_every_open_finding_in_batches(repo: Path):
    """The re-check stopped at 20: anything past it was never re-checked."""
    ws, _ = _ws(repo)
    fs = [
        Finding(
            "application_sdk/storage/fetch.py", 1, "low", "bug", f"t{i}", "b", f"x{i}"
        )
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
    """How `/lens force` is used: after a small push (a docs commit) to get the approval
    back. It lifts the skip and round-cap rules but reviews only the new commits, so it
    is cheap and cannot reopen code an earlier round already passed."""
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
    _round_two_elsewhere(gh)  # new commits that descend from the reviewed head
    res = run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        rules=rules,
        client_factory=_factory(Script()),
        force=True,
    )
    assert res.mode == "incremental"
    assert res.mode_label == "re-review · only commits since h1"


def test_force_on_an_unchanged_head_re_reviews_the_whole_pr(repo: Path):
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
    gh.status = "identical"  # what GitHub's compare says for the same commit
    res = run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        rules=rules,
        client_factory=_factory(Script()),
        force=True,
    )
    assert res.mode == "full"
    assert res.mode_label == "re-review · full, because requested with force"


# ---- lens's review of the no-threads change -----------------------------------------------------------------------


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
        rules=load_rules(repo / ".github" / "lens"),
        client_factory=_factory(script),
    )
    low = next(f for f in state_of(first).findings if f.severity == "low")
    review_mod.dismiss(
        gh, 1, [low.id], "tracked separately", actor="reviewer", pr_author="author"
    )
    body = gh.comments[0]["body"]
    assert "https://github.com/o/r/blob/h1/application_sdk/storage/fetch.py#L4" in body


# ---- a round in which the model never answered is not approved (FND-5646) ----------------------------------------


def test_a_loop_with_no_answer_gets_one_retry_that_asks_for_the_answer(repo: Path):
    ws, bundle = _ws(repo)
    script = Script(
        response(content="looks fine"),
        response(content="still fine"),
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
        client, ws, bundle, RuleSet([], {}), {}, [], agent_mod.AgentLimits(plan=0)
    )
    assert (res.stop, res.turns, res.retried, res.unanswered) == (
        "done",
        3,
        True,
        False,
    )
    retry = script.requests[-1]
    assert retry["tool_choice"] == "required"
    assert retry["tools"] == script.requests[0]["tools"]  # the cached prefix is kept
    assert "ended without an answer" in json.dumps(retry)


def test_task_done_alone_is_an_answer_and_is_not_retried(repo: Path):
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
        client, ws, bundle, RuleSet([], {}), {}, [], agent_mod.AgentLimits(plan=0)
    )
    assert (res.stop, res.turns, res.retried, res.unanswered) == (
        "done",
        1,
        False,
        False,
    )


def test_a_text_only_model_reports_error_and_withdraws_the_approval(repo: Path):
    """The FND-5646 probe: a model that replies in prose every turn never reads
    the change. Before, the bundle ended `empty_turns` with nothing incomplete,
    the status went green and the code-owner approval was posted. Now the
    review is incomplete, the status is error, and the approval an earlier
    round posted is withdrawn."""
    gh = fake_github()
    first = run(
        gh=cast(GitHub, gh),
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        rules=RuleSet([], {}),
        client_factory=_factory(Script(response([tool_call("task_done", {})]))),
    )
    assert approve_mod.decision_for(first)["action"] == "approve"
    _round_two_elsewhere(gh)
    prose = Script(*[response(content="looks fine to me")] * 10)
    res = run(
        gh=cast(GitHub, gh),
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        rules=RuleSet([], {}),
        client_factory=_factory(prose),
    )
    assert [(b.stop, b.retried, b.unanswered) for b in res.bundles] == [
        ("empty_turns", True, True)
    ]
    assert any("got no real review" in note for note in res.incomplete)
    assert gh.statuses[-1]["state"] == "error"
    assert approve_mod.decision_for(res) == {"action": "withdraw", "head": "h1"}
    # Nothing was read, so h2 is not recorded as reviewed: the next `/lens` redoes it.
    assert state_of(res).reviewed_head == "h1"


def test_a_text_only_first_round_reports_error_and_posts_no_approval(repo: Path):
    gh = fake_github()
    prose = Script(*[response(content="looks fine to me")] * 10)
    res = run(
        gh=cast(GitHub, gh),
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        rules=RuleSet([], {}),
        client_factory=_factory(prose),
    )
    assert gh.statuses[-1]["state"] == "error"
    assert "got no real review" in gh.comments[-1]["body"]
    assert approve_mod.decision_for(res)["action"] != "approve"
    assert state_of(res).reviewed_head == ""


def test_an_unanswered_bundle_within_its_share_is_retried(repo: Path):
    """The retry is skipped only once the share is spent (F-6cecb4); with room
    left in the share it is made."""
    ws, bundle = _ws(repo)
    script = Script(
        response(content="looks fine"),
        response(content="still fine"),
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
        bundle,
        RuleSet([], {}),
        {},
        [],
        agent_mod.AgentLimits(plan=0),
        budget_usd=1.0,
    )
    assert (res.stop, res.turns, res.retried) == ("done", 3, True)


def test_the_no_review_note_says_why_no_retry_was_made():
    b = agent_mod.BundleResult("change", unanswered=True)
    bundles = group([], LAYOUT)
    assert "budget share was spent" in review_mod.no_review_note(b, bundles, "/lens")
    b.retried = True
    assert "nor one retry" in review_mod.no_review_note(b, bundles, "/lens")
