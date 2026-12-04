"""The GitHub REST calls lens makes — nothing more.

Everything about the PR comes in as data through these calls (the diff, the
head-side text of changed files); the job never checks out or runs PR code.
"""

from __future__ import annotations

import base64
import json
import os
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Mapping
from typing import Any, cast

from reviewer_core.typed import EMPTY

API = "https://api.github.com"
DEFAULT_BOT_LOGIN = "atlan-app-fleet[bot]"

# The statuses of a workflow run that has not finished, in the order a run
# moves through them. lock.py yields only to an older run in one of these. The
# Actions API filters by one status a query, so `workflow_runs` queries them in
# THIS order: a run that moves on between two queries then still matches a
# later one (see its docstring). Do not reorder.
ACTIVE_RUN_STATUSES = ("requested", "pending", "waiting", "queued", "in_progress")
RUNS_PER_PAGE = 100
# The Actions API returns at most 1,000 results for a filtered listing.
RUN_PAGES = 10


def bot_login() -> str:
    """The one identity whose comments lens trusts as its own (state, summary).

    lens posts with a fleet App token, so this is the App's bot. It is
    deliberately NOT `github-actions[bot]`: any same-repo PR can add a
    workflow that comments as github-actions[bot] and forge lens's state
    (reset its spend ledger, close findings); only the App's key can post as
    the App."""
    return os.environ.get("LENS_BOT_LOGIN") or DEFAULT_BOT_LOGIN


class GitHubError(RuntimeError):
    pass


class GitHub:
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
            with urllib.request.urlopen(req, timeout=60) as r:  # noqa: S310 - fixed api.github.com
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
            raise GitHubError(f"{method} {path}: HTTP {status}: {text[:300]}")
        if accept.endswith("diff"):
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
        return str((data or {}).get("status") or "unknown")

    def merge_base(self, base: str, head: str) -> str:
        """The merge base of `base...head` (what the PR's diff is against), or ""."""
        try:
            data = self._call(
                "GET", f"/repos/{self.repo}/compare/{base}...{head}?per_page=1"
            )
        except GitHubError:
            return ""
        return str(((data or {}).get("merge_base_commit") or {}).get("sha") or "")

    def file_at(self, path: str, ref: str) -> str | None:
        q = urllib.parse.quote(path)
        try:
            data = self._call("GET", f"/repos/{self.repo}/contents/{q}?ref={ref}")
        except GitHubError:
            return None
        if isinstance(data, dict) and data.get("encoding") == "base64":
            return base64.b64decode(data["content"]).decode("utf-8", "replace")
        return None

    def can_push(self, login: str) -> bool:
        """Whether `login` holds Write, Maintain or Admin on this repository,
        read live from the collaborator-permission API.

        `user.permissions.push` is true exactly for those roles and for a
        custom role built on Write; Read and Triage are false. A reply without
        the field reads as no access. A failed call, or a reply whose `user` or
        `permissions` is not an object, raises GitHubError and the caller
        refuses: authorisation never fails open."""
        q = urllib.parse.quote(login, safe="")
        path = f"/repos/{self.repo}/collaborators/{q}/permission"
        node: object = self._call("GET", path) or EMPTY
        for key in ("user", "permissions"):
            if not isinstance(node, Mapping):
                raise GitHubError(f"GET {path}: reply is not a permission object")
            node = cast("Mapping[str, object]", node).get(key) or EMPTY
        if not isinstance(node, Mapping):
            raise GitHubError(f"GET {path}: reply is not a permission object")
        return cast("Mapping[str, object]", node).get("push") is True

    def repo_visibility(self, owner_repo: str) -> str | None:
        """Another repository's `visibility` (public | private | internal) as the
        GitHub API reports it to lens's token, or None when the lookup fails (a
        404/403 on a repo the token cannot see, a 5xx, or a network error: DNS,
        a reset or a timeout surface from urlopen as OSError). Never raises."""
        q = urllib.parse.quote(owner_repo, safe="/")
        try:
            data = self._call("GET", f"/repos/{q}")
        except (GitHubError, ValueError, OSError):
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

    def newest_status(
        self, sha: str, context: str, max_pages: int = 10
    ) -> dict[str, Any] | None:
        """The newest commit status on `sha` for `context`, whoever set it.

        The listing is newest first but mixes every context, so a head busy
        with other statuses can push `context` past the first page. Pages are
        read until it appears or the listing ends, up to `max_pages` pages of
        100. None when it is not found within them."""
        for page in range(1, max_pages + 1):
            batch = (
                self._call(
                    "GET",
                    f"/repos/{self.repo}/commits/{sha}/statuses"
                    f"?per_page=100&page={page}",
                )
                or []
            )
            for status in batch:
                if status.get("context") == context:
                    return status
            if len(batch) < 100:
                return None
        return None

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
                batch = list((data or {}).get("workflow_runs") or [])
                for run in batch:
                    seen[int(run.get("id") or 0)] = run
                if len(batch) < RUNS_PER_PAGE:
                    break
        return [seen[k] for k in sorted(seen, reverse=True)]

    def run_jobs(self, run_id: int) -> list[dict[str, Any]]:
        """Jobs of a run's latest attempt (lens has one job, so one page)."""
        data = self._call(
            "GET", f"/repos/{self.repo}/actions/runs/{run_id}/jobs?per_page=100"
        )
        return list((data or {}).get("jobs") or [])

    # ---- writes --------------------------------------------------------
    def set_status(
        self, sha: str, state: str, description: str, target_url: str = ""
    ) -> None:
        """The `lens` commit status on `sha`: success | failure | error | pending.
        This is the green/red signal (and what branch protection can require)."""
        body = {"state": state, "context": "lens", "description": description[:140]}
        if target_url:
            body["target_url"] = target_url
        self._call("POST", f"/repos/{self.repo}/statuses/{sha}", body)

    def react(self, comment_id: int, content: str) -> None:
        """A reaction on the `/lens` comment: 👀 started, 🚀 posted, 😕 failed/dropped.
        Best-effort — a reaction that fails must never fail the review."""
        try:
            self._call(
                "POST",
                f"/repos/{self.repo}/issues/comments/{comment_id}/reactions",
                {"content": content},
            )
        except GitHubError:
            pass

    def comment(self, number: int, body: str) -> int:
        """Posts a PR comment; returns its id (0 if GitHub did not say)."""
        out = self._call(
            "POST", f"/repos/{self.repo}/issues/{number}/comments", {"body": body}
        )
        return int((out or {}).get("id") or 0)

    def edit_comment(self, comment_id: int, body: str) -> None:
        self._call(
            "PATCH", f"/repos/{self.repo}/issues/comments/{comment_id}", {"body": body}
        )

    def delete_comment(self, comment_id: int) -> None:
        self._call("DELETE", f"/repos/{self.repo}/issues/comments/{comment_id}")

    def upsert_comment(self, number: int, marker: str, body: str) -> str:
        """One sticky comment per PR, edited in place — never a new one per round.
        Returns the comment's URL (the `lens` status links to it)."""
        for c in self.issue_comments(number):
            if (
                marker in (c.get("body") or "")
                and (c.get("user") or {}).get("login") == bot_login()
            ):
                out = self._call(
                    "PATCH",
                    f"/repos/{self.repo}/issues/comments/{c['id']}",
                    {"body": body},
                )
                return str((out or {}).get("html_url") or c.get("html_url") or "")
        out = self._call(
            "POST", f"/repos/{self.repo}/issues/{number}/comments", {"body": body}
        )
        return str((out or {}).get("html_url") or "")

    def reviews(self, number: int) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        page = 1
        while True:
            batch = self._call(
                "GET",
                f"/repos/{self.repo}/pulls/{number}/reviews?per_page=100&page={page}",
            )
            out.extend(batch or [])
            if len(batch or []) < 100:
                return out
            page += 1

    def approve(self, number: int, head: str, body: str) -> int:
        """Posts an APPROVE review; returns its id (0 if GitHub did not say)."""
        out = self._call(
            "POST",
            f"/repos/{self.repo}/pulls/{number}/reviews",
            {"commit_id": head, "event": "APPROVE", "body": body},
        )
        return int((out or {}).get("id") or 0)

    def dismiss_review(self, number: int, review_id: int, message: str) -> None:
        self._call(
            "PUT",
            f"/repos/{self.repo}/pulls/{number}/reviews/{review_id}/dismissals",
            {"message": message, "event": "DISMISS"},
        )
