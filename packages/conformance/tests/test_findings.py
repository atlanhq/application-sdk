"""Direct tests for suppression-aware finding construction.

Each test runs a real source through its parser and then the suppression
check, so a change on either side that widens a directive's reach fails here:
a directive trailing code must not suppress the next line, a comment-only
directive must, and a ``noqa`` code clears only its own rules.
"""

from __future__ import annotations

import ast

import pytest

from conformance.suite.checks._ast_common import (
    _make_pkl_finding_suppressed,
    _parse_directives,
    _parse_pkl_directives,
    make_finding,
)


def _suppressed(src: str, rule_id: str, line: int) -> bool:
    tree = ast.parse(src)
    node = next(
        n for n in ast.walk(tree) if isinstance(n, ast.stmt) and n.lineno == line
    )
    finding = make_finding(
        filename="app.py",
        rule_id=rule_id,
        node=node,
        message="m",
        directives=_parse_directives(src),
    )
    return finding.suppressed


# ── Python: make_finding ───────────────────────────────────────────────────


def test_directive_trailing_code_does_not_suppress_next_line() -> None:
    src = "a = 1  # conformance: ignore[E001] reason\nb = 2\n"
    assert _suppressed(src, "E001", 1) is True
    assert _suppressed(src, "E001", 2) is False


def test_noqa_trailing_code_does_not_suppress_next_line() -> None:
    src = "a = 1  # noqa: BLE001 — reason\nb = 2\n"
    assert _suppressed(src, "E004", 2) is False


def test_comment_only_directive_suppresses_next_line() -> None:
    src = "# conformance: ignore[E001] reason\nb = 2\n"
    assert _suppressed(src, "E001", 2) is True


def test_directive_does_not_reach_two_lines_down() -> None:
    src = "# conformance: ignore[E001] reason\nb = 2\nc = 3\n"
    assert _suppressed(src, "E001", 3) is False


def test_directive_suppresses_only_named_rules() -> None:
    src = "a = 1  # conformance: ignore[E001] reason\n"
    assert _suppressed(src, "E002", 1) is False


def test_wildcard_directive_suppresses_any_rule() -> None:
    src = "a = 1  # conformance: ignore reason\n"
    assert _suppressed(src, "E999", 1) is True


def test_justification_is_carried_onto_the_finding() -> None:
    src = "a = 1  # conformance: ignore[E001] the reason\n"
    node = ast.parse(src).body[0]
    finding = make_finding(
        filename="app.py",
        rule_id="E001",
        node=node,
        message="m",
        directives=_parse_directives(src),
    )
    assert finding.suppression_justification == "the reason"


# Every rule a noqa code could plausibly be widened to; each code must clear
# its own rules and none of the others.
_NOQA_CANDIDATE_RULES = ("E001", "E002", "E004", "E014")
_EXPECTED_NOQA_RULES: dict[str, frozenset[str]] = {
    "S110": frozenset({"E001", "E002"}),
    "BLE001": frozenset({"E004"}),
    "S112": frozenset({"E014"}),
}


@pytest.mark.parametrize("code", sorted(_EXPECTED_NOQA_RULES))
@pytest.mark.parametrize("rule_id", _NOQA_CANDIDATE_RULES)
def test_noqa_code_suppresses_exactly_its_rules(code: str, rule_id: str) -> None:
    src = f"a = 1  # noqa: {code} — reason\n"
    expected = rule_id in _EXPECTED_NOQA_RULES[code]
    assert _suppressed(src, rule_id, 1) is expected


# ── Pkl: _make_pkl_finding_suppressed ──────────────────────────────────────


def _pkl_suppressed(src: str, rule_id: str, line: int) -> bool:
    suppressed, _ = _make_pkl_finding_suppressed(
        rule_id=rule_id, line=line, directives=_parse_pkl_directives(src)
    )
    return suppressed


def test_pkl_directive_trailing_code_does_not_suppress_next_line() -> None:
    src = 'amends "x.pkl" // conformance: ignore[K001] reason\nfoo = 1\n'
    assert _pkl_suppressed(src, "K001", 1) is True
    assert _pkl_suppressed(src, "K001", 2) is False


def test_pkl_comment_only_directive_suppresses_next_line() -> None:
    src = '// conformance: ignore[K001] reason\namends "x.pkl"\n'
    assert _pkl_suppressed(src, "K001", 2) is True


def test_pkl_directive_does_not_reach_two_lines_down() -> None:
    src = '// conformance: ignore[K001] reason\namends "x.pkl"\nfoo = 1\n'
    assert _pkl_suppressed(src, "K001", 3) is False


def test_pkl_directive_suppresses_only_named_rules() -> None:
    src = 'amends "x.pkl" // conformance: ignore[K001] reason\n'
    assert _pkl_suppressed(src, "K002", 1) is False
