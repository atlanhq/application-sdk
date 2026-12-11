"""The GitHub REST calls both reviewers make, once.

Each reviewer's `github.GitHub` subclasses `GitHubClient` and adds the calls
only it makes (lens's review approvals, connector-reviewer's commit reads and
verdict record). Everything here is reviewer-neutral: the transport, the PR and
diff reads, the comment listing and the workflow-run listing the run lock reads.
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, cast

from .typed import EMPTY

API = "https://api.github.com"

# The statuses of a workflow run that has not finished, in the order a run
# moves through them. lock.py yields only to an older run in one of these. The
# Actions API filters by one status a query, so `workflow_runs` queries them in
# THIS order: a run that moves on between two queries then still matches a
# later one (see its docstring). Do not reorder.
ACTIVE_RUN_STATUSES = ("requested", "pending", "waiting", "queued", "in_progress")
RUNS_PER_PAGE = 100
# The Actions API returns at most 1,000 results for a filtered listing.
RUN_PAGES = 10


class GitHubError(RuntimeError):
    """A GitHub API call that failed. `status` is the HTTP status, 0 when the
    failure was not an HTTP reply."""

    def __init__(self, message: str, status: int = 0) -> None:
        super().__init__(message)
        self.status = status

    @property
    def rate_limited(self) -> bool:
        """GitHub refused the call for the token's rate limit (primary or
        secondary): a 403 or 429 whose message says so. Retrying later helps;
        a plain 403 (no access) does not."""
        return self.status in (403, 429) and "rate limit" in str(self).lower()


# What `repo_visibility` returns when GitHub refused the lookup for the
# token's rate limit, so a caller can say "retry later" and not "unknown".
RATE_LIMITED = "rate-limited"


class GitHubClient:
    """The calls both reviewers make. `transport` stands in for the network in
    tests: `(method, path, body, accept) -> (status, text)`."""

    def __init__(
        self, repo: str, token: str | None = None, transport: Any = None
    ) -> None:
        self.repo = repo
        self.token = token or os.environ.get("GITHUB_TOKEN", "")
        self._transport = transport or self._http

    def _http(
        self,
        method: str,
        path: str,
        body: Any = None,
        accept: str = "application/vnd.github+json",
    ) -> tuple[int, str]:
        url = path if path.startswith("http") else f"{API}{path}"
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(url, data=data, method=method)
        req.add_header("Accept", accept)
        req.add_header("X-GitHub-Api-Version", "2022-11-28")
        if self.token:
            req.add_header("Authorization", f"Bearer {self.token}")
        if data is not None:
            req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return r.status, r.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode("utf-8", "replace")

    def _call(
        self,
        method: str,
        path: str,
        body: Any = None,
        accept: str = "application/vnd.github+json",
    ) -> Any:
        status, text = self._transport(method, path, body, accept)
        if status >= 300:
            raise GitHubError(f"{method} {path}: HTTP {status}: {text[:300]}", status)
        # A diff, and a file read raw (`application/vnd.github.raw`), are text.
        if accept.endswith(("diff", ".raw")):
            return text
        return json.loads(text) if text else None

    # ---- reads ---------------------------------------------------------
    def pr(self, number: int) -> dict[str, Any]:
        return self._call("GET", f"/repos/{self.repo}/pulls/{number}")

    def diff(self, base: str, head: str) -> str:
        """base...head (merge-base) diff, the same range the PR shows."""
        return self._call(
            "GET",
            f"/repos/{self.repo}/compare/{base}...{head}",
            accept="application/vnd.github.diff",
        )

    def compare_status(self, base: str, head: str) -> str:
        """ "ahead" when `head` strictly descends from `base` — the only case in
        which an incremental base..head review is sound. Anything else (a
        force-push, a rebase) means a full review."""
        try:
            data = self._call(
                "GET", f"/repos/{self.repo}/compare/{base}...{head}?per_page=1"
            )
        except GitHubError:
            return "unknown"
        return str((data or EMPTY).get("status") or "unknown")

    def merge_base(self, base: str, head: str) -> str:
        """The merge base of `base...head` (what the PR's diff is against), or ""."""
        try:
            data = self._call(
                "GET", f"/repos/{self.repo}/compare/{base}...{head}?per_page=1"
            )
        except GitHubError:
            return ""
        return str(((data or EMPTY).get("merge_base_commit") or EMPTY).get("sha") or "")

    def repo_visibility(self, owner_repo: str) -> str | None:
        """Another repository's `visibility` (public | private | internal) as the
        GitHub API reports it to the reviewer's token; `RATE_LIMITED` when GitHub
        refused the lookup for the token's rate limit; or None when the lookup
        fails otherwise (a 404/403 on a repo the token cannot see, a 5xx, or a
        network error: DNS, a reset or a timeout surface from urlopen as
        OSError). Never raises."""
        q = urllib.parse.quote(owner_repo, safe="/")
        try:
            data = self._call("GET", f"/repos/{q}")
        except GitHubError as e:
            return RATE_LIMITED if e.rate_limited else None
        except (ValueError, OSError):
            return None
        if not isinstance(data, dict):
            return None
        got = cast("dict[str, object]", data).get("visibility")
        return str(got) if got else None

    def issue_comments(self, number: int) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        page = 1
        while True:
            batch = self._call(
                "GET",
                f"/repos/{self.repo}/issues/{number}/comments?per_page=100&page={page}",
            )
            out.extend(batch)
            if len(batch) < 100:
                return out
            page += 1

    def workflow_runs(self, workflow_file: str) -> list[dict[str, Any]]:
        """Every run of one workflow that is not yet finished, newest first.

        Listed by status (one query per entry of `ACTIVE_RUN_STATUSES`) and
        read to the last page. An unfiltered first page is not enough: comments
        that are not a request still start a (skipped) run, so a busy PR can push
        the review in progress past it, and a second review would start beside
        it.

        The queries are not one snapshot: a run can change status between
        them. They go in lifecycle order and a run only moves forward, so a run
        still active at the last query is in some response. At the first query
        it is at or past `requested`; at the last it is at or before
        `in_progress`. So at some query it is at or past that query's status,
        and at the next query at or before the next status. Being past one
        status means being at least at the next, and it cannot move back, so
        at the next query it is exactly there. (A run moves back only when
        waiting on an environment or a concurrency group, and neither workflow
        uses either.)"""
        seen: dict[int, dict[str, Any]] = {}
        for status in ACTIVE_RUN_STATUSES:
            for page in range(1, RUN_PAGES + 1):
                data = self._call(
                    "GET",
                    f"/repos/{self.repo}/actions/workflows/{workflow_file}/runs"
                    f"?status={status}&per_page={RUNS_PER_PAGE}&page={page}",
                )
                batch = list((data or EMPTY).get("workflow_runs") or [])
                for run in batch:
                    seen[int(run.get("id") or 0)] = run
                if len(batch) < RUNS_PER_PAGE:
                    break
        return [seen[k] for k in sorted(seen, reverse=True)]

    def react(self, comment_id: int, content: str) -> None:
        """A reaction on the request comment: 👀 started, 🚀 posted, 😕 failed/dropped.
        Best-effort — a reaction that fails must never fail the review."""
        try:
            self._call(
                "POST",
                f"/repos/{self.repo}/issues/comments/{comment_id}/reactions",
                {"content": content},
            )
        except GitHubError:
            pass

    def delete_comment(self, comment_id: int) -> None:
        self._call("DELETE", f"/repos/{self.repo}/issues/comments/{comment_id}")
