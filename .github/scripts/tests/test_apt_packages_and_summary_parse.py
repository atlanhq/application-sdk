"""Guards for two FND-110 remediations in the tests-reusable pipeline.

1. ``apt-packages`` input wiring (hive): connectors whose Python deps build a
   native extension (pykerberos → gssapi/gssapi.h) need system headers BEFORE
   the deps action's ``uv sync``; a reusable-workflow caller cannot inject
   steps, so the reusable must carry the install step in every job that syncs
   on the runner (unit, integration, e2e). The wiring is asserted as YAML
   shape, same rationale as test_prepare_tenant_wiring.py: the protected
   behaviour is GitHub Actions' own and cannot be exercised without a runner.
   The package-name check lives in install_apt_packages.py, executed by
   test_install_apt_packages.py; here each job is pinned to call it.

2. Pytest summary extraction (dataplex): a repo that forces ``--color=yes``
   in its own pytest config wraps the summary line in ANSI escapes; the
   composites' anchored grep then matched nothing and, under ``set -e``,
   failed the step after a fully green suite. These tests EXECUTE the
   extraction pipeline exactly as it appears in each action's script, against
   plain, colored, and absent summaries.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest
from _workflows import (
    ACTIONS,
    PREPARE_APP_JOB,
    action_call,
    load_action,
    load_workflow,
    step_named,
    steps,
    tier_jobs,
    triggers,
)

UNIT_ACTION = ACTIONS / "connector-unit-tests" / "action.yaml"
INTEGRATION_ACTION = ACTIONS / "connector-integration-tests" / "action.yaml"

APT_STEP_NAME = "Install system packages (apt-packages)"
# Jobs that run `uv sync` on the RUNNER (the e2e image build is excluded by
# design: the Dockerfile owns its own system deps).
RUNNER_SYNC_JOBS = ["unit", "integration", "e2e"]


@pytest.fixture(scope="module")
def workflow() -> dict:
    return load_workflow("tests-reusable.yaml")


@pytest.fixture(scope="module")
def jobs() -> dict:
    # The tier jobs live in the workflows tests-reusable.yaml calls (FND-4676).
    return tier_jobs()


def test_apt_packages_input_is_declared_and_off_by_default(workflow: dict) -> None:
    inputs = triggers(workflow)["workflow_call"]["inputs"]
    assert "apt-packages" in inputs, "apt-packages input missing from tests-reusable"
    assert inputs["apt-packages"].get("default", "") == "", (
        "apt-packages must default to empty — the step must be a no-op for "
        "every existing caller"
    )


@pytest.mark.parametrize("job_name", RUNNER_SYNC_JOBS)
def test_every_runner_sync_job_installs_before_deps(jobs: dict, job_name: str) -> None:
    """The job hands apt-packages to prepare-app-job, ahead of any deps/composite
    step — a post-sync install would be dead code for the failure it fixes."""
    job = jobs[job_name]
    prepare = action_call(job, PREPARE_APP_JOB)
    assert prepare["with"]["apt-packages"] == "${{ inputs.apt-packages }}"
    sync_idx = [
        i
        for i, s in enumerate(job["steps"])
        if "connector-" in str(s.get("uses", "")) or "sdr-e2e" in str(s.get("uses", ""))
    ]
    assert sync_idx, f"{job_name}: no deps/composite step found to order against"
    assert job["steps"].index(prepare) < min(sync_idx), (
        f"{job_name}: apt step must run before the composite that performs uv sync"
    )


# ---------------------------------------------------------------------------
# apt-packages goes through install_apt_packages.py (FND-4908), in the
# prepare-app-job composite the three tiers share (FND-6176).
# ---------------------------------------------------------------------------


def test_apt_step_is_gated_and_routes_the_value_through_env() -> None:
    """Self-skips on an empty input. docs/standards/ci.md: caller-controlled
    values reach `run:` via env, never by ``${{ }}`` interpolation."""
    step = step_named(load_action(PREPARE_APP_JOB), APT_STEP_NAME)
    assert step["if"] == "inputs.apt-packages != ''"
    assert step["env"] == {"APT_PACKAGES": "${{ inputs.apt-packages }}"}
    assert "inputs." not in step["run"], "the value is interpolated into the shell"


def test_apt_step_runs_the_actions_own_copy_of_the_script() -> None:
    """The step only hands the value to the script, read from this action's
    own checkout (never the app's tree), which resolves to the real file."""
    step = step_named(load_action(PREPARE_APP_JOB), APT_STEP_NAME)
    prefix = "${{ github.action_path }}/"
    assert step["shell"] == "bash", "composite bash runs with -e"
    assert step["run"].strip() == (
        f'python3 "{prefix}../../scripts/install_apt_packages.py" --env APT_PACKAGES'
    )
    resolved = (
        ACTIONS / PREPARE_APP_JOB / "../../scripts/install_apt_packages.py"
    ).resolve()
    assert (
        resolved == (ACTIONS.parent / "scripts" / "install_apt_packages.py").resolve()
    )
    assert resolved.is_file()


def test_apt_runs_before_the_app_checkout() -> None:
    """Nothing the install leaves behind lands in the tree the tests run on."""
    names = [s.get("name") for s in steps(load_action(PREPARE_APP_JOB))]
    assert names.index(APT_STEP_NAME) < names.index("Checkout app")


# ---------------------------------------------------------------------------
# Summary extraction: run the real pipeline lines from each action's script.
# ---------------------------------------------------------------------------

PLAIN = "== 874 passed, 11 warnings in 19.87s ==\n"
COLORED = "\x1b[33m====== \x1b[32m874 passed\x1b[0m\x1b[33m, 11 warnings in 19.87s ======\x1b[0m\n"


def _extraction_lines(action_path: Path, source_file: str) -> str:
    """Pull the ESC=/SUMMARY= pipeline verbatim from the action's run script."""
    scripts = [
        s.get("run", "")
        for s in steps(load_workflow(action_path))
        if "SUMMARY=" in s.get("run", "")
    ]
    assert scripts, f"{action_path.name}: no step extracts SUMMARY"
    script = scripts[0]
    lines = [
        line
        for line in script.splitlines()
        if line.strip().startswith(("ESC=", "SUMMARY="))
    ]
    assert len(lines) == 2, (
        f"{action_path.name}: expected the ESC= and SUMMARY= pipeline lines — "
        "if the extraction was rewritten, update this test to execute the new form"
    )
    assert source_file in lines[1], (
        f"{action_path.name}: SUMMARY line no longer reads {source_file}"
    )
    return "\n".join(lines)


@pytest.mark.parametrize(
    ("action_path", "source_file"),
    [
        (UNIT_ACTION, "/tmp/unit-test-output.txt"),
        (INTEGRATION_ACTION, "results/test-output.txt"),
    ],
    ids=["unit", "integration"],
)
@pytest.mark.parametrize(
    ("content", "expected"),
    [
        (PLAIN, "874 passed, 11 warnings in 19.87s"),
        (COLORED, "874 passed, 11 warnings in 19.87s"),
        ("no summary here\n", "no summary parsed"),
    ],
    ids=["plain", "ansi-colored", "absent"],
)
def test_summary_extraction_survives_color_and_absence(
    tmp_path: Path, action_path: Path, source_file: str, content: str, expected: str
) -> None:
    pipeline = _extraction_lines(action_path, source_file)
    out_file = tmp_path / Path(source_file).name
    out_file.write_text(content)
    script = (
        "set -euo pipefail\n"
        + pipeline.replace(source_file, str(out_file))
        + '\necho "PARSED=${SUMMARY:-no summary parsed}"\n'
    )
    proc = subprocess.run(
        ["bash", "-c", script], capture_output=True, text=True, timeout=30
    )
    assert proc.returncode == 0, (
        f"extraction pipeline failed under set -e (the dataplex regression):\n"
        f"stderr: {proc.stderr}"
    )
    match = re.search(r"^PARSED=(.*)$", proc.stdout, re.M)
    assert match and match.group(1) == expected, proc.stdout
