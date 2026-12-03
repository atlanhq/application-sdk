"""The ``main`` ruleset's required status checks, and what the docs say about them.

``REQUIRED_CONTEXTS`` is the checked-in copy of the ``required_status_checks``
rule on ``main`` (ruleset 16702782). Only a repo admin can change the ruleset,
and a unit test cannot read it (no network), so this list is the contract both
sides are held to:

* a doc that calls a check context required must name one on this list
  (FND-5739: ``docs/standards/symbols.md`` and ``CLAUDE.md`` called
  ``Symbol Removal Check`` required for weeks while the ruleset did not list
  it, so a red run did not stop a merge);
* every context on this list must be a job that reports on both
  ``pull_request`` and ``merge_group`` with no path filter. ``main`` merges
  through a merge queue, and a required context that never reports on a queue
  entry holds the whole queue until its 60-minute check timeout.

When the ruleset changes, change this list in the same PR (or the PR the admin
edit follows); ``gh api repos/atlanhq/application-sdk/rules/branches/main``
shows the live rule.

The doc scan is a heuristic, not a parser. It splits each Markdown file, and
the comments of each workflow, into clauses (sentences, list items, then
``,``/``;``-separated parts) and reads a clause as a claim when it says
"required check", "required status check" or "required context". In such a
clause it collects every job name that appears in backticks or double quotes,
or, for a name of more than one word, as plain text. A clause that negates the
claim ("not a required check") is skipped. Write a claim as one clause that
names the context, and it is checked.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import Path
from typing import cast

import pytest
from _workflows import REPO_ROOT, WORKFLOWS, Doc, load_workflow, triggers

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
        # FND-5739: named required by the docs (FND-4653, FND-4245) and
        # CONTRIBUTING.md, never added to the ruleset until then.
        "Symbol Removal Check",
        "pytest .github/scripts/tests",
        "pyright .github/scripts",
        "DCO sign-off",
    }
)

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


def _job_names() -> set[str]:
    """Every literal job ``name:`` in a PR- or queue-triggered workflow."""
    names: set[str] = set()
    for _, doc in _pr_workflows():
        for job in (doc.get("jobs") or {}).values():
            name = _job_name(job)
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


def test_docs_call_only_listed_contexts_required() -> None:
    names = _job_names()
    stray: list[str] = []
    for path in _doc_files():
        for name in sorted(claimed_contexts(_prose(path), names) - REQUIRED_CONTEXTS):
            stray.append(f"{path.relative_to(REPO_ROOT)}: {name!r}")
    assert not stray, (
        "These docs call a check required that is not in REQUIRED_CONTEXTS "
        "(the main ruleset). Either the ruleset and REQUIRED_CONTEXTS gain the "
        "context, or the doc stops calling it required:\n  " + "\n  ".join(stray)
    )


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
