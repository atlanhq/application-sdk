"""The generated-artifact freshness check inside the Conformance Gate (FND-6585).

The standalone generated-freshness.yaml check runs only on PRs matching its
``paths:`` filter, so requiring it in a ruleset would leave every other PR
waiting on a check that never reports. Freshness blocks merge instead by running
inside ``suite / Conformance Gate``, which the fleet rulesets already require.
These tests pin what that relies on:

* it runs when the standalone check would (one glob list, the shim's ``paths:``),
  and on push and force-all like every series;
* it is a real gate: no ``continue-on-error``, and ``exit-zero``, the soft mode
  most callers render, does not reach it;
* a repo without a Pkl contract runs none of it;
* it regenerates outside the workspace, from the checked-out commit, with the
  driver from this workflow's own commit and the SDK's pkl pin;
* the standalone check looks at the same commit, so the two agree.
"""

from __future__ import annotations

import itertools
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
from _conformance_series import filters, load_workflow, series, suite_job
from _gha_expr import evaluate
from _workflows import REPO_ROOT, job, steps, triggers
from _workflows import load_workflow as load

Doc = dict[str, Any]

SHIM = (
    REPO_ROOT
    / "packages/conformance/conformance/bootstrap/templates/generated-freshness.yaml"
)
FILTER = "freshness"
HAS_CONTRACT = "hashFiles('contract/app.pkl', 'contract/PklProject') != ''"


@pytest.fixture(scope="module")
def suite() -> Doc:
    return suite_job(load_workflow())


def _freshness_steps(suite: Doc) -> list[Doc]:
    found = [
        s for s in suite["steps"] if str(s.get("name", "")).startswith("Freshness ·")
    ]
    assert len(found) == 3, [s.get("name") for s in found]
    return found


def _check(suite: Doc) -> Doc:
    (found,) = [s for s in suite["steps"] if s.get("id") == "freshness"]
    return found


def test_filter_matches_the_standalone_check(suite: Doc) -> None:
    shim_paths = triggers(load(SHIM))["pull_request"]["paths"]
    (glob,) = filters(suite)[FILTER]
    assert glob.startswith("{") and glob.endswith("}"), glob
    assert sorted(glob[1:-1].split(",")) == sorted(shim_paths)


@pytest.mark.parametrize(
    ("event", "matched", "force_all"),
    list(
        itertools.product(
            ("pull_request", "merge_group", "push", "workflow_dispatch"),
            ("true", "false", ""),
            (False, True),
        )
    ),
)
def test_runs_when_a_series_would(
    suite: Doc, event: str, matched: str, force_all: bool
) -> None:
    """Its own filter, push or force-all: a merge-queue entry included. The
    evaluator does not model ``hashFiles``, so that term is asserted and cut."""
    contexts = {
        "inputs": {"event_name": event, "force-all": force_all},
        "steps": {"changes": {"outputs": {FILTER: matched}}},
    }
    expected = matched == "true" or event == "push" or force_all
    for step in _freshness_steps(suite):
        gate = " ".join(step["if"].split())
        assert f"&& {HAS_CONTRACT}" in gate, step["name"]
        assert evaluate(gate.replace(f"&& {HAS_CONTRACT}", ""), contexts) is expected, (
            step["name"]
        )


def test_is_not_softened(suite: Doc) -> None:
    for step in _freshness_steps(suite):
        assert "continue-on-error" not in step, step["name"]
        assert "exit-zero" not in str(step), step["name"]


def test_the_sdk_itself_has_no_contract_to_check() -> None:
    """The step's ``hashFiles`` term is what makes it a no-op here."""
    assert not (REPO_ROOT / "contract" / "app.pkl").exists()
    assert not (REPO_ROOT / "contract" / "PklProject").exists()


def test_driver_and_pkl_come_from_the_sdk(suite: Doc) -> None:
    """A relative ref would resolve against the consumer's workspace."""
    fetch, install, _ = _freshness_steps(suite)
    assert fetch["with"]["repository"] == "atlanhq/application-sdk"
    assert fetch["with"]["ref"] == "${{ job.workflow_sha }}"
    assert fetch["with"]["persist-credentials"] is False
    assert install["uses"] == "atlanhq/application-sdk/.github/actions/install-pkl@main"
    assert "with" not in install, "keep the SDK pkl pin (install-pkl's default)"


def test_runs_after_every_series(suite: Doc) -> None:
    order = suite["steps"]
    first = order.index(_freshness_steps(suite)[0])
    assert all(order.index(entry.detect) < first for entry in series(suite))


def test_outcome_is_in_the_summary(suite: Doc) -> None:
    (summary,) = [
        s for s in suite["steps"] if s.get("name") == "Summarise series results"
    ]
    assert summary["env"]["FRESHNESS_OUTCOME"] == "${{ steps.freshness.outcome }}"
    assert "FRESHNESS_OUTCOME" in summary["run"]
    order = suite["steps"]
    assert order.index(_check(suite)) < order.index(summary)


def test_standalone_check_reads_the_same_commit() -> None:
    """Checking the PR head there and the merge commit here would let one be
    green, and clear its comment, while the other is red."""
    checkout = steps(job(load("generated-freshness.yaml"), "freshness"))[0]
    assert "ref" not in checkout["with"]


@pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")
def test_the_step_checks_the_commit_and_leaves_the_workspace_alone(
    suite: Doc, tmp_path: Path
) -> None:
    """Run the step's real shell against a stub driver: it must see the commit,
    not what earlier steps left in the workspace, and its exit code must be the
    step's."""
    workspace = tmp_path / "workspace"
    runner_temp = tmp_path / "temp"
    driver = workspace / ".sdk-freshness/.github/scripts/check_generated_freshness.py"
    driver.parent.mkdir(parents=True)
    runner_temp.mkdir()
    driver.write_text(
        "import os, sys\n"
        "print(sorted(p for p in os.listdir('.') if p != '.git'))\n"
        "open('atlan.yaml', 'w').write('regenerated')\n"
        "sys.exit(3)\n"
    )
    (workspace / "atlan.yaml").write_text("committed")
    identity = ["-c", "user.email=t@example.com", "-c", "user.name=t"]
    for args in (
        ["init", "-q"],
        ["add", "atlan.yaml"],
        [*identity, "commit", "-qm", "x", "--no-gpg-sign"],
    ):
        subprocess.run(["git", *args], cwd=workspace, check=True)
    (workspace / ".venv").mkdir()

    result = subprocess.run(
        ["bash", "-c", _check(suite)["run"]],
        cwd=workspace,
        env={
            "PATH": os.environ["PATH"],
            "GITHUB_WORKSPACE": str(workspace),
            "RUNNER_TEMP": str(runner_temp),
        },
        capture_output=True,
        text=True,
    )
    assert result.returncode == 3, result.stderr
    assert result.stdout.strip() == "['atlan.yaml']"
    assert (workspace / "atlan.yaml").read_text() == "committed"
