#!/usr/bin/env python3
"""Fetch open + recently-merged Renovate PRs across the fleet via GraphQL search.

Replaces the O(repos x 2) `gh pr list` REST loop in renovate-dashboard.yaml with a
constant-ish number of paginated GraphQL search queries (one search covers every repo
in scope at once), so the workflow's GitHub API call count no longer scales with fleet
size. Output is written in the exact per-repo JSON file layout that
`conformance renovate-scan --input/--merged` already expects — see
packages/conformance/conformance/renovate/scan.py `_parse_pr` / `_auto_merge_stats` for
the consuming schema this script must match.

One follow-up query per PR is issued after the search, and only for PRs that are red
with a uv.lock-only diff: it reads that lock so the classifier can distinguish a stale
bounded-lock refusal from an ordinary broken build (FND-782). See fetch_lock_texts.

Merged PRs from days that are over do not change, so with --merged-cache-dir each
closed day is fetched once and read back from the cache after that. See
fetch_merged_prs.

Environment:
    GH_TOKEN   bearer token (GitHub App installation token or PAT) for api.github.com

Usage:
    renovate_fleet_scan.py --org atlanhq --since 2026-06-06 \\
        --open-dir /tmp/renovate-input/open --merged-dir /tmp/renovate-input/merged \\
        --known-repos-file /tmp/repos.json

    renovate_fleet_scan.py --org atlanhq --repo atlanhq/atlan-mysql-app --since 2026-06-06 \\
        --open-dir /tmp/renovate-input/open --merged-dir /tmp/renovate-input/merged \\
        --known-repos-file /tmp/repos.json
"""

from __future__ import annotations

import argparse
import hashlib
import http.client
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

GRAPHQL_URL = "https://api.github.com/graphql"

# Page size is per-query, because cost is per-query. GitHub bills a GraphQL
# request by the total nodes it may return — the product of the page size and
# every nested connection limit inside each node — and answers a request it
# cannot serve in time with a 502 or 504 rather than a cost error.
#
# Measured against the live fleet on 2026-08-29 with the real _OPEN_PR_FIELDS:
#
#     PAGE_SIZE=100  ->  502 Bad Gateway
#     PAGE_SIZE=50   ->  504 "We couldn't respond to your request in time"
#     PAGE_SIZE=25   ->  OK
#
# and with `files(first: 100)` removed, 100 succeeds — so the nested file
# connection is the dominant term, not the rollup. The open-PR page size is cut
# rather than the file limit because a truncated file list would silently
# misclassify: `_is_uv_lock_only` and the auto-approve allowlist both need the
# complete set, and "first 20 files happened to be uv.lock" is a wrong answer
# that looks like a right one.
# GitHub's search API never returns more than this many results for one query,
# however the caller paginates. Truncation can therefore only present *at* the
# cap — which is what separates it from the count drifting under concurrent PR
# activity. See the shortfall branch in fetch_all_prs.
SEARCH_RESULT_CAP = 1000

OPEN_PAGE_SIZE = 25
# The merged-PR field set carries no files and no statusCheckRollup, and was
# measured OK at 100/50/25 — it does not need the cut.
MERGED_PAGE_SIZE = 100
# Width of one merged-search date window (see fetch_merged_prs). Page size is a
# cost knob; this is a CAP knob — it bounds how many results ONE query can match,
# which pagination cannot help with. First sized at 7 days on 2026-09-17 (~320
# merges in any 7). Re-sized 2026-10-02 after the fleet outgrew it: the guard
# fired on every hourly run from 2026-09-28 (1871 merges in 09-16..09-22), which
# also skipped the auto-merge re-arm step that reads this scan. Measured over
# 09-02..10-02 the peak was 1986 in any 7 days, 884 in any 2, 471 in any 1 —
# so only a single day keeps release fan-out days under half the cap.
MERGED_WINDOW_DAYS = 1
# Back-compat alias for callers/tests that predate the split.
PAGE_SIZE = OPEN_PAGE_SIZE
# Merged windows ending this many days before `until` or later are always
# fetched, never read from the cache. A merge lands in the search index a little
# after it happens, the runner's date and GitHub's can disagree around midnight,
# and a review can be posted just after a merge. Two days covers all three.
MERGED_CACHE_REFETCH_DAYS = 2
# Safety backstop, not a real ceiling: 50 pages x 100 = 5000 PRs in one search window,
# far beyond any realistic fleet. Trips only if a query is unexpectedly unbounded.
MAX_PAGES = 50

# Ceiling on the follow-up uv.lock blob fetches (see fetch_lock_texts). Each one
# pulls a few hundred KB, so this is a cost guard, not a correctness bound — the
# pre-filter it backs up should leave a handful of candidates fleet-wide, and
# anything over the cap is reported rather than silently dropped.
MAX_LOCK_FETCHES = 25

# Transient GitHub-side failures. A fleet pass issues on the order of a hundred
# GraphQL calls (paginated search plus one lock fetch per candidate), so the
# chance of meeting at least one 502 approaches certainty — and before FND-909
# a single one aborted the whole run. Every scheduled dashboard run failed this
# way for ten days straight, all with `502 Bad Gateway` from _post_graphql.
#
# 5xx, plus rate limits (below). Any other 401/403 is a token problem and a 422
# is a malformed query; both would fail identically on every attempt, so
# retrying them only delays the report of a fault that needs a human.
_RETRYABLE_STATUS = frozenset({500, 502, 503, 504})
GRAPHQL_ATTEMPTS = 4
# 15s, 30s, 60s between the four attempts: ~2 min worst case per call. 1s/2s/4s
# (FND-909) was too short to outlast the blips GitHub actually has: from
# 2026-10-09 to 10-21 every remaining failed run had exhausted all four attempts
# on 502/504 inside seven seconds (FND-4240). Two minutes still fails a sustained
# outage, which is what the run should report.
_BACKOFF_BASE_SECONDS = 15.0

# A GraphQL 200 whose `errors` carry only this message is GitHub failing the
# query server-side (it names a request ID to report) — the same class of fault
# as a 502, just delivered in the body. Any other `errors` entry is a fault in
# the query and is raised as before by the caller.
_SERVER_ERROR_PREFIX = "Something went wrong while executing your query"

# The one 403 that is NOT a token problem. A one-day merged window (FND-3214)
# took the pass from 10 merged searches to 62, and from 2026-10-03 roughly two
# runs in three died on `403 ... You have exceeded a secondary rate limit` — a
# burst limit that clears on its own within minutes. GitHub's guidance is to
# honour `retry-after`, else wait for `x-ratelimit-reset` when the remaining
# quota is 0, else wait at least a minute and back off exponentially. 429 is
# the same signal on the endpoints that use it.
_RATE_LIMIT_STATUS = frozenset({403, 429})
# 60s, 120s, 240s between the four attempts: ~7 min worst case, inside the job's
# 45-minute timeout. A header hint longer than the cap is clamped rather than
# obeyed — a primary-quota reset tens of minutes out would outlive the job anyway,
# and the attempt cap then fails the run with the real 403 in the log.
_RATE_LIMIT_BASE_SECONDS = 60.0
_RATE_LIMIT_MAX_WAIT_SECONDS = 300.0


class RateLimitedError(RuntimeError):
    """A rate-limit refusal from GitHub, carrying its wait hint in seconds.

    A RuntimeError subclass so every existing `except RuntimeError` caller —
    fetch_lock_texts degrading one PR, main() failing the run — treats it exactly
    as before; only the retry loop looks closer.
    """

    def __init__(self, message: str, retry_after: float | None) -> None:
        super().__init__(message)
        self.retry_after = retry_after


def _rate_limit_hint(headers, now: float) -> float | None:
    """Seconds GitHub asked us to wait, from the response headers, or None."""
    if headers is None:
        return None
    retry_after = headers.get("retry-after")
    if retry_after is not None:
        try:
            return max(0.0, float(retry_after))
        except ValueError:
            pass
    reset = headers.get("x-ratelimit-reset")
    if headers.get("x-ratelimit-remaining") == "0" and reset is not None:
        try:
            return max(0.0, float(reset) - now)
        except ValueError:
            pass
    return None


def _is_rate_limited(status: int, headers, body: str) -> bool:
    """403/429 that is a rate limit, as opposed to a token that lacks access."""
    if status not in _RATE_LIMIT_STATUS:
        return False
    if headers is not None and (
        headers.get("retry-after") is not None
        or headers.get("x-ratelimit-remaining") == "0"
    ):
        return True
    # GitHub's older wording for the same burst limit; _gh_refs.py and
    # e2e_dispatch_guard.py classify it the same way.
    lowered = body.lower()
    return "rate limit" in lowered or "abuse detection" in lowered


# Every field here is read by conformance.renovate.scan._parse_pr. The 502 on a
# big page is GitHub's ~10s request timeout, so what matters is how long each
# field takes. Timed per field on 2026-12-02 over 25 open PRs: statusCheckRollup
# ~3.2s, reviewDecision ~3.1s, files ~1.5s, mergeable ~1.1s, the rest ~1.2s
# together. A full 25-PR page took 7 to 11s and sometimes 502'd; it now takes 6
# to 8s.
#
# reviewDecision was dropped then (FND-5745). It was the second-slowest field
# and nothing read it: the classifier stopped using it in the automerge_not_armed
# rule, and the dashboard output never carried it. Re-adding a field means
# re-timing a page.
#
# files stays in this query. Only a CONFLICTING PR can skip it without copying
# the classifier's category rules here, and none of the 50 open PRs sampled on
# 2026-12-02 were CONFLICTING. A second files-only pass would add requests to
# save a field that is not the slow one.
_OPEN_PR_FIELDS = """
number
url
title
createdAt
updatedAt
headRefName
isDraft
body
mergeable
autoMergeRequest { enabledAt }
repository { nameWithOwner }
labels(first: 20) { nodes { name } }
files(first: 100) { nodes { path } }
commits(last: 1) {
  nodes {
    commit {
      committedDate
      statusCheckRollup {
        contexts(first: 100) {
          nodes {
            __typename
            ... on StatusContext { state }
            ... on CheckRun { conclusion status }
          }
        }
      }
    }
  }
}
"""

_MERGED_PR_FIELDS = """
url
repository { nameWithOwner }
mergedBy { __typename login }
reviews(first: 50) {
  nodes {
    state
    body
    author { login }
  }
}
"""

PostFn = Callable[[str, dict], dict]


def resolve_scope(org: str, repo: str | None) -> str:
    """Single-repo mode (repo set) scopes to that repo; otherwise scope to the whole org."""
    return f"repo:{repo}" if repo else f"org:{org}"


# Renovate PR authors to scan. The self-hosted runner (app/atlan-app-fleet)
# covers the app fleet; application-sdk itself still uses the Mend-hosted app
# (app/renovate) for its own workflow-action updates, so keep both. GitHub PR
# search OR's multiple author: qualifiers.
RENOVATE_PR_AUTHORS = ("app/renovate", "app/atlan-app-fleet")


def build_search_query(scope: str, author: str, extra: str) -> str:
    """Build a GitHub search-syntax query for one author, e.g.
    'org:atlanhq is:pr author:app/renovate is:open'."""
    return f"{scope} is:pr author:{author} {extra}".strip()


def build_graphql_payload(
    search_query: str,
    fields: str,
    after: str | None,
    page_size: int | None = None,
) -> dict:
    # Defaults to the module-level PAGE_SIZE so existing callers and tests keep
    # working; fetch_all_prs passes the size matched to its field set.
    first = PAGE_SIZE if page_size is None else page_size
    after_arg = f", after: {json.dumps(after)}" if after else ""
    query = f"""
    query {{
      search(query: {json.dumps(search_query)}, type: ISSUE, first: {first}{after_arg}) {{
        issueCount
        pageInfo {{ hasNextPage endCursor }}
        nodes {{
          ... on PullRequest {{
            {fields}
          }}
        }}
      }}
    }}
    """
    return {"query": query}


def _post_graphql_once(token: str, payload: dict) -> dict:
    """One GraphQL POST. Raises RuntimeError on any failure; see _post_graphql."""
    req = urllib.request.Request(
        GRAPHQL_URL,
        data=json.dumps(payload).encode(),
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "Accept": "application/vnd.github+json",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            data = json.loads(resp.read().decode())
        errors = data.get("errors") if isinstance(data, dict) else None
        if errors and all(
            isinstance(err, dict)
            and str(err.get("message", "")).startswith(_SERVER_ERROR_PREFIX)
            for err in errors
        ):
            raise RuntimeError(f"GraphQL server error: {errors}")
        return data
    except urllib.error.HTTPError as exc:
        # The error body can be cut short just like a success body. Keep the
        # status rather than the read failure: it is what decides whether to
        # retry (a 502 should, a 401 should not).
        try:
            body = exc.read().decode(errors="replace")
        except (http.client.HTTPException, ConnectionError) as read_exc:
            body = f"<error body cut short: {type(read_exc).__name__}>"
        message = f"GraphQL request failed: {exc.code} {exc.reason}: {body}"
        if _is_rate_limited(exc.code, exc.headers, body):
            raise RateLimitedError(
                message, _rate_limit_hint(exc.headers, time.time())
            ) from exc
        raise RuntimeError(message) from exc
    # Every transport failure leaves here as a RuntimeError, so a caller that
    # wants to degrade on one — fetch_lock_texts skips the PR and lets it
    # classify as an ordinary red build — can express that with one handler.
    # HTTPError is a URLError subclass, hence the ordering; urlopen raises
    # TimeoutError directly rather than wrapping it, hence both.
    except (urllib.error.URLError, TimeoutError) as exc:
        raise RuntimeError(f"GraphQL request failed: {exc}") from exc
    # The status line arrived but the body did not: GitHub (or a proxy) closed
    # the connection mid-read. That surfaces from resp.read() as IncompleteRead
    # or a bare ConnectionResetError, neither of which urlopen wraps in URLError.
    except (http.client.HTTPException, ConnectionError) as exc:
        raise RuntimeError(
            f"GraphQL response cut short: {type(exc).__name__}: {exc}"
        ) from exc
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"GraphQL response was not JSON: {exc}") from exc


def _is_retryable(exc: RuntimeError) -> bool:
    """Is this failure worth another attempt?

    Matched on the message because _post_graphql_once has already normalised
    every failure to RuntimeError — deliberately, so callers that degrade on one
    need a single handler. Keeping that normalisation and re-deriving the status
    here beats leaking HTTPError back out to every caller for the sake of retry.
    """
    if isinstance(exc, RateLimitedError):
        return True
    text = str(exc)
    if any(f"failed: {status} " in text for status in _RETRYABLE_STATUS):
        return True
    # Transport-level: connection reset, DNS blip, read timeout. None of these
    # carry a status, and all are the same kind of transient as a 502.
    if "response cut short" in text:
        return True
    if text.startswith("GraphQL server error:"):
        return True
    return "failed: <urlopen error" in text or "timed out" in text.lower()


def _retry_delay(exc: RuntimeError, attempt: int) -> float:
    """Seconds to wait before attempt ``attempt + 1``."""
    if not isinstance(exc, RateLimitedError):
        return _BACKOFF_BASE_SECONDS * (2 ** (attempt - 1))
    backoff = _RATE_LIMIT_BASE_SECONDS * (2 ** (attempt - 1))
    return min(max(backoff, exc.retry_after or 0.0), _RATE_LIMIT_MAX_WAIT_SECONDS)


def _post_graphql(
    token: str,
    payload: dict,
    *,
    attempts: int = GRAPHQL_ATTEMPTS,
    sleep: Callable[[float], None] = time.sleep,
) -> dict:
    """POST with bounded exponential backoff on transient GitHub failures.

    ``sleep`` is injected so tests exercise the real retry path without wall-clock
    delay — patching ``time.sleep`` globally would reach anything else running in
    the same process.
    """
    last: RuntimeError
    for attempt in range(1, attempts + 1):
        try:
            return _post_graphql_once(token, payload)
        except RuntimeError as exc:
            last = exc
            if attempt == attempts or not _is_retryable(exc):
                raise
            delay = _retry_delay(exc, attempt)
            # Visible in the job log: a run that succeeded only after three
            # retries is healthy-but-degraded, and that is worth seeing before
            # it becomes a run that fails outright.
            print(
                f"::warning::GraphQL attempt {attempt}/{attempts} failed "
                f"({exc}); retrying in {delay:.0f}s",
                file=sys.stderr,
            )
            sleep(delay)
    raise last  # unreachable: the loop either returns or raises


def fetch_all_prs(
    token: str,
    search_query: str,
    fields: str,
    post: PostFn = _post_graphql,
    page_size: int | None = None,
) -> list[dict]:
    """Paginate a GraphQL PR search to completion. Raises on a GraphQL 'errors' response,
    or if the result was silently truncated by the search API's ~1000-item hard cap."""
    nodes: list[dict] = []
    issue_count: int | None = None
    after: str | None = None
    for _ in range(MAX_PAGES):
        payload = build_graphql_payload(search_query, fields, after, page_size)
        data = post(token, payload)
        if "errors" in data:
            raise RuntimeError(
                f"GraphQL errors for query {search_query!r}: {data['errors']}"
            )
        search = data["data"]["search"]
        if issue_count is None:
            issue_count = search["issueCount"]
        nodes.extend(search["nodes"])
        page_info = search["pageInfo"]
        if not page_info["hasNextPage"]:
            break
        after = page_info["endCursor"]
    else:
        raise RuntimeError(
            f"exceeded {MAX_PAGES} pages for query {search_query!r} "
            "— fleet larger than the safety backstop expects"
        )

    if issue_count is not None and len(nodes) < issue_count:
        # A shortfall has two very different causes, and only one is a fault.
        #
        # Truncation: the query matched more than the search API will ever
        # return, so pagination stops dead at the cap. The dashboard would then
        # silently omit repos, which is worth failing the run over.
        #
        # Drift: `issueCount` is measured once, on the first page, while
        # pagination takes minutes — this scan walks ~1,400 PRs. Any PR that
        # merges or closes in between leaves the count one or two ahead of what
        # comes back. Nothing is missing; the total simply moved.
        #
        # The two are distinguishable because truncation can only happen *at*
        # the cap. Observed 2026-08-30, a scheduled run died on "matched 391
        # results but only 390 were returned" — a single PR merging mid-walk,
        # 609 short of any cap. Before the per-author split every slice was over
        # the cap anyway, so the distinction never came up.
        if len(nodes) >= SEARCH_RESULT_CAP:
            raise RuntimeError(
                f"query {search_query!r} matched {issue_count} results but only "
                f"{len(nodes)} were returned — the search API's result cap "
                "truncated this query. Narrow it (e.g. split by date range) "
                "rather than silently reporting incomplete dashboard data."
            )
        print(
            f"::warning::query {search_query!r} matched {issue_count} results "
            f"but returned {len(nodes)} — {issue_count - len(nodes)} PR(s) "
            "changed state during pagination. Well short of the "
            f"{SEARCH_RESULT_CAP}-result cap, so nothing was truncated.",
            file=sys.stderr,
        )
    return nodes


def fetch_prs_by_author(
    token: str,
    scope: str,
    extra: str,
    fields: str,
    post: PostFn = _post_graphql,
    page_size: int | None = None,
) -> list[dict]:
    """Run the search once per Renovate author and concatenate the results.

    GitHub's search API returns at most ~1000 results per query, no matter how
    the caller paginates. Measured 2026-08-29, the combined org-wide query had
    outgrown that:

        combined open:            1003   (over the cap — truncated)
          app/renovate:            615
          app/atlan-app-fleet:     388
        combined merged (30d):    1020   (over the cap — truncated)
          app/renovate:            192
          app/atlan-app-fleet:     828

    One query per author puts every slice comfortably under the cap while
    covering exactly the same set, because the combined query is a plain OR of
    the same author qualifiers. It is also the narrowing that costs nothing: the
    total PR count and page count are unchanged, only their grouping.

    Deduplicated by URL. GitHub cannot attribute one PR to two authors today, so
    the overlap is empty in practice — but a slice that silently double-counted
    would inflate every dashboard number, and the guard is one set.

    ``fetch_all_prs`` still raises if any individual slice is truncated. That
    duly fired on 2026-09-17 — `app/atlan-app-fleet is:merged merged:>=<30d ago>`
    matched 1366 — so the merged search now takes the next narrowing on top of
    this one, by date range: see fetch_merged_prs.
    """
    seen: set[str] = set()
    out: list[dict] = []
    for author in RENOVATE_PR_AUTHORS:
        query = build_search_query(scope, author, extra)
        for node in fetch_all_prs(token, query, fields, post, page_size):
            url = node.get("url")
            if url is not None and url in seen:
                continue
            if url is not None:
                seen.add(url)
            out.append(node)
    return out


def merged_date_windows(
    since: str, until: str | None = None, window_days: int = MERGED_WINDOW_DAYS
) -> list[str]:
    """Split [since, until] into non-overlapping `merged:A..B` search filters.

    GitHub's `merged:A..B` is INCLUSIVE at both ends, so each window starts the
    day after the previous one ends. Windows are emitted oldest first; the last
    one ends on `until` (default: today, UTC-ish — the runner's clock, matching
    how the workflow computes --since).

    A `since` later than `until` yields a single window covering the one day, so
    a clock skew of a few hours cannot produce an empty scan.
    """
    return [
        _merged_filter(start, stop)
        for start, stop in _merged_date_spans(since, until, window_days)
    ]


def _merged_filter(start: date, stop: date) -> str:
    return f"is:merged merged:{start.isoformat()}..{stop.isoformat()}"


def _resolve_until(until: str | None) -> date:
    return date.fromisoformat(until) if until else datetime.now(UTC).date()


def _merged_date_spans(
    since: str, until: str | None, window_days: int
) -> list[tuple[date, date]]:
    """The (start, stop) dates behind merged_date_windows, both inclusive."""
    start = date.fromisoformat(since)
    end = _resolve_until(until)
    if end < start:
        end = start
    step = timedelta(days=max(1, window_days))
    spans: list[tuple[date, date]] = []
    cursor = start
    while cursor <= end:
        stop = min(cursor + step - timedelta(days=1), end)
        spans.append((cursor, stop))
        cursor = stop + timedelta(days=1)
    return spans


def _merged_cache_name(scope: str, fields: str, start: date, stop: date) -> str:
    """One cache file per scope, field set and window.

    The field set is hashed into the name so that changing _MERGED_PR_FIELDS
    makes every old entry a miss. A cached node then always has the shape the
    current query returns, with no version number to remember to bump.
    """
    digest = hashlib.sha256(fields.encode()).hexdigest()[:12]
    safe_scope = re.sub(r"[^A-Za-z0-9._-]", "_", scope)
    return f"{safe_scope}_{digest}_{start.isoformat()}_{stop.isoformat()}.json"


def _read_merged_cache(path: Path) -> list[dict] | None:
    """The nodes cached at ``path``, or None to fetch them again."""
    if not path.exists():
        return None
    try:
        nodes = json.loads(path.read_text())
    except (OSError, ValueError) as exc:
        print(
            f"::warning::ignoring unreadable merged-PR cache {path.name}: {exc}",
            file=sys.stderr,
        )
        return None
    if not isinstance(nodes, list):
        print(
            f"::warning::ignoring merged-PR cache {path.name}: not a JSON list",
            file=sys.stderr,
        )
        return None
    return nodes


def fetch_merged_prs(
    token: str,
    scope: str,
    since: str,
    fields: str,
    post: PostFn = _post_graphql,
    page_size: int | None = None,
    window_days: int = MERGED_WINDOW_DAYS,
    until: str | None = None,
    cache_dir: Path | None = None,
) -> list[dict]:
    """Merged PRs over [since, today], queried one date window at a time.

    The author slicing in fetch_prs_by_author stopped being enough on
    2026-09-17: `app/atlan-app-fleet is:merged` over the dashboard's 30-day
    window matched 1366 results against the API's 1000-result cap, and every
    scheduled full-fleet run had been dying on the truncation guard since. The
    fleet merges more than a thousand dependency PRs a month now, so the window
    itself has to be cut, and `merged:A..B` is the only qualifier that cuts a
    merged search without changing WHICH PRs it covers.

    Deliberately NOT adaptive (no halve-on-truncation retry): the per-slice cap
    guard in fetch_all_prs stays the loud failure it was designed to be, and a
    single week outgrowing 1000 merges per author is a fact worth a human
    reading, not silently absorbing. The knob to turn then is
    --merged-window-days.

    Deduplicated by URL like the author slicing, for the same reason: windows
    are disjoint by construction, and a slicing bug that double-counted would
    inflate every merged-PR number on the dashboard instead of failing.

    ``cache_dir`` (FND-5745). Re-reading 30 days of merges took most of each
    run: about 6,600 PRs and 120 search calls. Search time grows with the number
    of results, not the fields asked for, so the only saving is to not ask
    again. A window that ended at least MERGED_CACHE_REFETCH_DAYS before
    ``until`` is read from ``cache_dir`` when present and written to it when
    fetched. Newer windows are always fetched and never cached. The directory
    is pruned to the current windows, so it never grows past the 30-day range.
    An unreadable entry is fetched again, never trusted.
    """
    end = _resolve_until(until)
    cache_before = end - timedelta(days=MERGED_CACHE_REFETCH_DAYS)
    if cache_dir is not None:
        cache_dir.mkdir(parents=True, exist_ok=True)
    keep: set[str] = set()
    hits = 0
    seen: set[str] = set()
    out: list[dict] = []
    for start, stop in _merged_date_spans(since, until, window_days):
        cache_path: Path | None = None
        nodes: list[dict] | None = None
        if cache_dir is not None and stop <= cache_before:
            cache_path = cache_dir / _merged_cache_name(scope, fields, start, stop)
            keep.add(cache_path.name)
            nodes = _read_merged_cache(cache_path)
            hits += nodes is not None
        if nodes is None:
            nodes = fetch_prs_by_author(
                token, scope, _merged_filter(start, stop), fields, post, page_size
            )
            if cache_path is not None:
                cache_path.write_text(json.dumps(nodes))
        for node in nodes:
            url = node.get("url")
            if url is not None and url in seen:
                continue
            if url is not None:
                seen.add(url)
            out.append(node)
    if cache_dir is not None:
        for stale in cache_dir.glob("*.json"):
            if stale.name not in keep:
                stale.unlink()
        print(
            f"Merged-PR windows read from cache: {hits} of {len(keep)} cacheable",
            file=sys.stderr,
        )
    return out


def _status_rollup_to_list(pr: dict) -> list[dict]:
    """Flatten a PullRequest node's last-commit statusCheckRollup to the shape
    `conformance.renovate.scan._parse_checks_state` expects: a list of either
    {"state": ...} (StatusContext) or {"conclusion": ..., "status": ...} (CheckRun) dicts.
    """
    commits = (pr.get("commits") or {}).get("nodes") or []
    if not commits:
        return []
    rollup = ((commits[0] or {}).get("commit") or {}).get("statusCheckRollup")
    if not rollup:
        return []
    out: list[dict] = []
    for ctx in (rollup.get("contexts") or {}).get("nodes") or []:
        if ctx.get("__typename") == "StatusContext":
            out.append({"state": ctx.get("state")})
        else:  # CheckRun
            out.append(
                {"conclusion": ctx.get("conclusion"), "status": ctx.get("status")}
            )
    return out


# Conclusions/states that make a check red. Mirrors
# conformance.renovate.scan._CHECKS_FAILING — duplicated rather than imported
# because .github/scripts/ runs on a bare interpreter with no conformance package
# installed. Only used as a fetch pre-filter here; the authoritative reduction
# still happens in the classifier.
_FAILING_CHECK_STATES = frozenset(
    {"FAILURE", "ERROR", "TIMED_OUT", "CANCELLED", "ACTION_REQUIRED"}
)

_LOCK_BLOB_QUERY = """
query($owner: String!, $name: String!, $expression: String!) {
  repository(owner: $owner, name: $name) {
    object(expression: $expression) {
      ... on Blob { text }
    }
  }
}
"""


def _head_committed_at(pr: dict) -> str:
    commits = (pr.get("commits") or {}).get("nodes") or []
    if not commits:
        return ""
    return ((commits[0] or {}).get("commit") or {}).get("committedDate") or ""


def _has_failing_check(pr: dict) -> bool:
    return any(
        (c.get("state") or c.get("conclusion") or c.get("status") or "").upper()
        in _FAILING_CHECK_STATES
        for c in _status_rollup_to_list(pr)
    )


def lock_refusal_candidate(pr: dict) -> str | None:
    """Path of the uv.lock worth fetching for this PR, or None.

    The bounded-lock refusal signal (FND-782) needs the branch's lock *contents*,
    which no PR search field carries. Fetching one blob per open Renovate PR would
    move hundreds of MB across the fleet for a condition that should be rare, so
    narrow it first to the only shape that can possibly be a refusal: a red PR
    whose entire diff is a single uv.lock. Both facts are already in hand from the
    search response, and both are conditions the classifier independently requires
    anyway — this is a pre-filter, not a second copy of the classification.
    """
    if not _has_failing_check(pr):
        return None
    paths = [f["path"] for f in (pr.get("files") or {}).get("nodes") or []]
    if len(paths) != 1 or paths[0].rsplit("/", 1)[-1] != "uv.lock":
        return None
    return paths[0]


def fetch_lock_texts(token: str, prs: list[dict], post: PostFn = _post_graphql) -> int:
    """Attach ``uvLockText`` to every PR that could be carrying a lock refusal.

    Mutates the nodes in place and returns how many were fetched. A blob that
    cannot be read — deleted branch, permissions, an unexpected object type, or a
    timed-out request — is warned about and skipped: the PR then classifies
    exactly as it did before this signal existed, which is the safe direction to
    fail. This pass is an enrichment, so one flaky fetch must never abort the
    whole dashboard update; ``_post_graphql`` normalises transport failures to
    ``RuntimeError`` precisely so that is one handler rather than a list that
    quietly falls behind ``urllib``.
    """
    candidates = [(pr, path) for pr in prs if (path := lock_refusal_candidate(pr))]
    if len(candidates) > MAX_LOCK_FETCHES:
        skipped = [pr["url"] for pr, _ in candidates[MAX_LOCK_FETCHES:]]
        print(
            f"Warning: {len(candidates)} lock-refusal candidates exceeds the "
            f"{MAX_LOCK_FETCHES}-fetch cap; not inspecting the lock for: "
            f"{', '.join(skipped)}",
            file=sys.stderr,
        )
        candidates = candidates[:MAX_LOCK_FETCHES]

    fetched = 0
    for pr, path in candidates:
        owner, _, name = pr["repository"]["nameWithOwner"].partition("/")
        payload = {
            "query": _LOCK_BLOB_QUERY,
            "variables": {
                "owner": owner,
                "name": name,
                "expression": f"{pr.get('headRefName') or ''}:{path}",
            },
        }
        try:
            data = post(token, payload)
            if "errors" in data:
                raise RuntimeError(str(data["errors"]))
            obj = ((data["data"] or {}).get("repository") or {}).get("object") or {}
            text = obj.get("text")
        except (RuntimeError, KeyError, TypeError) as exc:
            print(
                f"Warning: could not read {path} on {pr['url']}: {exc}",
                file=sys.stderr,
            )
            continue
        if text:
            pr["uvLockText"] = text
            fetched += 1
    return fetched


def normalize_open_pr(pr: dict, repo_modes: dict | None = None) -> dict:
    """Map a GraphQL PullRequest node to the `gh pr list --json ...` shape renovate-scan expects.

    ``repo_modes`` is discovery's {repo: 'auto'|'soft'|'unknown'} map (see
    discover_org_consumers.automerge_mode). A repo missing from it — including
    every repo in single-repo mode, which skips discovery — stamps ``unknown``,
    which the classifier treats exactly as it did before the field existed.
    """
    repo = ((pr.get("repository") or {}).get("nameWithOwner")) or ""
    return {
        # Whether THIS repo's Renovate config arms auto-merge at all. Without it
        # an unarmed green PR in a soft-rollout repo (working as intended) is
        # indistinguishable from one Renovate failed to arm (a fault needing a
        # human merge) — see conformance.renovate.classify.auto_merge_expected.
        "repoAutomergeMode": (repo_modes or {}).get(repo, "unknown"),
        "number": pr["number"],
        "url": pr["url"],
        "title": pr["title"],
        "headRefName": pr.get("headRefName") or "",
        "labels": [
            {"name": lb["name"]} for lb in (pr.get("labels") or {}).get("nodes") or []
        ],
        "mergeable": pr.get("mergeable") or "UNKNOWN",
        # autoMergeRequest is non-null iff GitHub-native auto-merge is armed.
        "autoMergeEnabled": pr.get("autoMergeRequest") is not None,
        "statusCheckRollup": _status_rollup_to_list(pr),
        "files": [
            {"path": f["path"]} for f in (pr.get("files") or {}).get("nodes") or []
        ],
        "createdAt": pr["createdAt"],
        "updatedAt": pr["updatedAt"],
        "isDraft": bool(pr.get("isDraft") or False),
        "body": pr.get("body") or "",
        # Beyond the `gh pr list --json` schema, both read by
        # conformance.renovate.scan._parse_pr and both optional there: the branch
        # head's commit date (the clock a bounded-lock refusal expires against) and
        # the head uv.lock, present only for the few PRs fetch_lock_texts picked.
        "headCommittedAt": _head_committed_at(pr),
        "uvLockText": pr.get("uvLockText") or "",
    }


def normalize_merged_pr(pr: dict) -> dict:
    """Map a GraphQL PullRequest node to the subset of `gh pr list --json ...` fields
    `conformance.renovate.scan._auto_merge_stats` actually reads (`mergedBy` and
    `reviews`). `mergedBy` keeps the `gh pr list --json mergedBy` shape's `is_bot`."""
    merged_by = pr.get("mergedBy") or {}
    return {
        "mergedBy": {
            "login": merged_by.get("login"),
            "is_bot": merged_by.get("__typename") == "Bot",
        },
        "reviews": [
            {
                "state": r.get("state"),
                "body": r.get("body"),
                "author": {"login": (r.get("author") or {}).get("login")},
            }
            for r in (pr.get("reviews") or {}).get("nodes") or []
        ],
    }


def group_by_repo(
    prs: list[dict], normalize: Callable[[dict], dict]
) -> dict[str, list[dict]]:
    grouped: dict[str, list[dict]] = {}
    for pr in prs:
        repo = pr["repository"]["nameWithOwner"]
        grouped.setdefault(repo, []).append(normalize(pr))
    return grouped


def slug_for(repo: str) -> str:
    return repo.replace("/", "_")


def write_repo_files(
    grouped: dict[str, list[dict]], out_dir: Path, known_repos: list[str] | None
) -> None:
    """Write one <slug>.json per repo in `known_repos`.

    A known repo with no matching PRs still gets a `[]` file, preserving the
    "0 PRs = up to date" vs. "not configured" distinction the dashboard relies
    on. That is what the set arithmetic here is for.

    `known_repos` BOUNDS the output; `grouped` only supplies the contents. This
    used to be a union, which was harmless while the PR data came from a REST
    call per discovered repo — `grouped` was a subset of `known_repos` by
    construction. Once the scan became one org-wide GraphQL search, the union
    started admitting every repo in the org that merely has a Renovate PR: on
    2026-08-31 the dashboard listed 616 repos, 449 of them not consumers at all
    (`AI-taskforce`, `Atlan11`, `CARAT`...), while discovery had collapsed to 1.
    The union is what hid that collapse — a broken discovery should show up as an
    empty dashboard, not a full one made of the wrong repos.

    `None` and `[]` are deliberately NOT the same thing:

    * `None` — no scope was passed at all (no `--known-repos-file`). Fall back to
      `grouped`: what the search found is the only thing it can mean.
    * `[]` — a scope was passed and it is empty. Write nothing. Discovery
      returning zero repos is a failure (a 401 on `gh repo list` looks exactly
      like an empty fleet), and falling back to `grouped` there would republish
      the whole org — reinstating the 616-repo dashboard in precisely the case
      this bound exists to catch.
    """
    out_dir.mkdir(parents=True, exist_ok=True)
    scope = set(grouped) if known_repos is None else set(known_repos)
    for repo in scope:
        path = out_dir / f"{slug_for(repo)}.json"
        path.write_text(json.dumps(grouped.get(repo, [])))


def run(
    scope: str,
    since: str,
    open_dir: Path,
    merged_dir: Path,
    known_repos: list[str] | None,
    token: str,
    post: PostFn = _post_graphql,
    repo_modes: dict[str, str] | None = None,
    merged_window_days: int = MERGED_WINDOW_DAYS,
    merged_cache_dir: Path | None = None,
) -> tuple[dict[str, list[dict]], dict[str, list[dict]]]:
    # Sliced per author and paged at a size the API can actually serve — see
    # fetch_prs_by_author for the 1000-result cap and OPEN_PAGE_SIZE for the
    # query-cost measurements behind each number. The open search needs only that
    # slicing (615 + 388 on 2026-09-17); the merged one is additionally cut by
    # date window, which is what stopped the scheduled runs failing.
    open_nodes = fetch_prs_by_author(
        token, scope, "is:open", _OPEN_PR_FIELDS, post, OPEN_PAGE_SIZE
    )
    merged_nodes = fetch_merged_prs(
        token,
        scope,
        since,
        _MERGED_PR_FIELDS,
        post,
        MERGED_PAGE_SIZE,
        merged_window_days,
        cache_dir=merged_cache_dir,
    )

    # Second pass, deliberately narrow: only the red uv.lock-only PRs, and only
    # then, get their lock contents pulled so the classifier can tell a stale
    # bounded-lock refusal from an ordinary broken build (FND-782).
    fetched = fetch_lock_texts(token, open_nodes, post)
    if fetched:
        print(
            f"Fetched uv.lock for {fetched} lock-refusal candidate(s)", file=sys.stderr
        )

    open_grouped = group_by_repo(
        open_nodes, lambda pr: normalize_open_pr(pr, repo_modes)
    )
    merged_grouped = group_by_repo(merged_nodes, normalize_merged_pr)

    write_repo_files(open_grouped, open_dir, known_repos)
    write_repo_files(merged_grouped, merged_dir, known_repos)

    return open_grouped, merged_grouped


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument(
        "--org", required=True, help="org to scan in full-fleet mode, e.g. 'atlanhq'"
    )
    parser.add_argument(
        "--repo",
        default=None,
        help=(
            "single repo to scan instead of the whole org, e.g. 'atlanhq/atlan-mysql-app'. "
            "Safe to always pass (even as an empty string) — resolve_scope() falls back to "
            "--org whenever this is empty/unset."
        ),
    )
    parser.add_argument(
        "--since",
        required=True,
        help="merged:>=YYYY-MM-DD lower bound for the merged-PR window",
    )
    parser.add_argument("--open-dir", required=True, type=Path)
    parser.add_argument("--merged-dir", required=True, type=Path)
    parser.add_argument(
        "--known-repos-file",
        type=Path,
        default=None,
        help=(
            "JSON array of repo full names that BOUNDS the output: one file is "
            "written per listed repo (an empty PR list when it has no matching "
            "PRs), and repos outside the list are dropped even if the search "
            "found PRs for them. Omit the flag entirely to write whatever the "
            "search found; a file holding [] writes nothing."
        ),
    )
    parser.add_argument(
        "--merged-window-days",
        type=int,
        default=MERGED_WINDOW_DAYS,
        help=(
            "width in days of one merged-search date window (default: "
            f"{MERGED_WINDOW_DAYS}). Lower it if the truncation guard fires on a "
            "single window — that means one author now merges more than the "
            "search API's 1000-result cap inside this many days."
        ),
    )
    parser.add_argument(
        "--merged-cache-dir",
        type=Path,
        default=None,
        help=(
            "directory that keeps fetched merged-PR windows between runs. "
            f"Windows ending {MERGED_CACHE_REFETCH_DAYS}+ days before today are "
            "read from it when present; anything in it outside the current "
            "windows is deleted. Omit to fetch every window."
        ),
    )
    parser.add_argument(
        "--repo-modes-file",
        type=Path,
        default=None,
        help=(
            "JSON object {repo: 'auto'|'soft'|'unknown'} from "
            "discover_org_consumers.py --modes-out. Stamped onto each open PR "
            "record so the classifier can tell a repo that never arms "
            "auto-merge by policy from one that failed to. A missing file or "
            "absent repo stamps 'unknown', which classifies as it did before "
            "this flag existed."
        ),
    )
    args = parser.parse_args(argv)

    token = os.environ["GH_TOKEN"]

    repo_modes: dict[str, str] = {}
    if args.repo_modes_file and args.repo_modes_file.exists():
        repo_modes = json.loads(args.repo_modes_file.read_text())

    # None means "no scope passed"; an empty list means "the scope is empty".
    # write_repo_files treats them differently and must not see them merged.
    known_repos: list[str] | None = None
    if args.known_repos_file and args.known_repos_file.exists():
        known_repos = json.loads(args.known_repos_file.read_text())

    open_grouped, merged_grouped = run(
        scope=resolve_scope(args.org, args.repo),
        since=args.since,
        open_dir=args.open_dir,
        merged_dir=args.merged_dir,
        known_repos=known_repos,
        token=token,
        repo_modes=repo_modes,
        merged_window_days=args.merged_window_days,
        merged_cache_dir=args.merged_cache_dir,
    )

    open_count = sum(len(v) for v in open_grouped.values())
    merged_count = sum(len(v) for v in merged_grouped.values())
    print(
        f"Open Renovate PRs: {open_count} across {len(open_grouped)} repos",
        file=sys.stderr,
    )
    print(
        f"Merged Renovate PRs (since {args.since}): {merged_count} across {len(merged_grouped)} repos",
        file=sys.stderr,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
