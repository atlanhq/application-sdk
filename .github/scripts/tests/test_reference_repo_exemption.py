"""Pin the reference-repo exemption to its fixed set of sites (FND-6094).

atlanhq/atlan-app-template is a reference repo, not a deployable app. The
shared workflows skip live-tenant e2e and marketplace publish / deployment for
it, matched on its GitHub repository ID. That ID is an allowlist of one, and
this test is what stops it growing: it fails when the ID appears anywhere in
the repo outside the expected ``if:`` conditions (and their comments), when a
site loses its condition, or when a site matches the ID any other way.
"""

from __future__ import annotations

import re
import subprocess

from _workflows import REPO_ROOT, Doc, job, load_workflow, step_named

TEMPLATE_REPO_ID = "1171587589"
CONDITION = f"github.repository_id != '{TEMPLATE_REPO_ID}'"

#: (workflow, job, step name or None for the job's own ``if:``).
SITES: tuple[tuple[str, str, str | None], ...] = (
    ("tests-reusable.yaml", "discover-e2e", None),
    ("tests-reusable.yaml", "scorecard", "Read the tenant matrix's cloud keys"),
    (
        "tests-reusable.yaml",
        "scorecard",
        "Resolve the clouds this repo is configured for",
    ),
    (
        "tests-reusable.yaml",
        "tests-passed",
        "Hold the gate to the e2e verdict on this commit",
    ),
    ("build-and-publish-app.yaml", "app-deployment-dispatcher", None),
    ("build-and-publish-app.yaml", "publish", None),
)

ALLOWED_FILES = frozenset(
    {
        ".github/workflows/tests-reusable.yaml",
        ".github/workflows/build-and-publish-app.yaml",
        ".github/scripts/tests/test_reference_repo_exemption.py",
    }
)


def _site_if(workflow: str, job_name: str, step: str | None) -> str:
    target: Doc = job(load_workflow(workflow), job_name)
    if step is not None:
        target = step_named(target, step)
    condition = target.get("if")
    assert isinstance(condition, str), f"{workflow}:{job_name}:{step} has no if:"
    return condition


def _files_mentioning_id() -> set[str]:
    out = subprocess.run(
        ["git", "grep", "-l", TEMPLATE_REPO_ID],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    # 1 = no match; anything above is a real git error.
    assert out.returncode in (0, 1), out.stderr
    return set(out.stdout.split())


def _top_level_terms(expression: str) -> tuple[list[str], bool]:
    """Split a GitHub expression into its depth-0 ``&&`` terms.

    Returns the terms (whitespace-normalised) and whether a depth-0 ``||``
    appears. Parentheses and ``'...'`` string literals are skipped over, so a
    ``||`` or ``&&`` inside a group or a string is not top-level.
    """
    text = expression.strip()
    if text.startswith("${{") and text.endswith("}}"):
        text = text[3:-2]
    terms: list[str] = []
    current: list[str] = []
    depth = 0
    in_string = False
    has_top_level_or = False
    i = 0
    while i < len(text):
        char = text[i]
        pair = text[i : i + 2]
        if in_string:
            # GitHub escapes a quote inside a string literal as ''.
            if pair == "''":
                current.append(pair)
                i += 2
                continue
            in_string = char != "'"
        elif char == "'":
            in_string = True
        elif char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
        elif depth == 0 and pair == "&&":
            terms.append(" ".join("".join(current).split()))
            current = []
            i += 2
            continue
        elif depth == 0 and pair == "||":
            has_top_level_or = True
        current.append(char)
        i += 1
    terms.append(" ".join("".join(current).split()))
    return terms, has_top_level_or


def test_the_term_splitter_sees_only_top_level_operators() -> None:
    assert _top_level_terms(f"${{{{ a && {CONDITION} }}}}") == (["a", CONDITION], False)
    assert _top_level_terms(f"a || {CONDITION}")[1] is True
    assert _top_level_terms(f"(a || b) && {CONDITION}") == (
        ["(a || b)", CONDITION],
        False,
    )
    assert _top_level_terms(f"!(a && {CONDITION})") == ([f"!(a && {CONDITION})"], False)
    assert _top_level_terms("x == 'a || b' && y") == (["x == 'a || b'", "y"], False)


def test_every_site_requires_the_condition() -> None:
    # The condition must be a top-level `&&` term of an expression with no
    # top-level `||`: only then does it veto the job or step on its own. A
    # substring check would pass `... && inputs.publish || <condition>`,
    # which publishes the template whenever the other terms hold.
    for workflow, job_name, step in SITES:
        terms, has_top_level_or = _top_level_terms(_site_if(workflow, job_name, step))
        site = f"{workflow}:{job_name}:{step}"
        assert not has_top_level_or, f"{site}: top-level `||` weakens `{CONDITION}`"
        assert CONDITION in terms, (
            f"{site}: `{CONDITION}` is not a required top-level `&&` term"
        )


def test_the_id_appears_in_no_other_file() -> None:
    unexpected = _files_mentioning_id() - ALLOWED_FILES
    assert not unexpected, (
        f"repo ID {TEMPLATE_REPO_ID} (atlan-app-template) appears in "
        f"{sorted(unexpected)}. The reference-repo exemption is an allowlist of "
        "fixed sites; widening it needs a decision, then an update to SITES here."
    )


def test_the_id_appears_at_no_other_site_in_the_workflows() -> None:
    # Every non-comment line naming the ID must be the exact condition, and the
    # count must match SITES: a new `if:`, a `run:` or an `env:` that names the
    # ID fails here, as does a condition written another way.
    expected = {wf: 0 for wf, _, _ in SITES}
    for workflow, _, _ in SITES:
        expected[workflow] += 1
    for workflow, count in expected.items():
        text = (REPO_ROOT / ".github" / "workflows" / workflow).read_text(
            encoding="utf-8"
        )
        code_lines = [
            line
            for line in text.splitlines()
            if TEMPLATE_REPO_ID in line and not line.lstrip().startswith("#")
        ]
        assert len(code_lines) == count, (
            f"{workflow}: expected {count} uses of the ID, found "
            f"{len(code_lines)}: {code_lines}"
        )
        for line in code_lines:
            assert len(re.findall(TEMPLATE_REPO_ID, line)) == 1, line
            assert CONDITION in line, f"{workflow}: not the exact condition: {line}"
