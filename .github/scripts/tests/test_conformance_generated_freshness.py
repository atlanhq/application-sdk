"""The generated-artifact freshness check inside the Conformance Gate (FND-5574).

The standalone generated-freshness.yaml check runs only on PRs matching its
``paths:`` filter, so requiring it in a ruleset would leave every other PR
waiting on a check that never reports. Freshness blocks merge instead by
running inside ``suite / Conformance Gate``, which every fleet ruleset already
requires and which runs on every PR. These tests pin what that relies on:

* it fires on exactly the PRs the standalone check fires on: a ``freshness``
  filter whose globs are the bootstrap shim's ``paths:``, read from the
  template rather than restated;
* it runs only on a pull request (the real event, not the caller's declared
  ``event_name``), only when that filter matched, and only while the caller
  has not opted out with ``check-freshness: false``. It is skipped, and so
  passes, on every other PR;
* it is a real gate: no ``continue-on-error``, and ``exit-zero`` (the soft mode
  most callers render for conformance findings) does not reach it;
* it checks the PR head, not the merge commit, in its own directory, with the
  driver from this workflow's own commit and the SDK's pkl pin, after every
  series and the ledger guard, so its regenerated files are never scanned;
* its outcome is in the job summary.
"""

from __future__ import annotations

import itertools
from typing import Any

import pytest
import yaml
from _conformance_series import filters, load_workflow, series, suite_job
from _gha_expr import evaluate
from _workflows import REPO_ROOT, triggers

Doc = dict[str, Any]

SHIM = (
    REPO_ROOT
    / "packages/conformance/conformance/bootstrap/templates/generated-freshness.yaml"
)

FILTER = "freshness"
DRIVER_STEP_ID = "freshness"
WORKDIR = ".freshness-head"
DRIVER_DIR = ".freshness-driver"


@pytest.fixture(scope="module")
def job() -> Doc:
    return suite_job(load_workflow())


def _freshness_steps(job: Doc) -> list[Doc]:
    return [s for s in job["steps"] if str(s.get("name", "")).startswith("Freshness")]


def _step_by_id(job: Doc, step_id: str) -> Doc:
    matches = [s for s in job["steps"] if s.get("id") == step_id]
    assert len(matches) == 1, f"expected one step with id {step_id!r}"
    return matches[0]


def _contexts(
    *, event: str, event_input: str, matched: str, check: bool, exit_zero: bool
) -> Doc:
    return {
        "github": {"event_name": event},
        "inputs": {
            "event_name": event_input,
            "check-freshness": check,
            "exit-zero": exit_zero,
            "force-all": False,
        },
        "steps": {"changes": {"outputs": {FILTER: matched}}},
    }


def test_freshness_filter_matches_the_shim(job: Doc) -> None:
    """Same PRs as the standalone check: one glob list, the shim's paths."""
    shim_paths = triggers(yaml.safe_load(SHIM.read_text(encoding="utf-8")))[
        "pull_request"
    ]["paths"]
    globs = filters(job)[FILTER]
    assert len(globs) == 1, "keep the filter as one picomatch alternative list"
    glob = globs[0]
    assert glob.startswith("{") and glob.endswith("}"), glob
    assert sorted(glob[1:-1].split(",")) == sorted(shim_paths)


def test_every_freshness_step_shares_one_gate(job: Doc) -> None:
    steps = _freshness_steps(job)
    assert len(steps) == 4, [s.get("name") for s in steps]
    gates = {" ".join(str(s["if"]).split()) for s in steps}
    assert len(gates) == 1, f"freshness steps disagree on when to run: {gates}"


@pytest.mark.parametrize(
    ("event", "event_input", "matched", "check", "exit_zero"),
    list(
        itertools.product(
            ("pull_request", "merge_group", "push", "schedule", "workflow_dispatch"),
            ("pull_request", "merge_group", "push", ""),
            ("true", "false", ""),
            (True, False),
            (True, False),
        )
    ),
)
def test_runs_only_on_a_matching_pull_request(
    job: Doc, event: str, event_input: str, matched: str, check: bool, exit_zero: bool
) -> None:
    """Only the real event decides; `exit-zero` never switches it off."""
    expected = event == "pull_request" and matched == "true" and check
    contexts = _contexts(
        event=event,
        event_input=event_input,
        matched=matched,
        check=check,
        exit_zero=exit_zero,
    )
    for step in _freshness_steps(job):
        assert evaluate(step["if"], contexts) is expected, step["name"]


def test_is_a_real_gate(job: Doc) -> None:
    for step in _freshness_steps(job):
        assert "continue-on-error" not in step, step["name"]
        assert "exit-zero" not in str(step.get("if", "")), step["name"]
        assert "exit-zero" not in str(step.get("run", "")), step["name"]


def test_checks_the_pr_head_in_its_own_directory(job: Doc) -> None:
    checkout = next(
        s for s in _freshness_steps(job) if s["with"].get("path") == WORKDIR
    )
    assert checkout["uses"].startswith("actions/checkout@")
    assert checkout["with"]["ref"] == "${{ github.event.pull_request.head.sha }}"
    assert checkout["with"].get("persist-credentials") is False
    driver = _step_by_id(job, DRIVER_STEP_ID)
    assert driver["working-directory"] == WORKDIR
    assert "check_generated_freshness.py" in driver["run"]
    assert "--contract-dir contract" in driver["run"]
    assert f"{DRIVER_DIR}/.github/scripts/" in driver["run"]


def test_driver_and_pkl_come_from_the_sdk(job: Doc) -> None:
    """A relative ref would resolve against the consumer's workspace."""
    fetch = next(
        s for s in _freshness_steps(job) if s["with"].get("path") == DRIVER_DIR
    )
    assert fetch["with"]["repository"] == "atlanhq/application-sdk"
    assert fetch["with"]["ref"] == "${{ job.workflow_sha }}"
    install = next(
        s for s in _freshness_steps(job) if "install-pkl" in str(s.get("uses"))
    )
    assert install["uses"] == "atlanhq/application-sdk/.github/actions/install-pkl@main"
    assert "with" not in install, "keep the SDK pkl pin (install-pkl's default)"


def test_runs_after_every_series_and_the_ledger_guard(job: Doc) -> None:
    steps = job["steps"]
    first = min(steps.index(s) for s in _freshness_steps(job))
    for entry in series(job):
        assert steps.index(entry.detect) < first, f"{entry.letter} runs after freshness"
    for step_id in ("ledger-published", "ledger-ref"):
        assert steps.index(_step_by_id(job, step_id)) < first, step_id


def test_outcome_is_in_the_summary(job: Doc) -> None:
    summary = next(
        s for s in job["steps"] if s.get("name") == "Summarise series results"
    )
    assert summary["env"]["FRESHNESS_OUTCOME"] == "${{ steps.freshness.outcome }}"
    assert "FRESHNESS_OUTCOME" in summary["run"]
    steps = job["steps"]
    assert steps.index(_step_by_id(job, DRIVER_STEP_ID)) < steps.index(summary)


def test_opt_out_defaults_to_enforcing() -> None:
    inputs = triggers(load_workflow())["workflow_call"]["inputs"]
    assert inputs["check-freshness"]["type"] == "boolean"
    assert inputs["check-freshness"]["default"] is True
