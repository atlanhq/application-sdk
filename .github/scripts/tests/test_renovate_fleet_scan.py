"""Tests for .github/scripts/renovate_fleet_scan.py."""

from __future__ import annotations

import email.message
import inspect
import io
import json
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import renovate_fleet_scan as rfs
from _frozen_clock import freeze_clock

# ---------------------------------------------------------------------------
# Scope resolution + query building
# ---------------------------------------------------------------------------


def test_resolve_scope_full_fleet_when_no_repo():
    assert rfs.resolve_scope("atlanhq", None) == "org:atlanhq"


def test_resolve_scope_single_repo_when_repo_set():
    assert (
        rfs.resolve_scope("atlanhq", "atlanhq/atlan-mysql-app")
        == "repo:atlanhq/atlan-mysql-app"
    )


def test_build_search_query_full_fleet():
    q = rfs.build_search_query("org:atlanhq", "app/renovate", "is:open")
    assert q == "org:atlanhq is:pr author:app/renovate is:open"


def test_build_search_query_single_repo():
    q = rfs.build_search_query(
        "repo:atlanhq/atlan-mysql-app",
        "app/atlan-app-fleet",
        "is:merged merged:>=2026-06-01",
    )
    assert q == (
        "repo:atlanhq/atlan-mysql-app is:pr author:app/atlan-app-fleet "
        "is:merged merged:>=2026-06-01"
    )


def test_build_graphql_payload_first_page_has_no_after_arg():
    payload = rfs.build_graphql_payload("org:atlanhq is:pr", "number", after=None)
    assert "after:" not in payload["query"]
    assert '"org:atlanhq is:pr"' in payload["query"]


def test_build_graphql_payload_includes_after_cursor():
    payload = rfs.build_graphql_payload(
        "org:atlanhq is:pr", "number", after="CURSOR123"
    )
    assert 'after: "CURSOR123"' in payload["query"]


def test_build_graphql_payload_escapes_quotes_in_query_string():
    payload = rfs.build_graphql_payload(
        'org:atlanhq is:pr "weird"', "number", after=None
    )
    # json.dumps must escape the embedded quotes so the GraphQL string literal stays valid.
    assert '\\"weird\\"' in payload["query"]


# ---------------------------------------------------------------------------
# Pagination
# ---------------------------------------------------------------------------


def _page(nodes, has_next, cursor=None, issue_count=None):
    return {
        "data": {
            "search": {
                "issueCount": len(nodes) if issue_count is None else issue_count,
                "pageInfo": {"hasNextPage": has_next, "endCursor": cursor},
                "nodes": nodes,
            }
        }
    }


def test_fetch_all_prs_single_page():
    calls = []

    def fake_post(token, payload):
        calls.append(payload)
        return _page([{"number": 1}, {"number": 2}], has_next=False)

    result = rfs.fetch_all_prs("tok", "org:atlanhq is:pr", "number", post=fake_post)
    assert result == [{"number": 1}, {"number": 2}]
    assert len(calls) == 1


def test_fetch_all_prs_paginates_until_exhausted():
    pages = [
        _page([{"number": 1}], has_next=True, cursor="c1", issue_count=3),
        _page([{"number": 2}], has_next=True, cursor="c2", issue_count=3),
        _page([{"number": 3}], has_next=False, issue_count=3),
    ]

    def fake_post(token, payload):
        return pages.pop(0)

    result = rfs.fetch_all_prs("tok", "org:atlanhq is:pr", "number", post=fake_post)
    assert [pr["number"] for pr in result] == [1, 2, 3]


def test_fetch_all_prs_raises_on_graphql_errors():
    def fake_post(token, payload):
        return {"errors": [{"message": "boom"}]}

    try:
        rfs.fetch_all_prs("tok", "org:atlanhq is:pr", "number", post=fake_post)
        assert False, "expected RuntimeError"
    except RuntimeError as exc:
        assert "boom" in str(exc)


def test_fetch_all_prs_trips_safety_backstop():
    def fake_post(token, payload):
        return _page([{"number": 1}], has_next=True, cursor="same")

    try:
        rfs.fetch_all_prs("tok", "org:atlanhq is:pr", "number", post=fake_post)
        assert False, "expected RuntimeError"
    except RuntimeError as exc:
        assert "safety backstop" in str(exc)


def test_fetch_all_prs_raises_when_search_api_cap_truncates_results():
    # Real truncation presents *at* the cap: pagination stops dead having
    # returned exactly SEARCH_RESULT_CAP nodes while issueCount is higher. This
    # must fail loudly rather than silently reporting an incomplete dashboard.
    capped = [{"number": n, "url": f"u{n}"} for n in range(rfs.SEARCH_RESULT_CAP)]

    def fake_post(token, payload):
        return _page(capped, has_next=False, issue_count=1500)

    try:
        rfs.fetch_all_prs("tok", "org:atlanhq is:pr", "number", post=fake_post)
        assert False, "expected RuntimeError"
    except RuntimeError as exc:
        assert "1500" in str(exc)
        assert "cap" in str(exc).lower()


def test_fetch_all_prs_tolerates_a_count_that_drifted_during_pagination(
    capsys: pytest.CaptureFixture[str],
):
    # issueCount is measured once, on the first page, while the walk takes
    # minutes. A PR merging in between leaves the count one ahead of what came
    # back — nothing is missing. Observed live 2026-08-30: a scheduled run died
    # on "matched 391 but only 390 were returned", 609 short of any cap.
    nodes = [{"number": n, "url": f"u{n}"} for n in range(390)]

    def fake_post(token, payload):
        return _page(nodes, has_next=False, issue_count=391)

    result = rfs.fetch_all_prs("tok", "org:atlanhq is:pr", "number", post=fake_post)

    assert len(result) == 390
    err = capsys.readouterr().err
    assert "::warning::" in err
    assert "changed state during pagination" in err


def test_drift_tolerance_stops_exactly_at_the_cap():
    # One node short of the cap is drift; at the cap it is truncation. Pinning
    # the boundary keeps a future page-size change from sliding it.
    below = [{"number": n, "url": f"u{n}"} for n in range(rfs.SEARCH_RESULT_CAP - 1)]

    def fake_post(token, payload):
        return _page(below, has_next=False, issue_count=rfs.SEARCH_RESULT_CAP + 5)

    # Below the cap: tolerated, however large the reported shortfall.
    assert len(rfs.fetch_all_prs("tok", "q", "number", post=fake_post)) == len(below)


def test_fetch_all_prs_no_error_when_issue_count_matches_returned_nodes():
    def fake_post(token, payload):
        return _page([{"number": 1}, {"number": 2}], has_next=False, issue_count=2)

    result = rfs.fetch_all_prs("tok", "org:atlanhq is:pr", "number", post=fake_post)
    assert len(result) == 2


# ---------------------------------------------------------------------------
# statusCheckRollup mapping — must match conformance.renovate.scan._parse_checks_state's
# two expected item shapes: {"state": ...} (StatusContext) and
# {"conclusion": ..., "status": ...} (CheckRun, state omitted).
# ---------------------------------------------------------------------------


def _pr_with_contexts(context_nodes):
    return {
        "commits": {
            "nodes": [
                {
                    "commit": {
                        "statusCheckRollup": {"contexts": {"nodes": context_nodes}}
                    }
                }
            ]
        }
    }


def test_status_rollup_maps_status_context():
    pr = _pr_with_contexts([{"__typename": "StatusContext", "state": "SUCCESS"}])
    assert rfs._status_rollup_to_list(pr) == [{"state": "SUCCESS"}]


def test_status_rollup_maps_check_run():
    pr = _pr_with_contexts(
        [{"__typename": "CheckRun", "conclusion": "FAILURE", "status": "COMPLETED"}]
    )
    assert rfs._status_rollup_to_list(pr) == [
        {"conclusion": "FAILURE", "status": "COMPLETED"}
    ]


def test_status_rollup_empty_when_no_commits():
    assert rfs._status_rollup_to_list({"commits": {"nodes": []}}) == []


def test_status_rollup_empty_when_rollup_missing():
    pr = {"commits": {"nodes": [{"commit": {"statusCheckRollup": None}}]}}
    assert rfs._status_rollup_to_list(pr) == []


# ---------------------------------------------------------------------------
# Normalization — output shape must match what `gh pr list --json ...` would have
# produced, since conformance.renovate.scan._parse_pr / _auto_merge_stats read it.
# ---------------------------------------------------------------------------


def test_normalize_open_pr_full_shape():
    pr = {
        "number": 42,
        "url": "https://github.com/atlanhq/atlan-mysql-app/pull/42",
        "title": "Update foo to v2",
        "headRefName": "renovate/foo-2.x",
        "labels": {"nodes": [{"name": "update:minor"}]},
        "mergeable": "MERGEABLE",
        "reviewDecision": "APPROVED",
        "autoMergeRequest": {"enabledAt": "2026-06-01T01:00:00Z"},
        "files": {"nodes": [{"path": "uv.lock"}]},
        "createdAt": "2026-06-01T00:00:00Z",
        "updatedAt": "2026-06-02T00:00:00Z",
        "isDraft": False,
        "body": "bumps foo",
        "commits": {
            "nodes": [
                {
                    "commit": {
                        "committedDate": "2026-06-02T00:00:00Z",
                        "statusCheckRollup": None,
                    }
                }
            ]
        },
    }
    out = rfs.normalize_open_pr(pr)
    assert out == {
        # No repo_modes passed → "unknown", which the classifier treats exactly as
        # it did before the field existed (single-repo dashboard runs skip
        # discovery and therefore always land here).
        "repoAutomergeMode": "unknown",
        "number": 42,
        "url": "https://github.com/atlanhq/atlan-mysql-app/pull/42",
        "title": "Update foo to v2",
        "headRefName": "renovate/foo-2.x",
        "labels": [{"name": "update:minor"}],
        "mergeable": "MERGEABLE",
        "autoMergeEnabled": True,
        "statusCheckRollup": [],
        "files": [{"path": "uv.lock"}],
        "createdAt": "2026-06-01T00:00:00Z",
        "updatedAt": "2026-06-02T00:00:00Z",
        "isDraft": False,
        "body": "bumps foo",
        "headCommittedAt": "2026-06-02T00:00:00Z",
        "uvLockText": "",
    }


def test_normalize_open_pr_defaults_for_missing_optional_fields():
    pr = {
        "number": 1,
        "url": "https://x/1",
        "title": "t",
        "createdAt": "2026-06-01T00:00:00Z",
        "updatedAt": "2026-06-01T00:00:00Z",
    }
    out = rfs.normalize_open_pr(pr)
    assert out["headRefName"] == ""
    assert out["labels"] == []
    assert out["files"] == []
    assert out["mergeable"] == "UNKNOWN"
    assert out["statusCheckRollup"] == []
    assert out["isDraft"] is False
    assert out["body"] == ""
    # No autoMergeRequest in the node → auto-merge is not armed.
    assert out["autoMergeEnabled"] is False
    # Never emit a bare None for fields conformance.renovate.scan reads with two-arg
    # dict.get(key, default) — an explicit null would bypass that default.
    for key in (
        "headRefName",
        "labels",
        "files",
        "mergeable",
        "isDraft",
        "body",
        "statusCheckRollup",
        "autoMergeEnabled",
        "headCommittedAt",
        "uvLockText",
    ):
        assert out[key] is not None


def test_normalize_merged_pr_maps_reviews():
    pr = {
        "reviews": {
            "nodes": [
                {
                    "state": "APPROVED",
                    "body": "**Renovate auto-approval:** ...",
                    "author": {"login": "atlan-ci"},
                },
            ]
        }
    }
    out = rfs.normalize_merged_pr(pr)
    assert out == {
        "mergedBy": {"login": None, "is_bot": False},
        "reviews": [
            {
                "state": "APPROVED",
                "body": "**Renovate auto-approval:** ...",
                "author": {"login": "atlan-ci"},
            },
        ],
    }


def test_normalize_merged_pr_marks_a_bot_merger():
    pr = {
        "mergedBy": {"__typename": "Bot", "login": "atlan-app-fleet"},
        "reviews": {"nodes": []},
    }
    assert rfs.normalize_merged_pr(pr)["mergedBy"] == {
        "login": "atlan-app-fleet",
        "is_bot": True,
    }
    person = {"mergedBy": {"__typename": "User", "login": "someone"}}
    assert rfs.normalize_merged_pr(person)["mergedBy"]["is_bot"] is False


def test_normalize_merged_pr_handles_missing_author():
    pr = {"reviews": {"nodes": [{"state": "COMMENTED", "body": None}]}}
    out = rfs.normalize_merged_pr(pr)
    assert out["reviews"][0]["author"] == {"login": None}


# ---------------------------------------------------------------------------
# Grouping + file writing
# ---------------------------------------------------------------------------


def test_group_by_repo():
    prs = [
        {"repository": {"nameWithOwner": "atlanhq/a"}, "number": 1},
        {"repository": {"nameWithOwner": "atlanhq/b"}, "number": 2},
        {"repository": {"nameWithOwner": "atlanhq/a"}, "number": 3},
    ]
    grouped = rfs.group_by_repo(prs, lambda pr: {"n": pr["number"]})
    assert grouped == {"atlanhq/a": [{"n": 1}, {"n": 3}], "atlanhq/b": [{"n": 2}]}


def test_slug_for():
    assert rfs.slug_for("atlanhq/atlan-mysql-app") == "atlanhq_atlan-mysql-app"


def test_write_repo_files_writes_empty_list_for_known_repo_with_no_prs(tmp_path: Path):
    rfs.write_repo_files({}, tmp_path, known_repos=["atlanhq/quiet-repo"])
    written = json.loads((tmp_path / "atlanhq_quiet-repo.json").read_text())
    assert written == []


def test_write_repo_files_writes_grouped_data(tmp_path: Path):
    grouped = {"atlanhq/busy-repo": [{"number": 1}]}
    rfs.write_repo_files(grouped, tmp_path, known_repos=["atlanhq/busy-repo"])
    written = json.loads((tmp_path / "atlanhq_busy-repo.json").read_text())
    assert written == [{"number": 1}]


def test_write_repo_files_falls_back_to_grouped_with_no_scope(tmp_path: Path):
    # No known_repos at all (the file was absent) can only mean "whatever the
    # search found" — there is no other scope available to honour.
    grouped = {"atlanhq/surprise-repo": [{"number": 7}]}
    rfs.write_repo_files(grouped, tmp_path, known_repos=None)
    written = json.loads((tmp_path / "atlanhq_surprise-repo.json").read_text())
    assert written == [{"number": 7}]


def test_write_repo_files_writes_nothing_for_an_empty_scope(tmp_path: Path):
    """An empty scope is a scope, not a missing one.

    Discovery returning zero repos is a failure — a 401 on `gh repo list` is
    indistinguishable from an empty fleet — so `[]` must NOT fall back to the
    org-wide search result. That fallback is how the 616-repo dashboard would
    come back: collapsed discovery, full dashboard of unrelated repos.
    """
    grouped = {f"atlanhq/unrelated-{i}": [{"number": i}] for i in range(5)}
    rfs.write_repo_files(grouped, tmp_path, known_repos=[])
    assert list(tmp_path.iterdir()) == []


def test_main_passes_none_when_the_known_repos_file_is_absent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """The None-vs-[] distinction has to survive argument parsing.

    `main` used to initialise known_repos to [], which merged "no file" into
    "empty scope" and put the fail-open back one layer down.
    """
    seen = {}

    def fake_run(**kwargs):
        seen["known_repos"] = kwargs["known_repos"]
        return {}, {}

    monkeypatch.setattr(rfs, "run", lambda **kw: fake_run(**kw))
    monkeypatch.setenv("GH_TOKEN", "t")

    argv = [
        "--org",
        "atlanhq",
        "--since",
        "2026-01-01",
        "--open-dir",
        str(tmp_path / "open"),
        "--merged-dir",
        str(tmp_path / "merged"),
        "--known-repos-file",
        str(tmp_path / "does-not-exist.json"),
    ]
    assert rfs.main(argv) == 0
    assert seen["known_repos"] is None

    (tmp_path / "empty.json").write_text("[]")
    argv[-1] = str(tmp_path / "empty.json")
    assert rfs.main(argv) == 0
    assert seen["known_repos"] == []


def test_write_repo_files_excludes_repos_outside_the_known_list(tmp_path: Path):
    """known_repos BOUNDS the output; grouped only supplies contents.

    The org-wide PR search returns every repo in the org with a Renovate PR, most
    of which are not consumers. Writing those put 449 unrelated repos on the
    dashboard (`AI-taskforce`, `Atlan11`, `CARAT`...).
    """
    grouped = {
        "atlanhq/atlan-mysql-app": [{"number": 1}],
        "atlanhq/AI-taskforce": [{"number": 2}],
        "atlanhq/CARAT": [{"number": 3}],
    }
    rfs.write_repo_files(grouped, tmp_path, known_repos=["atlanhq/atlan-mysql-app"])
    assert [p.name for p in sorted(tmp_path.iterdir())] == [
        "atlanhq_atlan-mysql-app.json"
    ]


def test_a_collapsed_discovery_yields_a_near_empty_dashboard(tmp_path: Path):
    """A broken discovery must be visible, not papered over.

    Discovery collapsing to 1 repo used to produce a FULL dashboard of the wrong
    repos, because the writer unioned the org-wide search in. One repo in means
    one repo out — which is what makes the breakage obvious.
    """
    grouped = {f"atlanhq/unrelated-{i}": [{"number": i}] for i in range(5)}
    grouped["atlanhq/application-sdk"] = [{"number": 99}]
    rfs.write_repo_files(grouped, tmp_path, known_repos=["atlanhq/application-sdk"])
    assert [p.name for p in tmp_path.iterdir()] == ["atlanhq_application-sdk.json"]


# ---------------------------------------------------------------------------
# End-to-end `run()` with a fake transport
# ---------------------------------------------------------------------------


def test_run_writes_open_and_merged_files(tmp_path: Path):
    open_dir = tmp_path / "open"
    merged_dir = tmp_path / "merged"

    def fake_post(token, payload):
        query = payload["query"]
        if "is:open" in query:
            return _page(
                [
                    {
                        "number": 1,
                        "url": "https://x/1",
                        "title": "t",
                        "createdAt": "2026-06-01T00:00:00Z",
                        "updatedAt": "2026-06-01T00:00:00Z",
                        "repository": {"nameWithOwner": "atlanhq/a"},
                    }
                ],
                has_next=False,
            )
        return _page(
            [
                {
                    "url": "https://x/2",
                    "repository": {"nameWithOwner": "atlanhq/a"},
                    "reviews": {"nodes": []},
                }
            ],
            has_next=False,
        )

    rfs.run(
        scope="org:atlanhq",
        since="2026-06-01",
        open_dir=open_dir,
        merged_dir=merged_dir,
        known_repos=["atlanhq/a", "atlanhq/b"],
        token="tok",
        post=fake_post,
    )

    assert json.loads((open_dir / "atlanhq_a.json").read_text())[0]["number"] == 1
    assert json.loads((open_dir / "atlanhq_b.json").read_text()) == []
    assert json.loads((merged_dir / "atlanhq_a.json").read_text()) == [
        {"mergedBy": {"login": None, "is_bot": False}, "reviews": []}
    ]
    assert json.loads((merged_dir / "atlanhq_b.json").read_text()) == []


# ---------------------------------------------------------------------------
# Lock-refusal candidate pre-filter + blob fetch (FND-782)
# ---------------------------------------------------------------------------


def _candidate(
    *,
    conclusion="FAILURE",
    paths=("uv.lock",),
    url="https://github.com/atlanhq/atlan-mysql-app/pull/7",
    branch="renovate/lock-file-maintenance",
):
    return {
        "url": url,
        "headRefName": branch,
        "repository": {"nameWithOwner": "atlanhq/atlan-mysql-app"},
        "files": {"nodes": [{"path": p} for p in paths]},
        "commits": {
            "nodes": [
                {
                    "commit": {
                        "committedDate": "2026-08-20T00:00:00Z",
                        "statusCheckRollup": {
                            "contexts": {
                                "nodes": [
                                    {
                                        "__typename": "CheckRun",
                                        "conclusion": conclusion,
                                        "status": "COMPLETED",
                                    }
                                ]
                            }
                        },
                    }
                }
            ]
        },
    }


def test_head_committed_at_read_from_last_commit():
    assert rfs._head_committed_at(_candidate()) == "2026-08-20T00:00:00Z"


def test_head_committed_at_empty_when_no_commits():
    assert rfs._head_committed_at({"commits": {"nodes": []}}) == ""


def test_lock_refusal_candidate_matches_red_lock_only_pr():
    assert rfs.lock_refusal_candidate(_candidate()) == "uv.lock"


def test_lock_refusal_candidate_matches_a_nested_lock():
    assert rfs.lock_refusal_candidate(_candidate(paths=("apps/api/uv.lock",))) == (
        "apps/api/uv.lock"
    )


def test_lock_refusal_candidate_skips_green_prs():
    # The overwhelming majority of lock PRs. Fetching their locks would be the
    # whole cost of this feature for none of the signal.
    assert rfs.lock_refusal_candidate(_candidate(conclusion="SUCCESS")) is None


def test_lock_refusal_candidate_skips_multi_file_diffs():
    assert (
        rfs.lock_refusal_candidate(_candidate(paths=("uv.lock", "pyproject.toml")))
        is None
    )


def test_lock_refusal_candidate_skips_non_lock_diffs():
    assert rfs.lock_refusal_candidate(_candidate(paths=("package-lock.json",))) is None


def test_fetch_lock_texts_attaches_only_to_candidates():
    prs = [_candidate(), _candidate(conclusion="SUCCESS", url="https://x/2")]
    calls = []

    def fake_post(token, payload):
        calls.append(payload["variables"])
        return {"data": {"repository": {"object": {"text": "[options]\n"}}}}

    assert rfs.fetch_lock_texts("tok", prs, fake_post) == 1
    assert calls == [
        {
            "owner": "atlanhq",
            "name": "atlan-mysql-app",
            "expression": "renovate/lock-file-maintenance:uv.lock",
        }
    ]
    assert prs[0]["uvLockText"] == "[options]\n"
    assert "uvLockText" not in prs[1]


def test_fetch_lock_texts_survives_an_unreadable_blob(
    capsys: pytest.CaptureFixture[str],
):
    # Deleted branch / permissions / an unexpected object type. The PR then
    # classifies exactly as it did before this signal existed.
    prs = [_candidate()]

    def fake_post(token, payload):
        return {"errors": [{"message": "Could not resolve to a Repository"}]}

    assert rfs.fetch_lock_texts("tok", prs, fake_post) == 0
    assert "uvLockText" not in prs[0]
    assert "could not read uv.lock" in capsys.readouterr().err


def test_fetch_lock_texts_skips_a_null_object():
    prs = [_candidate()]

    def fake_post(token, payload):
        return {"data": {"repository": {"object": None}}}

    assert rfs.fetch_lock_texts("tok", prs, fake_post) == 0
    assert "uvLockText" not in prs[0]


def test_fetch_lock_texts_caps_fetches_and_reports_what_it_skipped(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    monkeypatch.setattr(rfs, "MAX_LOCK_FETCHES", 2)
    prs = [_candidate(url=f"https://x/{i}") for i in range(4)]

    def fake_post(token, payload):
        return {"data": {"repository": {"object": {"text": "x"}}}}

    assert rfs.fetch_lock_texts("tok", prs, fake_post) == 2
    err = capsys.readouterr().err
    # No silent truncation: the ones that were dropped are named.
    assert "https://x/2" in err and "https://x/3" in err


def test_open_pr_fields_request_the_head_commit_date():
    # The clock the refusal signal expires against rides on a selection the query
    # already makes; a rename upstream would silently disable the signal.
    assert "committedDate" in rfs._OPEN_PR_FIELDS


def test_post_graphql_wraps_transport_errors_as_runtime_error(
    monkeypatch: pytest.MonkeyPatch,
):
    # urlopen raises URLError for DNS/connect failures. Left unwrapped it escapes
    # fetch_lock_texts' handler and one flaky blob fetch aborts the whole
    # dashboard update before any repo file is written.
    def boom(req, timeout=None):
        raise rfs.urllib.error.URLError("name resolution failed")

    monkeypatch.setattr(rfs.urllib.request, "urlopen", boom)
    try:
        # _post_graphql_once, not _post_graphql: the wrapping under test lives
        # there now, and going through the retry wrapper would sleep for real.
        rfs._post_graphql_once("tok", {"query": "{}"})
        assert False, "expected RuntimeError"
    except RuntimeError as exc:
        assert "name resolution failed" in str(exc)


def test_post_graphql_wraps_timeouts_as_runtime_error(monkeypatch: pytest.MonkeyPatch):
    # urlopen raises TimeoutError directly rather than wrapping it in URLError,
    # so it needs naming separately.
    def boom(req, timeout=None):
        raise TimeoutError("timed out")

    monkeypatch.setattr(rfs.urllib.request, "urlopen", boom)
    try:
        rfs._post_graphql_once("tok", {"query": "{}"})
        assert False, "expected RuntimeError"
    except RuntimeError as exc:
        assert "timed out" in str(exc)


def test_post_graphql_wraps_a_truncated_body_as_runtime_error(
    monkeypatch: pytest.MonkeyPatch,
):
    # GitHub closing the connection mid-body raises IncompleteRead from
    # resp.read(). It is not a URLError, so before this was wrapped it escaped
    # every handler and failed the whole dashboard run.
    class _Truncated:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def read(self):
            raise rfs.http.client.IncompleteRead(b"x" * 10, 5)

    monkeypatch.setattr(
        rfs.urllib.request, "urlopen", lambda req, timeout=None: _Truncated()
    )
    try:
        rfs._post_graphql_once("tok", {"query": "{}"})
        assert False, "expected RuntimeError"
    except RuntimeError as exc:
        assert "IncompleteRead" in str(exc)
        assert rfs._is_retryable(exc)


def test_post_graphql_wraps_a_reset_during_read_as_runtime_error(
    monkeypatch: pytest.MonkeyPatch,
):
    # A reset after the status line raises ConnectionResetError directly, unlike
    # a reset during connect, which urlopen wraps in URLError.
    class _Reset:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def read(self):
            raise ConnectionResetError(104, "Connection reset by peer")

    monkeypatch.setattr(
        rfs.urllib.request, "urlopen", lambda req, timeout=None: _Reset()
    )
    try:
        rfs._post_graphql_once("tok", {"query": "{}"})
        assert False, "expected RuntimeError"
    except RuntimeError as exc:
        assert rfs._is_retryable(exc)


def test_fetch_lock_texts_survives_a_transport_failure(
    capsys: pytest.CaptureFixture[str],
):
    # The whole point of the wrap: an enrichment pass degrades to "no signal for
    # this PR", never to a dashboard that skipped every repo.
    prs = [_candidate()]

    def flaky_post(token, payload):
        raise RuntimeError("GraphQL request failed: <urlopen error timed out>")

    assert rfs.fetch_lock_texts("tok", prs, flaky_post) == 0
    assert "uvLockText" not in prs[0]
    assert "could not read uv.lock" in capsys.readouterr().err


# --- transient-failure retry (FND-909) ------------------------------------
#
# Every scheduled renovate-dashboard run failed for ten days straight, all with
# `502 Bad Gateway` out of _post_graphql, because one transient GitHub-side
# failure aborted the whole fleet pass. A pass issues on the order of a hundred
# GraphQL calls, so meeting at least one 502 is close to certain.


class _ScriptedPost:
    """Stands in for _post_graphql_once, replaying a scripted list of outcomes.

    Each item is either an exception to raise or a dict to return, so a test can
    say "fail twice, then succeed" without touching the network.
    """

    def __init__(self, outcomes):
        self.outcomes = list(outcomes)
        self.calls = 0

    def __call__(self, token, payload):
        self.calls += 1
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


def _wrapped(status: int, reason: str = "Bad Gateway") -> RuntimeError:
    """A RuntimeError shaped exactly as _post_graphql_once normalises an HTTPError."""
    return RuntimeError(f"GraphQL request failed: {status} {reason}: <html>")


def test_retries_past_a_502_and_succeeds(monkeypatch: pytest.MonkeyPatch):
    # The exact failure that took the dashboard down for ten days.
    post = _ScriptedPost([_wrapped(502), _wrapped(502), {"data": {"ok": True}}])
    monkeypatch.setattr(rfs, "_post_graphql_once", post)
    slept = []

    result = rfs._post_graphql("tok", {}, sleep=slept.append)

    assert result == {"data": {"ok": True}}
    assert post.calls == 3
    assert slept == [15.0, 30.0]  # exponential, and it really did back off


def test_retry_gives_up_at_the_attempt_cap(monkeypatch: pytest.MonkeyPatch):
    # A sustained outage still fails the run rather than retrying forever.
    post = _ScriptedPost([_wrapped(502)] * rfs.GRAPHQL_ATTEMPTS)
    monkeypatch.setattr(rfs, "_post_graphql_once", post)

    try:
        rfs._post_graphql("tok", {}, sleep=lambda _: None)
        assert False, "expected RuntimeError"
    except RuntimeError as exc:
        assert "502" in str(exc)
    assert post.calls == rfs.GRAPHQL_ATTEMPTS


def test_retry_covers_every_transient_status(monkeypatch: pytest.MonkeyPatch):
    # 500/503/504 are the same class of GitHub-side blip as 502.
    for status in (500, 503, 504):
        post = _ScriptedPost([_wrapped(status), {"ok": 1}])
        monkeypatch.setattr(rfs, "_post_graphql_once", post)

        assert rfs._post_graphql("tok", {}, sleep=lambda _: None) == {"ok": 1}
        assert post.calls == 2, f"{status} should have been retried"


def test_does_not_retry_an_auth_failure(monkeypatch: pytest.MonkeyPatch):
    # A 401 fails identically every attempt; retrying only delays the report.
    post = _ScriptedPost([_wrapped(401, "Unauthorized")])
    monkeypatch.setattr(rfs, "_post_graphql_once", post)

    try:
        rfs._post_graphql("tok", {}, sleep=lambda _: None)
        assert False, "expected RuntimeError"
    except RuntimeError as exc:
        assert "401" in str(exc)
    assert post.calls == 1


def test_does_not_retry_a_malformed_query(monkeypatch: pytest.MonkeyPatch):
    # 422 means the query is wrong — a human's problem, not the network's.
    post = _ScriptedPost([_wrapped(422, "Unprocessable Entity")])
    monkeypatch.setattr(rfs, "_post_graphql_once", post)

    try:
        rfs._post_graphql("tok", {}, sleep=lambda _: None)
        assert False, "expected RuntimeError"
    except RuntimeError as exc:
        assert "422" in str(exc)
    assert post.calls == 1


# --- rate-limit retry (FND-3214) -------------------------------------------
#
# The one-day merged window raised a pass from 10 merged searches to 62, and two
# runs in three then died on a secondary-rate-limit 403 — which skipped the
# auto-merge re-arm step behind it. These go through the real urlopen ->
# _post_graphql_once -> _post_graphql path, because the classification depends
# on the HTTPError's status, headers and body, which a pre-wrapped RuntimeError
# would not carry.

_SECONDARY_LIMIT_BODY = (
    b'{"message": "You have exceeded a secondary rate limit. Please wait a few '
    b'minutes before you try again."}'
)


def _http_error(status: int, body: bytes, headers: dict | None = None):
    hdrs = email.message.Message()
    for key, value in (headers or {}).items():
        hdrs[key] = value
    return rfs.urllib.error.HTTPError(
        rfs.GRAPHQL_URL, status, "Forbidden", hdrs, io.BytesIO(body)
    )


class _TruncatedBody(io.RawIOBase):
    """An HTTPError body whose connection closes before it is fully read."""

    def read(self, *args):
        raise rfs.http.client.IncompleteRead(b"{", 40)


def _truncated_http_error(status: int):
    return rfs.urllib.error.HTTPError(
        rfs.GRAPHQL_URL, status, "Error", email.message.Message(), _TruncatedBody()
    )


def test_a_truncated_error_body_keeps_its_status_and_retries(
    monkeypatch: pytest.MonkeyPatch,
):
    # A 502 whose body is cut short must still classify as a 502. Before, the
    # IncompleteRead escaped the HTTPError handler and bypassed retry entirely.
    def boom(req, timeout=None):
        raise _truncated_http_error(502)

    monkeypatch.setattr(rfs.urllib.request, "urlopen", boom)
    try:
        rfs._post_graphql_once("tok", {"query": "{}"})
        assert False, "expected RuntimeError"
    except RuntimeError as exc:
        assert "failed: 502 " in str(exc)
        assert rfs._is_retryable(exc)


def test_a_truncated_error_body_does_not_make_an_auth_failure_retryable(
    monkeypatch: pytest.MonkeyPatch,
):
    def boom(req, timeout=None):
        raise _truncated_http_error(401)

    monkeypatch.setattr(rfs.urllib.request, "urlopen", boom)
    try:
        rfs._post_graphql_once("tok", {"query": "{}"})
        assert False, "expected RuntimeError"
    except RuntimeError as exc:
        assert "failed: 401 " in str(exc)
        assert not rfs._is_retryable(exc)


class _ScriptedUrlopen:
    """Stands in for urlopen: raises each scripted HTTPError, then succeeds."""

    def __init__(self, errors):
        self.errors = list(errors)
        self.calls = 0

    def __call__(self, req, timeout=None):
        self.calls += 1
        if self.errors:
            raise self.errors.pop(0)
        return io.BytesIO(b'{"data": {"ok": true}}')


def test_retries_a_secondary_rate_limit_after_a_minute(monkeypatch: pytest.MonkeyPatch):
    # The exact failure: 403, no retry headers, "secondary rate limit" in the body.
    urlopen = _ScriptedUrlopen([_http_error(403, _SECONDARY_LIMIT_BODY)])
    monkeypatch.setattr(rfs.urllib.request, "urlopen", urlopen)
    slept = []

    assert rfs._post_graphql("tok", {}, sleep=slept.append) == {"data": {"ok": True}}
    assert urlopen.calls == 2
    # GitHub's floor for a secondary limit with no header hint — not the 1s
    # 5xx backoff, which would just trip the limit again.
    assert slept == [60.0]


def test_retries_an_abuse_detection_403(monkeypatch: pytest.MonkeyPatch):
    # GitHub's older wording for the same limit carries no "rate limit" text.
    body = b'{"message": "You have triggered an abuse detection mechanism."}'
    urlopen = _ScriptedUrlopen([_http_error(403, body)])
    monkeypatch.setattr(rfs.urllib.request, "urlopen", urlopen)
    slept = []

    assert rfs._post_graphql("tok", {}, sleep=slept.append) == {"data": {"ok": True}}
    assert slept == [60.0]


def test_rate_limit_backoff_grows_exponentially(monkeypatch: pytest.MonkeyPatch):
    urlopen = _ScriptedUrlopen(
        [_http_error(403, _SECONDARY_LIMIT_BODY) for _ in range(3)]
    )
    monkeypatch.setattr(rfs.urllib.request, "urlopen", urlopen)
    slept = []

    rfs._post_graphql("tok", {}, sleep=slept.append)

    assert slept == [60.0, 120.0, 240.0]


def test_rate_limit_honours_a_longer_retry_after(monkeypatch: pytest.MonkeyPatch):
    urlopen = _ScriptedUrlopen(
        [_http_error(403, _SECONDARY_LIMIT_BODY, {"Retry-After": "90"})]
    )
    monkeypatch.setattr(rfs.urllib.request, "urlopen", urlopen)
    slept = []

    rfs._post_graphql("tok", {}, sleep=slept.append)

    assert slept == [90.0]


def test_rate_limit_wait_is_capped(monkeypatch: pytest.MonkeyPatch):
    # An hour-long hint would outlive the job; clamp, and let the attempt cap
    # fail the run with the real 403 if the limit really has not cleared.
    urlopen = _ScriptedUrlopen([_http_error(429, b"{}", {"Retry-After": "3600"})])
    monkeypatch.setattr(rfs.urllib.request, "urlopen", urlopen)
    slept = []

    rfs._post_graphql("tok", {}, sleep=slept.append)

    assert slept == [rfs._RATE_LIMIT_MAX_WAIT_SECONDS]


def test_rate_limit_gives_up_at_the_attempt_cap(monkeypatch: pytest.MonkeyPatch):
    urlopen = _ScriptedUrlopen(
        [_http_error(403, _SECONDARY_LIMIT_BODY) for _ in range(rfs.GRAPHQL_ATTEMPTS)]
    )
    monkeypatch.setattr(rfs.urllib.request, "urlopen", urlopen)

    try:
        rfs._post_graphql("tok", {}, sleep=lambda _: None)
        assert False, "expected RuntimeError"
    except RuntimeError as exc:
        assert "secondary rate limit" in str(exc)
    assert urlopen.calls == rfs.GRAPHQL_ATTEMPTS


def test_does_not_retry_a_403_that_is_not_a_rate_limit(monkeypatch: pytest.MonkeyPatch):
    # A token without access fails identically every time — still one attempt.
    urlopen = _ScriptedUrlopen(
        [_http_error(403, b'{"message": "Resource not accessible by integration"}')]
    )
    monkeypatch.setattr(rfs.urllib.request, "urlopen", urlopen)

    try:
        rfs._post_graphql("tok", {}, sleep=lambda _: None)
        assert False, "expected RuntimeError"
    except RuntimeError as exc:
        assert "Resource not accessible" in str(exc)
    assert urlopen.calls == 1


def test_rate_limit_hint_reads_the_primary_quota_reset():
    hdrs = email.message.Message()
    hdrs["x-ratelimit-remaining"] = "0"
    hdrs["x-ratelimit-reset"] = "1200"

    assert rfs._rate_limit_hint(hdrs, now=1000.0) == 200.0
    assert rfs._is_rate_limited(403, hdrs, "{}")


def test_rate_limit_hint_ignores_reset_while_quota_remains():
    hdrs = email.message.Message()
    hdrs["x-ratelimit-remaining"] = "4000"
    hdrs["x-ratelimit-reset"] = "1200"

    assert rfs._rate_limit_hint(hdrs, now=1000.0) is None
    assert not rfs._is_rate_limited(403, hdrs, "{}")


def test_retries_a_transport_failure(monkeypatch: pytest.MonkeyPatch):
    # Connection reset / DNS blip carries no status but is the same transient.
    post = _ScriptedPost(
        [
            RuntimeError("GraphQL request failed: <urlopen error [Errno 104] reset>"),
            {"ok": 1},
        ]
    )
    monkeypatch.setattr(rfs, "_post_graphql_once", post)

    assert rfs._post_graphql("tok", {}, sleep=lambda _: None) == {"ok": 1}
    assert post.calls == 2


def test_retries_a_read_timeout(monkeypatch: pytest.MonkeyPatch):
    post = _ScriptedPost(
        [
            RuntimeError("GraphQL request failed: The read operation timed out"),
            {"ok": 1},
        ]
    )
    monkeypatch.setattr(rfs, "_post_graphql_once", post)

    assert rfs._post_graphql("tok", {}, sleep=lambda _: None) == {"ok": 1}
    assert post.calls == 2


def test_retries_a_truncated_response(monkeypatch: pytest.MonkeyPatch):
    post = _ScriptedPost(
        [
            RuntimeError(
                "GraphQL response cut short: IncompleteRead: "
                "IncompleteRead(211544 bytes read, 135875 more expected)"
            ),
            {"ok": 1},
        ]
    )
    monkeypatch.setattr(rfs, "_post_graphql_once", post)

    assert rfs._post_graphql("tok", {}, sleep=lambda _: None) == {"ok": 1}
    assert post.calls == 2


class _Body:
    """A urlopen response whose body is ``payload`` as JSON."""

    def __init__(self, payload):
        self.raw = json.dumps(payload).encode()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self):
        return self.raw


# The 2026-10-21 16:32 run: HTTP 200, and the failure in the body (FND-4240).
_SERVER_ERROR = {
    "errors": [
        {
            "message": "Something went wrong while executing your query on "
            "2026-10-21T16:34:12Z. Please include `0000:0000:0000000:0000000:"
            "00000000` when reporting this issue."
        }
    ]
}


def test_retries_a_server_error_delivered_in_the_body(monkeypatch: pytest.MonkeyPatch):
    bodies = [_SERVER_ERROR, {"data": {"ok": True}}]
    monkeypatch.setattr(
        rfs.urllib.request, "urlopen", lambda req, timeout=None: _Body(bodies.pop(0))
    )
    slept = []

    assert rfs._post_graphql("tok", {}, sleep=slept.append) == {"data": {"ok": True}}
    assert slept == [rfs._BACKOFF_BASE_SECONDS]


def test_a_server_error_in_the_body_still_fails_at_the_attempt_cap(
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setattr(
        rfs.urllib.request, "urlopen", lambda req, timeout=None: _Body(_SERVER_ERROR)
    )
    try:
        rfs._post_graphql("tok", {}, sleep=lambda _: None)
        assert False, "expected RuntimeError"
    except RuntimeError as exc:
        assert "Something went wrong" in str(exc)


def test_a_query_error_in_the_body_is_not_retried(monkeypatch: pytest.MonkeyPatch):
    # A field that does not exist fails identically every attempt; it reaches
    # fetch_all_prs, which raises on it as before.
    calls = []
    query_error = {
        "errors": [{"message": "Field 'nope' doesn't exist on type 'PullRequest'"}]
    }

    def urlopen(req, timeout=None):
        calls.append(req)
        return _Body(query_error)

    monkeypatch.setattr(rfs.urllib.request, "urlopen", urlopen)
    assert rfs._post_graphql("tok", {}, sleep=lambda _: None) == query_error
    assert len(calls) == 1


def test_a_mixed_error_body_is_not_retried(monkeypatch: pytest.MonkeyPatch):
    # Only an all-server-error body is GitHub's fault; one query error in the
    # list means the query is wrong too.
    mixed = {
        "errors": [*_SERVER_ERROR["errors"], {"message": "Field 'nope' doesn't exist"}]
    }
    monkeypatch.setattr(
        rfs.urllib.request, "urlopen", lambda req, timeout=None: _Body(mixed)
    )
    assert rfs._post_graphql("tok", {}, sleep=lambda _: None) == mixed


def test_a_successful_first_attempt_never_sleeps(monkeypatch: pytest.MonkeyPatch):
    # The happy path must not pay for the retry machinery.
    post = _ScriptedPost([{"data": {}}])
    monkeypatch.setattr(rfs, "_post_graphql_once", post)
    slept = []

    rfs._post_graphql("tok", {}, sleep=slept.append)

    assert post.calls == 1
    assert slept == []


def test_retry_warns_so_a_degraded_run_is_visible(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    # A run that only succeeded after three retries is healthy-but-degraded, and
    # worth seeing before it becomes a run that fails outright.
    post = _ScriptedPost([_wrapped(502), {"ok": 1}])
    monkeypatch.setattr(rfs, "_post_graphql_once", post)

    rfs._post_graphql("tok", {}, sleep=lambda _: None)

    assert "::warning::GraphQL attempt 1/4 failed" in capsys.readouterr().err


def test_retry_is_wired_into_the_default_post_fn():
    # fetch_all_prs and fetch_lock_texts default their `post` argument, so a fix
    # that retried in a function nothing called would leave the outage in place.
    for fn in (rfs.fetch_all_prs, rfs.fetch_lock_texts):
        default = inspect.signature(fn).parameters["post"].default
        assert default is rfs._post_graphql, f"{fn.__name__} bypasses the retry"


# --- query cost + the 1000-result search cap (FND-909) --------------------
#
# Two independent faults, both measured against the live fleet on 2026-08-29,
# both of which failed every scheduled dashboard run:
#
#   1. The open-PR query cost too much. PAGE_SIZE=100 -> 502, 50 -> 504 "we
#      couldn't respond in time", 25 -> OK. Removing files(first:100) let 100
#      through, so the nested file connection is the dominant term.
#   2. The combined org-wide search had outgrown the API's ~1000-result cap
#      (open 1003, merged 1020), so even a cheap-enough query returned a
#      silently truncated fleet.
#
# The retry added earlier could not help with either: both are deterministic.


def test_open_page_size_stays_under_the_measured_ceiling():
    # 50 returned 504 and 100 returned 502 against the real API. Anything above
    # the measured-good 25 is a regression that only shows up in production.
    assert rfs.OPEN_PAGE_SIZE <= 25


def test_payload_honours_an_explicit_page_size():
    payload = rfs.build_graphql_payload("q", "number", after=None, page_size=25)
    assert "first: 25" in payload["query"]


def test_payload_falls_back_to_the_module_default():
    payload = rfs.build_graphql_payload("q", "number", after=None)
    assert f"first: {rfs.PAGE_SIZE}" in payload["query"]


def test_fetch_all_prs_threads_the_page_size_through():
    # A page size that stopped at build_graphql_payload's signature would leave
    # the 502 in place while every unit test still passed.
    seen = []

    def fake_post(token, payload):
        seen.append(payload["query"])
        return _page([{"number": 1, "url": "u1"}], has_next=False)

    rfs.fetch_all_prs("tok", "q", "number", post=fake_post, page_size=25)
    assert "first: 25" in seen[0]


def test_fetch_by_author_issues_one_query_per_author():
    # One combined OR query is what breached the cap; the split is the fix.
    queries = []

    def fake_post(token, payload):
        queries.append(payload["query"])
        return _page([{"number": 1, "url": f"u{len(queries)}"}], has_next=False)

    rfs.fetch_prs_by_author("tok", "org:atlanhq", "is:open", "number", post=fake_post)

    assert len(queries) == len(rfs.RENOVATE_PR_AUTHORS)
    for author in rfs.RENOVATE_PR_AUTHORS:
        assert any(f"author:{author}" in q for q in queries), author
    # Each slice names exactly one author — an OR would defeat the whole point.
    for q in queries:
        assert sum(f"author:{a}" in q for a in rfs.RENOVATE_PR_AUTHORS) == 1


def test_fetch_by_author_concatenates_every_slice():
    pages = [
        _page([{"number": 1, "url": "u1"}], has_next=False),
        _page([{"number": 2, "url": "u2"}], has_next=False),
    ]

    def fake_post(token, payload):
        return pages.pop(0)

    result = rfs.fetch_prs_by_author(
        "tok", "org:atlanhq", "is:open", "number", post=fake_post
    )
    assert [pr["number"] for pr in result] == [1, 2]


def test_fetch_by_author_deduplicates_across_slices():
    # Defensive: GitHub cannot attribute one PR to two authors today, but a
    # double-counted PR would inflate every number on the dashboard.
    pages = [
        _page([{"number": 1, "url": "same"}], has_next=False),
        _page([{"number": 1, "url": "same"}], has_next=False),
    ]

    def fake_post(token, payload):
        return pages.pop(0)

    result = rfs.fetch_prs_by_author(
        "tok", "org:atlanhq", "is:open", "number", post=fake_post
    )
    assert len(result) == 1


def test_fetch_by_author_still_raises_when_one_slice_is_truncated():
    # The fleet keeps growing. When a single author's slice breaches the cap in
    # turn, that must fail loudly rather than report a partial fleet.
    capped = [{"number": n, "url": f"u{n}"} for n in range(rfs.SEARCH_RESULT_CAP)]

    def fake_post(token, payload):
        return _page(capped, has_next=False, issue_count=1500)

    try:
        rfs.fetch_prs_by_author(
            "tok", "org:atlanhq", "is:open", "number", post=fake_post
        )
        assert False, "expected RuntimeError"
    except RuntimeError as exc:
        assert "cap" in str(exc).lower()


def test_the_scan_entrypoint_uses_the_sliced_fetch_with_measured_page_sizes():
    # The wiring pin. A fix that lives in a function the entrypoint never calls
    # would leave the outage exactly where it was, and every test above would
    # still pass. Read the source rather than trusting the call site by eye.
    source = inspect.getsource(rfs.run)
    assert "fetch_prs_by_author" in source
    assert "fetch_all_prs(" not in source, "run must not use the unsliced fetch"
    assert "OPEN_PAGE_SIZE" in source
    assert "MERGED_PAGE_SIZE" in source


def test_main_delegates_to_run():
    # The pin above reads run(); this is what makes run() the real entrypoint.
    assert "run(" in inspect.getsource(rfs.main)


# ---------------------------------------------------------------------------
# Repo auto-merge mode stamp
# ---------------------------------------------------------------------------
#
# Discovery's {repo: mode} map rides onto each open PR record so the classifier
# can separate "this repo never arms auto-merge by policy" from "Renovate failed
# to arm this PR". Unknown must stay inert: it is what single-repo runs (which
# skip discovery) and any stored scan predating the field produce.


def test_normalize_open_pr_stamps_the_repos_automerge_mode():
    pr = {
        "number": 1,
        "url": "https://x/1",
        "title": "t",
        "createdAt": "2026-06-01T00:00:00Z",
        "updatedAt": "2026-06-01T00:00:00Z",
        "repository": {"nameWithOwner": "atlanhq/atlan-soft-app"},
    }
    out = rfs.normalize_open_pr(pr, {"atlanhq/atlan-soft-app": "soft"})
    assert out["repoAutomergeMode"] == "soft"


def test_normalize_open_pr_stamps_unknown_for_a_repo_outside_the_map():
    # A repo the modes file does not mention must not inherit another repo's
    # verdict or default to "auto" — either would assert a policy nobody read.
    pr = {
        "number": 1,
        "url": "https://x/1",
        "title": "t",
        "createdAt": "2026-06-01T00:00:00Z",
        "updatedAt": "2026-06-01T00:00:00Z",
        "repository": {"nameWithOwner": "atlanhq/atlan-unlisted-app"},
    }
    out = rfs.normalize_open_pr(pr, {"atlanhq/atlan-mysql-app": "auto"})
    assert out["repoAutomergeMode"] == "unknown"


def test_run_stamps_modes_onto_the_written_open_pr_files(tmp_path: Path):
    # End to end through run(): the map has to reach the per-repo files, which is
    # the only path the dashboard actually reads.
    open_dir = tmp_path / "open"
    merged_dir = tmp_path / "merged"

    def fake_post(token, payload):
        if "is:open" in payload["query"]:
            return _page(
                [
                    {
                        "number": 1,
                        "url": "https://x/1",
                        "title": "t",
                        "createdAt": "2026-06-01T00:00:00Z",
                        "updatedAt": "2026-06-01T00:00:00Z",
                        "repository": {"nameWithOwner": "atlanhq/a"},
                    }
                ],
                has_next=False,
            )
        return _page([], has_next=False)

    rfs.run(
        scope="org:atlanhq",
        since="2026-06-01",
        open_dir=open_dir,
        merged_dir=merged_dir,
        known_repos=["atlanhq/a"],
        token="tok",
        post=fake_post,
        repo_modes={"atlanhq/a": "auto"},
    )

    written = json.loads((open_dir / "atlanhq_a.json").read_text())
    assert [pr["repoAutomergeMode"] for pr in written] == ["auto"]


# ---------------------------------------------------------------------------
# Merged-search date windows
# ---------------------------------------------------------------------------
#
# Author slicing alone stopped fitting under the search API's 1000-result cap on
# 2026-09-17: `app/atlan-app-fleet is:merged` over the dashboard's 30-day window
# matched 1366, and every scheduled full-fleet run died on the truncation guard.


def test_merged_date_windows_tile_the_range_without_overlap():
    windows = rfs.merged_date_windows("2026-09-01", "2026-09-21", window_days=7)
    assert windows == [
        "is:merged merged:2026-09-01..2026-09-07",
        "is:merged merged:2026-09-08..2026-09-14",
        "is:merged merged:2026-09-15..2026-09-21",
    ]


def test_merged_date_windows_are_inclusive_at_both_ends():
    # GitHub's merged:A..B includes both endpoints, so consecutive windows must
    # start the day AFTER the previous one ends. A shared boundary date would
    # double-count every PR merged on it.
    windows = rfs.merged_date_windows("2026-09-01", "2026-09-14", window_days=7)
    ends = [w.split("..")[1] for w in windows]
    starts = [w.split(":")[-1].split("..")[0] for w in windows]
    assert ends[0] == "2026-09-07" and starts[1] == "2026-09-08"


def test_merged_date_windows_truncates_the_last_window_at_until():
    # The tail must not query into the future: a window ending after `until`
    # would quietly widen the reported period.
    windows = rfs.merged_date_windows("2026-09-01", "2026-09-10", window_days=7)
    assert windows[-1] == "is:merged merged:2026-09-08..2026-09-10"


def test_merged_date_windows_covers_a_single_day():
    windows = rfs.merged_date_windows("2026-09-10", "2026-09-10", window_days=7)
    assert windows == ["is:merged merged:2026-09-10..2026-09-10"]


def test_merged_date_windows_never_returns_empty_on_clock_skew():
    # `since` computed on a machine a few hours ahead of the one evaluating
    # `until` must still scan a day, not nothing.
    windows = rfs.merged_date_windows("2026-09-11", "2026-09-10", window_days=7)
    assert windows == ["is:merged merged:2026-09-11..2026-09-11"]


def test_merged_date_windows_defaults_until_to_today(monkeypatch: pytest.MonkeyPatch):
    # Frozen, so "today" is one reading of the clock, not two across midnight.
    freeze_clock(monkeypatch, rfs, datetime(2026, 9, 10, 12, 0, tzinfo=UTC))
    windows = rfs.merged_date_windows("2026-01-01", None, window_days=365_000)
    assert windows[-1] == "is:merged merged:2026-01-01..2026-09-10"


def test_fetch_merged_prs_defaults_to_one_query_per_day():
    # Every other test passes window_days explicitly, so none of them would
    # notice the default widening back to a span that blew the cap: the fleet
    # peaked at 884 merges in 2 days (2026-09-21..22), 471 in one.
    queries = []

    def fake_post(token, payload):
        queries.append(payload["query"])
        return _page([], has_next=False)

    rfs.fetch_merged_prs(
        "tok", "org:atlanhq", "2026-09-21", "number", post=fake_post, until="2026-09-22"
    )
    assert sum("merged:2026-09-21..2026-09-21" in q for q in queries) == 2
    assert sum("merged:2026-09-22..2026-09-22" in q for q in queries) == 2
    assert len(queries) == 4


def test_fetch_merged_prs_queries_each_window_once_per_author():
    queries = []

    def fake_post(token, payload):
        queries.append(payload["query"])
        return _page([], has_next=False)

    rfs.fetch_merged_prs(
        "tok",
        "org:atlanhq",
        "2026-09-01",
        "number",
        post=fake_post,
        window_days=7,
        until="2026-09-14",
    )
    # 2 windows x 2 Renovate authors.
    assert len(queries) == 4
    assert sum("merged:2026-09-01..2026-09-07" in q for q in queries) == 2
    assert sum("merged:2026-09-08..2026-09-14" in q for q in queries) == 2
    # The open-ended form is what blew the cap; it must not survive anywhere.
    assert not any("merged:>=" in q for q in queries)


def test_fetch_merged_prs_unions_the_windows():
    def fake_post(token, payload):
        query = payload["query"]
        if "2026-09-01..2026-09-07" in query and "app/renovate" in query:
            return _page([{"url": "https://x/1"}], has_next=False)
        if "2026-09-08..2026-09-14" in query and "app/renovate" in query:
            return _page([{"url": "https://x/2"}], has_next=False)
        return _page([], has_next=False)

    out = rfs.fetch_merged_prs(
        "tok",
        "org:atlanhq",
        "2026-09-01",
        "number",
        post=fake_post,
        window_days=7,
        until="2026-09-14",
    )
    assert [pr["url"] for pr in out] == ["https://x/1", "https://x/2"]


def test_fetch_merged_prs_dedupes_a_pr_seen_in_two_windows():
    # Windows are disjoint by construction, so this can only happen via a
    # slicing bug — which must not silently inflate every merged-PR number.
    def fake_post(token, payload):
        return _page([{"url": "https://x/dup"}], has_next=False)

    out = rfs.fetch_merged_prs(
        "tok",
        "org:atlanhq",
        "2026-09-01",
        "number",
        post=fake_post,
        window_days=7,
        until="2026-09-14",
    )
    assert [pr["url"] for pr in out] == ["https://x/dup"]


def test_fetch_merged_prs_still_raises_when_ONE_window_is_truncated():
    # The cap guard stays loud rather than being absorbed by an adaptive retry:
    # one author merging >1000 PRs inside a single window is a fact a human
    # should read, and --merged-window-days is the knob.
    capped = [{"url": f"u{n}"} for n in range(rfs.SEARCH_RESULT_CAP)]

    def fake_post(token, payload):
        return _page(capped, has_next=False, issue_count=1366)

    try:
        rfs.fetch_merged_prs(
            "tok",
            "org:atlanhq",
            "2026-09-01",
            "number",
            post=fake_post,
            window_days=7,
            until="2026-09-14",
        )
        assert False, "expected RuntimeError"
    except RuntimeError as exc:
        assert "1366" in str(exc)


def test_run_uses_windowed_merged_queries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    # The live regression, end to end: before windowing, run() issued
    # `is:merged merged:>=<since>` once per author and the 30-day fleet volume
    # tripped the cap guard, failing every scheduled dashboard run.
    # Frozen: `since` and run()'s default `until` would otherwise be two clock
    # readings, and a midnight between them adds a 32nd window.
    at = freeze_clock(monkeypatch, rfs, datetime(2026, 9, 10, 12, 0, tzinfo=UTC))
    queries = []

    def fake_post(token, payload):
        queries.append(payload["query"])
        return _page([], has_next=False)

    rfs.run(
        scope="org:atlanhq",
        since=(at.date() - timedelta(days=30)).isoformat(),
        open_dir=tmp_path / "open",
        merged_dir=tmp_path / "merged",
        known_repos=[],
        token="tok",
        post=fake_post,
    )

    merged_queries = [q for q in queries if "is:merged" in q]
    assert not any("merged:>=" in q for q in merged_queries)
    # today-30..today inclusive is 31 days; at the 1-day default that is 31
    # windows, x2 authors.
    assert len(merged_queries) == 62


# ---------------------------------------------------------------------------
# Open-PR field set (FND-5745)
# ---------------------------------------------------------------------------


def test_open_pr_fields_do_not_request_review_decision() -> None:
    # Second-slowest field on a page that runs into GitHub's ~10s timeout, and
    # nothing reads it. Re-adding it should be a deliberate, re-timed choice.
    # test_normalize_open_pr_full_shape pins the output side.
    assert "reviewDecision" not in rfs._OPEN_PR_FIELDS


def test_open_pr_fields_still_request_files() -> None:
    # The classifier's NON_DEP_FILES and lock-refusal rules need every file.
    assert "files(first: 100)" in rfs._OPEN_PR_FIELDS


# ---------------------------------------------------------------------------
# Merged-window cache (FND-5745)
# ---------------------------------------------------------------------------


def _window_post(calls: list[str]):
    """Fake transport: one PR per window and author, named after both."""

    def fake_post(token: str, payload: dict[str, str]):
        query = payload["query"]
        calls.append(query)
        match = re.search(r"merged:(\d{4}-\d\d-\d\d\.\.\d{4}-\d\d-\d\d)", query)
        assert match is not None
        window = match[1]
        author = "fleet" if "atlan-app-fleet" in query else "mend"
        return _page([{"url": f"{window}/{author}"}], has_next=False)

    return fake_post


def _fetch_with_cache(
    cache_dir: Path | None,
    calls: list[str],
    until: str = "2026-09-10",
    since: str = "2026-09-01",
    scope: str = "org:atlanhq",
    fields: str = "url",
) -> list[dict[str, str]]:
    return rfs.fetch_merged_prs(
        "tok",
        scope,
        since,
        fields,
        post=_window_post(calls),
        until=until,
        cache_dir=cache_dir,
    )


def test_merged_cache_second_run_fetches_only_the_recent_windows(
    tmp_path: Path,
) -> None:
    first_calls: list[str] = []
    first = _fetch_with_cache(tmp_path, first_calls)
    assert len(first_calls) == 20  # 10 days x 2 authors

    second_calls: list[str] = []
    second = _fetch_with_cache(tmp_path, second_calls)

    # Only the last MERGED_CACHE_REFETCH_DAYS windows (09-09, 09-10) go out.
    fetched = sorted({q.split("merged:")[1][:22] for q in second_calls})
    assert fetched == ["2026-09-09..2026-09-09", "2026-09-10..2026-09-10"]
    assert len(second_calls) == 2 * rfs.MERGED_CACHE_REFETCH_DAYS
    # And the answer is the same PR set, in the same order.
    assert [n["url"] for n in second] == [n["url"] for n in first]


def test_merged_cache_never_stores_a_recent_window(tmp_path: Path) -> None:
    _fetch_with_cache(tmp_path, [])
    names = sorted(p.name for p in tmp_path.glob("*.json"))
    assert len(names) == 8  # 09-01..09-08
    # Plain file names: no ':' from the "org:" scope prefix.
    assert all(re.fullmatch(r"[A-Za-z0-9._-]+", n) for n in names)
    assert not any("2026-09-09" in n or "2026-09-10" in n for n in names)


def test_merged_cache_is_pruned_to_the_current_range(tmp_path: Path) -> None:
    _fetch_with_cache(tmp_path, [])
    # A day later the range slides by one: 09-01 drops out, 09-09 becomes cacheable.
    _fetch_with_cache(tmp_path, [], until="2026-09-11", since="2026-09-02")
    names = sorted(p.name for p in tmp_path.glob("*.json"))
    assert len(names) == 8  # 09-02..09-09
    assert not any("2026-09-01" in n for n in names)
    assert any("2026-09-09_2026-09-09" in n for n in names)


def test_merged_cache_misses_when_the_field_set_changes(tmp_path: Path) -> None:
    _fetch_with_cache(tmp_path, [])
    calls: list[str] = []
    _fetch_with_cache(tmp_path, calls, fields="url mergedBy { login }")
    assert len(calls) == 20
    # The old field set's entries are pruned, not left to accumulate.
    assert len(list(tmp_path.glob("*.json"))) == 8


def test_merged_cache_is_keyed_by_scope(tmp_path: Path) -> None:
    _fetch_with_cache(tmp_path, [])
    calls: list[str] = []
    _fetch_with_cache(tmp_path, calls, scope="repo:atlanhq/atlan-mysql-app")
    assert len(calls) == 20


def test_an_unreadable_cache_entry_is_fetched_again(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _fetch_with_cache(tmp_path, [])
    victim = sorted(tmp_path.glob("*.json"))[0]
    victim.write_text("{not json")
    calls: list[str] = []
    out = _fetch_with_cache(tmp_path, calls)
    assert len(calls) == 2 * (rfs.MERGED_CACHE_REFETCH_DAYS + 1)
    assert "2026-09-01..2026-09-01/fleet" in [n["url"] for n in out]
    assert "unreadable merged-PR cache" in capsys.readouterr().err
    assert json.loads(victim.read_text())  # rewritten with the fresh answer


def test_a_cache_entry_that_is_not_a_list_is_fetched_again(tmp_path: Path) -> None:
    _fetch_with_cache(tmp_path, [])
    sorted(tmp_path.glob("*.json"))[0].write_text('{"nodes": []}')
    calls: list[str] = []
    _fetch_with_cache(tmp_path, calls)
    assert len(calls) == 2 * (rfs.MERGED_CACHE_REFETCH_DAYS + 1)


def test_no_cache_dir_fetches_every_window(tmp_path: Path) -> None:
    calls: list[str] = []
    _fetch_with_cache(None, calls)
    _fetch_with_cache(None, calls)
    assert len(calls) == 40


def test_main_threads_the_cache_dir_into_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: dict[str, object] = {}
    monkeypatch.setenv("GH_TOKEN", "tok")
    monkeypatch.setattr(rfs, "run", lambda **kw: seen.update(kw) or ({}, {}))
    argv = [
        "--org",
        "atlanhq",
        "--since",
        "2026-09-01",
        "--open-dir",
        str(tmp_path / "o"),
        "--merged-dir",
        str(tmp_path / "m"),
        "--merged-cache-dir",
        str(tmp_path / "cache"),
    ]
    assert rfs.main(argv) == 0
    assert seen["merged_cache_dir"] == tmp_path / "cache"
