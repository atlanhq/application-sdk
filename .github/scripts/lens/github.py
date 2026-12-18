"""The GitHub REST calls lens makes — nothing more.

Everything about the PR comes in as data through these calls (the diff, the
head-side text of changed files); the job never checks out or runs PR code.
"""

from __future__ import annotations

import base64
import os
import urllib.parse
from collections.abc import Mapping
from typing import Any, cast

from reviewer_core.rest import (  # noqa: F401 - re-exported
    ACTIVE_RUN_STATUSES,
    GitHubClient,
    GitHubError,
)
from reviewer_core.typed import EMPTY

DEFAULT_BOT_LOGIN = "atlan-app-fleet[bot]"


def bot_login() -> str:
    """The one identity whose comments lens trusts as its own (state, summary).

    lens posts with a fleet App token, so this is the App's bot. It is
    deliberately NOT `github-actions[bot]`: any same-repo PR can add a
    workflow that comments as github-actions[bot] and forge lens's state
    (reset its spend ledger, close findings); only the App's key can post as
    the App."""
    return os.environ.get("LENS_BOT_LOGIN") or DEFAULT_BOT_LOGIN


class GitHub(GitHubClient):
    def file_at(self, path: str, ref: str) -> str | None:
        q = urllib.parse.quote(path)
        try:
            data = self._call("GET", f"/repos/{self.repo}/contents/{q}?ref={ref}")
        except GitHubError:
            return None
        if isinstance(data, dict) and data.get("encoding") == "base64":
            return base64.b64decode(data["content"]).decode("utf-8", "replace")
        return None

    def _permissions(self, login: str) -> Mapping[str, object]:
        """`user.permissions` for `login` on this repository, read live from the
        collaborator-permission API. A failed call, or a reply whose `user` or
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
        return cast("Mapping[str, object]", node)

    def can_push(self, login: str) -> bool:
        """Whether `login` holds Write, Maintain or Admin on this repository.

        `user.permissions.push` is true exactly for those roles and for a
        custom role built on Write; Read and Triage are false. A reply without
        the field reads as no access."""
        return self._permissions(login).get("push") is True

    def is_admin(self, login: str) -> bool:
        """Whether `login` is an admin of this repository (the Admin role, or an
        organisation owner). Maintain and Write are not. A reply without the
        field reads as not an admin."""
        return self._permissions(login).get("admin") is True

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
