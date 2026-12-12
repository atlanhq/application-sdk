"""Decide whether a Conformance run's SARIF is still the branch's newest.

``conformance-upload-sarif.yaml`` uploads the SARIF of each completed
Conformance run on main. Its concurrency group keeps two uploads from
overlapping, but a group does not order them: an upload for an older
commit that joins the group late can run after a newer commit's upload
and leave stale SARIF in the Security tab. So before uploading, this
script asks whether the run's ``head_sha`` is still the tip of its
branch. If a newer commit has landed, that commit's own Conformance run
will upload, and this one is skipped. Because the check runs inside the
group, no other upload can land between it and the upload it gates.

Reads ``GITHUB_REPOSITORY``, ``HEAD_BRANCH`` and ``HEAD_SHA`` (and
``GH_TOKEN``, consumed by ``gh``), then appends ``current=true`` or
``current=false`` to the file named by ``GITHUB_OUTPUT``.

- **Always exits 0.** Code scanning marks a tool as "reporting errors"
  whenever the workflow uploading its SARIF fails, so this check must
  never fail that workflow.
- **Fails closed, but never silently.** If the branch tip cannot be
  read, the result is ``current=false`` with a ``::notice::`` naming the
  failure. Skipping one upload leaves the previous baseline in place
  until the next push uploads; uploading blind could leave a stale one.
"""

from __future__ import annotations

import os
import subprocess
import sys
from urllib.parse import quote


def branch_tip(repo: str, branch: str) -> tuple[str, str]:
    """Return ``(sha, error)`` for the tip of *branch* in *repo*.

    ``error`` is empty on success; otherwise ``sha`` is empty and
    ``error`` says why the GitHub API could not be read.
    """
    endpoint = f"repos/{repo}/commits/{quote(branch, safe='')}"
    try:
        proc = subprocess.run(
            ["gh", "api", endpoint, "--jq", ".sha"],
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError as exc:
        return "", f"could not run `gh api {endpoint}`: {exc}"

    if proc.returncode != 0:
        lines = proc.stderr.strip().splitlines()
        detail = lines[0] if lines else f"exit status {proc.returncode}"
        return "", f"`gh api {endpoint}` failed: {detail}"

    sha = proc.stdout.strip()
    if not sha:
        return "", f"`gh api {endpoint}` returned no sha"
    return sha, ""


def emit(message: str) -> None:
    """Write one line to stdout, where Actions reads workflow commands."""
    print(message)


def record(current: bool) -> None:
    """Append ``current=`` to ``GITHUB_OUTPUT``, or print it outside Actions."""
    line = f"current={'true' if current else 'false'}"
    path = os.environ.get("GITHUB_OUTPUT", "")
    if not path:
        emit(line)
        return
    with open(path, "a", encoding="utf-8") as handle:
        handle.write(f"{line}\n")


def main() -> int:
    """Resolve whether the run is current, record it, and return 0."""
    repo = os.environ.get("GITHUB_REPOSITORY", "")
    branch = os.environ.get("HEAD_BRANCH", "")
    head_sha = os.environ.get("HEAD_SHA", "")

    missing = [
        name
        for name, value in (
            ("GITHUB_REPOSITORY", repo),
            ("HEAD_BRANCH", branch),
            ("HEAD_SHA", head_sha),
        )
        if not value
    ]
    if missing:
        tip, error = "", f"{', '.join(missing)} unset"
    else:
        tip, error = branch_tip(repo, branch)

    if error:
        emit(
            f"::notice::Could not read the tip of {branch or 'the branch'} "
            f"({error}). Skipping SARIF upload; the next push uploads.",
        )
        record(False)
        return 0

    current = tip == head_sha
    if not current:
        emit(
            f"::notice::{head_sha} is no longer the tip of {branch} "
            f"(now {tip}). Skipping SARIF upload: the newer commit's "
            f"Conformance run uploads instead.",
        )
    record(current)
    return 0


if __name__ == "__main__":
    sys.exit(main())
