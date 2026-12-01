"""Every read of ORG_PAT_GITHUB under ``.github/`` is a reviewed call site
(FND-5623).

``ORG_PAT_GITHUB`` is the ``atlan-ci`` account's token, scoped far wider than
any one run needs. The reusable workflows forward it into every consumer app's runs,
and its hourly rate limit is shared by the whole fleet, so each read costs both
privilege and fleet-wide API budget. FND-5623 moved every read that the run's
own ``github.token`` or a scoped fleet App token can serve off the PAT; what is
left is pinned here, one entry per step, with the reason it still needs the
PAT. A new read fails this test until a reviewer accepts its reason, and a
removed one fails :func:`test_allowlist_is_not_stale` until it is dropped.

Only real reads count: a ``secrets.ORG_PAT_GITHUB`` (or ``secrets['...']``)
reference inside a ``${{ }}`` expression. A ``workflow_call`` secret
declaration, a comment or prose in an error message is not a read.

Keys are ``(file, job, step)``, where ``step`` is the step's ``id``, else its
``name``, else its ``uses``.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import cast

import pytest
import yaml
from _workflows import REPO_ROOT

GITHUB = REPO_ROOT / ".github"

FILES = sorted(
    [*GITHUB.glob("workflows/*.yml"), *GITHUB.glob("workflows/*.yaml")]
    + [*GITHUB.glob("actions/*/action.yml"), *GITHUB.glob("actions/*/action.yaml")]
)

EXPR = re.compile(r"\$\{\{(.*?)\}\}", re.DOTALL)
PAT_READ = re.compile(
    r"""secrets\s*(?:\.\s*ORG_PAT_GITHUB\b|\[\s*['"]ORG_PAT_GITHUB['"]\s*\])"""
)

Key = tuple[str, str, str]

#: GHCR: the packages are org-level, several of them published with the PAT.
#: ``github.token`` reaches only packages that grant the calling repo access,
#: and the fleet App holds only repo-level Packages permission.
GHCR = "GHCR: org-level packages neither github.token nor the fleet App can reach"
#: Approvals: the review must come from atlan-ci, the CODEOWNER whose approval
#: satisfies branch protection. GitHub Apps cannot be code owners.
APPROVE = "approval as atlan-ci, the CODEOWNER; a GitHub App cannot be one"

ALLOWED: dict[Key, str] = {
    ("build-and-publish-app.yaml", "prepare", "base_redirect"): GHCR,
    ("build-and-publish-app.yaml", "prepare", "candidate_lookup"): GHCR,
    ("build-and-publish-app.yaml", "build", "Log in to GHCR"): GHCR,
    ("build-and-publish-app.yaml", "merge", "Log in to GHCR"): GHCR,
    (
        "build-and-publish-app.yaml",
        "merge",
        "Promote the scanned release candidate",
    ): GHCR,
    ("build-and-publish-app.yaml", "merge", "pin"): GHCR,
    (
        "build-and-publish-app.yaml",
        "merge",
        "Restore GHCR auth (setup-crane clobbers it with GITHUB_TOKEN)",
    ): GHCR,
    ("build-and-scan.yaml", "build", "Log in to GHCR"): GHCR,
    (
        "build-and-scan.yaml",
        "security-gate",
        "Mark the scanned release candidate",
    ): GHCR,
    ("e2e-tenant-install.yaml", "install", "Log in to GHCR"): GHCR,
    ("e2e-tests-reusable.yaml", "build-e2e-image", "build"): GHCR,
    ("e2e-tests-reusable.yaml", "merge-e2e-image", "Log in to GHCR"): GHCR,
    ("e2e-tests-reusable.yaml", "build-host-image", "Log in to GHCR"): GHCR,
    ("e2e-tests-reusable.yaml", "merge-host-image", "Log in to GHCR"): GHCR,
    (
        "e2e-tests-reusable.yaml",
        "e2e",
        "atlanhq/application-sdk/.github/actions/sdr-e2e@main",
    ): GHCR,
    ("harbor-release.yaml", "build", "Log in to GitHub Container Registry"): GHCR,
    ("harbor-release.yaml", "merge", "Log in to GitHub Container Registry"): GHCR,
    (
        "pull_request.yaml",
        "build-sdk-base-image",
        "Log in to GitHub Container Registry",
    ): GHCR,
    (
        "pull_request.yaml",
        "merge-sdk-base-image",
        "Log in to GitHub Container Registry",
    ): GHCR,
    (
        "check-dapr-version.yaml",
        "sync",
        "Approve as atlan-ci and add to merge queue",
    ): APPROVE,
    ("lens.yml", "review", "Approve as code owner (ready to merge only)"): APPROVE,
    (
        "renovate-auto-approve-reusable.yml",
        "renovate-auto-approve",
        "Auto-approve if Renovate dep-only PR and all required checks are green",
    ): APPROVE,
    ("review-approval-reconcile.yml", "reconcile", "Reconcile lost approvals"): APPROVE,
    ("vuln-auto-merge.yml", "auto-merge", "Evaluate + approve + auto-merge"): APPROVE,
}


def _mapping(node: object) -> dict[str, object]:
    return cast("dict[str, object]", node) if isinstance(node, dict) else {}


def _items(node: object) -> list[object]:
    return cast("list[object]", node) if isinstance(node, list) else []


def _reads_pat(node: object) -> bool:
    """True when ``node`` holds a ``${{ }}`` expression that reads the PAT."""
    if isinstance(node, str):
        return any(PAT_READ.search(m) for m in EXPR.findall(node))
    if isinstance(node, dict):
        return any(_reads_pat(v) for v in _mapping(node).values())
    return any(_reads_pat(v) for v in _items(node))


def _step_label(step: dict[str, object]) -> str:
    return str(step.get("id") or step.get("name") or step.get("uses"))


def pat_reads(path: Path) -> list[Key]:
    """Every ``(file, job, step)`` in ``path`` that reads ORG_PAT_GITHUB.

    Every part of the file is scanned, so no read can hide outside a step. A
    read in a job's own fields (``env``, ``with``, a reusable call's
    ``secrets``, ``container``, ...) is keyed with the step ``<job>``; one
    anywhere outside ``jobs`` (workflow-level ``env``, a composite action's
    ``runs.env``, ...) with the job and step ``<workflow>``.
    """
    doc = _mapping(yaml.safe_load(path.read_text(encoding="utf-8")))
    if "jobs" in doc:
        jobs = {str(k): _mapping(v) for k, v in _mapping(doc["jobs"]).items()}
        outside = {k: v for k, v in doc.items() if k != "jobs"}
    else:
        runs = _mapping(doc.get("runs"))
        jobs = {"(composite)": {"steps": runs.get("steps")}}
        outside = {k: v for k, v in doc.items() if k != "runs"}
        outside["runs"] = {k: v for k, v in runs.items() if k != "steps"}
    found: list[Key] = []
    if _reads_pat(outside):
        found.append((path.name, "<workflow>", "<workflow>"))
    for job_id, job in jobs.items():
        if _reads_pat({k: v for k, v in job.items() if k != "steps"}):
            found.append((path.name, job_id, "<job>"))
        found.extend(
            (path.name, job_id, _step_label(_mapping(step)))
            for step in _items(job.get("steps"))
            if _reads_pat(step)
        )
    return found


def _all_reads() -> list[Key]:
    return [key for path in FILES for key in pat_reads(path)]


def test_reads_found() -> None:
    assert _all_reads(), "the scan found no ORG_PAT_GITHUB read; the walker is broken"


@pytest.mark.parametrize("key", _all_reads(), ids=lambda k: "/".join(k))
def test_every_pat_read_is_allowlisted(key: Key) -> None:
    assert key in ALLOWED, (
        f"{key} reads ORG_PAT_GITHUB, the broadly scoped atlan-ci token. Use the run's "
        "github.token with an explicit `permissions:` block, or a fleet App token "
        "scoped with `repositories` and `permission-*` (see "
        "test_app_token_scoping.py). If neither can do it, add the step to ALLOWED "
        "with the reason, and comment the call site naming the API that needs the "
        "PAT (FND-5623)."
    )


def test_allowlist_is_not_stale() -> None:
    stale = set(ALLOWED) - set(_all_reads())
    assert not stale, (
        f"no longer read ORG_PAT_GITHUB; drop from ALLOWED: {sorted(stale)}"
    )


def test_every_kept_read_is_commented_at_the_call_site() -> None:
    """Each line that reads the PAT has a comment in the lines just above it
    that names the PAT, so a reader sees why without opening this test."""
    missing: list[str] = []
    for path in FILES:
        lines = path.read_text(encoding="utf-8").splitlines()
        for i, line in enumerate(lines):
            code = line.split("#", 1)[0]
            if not any(PAT_READ.search(m) for m in EXPR.findall(code)):
                continue
            window = lines[max(0, i - 12) : i]
            if not any(
                ln.lstrip().startswith("#") and ("PAT" in ln or "atlan-ci" in ln)
                for ln in window
            ):
                missing.append(f"{path.name}:{i + 1}")
    assert not missing, (
        "ORG_PAT_GITHUB reads without a call-site comment saying why the PAT is "
        f"needed: {missing}"
    )


def test_detects_reads_and_ignores_declarations(tmp_path: Path) -> None:
    wf = tmp_path / "wf.yaml"
    wf.write_text(
        """
on:
  workflow_call:
    secrets:
      ORG_PAT_GITHUB:
        required: false
jobs:
  a:
    steps:
      - name: dotted
        env:
          T: ${{ secrets.ORG_PAT_GITHUB || github.token }}
      - id: indexed
        with:
          token: ${{ secrets['ORG_PAT_GITHUB'] }}
      - name: prose only
        run: echo "ORG_PAT_GITHUB is unset"
      - name: own token
        env:
          T: ${{ github.token }}
  b:
    uses: ./.github/workflows/x.yaml
    secrets:
      ORG_PAT_GITHUB: ${{ secrets.ORG_PAT_GITHUB }}
""",
        encoding="utf-8",
    )
    assert pat_reads(wf) == [
        ("wf.yaml", "a", "dotted"),
        ("wf.yaml", "a", "indexed"),
        ("wf.yaml", "b", "<job>"),
    ]


def test_detects_reads_outside_jobs_and_steps(tmp_path: Path) -> None:
    """A workflow-level ``env``, a job's non-step field and a composite's
    ``runs.env`` are reads too; none may slip past the allowlist."""
    wf = tmp_path / "wf.yaml"
    wf.write_text(
        """
on: push
env:
  ORG_PAT: ${{ secrets.ORG_PAT_GITHUB }}
jobs:
  a:
    container:
      image: ghcr.io/x/y
      credentials:
        password: ${{ secrets.ORG_PAT_GITHUB }}
    steps:
      - name: own token
        env:
          T: ${{ github.token }}
""",
        encoding="utf-8",
    )
    assert pat_reads(wf) == [
        ("wf.yaml", "<workflow>", "<workflow>"),
        ("wf.yaml", "a", "<job>"),
    ]
    action = tmp_path / "action.yaml"
    action.write_text(
        """
runs:
  using: composite
  env:
    T: ${{ secrets['ORG_PAT_GITHUB'] }}
  steps:
    - name: s
      shell: bash
      run: echo
""",
        encoding="utf-8",
    )
    assert pat_reads(action) == [("action.yaml", "<workflow>", "<workflow>")]
