"""connector-reviewer: the skeptic pass on new blocking findings and the causal chain a finding must carry."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, cast

import pytest
from _connector_reviewer_fixtures import *  # noqa: F403 - pytest collects the shared fixtures from here
from _connector_reviewer_support import (
    COMMENT,
    SRC_V1,
    SRC_V2,
    SRC_V2_NEXT,
    Script,
    _diff_of,
    _factory,
    _review_script,
    _sent,
    _skeptic_run,
    cfg_for,
    decode_state,
    fake_github,
    principles_of,
    response,
    state_of,
    tool_call,
    upheld,
)
from connector_reviewer import agent as agent_mod
from connector_reviewer import findings as findings_mod
from connector_reviewer import prompts as prompts_mod
from connector_reviewer import report as report_mod
from connector_reviewer import review as review_mod
from connector_reviewer.config import load_config, validate
from connector_reviewer.findings import Finding, PRState
from connector_reviewer.review import (
    RunResult,
    run,
)
from connector_reviewer.tools import (
    COMMENT_ITEM,
    Workspace,
)
from reviewer_core.diff import (
    parse_unified_diff,
)
from reviewer_core.index import build_index

# ---- the skeptic pass on new blocking findings (FND-5332) -------------------------------------------


def _refuted(
    quote: str = "    data = client.get(key)",
    path: str = "app/storage/fetch.py",
    reason: str = "client.get raises KeyError | never returns None for a missing key.",
) -> Any:
    return response(
        [
            tool_call(
                "skeptic_verdict",
                {
                    "verdict": "refuted",
                    "reason": reason,
                    # A wrong line: the location recorded is where the quote is found.
                    "evidence": [{"path": path, "line": 99, "quote": quote}],
                },
            )
        ]
    )


def _two_comments(*comments: dict[str, Any]) -> Script:
    return Script(
        response(
            [
                tool_call("code_comment", {"comments": list(comments)}),
                tool_call("task_done", {"state": "DONE"}, 1),
            ]
        ),
        response([tool_call("approve_all_comments", {})]),
    )


def test_an_upheld_finding_still_blocks(repo: Path):
    script = _review_script()
    res, gh = _skeptic_run(repo, script)

    # One independent call, with the finding, its quoted code and its file, and
    # only the read-only tools plus the verdict: it cannot comment or finish a review.
    [req] = script.skeptic_requests
    sent = _sent(req)
    assert "decode() on a None result" in sent
    assert "return data.decode()" in sent
    assert "app/storage/fetch.py:4" in sent
    assert req.get("prompt_cache_key") == "connector-reviewer-skeptic"
    offered = cast(list[dict[str, Any]], req["tools"])
    fns = [cast(dict[str, Any], t.get("function") or {}) for t in offered]
    tools = {
        t.get("name") or fn.get("name") for t, fn in zip(offered, fns, strict=True)
    }
    assert tools == {
        "find_symbol",
        "search_code",
        "read_file",
        "read_diff",
        "skeptic_verdict",
    }

    [f] = state_of(res).findings
    assert f.severity == "high" and f.contested == ""
    [o] = res.skeptic
    assert (o.finding_id, o.outcome) == (f.id, "upheld")
    assert "Changes requested" in gh.comments[0]["body"]
    assert gh.statuses[-1]["state"] == "failure"
    assert "blocking" in gh.statuses[-1]["description"]
    assert "skeptic" in res.timings_ms


def test_a_refuted_finding_drops_to_medium_and_is_contested_not_deleted(
    repo: Path, tmp_path: Path
):
    script = _review_script()
    script.skeptic = [_refuted()]
    res, gh = _skeptic_run(repo, script)

    assert len(script.skeptic_requests) == 1
    st = state_of(res)
    [f] = st.findings
    assert f.status == "open" and f.severity == "medium"  # kept: a person can act on it
    assert f.contested.startswith("client.get raises KeyError")
    assert "|" not in f.contested  # the reason cannot break a table cell
    assert st.open_findings(("critical", "high")) == []
    [o] = res.skeptic
    assert o.outcome == "refuted" and o.evidence == ["app/storage/fetch.py:3"]

    body = gh.comments[0]["body"]
    assert "Changes requested" not in body
    assert "Not ready to merge" in body  # an open medium still is not green
    assert f"⚖️ contested — {f.contested}" in body
    assert "**⚖️ Contested:**" in body
    status = gh.statuses[-1]
    assert status["state"] == "failure" and "blocking" not in status["description"]
    assert decode_state(body).findings[0].contested == f.contested  # it is stored

    rep = report_mod.write(res, 1, str(tmp_path / "run.json"), None)
    assert rep["skeptic"]["counts"]["refuted"] == 1
    assert rep["skeptic"]["checks"][0]["evidence"] == ["app/storage/fetch.py:3"]
    assert "data = client.get(key)" not in (tmp_path / "run.json").read_text()


def _no_verdict_turns(n: int) -> list[Any]:
    return [response(content="thinking") for _ in range(n)]


def test_a_skeptic_whose_call_fails_keeps_the_severity(repo: Path):
    """A failed call is no check: a provider error must not unblock a real
    defect."""
    script = _review_script()
    script.skeptic = [(400, {}, "bad request")]
    res, gh = _skeptic_run(repo, script)

    [f] = state_of(res).findings
    assert f.severity == "high" and f.contested == ""
    [o] = res.skeptic
    assert o.outcome == "error"
    body = gh.comments[0]["body"]
    assert "Changes requested" in body and "contested" not in body
    assert not res.incomplete  # a skeptic failure never makes the review incomplete


@pytest.mark.parametrize(
    "replies, error",
    [
        (
            [response([tool_call("skeptic_verdict", {"verdict": "maybe"})])],
            "verdict 'maybe'",
        ),
        (_no_verdict_turns(4), "no verdict returned"),  # max_lookups + 1 turns
    ],
    ids=["bad-verdict", "no-verdict"],
)
def test_a_skeptic_that_answers_with_no_verdict_contests_the_finding(
    repo: Path, tmp_path: Path, replies: list[Any], error: str
):
    """A skeptic that ran and returned no verdict kept a finding high and
    blocking. Anything short of a confirmed chain is contested, and a check
    that ran and confirmed nothing is short of it. Only a failed call or a
    spent budget, where no check was made, keeps the severity."""
    script = _review_script()
    script.skeptic = list(replies)
    res, gh = _skeptic_run(repo, script)

    [f] = state_of(res).findings
    assert f.severity == "medium"
    assert f.contested == "the skeptic gave no verdict, so the chain is not confirmed"
    [o] = res.skeptic
    assert (o.outcome, o.error) == ("malformed", error)
    body = gh.comments[0]["body"]
    assert "Changes requested" not in body
    assert f"⚖️ contested — {f.contested}" in body
    assert not res.incomplete
    rep = report_mod.write(res, 1, str(tmp_path / "run.json"), None)
    assert rep["skeptic"]["counts"]["malformed"] == 1


@pytest.mark.parametrize(
    "replies, error",
    [
        (  # refuted, but the quote is not in the file
            [_refuted(quote="    if data is None:\n        return None")],
            "refuted without a quote found in the repository",
        ),
        (  # refuted, with no evidence at all
            [
                response(
                    [
                        tool_call(
                            "skeptic_verdict",
                            {"verdict": "refuted", "reason": "It is fine."},
                        )
                    ]
                )
            ],
            "refuted without a quote found in the repository",
        ),
        (  # not a repository file
            [_refuted(path="../../etc/passwd")],
            "refuted without a quote found in the repository",
        ),
        (  # too short to prove anything
            [_refuted(quote="return")],
            "refuted without a quote found in the repository",
        ),
        ([_refuted(reason="")], "refuted without a reason"),
        ([_refuted(reason="   \n ")], "refuted without a reason"),
    ],
    ids=[
        "quote-not-in-file",
        "no-evidence",
        "outside-repo",
        "quote-too-short",
        "empty-reason",
        "blank-reason",
    ],
)
def test_a_refutation_without_proof_is_contested_not_upheld(
    repo: Path, replies: list[Any], error: str
):
    """FND-5316: a refutation the code does not prove used to keep the finding
    blocking. The skeptic did not confirm the chain either, so it is contested."""
    script = _review_script()
    script.skeptic = list(replies)
    res, gh = _skeptic_run(repo, script)

    [f] = state_of(res).findings
    assert f.severity == "medium" and f.contested
    [o] = res.skeptic
    assert (o.outcome, o.error) == ("contested", error)
    assert "Changes requested" not in gh.comments[0]["body"]


def test_a_skeptic_that_cannot_reserve_its_call_keeps_the_severity(repo: Path):
    cfg = cfg_for(repo)
    # One call's worst case is now past the skeptic's whole share: it is never sent.
    cfg.skeptic.max_tokens = 100_000
    script = _review_script()
    script.skeptic = [_refuted()]
    res, _ = _skeptic_run(repo, script, cfg)

    assert script.skeptic_requests == []
    [f] = state_of(res).findings
    assert f.severity == "high" and f.contested == ""
    [o] = res.skeptic
    assert o.outcome == "budget"


def test_the_skeptic_spends_its_own_share_and_is_booked(repo: Path):
    res, _ = _skeptic_run(repo, _review_script())
    st = state_of(res)
    assert st.ledger["by_stage"]["skeptic"] > 0
    assert st.history[-1]["calls"] == 4  # review, reflect, approach, skeptic


def test_the_skeptic_can_be_turned_off(repo: Path):
    cfg = cfg_for(repo)
    cfg.skeptic.enabled = False
    script = _review_script()
    script.skeptic = [_refuted()]
    res, gh = _skeptic_run(repo, script, cfg)

    assert script.skeptic_requests == [] and res.skeptic == []
    assert state_of(res).findings[0].severity == "high"
    assert "Changes requested" in gh.comments[0]["body"]


def test_only_new_critical_and_high_findings_are_checked(repo: Path):
    medium = dict(
        COMMENT,
        existing_code="    data = client.get(key)",
        severity="medium",
        title="a medium finding",
    )
    script = _two_comments(COMMENT, medium)
    res, _ = _skeptic_run(repo, script)

    assert sorted(f.severity for f in state_of(res).findings) == ["high", "medium"]
    [req] = script.skeptic_requests
    assert "decode() on a None result" in _sent(req)
    assert "a medium finding" not in _sent(req)
    assert [o.severity for o in res.skeptic] == ["high"]


def test_a_round_with_only_low_findings_makes_no_skeptic_call(repo: Path):
    script = _two_comments(dict(COMMENT, severity="low"))
    res, _ = _skeptic_run(repo, script)
    assert state_of(res).findings and script.skeptic_requests == []
    assert res.skeptic == []


def test_findings_carried_over_from_an_earlier_round_are_never_re_checked(repo: Path):
    gh = fake_github()
    principles = principles_of(repo)
    first = _review_script()
    run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        principles=principles,
        client_factory=_factory(first),
    )
    assert len(first.skeptic_requests) == 1
    old_id = decode_state(gh.comments[0]["body"]).findings[0].id

    gh.head = "h2"
    gh.diffs[("h1", "h2")] = gh.diffs[("b0", "h1")]
    gh.diffs[("b0", "h2")] = gh.diffs[("b0", "h1")]
    gh.files[("app/storage/fetch.py", "h2")] = SRC_V2_NEXT
    new_high = dict(
        COMMENT,
        existing_code="    data = client.get(key)",
        title="a new high finding",
    )
    second = Script(
        response([tool_call("verdicts", {"items": []})]),  # verify: still open
        response(
            [
                # The round-1 finding raised again (a known id), and a new one.
                tool_call("code_comment", {"comments": [COMMENT, new_high]}),
                tool_call("task_done", {"state": "DONE"}, 1),
            ]
        ),
        response([tool_call("approve_all_comments", {})]),
    )
    second.skeptic = [_refuted(reason="refuted"), _refuted(reason="refuted")]
    res = run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        principles=principles,
        client_factory=_factory(second),
    )
    [req] = second.skeptic_requests
    assert "a new high finding" in _sent(req)
    assert old_id not in [o.finding_id for o in res.skeptic]
    by_id = {f.id: f for f in state_of(res).findings}
    assert by_id[old_id].severity == "high" and by_id[old_id].contested == ""


def test_checks_past_the_per_round_cap_keep_their_severity(repo: Path):
    cfg = cfg_for(repo)
    cfg.skeptic.max_findings = 1
    second = dict(
        COMMENT, existing_code="    data = client.get(key)", title="second high"
    )
    script = _two_comments(COMMENT, second)
    script.skeptic = [_refuted()]
    res, _ = _skeptic_run(repo, script, cfg)

    assert len(script.skeptic_requests) == 1
    assert sorted(o.outcome for o in res.skeptic) == ["refuted", "skipped"]
    ids = {o.outcome: o.finding_id for o in res.skeptic}
    by_id = {f.id: f for f in state_of(res).findings}
    assert by_id[ids["skipped"]].severity == "high"
    assert by_id[ids["refuted"]].severity == "medium"


def test_the_skeptic_may_look_up_code_before_it_answers(repo: Path):
    script = _review_script()
    script.skeptic = [
        response(
            [
                tool_call(
                    "read_file", {"file_path": "app/storage/fetch.py", "start_line": 1}
                )
            ]
        ),
        _refuted(),
    ]
    res, _ = _skeptic_run(repo, script)
    assert len(script.skeptic_requests) == 2
    assert "def load_all" in _sent(script.skeptic_requests[1])  # what it read
    [o] = res.skeptic
    assert (o.outcome, o.lookups) == ("refuted", 1)


def _lookups(n: int) -> Any:
    """One response that asks for `n` lookups at once."""
    return response(
        [tool_call("search_code", {"search_text": f"term{i}"}, i) for i in range(n)]
    )


def _tool_replies(request: dict[str, Any]) -> list[str]:
    msgs = cast(list[dict[str, Any]], request["messages"])
    return [str(m.get("content")) for m in msgs if m.get("role") == "tool"]


def test_skeptic_lookups_are_capped_per_call_not_per_turn(repo: Path):
    """F-468537: one response asking for four lookups under max_lookups=3 used
    to run all four. Only three run; the fourth is answered "lookup limit
    reached", and the next turn is the final one."""
    cfg = cfg_for(repo)
    cfg.skeptic.max_lookups = 3
    script = _review_script()
    script.skeptic = [_lookups(4)]  # then upheld
    res, _ = _skeptic_run(repo, script, cfg)

    [o] = res.skeptic
    assert (o.outcome, o.lookups) == ("upheld", 3)
    assert len(script.skeptic_requests) == 2
    final = script.skeptic_requests[1]
    replies = _tool_replies(final)
    assert len(replies) == 4
    assert replies[-1] == "Lookup limit reached: call skeptic_verdict."
    assert not any("Lookup limit reached" in r for r in replies[:3])
    msgs = cast(list[dict[str, Any]], final["messages"])
    assert msgs[-1]["content"] == "Lookups are exhausted: call skeptic_verdict now."


def test_skeptic_stops_after_the_forced_turn_once_lookups_are_spent(repo: Path):
    """Two lookups per response under max_lookups=3: two run, then one (and one
    is refused), then the final turn. A skeptic that still gives no verdict is
    not asked again, and the finding is contested: no verdict confirms nothing."""
    cfg = cfg_for(repo)
    cfg.skeptic.max_lookups = 3
    script = _review_script()
    script.skeptic = [_lookups(2) for _ in range(5)]  # never volunteers a verdict
    res, _ = _skeptic_run(repo, script, cfg)

    [o] = res.skeptic
    assert (o.outcome, o.lookups) == ("malformed", 3)
    assert o.error == "no verdict returned"
    assert len(script.skeptic_requests) == 3
    msgs = cast(list[dict[str, Any]], script.skeptic_requests[-1]["messages"])
    assert msgs[-1]["content"] == "Lookups are exhausted: call skeptic_verdict now."
    assert state_of(res).findings[0].severity == "medium"


def _skeptic_says(verdict: str, steps: list[tuple[int, bool]], reason: str = "") -> Any:
    return response(
        [
            tool_call(
                "skeptic_verdict",
                {
                    "verdict": verdict,
                    "reason": reason,
                    "steps": [
                        {"step": n, "holds": ok, "why": f"step {n} checked"}
                        for n, ok in steps
                    ],
                },
            )
        ]
    )


@pytest.mark.parametrize(
    "reply, why",
    [
        # The replayed shape: "I cannot refute it" was an upheld verdict.
        (
            response(
                [
                    tool_call(
                        "skeptic_verdict",
                        {"verdict": "upheld", "reason": "I cannot refute it."},
                    )
                ]
            ),
            "step 1 not confirmed: no check given",
        ),
        (_skeptic_says("upheld", [(1, True)]), "step 2 not confirmed: no check given"),
        (
            _skeptic_says("upheld", [(1, True), (2, False)]),
            "step 2 not confirmed: step 2",
        ),
        (
            _skeptic_says("contested", [(1, True), (2, False)], "decode() is guarded"),
            "decode() is guarded",
        ),
    ],
    ids=["no-steps", "a-step-left-out", "a-step-not-holding", "contested"],
)
def test_upheld_needs_every_step_of_the_chain_confirmed(
    repo: Path, reply: Any, why: str
):
    """FND-5316: the skeptic upheld findings whose story the code did not
    support, with "I cannot refute it". It now checks the causal chain step by
    step, and upholds only when it confirms every step; anything less contests
    the finding, which drops to medium and stops blocking."""
    script = _review_script()
    script.skeptic = [reply]
    res, gh = _skeptic_run(repo, script)

    [req] = script.skeptic_requests
    sent = _sent(req)
    # The chain is what it checks: each step, where its quote was found.
    assert "<causal_chain>" in sent and "A key that is not in the store" in sent
    assert 'at=\\"app/storage/fetch.py:3\\"' in sent
    assert 'at=\\"app/storage/fetch.py:4\\"' in sent
    [f] = state_of(res).findings
    assert (f.severity, f.contested.startswith(why)) == ("medium", True), f.contested
    [o] = res.skeptic
    assert o.outcome == "contested"
    assert "Changes requested" not in gh.comments[0]["body"]


@pytest.mark.parametrize(
    "reply, why, error",
    [
        (
            upheld(trigger_normal=False),
            "the trigger is not a normal input: only an unusual source shape produces this input",
            "upheld, but the trigger is not a normal input",
        ),
        (
            upheld(trigger_normal=None),
            "the trigger was not confirmed as a normal input",
            "upheld without judging the trigger",
        ),
    ],
    ids=["edge-case-trigger", "trigger-not-judged"],
)
def test_a_chain_that_holds_on_an_edge_case_trigger_does_not_block(
    repo: Path, reply: Any, why: str, error: str
):
    """Every step of a chain can hold while its trigger is an input no real
    run produces. Such a finding came out high, was upheld step by step and
    blocked a clean pull request. The skeptic now also judges whether the
    trigger is a normal input; upheld needs that too, so an edge case drops
    to medium, contested."""
    script = _review_script()
    script.skeptic = [reply]
    res, gh = _skeptic_run(repo, script)

    [req] = script.skeptic_requests
    sent = _sent(req)
    # It sees the reviewer's own claims, to check them.
    assert (
        "<harm>not given</harm>" in sent and "<normal_path>false</normal_path>" in sent
    )
    [f] = state_of(res).findings
    assert (f.severity, f.contested) == ("medium", why)
    [o] = res.skeptic
    assert (o.outcome, o.error) == ("contested", error)
    assert "Changes requested" not in gh.comments[0]["body"]


def test_the_skeptic_takes_a_consumers_behaviour_from_the_cited_principle():
    """A finding whose last hop is what a consumer outside the repository does
    (publish rejects the record) must not be contested only because that
    consumer's code cannot be read: the principle that states it is the
    authority for that hop. And it must say whether the trigger is normal."""
    from connector_reviewer import skeptic  # noqa: PLC0415 - module under test

    flat = " ".join(skeptic.SYSTEM.split())
    assert "the principle is the authority for that last hop" in flat
    assert (
        "do not contest the finding only because the consumer's own code cannot be read here"
        in flat
    )
    assert "such a finding does not block" in flat
    params: dict[str, Any] = skeptic.VERDICT_TOOL["function"]["parameters"]
    assert "trigger_normal" in params["required"]
    assert params["properties"]["trigger_normal"]["type"] == "boolean"


# ---- the skeptic compares against the base branch (FND-5316) -----------------------------------------


# SRC_V1's fetch: in the base copy, and it shares the failing call
# `client.get(key)` with COMMENT's causal chain, so it can justify a drop.
BASE_LINE = "    return client.get(key)"


def _base_verdict(
    on_base: str | None, verdict: str = "upheld", evidence: str | None = BASE_LINE
) -> Any:
    """A skeptic verdict confirming every step, with `on_base` (left out when
    None) as its answer to "does the base already fail this way?", and
    `evidence` (left out when None) as the base line it quotes."""
    args: dict[str, Any] = {
        "verdict": verdict,
        "reason": "The code does it.",
        "steps": [
            {"step": n, "holds": True, "why": "the quoted line does it"}
            for n in range(1, 7)
        ],
        "trigger_normal": True,
        "trigger_why": "the default config produces this input",
        "base_why": "the base fetch returns client.get(key) for the same key",
    }
    if on_base is not None:
        args["on_base"] = on_base
    if evidence is not None:
        args["base_evidence"] = evidence
    return response([tool_call("skeptic_verdict", args)])


def _code_at_base(request: dict[str, Any]) -> str:
    """The <code_at_base> block of a skeptic request, "" when it has none."""
    msgs = cast(list[dict[str, Any]], request["messages"])
    text = str(msgs[1]["content"])
    if "<code_at_base>" not in text:
        return ""
    return text.split("<code_at_base>", 1)[1].split("</code_at_base>", 1)[0]


def test_a_failure_that_already_happens_at_the_base_is_dropped(
    repo: Path, tmp_path: Path
):
    """The skeptic checked each step at the PR head only, so it upheld blocking
    findings whose failure the base branch already had, identically or worse.
    It now sees the finding's function as it is on the base, answers whether
    the PR introduces or worsens the failure, and a finding the base already
    has is dropped, with a note in the summary."""
    script = _review_script()
    script.skeptic = [_base_verdict("same_on_base")]
    res, gh = _skeptic_run(repo, script)

    [req] = script.skeptic_requests
    base = _code_at_base(req)
    assert "app/storage/fetch.py: fetch" in base
    assert "def fetch(client, key):" in base and "return client.get(key)" in base
    assert "data.decode()" not in base  # the head's code is not the base's
    assert state_of(res).findings == [] and res.new_findings == []
    [o] = res.skeptic
    assert o.outcome == "upheld" and o.dropped.startswith(
        "the failure already happens at the base branch"
    )
    # Its base evidence is in the base copy and shares the failing call.
    assert o.error == ""
    body = gh.comments[0]["body"]
    assert "The skeptic dropped" in body and "decode() on a None result" in body
    assert "returns client.get(key) for the same key" in body
    assert "Changes requested" not in body
    assert "blocking" not in gh.statuses[-1]["description"]
    rep = report_mod.write(res, 1, str(tmp_path / "run.json"), None)
    assert rep["skeptic"]["checks"][0]["dropped"] == o.dropped


@pytest.mark.parametrize(
    "evidence, problem",
    [
        (None, "no base line quoted as evidence"),
        ("return", "no base line quoted as evidence"),  # too short to prove anything
        (
            "    return client.get(key, default=None)",
            "the evidence is not in the base copy",
        ),
        # The finding quotes a line the PR adds; the base copy of `fetch` does
        # not fail that way, and quoting the new line itself proves nothing.
        (
            "    return data.decode()",
            "the evidence quotes the finding's own added line",
        ),
        # In the base copy, but it shares no name with the failing code
        # (`object` is a builtin), so it proves nothing about this failure.
        (
            '    """Fetch one object."""',
            "the evidence shares no name with the failing code",
        ),
    ],
    ids=["missing", "too-short", "not-in-base", "own-added-line", "unrelated-line"],
)
def test_same_on_base_without_base_evidence_is_taken_as_introduced(
    repo: Path, evidence: str | None, problem: str
):
    """A finding on a line the PR adds is compared with its function's base
    copy, so a "same on the base" answer could drop a new bug on the model's
    word alone. A drop now needs the base line(s) where the failure already
    happens, quoted and found in that copy; anything less counts as
    introduced and the finding stays."""
    script = _review_script()
    script.skeptic = [_base_verdict("same_on_base", evidence=evidence)]
    res, gh = _skeptic_run(repo, script)

    assert _code_at_base(script.skeptic_requests[0])  # the base copy was shown
    [f] = state_of(res).findings
    assert f.severity == "high" and f.contested == ""
    [o] = res.skeptic
    assert o.outcome == "upheld" and o.dropped == ""
    assert o.error == f"same_on_base taken as introduced: {problem}"
    assert "The skeptic dropped" not in gh.comments[0]["body"]
    assert "Changes requested" in gh.comments[0]["body"]


def test_code_names_are_names_and_attribute_segments_not_keywords_or_builtins():
    from connector_reviewer import skeptic  # noqa: PLC0415 - module under test

    got = skeptic.code_names("return self.client.get(key) or len(None) if ok")
    assert got == {"client", "get", "key"}


def test_base_evidence_is_matched_without_line_numbers_or_indentation():
    from connector_reviewer import skeptic  # noqa: PLC0415 - module under test

    base = "app/x.py: f\n    1 def f(a):\n   10     return a.b\n"
    assert skeptic.base_source(base) == "def f(a):\n    return a.b\n"
    assert skeptic.locate_in_text(skeptic.base_source(base), "return  a.b") == 2


@pytest.mark.parametrize("on_base", ["introduced", "worse", "unknown", "maybe", None])
def test_a_failure_the_pr_introduces_or_worsens_is_kept(repo: Path, on_base: Any):
    """Only "same on the base" drops: a failure the PR introduces or worsens,
    an unknown, an unrecognised answer and no answer keep the finding."""
    script = _review_script()
    script.skeptic = [_base_verdict(on_base)]
    res, gh = _skeptic_run(repo, script)

    assert _code_at_base(script.skeptic_requests[0])
    [f] = state_of(res).findings
    assert f.severity == "high" and f.contested == ""
    assert not res.skeptic[0].dropped
    assert "Changes requested" in gh.comments[0]["body"]


@pytest.mark.parametrize(
    "base", [None, "def fetch(:\n"], ids=["missing", "unparseable"]
)
def test_an_unreadable_base_never_drops_a_finding(repo: Path, base: str | None):
    """A base copy that cannot be read is unknown: no base code is shown, and
    a "same on the base" answer is not read."""
    path = repo / "app" / "storage" / "fetch.py"
    if base is None:
        path.unlink()
    else:
        path.write_text(base)
    script = _review_script()
    script.skeptic = [_base_verdict("same_on_base")]
    res, gh = _skeptic_run(repo, script)

    assert _code_at_base(script.skeptic_requests[0]) == ""
    [f] = state_of(res).findings
    assert f.severity == "high" and not res.skeptic[0].dropped
    assert "Changes requested" in gh.comments[0]["body"]


def test_a_base_read_that_fails_still_runs_the_check(
    repo: Path, monkeypatch: pytest.MonkeyPatch
):
    """A base read that raises is an unknown base: the check runs as before,
    with no base code, and nothing is dropped."""

    def boom(ws: Any, f: Any) -> str:
        raise ValueError("odd file")

    monkeypatch.setattr(review_mod, "skeptic_base", boom)
    script = _review_script()
    script.skeptic = [_base_verdict("same_on_base")]
    res, gh = _skeptic_run(repo, script)

    [req] = script.skeptic_requests
    assert _code_at_base(req) == ""
    [o] = res.skeptic
    assert (o.outcome, o.dropped) == ("upheld", "")
    assert state_of(res).findings[0].severity == "high"
    assert "Changes requested" in gh.comments[0]["body"]


def _base_ws(repo: Path, path: str, old: str | None, new: str) -> Workspace:
    files = parse_unified_diff(_diff_of(path, old, new))
    head = {path: new}
    return Workspace(
        root=repo,
        head_text=head,
        diffs={f.path: f for f in files},
        index=build_index(repo, overrides=head),
    )


def _at(path: str, quote: str) -> Finding:
    return Finding(path, 1, "high", "bug", "t", "b", quote)


@pytest.mark.parametrize(
    "path, old, new, quote",
    [
        # Code the PR removes: no counterpart, so never "already on base".
        ("app/storage/fetch.py", SRC_V1, SRC_V2, "    return client.get(key)"),
        # A new file.
        (
            "app/storage/fresh.py",
            None,
            "def g(x):\n    return x.decode()\n",
            "    return x.decode()",
        ),
        # A new function in a file the base has.
        (
            "app/storage/fetch.py",
            SRC_V1,
            SRC_V2_NEXT,
            "    return {k: fetch(client, k) for k in keys}",
        ),
    ],
    ids=["removed-code", "new-file", "new-function"],
)
def test_code_with_no_base_counterpart_shows_the_skeptic_no_base(
    repo: Path, path: str, old: str | None, new: str, quote: str
):
    ws = _base_ws(repo, path, old, new)
    assert review_mod.skeptic_base(ws, _at(path, quote)) == ""


def test_the_skeptic_base_is_the_enclosing_function_on_the_base(repo: Path):
    """The quote is a line the PR adds inside a function the base has. It gets
    that function as it is on the base, on purpose: whether the old function
    already failed the same way is the question, and most findings quote an
    added line."""
    ws = _base_ws(repo, "app/storage/fetch.py", SRC_V1, SRC_V2)
    assert 4 in ws.diffs["app/storage/fetch.py"].added_lines  # the quoted line
    got = review_mod.skeptic_base(
        ws, _at("app/storage/fetch.py", "    return data.decode()")
    )
    assert got.startswith("app/storage/fetch.py: fetch\n")
    assert "return client.get(key)" in got and "decode" not in got


# ---- the causal chain a finding must carry (FND-5316) ------------------------------------------------


def _chain_run(repo: Path, *comments: dict[str, Any]) -> tuple[RunResult, Any]:
    script = Script(
        response(
            [
                tool_call("code_comment", {"comments": list(comments)}),
                tool_call("task_done", {"state": "DONE"}, 1),
            ]
        ),
        response([tool_call("approve_all_comments", {})]),
    )
    gh = fake_github()
    res = run(
        gh=gh,
        number=1,
        root=repo,
        cfg=cfg_for(repo),
        principles=principles_of(repo),
        client_factory=_factory(script),
    )
    return res, gh


def _with_steps(*steps: dict[str, str], **chain: Any) -> dict[str, Any]:
    base = cast(dict[str, Any], COMMENT["causal_chain"])
    return {**COMMENT, "causal_chain": {**base, "steps": list(steps), **chain}}


def _step(code: str, path: str = "app/storage/fetch.py") -> dict[str, str]:
    return {"path": path, "code": code, "effect": "it does what the step says"}


@pytest.mark.parametrize(
    "comment, why",
    [
        ({k: v for k, v in COMMENT.items() if k != "causal_chain"}, "no causal chain"),
        (
            # The mechanism runs through code that is not in the repository.
            _with_steps(
                _step("    data = client.get(key)"),
                _step("    raise RetryStorm(attempts)", "app/storage/retry.py"),
            ),
            "step 2 quotes code that is not in app/storage/retry.py",
        ),
        (
            _with_steps(_step("    return\n    )")),
            "step 1 quotes too little code to check",
        ),
        (
            # One short line that matches nothing is still not traced.
            _with_steps(_step("    pass")),
            "step 1 quotes code that is not in app/storage/fetch.py",
        ),
        (_with_steps(), "the causal chain has no step through the code"),
        (_with_steps(_step("    data = client.get(key)"), trigger=" "), "no trigger"),
        (_with_steps(_step("    data = client.get(key)"), outcome=""), "no outcome"),
    ],
    ids=[
        "no-chain",
        "untraced-step",
        "tiny-quote",
        "tiny-line-not-there",
        "no-steps",
        "no-trigger",
        "no-outcome",
    ],
)
def test_a_finding_whose_mechanism_is_not_traced_through_code_is_dropped(
    repo: Path, tmp_path: Path, comment: dict[str, Any], why: str
):
    """FND-5316: findings pointed at the right change but told a stock failure
    story the code did not support. A finding now carries its causal chain,
    and each step's quote is checked in code; one that is not traced through
    code found where it says is dropped before the fact-check."""
    res, gh = _chain_run(repo, comment)
    assert state_of(res).findings == []
    [b] = res.bundles
    [(dropped, reason)] = b.untraced
    assert dropped.title == COMMENT["title"] and why in reason
    rep = report_mod.write(res, 1, str(tmp_path / "run.json"), None)
    assert why in rep["bundles"][0]["untraced_dropped"][0]
    assert gh.statuses[-1]["state"] == "success"


_SHORT_SRC = (
    "def emit(rows):\n"
    "    for r in rows:\n"
    "        log(r)\n"
    "    x = 1\n"
    "    return\n"
    "    return\n"
)
# The PR un-comments one short line: `log(r)` is the whole change.
_SHORT_DIFF = (
    "diff --git a/app/emit.py b/app/emit.py\n--- a/app/emit.py\n+++ b/app/emit.py\n"
    "@@ -1,5 +1,6 @@\n"
    " def emit(rows):\n"
    "     for r in rows:\n"
    "+        log(r)\n"
    "     x = 1\n"
    "     return\n"
    "     return\n"
)


@pytest.mark.parametrize(
    "code, at, why",
    [
        ("        log(r)", "app/emit.py:3", ""),  # the changed line itself
        ("    x = 1", "app/emit.py:4", ""),  # unchanged, but the only such line
        (
            "    return",
            "",
            "step 1 quotes one short line that occurs more than once in app/emit.py "
            "and on no line this PR changes",
        ),
        ("    pass", "", "step 1 quotes code that is not in app/emit.py"),
        ("    x = 1\n    return", "", "step 1 quotes too little code to check"),
    ],
    ids=["changed-line", "unique-line", "repeated-line", "no-match", "short-run"],
)
def test_a_one_line_quote_that_matches_the_code_exactly_is_traced(
    tmp_path: Path, code: str, at: str, why: str
):
    """A valid finding whose whole mechanism is one changed line was dropped as
    "quotes too little code to check": a short line could never meet the
    12-character floor. One whole line that matches the code exactly now
    stands when it pins one place (a line the PR changes, or the only such
    line in the file). A quote that matches nothing, a short line repeated
    across unchanged code, and a short run of lines still fail."""
    head = {"app/emit.py": _SHORT_SRC}
    ws = Workspace(
        root=tmp_path,
        head_text=head,
        diffs={f.path: f for f in parse_unified_diff(_SHORT_DIFF)},
        index=build_index(tmp_path, overrides=head),
    )
    raw = {
        "trigger": "A run with many rows",
        "steps": [{"path": "app/emit.py", "code": code, "effect": "it logs a row"}],
        "outcome": "One log line per row",
    }
    chain, reason = agent_mod.trace_chain(ws, raw)
    assert reason == why
    assert (chain["steps"][0]["at"] if chain else "") == at


def test_a_traced_chain_is_kept_and_shown_where_each_step_was_found(repo: Path):
    """A step may quote code the PR removes; each location is where the quote
    was found, and the chain is the summary's "When it fails"."""
    comment = _with_steps(
        _step("    return client.get(key)"),  # removed by the PR
        _step("    return data.decode()"),
    )
    res, gh = _chain_run(repo, comment)
    [f] = state_of(res).findings
    assert [s["at"] for s in f.chain["steps"]] == [
        "app/storage/fetch.py (removed)",
        "app/storage/fetch.py:4",
    ]
    body = gh.comments[0]["body"]
    assert "**When it fails:** A key that is not in the store." in body
    assert "(`app/storage/fetch.py:4`). Result: AttributeError fails the fetch." in body
    # The chain is not stored: a later round never reads it.
    assert decode_state(body).findings[0].chain == {}


def test_the_review_prompt_and_schema_ask_for_a_traced_chain():
    flat = " ".join(prompts_mod.REVIEW_SYSTEM.split())
    assert "Every finding carries a causal_chain" in flat
    assert "When you cannot trace the harm through the code, do not report it." in flat
    item = cast(dict[str, Any], COMMENT_ITEM)
    assert "causal_chain" in item["required"]
    chain = item["properties"]["causal_chain"]
    assert chain["required"][:3] == ["trigger", "steps", "outcome"]
    step = chain["properties"]["steps"]["items"]
    assert step["required"] == ["path", "code", "effect"]
    from connector_reviewer import skeptic  # noqa: PLC0415 - module under test

    assert "Default to upheld" not in skeptic.SYSTEM
    assert "Not being able to refute the finding is not a reason to uphold it" in (
        " ".join(skeptic.SYSTEM.split())
    )


def test_gate_and_closed_findings_are_not_skeptic_candidates():
    from connector_reviewer import skeptic  # noqa: PLC0415 - module under test

    llm = Finding("a.py", 1, "high", "bug", "t", "b", "x")
    gate = Finding("a.py", 2, "critical", "bug", "t", "b", "y", origin="gate")
    fixed = Finding("a.py", 3, "high", "bug", "t", "b", "z", status="fixed")
    medium = Finding("a.py", 4, "medium", "bug", "t", "b", "w")
    assert skeptic.candidates([llm, gate, fixed, medium]) == [llm]


def test_old_state_without_the_contested_field_still_decodes():
    import base64  # noqa: PLC0415
    import zlib  # noqa: PLC0415

    st = PRState(round=1, findings=[Finding("a.py", 1, "high", "bug", "t", "b", "x")])
    payload = st.encode().split(":", 1)[1].split(" ")[0]
    raw = json.loads(zlib.decompress(base64.b64decode(payload)))
    for f in raw["findings"]:
        f.pop("contested")  # as a reviewer before FND-5332 wrote it
    packed = base64.b64encode(zlib.compress(json.dumps(raw).encode())).decode()
    decoded = decode_state(f"<!-- {findings_mod.STATE_MARKER}:{packed} -->")
    assert decoded.findings[0].contested == ""
    assert decoded.findings[0].severity == "high"


def test_shipped_config_turns_the_skeptic_on_with_bounded_calls():
    cfg = load_config(Path(__file__).resolve().parents[2] / "connector-reviewer")
    assert cfg.skeptic.enabled is True
    assert 0 <= cfg.skeptic.max_lookups <= 4
    assert cfg.skeptic.max_tokens <= 16_000
    assert 1 <= cfg.skeptic.max_findings <= 8


@pytest.mark.parametrize(
    "table, error",
    [
        ('enabled = "false"', "skeptic.enabled must be true or false"),
        ("enabled = 0", "skeptic.enabled must be true or false"),
        ("max_lookups = true", "skeptic.max_lookups must be a whole number"),
        ("max_tokens = 8000.0", "skeptic.max_tokens must be a whole number"),
        ('max_findings = "6"', "skeptic.max_findings must be a whole number"),
        ("max_lookups = -1", "skeptic.max_lookups must be at least 0"),
        ("max_tokens = 10", "skeptic.max_tokens must be at least 1000"),
        ("enable = false", "skeptic.enable is not a known key"),
    ],
)
def test_the_skeptic_table_is_validated_strictly(
    tmp_path: Path, table: str, error: str
):
    (tmp_path / "config.toml").write_text(
        "[model.price]\ninput_per_mtok = 1.0\noutput_per_mtok = 4.0\n\n"
        f"[skeptic]\n{table}\n"
    )
    cfg = load_config(tmp_path)
    errs = validate(cfg)
    assert any(error in e for e in errs), errs
    assert cfg.skeptic.enabled is True  # a bad value keeps the default


def test_the_skeptic_table_loads_good_values(tmp_path: Path):
    (tmp_path / "config.toml").write_text(
        "[model.price]\ninput_per_mtok = 1.0\noutput_per_mtok = 4.0\n\n"
        "[skeptic]\nenabled = false\nmax_lookups = 0\nmax_tokens = 4000\nmax_findings = 2\n"
    )
    cfg = load_config(tmp_path)
    assert validate(cfg) == []
    assert (
        cfg.skeptic.enabled,
        cfg.skeptic.max_lookups,
        cfg.skeptic.max_tokens,
        cfg.skeptic.max_findings,
    ) == (False, 0, 4000, 2)
