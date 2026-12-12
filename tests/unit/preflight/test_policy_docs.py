"""Every written copy of the gate policy matches :mod:`application_sdk.preflight.policy`.

Two mechanisms, one per kind of copy (FND-4100):

- A document we edit by hand carries generated fragments between
  ``<!-- gate-policy:NAME -->`` markers. :func:`test_documents_are_in_sync`
  fails when one differs from what the generator writes; regenerate with
  ``uv run python -m application_sdk.preflight._policy_docs``.
- Prose that cannot carry a marker, because another generator owns the file
  (the conformance rule docs) or because it states one category's fate in a
  sentence, is pinned by a claim: the quoted phrase must still be there, and
  the categories it names must still have the fate it states. A failing claim
  means the policy or the sentence changed; fix the sentence, then the claim.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

import pytest

from application_sdk.errors.categories import FailureCategory
from application_sdk.preflight import _policy_docs, policy

_ROOT = Path(__file__).resolve().parents[3]

#: Where a marked document could live. A marker in a file outside
#: :data:`_policy_docs.DOCUMENTS` would never be regenerated.
_DOC_ROOTS = (
    "docs",
    ".claude/skills",
    ".github/connector-reviewer",
    "packages/conformance/conformance/docs",
)


def test_documents_are_in_sync() -> None:
    stale = _policy_docs.stale_documents(_ROOT)
    assert not stale, (
        "Gate-policy fragments are stale in: "
        + ", ".join(stale)
        + ". Run `uv run python -m application_sdk.preflight._policy_docs`."
    )


@pytest.mark.parametrize("relative", list(_policy_docs.DOCUMENTS))
def test_each_document_marks_its_pinned_fragments(relative: str) -> None:
    text = (_ROOT / relative).read_text("utf-8")
    expected = _policy_docs.DOCUMENTS[relative]
    assert expected, f"{relative} is listed but pins no fragment"
    assert _policy_docs.marker_problems(text, expected) == []


_APPS = "docs/concepts/apps.md"
_RETRIED_PAIR = "<!-- gate-policy:retried -->`RATE_LIMITED`, `SOURCE_UNAVAILABLE`<!-- /gate-policy -->"


@pytest.mark.parametrize(
    ("damage", "replacement", "problem"),
    [
        ("deleted pair", "`RATE_LIMITED`, `SOURCE_UNAVAILABLE`", "expected"),
        (
            "mistyped opening",
            "<!-- gate-policy: retried -->`RATE_LIMITED`, `SOURCE_UNAVAILABLE`<!-- /gate-policy -->",
            "closing gate-policy marker has no opening",
        ),
        (
            "lost closing",
            "<!-- gate-policy:retried -->`RATE_LIMITED`, `SOURCE_UNAVAILABLE`",
            "malformed or unclosed",
        ),
    ],
)
def test_a_damaged_marker_makes_the_document_stale(
    damage: str, replacement: str, problem: str, tmp_path: Path
) -> None:
    """One lost or broken marker pair in a document that keeps its others
    must not let that copy fall out of the sync check."""
    text = (_ROOT / _APPS).read_text("utf-8")
    assert _RETRIED_PAIR in text
    damaged = text.replace(_RETRIED_PAIR, replacement, 1)
    problems = _policy_docs.marker_problems(damaged, _policy_docs.DOCUMENTS[_APPS])
    assert any(problem in p for p in problems), (damage, problems)
    for relative in _policy_docs.DOCUMENTS:
        target = tmp_path / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        source = damaged if relative == _APPS else (_ROOT / relative).read_text("utf-8")
        target.write_text(source, "utf-8")
    stale = _policy_docs.stale_documents(tmp_path)
    assert len(stale) == 1 and stale[0].startswith(_APPS), stale
    assert _policy_docs.main(["--root", str(tmp_path)]) == 1
    assert (tmp_path / _APPS).read_text("utf-8") == damaged


def test_no_unlisted_document_carries_a_marker() -> None:
    listed = {_ROOT / relative for relative in _policy_docs.DOCUMENTS}
    unlisted = sorted(
        str(path.relative_to(_ROOT))
        for root in _DOC_ROOTS
        for path in (_ROOT / root).rglob("*.md")
        if path not in listed and "<!-- gate-policy:" in path.read_text("utf-8")
    )
    assert not unlisted, unlisted


def test_sync_rewrites_a_stale_fragment() -> None:
    stale = "x <!-- gate-policy:retried -->`AUTH`<!-- /gate-policy --> y"
    assert _policy_docs.sync(stale) == (
        "x <!-- gate-policy:retried -->`RATE_LIMITED`, `SOURCE_UNAVAILABLE`"
        "<!-- /gate-policy --> y"
    )


def test_unknown_fragment_is_refused() -> None:
    with pytest.raises(ValueError, match="unknown gate-policy fragment"):
        _policy_docs.sync("<!-- gate-policy:nope --><!-- /gate-policy -->")


def test_table_has_a_row_per_category() -> None:
    table = _policy_docs.render("table")
    for category in FailureCategory:
        assert f"| `{category.value}`" in table


# ---------------------------------------------------------------------------
# Prose claims
# ---------------------------------------------------------------------------

_CATEGORY = re.compile(
    r"\b(" + "|".join(c.value for c in FailureCategory) + r")\b(?!_)"
)


@dataclass(frozen=True)
class Claim:
    """A sentence that states the fate of the categories it names.

    ``phrase`` is matched after collapsing whitespace and dropping backticks.
    With ``exact``, the categories it names are the whole set; otherwise each
    is a member.
    """

    path: str
    phrase: str
    fate: frozenset[FailureCategory]
    exact: bool = False


_F008 = "packages/conformance/conformance/docs/rules/by-id/F008.md"
_E021 = "packages/conformance/conformance/docs/rules/by-id/E021.md"
_SKILL = ".claude/skills/typed-failures/SKILL.md"
_PRESCRIPTION = ".claude/skills/typed-failures/references/typed-error-prescription.md"
_CONTRACTS = "packages/conformance/conformance/suite/checks/preflight/_contracts.py"
_HANDLERS = "docs/concepts/handlers.md"
_CODING = "docs/agents/coding-standards.md"
_ADOPT = "packages/conformance/conformance/skills/adopt-preflight-gate/SKILL.md"

#: What a handler raises for a check it could not ask the source on (FND-4112):
#: the gate's retried categories, plus the never-blocking ones that are not the
#: deprecated fail-open idiom. The same expression F008's set is pinned to.
_RAISABLE_TRANSIENT = policy.RETRIED | (
    policy.NEVER_BLOCKING - policy.DEPRECATED_FAIL_OPEN
)

CLAIMS = (
    # The one answer to "how does a handler signal a transient?" (FND-4112),
    # stated in every source that teaches it.
    Claim(
        _APPS,
        "A hard gate retries SOURCE_UNAVAILABLE and RATE_LIMITED and blocks only if "
        "they persist to its final attempt",
        policy.RETRIED,
        exact=True,
    ),
    Claim(
        _HANDLERS,
        "a retryable SOURCE_UNAVAILABLE, RATE_LIMITED or TIMEOUT leaf (SourceUnavailableError",
        _RAISABLE_TRANSIENT,
        exact=True,
    ),
    Claim(
        _CODING,
        "a retryable SOURCE_UNAVAILABLE, RATE_LIMITED or TIMEOUT leaf: the source said nothing",
        _RAISABLE_TRANSIENT,
        exact=True,
    ),
    Claim(
        _SKILL,
        "raise a retryable SOURCE_UNAVAILABLE, RATE_LIMITED or TIMEOUT leaf",
        _RAISABLE_TRANSIENT,
        exact=True,
    ),
    Claim(
        _CONTRACTS,
        "raise only a retryable SOURCE_UNAVAILABLE, RATE_LIMITED or TIMEOUT leaf",
        _RAISABLE_TRANSIENT,
        exact=True,
    ),
    Claim(
        _CONTRACTS,
        "raise the retryable SOURCE_UNAVAILABLE, RATE_LIMITED or TIMEOUT leaf instead",
        _RAISABLE_TRANSIENT,
        exact=True,
    ),
    Claim(
        _CONTRACTS,
        "a hard gate retries SOURCE_UNAVAILABLE and RATE_LIMITED, and blocks on them "
        "only at its final attempt",
        policy.RETRIED,
        exact=True,
    ),
    Claim(
        _CONTRACTS,
        "unverifiable source and never blocks on a TIMEOUT",
        policy.NEVER_BLOCKING,
    ),
    Claim(
        _F008,
        "Returning a SOURCE_UNAVAILABLE, RATE_LIMITED or TIMEOUT transient instead, as "
        "the only failed evidence of a NOT_READY verdict, is flagged too",
        _RAISABLE_TRANSIENT,
        exact=True,
    ),
    Claim(
        _ADOPT,
        "Raise a retryable SOURCE_UNAVAILABLE, RATE_LIMITED or TIMEOUT leaf",
        _RAISABLE_TRANSIENT,
        exact=True,
    ),
    Claim(_F008, "TIMEOUT never blocks", policy.NEVER_BLOCKING),
    Claim(
        _F008,
        "gate retries SOURCE_UNAVAILABLE and RATE_LIMITED and blocks only if they "
        "persist to its final attempt",
        policy.RETRIED,
        exact=True,
    ),
    Claim(_F008, "it never blocks on TIMEOUT", policy.NEVER_BLOCKING),
    Claim(
        _F008,
        "Never raise DEPENDENCY_UNAVAILABLE, RESOURCE_EXHAUSTED or CANCELLED leaves "
        "to make the gate fail open",
        policy.DEPRECATED_FAIL_OPEN,
        exact=True,
    ),
    Claim(
        _E021,
        "DEPENDENCY_UNAVAILABLE means an Atlan platform service (Dapr, Temporal, "
        "object store) is down, so a hard preflight gate never blocks on it",
        policy.NEVER_BLOCKING,
    ),
    Claim(
        _E021,
        "SOURCE_UNAVAILABLE blocks a hard gate on its final attempt",
        policy.RETRIED,
    ),
    Claim(
        _SKILL,
        "DEPENDENCY_UNAVAILABLE means an Atlan platform service (Dapr, Temporal, "
        "object store) is down, so a hard preflight gate never blocks on it",
        policy.NEVER_BLOCKING,
    ),
    Claim(
        _SKILL,
        "SOURCE_UNAVAILABLE blocks a hard gate on its final attempt",
        policy.RETRIED,
    ),
    Claim(
        _PRESCRIPTION,
        "DEPENDENCY_UNAVAILABLE never blocks a hard preflight gate",
        policy.NEVER_BLOCKING,
    ),
    Claim(
        _CONTRACTS,
        "gate retries SOURCE_UNAVAILABLE and RATE_LIMITED and blocks only if they "
        "persist to its final attempt",
        policy.RETRIED,
        exact=True,
    ),
    Claim(_CONTRACTS, "it never blocks on TIMEOUT", policy.NEVER_BLOCKING),
    Claim(
        _CONTRACTS,
        "deprecated (DEPENDENCY_UNAVAILABLE, RESOURCE_EXHAUSTED, CANCELLED)",
        policy.DEPRECATED_FAIL_OPEN,
        exact=True,
    ),
)


#: What ends a clause in normalised prose: a full stop, semicolon or colon
#: followed by a space. A version number or ``e.g.`` has no space after its dot.
_CLAUSE_END = re.compile(r"[.;:](?= )")


def _clause_around(text: str, phrase: str) -> str:
    """The clause of ``text`` holding ``phrase``, bounded by :data:`_CLAUSE_END`."""
    start = text.index(phrase)
    end = start + len(phrase)
    before = [m.end() for m in _CLAUSE_END.finditer(text, 0, start)]
    after = _CLAUSE_END.search(text, end)
    return text[before[-1] if before else 0 : after.start() if after else len(text)]


def test_an_appended_category_breaks_an_exact_claim() -> None:
    statement = (
        "A hard gate retries SOURCE_UNAVAILABLE and RATE_LIMITED and blocks only if "
        "they persist to its final attempt, and NOT_FOUND too; it never blocks on TIMEOUT."
    )
    phrase = (
        "gate retries SOURCE_UNAVAILABLE and RATE_LIMITED and blocks only if they "
        "persist to its final attempt"
    )
    clause = _clause_around(statement, phrase)
    assert "NOT_FOUND" in clause
    assert "TIMEOUT" not in clause


def _normalised(text: str) -> str:
    return " ".join(w for w in text.replace("`", "").split() if w != "#:")


@pytest.mark.parametrize("claim", CLAIMS, ids=lambda c: f"{c.path}:{c.phrase[:40]}")
def test_prose_claim_holds(claim: Claim) -> None:
    text = _normalised((_ROOT / claim.path).read_text("utf-8"))
    phrase = _normalised(claim.phrase)
    assert phrase in text, (
        f"{claim.path} no longer says {phrase!r}. If the sentence was reworded, "
        "update its claim in this module; if it was removed, delete the claim."
    )
    named = frozenset(FailureCategory(m) for m in _CATEGORY.findall(phrase))
    assert named, f"claim names no category: {phrase!r}"
    if claim.exact:
        # The whole clause, not just the quoted phrase: a category appended to
        # the same statement ("... and NOT_FOUND") would otherwise go unchecked.
        clause = _clause_around(text, phrase)
        in_clause = frozenset(FailureCategory(m) for m in _CATEGORY.findall(clause))
        assert in_clause == claim.fate, (
            f"{claim.path} says {clause!r}, but the policy set is "
            f"{sorted(c.value for c in claim.fate)}"
        )
    else:
        assert named <= claim.fate, (
            f"{claim.path} says {phrase!r}, but "
            f"{sorted(c.value for c in named - claim.fate)} no longer have that fate"
        )


# ---------------------------------------------------------------------------
# The retired answer (FND-4112)
# ---------------------------------------------------------------------------

#: Every source that teaches a handler how to signal a transient. The claims
#: above pin what they say; this pins what they must no longer say.
_TRANSIENT_SOURCES = (_APPS, _HANDLERS, _CODING, _SKILL, _ADOPT, _F008)

#: Phrasings of the answer FND-4112 retired: a transient on a check the run
#: needs reported by returning READY (or PARTIAL) with the failed check, and
#: "never by raising". On a mandatory check that starts a run against a source
#: nobody verified, which the final-attempt block exists to stop.
_RETIRED = (
    "never by raising",
    "by returning READY with the failed check",
    "Return PARTIAL with the failed check",
    "Convert the raise to the PARTIAL return",
    "is a failed check on a READY output",
)


@pytest.mark.parametrize("relative", _TRANSIENT_SOURCES)
def test_no_source_teaches_the_retired_transient_answer(relative: str) -> None:
    text = _normalised((_ROOT / relative).read_text("utf-8")).replace("*", "")
    taught = [p for p in _RETIRED if _normalised(p) in text]
    assert not taught, (
        f"{relative} still teaches the retired transient answer: {taught}. A "
        "transient on a check the run needs is raised as a retryable leaf; see "
        "'How a handler signals a transient' in docs/concepts/apps.md."
    )
