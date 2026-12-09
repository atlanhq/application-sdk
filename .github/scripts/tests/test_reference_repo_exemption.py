"""Pin the reference-repo exemption to its fixed set of sites (FND-6094).

atlanhq/atlan-app-template is a reference repo, not a deployable app. The
shared workflows skip live-tenant e2e and marketplace publish / deployment for
it, matched on its GitHub repository ID. That ID is an allowlist of one, and
this test is what stops it growing: it fails when the ID appears anywhere in
the repo outside the expected ``if:`` conditions (and their comments), when a
site loses its condition, or when a site matches the ID any other way.
"""

from __future__ import annotations

import re
import subprocess

from _workflows import REPO_ROOT, Doc, job, load_workflow, step_named

TEMPLATE_REPO_ID = "1171587589"
CONDITION = f"github.repository_id != '{TEMPLATE_REPO_ID}'"

#: (workflow, job, step name or None for the job's own ``if:``).
SITES: tuple[tuple[str, str, str | None], ...] = (
    ("tests-reusable.yaml", "discover-e2e", None),
    ("tests-reusable.yaml", "scorecard", "Read the tenant matrix's cloud keys"),
    (
        "tests-reusable.yaml",
        "scorecard",
        "Resolve the clouds this repo is configured for",
    ),
    (
        "tests-reusable.yaml",
        "tests-passed",
        "Hold the gate to the e2e verdict on this commit",
    ),
    ("build-and-publish-app.yaml", "app-deployment-dispatcher", None),
    ("build-and-publish-app.yaml", "publish", None),
)

ALLOWED_FILES = frozenset(
    {
        ".github/workflows/tests-reusable.yaml",
        ".github/workflows/build-and-publish-app.yaml",
        ".github/scripts/tests/test_reference_repo_exemption.py",
    }
)


def _site_if(workflow: str, job_name: str, step: str | None) -> str:
    target: Doc = job(load_workflow(workflow), job_name)
    if step is not None:
        target = step_named(target, step)
    condition = target.get("if")
    assert isinstance(condition, str), f"{workflow}:{job_name}:{step} has no if:"
    return condition


def _files_mentioning_id() -> set[str]:
    out = subprocess.run(
        ["git", "grep", "-l", TEMPLATE_REPO_ID],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    # 1 = no match; anything above is a real git error.
    assert out.returncode in (0, 1), out.stderr
    return set(out.stdout.split())


def test_every_site_carries_the_condition() -> None:
    for workflow, job_name, step in SITES:
        assert CONDITION in _site_if(workflow, job_name, step), (
            f"{workflow}:{job_name}:{step} lost `{CONDITION}`"
        )


def test_the_id_appears_in_no_other_file() -> None:
    unexpected = _files_mentioning_id() - ALLOWED_FILES
    assert not unexpected, (
        f"repo ID {TEMPLATE_REPO_ID} (atlan-app-template) appears in "
        f"{sorted(unexpected)}. The reference-repo exemption is an allowlist of "
        "fixed sites; widening it needs a decision, then an update to SITES here."
    )


def test_the_id_appears_at_no_other_site_in_the_workflows() -> None:
    # Every non-comment line naming the ID must be the exact condition, and the
    # count must match SITES: a new `if:`, a `run:` or an `env:` that names the
    # ID fails here, as does a condition written another way.
    expected = {wf: 0 for wf, _, _ in SITES}
    for workflow, _, _ in SITES:
        expected[workflow] += 1
    for workflow, count in expected.items():
        text = (REPO_ROOT / ".github" / "workflows" / workflow).read_text(
            encoding="utf-8"
        )
        code_lines = [
            line
            for line in text.splitlines()
            if TEMPLATE_REPO_ID in line and not line.lstrip().startswith("#")
        ]
        assert len(code_lines) == count, (
            f"{workflow}: expected {count} uses of the ID, found "
            f"{len(code_lines)}: {code_lines}"
        )
        for line in code_lines:
            assert len(re.findall(TEMPLATE_REPO_ID, line)) == 1, line
            assert CONDITION in line, f"{workflow}: not the exact condition: {line}"
