"""Delete a repository's stale branches (FND-5676).

Called by the ``delete-stale-branches`` job of the reusable ``stale.yml``, which
runs only when a caller opts in. A branch is deleted only when every check
below passes; a check that errors skips that one branch, and nothing is
deleted on a guess:

1. It is not the default branch, and its name does not start with one of
   ``KEEP_PREFIXES``: ``renovate/`` (Renovate owns those branches and their
   lifecycle) and ``release/`` (maintenance lines a hotfix may need long
   after their last commit). ``dependabot/`` branches are not kept by name.
2. Classic branch protection is off. The listing's ``protected`` flag is not
   enough on its own: GitHub also sets it for any ruleset that targets the
   branch, even one that does not block deletion (``dependabot/**`` here). A
   branch flagged ``protected`` is therefore read again, and kept only when
   its ``protection.enabled`` (classic protection) is not false; rulesets are
   check 5.
3. No open pull request uses it as head (from this repository) or as base.
4. Its head commit's committer date is at least ``--days`` old.
5. No effective rule of type ``deletion`` applies to it
   (``GET /repos/{repo}/rules/branches/{branch}``, which resolves every active
   ruleset, so a new ruleset is honoured without a code change).

A failure to read the branch list, the open pull requests or the default
branch fails the run instead: an open-PR list that failed to load must never
read as "no open PRs".

At most ``--max-deletions`` branches go per run, oldest first, so the first
live run cannot remove hundreds at once.

The delete is a compare-and-delete: GraphQL ``updateRefs`` with ``beforeOid``
set to the head SHA the checks saw, applied atomically by GitHub. A branch
pushed to after the checks is therefore never deleted, and the SHA logged with
every deletion, with the command that restores it, is exactly the commit the
branch pointed at when it went. A delete whose reply is lost is resolved by
reading the branch back: gone counts as deleted (and is logged with its
restore command), still there counts as not deleted, and a read-back that also
fails is reported as unknown, still with the SHA and restore command.
"""

from __future__ import annotations

import argparse
import html
import shlex
import sys
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from urllib.parse import quote

from _gh import JSON, GhError, gh, gh_json, gh_paginated
from _gha import append_summary

#: Branch-name prefixes never deleted, whatever their age.
KEEP_PREFIXES = ("renovate/", "release/")


@dataclass(frozen=True)
class Branch:
    name: str
    sha: str
    protected: bool


@dataclass(frozen=True)
class Candidate:
    name: str
    sha: str
    committed_at: datetime


def _ref(branch: str) -> str:
    """A branch name as a URL path segment. ``/`` stays: GitHub routes on it."""
    return quote(branch, safe="/")


def _str(value: JSON) -> str:
    if not isinstance(value, str) or not value:
        raise ValueError(f"expected a non-empty string, got {value!r}")
    return value


def list_branches(repo: str) -> list[Branch]:
    branches: list[Branch] = []
    for item in gh_paginated(f"repos/{repo}/branches?per_page=100"):
        commit = item.get("commit")
        if not isinstance(commit, dict):
            raise GhError(["api", "branches"], None, f"branch without commit: {item}")
        branches.append(
            Branch(
                name=_str(item.get("name")),
                sha=_str(commit.get("sha")),
                # Anything but an explicit False counts as protected.
                protected=item.get("protected") is not False,
            )
        )
    return branches


def default_branch(repo: str) -> str:
    info = gh_json(["api", f"repos/{repo}"])
    if not isinstance(info, dict):
        raise GhError(["api", f"repos/{repo}"], None, "repository is not an object")
    return _str(info.get("default_branch"))


def repository_id(repo: str) -> str:
    """The repository's GraphQL node ID, which ``updateRefs`` takes."""
    info = gh_json(["api", f"repos/{repo}"])
    if not isinstance(info, dict):
        raise GhError(["api", f"repos/{repo}"], None, "repository is not an object")
    return _str(info.get("node_id"))


def open_pr_branches(repo: str) -> set[str]:
    """Branch names of this repo that an open PR uses as head or as base."""
    used: set[str] = set()
    for pr in gh_paginated(f"repos/{repo}/pulls?state=open&per_page=100"):
        base = pr.get("base")
        head = pr.get("head")
        if not isinstance(base, dict) or not isinstance(head, dict):
            raise GhError(["api", "pulls"], None, f"PR without base/head: {pr}")
        used.add(_str(base.get("ref")))
        head_repo = head.get("repo")
        # A head in a fork is not this repo's branch. A head whose repo is gone
        # (null) is kept to be safe: the name may still match one of ours.
        if not isinstance(head_repo, dict) or head_repo.get("full_name") == repo:
            used.add(_str(head.get("ref")))
    return used


def commit_date(repo: str, sha: str) -> datetime:
    data = gh_json(["api", f"repos/{repo}/commits/{sha}"])
    commit = data.get("commit") if isinstance(data, dict) else None
    if not isinstance(commit, dict):
        raise ValueError(f"commit {sha} has no commit object")
    committer = commit.get("committer")
    if not isinstance(committer, dict):
        raise ValueError(f"commit {sha} has no committer")
    when = datetime.fromisoformat(_str(committer.get("date")).replace("Z", "+00:00"))
    if when.tzinfo is None:
        raise ValueError(f"commit {sha} date has no timezone")
    return when


def classic_protection(repo: str, branch: str) -> bool:
    """Is classic branch protection on? Only a literal ``False`` reads as off."""
    data = gh_json(["api", f"repos/{repo}/branches/{_ref(branch)}"])
    protection = data.get("protection") if isinstance(data, dict) else None
    if not isinstance(protection, dict):
        raise ValueError(f"branch {branch} has no protection object")
    return protection.get("enabled") is not False


def deletion_blocked(repo: str, branch: str) -> bool:
    """Does any effective ruleset rule forbid deleting ``branch``?"""
    rules = gh_paginated(f"repos/{repo}/rules/branches/{_ref(branch)}?per_page=100")
    return any(rule.get("type") == "deletion" for rule in rules)


def find_candidates(
    repo: str, days: int, now: datetime
) -> tuple[list[Candidate], dict[str, int]]:
    """Stale branches that pass every check, oldest first, and skip counts."""
    cutoff = now - timedelta(days=days)
    default = default_branch(repo)
    in_use = open_pr_branches(repo)
    skipped = {
        "default": 0,
        "kept-prefix": 0,
        "protected": 0,
        "open-pr": 0,
        "recent": 0,
        "ruleset": 0,
        "error": 0,
    }
    candidates: list[Candidate] = []
    for branch in list_branches(repo):
        if branch.name == default:
            skipped["default"] += 1
            continue
        if branch.name.startswith(KEEP_PREFIXES):
            skipped["kept-prefix"] += 1
            continue
        if branch.name in in_use:
            skipped["open-pr"] += 1
            continue
        try:
            if branch.protected and classic_protection(repo, branch.name):
                skipped["protected"] += 1
                continue
            when = commit_date(repo, branch.sha)
            if when > cutoff:
                skipped["recent"] += 1
                continue
            if deletion_blocked(repo, branch.name):
                skipped["ruleset"] += 1
                continue
        except (GhError, ValueError) as exc:
            skipped["error"] += 1
            print(f"::warning::skipping {branch.name}: {exc}", flush=True)
            continue
        candidates.append(Candidate(branch.name, branch.sha, when))
    candidates.sort(key=lambda c: (c.committed_at, c.name))
    return candidates, skipped


ZERO_OID = "0" * 40

# One ref per mutation: updateRefs is atomic across its list, so batching would
# let one moved branch block every other deletion in the batch.
_DELETE_IF_UNMOVED = """
mutation($repo: ID!, $ref: GitRefname!, $before: GitObjectID!, $after: GitObjectID!) {
  updateRefs(input: {repositoryId: $repo, refUpdates: [
    {name: $ref, beforeOid: $before, afterOid: $after}
  ]}) { clientMutationId }
}
"""


def delete_branch(repo_id: str, branch: str, sha: str) -> None:
    """Delete ``branch`` only if it still points at ``sha`` (atomic on GitHub)."""
    gh(
        [
            "api",
            "graphql",
            "-f",
            f"query={_DELETE_IF_UNMOVED}",
            "-f",
            f"repo={repo_id}",
            "-f",
            f"ref=refs/heads/{branch}",
            "-f",
            f"before={sha}",
            "-f",
            f"after={ZERO_OID}",
        ],
        idempotent=False,
    )


def branch_exists(repo: str, branch: str) -> bool:
    """Read the branch back after a failed delete. A 404 means it is gone."""
    try:
        gh(["api", f"repos/{repo}/branches/{_ref(branch)}"])
    except GhError as exc:
        if exc.status == 404:
            return False
        raise
    return True


def _restore(c: Candidate) -> str:
    """The command that recreates a deleted branch, safe to paste into a shell.

    A branch name is chosen by anyone who can push, and ``x$(id)`` is a valid
    one: the refspec is shell-quoted so a copied command runs ``git push`` and
    nothing else.
    """
    return f"git push origin {shlex.quote(f'{c.sha}:refs/heads/{c.name}')}"


def _code(text: str) -> str:
    """``text`` as inline code in a Markdown table cell.

    ``<code>`` with HTML escaping, not backticks: a branch name may itself hold
    a backtick or a ``|``, which would end the code span or split the cell.
    """
    return f"<code>{html.escape(text).replace('|', '&#124;')}</code>"


def run(repo: str, days: int, max_deletions: int, dry_run: bool, now: datetime) -> int:
    candidates, skipped = find_candidates(repo, days, now)
    batch = candidates[:max_deletions]
    verb = "Would delete" if dry_run else "Deleted"
    print(
        f"{len(candidates)} stale branch(es) older than {days} days; "
        f"{'would delete' if dry_run else 'deleting'} {len(batch)} "
        f"(cap {max_deletions}). Skipped: {skipped}",
        flush=True,
    )
    done: list[Candidate] = []
    failed: list[str] = []
    repo_id = "" if dry_run or not batch else repository_id(repo)
    for c in batch:
        line = f"{c.name} @ {c.sha} (last commit {c.committed_at:%Y-%m-%d})"
        if dry_run:
            print(f"would delete {line}", flush=True)
            done.append(c)
            continue
        try:
            delete_branch(repo_id, c.name, c.sha)
        except GhError as exc:
            # The delete may have landed with its reply lost, or been refused
            # (the branch moved since the checks, or a rule forbids it).
            try:
                gone = not branch_exists(repo, c.name)
            except GhError as read_exc:
                failed.append(f"{c.name} @ {c.sha} (outcome unknown)")
                print(
                    f"::warning::delete of {line} failed ({exc}) and the "
                    f"read-back failed too ({read_exc}); if it is gone, "
                    f"restore: {_restore(c)}",
                    flush=True,
                )
                continue
            if not gone:
                failed.append(f"{c.name} @ {c.sha} (not deleted)")
                print(f"::warning::did not delete {line}: {exc}", flush=True)
                continue
            print(f"delete of {c.name} reported {exc}, but it is gone", flush=True)
        done.append(c)
        print(f"deleted {line}; restore: {_restore(c)}", flush=True)

    rows = "\n".join(
        f"| {_code(c.name)} | {_code(c.sha)} | {c.committed_at:%Y-%m-%d} "
        f"| {_code(_restore(c))} |"
        for c in done
    )
    summary = [
        f"## Stale branches ({'dry run' if dry_run else 'live'})",
        "",
        f"{verb} {len(done)} of {len(candidates)} stale branch(es) "
        f"(older than {days} days, cap {max_deletions}). Skipped: {skipped}.",
    ]
    if done:
        summary += [
            "",
            "| Branch | Head SHA | Last commit | Restore |",
            "| --- | --- | --- | --- |",
            rows,
        ]
    if failed:
        summary += ["", "Failed to delete:", *(f"- {_code(f)}" for f in failed)]
    append_summary("\n".join(summary) + "\n")
    return 1 if failed else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Delete a repository's stale branches."
    )
    parser.add_argument("--repo", required=True, help="owner/name")
    parser.add_argument("--days", type=int, required=True)
    parser.add_argument("--max-deletions", type=int, required=True)
    parser.add_argument(
        "--dry-run",
        choices=("true", "false"),
        required=True,
        help="'true' logs what would be deleted and deletes nothing",
    )
    args = parser.parse_args(argv)
    if args.days < 1:
        parser.error("--days must be at least 1")
    if args.max_deletions < 0:
        parser.error("--max-deletions must not be negative")
    return run(
        args.repo,
        args.days,
        args.max_deletions,
        args.dry_run == "true",
        datetime.now(UTC),
    )


if __name__ == "__main__":
    sys.exit(main())
