"""A caller grants every permission its reusable workflow's jobs ask for.

GitHub checks each job of a called workflow against the calling job's
``permissions`` before the run starts, and even when that job's ``if:`` would
skip it. A called job that asks for more than the caller grants fails the whole
calling workflow with ``startup_failure``: no job runs, and nothing reports it
but the run list.

The nightly ``Scheduled Checks`` did not run for a week this way. Its
``canonical-references`` job granted ``contents: read``; the reusable then
gained a pull-request-only job asking for ``pull-requests: read``, and the PR
that added it was green, because on a PR the reusable runs as the top-level
workflow.

Only a grant that can be read from the files is checked. A caller with no
``permissions`` at either level takes the repository default, which no file
records, so it is skipped.
"""

from __future__ import annotations

from typing import Any, cast

import yaml
from _workflows import WORKFLOWS, load_workflow

_LOCAL_PREFIX = "./.github/workflows/"
_LEVELS = {"none": 0, "read": 1, "write": 2}
_LEVEL_NAMES = {v: k for k, v in _LEVELS.items()}
# Every scope a GITHUB_TOKEN can hold, for ``read-all`` and ``write-all``.
_SCOPES = (
    "actions",
    "attestations",
    "checks",
    "contents",
    "deployments",
    "discussions",
    "id-token",
    "issues",
    "models",
    "packages",
    "pages",
    "pull-requests",
    "security-events",
    "statuses",
)

Grant = dict[str, int]


def _grant(permissions: Any) -> Grant:
    """A ``permissions`` value as scope -> level. A scope left out is ``none``."""
    if permissions == "read-all":
        return dict.fromkeys(_SCOPES, _LEVELS["read"])
    if permissions == "write-all":
        return dict.fromkeys(_SCOPES, _LEVELS["write"])
    return {
        scope: _LEVELS[level]
        for scope, level in cast("dict[str, str]", permissions or {}).items()
    }


def _declared(job: dict[str, Any], workflow: dict[str, Any]) -> Grant | None:
    """What *job* declares, or ``None`` when neither it nor its workflow does."""
    if "permissions" in job:
        return _grant(job["permissions"])
    if "permissions" in workflow:
        return _grant(workflow["permissions"])
    return None


def _shortfalls(
    called: dict[str, Any], granted: Grant, workflows: dict[str, dict[str, Any]]
) -> list[str]:
    """Each ``job: scope`` in *called* that asks for more than *granted*.

    A job that calls a further reusable passes on at most what it holds, so
    the walk follows it with the narrower of the two grants.
    """
    found: list[str] = []
    for name, job in cast("dict[str, dict[str, Any]]", called["jobs"]).items():
        asked = _declared(job, called)
        effective = granted
        if asked is not None:
            found.extend(
                f"{name}: {scope}: {_LEVEL_NAMES[level]}"
                for scope, level in asked.items()
                if level > granted.get(scope, 0)
            )
            effective = {s: min(v, granted.get(s, 0)) for s, v in asked.items()}
        uses = str(job.get("uses", ""))
        if uses.startswith(_LOCAL_PREFIX):
            nested = workflows[uses.removeprefix(_LOCAL_PREFIX)]
            found.extend(
                f"{name} > {inner}"
                for inner in _shortfalls(nested, effective, workflows)
            )
    return found


def _violations(workflows: dict[str, dict[str, Any]]) -> list[str]:
    found: list[str] = []
    for filename, workflow in sorted(workflows.items()):
        jobs = cast("dict[str, dict[str, Any]]", workflow.get("jobs") or {})
        for name, job in jobs.items():
            uses = str(job.get("uses", ""))
            granted = _declared(job, workflow)
            if not uses.startswith(_LOCAL_PREFIX) or granted is None:
                continue
            called = uses.removeprefix(_LOCAL_PREFIX)
            found.extend(
                f"{filename} job {name!r} calls {called}, whose job {shortfall} "
                "is more than the caller grants"
                for shortfall in _shortfalls(workflows[called], granted, workflows)
            )
    return found


def test_every_caller_grants_what_its_reusable_asks_for() -> None:
    workflows = {
        path.name: load_workflow(path)
        for path in sorted([*WORKFLOWS.glob("*.yml"), *WORKFLOWS.glob("*.yaml")])
    }
    assert _violations(workflows) == []


def _workflow(text: str) -> dict[str, Any]:
    return cast("dict[str, Any]", yaml.safe_load(text))


_CALLER = """
on: {schedule: [{cron: "0 0 * * *"}]}
permissions: {}
jobs:
  nightly:
    permissions: {contents: read}
    uses: ./.github/workflows/called.yaml
"""


def test_a_skipped_job_asking_for_more_is_still_found() -> None:
    called = _workflow(
        """
        on: {workflow_call: {}, pull_request: {}}
        permissions: {contents: read}
        jobs:
          changes:
            if: github.event_name == 'pull_request'
            permissions: {pull-requests: read}
            runs-on: ubuntu-latest
            steps: [{run: "true"}]
          verify:
            runs-on: ubuntu-latest
            steps: [{run: "true"}]
        """
    )
    found = _violations({"caller.yaml": _workflow(_CALLER), "called.yaml": called})
    assert found == [
        "caller.yaml job 'nightly' calls called.yaml, whose job "
        "changes: pull-requests: read is more than the caller grants"
    ]


def test_a_called_workflows_own_default_counts_for_its_jobs() -> None:
    called = _workflow(
        """
        on: {workflow_call: {}}
        permissions: {issues: write}
        jobs:
          label:
            runs-on: ubuntu-latest
            steps: [{run: "true"}]
          quiet:
            permissions: {}
            runs-on: ubuntu-latest
            steps: [{run: "true"}]
        """
    )
    found = _violations({"caller.yaml": _workflow(_CALLER), "called.yaml": called})
    assert found == [
        "caller.yaml job 'nightly' calls called.yaml, whose job "
        "label: issues: write is more than the caller grants"
    ]


def test_a_nested_call_is_held_to_the_outer_grant() -> None:
    middle = _workflow(
        """
        on: {workflow_call: {}}
        jobs:
          inner:
            permissions: {contents: read}
            uses: ./.github/workflows/leaf.yaml
        """
    )
    leaf = _workflow(
        """
        on: {workflow_call: {}}
        jobs:
          publish:
            permissions: {contents: write}
            runs-on: ubuntu-latest
            steps: [{run: "true"}]
        """
    )
    found = _violations(
        {"caller.yaml": _workflow(_CALLER), "called.yaml": middle, "leaf.yaml": leaf}
    )
    assert found == [
        "called.yaml job 'inner' calls leaf.yaml, whose job "
        "publish: contents: write is more than the caller grants",
        "caller.yaml job 'nightly' calls called.yaml, whose job "
        "inner > publish: contents: write is more than the caller grants",
    ]


def test_a_caller_with_no_declared_grant_is_skipped() -> None:
    caller = _workflow(
        """
        on: {push: {}}
        jobs:
          call:
            uses: ./.github/workflows/called.yaml
        """
    )
    called = _workflow(
        """
        on: {workflow_call: {}}
        jobs:
          write:
            permissions: {contents: write}
            runs-on: ubuntu-latest
            steps: [{run: "true"}]
        """
    )
    assert _violations({"caller.yaml": caller, "called.yaml": called}) == []
