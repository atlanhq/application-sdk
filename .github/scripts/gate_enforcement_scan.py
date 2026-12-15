#!/usr/bin/env python3
"""Probe whether the Tests Gate is actually *enforced* on each fleet repo, and
emit the result as dashboard data connector-pulse can ingest.

Why this exists (FND-349). Conformance detection reads repo **files**. Whether a
status check is required — and whether it can be bypassed — is not a file; it
lives in GitHub settings. So the one property the "enforce the test gate" work
asserts is the one property the fleet's own drift detector cannot see. Without a
settings probe it would be established once and then trusted forever: a repo can
lose enforcement in one settings page, or be recreated without it, and nothing
anywhere would report it. Silence would read exactly like compliance.

This closes that hole by answering three questions per repo, on the same cadence
as every other fleet finding:

1. Is the gate context a **required** status check on the default branch?
2. Does a **ruleset** require a pull request on that branch? Without one, no
   ruleset stands between a write-access push and the default branch — though
   see the `rulesetRequiresPullRequest` note below for what that does *not*
   establish.
3. Is the check **actually arriving** on pull requests, or configured-but-never-
   reporting? That third state blocks every PR with nothing red to point at, and
   the pressure it creates is to *remove* the requirement — so it has to be
   distinguishable from healthy enforcement rather than lumped in with it.

**Bypass actors are deliberately not reported** — see the STATUS_* block below.
GitHub omits the field entirely for a non-admin caller, so with a fleet-scoped
token "no bypass" and "cannot see bypass" are the same bytes, and the repo reads
as clean either way. An unanswerable question is left unanswered rather than
answered wrongly.

**Nor is "a direct push is permitted"** — schema 3.0 retracted it, for the same
reason one layer down. Rulesets are only one of two enforcement mechanisms;
classic branch protection is the other, it is admin-gated, and this token does
not have admin. Worse, GitHub does not distinguish the two answers: a repo with
no classic protection returns 404 ``"Branch not protected"``, and a repo whose
protection we may not read returns 404 ``"Not Found"``. The first sweep to
publish the claim reported 69/77 repos as permitting direct pushes — which was
exactly the set of repos whose classic protection was unreadable, i.e. a
restatement of the token's own blind spot dressed as a fleet finding. So this
scanner now reports only what rulesets prove
(``enforcement.rulesetRequiresPullRequest``).

The resolution is **not** to widen this token — the fleet App will never hold
``administration: read``. It is to move the state somewhere readable: every
connector app migrates off classic branch protection onto rulesets, which
``/repos/{repo}/rulesets`` returns in full at plain repo-read. That makes the
migration self-measuring, since ``rulesetRequiresPullRequest`` climbing across
the fleet *is* the completion signal, and it needs no new privilege.

Note the direction of the residual error, because it is the forgiving one: an
unreadable classic protection can only make this scanner *understate* how
protected a repo is (it reports "no ruleset requires a PR" on a repo that classic
protection may well be gating). It can never overstate it. The retracted field
was therefore a false alarm rather than a false green — which is still worth
retracting, but is the opposite of the ``bypass_actors`` failure above.

Enumerating the fleet here (rather than having each repo self-report) is the
whole point: a repo that has lost enforcement is *present in the output* with
``gated: false``, instead of quietly dropping out of a dashboard built from
whoever happened to publish. Absence of a repo means discovery failed, and that
is itself reported.

Reads, never writes. ``/repos/{repo}/rulesets`` is not administration-gated —
``detect_merge_queue.py`` has relied on exactly that in every consumer's CI — so
the ruleset path needs no new privilege. Every field this scanner reads comes
from ``rules``, which that same plain repo-read returns in full.

**Fail-loud, unlike detect_merge_queue.py.** That script fails open because a
misdetection there costs a redundant test run. Here a misdetection would report
an ungated repo as gated — the exact false-green this issue exists to prevent —
so every unreadable repo lands in the output as ``status: "unknown"`` with the
error attached, and the fleet rollup counts it separately from ``not-gated``.
Nothing is inferred from a failed read.

Output mirrors the Renovate fleet dashboard layout (``repos/<slug>.json`` +
``fleet.json`` + append-only ``history_*.jsonl``, camelCase on the wire) so the
existing Kryptonite deploy shape applies unchanged and connector-pulse sees one
serialization convention across all three fleet artifacts.

Extracted per docs/standards/ci.md (no branching logic in workflow ``run:``
blocks); unit-tested in tests/test_gate_enforcement_scan.py.

Environment:
    GH_TOKEN   bearer token for the `gh` CLI. Needs repo read across the fleet
               (the atlan-app-fleet App installation token is enough).

Usage:
    gate_enforcement_scan.py --owner atlanhq --out /tmp/gate-enforcement
    gate_enforcement_scan.py --repos-file repos.json --out /tmp/gate-enforcement
"""

from __future__ import annotations

import argparse
import enum
import json
import re
import subprocess
import sys
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

import discover_org_consumers as discover  # noqa: E402
from detect_merge_queue import targets_branch  # noqa: E402

RunFn = Callable[[list], str]

# The check the milestone requires. `tests` is the *caller job id* in each
# consumer's tests.yaml, `Tests Gate` the job name inside the reusable — GitHub
# composes the context from those two and does NOT include the workflow name.
# Getting this wrong reads as "no repo is gated", so it is asserted against a
# real ruleset payload in the tests rather than trusted from documentation.
DEFAULT_REQUIRED_CONTEXT = "tests / Tests Gate"

# Fleet membership is discover_org_consumers.py's definition, imported rather
# than restated so this dashboard cannot drift from the Renovate roster when the
# pattern changes. Deliberately only the name filter, not that script's "extends
# the Renovate preset" filter: a repo being off Renovate has no bearing on
# whether its gate is enforced, and filtering on it would shrink the denominator
# to flatter the headline number.
DEFAULT_NAME_PATTERN = discover.DEFAULT_NAME_PATTERN

_REQUIRED_STATUS_CHECKS_RULE = "required_status_checks"
_PULL_REQUEST_RULE = "pull_request"

SCHEMA_VERSION = "3.0"

# Per-repo verdict. Three values, not a boolean, because "we could not read it"
# must never collapse into "it is not gated" (that would make an outage look
# like a regression) nor into "it is gated" (a false green).
#
# Deliberately NOT reporting bypassability. GitHub *omits* the `bypass_actors`
# key entirely — not an empty list, not a 403 — for any caller without admin on
# the repo, while still returning `rules`. The fleet App token holds contents +
# pull-requests read by design, so absent and none are indistinguishable to it,
# and a repo with standing admin bypass reads as clean. That is the precise
# false green this scanner exists to prevent, so the claim is not made at all
# rather than made unreliably. The same test retired `directPushPermitted` in
# schema 3.0: see the module docstring. What is left is
# `enforcement.rulesetRequiresPullRequest`, which claims only what `rules`
# actually shows and names the mechanism it is scoped to.
STATUS_GATED = "gated"
STATUS_NOT_GATED = "not-gated"
STATUS_UNKNOWN = "unknown"

# Arrival verdicts for the configured-but-never-reporting state.
ARRIVAL_REPORTING = "reporting"
ARRIVAL_INTERMITTENT = "intermittent"
ARRIVAL_NEVER = "never-arriving"
ARRIVAL_NO_DATA = "no-data"
ARRIVAL_UNKNOWN = "unknown"

# Why a fetched pull request never reached the arrival sample (FND-6473). Keys of
# `arrival.excludedSamples`, so stable strings like the finding ids below:
# connector-pulse quotes them when an empty sample would otherwise read as "no
# recent PRs". The counts are explanation only; `classify_arrival` never sees
# them and no verdict depends on them.
EXCLUDED_DRAFT = "draft"  # draft PR (FND-1973)
EXCLUDED_NO_CHECKS = "noChecks"  # head commit reported no checks at all
EXCLUDED_NO_CI = "noCi"  # open PR, head ran no PR-triggered workflow (FND-6472)
EXCLUDED_STALE = "stale"  # head commit predates the current tests.yaml (FND-1973)
EXCLUDED_REASONS = (EXCLUDED_DRAFT, EXCLUDED_NO_CHECKS, EXCLUDED_NO_CI, EXCLUDED_STALE)

# Finding ids. Stable strings — connector-pulse groups on them.
FINDING_NOT_REQUIRED = "gate-not-required"
# `gate-direct-push-permitted` was removed in schema 3.0 along with the field it
# reported on. Not reused for anything else — connector-pulse groups findings by
# these strings, and recycling a retired id would silently merge two different
# claims in any stored snapshot's `byFinding` rollup.
FINDING_NOT_ARRIVING = "gate-not-arriving"
FINDING_UNPRODUCIBLE = "gate-context-unproducible"
FINDING_UNREADABLE = "gate-state-unreadable"
# The arrival-facet sibling of `gate-state-unreadable`, and the reason the
# FND-1947 paging fix does not simply move the silence somewhere else. Before
# paging, a commit with >100 contexts left the denominator and nothing was
# reported; if every sample did that the repo landed on arrival `unknown` with
# an EMPTY findings list, so a probe that had stopped working looked exactly
# like a probe with nothing to say. Paging removes the routine cause of that,
# which also removes the only place a human would have noticed it — truncation
# counts going to ~0 means the dashboard card stops mentioning truncation at
# all. So the residual case is reported explicitly instead: this fires only when
# the scanner could not read ANY sample, i.e. a real paging regression, an
# unresolvable head, or a commit past the page cap. It should be absent
# fleet-wide, and its appearance is a fact about the scanner, not about the repo
# — which is why it is the only finding here emitted at `warning` rather than
# `error`. See the severity note at the emit site.
FINDING_ARRIVAL_UNREADABLE = "gate-arrival-unreadable"

# The SDK's standard location for the workflow that produces the gate context.
#
# Its absence is a *hint*, never a verdict. GitHub composes the context from the
# caller job id and the reusable's job name, so any workflow file with a `tests`
# job calling tests-reusable.yaml emits `tests / Tests Gate` — and repos in this
# fleet do exactly that from differently-named files. Observed arrival on real
# pull requests is the authoritative signal; this path only corroborates it.
TESTS_WORKFLOW_PATH = ".github/workflows/tests.yaml"


# ---------------------------------------------------------------------------
# API seam
# ---------------------------------------------------------------------------


class GhError(RuntimeError):
    """A `gh` invocation failed. Carries the HTTP status when one is parseable.

    Raised rather than swallowed: this scanner's whole value is that an
    unreadable repo is reported as unreadable instead of guessed at.
    """

    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


_STATUS_RE = re.compile(r"HTTP (\d{3})")

# Per `gh` call. Same ceiling as fleet_dashboards_collect.py: far above any
# healthy call, including a paged listing, and well inside the 45-minute job.
GH_CALL_TIMEOUT_SECONDS = 300


def _run_gh(args: list) -> str:
    """Run `gh` and return stdout; raise GhError with gh's stderr on failure.

    The single seam the tests stub, mirroring detect_merge_queue.py and
    discover_org_consumers.py — but raising where those return "", because here
    "no data" and "an error" must not produce the same record.

    Bounded like fleet_dashboards_collect.py: a stalled call raises GhError, so
    each read takes its own guarded fallback instead of hanging the sweep until
    the job timeout kills it with nothing published.
    """
    try:
        result = subprocess.run(
            ["gh", *args],
            capture_output=True,
            text=True,
            timeout=GH_CALL_TIMEOUT_SECONDS,
        )
    except subprocess.TimeoutExpired as exc:
        raise GhError(
            f"gh {' '.join(args[:2])} timed out after {GH_CALL_TIMEOUT_SECONDS}s"
        ) from exc
    if result.returncode != 0:
        stderr = (result.stderr or "").strip()
        match = _STATUS_RE.search(stderr)
        raise GhError(
            f"gh {' '.join(args[:2])} failed: {stderr or 'no stderr'}",
            status=int(match.group(1)) if match else None,
        )
    return result.stdout


def _load_json(raw: str):
    """Parse `gh` JSON output. Returns None for empty/invalid payloads.

    A ``--paginate --slurp`` listing is an array *of page arrays*, so those are
    flattened one level; anything else passes through for the caller to
    shape-check.
    """
    if not raw.strip():
        return None
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        return None
    if (
        isinstance(payload, list)
        and payload
        and all(isinstance(p, list) for p in payload)
    ):
        return [entry for page in payload for entry in page]
    return payload


# ---------------------------------------------------------------------------
# Pure evaluation
# ---------------------------------------------------------------------------


def required_contexts(ruleset: dict) -> list:
    """Every status-check context a ruleset requires, in payload order."""
    contexts: list = []
    for rule in ruleset.get("rules") or []:
        if (
            not isinstance(rule, dict)
            or rule.get("type") != _REQUIRED_STATUS_CHECKS_RULE
        ):
            continue
        params = rule.get("parameters") or {}
        for check in params.get("required_status_checks") or []:
            if isinstance(check, dict) and isinstance(check.get("context"), str):
                contexts.append(check["context"])
    return contexts


def has_rule(ruleset: dict, rule_type: str) -> bool:
    return any(
        isinstance(rule, dict) and rule.get("type") == rule_type
        for rule in ruleset.get("rules") or []
    )


def strict_policy(ruleset: dict) -> bool:
    """Whether required checks must be re-run against an up-to-date base.

    Reported but not scored: with a merge queue it is redundant, without one it
    is the difference between "the gate passed on this code" and "the gate
    passed on this code six merges ago".
    """
    for rule in ruleset.get("rules") or []:
        if (
            not isinstance(rule, dict)
            or rule.get("type") != _REQUIRED_STATUS_CHECKS_RULE
        ):
            continue
        if (rule.get("parameters") or {}).get("strict_required_status_checks_policy"):
            return True
    return False


def classify_arrival(samples: list) -> tuple:
    """Reduce per-PR context sightings to an arrival verdict.

    ``samples`` is a list of ``{"found": bool, "truncated": bool}``. Presence is
    the whole question — a PR shows several cancelled gate runs plus one live
    one on the same SHA (the concurrency-group behaviour on bot PRs), so
    *conclusions* are noise here and only *appearance* is signal. That also
    sidesteps the check-runs ordering trap entirely.

    A truncated sample proves nothing either way, so it is excluded from the
    denominator rather than counted as a miss. Since FND-1947 a commit carrying
    more than 100 contexts is *paged* rather than declared truncated, so this
    now fires only when paging could not resolve the commit at all — the rare
    safety valve it was written to be, rather than the routine outcome it had
    quietly become as fleet repos grew past 100 checks.
    """
    conclusive = [s for s in samples if s.get("found") or not s.get("truncated")]
    truncated = len(samples) - len(conclusive)
    if not conclusive:
        return (
            ARRIVAL_UNKNOWN if truncated else ARRIVAL_NO_DATA,
            0,
            0,
            truncated,
        )
    found = sum(1 for s in conclusive if s.get("found"))
    if found == len(conclusive):
        verdict = ARRIVAL_REPORTING
    elif found == 0:
        verdict = ARRIVAL_NEVER
    else:
        verdict = ARRIVAL_INTERMITTENT
    return verdict, len(conclusive), found, truncated


def _excluded_counts(excluded: dict[str, int] | None) -> dict[str, int]:
    """Every reason, zero when absent, so readers need no per-key default."""
    return {reason: (excluded or {}).get(reason, 0) for reason in EXCLUDED_REASONS}


def _count(excluded: dict[str, int] | None, reason: str) -> None:
    if excluded is not None:
        excluded[reason] = excluded.get(reason, 0) + 1


def _finding(finding_id: str, severity: str, message: str) -> dict:
    return {"id": finding_id, "severity": severity, "message": message}


def evaluate_repo(
    repo: str,
    default_branch: str,
    rulesets: list,
    arrival_samples: list | None,
    has_tests_workflow_file: bool | None,
    required_context: str,
    errors: list,
    arrival_excluded: dict[str, int] | None = None,
) -> dict:
    """Build one repo's record from already-fetched payloads. No I/O.

    ``rulesets`` are *expanded* ruleset objects (the list endpoint omits rules,
    so each must be fetched individually before it reaches here).

    ``arrival_excluded`` counts the fetched pull requests set aside before the
    sample, by reason (see ``EXCLUDED_REASONS``). It is published as
    ``arrival.excludedSamples`` so an empty sample can say *why* it is empty;
    it never feeds ``classify_arrival``.
    """
    collected_at = _now()

    if errors:
        # An unreadable repo gets a record, not a guess. Everything downstream
        # keys on `status`, and `unknown` is counted apart from `not-gated` in
        # the rollup so an auth outage can never be misread as mass regression.
        return {
            "schemaVersion": SCHEMA_VERSION,
            "repo": repo,
            "collectedAt": collected_at,
            "defaultBranch": default_branch,
            "requiredContext": required_context,
            "gated": None,
            "status": STATUS_UNKNOWN,
            "enforcement": None,
            "arrival": {
                "status": ARRIVAL_UNKNOWN,
                "prsSampled": 0,
                "prsWithContext": 0,
                "truncatedSamples": 0,
                # Zero, not the partial counts: an unreadable repo was never
                # sampled, so there is nothing to explain.
                "excludedSamples": _excluded_counts(None),
            },
            "hasTestsWorkflowFile": has_tests_workflow_file,
            "findings": [
                _finding(
                    FINDING_UNREADABLE,
                    "error",
                    "Gate enforcement state could not be read: " + "; ".join(errors),
                )
            ],
            "errors": list(errors),
        }

    governing = [
        rs for rs in rulesets if targets_branch(rs, default_branch, default_branch)
    ]

    all_contexts: list = []
    matched_rulesets: list = []
    requires_pr = False
    strict = False
    for ruleset in governing:
        contexts = required_contexts(ruleset)
        if required_context in contexts:
            matched_rulesets.append(
                {
                    "id": ruleset.get("id"),
                    "name": ruleset.get("name"),
                    "sourceType": ruleset.get("source_type"),
                }
            )
            strict = strict or strict_policy(ruleset)
        all_contexts.extend(contexts)
        requires_pr = requires_pr or has_rule(ruleset, _PULL_REQUEST_RULE)

    gated = bool(matched_rulesets)

    arrival_status, sampled, with_context, truncated = classify_arrival(
        arrival_samples or []
    )

    findings: list = []
    if not gated:
        findings.append(
            _finding(
                FINDING_NOT_REQUIRED,
                "error",
                f"{required_context!r} is not a required status check on "
                f"{default_branch}"
                + (
                    f" (required there: {', '.join(sorted(set(all_contexts)))})"
                    if all_contexts
                    else " (no ruleset requires any status check on this branch)"
                ),
            )
        )
    else:
        if arrival_status in (ARRIVAL_NEVER, ARRIVAL_INTERMITTENT):
            findings.append(
                _finding(
                    FINDING_NOT_ARRIVING,
                    "error",
                    f"required but observed on only {with_context}/{sampled} recent "
                    "pull requests — a required context that never reports blocks "
                    "every PR and creates pressure to drop the requirement",
                )
            )
        if arrival_status == ARRIVAL_UNKNOWN:
            findings.append(
                _finding(
                    FINDING_ARRIVAL_UNREADABLE,
                    # `warning`, not `error` — the one finding here that is not
                    # a claim about the repo. connector-pulse renders an error
                    # pill red and everything else amber, and ranks headline
                    # severity across error > warning > info, so `error` would
                    # make an unreadable probe pixel-identical to a gate that is
                    # genuinely not arriving and would promote the repo's
                    # headline to match. The distinction this finding exists to
                    # draw is exactly the one the severity field carries.
                    "warning",
                    f"gate arrival could not be determined: all {truncated} "
                    "sampled pull requests had unreadable status contexts — the "
                    "arrival probe, not the repo, is what needs looking at",
                )
            )
        if arrival_status == ARRIVAL_NEVER and has_tests_workflow_file is False:
            # The file corroborates the empirical miss; it does not stand in for
            # it. A repo can produce this context from a differently-named
            # workflow, so absence alone would be a false positive.
            findings.append(
                _finding(
                    FINDING_UNPRODUCIBLE,
                    "error",
                    f"never observed on a pull request and no {TESTS_WORKFLOW_PATH} "
                    "exists to produce it — every pull request will block with "
                    "nothing red to fix",
                )
            )
    return {
        "schemaVersion": SCHEMA_VERSION,
        "repo": repo,
        "collectedAt": collected_at,
        "defaultBranch": default_branch,
        "requiredContext": required_context,
        "gated": gated,
        "status": STATUS_GATED if gated else STATUS_NOT_GATED,
        "enforcement": {
            "required": gated,
            "source": "ruleset" if gated else "none",
            "rulesets": matched_rulesets,
            "requiredContexts": sorted(set(all_contexts)),
            # Scoped to rulesets in the name, because rulesets are the only
            # mechanism this token can read. False means "no ruleset requires a
            # PR here" — NOT "a direct push is permitted": classic branch
            # protection could be requiring one invisibly. See the module
            # docstring for why the stronger claim was retracted in 3.0.
            "rulesetRequiresPullRequest": requires_pr,
            "strictRequiredStatusChecksPolicy": strict,
        },
        "arrival": {
            "status": arrival_status,
            "prsSampled": sampled,
            "prsWithContext": with_context,
            "truncatedSamples": truncated,
            # Additive within schema 3.0: connector-pulse reads only the keys it
            # knows and never checks `schemaVersion`, so older readers ignore it
            # and older records simply lack it.
            "excludedSamples": _excluded_counts(arrival_excluded),
        },
        "hasTestsWorkflowFile": has_tests_workflow_file,
        "findings": findings,
        "errors": [],
    }


def build_fleet(records: list, required_context: str) -> dict:
    """Roll per-repo records up into the fleet aggregate.

    The headline binary — how many repos are gated — is answerable from this one
    object, which is the point: producing it must not require a manual sweep or
    a fan-out read of every per-repo file.
    """
    by_status: dict = {}
    by_finding: dict = {}
    by_arrival: dict = {}
    for record in records:
        by_status[record["status"]] = by_status.get(record["status"], 0) + 1
        arrival = (record.get("arrival") or {}).get("status", ARRIVAL_UNKNOWN)
        by_arrival[arrival] = by_arrival.get(arrival, 0) + 1
        for finding in record.get("findings") or []:
            by_finding[finding["id"]] = by_finding.get(finding["id"], 0) + 1

    gated = by_status.get(STATUS_GATED, 0)
    unknown = by_status.get(STATUS_UNKNOWN, 0)
    # Denominator excludes unreadable repos: a percentage that silently absorbs
    # an auth outage is exactly the reassuring-but-meaningless number this issue
    # is about. `unknown` is carried alongside so the gap is visible.
    known = len(records) - unknown

    return {
        "schemaVersion": SCHEMA_VERSION,
        "collectedAt": _now(),
        "requiredContext": required_context,
        "fleetSize": len(records),
        "gated": gated,
        "notGated": by_status.get(STATUS_NOT_GATED, 0),
        "unknown": unknown,
        "gatedPct": round(100.0 * gated / known, 1) if known else 0.0,
        "withTestsWorkflowFile": sum(
            1 for r in records if r.get("hasTestsWorkflowFile")
        ),
        # Counted the way it reads: how many repos a ruleset requires a PR on.
        # The old `directPushPermitted` counted the inverse and called it a
        # bypass count, which turned "no ruleset PR rule" into a claim about
        # classic branch protection that this token cannot see.
        "rulesetRequiresPullRequest": sum(
            1
            for r in records
            if (r.get("enforcement") or {}).get("rulesetRequiresPullRequest")
        ),
        "byStatus": by_status,
        "byArrival": by_arrival,
        "byFinding": by_finding,
        # Inlined so the binary count and its per-repo breakdown are one fetch.
        "repos": [
            {"repo": r["repo"], "status": r["status"], "gated": r["gated"]}
            for r in records
        ],
    }


# ---------------------------------------------------------------------------
# Collection
# ---------------------------------------------------------------------------


def _now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def list_fleet_repos(owner: str, name_pattern: str, run: RunFn = _run_gh) -> list[str]:
    """Non-archived ``owner`` repos whose bare name matches ``name_pattern``,
    sorted.

    Delegates to ``discover_org_consumers.list_candidate_repos``, which owns the
    listing call, its ``--limit`` cap and the truncation warning. Only the seam
    differs: this scanner's ``run`` returns stdout and raises ``GhError``, so it
    is adapted to the ``(code, stdout, stderr)`` shape, and a ``DiscoveryError``
    (an unreadable listing) surfaces as the ``GhError`` the rest of the scanner
    raises.
    """

    def run_tuple(args: list[str]) -> tuple[int, str, str]:
        return 0, run(args), ""

    try:
        repos = discover.list_candidate_repos(owner, name_pattern, run=run_tuple)
    except discover.DiscoveryError as exc:
        raise GhError(str(exc)) from exc
    return sorted(repos)


def fetch_default_branch(repo: str, run: RunFn = _run_gh) -> str:
    payload = _load_json(run(["api", f"repos/{repo}", "--jq", "{b: .default_branch}"]))
    branch = (payload or {}).get("b") if isinstance(payload, dict) else None
    if not branch:
        raise GhError(f"could not read default branch for {repo}")
    return branch


def fetch_rulesets(repo: str, run: RunFn = _run_gh) -> list:
    """Every active ruleset applying to ``repo``, expanded to include its rules.

    ``includes_parents`` is GitHub's default and is passed explicitly: if
    enforcement ever lands as one org-level ruleset instead of 166 repo-level
    ones, it arrives through this same call with ``source_type: Organization``
    and nothing below needs to change.
    """
    listing = _load_json(
        run(
            [
                "api",
                f"repos/{repo}/rulesets?includes_parents=true",
                "--paginate",
                "--slurp",
            ]
        )
    )
    if not isinstance(listing, list):
        raise GhError(f"unexpected rulesets payload for {repo}")
    expanded: list = []
    for entry in listing:
        if not isinstance(entry, dict) or entry.get("id") is None:
            raise GhError(f"malformed ruleset list entry for {repo}: {entry!r}")
        detail = _load_json(run(["api", f"repos/{repo}/rulesets/{entry['id']}"]))
        if not isinstance(detail, dict):
            # A failed or malformed detail read must not read as "this ruleset
            # does not exist": evaluating the repo on a partially-expanded list
            # is the false green this scanner exists to prevent. Propagate so
            # scan_repo records the repo `unknown`.
            raise GhError(
                f"could not expand ruleset {entry['id']} for {repo}: "
                "detail fetch failed or returned a non-object"
            )
        expanded.append(detail)
    return expanded


# Classic branch protection is deliberately not consulted. It is admin-gated,
# so this token gets a 403 on every repo and could never distinguish "no
# protection" from "cannot see it" — and a sweep of the fleet found no consumer
# using it at all (every repo 404s), which detect_merge_queue.py documents from
# the same finding. Rulesets are the only live mechanism.


def fetch_has_tests_workflow_file(repo: str, run: RunFn = _run_gh) -> bool:
    try:
        run(["api", f"repos/{repo}/contents/{TESTS_WORKFLOW_PATH}", "--jq", ".sha"])
    except GhError as exc:
        if exc.status == 404:
            return False
        raise
    return True


def fetch_tests_workflow_change(
    repo: str, run: RunFn = _run_gh
) -> tuple[str | None, str | None]:
    """``(date, sha)`` of the last change to ``.github/workflows/tests.yaml``.

    Both are ``None`` when the path has never existed. ``sha`` is also ``None``
    when the listing did not carry one; it only feeds the introducing-PR
    exemption (`fetch_pulls_for_commit`), so a missing sha leaves the plain
    cutoff in force.

    The cutoff for `select_arrival_samples`: pull requests whose head commit is
    older than this ran against different CI wiring and say nothing about the
    wiring in place now (FND-1973).

    ``None`` — no exclusion — for a repo where the path has never existed, which
    is a real state in this fleet: the gate context is composed from a caller
    job id and the reusable's job name, so a differently-named workflow produces
    it just as well. A read that *fails* raises instead, and `scan_repo`
    degrades that to ``None`` with a warning, because an unreadable cutoff must
    not quietly become a stricter or looser filter than the one intended.
    """
    payload = _load_json(
        run(
            [
                "api",
                f"repos/{repo}/commits?path={TESTS_WORKFLOW_PATH}&per_page=1",
                "--jq",
                "{d: .[0].commit.committer.date, s: .[0].sha}",
            ]
        )
    )
    if not isinstance(payload, dict):
        raise GhError(f"unexpected tests workflow history payload for {repo}")
    last = payload.get("d")
    if last is None:
        return None, None
    if not isinstance(last, str):
        raise GhError(
            f"malformed tests workflow history for {repo}: expected a string "
            f"date, got {type(last).__name__}"
        )
    sha = payload.get("s")
    if sha is not None and not isinstance(sha, str):
        raise GhError(
            f"malformed tests workflow history for {repo}: expected a string "
            f"sha, got {type(sha).__name__}"
        )
    return last, sha


def fetch_pulls_for_commit(repo: str, sha: str, run: RunFn = _run_gh) -> frozenset:
    """Numbers of the pull requests that merged ``sha`` into the repo.

    Used for the commit that last changed tests.yaml. That pull request ran the
    new workflow on its own head, so it *is* evidence about the current wiring,
    yet its head commit predates its own merge and the plain cutoff discards it.
    A fleet resync changes tests.yaml in every repo at once, so without this
    exemption every repo with no later pull request reads `no-data` — and is
    reported not baselined — until something else is opened (FND-3480).
    """
    # Paginated like the rulesets listing: the default page holds 30, and an
    # introducing PR on a later page would silently lose its exemption.
    payload = _load_json(
        run(["api", f"repos/{repo}/commits/{sha}/pulls", "--paginate", "--slurp"])
    )
    if payload is None:
        return frozenset()
    if not isinstance(payload, list) or not all(isinstance(p, dict) for p in payload):
        raise GhError(f"unexpected pulls-for-commit payload for {repo}@{sha}")
    numbers = [p.get("number") for p in payload]
    if not all(isinstance(n, int) and not isinstance(n, bool) for n in numbers):
        raise GhError(f"unexpected pulls-for-commit payload for {repo}@{sha}")
    return frozenset(numbers)


# `states: [OPEN, MERGED]` is load-bearing (FND-1947). Without it a CLOSED-
# without-merge pull request is sampled like any other, and an abandoned branch
# almost always carries an incomplete check set — CI cancelled, or never started
# for the final SHA — so it reads as a conclusive *miss*. Worse, the sort key is
# `UPDATED_AT` and closing a pull request updates it: abandoning a stale branch
# actively promotes it into the window and evicts a real sample. That made the
# verdict a function of PR hygiene rather than of gate arrival, and made it flap
# as the window moved. An abandoned branch is not evidence either way — the same
# argument the truncation handling below already makes.
#
# `isDraft` and `committedDate` are the FND-1973 half of that same argument, for
# pull requests the `states:` filter cannot reach. `atlan-postgres-app` reported
# `intermittent` on a draft (#501) that had been open and conflicted for six
# weeks: its head commit predated the repo's adoption of the unified tests.yaml,
# so it carried the legacy check set and could never have shown the gate. A
# comment bumped its `updatedAt`, which promoted it into the window and evicted
# a real sample — `UPDATED_AT` moves on a comment, a label or a base-branch
# change, none of which say anything about CI wiring.
#
# So the two facts the window sorts on are selected and applied client-side
# (`pullRequests` has no draft or date argument):
#
#   * `committedDate` — a commit that predates the current tests.yaml cannot be
#     evidence about it, whether or not the pull request is a draft. Staleness,
#     not draft-ness, is what actually broke this.
#   * `isDraft` — policy call from the review of that incident: a draft pull
#     request influences no Fleet-Drift dimension. A merged PR is never draft,
#     so this only ever drops open ones.
#
# `mergeCommit` is FND-2783. On a merge-queue repo the run that actually gated a
# pull request can exist only on the `merge_group` commit, which becomes the
# merge commit on the default branch — not on the head. `atlan-bw-app` #138 and
# `atlan-cognos-app` #151 were both stale Renovate branches the fleet bot
# force-pushed and queued a second later: no `pull_request` run of tests.yaml
# ever started for the new head, the `merge_group` run passed, and the PR merged.
# Reading the head alone scored that as a conclusive miss and made both repos
# `intermittent`. It is null on an open pull request, so an open one still reads
# the head only.
#
# The merge commit is *positive-only* evidence, and only from a `merge_group`
# run — hence `checkSuite.workflowRun.event`. The same commit also carries the
# `push`-to-default-branch run of tests.yaml, under the identical context name,
# and that run starts after the merge: it proves nothing about whether the pull
# request was gated. Accepting the bare name would make every merged PR on a
# repo whose tests.yaml runs on push read `found`, whatever gated it.
#
# `state` is FND-6472: an OPEN pull request whose head commit carries no Actions
# check run triggered by `pull_request` or `pull_request_target` is skipped. CI
# never started for that head, so it says nothing about whether the repo's CI is
# wired — the same "not evidence either way" argument as drafts and abandoned
# branches. Two fleet cases, same shape, different cause:
#
#   * `atlan-data-quality-studio-app` #144 was open and conflicted with its base.
#     GitHub starts no `pull_request` workflows while a PR conflicts, so its head
#     carried only two non-Actions contexts (a runner app and an SCA scanner).
#   * `atlan-microstrategy-app` #601 was opened by one of the repo's own
#     workflows with the built-in Actions token. GitHub starts no workflows for
#     a PR created that way, and its head carried the same two contexts.
#
# Conflict state and token type are only symptoms, so neither is the rule:
# `atlan-microstrategy-app` #603 was conflicted too, but its head carried 28
# `pull_request`-triggered check runs — CI did run, so it stays real evidence.
# The signal is the triggering event, read from the `workflowRun { event }`
# the contexts already select.
#
# OPEN only. A merged pull request with no PR-triggered run still means "merged
# without the gate" (its merge commit's `merge_group` run may yet make it a
# hit), and keeping it is what still flags a repo where nothing runs on PRs at
# all. The skip also needs the head's contexts read in full: a head cut off at
# 100 contexts may hold its PR-triggered run on a later page, so a partial read
# is never skipped.
_ARRIVAL_QUERY = """
query($owner: String!, $name: String!, $base: String!, $first: Int!) {
  repository(owner: $owner, name: $name) {
    pullRequests(first: $first, orderBy: {field: UPDATED_AT, direction: DESC},
                 baseRefName: $base, states: [OPEN, MERGED]) {
      nodes {
        number
        state
        isDraft
        commits(last: 1) {
          nodes {
            commit {
              oid
              committedDate
              statusCheckRollup {
                contexts(first: 100) {
                  totalCount
                  pageInfo { hasNextPage endCursor }
                  nodes {
                    __typename
                    ... on CheckRun { name checkSuite { workflowRun { event } } }
                    ... on StatusContext { context }
                  }
                }
              }
            }
          }
        }
        mergeCommit {
          oid
          statusCheckRollup {
            contexts(first: 100) {
              totalCount
              pageInfo { hasNextPage endCursor }
              nodes {
                __typename
                ... on CheckRun { name checkSuite { workflowRun { event } } }
                ... on StatusContext { context }
              }
            }
          }
        }
      }
    }
  }
}
"""

# Page two onwards of one commit's status contexts, addressed by oid. The bulk
# query above cannot ask for more than 100 per commit, and fleet repos have
# grown past that: at the time of writing both `atlan-application-sdk` bump PRs
# on `atlan-metabase-app` — the highest-signal PRs in the repo — carried 136
# contexts and were discarded as truncated. Left alone the denominator shrinks
# toward zero as context counts keep growing, and the verdict degrades to
# `unknown` fleet-wide with nothing red to point at.
_ARRIVAL_CONTEXTS_QUERY = """
query($owner: String!, $name: String!, $oid: GitObjectID!, $after: String!) {
  repository(owner: $owner, name: $name) {
    object(oid: $oid) {
      ... on Commit {
        statusCheckRollup {
          contexts(first: 100, after: $after) {
            totalCount
            pageInfo { hasNextPage endCursor }
            nodes {
              __typename
              ... on CheckRun { name checkSuite { workflowRun { event } } }
              ... on StatusContext { context }
            }
          }
        }
      }
    }
  }
}
"""

# Paging is bounded so a pathological commit can never stall the fleet sweep.
# 20 pages is 2000 contexts, and the busiest fleet repo sits an order of
# magnitude below that — but no longer below one page: 3 of the last 10 pull
# requests on `atlan-postgres-app` carried 152 contexts (FND-1973), so paging is
# now the routine path on busy repos rather than the exception, at one extra
# request each. Hitting the cap leaves the sample `truncated`, i.e. excluded
# from the denominator, which is exactly the pre-paging behaviour — the cap
# degrades to the old safety valve rather than to a false miss.
MAX_CONTEXT_PAGES = 20

# Fetch more pull requests than the sample needs, so client-side exclusions
# shrink the *candidate pool* rather than the denominator (FND-1973). Filtering
# 5 fetched samples down to 4 repeats the mistake FND-1947 fixed for CLOSED-
# without-merge pull requests: abandoned or stale work should not shrink the
# evidence base, it should be stepped over. Bounded because `first` is a
# server-side page — GitHub caps it at 100 — and because an unbounded multiplier
# would make a sweep of ~80 repos proportionally slower for samples it discards.
ARRIVAL_OVERFETCH = 3
MAX_ARRIVAL_FETCH = 60


def _expect_object(value, path: str, *, required: bool = False) -> dict | None:
    """The value at ``path`` as a dict, or ``None`` for a JSON null.

    GraphQL returns every field it was asked for, so a *null* is the schema's
    own "nothing here" and a legitimate skip at the nested levels (a pull
    request with no commits, a commit with no checks). ``required=True`` is for
    the spine of the response, where a null means the read failed.

    A present-but-wrong-typed value is schema drift, and it must raise here.
    Walking it with ``(value or {}).get(...)`` instead raises ``AttributeError``
    deep in the chain — which ``scan_repo`` does not catch, so one malformed
    body would abort the entire fleet sweep rather than marking that one repo
    ``unknown``. That is the same false-green-by-abort the fail-loud contract
    exists to prevent, one level down.
    """
    if value is None:
        if required:
            raise GhError(f"malformed arrival payload: {path} is null")
        return None
    if not isinstance(value, dict):
        raise GhError(
            f"malformed arrival payload: expected {path} to be an object, "
            f"got {type(value).__name__}"
        )
    return value


def _expect_list(value, path: str, *, required: bool = False) -> list:
    """The value at ``path`` as a list; ``[]`` for a JSON null. See _expect_object."""
    if value is None:
        if required:
            raise GhError(f"malformed arrival payload: {path} is null")
        return []
    if not isinstance(value, list):
        raise GhError(
            f"malformed arrival payload: expected {path} to be a list, "
            f"got {type(value).__name__}"
        )
    return value


def parse_arrival_nodes(
    payload: dict,
    required_context: str,
    repo: str = "",
    excluded: dict[str, int] | None = None,
) -> list:
    """Turn a GraphQL arrival response into ``{found, truncated}`` samples.

    One query per repo rather than one per pull request: the fleet sweep is
    already O(repos) on the REST side, and fanning arrival out per PR would
    multiply that by the sample size for no extra signal. The follow-up paging
    in ``_resolve_truncated`` is the one exception, and it only fires for a
    commit whose contexts did not fit in one page.

    Every level is shape-checked on the way down, so "malformed" reaches the
    caller as a ``GhError`` — and therefore as arrival ``unknown`` for that one
    repo — structurally, rather than depending on each level remembering to
    guard itself.

    An OPEN pull request whose head never ran a PR-triggered workflow is
    skipped (FND-6472, see the comment above ``_ARRIVAL_QUERY``), and its
    number logged to stderr under ``repo``.

    ``excluded``, when given, is incremented once per pull request skipped here,
    by reason (FND-6473). These skips run over the WHOLE over-fetched pool, so
    a draft past the point where the sample window fills is still counted —
    unlike the stale count in ``select_arrival_samples``, which stops with the
    window. When the verdict is `no-data` the window never filled, so the two
    together account for every fetched pull request.
    """
    root = _expect_object(payload, "response", required=True)
    data = _expect_object(root.get("data"), "data", required=True)
    repository = _expect_object(
        data.get("repository"), "data.repository", required=True
    )
    pull_requests = _expect_object(
        repository.get("pullRequests"), "data.repository.pullRequests", required=True
    )
    nodes = _expect_list(
        pull_requests.get("nodes"),
        "data.repository.pullRequests.nodes",
        required=True,
    )

    samples: list = []
    no_ci: list[object] = []
    for index, node in enumerate(nodes):
        where = f"pullRequests.nodes[{index}]"
        pr: dict[str, object] | None = _expect_object(node, where)
        if pr is None:
            continue

        state = pr.get("state")
        if state is not None and not isinstance(state, str):
            raise GhError(
                f"malformed arrival payload: expected {where}.state to be a "
                f"string, got {type(state).__name__}"
            )

        is_draft = pr.get("isDraft")
        if is_draft is not None and not isinstance(is_draft, bool):
            raise GhError(
                f"malformed arrival payload: expected {where}.isDraft to be a "
                f"boolean, got {type(is_draft).__name__}"
            )
        if is_draft:
            # A draft influences no Fleet-Drift dimension (FND-1973). Dropped
            # here rather than server-side because the `pullRequests` connection
            # has no draft argument; a merged pull request is never draft, so
            # this only ever drops open ones.
            _count(excluded, EXCLUDED_DRAFT)
            continue

        commits = _expect_object(pr.get("commits"), f"{where}.commits")
        commit_nodes = _expect_list(
            commits.get("nodes") if commits else None, f"{where}.commits.nodes"
        )
        if not commit_nodes:
            _count(excluded, EXCLUDED_NO_CHECKS)
            continue

        head = _expect_object(commit_nodes[0], f"{where}.commits.nodes[0]")
        commit = _expect_object(
            head.get("commit") if head else None, f"{where}.commits.nodes[0].commit"
        )
        rollup = _expect_object(
            commit.get("statusCheckRollup") if commit else None,
            f"{where}.statusCheckRollup",
        )
        if rollup is None:
            # No checks ran on the head commit at all — carries no information
            # about whether the gate would have arrived. Skipped before the
            # merge commit is read: that commit is positive-only evidence
            # (FND-2783), so it may upgrade a head reading but not stand in for
            # a missing one.
            _count(excluded, EXCLUDED_NO_CHECKS)
            continue

        contexts = _expect_object(rollup.get("contexts"), f"{where}.contexts")
        page = parse_contexts_page(contexts, f"{where}.contexts")

        oid = commit.get("oid") if commit else None
        if oid is not None and not isinstance(oid, str):
            raise GhError(
                f"malformed arrival payload: expected {where}.commits.nodes[0]."
                f"commit.oid to be a string, got {type(oid).__name__}"
            )

        committed_date = commit.get("committedDate") if commit else None
        if committed_date is not None and not isinstance(committed_date, str):
            raise GhError(
                f"malformed arrival payload: expected {where}.commits.nodes[0]."
                f"commit.committedDate to be a string, got "
                f"{type(committed_date).__name__}"
            )

        found = required_context in page["names"]
        if (
            state == PR_STATE_OPEN
            and not found
            and not page["pullRequestRun"]
            and not page["hasNextPage"]
        ):
            # CI never started for this head (FND-6472): evidence neither way.
            # Gated on a full read — a truncated head may hold its PR-triggered
            # run past page one — and never applied to a sighting, which is
            # evidence whatever triggered it. Skipped here, before selection,
            # so `ARRIVAL_OVERFETCH` refills the window: it costs a candidate,
            # not a place in the denominator.
            no_ci.append(pr.get("number"))
            _count(excluded, EXCLUDED_NO_CI)
            continue
        walks = [_walk(oid, page, "names")]

        merge_page = _merge_commit_page(pr, where)
        if merge_page is not None:
            merge_contexts, merge_oid = merge_page
            found = found or required_context in merge_contexts["mergeGroupNames"]
            walks.append(_walk(merge_oid, merge_contexts, "mergeGroupNames"))

        samples.append(
            {
                "number": pr.get("number"),
                "found": found,
                "truncated": any(w["truncated"] for w in walks),
                # Paging handles, one per commit read, consumed by
                # `fetch_arrival_samples` and stripped before the sample
                # reaches `classify_arrival`.
                "walks": walks,
                # Staleness handle, consumed by `select_arrival_samples` and
                # stripped by `_public_sample` alongside the paging ones.
                "committedDate": committed_date,
            }
        )

    if no_ci:
        # stderr, not `::warning::`, for the reason `select_arrival_samples`
        # gives: this is the filter working, and the log is there to answer
        # "which pull requests were counted" when a verdict is questioned.
        print(
            f"{repo}: excluded {len(no_ci)} open PR(s) whose head commit ran no "
            "pull_request-triggered workflow: " + ", ".join(f"#{n}" for n in no_ci),
            file=sys.stderr,
        )
    return samples


def _walk(oid: str | None, page: dict, key: str) -> dict:
    """One commit's paging state. ``key`` names the page field a sighting must
    appear in: ``names`` on the head, ``mergeGroupNames`` on the merge commit."""
    return {
        "oid": oid,
        "cursor": page["cursor"],
        "truncated": page["hasNextPage"],
        "key": key,
    }


def _merge_commit_page(pr: dict, where: str) -> tuple | None:
    """``(page, oid)`` for a merged pull request's merge commit, else ``None``.

    ``None`` when there is nothing to read: an open pull request (GitHub returns
    ``mergeCommit: null``) or a merge commit with no checks at all. Either way
    the head's reading stands unchanged, which is what keeps this additive — a
    merge commit can only ever turn a miss into ``found``, never the reverse.
    """
    merge = _expect_object(pr.get("mergeCommit"), f"{where}.mergeCommit")
    if merge is None:
        return None
    rollup = _expect_object(
        merge.get("statusCheckRollup"), f"{where}.mergeCommit.statusCheckRollup"
    )
    if rollup is None:
        return None
    contexts = _expect_object(rollup.get("contexts"), f"{where}.mergeCommit.contexts")
    page = parse_contexts_page(contexts, f"{where}.mergeCommit.contexts")
    oid = merge.get("oid")
    if oid is not None and not isinstance(oid, str):
        raise GhError(
            f"malformed arrival payload: expected {where}.mergeCommit.oid to be "
            f"a string, got {type(oid).__name__}"
        )
    return page, oid


def _parse_timestamp(value: str, what: str) -> datetime:
    """One ISO-8601 instant from the GitHub API, as an aware ``datetime``.

    Both sides of the staleness comparison are GitHub timestamps in the same
    shape (``2026-09-02T17:01:38Z``), and both are *committer* dates: GraphQL's
    ``committedDate`` and REST's ``commit.committer.date``. Author dates are
    deliberately not used — a replayed commit keeps its original author date,
    which would make a freshly-pushed head read as stale.

    Raises ``GhError`` rather than returning ``None`` on an unparseable value:
    the caller's fallback for "no cutoff" is to run *without* the staleness
    filter, and silently taking that path on a value we did receive but could
    not read would restore the bug this filter exists to fix.
    """
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (AttributeError, ValueError) as exc:
        raise GhError(f"unparseable {what}: {value!r}") from exc


def select_arrival_samples(
    samples: list,
    stale_before: str | None,
    sample_size: int,
    repo: str = "",
    exempt: frozenset = frozenset(),
    excluded: dict[str, int] | None = None,
) -> list:
    """The first ``sample_size`` samples whose head commit is current enough.

    ``stale_before`` is the last time ``.github/workflows/tests.yaml`` changed
    in the repo. A pull request whose head commit predates that cannot be
    evidence about the workflow as it now stands — it ran whatever CI existed at
    the time, and on `atlan-postgres-app` that was a legacy check set that could
    never have produced the gate context (FND-1973). Same reasoning the
    truncation handling already applies: not evidence either way, so not in the
    denominator.

    Note the direction of the residual error. Dropping every sample leaves the
    repo on arrival `no-data`, i.e. "no pull request has run since the workflow
    last changed" — the honest answer, and strictly better than the false
    `never-arriving` those same samples would otherwise produce.

    ``exempt`` holds the pull requests that introduced the current tests.yaml
    (see `fetch_pulls_for_commit`). They ran that workflow, so they are never
    stale, and they keep a repo that merged nothing since off `no-data`.

    ``stale_before`` is ``None`` when the cutoff could not be read (no such
    file — the repo produces the context from a differently-named workflow — or
    a failed read). No cutoff means no exclusion: a filter that cannot establish
    its own boundary must not discard evidence on a guess.

    ``excluded``, when given, gains one ``stale`` per head this loop actually
    stepped over. Only those: the loop stops as soon as the window is full, so
    stale heads after that point are never examined and never counted.
    """
    if sample_size <= 0:
        return []
    cutoff = (
        _parse_timestamp(stale_before, "tests workflow timestamp")
        if stale_before
        else None
    )

    selected: list = []
    stale: list = []
    for sample in samples:
        if len(selected) >= sample_size:
            break
        committed_date = sample.get("committedDate")
        if cutoff is not None and committed_date and sample.get("number") not in exempt:
            committed = _parse_timestamp(
                committed_date, f"head commit date for PR #{sample.get('number')}"
            )
            if committed < cutoff:
                stale.append(sample.get("number"))
                _count(excluded, EXCLUDED_STALE)
                continue
        selected.append(sample)

    if stale:
        # stderr, not `::warning::`. This is the filter working as intended on
        # any repo with history, so annotating it would put an amber banner on a
        # healthy sweep; it is logged because the one question a future false
        # verdict raises is "which pull requests were counted".
        print(
            f"{repo}: excluded {len(stale)} sample(s) with head commits "
            f"predating {stale_before}: " + ", ".join(f"#{n}" for n in stale),
            file=sys.stderr,
        )
    return selected


MERGE_GROUP_EVENT = "merge_group"
# The events whose runs prove CI started for a pull request's head (FND-6472).
PULL_REQUEST_EVENTS = frozenset({"pull_request", "pull_request_target"})
PR_STATE_OPEN = "OPEN"


def _run_event(ctx: dict, where: str) -> str | None:
    """The triggering event of the workflow run behind one check-run context.

    ``None`` for anything that is not an Actions check run — a StatusContext, or
    a check suite some other App created (``workflowRun: null``). Those can
    never prove a ``merge_group`` run, so ``None`` is the conservative reading,
    not a guess. A present-but-wrong-typed level is schema drift and raises, per
    the same contract as the leaves in ``parse_contexts_page``.
    """
    suite = _expect_object(ctx.get("checkSuite"), f"{where}.checkSuite")
    run = _expect_object(
        suite.get("workflowRun") if suite else None, f"{where}.checkSuite.workflowRun"
    )
    event = run.get("event") if run else None
    if event is not None and not isinstance(event, str):
        raise GhError(
            f"malformed arrival payload: expected {where}.checkSuite.workflowRun."
            f"event to be a string, got {type(event).__name__}"
        )
    return event


def parse_contexts_page(contexts: dict | None, where: str) -> dict:
    """Read one page of a ``statusCheckRollup.contexts`` connection.

    Returns ``{"names", "mergeGroupNames", "pullRequestRun", "count",
    "hasNextPage", "cursor", "unresolvable"}``.
    ``mergeGroupNames`` is the subset of ``names`` reported by a check run of a
    ``merge_group`` workflow run — the only sighting a merge commit may
    contribute (FND-2783). Shared by the bulk arrival query and the per-commit
    paging query so both walk the leaves under the same fail-loud rules, and so
    a schema drift is caught in one place.

    ``pullRequestRun`` says whether any check run on this page came from a
    ``pull_request`` or ``pull_request_target`` workflow run, whatever its name
    — the proof that CI started for the commit at all (FND-6472).
    """
    context_nodes = _expect_list(
        contexts.get("nodes") if contexts else None, f"{where}.nodes"
    )
    names = set()
    merge_group_names = set()
    pull_request_run = False
    for ctx_index, ctx_node in enumerate(context_nodes):
        ctx = _expect_object(ctx_node, f"{where}.nodes[{ctx_index}]")
        if ctx is None:
            continue
        # CheckRun exposes `name`, StatusContext exposes `context`. Select
        # by *presence*, not truthiness: an `or`-chain would collapse a
        # present-but-falsy leaf (`0`, `False`, `[]`, `{}`) to the fallback
        # or to `None`, skipping it as "absent" — a wrong-typed leaf then
        # silently reads as `found: False`, the false clean negative the
        # fail-loud contract forbids.
        name = ctx.get("name")
        if name is None:
            name = ctx.get("context")
        if name is None:
            continue
        if not isinstance(name, str):
            # The leaf analogue of the container guards above: a present-
            # but-wrong-typed `name`/`context` is schema drift, and must
            # reach the caller as GhError rather than aborting the sweep
            # (an unhashable list/dict raises an uncaught TypeError in
            # `names.add`, which `scan_repo` does not catch) or silently
            # misclassifying (a hashable int/bool never matches the
            # required-context string, reading as a false `found: False`).
            raise GhError(
                f"malformed arrival payload: expected "
                f"{where}.nodes[{ctx_index}].name/context to be a "
                f"string, got {type(name).__name__}"
            )
        names.add(name)
        event = _run_event(ctx, f"{where}.nodes[{ctx_index}]")
        if event == MERGE_GROUP_EVENT:
            merge_group_names.add(name)
        elif event in PULL_REQUEST_EVENTS:
            pull_request_run = True

    total = (contexts or {}).get("totalCount")
    if total is None:
        total = 0
    if not isinstance(total, int) or isinstance(total, bool):
        raise GhError(
            f"malformed arrival payload: expected {where}.totalCount "
            f"to be an integer, got {type(total).__name__}"
        )

    page_info = _expect_object(
        contexts.get("pageInfo") if contexts else None, f"{where}.pageInfo"
    )
    has_next = (page_info or {}).get("hasNextPage")
    if has_next is None:
        # `pageInfo` is the authoritative answer, but fall back to the count
        # comparison when it was not selected. Compare against the nodes
        # actually returned, NOT the distinct names: a commit routinely carries
        # the same context several times (a bot PR stacks 5-7 gate runs on one
        # SHA, all but the newest cancelled), so the deduplicated set is smaller
        # than totalCount even when nothing was truncated. Measuring against the
        # set marked most busy repos truncated, which quietly converted real
        # never-arriving evidence into `unknown`.
        has_next = total > len(context_nodes)
    if not isinstance(has_next, bool):
        raise GhError(
            f"malformed arrival payload: expected {where}.pageInfo.hasNextPage "
            f"to be a boolean, got {type(has_next).__name__}"
        )

    cursor = (page_info or {}).get("endCursor")
    if cursor is not None and not isinstance(cursor, str):
        raise GhError(
            f"malformed arrival payload: expected {where}.pageInfo.endCursor "
            f"to be a string, got {type(cursor).__name__}"
        )

    return {
        "names": names,
        "mergeGroupNames": merge_group_names,
        "pullRequestRun": pull_request_run,
        "count": len(context_nodes),
        "hasNextPage": has_next,
        "cursor": cursor,
        # Whether the commit itself could not be read, as opposed to being read
        # and found to hold no further contexts. The two are the same *shape* —
        # no names, nothing more to fetch — and collapsing them makes an
        # unreadable commit indistinguishable from a fully walked one, i.e. a
        # false conclusive miss. Set by `parse_contexts_response`; a page that
        # genuinely parsed is never unresolvable.
        "unresolvable": False,
    }


def parse_contexts_response(payload: dict) -> dict:
    """Turn one ``_ARRIVAL_CONTEXTS_QUERY`` response into a context page."""
    root = _expect_object(payload, "response", required=True)
    data = _expect_object(root.get("data"), "data", required=True)
    repository = _expect_object(
        data.get("repository"), "data.repository", required=True
    )
    # `object` is null for an oid GitHub can no longer resolve (a force-pushed
    # or GC'd commit). That is a legitimate skip, not drift — but it must not be
    # reported as an exhausted page. Both produce no names and nothing more to
    # fetch, so returning the plain page shape would let `_resolve_truncated`
    # read "walked the whole connection, the gate was not in it" out of "could
    # not read this commit at all" — turning an unreadable head into a false
    # `never-arriving`, and on a gated repo into a `gate-not-arriving` error.
    # That is a false claim about the repo, the failure this scanner's
    # fail-loud contract exists to prevent, so it is flagged explicitly.
    commit = _expect_object(repository.get("object"), "data.repository.object")
    if commit is None:
        return {
            "names": set(),
            "mergeGroupNames": set(),
            "pullRequestRun": False,
            "count": 0,
            "hasNextPage": False,
            "cursor": None,
            "unresolvable": True,
        }
    rollup = _expect_object(
        commit.get("statusCheckRollup"),
        "data.repository.object.statusCheckRollup",
    )
    where = "data.repository.object.statusCheckRollup.contexts"
    contexts = _expect_object(rollup.get("contexts") if rollup else None, where)
    return parse_contexts_page(contexts, where)


def fetch_arrival_samples(
    repo: str,
    default_branch: str,
    sample_size: int,
    required_context: str,
    run: RunFn = _run_gh,
    stale_before: str | None = None,
    exempt: frozenset = frozenset(),
    excluded: dict[str, int] | None = None,
) -> list:
    """Up to ``sample_size`` arrival samples. ``excluded``, when given, collects
    the per-reason counts of fetched pull requests set aside (FND-6473)."""
    owner, _, name = repo.partition("/")
    # Over-fetched, then narrowed to `sample_size` survivors below, so a draft
    # or a stale head costs a *candidate* rather than a place in the denominator
    # (FND-1973).
    first = max(1, min(sample_size * ARRIVAL_OVERFETCH, MAX_ARRIVAL_FETCH))
    raw = run(
        [
            "api",
            "graphql",
            "-f",
            f"query={_ARRIVAL_QUERY}",
            "-F",
            f"owner={owner}",
            "-F",
            f"name={name}",
            "-F",
            f"base={default_branch}",
            "-F",
            f"first={first}",
        ]
    )
    payload = _load_json(raw)
    if not isinstance(payload, dict):
        raise GhError(f"unexpected arrival payload for {repo}")
    if payload.get("errors"):
        raise GhError(f"GraphQL errors for {repo}: {payload['errors']}")
    # Resolved one at a time, NOT in a comprehension. Paging is the only part of
    # this probe that issues a request per sample, so it is the only part where
    # one transient failure can take the others with it: a comprehension lets a
    # single 502 propagate out of `fetch_arrival_samples`, which `scan_repo`
    # catches as `samples = None` — and an already-parsed, already-conclusive
    # sibling sample is then discarded along with it. The repo lands on
    # `no-data` with an empty findings list, which is the precise silence the
    # `gate-arrival-unreadable` finding exists to close, reintroduced one layer
    # below it. A failed page leaves *its own* sample truncated and nothing
    # else; if that empties the denominator the verdict is `unknown` (reported),
    # never `no-data` (silent).
    samples: list = []
    # Selection runs BEFORE paging: a discarded sample must not cost a follow-up
    # request per truncated commit.
    for sample in select_arrival_samples(
        parse_arrival_nodes(payload, required_context, repo, excluded),
        stale_before,
        sample_size,
        repo,
        exempt,
        excluded,
    ):
        try:
            samples.append(
                _resolve_truncated(repo, owner, name, sample, required_context, run=run)
            )
        except GhError as exc:
            print(
                f"::warning::{repo}: PR #{sample.get('number')}: context paging "
                f"failed: {exc}",
                file=sys.stderr,
            )
            samples.append(_public_sample({**sample, "truncated": True}))
    return samples


def fetch_context_page(
    repo: str,
    owner: str,
    name: str,
    oid: str,
    cursor: str,
    run: RunFn = _run_gh,
) -> dict:
    """One page of a commit's status contexts, after ``cursor``."""
    raw = run(
        [
            "api",
            "graphql",
            "-f",
            f"query={_ARRIVAL_CONTEXTS_QUERY}",
            "-f",
            f"owner={owner}",
            "-f",
            f"name={name}",
            "-f",
            f"oid={oid}",
            "-f",
            f"after={cursor}",
        ]
    )
    payload = _load_json(raw)
    if not isinstance(payload, dict):
        raise GhError(f"unexpected context payload for {repo}")
    if payload.get("errors"):
        raise GhError(f"GraphQL errors for {repo}: {payload['errors']}")
    return parse_contexts_response(payload)


def _public_sample(sample: dict) -> dict:
    """The sample as `classify_arrival` and the record see it — paging and
    staleness handles dropped, so the shape reaching the rest of the scanner is
    unchanged."""
    return {
        "number": sample.get("number"),
        "found": sample.get("found"),
        "truncated": sample.get("truncated"),
    }


def _resolve_truncated(
    repo: str,
    owner: str,
    name: str,
    sample: dict,
    required_context: str,
    run: RunFn,
) -> dict:
    """Page a truncated commit's remaining contexts until the gate appears.

    Truncation used to be terminal: the sample left the denominator and its
    evidence was thrown away. That was tolerable while >100 contexts on a commit
    was rare, and it no longer is — so a truncated sample is now *resolved*
    rather than discarded, and only an unresolvable one keeps the old treatment.

    Paging stops the moment the gate is seen, and never starts for a sample that
    already found it on page one — the common case costs nothing extra.

    A merged pull request carries two walks — its head and its merge commit
    (FND-2783) — and only the ones that were actually cut off are paged. The
    walks are independent evidence, so every one is tried even after another
    could not be finished: a sighting on any of them is ``found``. The sample
    stays truncated only when nothing was sighted and at least one walk could
    not be finished, since the gate may be on the part never read; once every
    truncated walk is exhausted without a sighting it is a conclusive miss.

    A paging failure is contained to its own walk for the same reason. Letting
    a head-page ``GhError`` escape would discard a merge commit that was never
    read, and a merge-queue repo's gate may be on that commit alone.
    """
    if sample.get("found") or not sample.get("truncated"):
        return _public_sample(sample)

    unfinished = False
    for walk in sample.get("walks") or []:
        if not walk["truncated"]:
            continue
        try:
            outcome = _page_walk(repo, owner, name, sample, walk, required_context, run)
        except GhError as exc:
            print(
                f"::warning::{repo}: PR #{sample.get('number')}: context paging "
                f"failed for {walk.get('oid')}: {exc}",
                file=sys.stderr,
            )
            outcome = _Walk.UNFINISHED
        if outcome is _Walk.FOUND:
            return _public_sample({**sample, "found": True, "truncated": False})
        if outcome is _Walk.UNFINISHED:
            unfinished = True
    if unfinished:
        return _public_sample(sample)
    # Every truncated walk was exhausted and the gate was not anywhere in it.
    # That is now a *conclusive* miss — the whole point of paging.
    return _public_sample({**sample, "truncated": False})


class _Walk(enum.Enum):
    """How paging one commit ended."""

    FOUND = "found"
    EXHAUSTED = "exhausted"
    UNFINISHED = "unfinished"


def _page_walk(
    repo: str,
    owner: str,
    name: str,
    sample: dict,
    walk: dict,
    required_context: str,
    run: RunFn,
) -> _Walk:
    """Page one commit's remaining contexts; returns how it ended."""
    oid = walk.get("oid")
    cursor = walk.get("cursor")
    if not oid or not cursor:
        # No handle to page with (a null `endCursor`, or an oid GitHub did not
        # return). Leave it truncated: excluded from the denominator, which is
        # the pre-paging behaviour, and never a false miss.
        return _Walk.UNFINISHED

    for _ in range(MAX_CONTEXT_PAGES):
        page = fetch_context_page(repo, owner, name, oid, cursor, run=run)
        if required_context in page[walk["key"]]:
            return _Walk.FOUND
        if page["unresolvable"]:
            # The commit could not be read, so nothing was ruled out. Checked
            # before the exhaustion branch below, which would otherwise read
            # this identical shape as "walked it all, the gate was not there".
            return _Walk.UNFINISHED
        if not page["hasNextPage"] or not page["cursor"]:
            return _Walk.EXHAUSTED
        cursor = page["cursor"]

    print(
        f"::warning::{repo}: PR #{sample.get('number')}: stopped paging status "
        f"contexts after {MAX_CONTEXT_PAGES} pages; sample excluded",
        file=sys.stderr,
    )
    return _Walk.UNFINISHED


def scan_repo(
    repo: str,
    required_context: str,
    sample_size: int,
    run: RunFn = _run_gh,
) -> dict:
    """Collect every input for one repo, then evaluate it.

    The two reads that establish `gated` — default branch and rulesets — are
    fatal: failing either sends the repo to `unknown` rather than letting it be
    evaluated on partial evidence. The corroborating reads below are guarded
    individually, so one unreadable facet degrades that field alone.
    """
    errors: list = []
    default_branch = "main"
    rulesets: list = []
    has_tests: bool | None = None
    samples: list | None = None
    excluded: dict[str, int] = {}

    try:
        default_branch = fetch_default_branch(repo, run=run)
    except GhError as exc:
        errors.append(str(exc))

    if not errors:
        try:
            rulesets = fetch_rulesets(repo, run=run)
        except GhError as exc:
            errors.append(str(exc))

    if not errors:
        try:
            has_tests = fetch_has_tests_workflow_file(repo, run=run)
        except GhError as exc:
            print(f"::warning::{repo}: {exc}", file=sys.stderr)
        if sample_size > 0:
            stale_before: str | None = None
            change_sha: str | None = None
            exempt: frozenset = frozenset()
            try:
                stale_before, change_sha = fetch_tests_workflow_change(repo, run=run)
            except GhError as exc:
                # Guarded like every other corroborating read: an unreadable
                # cutoff disables the staleness filter for this repo and nothing
                # else. That is the pre-FND-1973 behaviour — never a stricter
                # filter, and never a reason to fail the arrival probe outright.
                print(
                    f"::warning::{repo}: tests workflow history unreadable, "
                    f"sampling without a staleness cutoff: {exc}",
                    file=sys.stderr,
                )
            if change_sha:
                try:
                    exempt = fetch_pulls_for_commit(repo, change_sha, run=run)
                except GhError as exc:
                    # Losing the exemption leaves the plain cutoff in force —
                    # the pre-FND-3480 behaviour, never a looser filter.
                    print(
                        f"::warning::{repo}: pull request for the last tests "
                        f"workflow change unreadable, no exemption: {exc}",
                        file=sys.stderr,
                    )
            try:
                samples = fetch_arrival_samples(
                    repo,
                    default_branch,
                    sample_size,
                    required_context,
                    run=run,
                    stale_before=stale_before,
                    exempt=exempt,
                    excluded=excluded,
                )
            except GhError as exc:
                # Counts from a probe that then failed would explain a sample
                # that was never published, so they go with it.
                excluded = {}
                print(
                    f"::warning::{repo}: arrival probe failed: {exc}", file=sys.stderr
                )

    return evaluate_repo(
        repo=repo,
        default_branch=default_branch,
        rulesets=rulesets,
        arrival_samples=samples,
        has_tests_workflow_file=has_tests,
        required_context=required_context,
        errors=errors,
        arrival_excluded=excluded,
    )


# ---------------------------------------------------------------------------
# Output
# ---------------------------------------------------------------------------


def slug_for(repo: str) -> str:
    return repo.replace("/", "_")


def write_outputs(records: list, fleet: dict, out_dir: Path) -> None:
    """Write ``repos/<slug>.json``, ``fleet.json`` and append-only history.

    Layout is identical to the Renovate fleet dashboard so the existing
    Kryptonite deploy step applies with only the S3 prefix changed.
    """
    (out_dir / "repos").mkdir(parents=True, exist_ok=True)
    for record in records:
        slug = slug_for(record["repo"])
        (out_dir / "repos" / f"{slug}.json").write_text(json.dumps(record, indent=2))
        entry = {
            "date": record["collectedAt"][:10],
            "repo": record["repo"],
            "status": record["status"],
            "gated": record["gated"],
            "arrival": (record.get("arrival") or {}).get("status"),
        }
        with (out_dir / f"history_{slug}.jsonl").open("a") as fh:
            fh.write(json.dumps(entry) + "\n")

    (out_dir / "fleet.json").write_text(json.dumps(fleet, indent=2))
    fleet_entry = {
        "date": fleet["collectedAt"][:10],
        "fleetSize": fleet["fleetSize"],
        "gated": fleet["gated"],
        "notGated": fleet["notGated"],
        "unknown": fleet["unknown"],
        "rulesetRequiresPullRequest": fleet["rulesetRequiresPullRequest"],
    }
    with (out_dir / "history_fleet.jsonl").open("a") as fh:
        fh.write(json.dumps(fleet_entry) + "\n")


def main(argv: list | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--owner", default="atlanhq", help="org to enumerate")
    parser.add_argument(
        "--name-pattern",
        default=DEFAULT_NAME_PATTERN,
        help=f"regex the bare repo name must match (default: {DEFAULT_NAME_PATTERN})",
    )
    parser.add_argument(
        "--repos-file",
        type=Path,
        default=None,
        help="JSON array of repo full names to scan instead of discovering them",
    )
    parser.add_argument(
        "--required-context",
        default=DEFAULT_REQUIRED_CONTEXT,
        help=f"the status check that must be required (default: {DEFAULT_REQUIRED_CONTEXT!r})",
    )
    parser.add_argument(
        "--pr-sample",
        type=int,
        default=5,
        help="recent pull requests per repo to probe for check arrival; 0 disables",
    )
    parser.add_argument("--out", type=Path, default=Path("/tmp/gate-enforcement"))
    args = parser.parse_args(argv)

    if args.repos_file:
        repos = json.loads(args.repos_file.read_text())
    else:
        repos = list_fleet_repos(args.owner, args.name_pattern)

    if not repos:
        print(
            "::error::No fleet repos discovered — refusing to publish an empty "
            "scan, which would read as a fleet with zero ungated repos.",
            file=sys.stderr,
        )
        return 1

    print(f"Scanning {len(repos)} repos for {args.required_context!r}", file=sys.stderr)

    ordered = sorted(repos)
    records: list = []
    for index, repo in enumerate(ordered, start=1):
        record = scan_repo(repo, args.required_context, args.pr_sample)
        records.append(record)
        # Per-repo progress, not just a final tally: a fleet sweep is minutes
        # long, and without this a stall on one slow repo is indistinguishable
        # from a hung job.
        print(f"[{index}/{len(ordered)}] {repo}: {record['status']}", file=sys.stderr)

    fleet = build_fleet(records, args.required_context)
    write_outputs(records, fleet, args.out)

    print(
        f"Fleet: {fleet['gated']}/{fleet['fleetSize']} gated, "
        f"{fleet['notGated']} not gated, {fleet['unknown']} unknown; "
        f"a ruleset requires a pull request on "
        f"{fleet['rulesetRequiresPullRequest']}/{fleet['fleetSize']}",
        file=sys.stderr,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
