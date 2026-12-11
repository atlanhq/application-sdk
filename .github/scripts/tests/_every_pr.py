"""Hold a test-root guard to running on every PR.

A guard that reads every test root (``tests/unit``, ``.github/scripts/tests``,
``packages/conformance/tests``) must run whichever root a PR touches. Under
``tests/unit`` it runs only when ``sdk-gate.yaml``'s ``sdk`` filter matches, and
a change to the other two roots does not match it: the module-size guard
(FND-5877), the wall-clock guard (FND-6119) and the dead-fixture guard
(FND-6148) each let a breaking change merge that way. All three now live in ``.github/scripts/tests`` and run in an unconditional
job of ``scripts-tests.yaml``; ``assert_runs_on_every_pr`` keeps it so.
"""

from __future__ import annotations

from _workflows import REPO_ROOT, load_workflow, triggers


def assert_runs_on_every_pr(module: str) -> None:
    """Fail unless a job with no ``if:`` or ``needs:`` runs ``pytest`` on ``module``, unfiltered.

    ``module`` is the guard's path from the repo root. A path filter on the
    workflow, an ``if:`` on the job or the step, or a ``needs:`` on a job that
    can skip, would skip the guard on the PRs it filters out. The suite's ``pytest`` job skips ``bump-version``
    branches, and nothing stops one from touching a test root, so it does not
    count.
    """
    assert (REPO_ROOT / module).is_file(), f"{module} is not a file"
    workflow = load_workflow("scripts-tests.yaml")
    # Since FND-5739 SDK Gate calls this workflow on every PR to main and every
    # merge-queue entry; it has no trigger of its own.
    assert list(triggers(workflow)) == ["workflow_call"], triggers(workflow)
    gate = load_workflow("sdk-gate.yaml")
    gate_triggers = triggers(gate)
    assert "pull_request" in gate_triggers and "merge_group" in gate_triggers, (
        gate_triggers
    )
    # `branches: [main]` is the gate's own scope (only a PR to main can merge
    # there, and the queue re-runs it); a path filter would bring the gap back.
    pr_trigger = gate_triggers["pull_request"] or {}
    assert not {"paths", "paths-ignore"} & set(pr_trigger), pr_trigger
    caller = gate["jobs"]["scripts-tests"]
    assert caller["uses"] == "./.github/workflows/scripts-tests.yaml"
    # Not tied to the gate's path-based change detection; skipped only on a v*
    # tag push, which is not a PR.
    assert "needs" not in caller, caller
    assert caller.get("if") == "github.event_name != 'push'", caller.get("if")
    # A `needs:` counts as a condition too: a job skips when a job it needs is
    # skipped, and the suite's `pytest` job skips bump-version branches.
    unconditional = [
        name
        for name, job in workflow["jobs"].items()
        if "if" not in job
        and "needs" not in job
        and any(
            "if" not in step and _runs_pytest_on(step.get("run", ""), module)
            for step in job["steps"]
        )
    ]
    assert unconditional, (
        f"no job in scripts-tests.yaml runs pytest on {module} without an `if:` "
        "on the job or the step, or a `needs:` on the job, so some PRs would "
        "skip the guard"
    )


def _runs_pytest_on(run: str, module: str) -> bool:
    """``run`` invokes pytest with ``module`` as one of its arguments."""
    words = run.split()
    return "pytest" in words and module in words[words.index("pytest") + 1 :]
