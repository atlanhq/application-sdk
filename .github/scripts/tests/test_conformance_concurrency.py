"""Guard: a newer push to main cancels the Conformance run it supersedes.

`conformance.yaml` runs only on push to main, to publish the per-series SARIF
baseline that `conformance-upload-sarif.yaml` uploads through `workflow_run`.
The next push replaces that baseline, so a run still computing the old one is
wasted work, and in a burst an older upload could land after a newer one. The
workflow therefore sits in one cancel-in-progress group.

Cancelling is only safe because the upload skips a cancelled run; if that guard
went away, a cancelled run would trigger an upload with no SARIF artifacts. So
both halves are asserted here.
"""

from __future__ import annotations

from _workflows import job, load_workflow, triggers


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
    upload = job(load_workflow("conformance-upload-sarif.yaml"), "upload")
    assert upload.get("if") == "github.event.workflow_run.conclusion != 'cancelled'"
