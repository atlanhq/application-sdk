#!/usr/bin/env python3
"""Developer Certificate of Origin (DCO) sign-off check for outside contributors.

Every commit an outside contributor adds to a PR must carry the trailer that
``git commit -s`` writes::

    Signed-off-by: Jane Doe <jane@example.com>

and the trailer's email must equal the commit's author email (compared
case-insensitively). That trailer is the contributor's attestation of the DCO
(https://developercertificate.org/).

Who is checked, decided from the ``pull_request`` event payload:

* A PR whose author is an org owner, member or repo collaborator
  (``author_association`` OWNER / MEMBER / COLLABORATOR), or a bot account
  (``user.type == "Bot"``), passes without looking at its commits. Bots such as
  ``renovate[bot]`` report ``CONTRIBUTOR``, so the type check is what exempts
  them.
* Otherwise each commit is checked, except one whose GitHub-resolved author is
  a bot, or is a login other than the PR author that has write or admin
  permission on this repo: a maintainer's follow-up commit pushed onto a fork
  branch. A commit whose author email links to no GitHub account is checked. If
  the permission lookup fails, the commit is checked (fail closed): the worst
  case is a maintainer signing off their own commit.

On ``merge_group`` the check passes without re-checking: the queue only admits
a PR whose required checks passed on its head, and the commits it adds are the
ones already checked there.

Usage:
    python3 dco_check.py --event-name "$GITHUB_EVENT_NAME" \
        --event-path "$GITHUB_EVENT_PATH" --repo "$GITHUB_REPOSITORY"

Exits 1 when a checked commit lacks a matching sign-off, 0 otherwise. The
result goes to the job summary; a failure is also an ``::error`` annotation.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass
from pathlib import Path

from _gh import JSON, GhError, gh_json, gh_paginated
from _gha import append_summary

EXEMPT_ASSOCIATIONS = frozenset({"OWNER", "MEMBER", "COLLABORATOR"})
# `permission` in the collaborator-permission response folds maintain into
# write and triage into read, so these two cover every role that can push.
PUSH_PERMISSIONS = frozenset({"admin", "write"})
CONTRIBUTING_DCO_URL = (
    "https://github.com/atlanhq/application-sdk/blob/main/CONTRIBUTING.md"
    "#sign-off-your-commits-dco"
)
# The REST PR-commits listing returns at most this many commits.
COMMIT_LISTING_CAP = 250

_SIGNOFF = re.compile(
    r"^signed-off-by:.*<([^<>\s]+)>\s*$", re.IGNORECASE | re.MULTILINE
)


@dataclass(frozen=True)
class Commit:
    sha: str
    subject: str
    author_email: str
    author_login: str | None
    author_is_bot: bool
    signoff_emails: tuple[str, ...]


@dataclass(frozen=True)
class Violation:
    commit: Commit
    reason: str


def signoff_emails(message: str) -> tuple[str, ...]:
    """The emails of every ``Signed-off-by:`` line in a commit message."""
    return tuple(match.group(1) for match in _SIGNOFF.finditer(message))


def _obj(value: JSON) -> dict[str, JSON]:
    """``value`` when it is a JSON object, else an empty one."""
    return value if isinstance(value, dict) else {}


def _str(value: JSON) -> str:
    """``value`` when it is a JSON string, else ``""``."""
    return value if isinstance(value, str) else ""


@dataclass(frozen=True)
class PullRequest:
    number: int
    author_login: str
    author_association: str
    author_is_bot: bool

    @classmethod
    def from_event(cls, event: JSON) -> PullRequest:
        """The ``pull_request`` object of a ``pull_request`` event payload."""
        pull_request = _obj(_obj(event).get("pull_request"))
        number = pull_request.get("number")
        if not isinstance(number, int):
            raise ValueError("event payload has no pull_request.number")
        user = _obj(pull_request.get("user"))
        return cls(
            number=number,
            author_login=_str(user.get("login")),
            author_association=_str(pull_request.get("author_association")),
            author_is_bot=user.get("type") == "Bot",
        )


def parse_commit(item: dict[str, JSON]) -> Commit:
    """One item of ``GET /repos/{repo}/pulls/{n}/commits``."""
    detail = _obj(item.get("commit"))
    message = _str(detail.get("message"))
    user = _obj(item.get("author"))
    login = _str(user.get("login")) or None
    return Commit(
        sha=_str(item.get("sha")),
        subject=message.splitlines()[0] if message else "",
        author_email=_str(_obj(detail.get("author")).get("email")),
        author_login=login,
        author_is_bot=user.get("type") == "Bot"
        or (login is not None and login.endswith("[bot]")),
        signoff_emails=signoff_emails(message),
    )


def is_exempt_author(pull_request: PullRequest) -> bool:
    """True when the PR's author is an org member, collaborator, or a bot."""
    return (
        pull_request.author_association in EXEMPT_ASSOCIATIONS
        or pull_request.author_is_bot
    )


def has_push_access(repo: str, login: str) -> bool:
    """Does ``login`` have write or admin permission on ``repo``?

    Any lookup failure is ``False``, so the commit is checked rather than
    skipped.
    """
    try:
        body = gh_json(["api", f"repos/{repo}/collaborators/{login}/permission"])
    except GhError as exc:
        print(
            f"::notice::could not read {login}'s permission, checking the commit: {exc}"
        )
        return False
    return _str(_obj(body).get("permission")) in PUSH_PERMISSIONS


def needs_signoff(commit: Commit, pr_author: str, repo: str) -> bool:
    """Is this commit one the outside contributor is responsible for?"""
    if commit.author_is_bot:
        return False
    if commit.author_login is None or commit.author_login == pr_author:
        return True
    return not has_push_access(repo, commit.author_login)


def violation_for(commit: Commit) -> Violation | None:
    """Why ``commit`` fails the DCO check, or ``None`` when it passes."""
    if not commit.signoff_emails:
        return Violation(commit, "no `Signed-off-by:` line")
    author = commit.author_email.casefold()
    if any(email.casefold() == author for email in commit.signoff_emails):
        return None
    found = ", ".join(f"`{e}`" for e in commit.signoff_emails)
    return Violation(
        commit,
        f"`Signed-off-by:` email {found} does not match the author email "
        f"`{commit.author_email}`",
    )


def _cell(text: str) -> str:
    """``text`` made safe for one Markdown table cell."""
    return text.replace("|", "\\|")


def failure_summary(violations: list[Violation], commit_count: int) -> str:
    rows = "\n".join(
        f"| `{v.commit.sha[:7]}` | {_cell(v.commit.subject)} | {v.reason} |"
        for v in violations
    )
    return f"""## DCO sign-off missing

This repository asks outside contributors to certify the
[Developer Certificate of Origin](https://developercertificate.org/) by
signing off each commit. These commits are not signed off:

| Commit | Subject | Problem |
|--------|---------|---------|
{rows}

To fix it, sign off every commit on the branch and force-push:

```bash
git rebase --signoff HEAD~{commit_count}
git push --force-with-lease
```

The sign-off email must equal the commit's author email. If they differ, set
`git config user.email` to the address you want, then re-author and sign off
instead:

```bash
git rebase --exec "git commit --amend --no-edit --reset-author --signoff" HEAD~{commit_count}
git push --force-with-lease
```

Use `git commit -s` for future commits. Setup, including signing off
automatically: {CONTRIBUTING_DCO_URL}
"""


def check_pull_request(repo: str, pull_request: PullRequest) -> int:
    """Check one PR's commits. Returns the process exit code."""
    number = pull_request.number
    pr_author = pull_request.author_login
    if is_exempt_author(pull_request):
        kind = " (bot)" if pull_request.author_is_bot else ""
        append_summary(
            f"DCO sign-off not required: PR #{number} author `{pr_author}` "
            f"is `{pull_request.author_association}`{kind}.\n"
        )
        return 0

    items = gh_paginated(f"repos/{repo}/pulls/{number}/commits")
    if len(items) >= COMMIT_LISTING_CAP:
        message = (
            f"PR #{number} has {len(items)} or more commits, and GitHub lists at "
            f"most {COMMIT_LISTING_CAP}, so the DCO check cannot see them all. "
            "Squash the branch and force-push."
        )
        print(f"::error title=DCO sign-off::{message}")
        append_summary(f"## DCO sign-off\n\n{message}\n")
        return 1

    commits = [parse_commit(item) for item in items]
    checked = [c for c in commits if needs_signoff(c, pr_author, repo)]
    violations = [v for v in map(violation_for, checked) if v is not None]
    skipped = len(commits) - len(checked)

    if not violations:
        append_summary(
            f"DCO sign-off present on all {len(checked)} checked commit(s) "
            f"of PR #{number} ({skipped} maintainer or bot commit(s) skipped).\n"
        )
        return 0

    for v in violations:
        print(f"{v.commit.sha[:7]} {v.commit.subject}: {v.reason}")
    append_summary(failure_summary(violations, len(commits)))
    print(
        f"::error title=DCO sign-off missing::{len(violations)} commit(s) lack a "
        "matching Signed-off-by line. Fix: git rebase --signoff "
        f"HEAD~{len(commits)} && git push --force-with-lease (details in the job summary)."
    )
    return 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="DCO sign-off check for outside-contributor PRs."
    )
    parser.add_argument("--event-name", required=True)
    parser.add_argument("--event-path", required=True, type=Path)
    parser.add_argument("--repo", required=True)
    args = parser.parse_args(argv)

    if args.event_name == "merge_group":
        append_summary(
            "DCO sign-off was checked on the PR before it entered the merge queue; passing.\n"
        )
        return 0
    if args.event_name != "pull_request":
        print(f"::error title=DCO sign-off::unsupported event {args.event_name!r}")
        return 1

    event: JSON = json.loads(args.event_path.read_text(encoding="utf-8"))
    return check_pull_request(args.repo, PullRequest.from_event(event))


if __name__ == "__main__":
    sys.exit(main())
