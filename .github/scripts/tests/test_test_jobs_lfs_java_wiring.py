"""Guards for the opt-in ``test-lfs`` and ``java-version`` inputs of tests-reusable.

Apps whose unit or integration tests load an LFS-tracked jar and start a JVM
(a vendored SQL parser) need both in the Unit and Integration jobs. Both must
be off by default so every existing caller runs exactly as before, and
``test-lfs`` must stay separate from ``lfs``, which only reaches the e2e image
build. Asserted as YAML shape: the behaviour is GitHub Actions' own and cannot
run without a runner.
"""

from __future__ import annotations

from typing import Any

import pytest
from _workflows import (
    ACTIONS,
    PREPARE_APP_JOB,
    action_call,
    load_action,
    load_workflow,
    step_named,
    steps,
    tier_job,
    triggers,
)

JAVA_STEP_NAME = "Set up Java (java-version)"
# job -> the composite it runs the tests through
TEST_JOBS = {
    "unit": "connector-unit-tests",
    "integration": "connector-integration-tests",
}


@pytest.fixture(scope="module")
def workflow() -> dict[Any, Any]:
    return load_workflow("tests-reusable.yaml")


def test_inputs_are_declared_and_off_by_default(workflow: dict[Any, Any]) -> None:
    inputs = triggers(workflow)["workflow_call"]["inputs"]
    assert inputs["test-lfs"]["type"] == "boolean"
    assert inputs["test-lfs"]["default"] is False
    assert inputs["java-version"]["type"] == "string"
    assert inputs["java-version"]["default"] == ""


def _composite_step(job: dict[str, Any], action: str) -> dict[str, Any]:
    steps = [s for s in job["steps"] if f"/actions/{action}@" in s.get("uses", "")]
    assert len(steps) == 1, f"expected one {action} step"
    return steps[0]


@pytest.mark.parametrize("job_name,action", TEST_JOBS.items())
def test_test_jobs_forward_test_lfs_not_lfs(
    workflow: dict[str, Any],
    job_name: str,
    action: str,
) -> None:
    step = _composite_step(tier_job(job_name), action)
    assert step["with"]["lfs"] == "${{ inputs.test-lfs }}", (
        f"{job_name}: the test checkout must follow test-lfs; `lfs` is the e2e "
        "image build's and existing callers already set it"
    )


@pytest.mark.parametrize("job_name,action", TEST_JOBS.items())
def test_java_is_set_up_only_on_opt_in_and_before_the_tests(
    workflow: dict[str, Any],
    job_name: str,
    action: str,
) -> None:
    # Through prepare-app-job (FND-6176), whose Java step is pinned below.
    test_job = tier_job(job_name)
    prepare = action_call(test_job, PREPARE_APP_JOB)
    assert prepare["with"]["java-version"] == "${{ inputs.java-version }}"
    assert test_job["steps"].index(prepare) < test_job["steps"].index(
        _composite_step(test_job, action)
    ), f"{job_name}: Java must be on PATH before the tests run"


def test_prepare_app_job_sets_up_java_only_on_opt_in() -> None:
    spec = load_action(PREPARE_APP_JOB)
    assert spec["inputs"]["java-version"]["default"] == ""
    step = step_named(spec, JAVA_STEP_NAME)
    assert step["if"] == "inputs.java-version != ''"
    assert step["uses"].startswith("actions/setup-java@")
    sha = step["uses"].split("@", 1)[1].split()[0]
    assert len(sha) == 40, "setup-java must be pinned by full commit SHA"
    assert step["with"] == {
        "distribution": "temurin",
        "java-version": "${{ inputs.java-version }}",
    }


def test_e2e_sets_up_no_java() -> None:
    """e2e runs the app in its image, whose Dockerfile owns its JDK, and
    tests-reusable.yaml forwards java-version to unit and integration only.
    Pinned so the difference stays a decision, not drift."""
    prepare = action_call(tier_job("e2e"), PREPARE_APP_JOB)
    assert "java-version" not in prepare["with"]


@pytest.mark.parametrize("action", TEST_JOBS.values())
def test_composites_pass_lfs_to_setup_deps_default_off(action: str) -> None:
    meta = load_workflow(ACTIONS / action / "action.yaml")
    assert meta["inputs"]["lfs"]["default"] == "false"
    deps = [s for s in steps(meta) if "/actions/setup-deps@" in s.get("uses", "")]
    assert len(deps) == 1
    assert deps[0]["with"]["lfs"] == "${{ inputs.lfs }}"


def test_setup_deps_checks_out_lfs_only_on_opt_in() -> None:
    meta = load_workflow(ACTIONS / "setup-deps" / "action.yaml")
    assert meta["inputs"]["lfs"]["default"] == "false"
    checkouts = [
        s for s in steps(meta) if str(s.get("uses", "")).startswith("actions/checkout@")
    ]
    by_if = {s["if"]: s for s in checkouts}
    # `checkout: "false"` (FND-4900) skips only the plain checkout; the LFS one
    # always runs on opt-in, so it is still exactly one checkout per lfs value
    # whenever setup-deps checks out at all.
    plain_if = "inputs.checkout != 'false' && inputs.lfs != 'true'"
    assert set(by_if) == {plain_if, "inputs.lfs == 'true'"}, (
        "exactly one checkout must run for any lfs value"
    )

    default = by_if[plain_if]
    assert default["with"] == {"fetch-depth": 1, "persist-credentials": False}, (
        "default checkout must not change beyond not persisting the token"
    )
    assert "env" not in default, "default checkout must keep the job's smudge skip"

    opt_in = by_if["inputs.lfs == 'true'"]
    assert opt_in["with"] == {
        "fetch-depth": 1,
        "lfs": True,
        "persist-credentials": False,
    }
    # Without this, a job-level GIT_LFS_SKIP_SMUDGE=1 (git-lfs-skip-smudge)
    # leaves pointers in the tree even though checkout fetched the objects.
    assert opt_in["env"] == {"GIT_LFS_SKIP_SMUDGE": "0"}


MATERIALISE_STEP_NAME = "Materialise LFS files"


def test_setup_deps_materialises_lfs_files_after_the_opt_in_checkout() -> None:
    # An earlier checkout of the same commit with the smudge skipped (the
    # private-git-deps "Checkout app" step) leaves pointers that the opt-in
    # checkout does not rewrite; `git lfs checkout` writes the real files.
    setup_deps = load_workflow(ACTIONS / "setup-deps" / "action.yaml")
    setup_steps = steps(setup_deps)
    step = step_named(setup_deps, MATERIALISE_STEP_NAME)
    assert step["if"] == "inputs.lfs == 'true'", "default path must not run it"
    assert step["shell"] == "bash"
    # `git lfs checkout` exits 0 when an object is missing; fsck fails closed.
    assert step["run"].splitlines() == [
        "git lfs checkout",
        "git lfs fsck --objects HEAD",
    ]
    # A job-level GIT_LFS_SKIP_SMUDGE=1 must not turn it into a no-op.
    assert step["env"] == {"GIT_LFS_SKIP_SMUDGE": "0"}

    opt_in = next(
        s
        for s in setup_steps
        if str(s.get("uses", "")).startswith("actions/checkout@")
        and s.get("if") == "inputs.lfs == 'true'"
    )
    assert setup_steps.index(step) == setup_steps.index(opt_in) + 1, (
        "must run right after the opt-in checkout, before anything reads the tree"
    )
    # No other step is gated on the opt-in.
    lfs_guarded = [s for s in setup_steps if s.get("if") == "inputs.lfs == 'true'"]
    assert lfs_guarded == [opt_in, step]
