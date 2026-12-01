"""A fleet App token that fails to mint fails the job (FND-4652).

The "Mint fleet App token" steps used to be ``continue-on-error: true``, and
every consumer read ``${{ steps.app-token.outputs.token ||
secrets.ORG_PAT_GITHUB }}``. A broken App credential then degraded silently to
the org-admin PAT: nothing went red, and the PAT could never be revoked because
nobody could tell which runs still depended on it.

These tests pin the fail-closed shape:

* no expression under ``.github/`` combines a minted token with
  ``ORG_PAT_GITHUB``, in either order;
* a ``create-github-app-token`` step may be ``continue-on-error`` only if it is
  on the allowlist below, each entry a soft mint whose consumer is guarded
  without any PAT fallback.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest
import yaml
from _workflows import REPO_ROOT, load_workflow

GITHUB = REPO_ROOT / ".github"

FILES = sorted(
    [*GITHUB.glob("workflows/*.yml"), *GITHUB.glob("workflows/*.yaml")]
    + [*GITHUB.glob("actions/*/action.yml"), *GITHUB.glob("actions/*/action.yaml")]
)

EXPR = re.compile(r"\$\{\{(.*?)\}\}", re.DOTALL)
#: ``a['b']`` / ``a["b"]`` index access, which GitHub expressions accept as an
#: alternative to ``a.b``; normalised to the dotted form before matching.
INDEX = re.compile(r"""\s*\[\s*(['"])([^'"]+)\1\s*\]""")

#: Soft mints that are allowed to stay continue-on-error. None of them falls
#: back to ORG_PAT_GITHUB:
#: * git-deps-token: the scoped private-dependency mint, in
#:   scoped-private-deps-token (and inline in conformance-reusable.yaml). A
#:   failed mint leaves the token empty and the guard after it fails the job,
#:   unless the call passes ``require: "false"``, where the install or image
#:   build that needs it fails visibly instead (FND-4740/4744/4901,
#:   _scoped_mint.py).
#: * stale.yml app-token: falls back to the repo's own GITHUB_TOKEN, a narrower
#:   credential, for a housekeeping job.
#: * tests-reusable.yaml repair-token: the Tests Gate's fail-open sibling-run
#:   repairs, which fall back to the read-only GITHUB_TOKEN; a re-run then
#:   403s into a logged no-op and the gate's verdict is unchanged (FND-5623).
SOFT_MINT_IDS = {"git-deps-token"}
SOFT_MINT_SITES = {("stale.yml", "app-token"), ("tests-reusable.yaml", "repair-token")}


def _steps(doc: dict[str, Any]) -> list[dict[str, Any]]:
    if "jobs" in doc:
        jobs: dict[str, dict[str, Any] | None] = doc["jobs"] or {}
        steps: list[dict[str, Any]] = []
        for job in jobs.values():
            steps.extend((job or {}).get("steps") or [])
        return steps
    runs: dict[str, Any] = doc.get("runs") or {}
    return list(runs.get("steps") or [])


def _normalise(expr: str) -> str:
    """Dotted, whitespace-free form: ``steps['x'].outputs[ 'token' ]`` reads as
    ``steps.x.outputs.token``."""
    return re.sub(r"\s+", "", INDEX.sub(r".\2", expr))


def org_pat_fallbacks(text: str) -> list[str]:
    """Expressions that combine a minted token with ORG_PAT_GITHUB."""
    found: list[str] = []
    for expr in EXPR.findall(text):
        flat = _normalise(expr)
        if ".outputs.token" in flat and "ORG_PAT_GITHUB" in flat:
            found.append(expr.strip())
    return found


def soft_mints(name: str, doc: dict[str, Any]) -> list[str]:
    """Ids of continue-on-error App-token mints not on the allowlist."""
    return [
        str(step.get("id"))
        for step in _steps(doc)
        if "create-github-app-token" in str(step.get("uses", ""))
        and step.get("continue-on-error")
        and step.get("id") not in SOFT_MINT_IDS
        and (name, step.get("id")) not in SOFT_MINT_SITES
    ]


def test_files_found() -> None:
    assert len(FILES) > 20


@pytest.mark.parametrize("path", FILES, ids=lambda p: p.name)
def test_no_org_pat_fallback_for_a_minted_token(path: Path) -> None:
    found = org_pat_fallbacks(path.read_text())
    assert not found, (
        f"{path.name}: a minted App token falls back to ORG_PAT_GITHUB: {found}. "
        "Let the mint fail the job instead (FND-4652)."
    )


@pytest.mark.parametrize("path", FILES, ids=lambda p: p.name)
def test_app_token_mint_is_not_continue_on_error(path: Path) -> None:
    found = soft_mints(path.name, load_workflow(path))
    assert not found, (
        f"{path.name}: App-token mint(s) {found} are continue-on-error, so a "
        "broken App credential is invisible. Drop continue-on-error (FND-4652)."
    )


def test_detects_the_pre_fnd_4652_shape() -> None:
    """Red-green: the shape this change removed is caught by both checks."""
    text = """
jobs:
  j:
    steps:
      - name: Mint fleet App token
        id: app-token
        continue-on-error: true
        uses: actions/create-github-app-token@v3
      - uses: actions/checkout@v7
        with:
          token: ${{ steps.app-token.outputs.token || secrets.ORG_PAT_GITHUB }}
      - run: echo
        env:
          GH_TOKEN: ${{ secrets.ORG_PAT_GITHUB || steps.app-token.outputs.token }}
      - run: echo
        env:
          A: ${{ steps['app-token'].outputs['token'] || secrets.ORG_PAT_GITHUB }}
          B: ${{ steps.app-token.outputs[ "token" ] || secrets['ORG_PAT_GITHUB'] }}
          C: ${{ steps.git-deps-token.outputs.token || '' }}
"""
    assert len(org_pat_fallbacks(text)) == 4
    assert soft_mints("x.yaml", yaml.safe_load(text)) == ["app-token"]


def test_repair_token_stays_soft_and_falls_back_to_github_token() -> None:
    """The Tests Gate's sibling-run repair mint must stay soft (FND-5623).

    The exemption above only permits ``continue-on-error``. A caller without
    FLEET_APP_ID/FLEET_APP_PRIVATE_KEY makes the mint fail, so without the flag
    the required Tests Gate would go red instead of reaching the read-only
    github.token fallback, where a re-run is a logged no-op.
    """
    steps = _steps(
        {
            "jobs": {
                "tests-passed": load_workflow("tests-reusable.yaml")["jobs"][
                    "tests-passed"
                ]
            }
        }
    )
    mints = [s for s in steps if s.get("id") == "repair-token"]
    assert len(mints) == 1, "tests-passed must mint exactly one repair-token"
    assert mints[0].get("continue-on-error") is True, (
        "repair-token must be continue-on-error: a failed mint has to leave the "
        "gate's verdict alone and fall back to github.token"
    )
    readers = [s for s in steps if "steps.repair-token.outputs.token" in str(s)]
    assert len(readers) == 3, "the three sibling-run repairs read repair-token"
    for step in readers:
        env: dict[str, Any] = step.get("env") or {}
        assert env.get("GH_TOKEN") == (
            "${{ steps.repair-token.outputs.token || github.token }}"
        ), f"{step.get('name')}: must fall back to github.token, never the PAT"
        assert step.get("continue-on-error") is True, (
            f"{step.get('name')}: a repair must never fail the gate"
        )
