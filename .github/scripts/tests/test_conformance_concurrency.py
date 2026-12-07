"""Guard: a newer push to main cancels the Conformance run it supersedes.

`conformance.yaml` runs only on push to main, to publish the per-series SARIF
baseline that `conformance-upload-sarif.yaml` uploads through `workflow_run`.
The next push replaces that baseline, so a run still computing the old one is
wasted work. The workflow therefore sits in one cancel-in-progress group.

Cancelling does not stop an upload already triggered by a completed run: that
is a separate workflow. In a burst it could finish after a newer run's upload
and leave stale SARIF. So the upload workflow runs one upload at a time in
its own group, and uploads only while the run's commit is still the branch
tip; a group alone excludes but does not order.

Cancelling is only safe because the upload skips a cancelled run; if that guard
went away, a cancelled run would trigger an upload with no SARIF artifacts. So
both halves are asserted here.
"""

from __future__ import annotations

from _workflows import job, load_workflow, step_named, triggers


def test_conformance_runs_only_on_push_to_main() -> None:
    # The fixed group name below is correct only while main is the sole trigger;
    # a second branch or event would share (and cancel) main's runs.
    assert triggers(load_workflow("conformance.yaml")) == {
        "push": {"branches": ["main"]}
    }


def test_conformance_cancels_superseded_runs() -> None:
    concurrency = load_workflow("conformance.yaml").get("concurrency")
    assert concurrency == {"group": "conformance-main", "cancel-in-progress": True}, (
        "conformance.yaml must sit in a workflow-level cancel-in-progress group, "
        f"got {concurrency!r}"
    )


def test_sarif_upload_skips_cancelled_conformance_runs() -> None:
    # `upload` needs `current`, so skipping `current` skips the upload too.
    current = job(load_workflow("conformance-upload-sarif.yaml"), "current")
    assert current.get("if") == "github.event.workflow_run.conclusion != 'cancelled'"


def test_sarif_upload_only_runs_for_the_branch_tip() -> None:
    # A concurrency group excludes, it does not order: an older upload that
    # joins late would otherwise run after a newer one and leave stale SARIF.
    doc = load_workflow("conformance-upload-sarif.yaml")
    upload = job(doc, "upload")
    assert upload.get("needs") == "current"
    assert upload.get("if") == "needs.current.outputs.current == 'true'"
    current = job(doc, "current")
    assert current["outputs"] == {"current": "${{ steps.check.outputs.current }}"}
    check = step_named(current, "Check the run's commit is still the branch tip")
    assert check["run"] == "python3 .github/scripts/sarif_upload_is_current.py"
    assert check["env"]["HEAD_SHA"] == "${{ github.event.workflow_run.head_sha }}"
    assert check["env"]["HEAD_BRANCH"] == "${{ github.event.workflow_run.head_branch }}"


def test_sarif_uploads_run_one_at_a_time() -> None:
    # Not cancel-in-progress: cutting an upload off part-way would leave some
    # categories from the older run. Ordering is the branch-tip check's job.
    concurrency = load_workflow("conformance-upload-sarif.yaml").get("concurrency")
    assert concurrency == {
        "group": "conformance-upload-sarif",
        "cancel-in-progress": False,
    }, (
        "conformance-upload-sarif.yaml must serialize uploads in one group, "
        f"got {concurrency!r}"
    )
