"""lens: files too large to read whole: the context ceiling, never approving unread source, and `/lens large-files` (FND-5647)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, cast

import pytest
from _lens_fixtures import *  # noqa: F403 - pytest collects the shared fixtures from here
from _lens_support import (
    BIG_DIFF,
    BIG_PATH,
    DIFF,
    PRICE,
    REPO,
    SRC_V2,
    SRC_V2_NEXT,
    FakeGitHub,
    Script,
    _factory,
    _numbered_comment,
    _review_script,
    _ws,
    cfg_for,
    decide,
    decode_state,
    fake_github,
    response,
    state_of,
    tool_call,
)
from lens import agent as agent_mod
from lens import approve as approve_mod
from lens import findings as findings_mod
from lens import review as review_mod
from lens.event import (
    LENS_USAGE,
)
from lens.findings import PRState
from lens.github import GitHub
from lens.identity import IDENTITY, LAYOUT
from lens.review import (
    run,
)
from lens.rules import RuleSet, load_rules
from reviewer_core import select as select_mod
from reviewer_core.bundle import group
from reviewer_core.diff import (
    parse_unified_diff,
)
from reviewer_core.llm import (
    Client,
    Ledger,
)

# ---- a bundle the context ceiling stops early is a shallow review (FND-5316) ------------------


def test_a_bundle_the_context_ceiling_stops_before_turn_4_is_shallow(repo: Path):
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
    res = agent_mod.review_bundle(client, ws, bundle, RuleSet([], {}), {}, [], lim)
    assert (res.ceiling_turn, res.shallow) == (1, True)
    assert not agent_mod.BundleResult("b", ceiling_turn=4).shallow


def test_a_shallow_bundle_makes_the_review_incomplete_and_retries_its_files(repo: Path):
    gh = fake_github()
    cfg = cfg_for(repo)
    cfg.limits.context_limit_tokens = 10
    cfg.limits.plan = 0
    script = Script(response([tool_call("task_done", {"state": "DONE"})]))
    res = run(
        gh=cast(Any, gh),
        number=1,
        root=repo,
        cfg=cfg,
        rules=RuleSet([], {}),
        client_factory=_factory(script),
    )
    body = gh.comments[0]["body"]
    assert "was reviewed shallowly: it reached the context ceiling at turn 1" in body
    assert gh.statuses[-1]["state"] == "error"
    assert res.state is not None and state_of(res).reviewed_head == ""


# ---- source too large to read is never approved (FND-5647) ------------------------------------------------------------
SMALL_BIG_DIFF = (
    f"diff --git a/{BIG_PATH} b/{BIG_PATH}\n"
    f"new file mode 100644\n--- /dev/null\n+++ b/{BIG_PATH}\n"
    "@@ -0,0 +1,2 @@\n+def big():\n+    return 1\n"
)


def _clean_script() -> Script:
    return Script(response([tool_call("task_done", {"state": "DONE"})]))


def _big_pr() -> FakeGitHub:
    gh = fake_github(diffs={("b0", "h1"): DIFF + BIG_DIFF})
    gh.files[(BIG_PATH, "h1")] = "".join(f"    x{i} = {i}\n" for i in range(1600))
    return gh


def test_a_file_too_large_to_read_withdraws_the_approval(repo: Path):
    """The FND-5647 probe: a new 1,600-line source file is never sent to the model,
    and the model finds nothing in the rest. Nobody read that file, so the
    status is not green and the approval is withdrawn, saying a person must."""
    gh = _big_pr()
    res = run(
        gh=cast(GitHub, gh),
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        rules=RuleSet([], {}),
        client_factory=_factory(_clean_script()),
    )
    assert (BIG_PATH, "over 1500 changed lines") in res.skipped_files
    st = decode_state(gh.comments[0]["body"])
    assert st.unread == {BIG_PATH: "over 1500 changed lines"}
    assert st.open_findings() == [] and st.reviewed_head == "h1"
    assert approve_mod.decision_for(res) == {"action": "withdraw", "head": "h1"}
    status = gh.statuses[-1]
    assert status["state"] == "error" and status["state"] != "success"
    assert "not read, needs a human code owner" in status["description"]
    body = gh.comments[0]["body"]
    assert "Review incomplete" in body and review_mod.UNREAD_HINT in body
    assert "Comment `/lens` to retry" not in body  # a retry reads the same file
    assert st.pending_files == []  # nothing a retry could fix
    assert st.history[-1]["incomplete"] is True


def test_a_file_too_large_to_read_stays_unread_until_a_round_reads_it(repo: Path):
    """Not after the last finding is dismissed, not on a later round that does
    not touch the file: only a round that reads it clears it."""
    gh = _big_pr()
    rules = load_rules(repo / ".github" / "lens")
    run(
        gh=cast(GitHub, gh),
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        rules=rules,
        client_factory=_factory(_review_script()),
    )
    st = decode_state(gh.comments[0]["body"])
    assert BIG_PATH in st.unread

    # Dismissing the only finding does not make it ready.
    res = review_mod.dismiss(
        cast(GitHub, gh),
        1,
        [st.findings[0].id],
        "accepted",
        actor="reviewer",
        pr_author="author",
    )
    assert res.action == "dismissed"
    assert gh.statuses[-1]["state"] == "error"
    assert approve_mod.decision_for(res)["action"] == "withdraw"

    # A later round that does not touch the file still cannot read it.
    gh.head = "h2"
    gh.diffs[("h1", "h2")] = DIFF
    gh.diffs[("b0", "h2")] = DIFF + BIG_DIFF
    gh.files[("application_sdk/storage/fetch.py", "h2")] = SRC_V2_NEXT
    gh.files[(BIG_PATH, "h2")] = gh.files[(BIG_PATH, "h1")]
    res = run(
        gh=cast(GitHub, gh),
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        rules=rules,
        client_factory=_factory(_clean_script()),
    )
    assert res.mode == "incremental"
    assert res.state is not None and BIG_PATH in state_of(res).unread
    assert gh.statuses[-1]["state"] == "error"
    assert approve_mod.decision_for(res)["action"] == "withdraw"

    # Once the file can be read, it is: whole, not only the new commits' slice.
    gh.head = "h3"
    gh.diffs[("h2", "h3")] = SMALL_BIG_DIFF
    gh.diffs[("b0", "h3")] = DIFF + SMALL_BIG_DIFF
    gh.files[("application_sdk/storage/fetch.py", "h3")] = SRC_V2_NEXT
    gh.files[(BIG_PATH, "h3")] = "def big():\n    return 1\n"
    script = _clean_script()
    res = run(
        gh=cast(GitHub, gh),
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        rules=rules,
        client_factory=_factory(script),
    )
    assert res.state is not None and state_of(res).unread == {}
    assert any("def big():" in json.dumps(r["messages"]) for r in script.requests)
    assert gh.statuses[-1]["state"] == "success"
    assert approve_mod.decision_for(res)["action"] == "approve"


def test_only_source_too_large_to_read_counts_as_unread():
    assert review_mod.unread_skips(
        [
            ("uv.lock", "excluded by pattern"),
            ("a.png", "binary"),
            (".env", "may hold secrets: not sent to the model"),
            ("old.py", "deleted, 2000 lines: too large to line-review"),
            ("tests/test_x.py", "deletion only"),
            ("b.py", "bundle cap (lowest-risk code, after re-packing)"),
            ("big.py", "over 1500 changed lines"),
        ]
    ) == [
        ("old.py", "deleted, 2000 lines: too large to line-review"),
        ("b.py", "bundle cap (lowest-risk code, after re-packing)"),
        ("big.py", "over 1500 changed lines"),
    ]
    st = PRState(
        reviewed_head="h1", round=1, unread={"big.py": "over 1500 changed lines"}
    )
    res = review_mod.RunResult("dismissed", state=st)
    assert approve_mod.decision_for(res)["action"] == "withdraw"
    got, why = review_mod.verdict_status(res)
    assert got == "error" and "`big.py`" in why
    # The state round-trips through its hidden comment block.
    back = decode_state(st.encode())
    assert back.unread == st.unread


# ---- `/lens large-files`: the strictly opt-in way to read a file over the limit ----


@pytest.mark.parametrize(
    ("body", "force", "verify_budget", "large_files"),
    [
        ("/lens", False, False, False),
        ("/lens force", True, False, False),
        ("/lens large-files", False, False, True),
        ("/lens force large-files", True, False, True),
        ("/lens force verify-budget large-files", True, True, True),
        ("/lens\nlarge-files", False, False, False),  # a note below is not an option
    ],
)
def test_large_files_is_only_ever_opted_into(body, force, verify_budget, large_files):
    d = decide("issue_comment", _numbered_comment(body), REPO)
    assert d.run
    assert (d.force, d.verify_budget, d.large_files) == (
        force,
        verify_budget,
        large_files,
    )
    assert "[large-files]" in LENS_USAGE


def test_large_files_reads_the_file_left_unread_and_only_that(repo: Path):
    """The default run leaves a 1,600-line file unread and names the opt-in. The
    opt-in on the same head reads that file alone, in parts, and nothing else."""
    gh = _big_pr()
    run(
        gh=cast(GitHub, gh),
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        rules=RuleSet([], {}),
        client_factory=_factory(_clean_script()),
    )
    assert "comment `/lens large-files`" in gh.comments[0]["body"]
    assert gh.statuses[-1]["state"] == "error"

    script = Script(*[response([tool_call("task_done", {"state": "DONE"})])] * 4)
    res = run(
        gh=cast(GitHub, gh),
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        rules=RuleSet([], {}),
        client_factory=_factory(script),
        large_files=True,
    )
    assert res.mode == "retry"
    sent = json.dumps(script.requests)
    assert "x1599 = 1599" in sent  # the large file was read, to its last line
    assert "data.decode()" not in sent  # the already-reviewed file was not redone
    assert res.state is not None and state_of(res).unread == {}
    assert gh.statuses[-1]["state"] == "success"
    assert approve_mod.decision_for(res)["action"] == "approve"


def test_large_files_is_bounded_and_not_offered_past_its_ceiling(repo: Path):
    lines = select_mod.LARGE_FILES_MAX_CHANGED_LINES + 100
    huge = (
        f"diff --git a/{BIG_PATH} b/{BIG_PATH}\n"
        f"new file mode 100644\n--- /dev/null\n+++ b/{BIG_PATH}\n"
        f"@@ -0,0 +1,{lines} @@\n" + "".join(f"+    x{i} = {i}\n" for i in range(lines))
    )
    gh = fake_github(diffs={("b0", "h1"): DIFF + huge})
    res = run(
        gh=cast(GitHub, gh),
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        rules=RuleSet([], {}),
        client_factory=_factory(_clean_script()),
        large_files=True,
    )
    assert res.state is not None
    assert state_of(res).unread == {BIG_PATH: "over 6000 changed lines"}
    assert gh.statuses[-1]["state"] == "error"
    assert approve_mod.decision_for(res)["action"] == "withdraw"
    assert "large-files`" not in gh.comments[0]["body"]  # it could not help


def test_a_default_run_does_not_offer_large_files_past_its_ceiling(repo: Path):
    """A file already past the opt-in ceiling is named as over it on a plain
    run too, so the summary does not offer an opt-in that would skip it again."""
    lines = select_mod.LARGE_FILES_MAX_CHANGED_LINES + 1
    huge = (
        f"diff --git a/{BIG_PATH} b/{BIG_PATH}\n"
        f"new file mode 100644\n--- /dev/null\n+++ b/{BIG_PATH}\n"
        f"@@ -0,0 +1,{lines} @@\n" + "".join(f"+    x{i} = {i}\n" for i in range(lines))
    )
    gh = fake_github(diffs={("b0", "h1"): DIFF + huge})
    res = run(
        gh=cast(GitHub, gh),
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        rules=RuleSet([], {}),
        client_factory=_factory(_clean_script()),
    )
    assert state_of(res).unread == {BIG_PATH: "over 6000 changed lines"}
    assert gh.statuses[-1]["state"] == "error"
    assert "large-files`" not in gh.comments[0]["body"]


def test_a_file_past_the_bundle_cap_is_unread_and_withdraws_the_approval():
    st = PRState(
        reviewed_head="h1",
        round=1,
        unread=dict(
            review_mod.unread_skips(
                [("b.py", "bundle cap (lowest-risk code, after re-packing)")]
            )
        ),
    )
    res = review_mod.RunResult("reviewed", state=st)
    assert approve_mod.decision_for(res)["action"] == "withdraw"
    assert review_mod.verdict_status(res)[0] == "error"


# ---- a file too long for a shared bundle is shown whole, never cut at 600 lines ----


def test_a_long_file_gets_a_bundle_of_its_own_and_is_shown_whole():
    """A file over the 600 lines a shared bundle shows was cut there, the rest
    "omitted" while the file counted as read. Now it is a bundle of its own,
    rendered whole; files that fit still share one bundle, capped as before."""
    long = "".join(f"+    x{i} = {i}\n" for i in range(1000))
    diff = (
        f"diff --git a/{BIG_PATH} b/{BIG_PATH}\n"
        f"new file mode 100644\n--- /dev/null\n+++ b/{BIG_PATH}\n"
        f"@@ -0,0 +1,1000 @@\n{long}"
    )
    files = parse_unified_diff(DIFF + diff)
    bundles = group(files, LAYOUT)
    assert [(b.label, b.paths, b.whole) for b in bundles] == [
        ("change", ["application_sdk/storage/fetch.py"], False),
        (f"whole/{BIG_PATH}", [BIG_PATH], True),
    ]
    shown = bundles[1].render(bundles[1].files[0])
    assert "x999 = 999" in shown and "omitted" not in shown
    # The same file in a shared bundle would have been cut.
    assert "omitted" in review_mod.Bundle("x", list(files)).render(bundles[1].files[0])


def test_a_default_run_sends_a_long_file_whole(repo: Path):
    long = "".join(f"+    x{i} = {i}\n" for i in range(1000))
    gh = fake_github(
        diffs={
            ("b0", "h1"): DIFF + f"diff --git a/{BIG_PATH} b/{BIG_PATH}\n"
            f"new file mode 100644\n--- /dev/null\n+++ b/{BIG_PATH}\n"
            f"@@ -0,0 +1,1000 @@\n{long}"
        }
    )
    script = Script(*[response([tool_call("task_done", {"state": "DONE"})])] * 6)
    res = run(
        gh=cast(GitHub, gh),
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        rules=RuleSet([], {}),
        client_factory=_factory(script),
    )
    sent = json.dumps(script.requests)
    assert "x999 = 999" in sent and "diff lines omitted" not in sent
    assert res.state is not None and state_of(res).unread == {}


# ---- FND-5647 round 2: lens's review of the fix --------------------------------------


def _all_down(body):
    return 503, {}, "upstream down"


def test_a_failed_large_files_retry_leaves_the_file_unread(repo: Path):
    """F-89215b: the opt-in selects the unread file, so it is not skipped; if its
    bundle then fails, the file was still not read. It stays unread (never
    green, never approved), and the next `/lens large-files` retries it."""
    gh = _big_pr()
    run(
        gh=cast(GitHub, gh),
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        rules=RuleSet([], {}),
        client_factory=_factory(_clean_script()),
    )
    res = run(
        gh=cast(GitHub, gh),
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        rules=RuleSet([], {}),
        client_factory=_factory(Script(*([_all_down] * 20))),
        large_files=True,
    )
    assert res.mode == "retry" and res.incomplete
    assert res.state is not None
    assert state_of(res).unread == {BIG_PATH: "over 1500 changed lines"}
    assert gh.statuses[-1]["state"] == "error"
    assert approve_mod.decision_for(res)["action"] == "withdraw"
    # Still unread on the stored state, so a dismissal cannot turn it green.
    st = decode_state(gh.comments[0]["body"])
    assert BIG_PATH in st.unread
    again = run(
        gh=cast(GitHub, gh),
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        rules=RuleSet([], {}),
        client_factory=_factory(
            Script(*[response([tool_call("task_done", {"state": "DONE"})])] * 4)
        ),
        large_files=True,
    )
    assert again.mode == "retry"
    assert again.state is not None and state_of(again).unread == {}
    assert gh.statuses[-1]["state"] == "success"


def test_an_unread_file_renamed_with_no_change_stays_unread(repo: Path):
    """F-3e0115: renamed on the next head with no changed line, the range diff
    is a hunk-less rename. Matched by path alone it was dropped, and the unread
    marker with it. It is carried under its new name."""
    gh = _big_pr()
    rules = RuleSet([], {})
    run(
        gh=cast(GitHub, gh),
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        rules=rules,
        client_factory=_factory(_clean_script()),
    )
    moved = "application_sdk/storage/moved.py"
    gh.head = "h2"
    gh.diffs[("h1", "h2")] = (
        f"diff --git a/{BIG_PATH} b/{moved}\nsimilarity index 100%\n"
        f"rename from {BIG_PATH}\nrename to {moved}\n"
    )
    gh.diffs[("b0", "h2")] = DIFF + BIG_DIFF.replace(BIG_PATH, moved)
    gh.files[(moved, "h2")] = gh.files[(BIG_PATH, "h1")]
    gh.files[("application_sdk/storage/fetch.py", "h2")] = SRC_V2
    res = run(
        gh=cast(GitHub, gh),
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        rules=rules,
        client_factory=_factory(_clean_script()),
    )
    assert res.mode == "incremental"
    assert res.state is not None
    assert state_of(res).unread == {moved: "over 1500 changed lines"}
    assert gh.statuses[-1]["state"] == "error"
    assert approve_mod.decision_for(res)["action"] == "withdraw"


def test_a_state_stored_before_unread_existed_still_decodes():
    """F-4d86f3: PR comments written before this change carry no `unread`."""
    import base64  # noqa: PLC0415
    import zlib  # noqa: PLC0415
    from dataclasses import asdict  # noqa: PLC0415

    data = asdict(PRState(reviewed_head="h1", round=2, pending_files=["a.py"]))
    del data["unread"]
    raw = base64.b64encode(zlib.compress(json.dumps(data).encode(), 9)).decode()
    st = decode_state(f"<!-- {findings_mod.STATE_MARKER}:{raw} -->")
    assert st.unread == {}
    assert (st.reviewed_head, st.round, st.pending_files) == ("h1", 2, ["a.py"])


def test_a_deleted_file_too_large_to_read_is_unread_and_offers_large_files():
    """F-9f07d6: a large deleted source file was skipped and passed as read,
    though the removed lines may be a guard or a check nobody saw."""
    reason = "deleted, 2000 lines: too large to line-review"
    st = PRState(
        reviewed_head="h1",
        round=1,
        unread=dict(review_mod.unread_skips([("old.py", reason)])),
    )
    res = review_mod.RunResult("reviewed", state=st)
    assert st.unread == {"old.py": reason}
    assert approve_mod.decision_for(res)["action"] == "withdraw"
    assert "comment `/lens large-files`" in review_mod.render_summary(res)
    st.unread = {"old.py": "deleted, 6001 lines: too large to line-review"}
    assert "large-files`" not in review_mod.render_summary(res)  # past the ceiling


def test_an_unanswered_large_files_retry_leaves_the_file_unread(repo: Path):
    """F-b0a19c: the opt-in selects the unread file; if the model then answers in
    prose and never calls a tool (`empty_turns`), nothing shows it read the
    file. It stays unread: never green, never approved."""
    gh = _big_pr()
    run(
        gh=cast(GitHub, gh),
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        rules=RuleSet([], {}),
        client_factory=_factory(_clean_script()),
    )
    prose = Script(*[response(content="looks fine to me")] * 10)
    res = run(
        gh=cast(GitHub, gh),
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        rules=RuleSet([], {}),
        client_factory=_factory(prose),
        large_files=True,
    )
    assert res.mode == "retry"
    assert [b.stop for b in res.bundles] == ["empty_turns"]
    assert res.state is not None
    assert state_of(res).unread == {BIG_PATH: "over 1500 changed lines"}
    assert gh.statuses[-1]["state"] == "error"
    assert approve_mod.decision_for(res)["action"] == "withdraw"
