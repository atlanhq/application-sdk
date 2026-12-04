#!/usr/bin/env python3
"""Turn a `/e2e` or `/gate-check` PR comment into exactly one test run (FND-3839).

Why comments and not labels
---------------------------
Labels used to request the expensive test legs. A `pull_request` workflow can
only see a label add by subscribing to `labeled`, and GitHub has no trigger-level
filter for WHICH label, so every bot or human label add created another run on
the same head commit. That second run's concurrency group cancelled the first
run's jobs, and the cancelled run's gate published a FAILURE on a required
context, blocking the PR (FND-48, FND-2167, FND-3832). A comment is an explicit,
one-shot request that creates no `pull_request` event at all.

What a request means
--------------------
Both commands are bound to the PR's head commit at the moment of the request,
and so is the verdict, which lands as a commit status on that SHA:

* `/e2e` — run the live-tenant e2e suite on the head commit. The verdict is the
  `e2e` status, which the Tests Gate and the Release Gate already read.
* `/gate-check` — opt a `bump-version*` PR into its full release gate (FND-3748).
  The verdict is the `gate-check` status.

A push makes a new commit with no status, so a request never outlives the code
it was made for. That replaces the old "consume the label" housekeeping.

Never run the same thing twice
------------------------------
* A commit whose verdict is already `success` is not re-run (`/e2e force` and
  `/gate-check force` override this deliberately).
* A commit with a request still in flight is not re-run: the workflow runs are
  read from the Actions API by head SHA, and the commit status is read too.
* The caller serialises requests per PR (`concurrency:` on the command
  workflow), so two comments cannot both pass the checks above at once.

Two modes, one decision
-----------------------
`dispatch` (connector repos): start the workflows on the PR branch with
`workflow_dispatch`. A `/e2e` run asks for `run_e2e: only`, which the scaffolded
`tests.yaml` reports under `e2e / …` instead of `tests / …`. That matters: GitHub
resolves a required check to the NEWEST suite on the commit and counts a skipped
job as a pass, so an e2e-only run publishing `tests / Unit` (skipped) would
override a real unit failure from the PR run. A branch whose `tests.yaml`
predates that template is refused with "rebase onto main", for the same reason.

`rerun` (application-sdk): its PR workflows cannot be dispatched without that
same collision, so the request is posted as a marker status and the runs on the
commit that started before the marker are re-run; they read the marker live.
A `/e2e` there also re-runs SDK Gate, whose integration tier otherwise runs only
in the merge queue (FND-4306). There the `gate-check` status is only the opt-in
marker, `success` before any test has run; the verdict is the required checks
(SDK Gate, and Connector Tests Gate, which includes the SDR leg — FND-4486).

Security
--------
The command workflow is triggered by `issue_comment`, which runs the
default-branch workflow file with secrets. It never checks out PR code: this
script reads the PR through the REST API and only dispatches or re-runs
workflows, which then run with the trust of their own event. Only commenters
with the Write, Maintain or Admin role on the repository are honoured — read
live from the collaborator-permission API, because a comment's
`author_association` is a relationship rather than a role (`MEMBER` is any org
member, even one with only Read). Bots are refused (no comment loops), and fork
PRs are refused (a fork's branch is not in this repository to dispatch on).

One bot is honoured, for one command (FND-4037): the release train posts a
plain `/gate-check` on a `bump-version*` PR as its own GitHub App,
`atlan-connectivity-release-train`. That
comment is accepted only when it is a Bot comment whose
`performed_via_github_app.slug` equals ``--trusted-app`` and whose author is
that App's bot account (``<slug>[bot]``) — both set by GitHub from the token
that posted the comment, which no commenter can forge; App names are unique on
GitHub and an App can only comment where an org admin installed it — and the
PR's head branch is a bump branch. The App has no collaborator role to read, so
its identity is the authorisation; the role check is skipped for it alone.
`/gate-check force`, `/e2e`, any other bot, any other App, and every request
when no trusted App is configured stay refused. The verdict path is unchanged.

The dispatch and the `gate-check` request status are made as the fleet GitHub
App (``DISPATCH_TOKEN``, minted by the caller for this one repository with
`actions: write` and `statuses: write` only); every other call uses the job's
GITHUB_TOKEN. The request is the App's because the verdict driver and Release
Gate trust only the App's `gate-check` rows (FND-5707): any workflow a PR branch
adds can post as github-actions[bot]. GitHub starts no workflow from an event
GITHUB_TOKEN caused, so a run it dispatched never fires the `workflow_run` that
settles `/gate-check` (FND-3934). Without the App token `/gate-check` is
refused rather than left pending forever; `/e2e` still runs, since its verdict
comes from the run itself.

Kept out of the workflow YAML per docs/standards/ci.md and tested in
tests/test_pr_test_command.py.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Any
from urllib.parse import quote

#: A cheap first filter on the comment's ``author_association``. It is a
#: relationship, not a role — ``MEMBER`` is any org member, even one with only
#: Read here — so it is never sufficient: :meth:`GitHub.can_push` decides.
TRUSTED = frozenset({"OWNER", "MEMBER", "COLLABORATOR"})

ROLE_REFUSAL = (
    "only people with the Write, Maintain or Admin role on this repository "
    "can request test runs"
)
ADMIN_REFUSAL = (
    "only people with the Admin role on this repository can request the release gate"
)

TRUSTED_APP_REFUSAL = (
    "the release-train App may only request `/gate-check` on a `bump-version*` PR"
)
BOT_REFUSAL = "bots cannot request test runs"

NO_APP_REFUSAL = (
    "`/gate-check` needs this repository's `test-commands.yaml` to pass the fleet "
    "App secrets, so its verdict can arrive. Run `atlan-application-sdk-conformance "
    "bootstrap --resync` on the default branch, then comment `/gate-check` again."
)

E2E = "/e2e"
GATE_CHECK = "/gate-check"
COMMANDS = (E2E, GATE_CHECK)
FORCE = "force"

#: Commit-status contexts. `e2e` is shared with tests-reusable.yaml
#: (e2e_commit_verdict.py, record_e2e_verdict.py) and the Release Gate.
E2E_CONTEXT = "e2e"
GATE_CHECK_CONTEXT = "gate-check"
#: The application-sdk marker for "e2e was requested on this commit".
E2E_REQUEST_CONTEXT = "e2e-request"

BUMP_BRANCH_PREFIX = "bump-version"

#: The connector `tests.yaml` marker that proves the branch reports an
#: e2e-only run under `e2e / …`. Pinned against the bootstrap template by the
#: tests, so the two cannot drift.
E2E_ONLY_MARKER = "inputs.run_e2e == 'only'"

#: Connector workflows a `/gate-check` dispatches, in order. Missing ones are
#: skipped: not every repo carries every scaffold.
TESTS_WORKFLOW = "tests.yaml"
GATE_CHECK_WORKFLOWS = (
    TESTS_WORKFLOW,
    "checks.yml",
    "conformance.yaml",
    "vulnerability-scan.yml",
)

#: application-sdk workflows a `/gate-check` re-runs (rerun mode).
SDK_GATE_CHECK_WORKFLOWS = ("sdk-gate.yaml", "pull_request.yaml", "codeql.yaml")
#: The application-sdk workflow and job a `/e2e` re-runs (rerun mode). Re-running
#: a job re-runs its dependents, i.e. the e2e legs and the connector gate.
SDK_E2E_WORKFLOW = "pull_request.yaml"
SDK_E2E_REQUEST_JOB = "Decide e2e request"
#: `/e2e` also re-runs SDK Gate's integration-request job, which reads the
#: marker and runs the integration tier on the PR. Only the tier and the gate
#: depend on it, so the unit legs are not re-run (FND-4306).
SDK_GATE_WORKFLOW = "sdk-gate.yaml"
SDK_INTEGRATION_REQUEST_JOB = "Decide integration request"
#: Per workflow, the job a `/e2e` re-runs (its dependents re-run with it).
SDK_E2E_RERUN_JOBS = {
    SDK_E2E_WORKFLOW: SDK_E2E_REQUEST_JOB,
    SDK_GATE_WORKFLOW: SDK_INTEGRATION_REQUEST_JOB,
}

ACTIVE_RUN_STATES = frozenset(
    {"queued", "in_progress", "waiting", "requested", "pending"}
)

GH_TIMEOUT_S = 120


# ── The comment ────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Request:
    run: bool
    command: str = ""
    pr: int = 0
    force: bool = False
    comment_id: int = 0
    actor: str = ""
    reason: str = ""
    #: Posted by the trusted release-train App (FND-4037). Its identity is proven by
    #: ``performed_via_github_app.slug``, so no collaborator role is read for it,
    #: but the PR must still be a bump PR (:func:`_role_allows`).
    via_trusted_app: bool = False


_APP_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]*$")


def _is_trusted_app_gate_check(comment: dict, words: list, trusted_app: str) -> bool:
    """A plain `/gate-check` posted by the configured trusted GitHub App.

    Matched on the App's name (slug) as GitHub attributes the comment, AND the
    comment's author being that App's bot account. Fails closed: no configured
    App, a malformed name, any word after the command (so never `force`), a
    missing App attribution, or any mismatch is "no".
    """
    trusted = (trusted_app or "").strip()
    if not _APP_SLUG_RE.match(trusted):
        return False
    if words != [GATE_CHECK]:
        return False
    app = comment.get("performed_via_github_app") or {}
    if app.get("slug") != trusted:
        return False
    user = comment.get("user") or {}
    return user.get("type") == "Bot" and user.get("login") == f"{trusted}[bot]"


def decide(event_name: str, event: dict, trusted_app: str = "") -> Request:
    """Whether a GitHub event is an honoured test command, and which.

    ``trusted_app`` is the name (slug) of the GitHub App whose plain
    `/gate-check` is honoured (FND-4037); empty turns that off.
    """
    if event_name != "issue_comment":
        return Request(False, reason=f"event {event_name!r} is not a PR comment")
    issue = event.get("issue") or {}
    comment = event.get("comment") or {}
    if event.get("action") != "created" or "pull_request" not in issue:
        return Request(False, reason="not a new PR comment")
    words = (comment.get("body") or "").strip().split()
    words = [w.lower() for w in words]
    command = words[0] if words else ""
    if command not in COMMANDS:
        return Request(False, reason="comment is not a test command")
    pr = int(issue["number"])
    comment_id = int(comment.get("id") or 0)
    user = comment.get("user") or {}
    actor = str(user.get("login") or "")
    if user.get("type") == "Bot":
        if _is_trusted_app_gate_check(comment, words, trusted_app):
            return Request(
                True, command, pr, False, comment_id, actor, via_trusted_app=True
            )
        return Request(
            False,
            command,
            pr,
            comment_id=comment_id,
            actor=actor,
            reason=BOT_REFUSAL,
        )
    if comment.get("author_association") not in TRUSTED:
        return Request(
            False,
            command,
            pr,
            comment_id=comment_id,
            actor=actor,
            reason=ROLE_REFUSAL,
        )
    force = len(words) > 1 and words[1] == FORCE
    return Request(True, command, pr, force, comment_id, actor)


# ── What the repository says right now ─────────────────────────────────────


@dataclass(frozen=True)
class PullRequest:
    number: int
    head_sha: str
    head_ref: str
    head_repo: str
    base_repo: str
    state: str
    base_ref: str = ""
    #: Commits on the base branch the head does not contain. A dispatched run
    #: tests the branch tip, not the PR's merge with its base as a
    #: `pull_request` run does, so a branch behind its base is tested against
    #: an older base than the one it will merge into.
    behind_by: int = 0

    @property
    def is_fork(self) -> bool:
        return self.head_repo != self.base_repo

    @property
    def is_bump(self) -> bool:
        return self.head_ref.startswith(BUMP_BRANCH_PREFIX)


@dataclass(frozen=True)
class Dispatch:
    workflow: str
    inputs: dict = field(default_factory=dict)


@dataclass(frozen=True)
class Plan:
    """What to do. `reply` is always posted; the rest only when `act` is set."""

    act: bool
    reply: str
    dispatches: tuple = ()
    pending_status: tuple = ()  # (context, description), posted before dispatch
    #: Nothing to do (already passed / already running): a 👍, no comment.
    noop: bool = False
    #: Filled by run_dispatch for the comment: the commit and run links.
    sha: str = ""
    links: tuple = ()


def plan_dispatch(
    request: Request,
    pr: PullRequest,
    statuses: dict,
    active_runs: list,
    branch_workflows: dict,
) -> Plan:
    """Decide a connector-repo request. Pure: every fact is passed in.

    ``statuses`` maps context → the newest state on the head commit.
    ``active_runs`` lists the html_url of every not-yet-completed
    `workflow_dispatch` run on the head commit. ``branch_workflows`` maps a
    workflow file name → its text on the PR branch (None when absent).
    """
    refused = _refusal(request, pr)
    if refused:
        return refused
    sha7 = pr.head_sha[:7]

    if active_runs:
        listed = ", ".join(active_runs[:4])
        return Plan(
            False,
            f"A test run for `{sha7}` is already in progress, so this request "
            f"was not started again: {listed}",
            noop=True,
        )

    if request.command == E2E:
        context = E2E_CONTEXT
        tests = branch_workflows.get(TESTS_WORKFLOW)
        if tests is None:
            return Plan(
                False, f"This branch has no `.github/workflows/{TESTS_WORKFLOW}`."
            )
        if E2E_ONLY_MARKER not in tests:
            return Plan(
                False,
                f"This branch's `{TESTS_WORKFLOW}` predates `/e2e` support. Rebase "
                "onto (or merge) the default branch and comment `/e2e` again. "
                "(An older file would publish the e2e-only run under the required "
                "`tests / …` checks and override this PR's real results.)",
            )
        if statuses.get(context) == "success" and not request.force:
            return Plan(
                False,
                f"e2e already passed on `{sha7}`; nothing to do. "
                "Comment `/e2e force` to run it again anyway.",
                noop=True,
            )
        behind = (
            f" Note: this branch is {pr.behind_by} commit(s) behind `{pr.base_ref}`, "
            "and e2e tests the branch as it is, not its merge with the base; update "
            "the branch first if that matters for this change."
            if pr.behind_by
            else ""
        )
        return Plan(
            True,
            f"Started e2e on `{sha7}`. The verdict lands as the `e2e` status on "
            "that commit. A push makes it stale: comment `/e2e` again on the new head."
            + behind,
            dispatches=(
                Dispatch(
                    TESTS_WORKFLOW,
                    {
                        "run_e2e": "only",
                        "head_sha": pr.head_sha,
                        # Lets the run edit this PR's `/e2e` comment as it goes;
                        # only sent when the branch's file declares it.
                        **(
                            {"pr_number": str(pr.number)}
                            if "pr_number" in (dispatch_inputs(tests) or ())
                            else {}
                        ),
                    },
                ),
            ),
        )

    # /gate-check. The release gate must test what will merge, and a dispatched
    # run tests the branch tip, so a bump branch behind its base is refused.
    # It falls behind when the bump debounce skips a push that would change
    # nothing (release_bump_debounce.py, FND-3322).
    if pr.behind_by:
        return Plan(
            False,
            f"This bump branch is {pr.behind_by} commit(s) behind `{pr.base_ref}`, so "
            "the release gate would not test what merges. Update the branch (or "
            "let the next release bump push it), then comment `/gate-check` again.",
        )
    if statuses.get(GATE_CHECK_CONTEXT) == "success" and not request.force:
        return Plan(
            False,
            f"The release gate already passed on `{sha7}`; nothing to do. "
            "Comment `/gate-check force` to run it again anyway.",
            noop=True,
        )
    dispatches = []
    for workflow in GATE_CHECK_WORKFLOWS:
        text = branch_workflows.get(workflow)
        declared = dispatch_inputs(text) if text is not None else None
        if declared is None:
            continue
        if workflow == TESTS_WORKFLOW:
            inputs = {"run_e2e": "true"}
            if "head_sha" in declared:
                inputs["head_sha"] = pr.head_sha
            dispatches.append(Dispatch(workflow, inputs))
        else:
            dispatches.append(Dispatch(workflow))
    if not dispatches:
        return Plan(
            False,
            "None of this branch's gated workflows can be dispatched yet. Run "
            "`atlan-application-sdk-conformance bootstrap --resync` on the default "
            "branch, then rebase this PR.",
        )
    names = " ".join(d.workflow for d in dispatches)
    return Plan(
        True,
        f"Started the release gate on `{sha7}`: {', '.join(f'`{d.workflow}`' for d in dispatches)}. "
        "The verdict lands as the `gate-check` status on that commit, and Release "
        "Gate re-evaluates when it does.",
        dispatches=tuple(dispatches),
        # The aggregator (gate_check_verdict.py) reads the expected set back
        # from this description, so it is spelled as plain workflow file names.
        pending_status=((GATE_CHECK_CONTEXT, f"{GATE_CHECK_RUNS_PREFIX}{names}"),),
    )


def dispatch_inputs(text: str) -> frozenset | None:
    """The ``workflow_dispatch`` input names a workflow declares; None when it
    has no ``workflow_dispatch`` trigger at all.

    Read from the structure of the ``on:`` block, not by searching the text: a
    workflow that merely mentions the word in a comment is not dispatchable,
    and dispatching it is a 422 that would leave a pending ``gate-check`` that
    never settles. Equally, sending an undeclared input 422s the whole dispatch.
    Line-based rather than a YAML load because the command runs on a bare
    runner with no third-party packages; it understands the block form every
    scaffold uses plus the inline ``on: [a, b]`` / ``on: a`` forms.
    """
    lines = [
        line.rstrip()
        for line in text.splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]
    for index, line in enumerate(lines):
        match = re.match(r"""^["']?on["']?\s*:\s*(.*)$""", line)
        if not match:
            continue
        inline = match.group(1).split("#")[0].strip()
        if inline:
            names = {n.strip() for n in inline.strip("[]").split(",")}
            return frozenset() if "workflow_dispatch" in names else None
        return _dispatch_block(lines[index + 1 :])
    return None


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip())


def _dispatch_block(lines: list) -> frozenset | None:
    """Scan the body of a block-form ``on:`` for ``workflow_dispatch``."""
    body = []
    for line in lines:
        if _indent(line) == 0:
            break
        body.append(line)
    if not body:
        return None
    trigger_indent = _indent(body[0])
    for index, line in enumerate(body):
        if _indent(line) != trigger_indent:
            continue
        if not re.match(r"^\s*workflow_dispatch\s*:", line):
            continue
        children = []
        for child in body[index + 1 :]:
            if _indent(child) <= trigger_indent:
                break
            children.append(child)
        for position, child in enumerate(children):
            if not re.match(r"^\s*inputs\s*:\s*$", child):
                continue
            under = []
            for entry in children[position + 1 :]:
                if _indent(entry) <= _indent(child):
                    break
                under.append(entry)
            if not under:
                return frozenset()
            name_indent = _indent(under[0])
            return frozenset(
                match.group(1)
                for entry in under
                if _indent(entry) == name_indent
                and (match := re.match(r"^\s*([A-Za-z0-9_-]+)\s*:", entry))
            )
        return frozenset()
    return None


#: Prefix of the pending `gate-check` description that lists the dispatched
#: workflows. gate_check_verdict.py parses it; the tests pin the round trip.
GATE_CHECK_RUNS_PREFIX = "running: "


def parse_gate_check_runs(description: str) -> list:
    """The workflow files a pending `gate-check` status is waiting on."""
    if not description.startswith(GATE_CHECK_RUNS_PREFIX):
        return []
    return description[len(GATE_CHECK_RUNS_PREFIX) :].split()


@dataclass(frozen=True)
class RerunTarget:
    """A run on the head commit that started before the request marker."""

    workflow: str
    run_id: int
    job_id: int = 0  # 0 → re-run the whole run


@dataclass(frozen=True)
class RerunPlan:
    act: bool
    reply: str
    marker: tuple = ()  # (context, state, description)
    workflows: tuple = ()  # files whose newest run on the commit must see it
    noop: bool = False
    sha: str = ""
    links: tuple = ()


def plan_rerun(request: Request, pr: PullRequest, statuses: dict) -> RerunPlan:
    """Decide an application-sdk request. Pure: every fact is passed in."""
    refused = _refusal(request, pr)
    if refused:
        return RerunPlan(False, refused.reply)
    sha7 = pr.head_sha[:7]
    if request.command == E2E:
        if statuses.get(E2E_REQUEST_CONTEXT) == "success" and not request.force:
            return RerunPlan(
                False,
                f"e2e was already requested on `{sha7}`. Comment `/e2e force` "
                "to run it again.",
                noop=True,
            )
        return RerunPlan(
            True,
            f"Requested e2e on `{sha7}`. The connector e2e checks on that commit "
            "report the verdict.",
            marker=(
                E2E_REQUEST_CONTEXT,
                "success",
                f"e2e requested by @{request.actor}",
            ),
            workflows=tuple(SDK_E2E_RERUN_JOBS),
        )
    if statuses.get(GATE_CHECK_CONTEXT) == "success" and not request.force:
        return RerunPlan(
            False,
            f"`{sha7}` is already opted in to the release gate. Comment "
            "`/gate-check force` to re-run it.",
            noop=True,
        )
    return RerunPlan(
        True,
        f"Opted `{sha7}` in to the release gate; its gated checks are re-running. "
        "The `gate-check` status only records the opt-in: SDK Gate and Connector "
        "Tests Gate carry the verdict.",
        marker=(GATE_CHECK_CONTEXT, "success", f"opted in by @{request.actor}"),
        workflows=SDK_GATE_CHECK_WORKFLOWS,
    )


def _refusal(request: Request, pr: PullRequest) -> Plan | None:
    if pr.state != "open":
        return Plan(False, "This PR is not open.")
    if pr.is_fork:
        return Plan(
            False,
            "Test commands do not run on fork PRs: the branch is not in this "
            "repository, and its code must not run with this repository's secrets.",
        )
    if request.command == GATE_CHECK and not pr.is_bump:
        return Plan(
            False,
            "`/gate-check` opts a `bump-version*` PR into its release gate. "
            "For e2e on this PR, comment `/e2e`.",
        )
    return None


# ── GitHub I/O ─────────────────────────────────────────────────────────────

GhFn = Callable[[list[str]], subprocess.CompletedProcess[str]]


#: The process runner behind :func:`gh`. A module attribute so a test can
#: replace it here without touching the shared stdlib ``subprocess`` module.
_RUNNER: Callable[..., subprocess.CompletedProcess] = subprocess.run


def gh(args: list) -> subprocess.CompletedProcess:
    """Single seam so tests can stub the `gh` CLI. Bounded by GH_TIMEOUT_S."""
    try:
        return _RUNNER(
            ["gh", *args], capture_output=True, text=True, timeout=GH_TIMEOUT_S
        )
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(["gh", *args], 124, "", "timed out")


def gh_as(token: str) -> GhFn:
    """`gh` authenticated as ``token`` instead of the job's GH_TOKEN."""

    def run(args: list) -> subprocess.CompletedProcess:
        try:
            return _RUNNER(
                ["gh", *args],
                capture_output=True,
                text=True,
                timeout=GH_TIMEOUT_S,
                env={**os.environ, "GH_TOKEN": token},
            )
        except subprocess.TimeoutExpired:
            return subprocess.CompletedProcess(["gh", *args], 124, "", "timed out")

    return run


class GitHubError(RuntimeError):
    pass


class GitHub:
    def __init__(
        self, repo: str, run: GhFn = gh, dispatch_run: GhFn | None = None
    ) -> None:
        self.repo = repo
        self._run = run
        #: Only the dispatch and the `gate-check` statuses use the App identity.
        #: The dispatch (FND-3934): GitHub starts no `workflow_run` from a run
        #: GITHUB_TOKEN dispatched, so the verdict callback needs an App
        #: dispatch. The statuses (FND-5707): only the App's are trusted.
        self._dispatch_run = dispatch_run or run
        self.dispatches_as_app = dispatch_run is not None

    def _json(self, args: list[str], run: GhFn | None = None):
        result = (run or self._run)(["api", *args])
        if result.returncode != 0:
            raise GitHubError(f"gh api {' '.join(args)}: {result.stderr.strip()}")
        return json.loads(result.stdout or "null")

    def pull(self, number: int) -> PullRequest:
        body = self._json([f"repos/{self.repo}/pulls/{number}"])
        head = body["head"]
        return PullRequest(
            number=number,
            head_sha=head["sha"],
            head_ref=head["ref"],
            head_repo=(head.get("repo") or {}).get("full_name") or "",
            base_repo=body["base"]["repo"]["full_name"],
            state=body["state"],
            base_ref=body["base"].get("ref") or "",
        )

    def behind_by(self, base_ref: str, head_sha: str) -> int:
        """How many base-branch commits ``head_sha`` lacks.

        0 when there is no base ref; raises GitHubError when the comparison
        cannot be read or carries no count.
        """
        if not base_ref:
            return 0
        body = self._json([f"repos/{self.repo}/compare/{base_ref}...{head_sha}"])
        value = (body or {}).get("behind_by")
        if not isinstance(value, int) or isinstance(value, bool):
            # Unknown is not "up to date": the release gate must not run on a
            # comparison it could not establish. /e2e catches this and goes on.
            raise GitHubError("the compare response carried no integer behind_by")
        return value

    def can_push(self, login: str) -> bool:
        """Whether ``login`` holds Write, Maintain or Admin on this repository.

        ``user.permissions.push`` is true exactly for those roles, and for any
        custom role built on Write. Read and Triage are false. A response
        without the field reads as no access; a failed call raises, and the
        caller refuses — authorisation never fails open.
        """
        return self._permissions(login).get("push") is True

    def is_admin(self, login: str) -> bool:
        """Whether ``login`` holds Admin on this repository (same rules)."""
        return self._permissions(login).get("admin") is True

    def _permissions(self, login: str) -> dict:
        body = self._json([f"repos/{self.repo}/collaborators/{login}/permission"])
        return ((body or {}).get("user") or {}).get("permissions") or {}

    def statuses(self, sha: str) -> dict:
        """context → (state, description) of the NEWEST status per context."""
        body = self._json([f"repos/{self.repo}/commits/{sha}/status"])
        return {
            row["context"]: (row["state"], row.get("description") or "")
            for row in body.get("statuses") or []
        }

    def status_created_at(self, sha: str, context: str) -> datetime | None:
        rows = self._json([f"repos/{self.repo}/commits/{sha}/statuses?per_page=100"])
        for row in rows or []:  # newest first
            if row.get("context") == context:
                return _ts(row.get("created_at"))
        return None

    def status_rows(self, sha: str) -> list[dict[str, Any]]:
        """Every status row on ``sha`` (all pages), newest first, with creator."""
        return self._paged_list(
            f"repos/{self.repo}/commits/{sha}/statuses?per_page=100"
        )

    def runs(self, sha: str, event: str = "", workflow: str = "") -> list:
        path = (
            f"repos/{self.repo}/actions/workflows/{workflow}/runs"
            if workflow
            else f"repos/{self.repo}/actions/runs"
        )
        query = f"head_sha={sha}&per_page=100" + (f"&event={event}" if event else "")
        return self._paged(f"{path}?{query}", "workflow_runs")

    def workflow_text(self, workflow: str, ref: str) -> str | None:
        result = self._run(
            [
                "api",
                "-H",
                "Accept: application/vnd.github.raw",
                f"repos/{self.repo}/contents/.github/workflows/{workflow}?ref={ref}",
            ]
        )
        if result.returncode != 0:
            return None
        return result.stdout

    def run_jobs(self, run_id: int) -> list:
        return self._paged(
            f"repos/{self.repo}/actions/runs/{run_id}/jobs?per_page=100&filter=latest",
            "jobs",
        )

    def _paged_list(self, path: str) -> list:
        """Every page of an endpoint that returns a bare JSON array."""
        pages = self._json(["--paginate", "--slurp", path])
        rows: list = []
        for page in pages or []:
            rows.extend(page if isinstance(page, list) else [page])
        return rows

    def _paged(self, path: str, key: str) -> list:
        """Every page of a list endpoint. A decision such as "nothing is in
        flight" must not rest on whichever 100 rows came first."""
        pages = self._json(["--paginate", "--slurp", path])
        if isinstance(pages, dict):
            pages = [pages]
        rows: list = []
        for page in pages or []:
            rows.extend((page or {}).get(key) or [])
        return rows

    def post(self, path: str, fields: dict[str, str], run: GhFn | None = None) -> None:
        args = ["-X", "POST", path]
        for key, value in fields.items():
            args += ["-f", f"{key}={value}"]
        self._json(args, run)

    def dispatch(self, workflow: str, ref: str, inputs: dict) -> None:
        args = [
            "-X",
            "POST",
            f"repos/{self.repo}/actions/workflows/{workflow}/dispatches",
            "-f",
            f"ref={ref}",
        ]
        for key, value in inputs.items():
            args += ["-f", f"inputs[{key}]={value}"]
        result = self._dispatch_run(["api", *args])
        if result.returncode != 0:
            raise GitHubError(f"dispatch {workflow}: {result.stderr.strip()}")

    def status(
        self, sha: str, context: str, state: str, description: str, url: str
    ) -> None:
        self.post(
            f"repos/{self.repo}/statuses/{sha}",
            {
                "context": context,
                "state": state,
                "description": description[:140],
                "target_url": url,
            },
        )

    def app_status(
        self, sha: str, context: str, state: str, description: str, url: str
    ) -> None:
        """``status`` posted as the App ``dispatch_run`` holds (FND-5707): the
        `gate-check` request and verdict, which only the App's rows count for."""
        self.post(
            f"repos/{self.repo}/statuses/{sha}",
            {
                "context": context,
                "state": state,
                "description": description[:140],
                "target_url": url,
            },
            self._dispatch_run,
        )

    def comment(self, pr: int, body: str) -> None:
        self.post(f"repos/{self.repo}/issues/{pr}/comments", {"body": body})

    def check_runs(self, sha: str) -> list:
        """Every check run on ``sha``, newest suite's last."""
        return self._paged(
            f"repos/{self.repo}/commits/{sha}/check-runs?per_page=100&filter=latest",
            "check_runs",
        )

    def find_open_pr(self, branch: str) -> int:
        """Number of the open PR from ``branch`` in this repository (0: none)."""
        owner = self.repo.split("/")[0]
        rows = self._paged_list(
            f"repos/{self.repo}/pulls?state=open&per_page=100"
            f"&head={owner}:{quote(branch, safe='')}"
        )
        return int(rows[0]["number"]) if rows else 0

    def find_comment(self, pr: int, marker: str) -> int:
        """Id of the newest comment on ``pr`` carrying ``marker`` (0: none)."""
        rows = self._paged_list(f"repos/{self.repo}/issues/{pr}/comments?per_page=100")
        found = [r for r in rows if marker in (r.get("body") or "")]
        return int(max(found, key=lambda r: r["id"])["id"]) if found else 0

    def update_comment(self, comment_id: int, body: str) -> None:
        self._json(
            [
                "-X",
                "PATCH",
                f"repos/{self.repo}/issues/comments/{comment_id}",
                "-f",
                f"body={body}",
            ]
        )

    def react(self, comment_id: int, content: str) -> None:
        """Best effort: a reaction is a courtesy, never load-bearing."""
        if not comment_id:
            return
        try:
            self.post(
                f"repos/{self.repo}/issues/comments/{comment_id}/reactions",
                {"content": content},
            )
        except GitHubError as error:
            print(f"::warning::could not react: {error}", file=sys.stderr)

    def rerun(self, run_id: int) -> None:
        self._json(["-X", "POST", f"repos/{self.repo}/actions/runs/{run_id}/rerun"])

    def rerun_job(self, job_id: int) -> None:
        self._json(["-X", "POST", f"repos/{self.repo}/actions/jobs/{job_id}/rerun"])


def _ts(value) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def _notice(message: str) -> None:
    print(f"::notice::{message}", file=sys.stderr)


# ── Acting ─────────────────────────────────────────────────────────────────


def app_gate_check_state(rows: list[dict[str, Any]]) -> str:
    """The newest `gate-check` state the fleet App posted in ``rows`` (newest
    first), else ``""``: the only `gate-check` rows Release Gate and the
    verdict driver trust (FND-5707)."""
    from connector_reviewer.github import bot_login  # noqa: PLC0415

    for row in rows:
        creator: dict[str, Any] = row.get("creator") or {}
        login = creator.get("login")
        if row.get("context") == GATE_CHECK_CONTEXT and login == bot_login():
            return str(row.get("state") or "")
    return ""


def run_dispatch(github: GitHub, request: Request, run_url: str) -> Plan:
    pr = github.pull(request.pr)
    try:
        behind = github.behind_by(pr.base_ref, pr.head_sha)
    except GitHubError:
        # The release gate must test what merges, so it does not run unchecked.
        # For e2e "behind" is only a note, so it goes ahead without one.
        if request.command == GATE_CHECK:
            raise
        behind = 0
    pr = replace(pr, behind_by=behind)
    states = {k: v[0] for k, v in github.statuses(pr.head_sha).items()}
    if request.command == GATE_CHECK:
        # The combined status is whoever posted last; only the App's
        # `gate-check` is a verdict (FND-5707), so a forged pass must not
        # turn a real request into "already passed".
        states[GATE_CHECK_CONTEXT] = app_gate_check_state(
            github.status_rows(pr.head_sha)
        )
    active = [
        r.get("html_url", "")
        for r in github.runs(pr.head_sha, event="workflow_dispatch")
        if r.get("status") in ACTIVE_RUN_STATES
    ]
    wanted = (TESTS_WORKFLOW,) if request.command == E2E else GATE_CHECK_WORKFLOWS
    texts = {w: github.workflow_text(w, pr.head_sha) for w in wanted}
    plan = plan_dispatch(request, pr, states, active, texts)
    if plan.act and plan.pending_status and not github.dispatches_as_app:
        # Dispatched as GITHUB_TOKEN, the runs' completions would fire no
        # `workflow_run`, and nothing would ever settle the pending status.
        return replace(plan, act=False, reply=NO_APP_REFUSAL, sha=pr.head_sha)
    if plan.act:
        # The pending status goes up first so a gate reading it never sees a
        # window where the run exists but the commit says nothing.
        for context, description in plan.pending_status:
            github.app_status(pr.head_sha, context, "pending", description, run_url)
        try:
            for d in plan.dispatches:
                github.dispatch(d.workflow, pr.head_ref, d.inputs)
        except GitHubError:
            # A pending status nothing will ever settle would hold Release Gate
            # at "still running" forever; say it failed to start instead.
            for context, _ in plan.pending_status:
                github.app_status(
                    pr.head_sha,
                    context,
                    "error",
                    "the request could not be dispatched; comment it again",
                    run_url,
                )
            raise
    return replace(
        plan,
        sha=pr.head_sha,
        links=tuple(
            (d.workflow, actions_link(github.repo, d.workflow, pr.head_ref))
            for d in plan.dispatches
        ),
    )


def actions_link(repo: str, workflow: str, branch: str) -> str:
    """The Actions list of ``workflow``'s runs on ``branch``. A dispatch
    returns no run id, so this is the stable place a reader finds the run."""
    return (
        f"https://github.com/{repo}/actions/workflows/{workflow}"
        f"?query=branch%3A{quote(branch, safe='')}"
    )


def rerun_targets(
    github: GitHub,
    sha: str,
    workflows: tuple,
    marker_at: datetime,
    job_name: str = "",
) -> list:
    """The newest run per workflow on ``sha`` that started before the marker.

    A run that started after the marker reads it itself and needs nothing.
    """
    targets = []
    for workflow in workflows:
        runs = [
            r
            for r in github.runs(sha, workflow=workflow)
            if r.get("event") == "pull_request"
        ]
        if not runs:
            continue
        newest = max(runs, key=lambda r: r["id"])
        started = _ts(newest.get("run_started_at"))
        if started is not None and started >= marker_at:
            continue
        job_id = 0
        if job_name:
            job = next(
                (
                    j
                    for j in github.run_jobs(newest["id"])
                    if j.get("name", "").endswith(job_name)
                ),
                None,
            )
            if job is None:
                continue  # not created yet: it reads the marker when it runs
            if job.get("status") in ACTIVE_RUN_STATES - {"in_progress"}:
                continue  # queued: it reads the marker when it starts
            started_job = _ts(job.get("started_at"))
            if started_job is not None and started_job >= marker_at:
                continue  # already started after the marker, so it read it
            job_id = int(job["id"])
        targets.append(RerunTarget(workflow, int(newest["id"]), job_id))
    return targets


def wait_completed(
    github: GitHub,
    target: RerunTarget,
    sha: str,
    deadline: float,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> bool:
    """Wait until ``target``'s run has completed; GitHub re-runs only those."""
    while True:
        runs = [
            r
            for r in github.runs(sha, workflow=target.workflow)
            if r["id"] == target.run_id
        ]
        if runs and runs[0].get("status") == "completed":
            return True
        if clock() >= deadline:
            return False
        sleep(20)


def run_rerun(
    github: GitHub,
    request: Request,
    run_url: str,
    wait_seconds: int,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
    announce: Callable[[RerunPlan], None] | None = None,
) -> RerunPlan:
    pr = github.pull(request.pr)
    states = {k: v[0] for k, v in github.statuses(pr.head_sha).items()}
    plan = replace(
        plan_rerun(request, pr, states),
        sha=pr.head_sha,
    )
    if not plan.act:
        return plan
    plan = replace(
        plan,
        links=tuple(
            (w, actions_link(github.repo, w, pr.head_ref)) for w in plan.workflows
        ),
    )
    context, state, description = plan.marker
    github.status(pr.head_sha, context, state, description, run_url)
    if announce is not None:
        # Before the (possibly long) wait for runs to finish, so the PR shows
        # the request straight away.
        announce(plan)
    marker_at = github.status_created_at(pr.head_sha, context)
    if marker_at is None:
        raise GitHubError(f"the `{context}` marker did not read back on {pr.head_sha}")
    jobs = SDK_E2E_RERUN_JOBS if request.command == E2E else {}
    deadline = clock() + wait_seconds
    targets = [
        target
        for workflow in plan.workflows
        for target in rerun_targets(
            github, pr.head_sha, (workflow,), marker_at, jobs.get(workflow, "")
        )
    ]
    for target in targets:
        if not wait_completed(github, target, pr.head_sha, deadline, sleep, clock):
            raise GitHubError(
                f"{target.workflow} run {target.run_id} did not finish within "
                f"{wait_seconds}s, so it could not be re-run. Re-run it by hand; it "
                "reads the marker."
            )
        # The wait can be long, and a push in the meantime supersedes this
        # SHA. PR Checks, CodeQL and SDK Gate cancel superseded runs through a
        # PR-ref concurrency group, so re-running the old run would re-enter
        # that group and cancel the NEW head's run (and its required checks).
        head = github.pull(request.pr).head_sha
        if head != pr.head_sha:
            raise GitHubError(
                f"the PR head moved from {pr.head_sha[:7]} to {head[:7]} while "
                f"waiting, so {pr.head_sha[:7]}'s runs were not re-run. Comment "
                f"`{request.command}` again for the new head."
            )
        if target.job_id:
            github.rerun_job(target.job_id)
        else:
            github.rerun(target.run_id)
        _notice(f"re-ran {target.workflow} run {target.run_id}")
    return plan


def main(argv: list | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--repo", required=True)
    parser.add_argument("--event-name", required=True)
    parser.add_argument("--event-path", required=True)
    parser.add_argument("--mode", choices=("dispatch", "rerun"), required=True)
    parser.add_argument("--run-url", required=True)
    parser.add_argument("--wait-seconds", type=int, default=1800)
    parser.add_argument(
        "--gate-check-requires-admin",
        action="store_true",
        help="Only the Admin role may run /gate-check (application-sdk's "
        "release gate). Every other command needs Write, Maintain or Admin.",
    )
    parser.add_argument(
        "--authorize-only",
        action="store_true",
        help="Decide only whether this is an authorised `/gate-check` and emit "
        "gate_check_authorized; read-only, posts nothing. The caller mints the "
        "App dispatch token only when it is true (FND-3934).",
    )
    parser.add_argument(
        "--trusted-app",
        default="",
        help="The GitHub App name (slug) whose plain `/gate-check` on a "
        "bump-version* PR is honoured without a collaborator-role check "
        "(FND-4037). Empty disables it.",
    )
    args = parser.parse_args(sys.argv[1:] if argv is None else argv)

    with open(args.event_path, encoding="utf-8") as handle:
        event = json.load(handle)
    request = decide(args.event_name, event, args.trusted_app)
    admin_only = args.gate_check_requires_admin and request.command == GATE_CHECK
    if args.authorize_only:
        return _authorize_only(GitHub(args.repo), request, admin_only)
    _emit(run=str(request.run).lower(), comment_id=request.comment_id, pr=request.pr)
    if not request.command:
        _notice(request.reason)
        return 0

    dispatch_token = os.environ.get("DISPATCH_TOKEN", "")
    github = GitHub(
        args.repo, dispatch_run=gh_as(dispatch_token) if dispatch_token else None
    )
    if not request.run:
        # Unauthorised: the person needs to know why, so a short reply. It is
        # not this command's state, so the sticky comment is left alone.
        github.react(request.comment_id, "confused")
        github.comment(request.pr, f"`{request.command}` ignored: {request.reason}.")
        return 0
    try:
        allowed = _role_allows(github, request, admin_only)
    except GitHubError as error:
        github.react(request.comment_id, "confused")
        github.comment(
            request.pr,
            f"`{request.command}` ignored: could not verify @{request.actor}'s role on "
            f"this repository, so it was not run.\n\n[command run]({args.run_url})",
        )
        print(f"::error::{error}", file=sys.stderr)
        return 1
    if not allowed:
        if request.via_trusted_app:
            refusal = TRUSTED_APP_REFUSAL
        else:
            refusal = ADMIN_REFUSAL if admin_only else ROLE_REFUSAL
        github.react(request.comment_id, "confused")
        github.comment(request.pr, f"`{request.command}` ignored: {refusal}.")
        return 0

    import test_command_comment as sticky  # noqa: PLC0415 — it imports this module

    def show(plan: Plan | RerunPlan, stage: str) -> None:
        sticky.try_upsert(
            github,
            request.pr,
            sticky.CommentState(
                command=request.command.lstrip("/"),
                stage=stage,
                sha=plan.sha,
                actor=request.actor,
                links=(
                    *(sticky.Link(name, url) for name, url in plan.links),
                    sticky.Link("command run", args.run_url),
                ),
                note=plan.reply,
            ),
        )

    try:
        if args.mode == "dispatch":
            plan = run_dispatch(github, request, args.run_url)
            if plan.act:
                show(plan, sticky.REQUESTED)
        else:
            plan = run_rerun(
                github,
                request,
                args.run_url,
                args.wait_seconds,
                announce=lambda started: show(started, sticky.REQUESTED),
            )
    except GitHubError as error:
        github.react(request.comment_id, "confused")
        print(f"::error::{error}", file=sys.stderr)
        # The sticky may already say "requested" (rerun mode announces before
        # waiting); never leave it claiming a request that did not start.
        try:
            head = github.pull(request.pr).head_sha
        except GitHubError:
            head = ""
        if head:
            show(
                RerunPlan(False, f"Could not be started: {error}", sha=head),
                sticky.NOT_STARTED,
            )
        else:
            try:
                github.comment(
                    request.pr,
                    f"`{request.command}` could not be started: {error}"
                    f"\n\n[command run]({args.run_url})",
                )
            except GitHubError as reply_error:
                print(f"::warning::could not reply: {reply_error}", file=sys.stderr)
        return 1
    if plan.act:
        github.react(request.comment_id, "rocket")
    elif plan.noop:
        # Already passed or already running: the sticky comment already says
        # so, and another comment would only be noise.
        github.react(request.comment_id, "+1")
    else:
        github.react(request.comment_id, "confused")
        show(plan, sticky.NOT_STARTED)
    return 0


def _role_allows(github: GitHub, request: Request, admin_only: bool) -> bool:
    if request.via_trusted_app:
        # The App has no collaborator role; its id was matched in decide().
        # Its scope is a bump PR's release gate only, and never the
        # Admin-only gate (application-sdk's own release).
        if admin_only or request.command != GATE_CHECK:
            return False
        pr = github.pull(request.pr)
        return pr.is_bump and not pr.is_fork and pr.state == "open"
    return (
        github.is_admin(request.actor) if admin_only else github.can_push(request.actor)
    )


def _authorize_only(github: GitHub, request: Request, admin_only: bool) -> int:
    """The preflight for minting the App dispatch token: the same checks the
    command makes, with no side effect. Any doubt is "no" — the command step
    then reports the reason itself."""
    allowed = False
    if request.run and request.command == GATE_CHECK:
        try:
            allowed = _role_allows(github, request, admin_only)
        except GitHubError as error:
            print(f"::warning::{error}", file=sys.stderr)
    _emit(gate_check_authorized=str(allowed).lower())
    return 0


def _emit(**outputs) -> None:
    path = os.environ.get("GITHUB_OUTPUT")
    if not path:
        return
    with open(path, "a", encoding="utf-8") as handle:
        for key, value in outputs.items():
            handle.write(f"{key}={value}\n")


if __name__ == "__main__":
    raise SystemExit(main())
