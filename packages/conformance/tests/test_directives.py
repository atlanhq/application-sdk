"""Direct tests for the suppression directive parsers in ``_ast_common``.

The parsers decide which findings every connector app may silence, so each
property that bounds a directive's reach is pinned here: whether a directive
sits on a code line (``comment_only``), and exactly which rules a ``noqa``
code clears.
"""

from __future__ import annotations

import pytest

from conformance.suite.checks._ast_common import (
    _parse_directives,
    _parse_pkl_directives,
)

# Written out, not read from ``_NOQA_TO_RULES``: a test that mirrors the
# mapping passes whatever the mapping says.
_EXPECTED_NOQA_RULES: dict[str, frozenset[str]] = {
    "S110": frozenset({"E001", "E002"}),
    "BLE001": frozenset({"E004"}),
    "S112": frozenset({"E014"}),
}


# ── Python parser ──────────────────────────────────────────────────────────


def test_python_directive_trailing_code_is_not_comment_only() -> None:
    src = "do_it()  # conformance: ignore[E001] reason\nnext_call()\n"
    directives = _parse_directives(src)
    assert directives[1].comment_only is False


def test_python_directive_on_its_own_line_is_comment_only() -> None:
    src = "    # conformance: ignore[E001] reason\ndo_it()\n"
    directives = _parse_directives(src)
    assert directives[1].comment_only is True


def test_python_noqa_trailing_code_is_not_comment_only() -> None:
    src = "x = 1  # noqa: BLE001 — reason\n"
    assert _parse_directives(src)[1].comment_only is False


def test_python_noqa_on_its_own_line_is_comment_only() -> None:
    src = "# noqa: BLE001 — reason\nx = 1\n"
    assert _parse_directives(src)[1].comment_only is True


@pytest.mark.parametrize(("code", "expected"), sorted(_EXPECTED_NOQA_RULES.items()))
def test_each_noqa_code_clears_exactly_its_rules(
    code: str, expected: frozenset[str]
) -> None:
    src = f"x = 1  # noqa: {code} — reason\n"
    assert _parse_directives(src)[1].rule_ids == expected


def test_noqa_codes_combine_to_the_union_of_their_rules() -> None:
    src = "x = 1  # noqa: BLE001, S112 — reason\n"
    assert _parse_directives(src)[1].rule_ids == frozenset({"E004", "E014"})


def test_unknown_noqa_code_yields_no_directive() -> None:
    assert _parse_directives("x = 1  # noqa: F401 — reason\n") == {}


# ── Pkl parser ─────────────────────────────────────────────────────────────


def test_pkl_directive_trailing_code_is_not_comment_only() -> None:
    src = 'amends "x.pkl" // conformance: ignore[K001] reason\nfoo = 1\n'
    assert _parse_pkl_directives(src)[1].comment_only is False


def test_pkl_directive_on_its_own_line_is_comment_only() -> None:
    src = '  // conformance: ignore[K001] reason\namends "x.pkl"\n'
    assert _parse_pkl_directives(src)[1].comment_only is True
