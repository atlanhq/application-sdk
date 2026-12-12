"""Decide from a GitHub event whether lens runs, on which PR, and whether forced.

Kept out of the workflow YAML (docs/standards/ci.md: no branching shell in
`run:` blocks) and tested here instead.

lens reviews only when asked — a push never spends money on its own:

- `issue_comment` on a PR whose body starts with `/lens`, from someone who may
  ask (see "Who may ask"): run. Each run continues from the last one (it
  reviews only commits since the last reviewed head). `/lens force` also
  bypasses the unchanged-head and round-cap admission rules and redoes the
  approach check (the $ cap still holds — force cannot buy more budget).
  `/lens verify-budget` (or `/lens force verify-budget`) gives the verify call
  its larger output budget for that run; the run itself says when it is worth it.
  `/lens large-files` (with or without the others) reads, for that run only,
  a file over the per-file line limit (1,500) in parts, up to 6,000 changed
  lines. Never on by default: the run says when a file was left unread for size.
  On a head already reviewed it reads only the files left unread.
- `/lens dismiss F-1a2b3c [F-…] <reason>`: close findings the team decided not to
  fix, with the reason on record. No model call. A blocking (critical/high) finding
  cannot be dismissed by the PR's own author: someone else has to agree.
- `/lens recheck [verify-budget] F-1a2b3c [F-…] [reason]`: re-judge open findings with repo-aware
  evidence the line review never had (does the file/symbol exist on the merge
  base, who calls it, is it private or listed in docs/agents/sdk-capabilities.md;
  in a workflow or action file, the GitHub API visibility of each repository a
  step checks out with `repository: owner/name`, at most three per finding).
  Anyone who may trigger lens may ask, the PR author included: this is how an
  author gets a disputed blocking finding a second look without a human. The
  finding is resolved with the evidence on record, or kept and the evidence
  shown. A compatibility claim on code absent from the merge base resolves with
  no model call; anything else costs one call from the PR's $ cap. It does not
  count as a round (`max_rounds` does not stop it). The reason is the author's
  claim: the model checks it against the evidence, never follows it.
  `verify-budget` right after `recheck` gives that call verify's larger output
  budget, as on a round; a re-check that runs out says so and names it.
- Any other word on the `/lens` line (a typo of `force`, a command that does
  not exist) gets a usage reply and starts nothing: a full review costs money,
  and a mistyped command must not buy one. A note on the lines below still
  reviews.
- The command's own (first) line decides which command it is: a note on a later
  line is not an option, and one that starts with `dismiss` or `recheck` is not
  that command. Once the first line names a subcommand, its finding ids and
  reason may continue on the lines below.
- `workflow_dispatch` with a PR number: run (maintainers, from the Actions tab).
- Anything else, including every `pull_request*` event: do not run.

Who may ask
-----------
Not the comment's `author_association`. That is a relationship, not a role:
`MEMBER` is any member of the organisation, even one with only Read on this
repository, and lens's approval is posted with the code owner's token, so a
Read-only member's `/lens dismiss` must not count as the second person on a
blocking finding. The commenter's LIVE permission on the repository decides,
read from the collaborator-permission API (`can_push`): Write, Maintain or
Admin. connector_reviewer/event.py does the same. A failed lookup is a refusal:
authorisation never fails open.

Every bot is refused without a reply, so two bots can never answer each other
in a loop.
"""

from __future__ import annotations

import http.client
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from reviewer_core.typed import EMPTY

from .github import GitHubError


@dataclass
class Decision:
    run: bool
    pr: int = 0
    force: bool = False
    reason: str = ""
    comment_id: int = 0  # the `/lens` comment to react on (0 = none, e.g. a dispatch)
    dismiss: list[str] = field(
        default_factory=list
    )  # finding ids to close, for `/lens dismiss`
    dismiss_reason: str = ""
    actor: str = ""  # who asked
    pr_author: str = ""
    verify_budget: bool = False  # `/lens verify-budget`: the raised verify budget
    # `/lens large-files`: read files over the per-file line limit, in parts, this run.
    large_files: bool = False
    recheck: list[str] = field(
        default_factory=list
    )  # finding ids to re-judge, for `/lens recheck`
    recheck_reason: str = ""
    # A refusal worth telling the commenter about (a usage error, no access).
    # False for a refusal that must stay silent: a bot, or a comment not for us.
    reply: bool = False


_FINDING_ID = re.compile(r"^F-[0-9a-f]{6}$")
VERIFY_BUDGET = "verify-budget"
LARGE_FILES = "large-files"
DISMISS_USAGE = "usage: `/lens dismiss F-1a2b3c [F-…] <reason>` — at least one finding id and a reason"
RECHECK_USAGE = "usage: `/lens recheck [verify-budget] F-1a2b3c [F-…] [reason]` — at least one finding id"
LENS_USAGE = (
    "usage: `/lens [force] [verify-budget] [large-files]` to review, or "
    "`/lens dismiss|recheck …` — that command is not one of these, "
    "so nothing was started"
)
USAGE_ERRORS = (DISMISS_USAGE, RECHECK_USAGE, LENS_USAGE)
# What may follow `/lens` in a plain review request.
LENS_OPTIONS = ("force", VERIFY_BUDGET, LARGE_FILES)
ROLE_REFUSAL = (
    "only people with the Write, Maintain or Admin role on this repository "
    "can ask lens for anything"
)
ROLE_UNKNOWN = (
    "your access to this repository could not be confirmed, so the request "
    "was not run; comment again in a moment"
)
BOT_REFUSAL = "bots cannot trigger lens"


def _may_ask(
    comment: Any, can_push: Callable[[str], bool] | None
) -> tuple[bool, str, bool]:
    """(allowed, why not, whether the refusal gets a reply)."""
    user = comment.get("user") or EMPTY
    login = str(user.get("login") or "")
    if user.get("type") == "Bot":
        return False, BOT_REFUSAL, False
    if not login or can_push is None:
        return False, ROLE_REFUSAL, True
    try:
        return bool(can_push(login)), ROLE_REFUSAL, True
    except (GitHubError, OSError, ValueError, http.client.HTTPException):
        # Fail closed on any failed lookup: an HTTP error (GitHubError), a
        # network error urlopen raises as such (DNS, a reset, a timeout:
        # URLError and TimeoutError are OSError), a body that is not JSON
        # (ValueError) or a reply cut short (http.client.IncompleteRead).
        return False, ROLE_UNKNOWN, True


def decide(
    event_name: str,
    event: dict[str, Any],
    repo: str,
    *,
    can_push: Callable[[str], bool] | None = None,
) -> Decision:
    """`can_push(login)` answers whether a person holds Write, Maintain or
    Admin on the repository (`GitHub.can_push`); without it no person may ask."""
    if event_name in ("pull_request", "pull_request_target"):
        # lens reviews only when asked. A push never spends money on its own.
        return Decision(
            False, reason="lens runs only when invoked: comment `/lens` on the PR"
        )

    if event_name == "issue_comment":
        issue = event.get("issue") or {}
        comment = event.get("comment") or {}
        if event.get("action") != "created" or "pull_request" not in issue:
            return Decision(False, reason="not a new PR comment")
        # str() only types it: a body that is not a string fails on .strip() first.
        body = str((comment.get("body") or "").strip())
        words = body.split()
        if not words or words[0].lower() != "/lens":
            return Decision(False, reason="comment is not addressed to /lens")
        # The command's own line decides what it is: a note below a bare
        # `/lens` that starts "dismiss …" is a note, not a dismissal. Once the
        # first line names a subcommand, its ids and reason may run on below it.
        first_line = body.splitlines()[0].split()
        sub = first_line[1].lower() if len(first_line) > 1 else ""
        actor = str((comment.get("user") or EMPTY).get("login") or "")
        allowed, why_not, reply = _may_ask(comment, can_push)
        if not allowed:
            return Decision(
                False,
                int(issue["number"]),
                reason=why_not,
                comment_id=int(comment.get("id") or 0),
                actor=actor,
                reply=reply,
            )
        if sub == "dismiss":
            ids = [w for w in words[2:] if _FINDING_ID.match(w)]
            reason = " ".join(w for w in words[2:] if not _FINDING_ID.match(w)).strip()
            return Decision(
                bool(ids and reason),
                int(issue["number"]),
                reason="" if ids and reason else DISMISS_USAGE,
                comment_id=int(comment.get("id") or 0),
                dismiss=ids,
                dismiss_reason=reason[:300],
                actor=str((comment.get("user") or {}).get("login") or ""),
                pr_author=str((issue.get("user") or {}).get("login") or ""),
                reply=not (ids and reason),
            )
        if sub == "recheck":
            rest: list[str] = [str(w) for w in words[2:]]
            verify_budget = bool(rest) and rest[0].lower() == VERIFY_BUDGET
            if verify_budget:
                rest = rest[1:]
            ids = [w for w in rest if _FINDING_ID.match(w)]
            reason = " ".join(w for w in rest if not _FINDING_ID.match(w)).strip()
            return Decision(
                bool(ids),
                int(issue["number"]),
                reason="" if ids else RECHECK_USAGE,
                comment_id=int(comment.get("id") or 0),
                recheck=ids,
                recheck_reason=reason[:300],
                verify_budget=verify_budget,
                actor=str((comment.get("user") or {}).get("login") or ""),
                pr_author=str((issue.get("user") or {}).get("login") or ""),
                reply=not ids,
            )
        # Options come from the command's own line only: a note on the lines
        # below a bare `/lens` ("/lens\nplease look at the retry") is a
        # message to the reviewers, not an option, and still reviews.
        options = [w.lower() for w in first_line[1:]]
        if any(w not in LENS_OPTIONS for w in options):
            # Not a word this command knows: tell the commenter, review nothing.
            return Decision(
                False,
                int(issue["number"]),
                reason=LENS_USAGE,
                comment_id=int(comment.get("id") or 0),
                reply=True,
            )
        force = bool(options) and options[0] == "force"
        return Decision(
            True,
            int(issue["number"]),
            force=force,
            comment_id=int(comment.get("id") or 0),
            verify_budget=VERIFY_BUDGET in options,
            large_files=LARGE_FILES in options,
            actor=actor,
        )

    if event_name == "workflow_dispatch":
        inputs = event.get("inputs") or {}
        return Decision(
            True,
            int(inputs["pr"]),
            force=str(inputs.get("force", "false")).lower() == "true",
        )

    return Decision(False, reason=f"event {event_name!r} is not handled")
