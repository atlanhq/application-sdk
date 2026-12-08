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


@pytest.mark.parametrize("relative", _policy_docs.DOCUMENTS)
def test_each_document_carries_known_fragments(relative: str) -> None:
    names = _policy_docs.fragment_names((_ROOT / relative).read_text("utf-8"))
    assert names, f"{relative} is listed but has no gate-policy marker"
    unknown = sorted(set(names) - set(_policy_docs.FRAGMENTS))
    assert not unknown, unknown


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

CLAIMS = (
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
        assert named == claim.fate, (
            f"{claim.path} says {phrase!r}, but the policy set is "
            f"{sorted(c.value for c in claim.fate)}"
        )
    else:
        assert named <= claim.fate, (
            f"{claim.path} says {phrase!r}, but "
            f"{sorted(c.value for c in named - claim.fate)} no longer have that fate"
        )
