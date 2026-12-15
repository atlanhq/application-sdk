"""Tests for the gate-arrival scan's open-PR-without-CI exclusion (FND-6472).

Split from ``test_gate_enforcement_scan.py``, which is at the test-module size
limit; shared builders live in ``_gate_scan_support.py``.
"""

from __future__ import annotations

import json

import pytest
from _gate_scan_support import (
    AFTER,
    GATE,
    REPO,
    _arrival_nodes,
    _paged_arrival,
    _run_contexts,
    _run_ctx,
)
from gate_enforcement_scan import fetch_arrival_samples, parse_arrival_nodes

# --- FND-6472: an open PR whose head never ran CI is not evidence ------------
#
# Two repos read `intermittent` on gates that arrived on every other sample.
# The miss in each was an open PR with no `pull_request` workflow run on its
# head: one conflicted with its base (GitHub starts no PR workflows then), one
# opened with the built-in Actions token (GitHub starts no workflows at all).
# Both heads carried only two non-Actions contexts. A conflicted PR whose head
# *did* run PR-triggered CI stays counted: the triggering event is the signal,
# not the conflict or the token.

# A head that only non-Actions apps reported on: no `workflowRun` at all.
_NO_CI_HEAD = [
    {"__typename": "CheckRun", "name": "blacksmith", "checkSuite": None},
    {"__typename": "StatusContext", "context": "endor-labs"},
]


def _state_pr(
    number, state, head_ctxs, *, total=None, has_next=False, merge_ctxs=None
) -> dict[str, object]:
    """A PR node with a `state`, its head built from event-carrying contexts."""
    head = _run_contexts(
        head_ctxs, total=total, has_next=has_next, cursor="c" if has_next else None
    )
    merge = (
        None
        if merge_ctxs is None
        else {
            "oid": f"merge{number}",
            "statusCheckRollup": {"contexts": _run_contexts(merge_ctxs)},
        }
    )
    return {
        "number": number,
        "state": state,
        "isDraft": False,
        "commits": {
            "nodes": [
                {
                    "commit": {
                        "oid": f"sha{number}",
                        "committedDate": AFTER,
                        "statusCheckRollup": {"contexts": head},
                    }
                }
            ]
        },
        "mergeCommit": merge,
    }


def test_an_open_pr_whose_head_ran_no_pull_request_workflow_is_skipped(
    capsys: pytest.CaptureFixture[str],
):
    payload = json.loads(_arrival_nodes(_state_pr(144, "OPEN", _NO_CI_HEAD)))
    assert parse_arrival_nodes(payload, GATE, REPO) == []
    err = capsys.readouterr().err
    assert f"{REPO}: excluded 1 open PR(s)" in err
    assert "#144" in err
    assert "::warning::" not in err


@pytest.mark.parametrize("event", ["pull_request", "pull_request_target"])
def test_an_open_conflicted_pr_whose_head_ran_pr_ci_is_still_counted(event):
    """The counter-example: conflicted too, but CI ran, so the miss is real."""
    node = _state_pr(603, "OPEN", [_run_ctx("lint", event), *_NO_CI_HEAD])
    samples = fetch_arrival_samples(REPO, "main", 5, GATE, run=_paged_arrival(node))
    assert samples == [{"number": 603, "found": False, "truncated": False}]


def test_a_merged_pr_whose_head_ran_no_pull_request_workflow_is_still_counted():
    """Open PRs only: merged without PR CI is "merged without the gate"."""
    miss = _state_pr(1, "MERGED", _NO_CI_HEAD, merge_ctxs=[_run_ctx(GATE, "push")])
    hit = _state_pr(
        2, "MERGED", _NO_CI_HEAD, merge_ctxs=[_run_ctx(GATE, "merge_group")]
    )
    samples = fetch_arrival_samples(
        REPO, "main", 5, GATE, run=_paged_arrival(miss, hit)
    )
    assert samples == [
        {"number": 1, "found": False, "truncated": False},
        {"number": 2, "found": True, "truncated": False},
    ]


def test_an_open_pr_whose_head_was_read_only_in_part_is_not_skipped():
    """The PR-triggered run may sit past page one, so a partial read is never
    grounds to skip; the sample goes on to paging like any truncated one."""
    node = _state_pr(7, "OPEN", _NO_CI_HEAD, total=140, has_next=True)
    parsed = parse_arrival_nodes(json.loads(_arrival_nodes(node)), GATE, REPO)
    assert [s["number"] for s in parsed] == [7]
    assert parsed[0]["truncated"] is True


def test_an_open_pr_that_shows_the_gate_is_never_skipped():
    """A sighting is evidence whatever triggered it."""
    node = _state_pr(8, "OPEN", [_run_ctx(GATE, "push")])
    samples = fetch_arrival_samples(REPO, "main", 5, GATE, run=_paged_arrival(node))
    assert samples == [{"number": 8, "found": True, "truncated": False}]


def test_a_skipped_open_pr_costs_a_candidate_not_a_place_in_the_window():
    """The over-fetch refills the window, like drafts and stale heads."""
    nodes = [_state_pr(100, "OPEN", _NO_CI_HEAD)] + [
        _state_pr(n, "MERGED", [_run_ctx(GATE, "pull_request")]) for n in range(1, 6)
    ]
    samples = fetch_arrival_samples(REPO, "main", 5, GATE, run=_paged_arrival(*nodes))
    assert [s["number"] for s in samples] == [1, 2, 3, 4, 5]


def test_the_arrival_query_selects_the_pull_request_state():
    """Read client-side, so dropping it silently disables the skip."""
    sent: list[str] = []

    def run(args: list) -> str:
        sent.append(args[3])
        return _arrival_nodes(_state_pr(1, "OPEN", [_run_ctx(GATE, "pull_request")]))

    fetch_arrival_samples(REPO, "main", 5, GATE, run=run)
    assert "\n        state\n" in sent[0]
