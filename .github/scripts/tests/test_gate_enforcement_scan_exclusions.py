"""Tests for `arrival.excludedSamples` in .github/scripts/gate_enforcement_scan.py.

FND-6473. The scanner sets aside drafts, heads with no checks, open PRs whose
head never ran PR-triggered CI, and heads that predate the current tests.yaml.
When that leaves nothing, the verdict is `no-data`, and connector-pulse used to
explain it as "no recent PRs to sample". These counts let it say what was set
aside instead. They are explanation only: no verdict may move because of them.

Kept apart from test_gate_enforcement_scan.py, which is past the test-module
line cap; the payload builders here are deliberately minimal copies.
"""

from __future__ import annotations

import json

from gate_enforcement_scan import (
    ARRIVAL_NO_DATA,
    ARRIVAL_REPORTING,
    DEFAULT_REQUIRED_CONTEXT,
    EXCLUDED_DRAFT,
    EXCLUDED_NO_CHECKS,
    EXCLUDED_NO_CI,
    EXCLUDED_REASONS,
    EXCLUDED_STALE,
    evaluate_repo,
    fetch_arrival_samples,
    parse_arrival_nodes,
    scan_repo,
    select_arrival_samples,
)

REPO = "atlanhq/atlan-example-app"
GATE = DEFAULT_REQUIRED_CONTEXT
WORKFLOW_CHANGED = "2026-08-31T14:10:55Z"
AFTER = "2026-09-04T05:26:42Z"
BEFORE = "2026-07-31T09:12:00Z"

ZERO = {reason: 0 for reason in EXCLUDED_REASONS}


def _ctx(name: str, event: str | None) -> dict[str, object]:
    return {
        "__typename": "CheckRun",
        "name": name,
        "checkSuite": {"workflowRun": None if event is None else {"event": event}},
    }


def _pr(
    number: int,
    *,
    state: str = "MERGED",
    draft: bool = False,
    committed: str = AFTER,
    contexts: list[dict[str, object]] | None = None,
    no_rollup: bool = False,
) -> dict[str, object]:
    """One pull request node in the arrival query's shape. By default a merged
    PR whose head ran the gate from a `pull_request` workflow."""
    ctxs = [_ctx(GATE, "pull_request")] if contexts is None else contexts
    rollup = (
        None
        if no_rollup
        else {
            "contexts": {
                "totalCount": len(ctxs),
                "pageInfo": {"hasNextPage": False, "endCursor": None},
                "nodes": ctxs,
            }
        }
    )
    return {
        "number": number,
        "state": state,
        "isDraft": draft,
        "commits": {
            "nodes": [
                {
                    "commit": {
                        "oid": f"sha{number}",
                        "committedDate": committed,
                        "statusCheckRollup": rollup,
                    }
                }
            ]
        },
        "mergeCommit": None,
    }


def _no_ci(number: int) -> dict[str, object]:
    """An open PR whose head only a non-Actions app reported on."""
    return _pr(number, state="OPEN", contexts=[_ctx("blacksmith", None)])


def _payload(*nodes: dict[str, object]) -> dict[str, object]:
    return {"data": {"repository": {"pullRequests": {"nodes": list(nodes)}}}}


def _paged(*nodes: dict[str, object]):
    """A `gh` stub that honours `first`, like the server does."""

    def run(args: list[str]) -> str:
        first = next(
            int(a.split("=", 1)[1]) for a in args if str(a).startswith("first=")
        )
        return json.dumps(_payload(*nodes[:first]))

    return run


# --- the producers ----------------------------------------------------------


def test_parse_counts_each_skip_by_reason_and_returns_the_same_samples():
    nodes = [
        _pr(1, draft=True, state="OPEN"),
        _no_ci(2),
        _no_ci(3),
        _pr(4, no_rollup=True),
        _pr(5),
    ]
    excluded: dict[str, int] = {}
    with_counts = parse_arrival_nodes(_payload(*nodes), GATE, REPO, excluded)
    without = parse_arrival_nodes(_payload(*nodes), GATE, REPO)
    assert with_counts == without
    assert [s["number"] for s in with_counts] == [5]
    assert excluded == {EXCLUDED_DRAFT: 1, EXCLUDED_NO_CI: 2, EXCLUDED_NO_CHECKS: 1}


def test_parse_counts_drafts_past_where_the_window_would_fill():
    """Parsing sees the whole over-fetched pool, before selection narrows it."""
    nodes = [_pr(n) for n in range(1, 4)] + [_pr(9, draft=True, state="OPEN")]
    excluded: dict[str, int] = {}
    parse_arrival_nodes(_payload(*nodes), GATE, REPO, excluded)
    assert excluded == {EXCLUDED_DRAFT: 1}


def test_select_counts_only_the_stale_heads_it_stepped_over():
    samples = [
        {"number": 1, "committedDate": BEFORE},
        {"number": 2, "committedDate": AFTER},
        {"number": 3, "committedDate": AFTER},
        # Never examined: the window of 2 is full before it.
        {"number": 4, "committedDate": BEFORE},
    ]
    excluded: dict[str, int] = {}
    selected = select_arrival_samples(
        samples, WORKFLOW_CHANGED, 2, REPO, frozenset(), excluded
    )
    assert [s["number"] for s in selected] == [2, 3]
    assert excluded == {EXCLUDED_STALE: 1}


def test_select_does_not_count_an_exempt_head_or_one_without_a_cutoff():
    samples = [{"number": 1, "committedDate": BEFORE}]
    exempt_counts: dict[str, int] = {}
    select_arrival_samples(
        samples, WORKFLOW_CHANGED, 5, REPO, frozenset({1}), exempt_counts
    )
    no_cutoff: dict[str, int] = {}
    select_arrival_samples(samples, None, 5, REPO, frozenset(), no_cutoff)
    assert exempt_counts == {} and no_cutoff == {}


def test_fetch_threads_every_reason_into_one_counter():
    nodes = [
        _pr(1, draft=True, state="OPEN"),
        _no_ci(2),
        _pr(3, committed=BEFORE),
        _pr(4, no_rollup=True),
    ]
    excluded: dict[str, int] = {}
    samples = fetch_arrival_samples(
        REPO,
        "main",
        5,
        GATE,
        run=_paged(*nodes),
        stale_before=WORKFLOW_CHANGED,
        excluded=excluded,
    )
    assert samples == []
    assert excluded == {
        EXCLUDED_DRAFT: 1,
        EXCLUDED_NO_CI: 1,
        EXCLUDED_STALE: 1,
        EXCLUDED_NO_CHECKS: 1,
    }


# --- the record -------------------------------------------------------------


def _evaluate(samples: list, excluded: dict[str, int] | None) -> dict:
    return evaluate_repo(
        repo=REPO,
        default_branch="main",
        rulesets=[],
        arrival_samples=samples,
        has_tests_workflow_file=True,
        required_context=GATE,
        errors=[],
        arrival_excluded=excluded,
    )


def test_the_record_carries_every_reason_even_when_none_fired():
    record = _evaluate([{"found": True, "truncated": False}], None)
    assert record["arrival"]["excludedSamples"] == ZERO


def test_counts_explain_no_data_without_changing_it():
    """The only behaviour this field may have: the verdict is untouched."""
    counts = {EXCLUDED_NO_CI: 4, EXCLUDED_STALE: 2}
    with_counts = _evaluate([], counts)
    without = _evaluate([], None)
    assert with_counts["arrival"]["status"] == ARRIVAL_NO_DATA
    assert with_counts["arrival"]["excludedSamples"] == {**ZERO, **counts}
    for key in ("status", "prsSampled", "prsWithContext", "truncatedSamples"):
        assert with_counts["arrival"][key] == without["arrival"][key]
    assert with_counts["findings"] == without["findings"]


def test_an_unreadable_repo_reports_zero_exclusions():
    record = evaluate_repo(
        repo=REPO,
        default_branch="main",
        rulesets=[],
        arrival_samples=None,
        has_tests_workflow_file=None,
        required_context=GATE,
        errors=["boom"],
        arrival_excluded={EXCLUDED_NO_CI: 3},
    )
    assert record["arrival"]["excludedSamples"] == ZERO


# --- end to end through scan_repo -------------------------------------------


def _scan_run(arrival):
    """`gh` for a repo whose tests.yaml last changed at WORKFLOW_CHANGED in a
    commit no pull request owns; arrival is answered by ``arrival``. Routed
    like the `_resync_run` stub in test_gate_enforcement_scan.py."""

    def run(args: list[str]) -> str:
        if args[1] == f"repos/{REPO}":
            return json.dumps({"b": "main"})
        if args[1].startswith(f"repos/{REPO}/rulesets?"):
            return json.dumps([[]])
        if args[1].startswith(f"repos/{REPO}/commits?path="):
            return json.dumps({"d": WORKFLOW_CHANGED, "s": "change"})
        if args[1] == f"repos/{REPO}/commits/change/pulls":
            return json.dumps([[]])
        if args[1] == "graphql":
            return arrival(args)
        return json.dumps("sha")

    return run


def test_scan_publishes_why_every_fetched_pr_was_excluded():
    """The FND-6473 case: plenty of recent PRs, none of them evidence."""
    nodes = [_no_ci(n) for n in range(1, 5)] + [
        _pr(5, committed=BEFORE),
        _pr(6, committed=BEFORE),
    ]
    record = scan_repo(REPO, GATE, 5, run=_scan_run(_paged(*nodes)))
    assert record["arrival"]["status"] == ARRIVAL_NO_DATA
    assert record["arrival"]["excludedSamples"] == {
        **ZERO,
        EXCLUDED_NO_CI: 4,
        EXCLUDED_STALE: 2,
    }


def test_scan_drops_the_counts_of_a_probe_that_then_failed():
    """A draft is counted, then a malformed node aborts the probe. The count
    would explain a sample that was never published, so it must not ship."""
    nodes = [_pr(1, draft=True, state="OPEN"), {"number": 2, "commits": "unexpected"}]
    record = scan_repo(REPO, GATE, 5, run=_scan_run(_paged(*nodes)))
    assert record["arrival"]["excludedSamples"] == ZERO


def test_a_healthy_repo_reports_what_it_set_aside_too():
    """Additive on every verdict, not just `no-data`."""
    nodes = [_pr(1, draft=True, state="OPEN"), _pr(2)]
    record = scan_repo(REPO, GATE, 5, run=_scan_run(_paged(*nodes)))
    assert record["arrival"]["status"] == ARRIVAL_REPORTING
    assert record["arrival"]["excludedSamples"] == {**ZERO, EXCLUDED_DRAFT: 1}
