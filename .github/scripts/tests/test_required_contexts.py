"""The ``main`` ruleset's required status checks, and what the docs say about them.

``REQUIRED_CONTEXTS`` is the checked-in copy of the ``required_status_checks``
rule on ``main`` (ruleset 16702782). Only a repo admin can change the ruleset,
and a unit test cannot read it (no network), so this list is the contract the
docs and workflows are held to. A check is *blocking* when it is on the list or
when the required ``SDK Gate`` job waits on it and fails with it (sdk-gate.yaml
``gate.needs``, including the jobs of a workflow it calls).

* A doc that calls a check required must name a blocking one (FND-5739:
  ``docs/standards/symbols.md`` and ``CLAUDE.md`` called ``Symbol Removal
  Check`` required while nothing blocked on it, so a red run did not stop a
  merge).
* Every context on the list must be a job that reports on both
  ``pull_request`` and ``merge_group`` with no path filter. ``main`` merges
  through a merge queue, and a required context that never reports on a queue
  entry holds the whole queue until its 60-minute check timeout.
* The PR-wide checks SDK Gate composes must run on every PR and queue entry,
  and the gate must read every result it waits on.

When the ruleset changes, change this list in the same PR (or the PR the admin
edit follows); ``gh api repos/atlanhq/application-sdk/rules/branches/main``
shows the live rule. Prefer adding a new blocking check to SDK Gate's
``needs:`` over adding a ruleset context: it needs no admin and takes effect
when the PR merges.

The doc scan is a heuristic, not a parser. It splits each Markdown file, and
the comments of each workflow, into clauses (sentences, list items, then
``,``/``;``-separated parts) and reads a clause as a claim when it says
"required check", "required status check" or "required context". In such a
clause it collects every job name that appears in backticks or double quotes,
or, for a name of more than one word, as plain text. A clause that negates the
claim ("not a required check") is skipped. Write a claim as one clause that
names the check, and it is checked.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import Path
from typing import cast

import pytest
from _workflows import (
    REPO_ROOT,
    WORKFLOWS,
    Doc,
    job,
    load_workflow,
    step_named,
    triggers,
)

#: The ``required_status_checks`` contexts of the ``main`` ruleset (16702782),
#: by check-run name (the job ``name:``, not the workflow's).
REQUIRED_CONTEXTS: frozenset[str] = frozenset(
    {
        "Pre-commit Checks",
        "Capability Manifest Drift",
        "Validate PR title",
        "SDK Gate",
        "Connector Tests Gate",
        "Guard release-owned files",
    }
)

#: Required contexts of the connector app repos, not of this repo: jobs of the
#: reusable workflows those repos call (tests-reusable.yaml's `Tests Gate`).
#: The docs here describe their rulesets too.
CONNECTOR_REPO_CONTEXTS: frozenset[str] = frozenset({"Tests Gate"})

#: The PR-wide checks SDK Gate composes (FND-5739): caller job id -> the
#: workflow it calls. Each was documented as required while nothing blocked on
#: it.
SDK_GATE_PR_WIDE: dict[str, str] = {
    "symbol-removal-check": "symbol-removal-check.yaml",
    "scripts-tests": "scripts-tests.yaml",
    "dco": "dco.yaml",
}

_CLAIM = re.compile(
    r"\brequired\s+(?:status\s+)?checks?\b|\brequired\s+contexts?\b", re.IGNORECASE
)
_NEGATION = re.compile(
    r"\bnot\b[^.]{0,40}\brequired\b|\bno longer required\b|\bnever required\b",
    re.IGNORECASE,
)
# A sentence ends at . ! ? or : followed by a new sentence; a blank line and a
# list bullet also end one. Then clauses split at ", " and "; ".
_SENTENCE = re.compile(r"(?<=[.!?:])\s+(?=[A-Z*`(\"])|\n\s*\n|\n\s*[-*] ")
_CLAUSE = re.compile(r"[,;]\s")
_QUOTED = re.compile(r"`([^`]+)`|\"([^\"]+)\"")


def _pr_workflows() -> Iterator[tuple[Path, Doc]]:
    """Workflows that a pull request or a merge-queue entry triggers."""
    for path in sorted(WORKFLOWS.glob("*.y*ml")):
        doc = load_workflow(path)
        on = triggers(doc)
        events = [on] if isinstance(on, str) else list(on or [])
        if "pull_request" in events or "merge_group" in events:
            yield path, doc


def _job_name(job: object) -> str | None:
    """A job's literal ``name:``, or ``None`` for an unnamed or templated one."""
    if not isinstance(job, dict):
        return None
    name = cast("Doc", job).get("name")
    return name if isinstance(name, str) and "${{" not in name else None


def _gate_job() -> Doc:
    return job(load_workflow("sdk-gate.yaml"), "gate")


def _gate_needs() -> list[str]:
    needs = _gate_job().get("needs") or []
    return [needs] if isinstance(needs, str) else [str(n) for n in needs]


def _gate_composed_names() -> set[str]:
    """Names of the checks SDK Gate fails with: each job in ``gate.needs`` and,
    for a call to a local workflow, that workflow's jobs."""
    jobs: Doc = load_workflow("sdk-gate.yaml").get("jobs") or {}
    names: set[str] = set()
    for job_id in _gate_needs():
        entry = jobs.get(job_id)
        name = _job_name(entry)
        if name is not None:
            names.add(name)
        uses = cast("Doc", entry).get("uses") if isinstance(entry, dict) else None
        if isinstance(uses, str) and uses.startswith("./.github/workflows/"):
            called = load_workflow(REPO_ROOT / uses.removeprefix("./"))
            for called_job in (called.get("jobs") or {}).values():
                called_name = _job_name(called_job)
                if called_name is not None:
                    names.add(called_name)
    return names


def _job_names() -> set[str]:
    """Every literal job ``name:`` in any workflow of this repo.

    Not only the PR-triggered ones: a check that was unwired from the gate
    (its workflow only callable now) must still be seen when a doc calls it
    required.
    """
    names: set[str] = set()
    for path in sorted(WORKFLOWS.glob("*.y*ml")):
        for entry in (load_workflow(path).get("jobs") or {}).values():
            name = _job_name(entry)
            if name is not None:
                names.add(name)
    return names


def _doc_files() -> list[Path]:
    files = [REPO_ROOT / "CLAUDE.md", REPO_ROOT / "CONTRIBUTING.md"]
    files += sorted((REPO_ROOT / "docs").rglob("*.md"))
    files += sorted((REPO_ROOT / ".github").rglob("*.md"))
    files += sorted(WORKFLOWS.glob("*.y*ml"))
    return [
        f
        for f in files
        if "changelog" not in f.relative_to(REPO_ROOT).as_posix().lower()
        # Generated from docstrings; it quotes no ruleset.
        and f.name != "sdk-capabilities.md"
    ]


def _prose(path: Path) -> str:
    text = path.read_text(encoding="utf-8")
    if path.suffix in (".yaml", ".yml"):
        # Only the comments of a workflow are prose about it.
        lines = (line.strip() for line in text.splitlines())
        return "\n".join(line[1:] if line.startswith("#") else "" for line in lines)
    return text


def claimed_contexts(text: str, names: set[str]) -> set[str]:
    """The job names ``text`` calls a required check (see the module docstring)."""
    found: set[str] = set()
    for sentence in _SENTENCE.split(text):
        # Drop blockquote markers and fold line breaks, so a claim wrapped over
        # several lines reads as one clause.
        flat = " ".join(sentence.replace(">", " ").split())
        for clause in _CLAUSE.split(flat):
            if not _CLAIM.search(clause) or _NEGATION.search(clause):
                continue
            quoted = {a or b for a, b in _QUOTED.findall(clause)}
            found |= quoted & names
            found |= {
                n
                for n in names
                if " " in n and re.search(rf"(?<![\w-]){re.escape(n)}(?![\w-])", clause)
            }
    return found


def test_docs_call_only_blocking_checks_required() -> None:
    names = _job_names()
    blocking = REQUIRED_CONTEXTS | _gate_composed_names() | CONNECTOR_REPO_CONTEXTS
    stray: list[str] = []
    for path in _doc_files():
        for name in sorted(claimed_contexts(_prose(path), names) - blocking):
            stray.append(f"{path.relative_to(REPO_ROOT)}: {name!r}")
    assert not stray, (
        "These docs call a check required, but it is neither in REQUIRED_CONTEXTS "
        "(the main ruleset) nor waited on by SDK Gate's `gate` job. Make it "
        "blocking (add it to sdk-gate.yaml's gate.needs), or stop calling it "
        "required:\n  " + "\n  ".join(stray)
    )


def test_sdk_gate_reads_every_result_it_waits_on() -> None:
    """A job in ``gate.needs`` whose result no step reads never fails the gate."""
    evaluate = step_named(_gate_job(), "Evaluate composed areas")
    env_block = cast("Doc", evaluate.get("env") or {})
    env = " ".join(str(v) for v in env_block.values())
    unread = [n for n in _gate_needs() if f"needs.{n}.result" not in env]
    assert not unread, f"SDK Gate waits on {unread} but never reads their result"


@pytest.mark.parametrize(("job_id", "called"), sorted(SDK_GATE_PR_WIDE.items()))
def test_sdk_gate_runs_the_pr_wide_checks_on_every_pr(job_id: str, called: str) -> None:
    jobs: Doc = load_workflow("sdk-gate.yaml").get("jobs") or {}
    assert job_id in _gate_needs(), f"SDK Gate's gate job does not wait on {job_id}"
    caller = jobs.get(job_id)
    assert isinstance(caller, dict), f"sdk-gate.yaml has no job {job_id}"
    caller = cast("Doc", caller)
    assert caller.get("uses") == f"./.github/workflows/{called}"
    # Not tied to `changes`: a path filter would skip it, and a skip passes.
    assert "needs" not in caller, f"{job_id} must not wait on change detection"
    assert caller.get("if") == "github.event_name != 'push'", caller.get("if")
    # Only through the gate, so it neither runs twice nor reports on its own.
    on = triggers(load_workflow(called))
    events = [on] if isinstance(on, str) else list(on or [])
    assert events == ["workflow_call"], f"{called} triggers on {events}"


@pytest.mark.parametrize("context", sorted(REQUIRED_CONTEXTS))
def test_required_context_reports_on_pull_requests_and_the_queue(context: str) -> None:
    """A required context must conclude on every PR and every queue entry."""
    reasons: list[str] = []
    for path, doc in _pr_workflows():
        jobs = doc.get("jobs") or {}
        if not any(_job_name(j) == context for j in jobs.values()):
            continue
        on = triggers(doc)
        events: Doc = {e: None for e in on} if isinstance(on, list) else dict(on)
        missing = [e for e in ("pull_request", "merge_group") if e not in events]
        filtered = [
            e
            for e in ("pull_request", "merge_group")
            if isinstance(events.get(e), dict)
            and ({"paths", "paths-ignore"} & set(events[e]))
        ]
        if not missing and not filtered:
            return
        reasons.append(
            f"{path.name}: missing triggers {missing}, path-filtered {filtered}"
        )
    pytest.fail(
        f"No workflow runs a job named {context!r} on both pull_request and "
        f"merge_group without a path filter. Candidates: {reasons or 'none'}"
    )


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        # The FND-4653 wording, as it stood while the ruleset did not list it.
        (
            "> **Status: required.** `Beta Job` is one of the `main`"
            " ruleset's\n> required status checks, on pull requests.",
            {"Beta Job"},
        ),
        (
            "Both jobs are required checks (`Alpha` and `Beta Job`).",
            {"Alpha", "Beta Job"},
        ),
        ("Beta Job is a required context.", {"Beta Job"}),
        # Unquoted one-word names are too common to read as a claim.
        ("Alpha is a required check.", set()),
        ("`Beta Job` is not a required check.", set()),
        ("`Alpha` concludes `success`, so the required check passes.", set()),
        ("`Alpha` runs on every PR.", set()),
    ],
)
def test_claimed_contexts(text: str, expected: set[str]) -> None:
    assert claimed_contexts(text, {"Alpha", "Beta Job"}) == expected
