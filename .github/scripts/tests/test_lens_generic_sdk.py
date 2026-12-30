"""lens: the SDK stays generic. The rule reaches the line review through its card
and the approach check through the profile."""

from __future__ import annotations

import re
from pathlib import Path

from lens.review import APPROACH
from lens.rules import load_rules

_REPO = Path(__file__).resolve().parents[3]
_CARD = "sdk-stays-generic"
_RULES = load_rules(_REPO / ".github" / "lens")


def test_every_sdk_module_outside_testing_gets_the_card():
    modules = [
        f.relative_to(_REPO).as_posix()
        for f in (_REPO / "application_sdk").rglob("*.py")
    ]
    without = {m for m in modules if _CARD not in _RULES.cards_for(m)}
    assert without == {m for m in modules if m.startswith("application_sdk/testing/")}


def test_code_outside_the_sdk_does_not_get_the_card():
    entries = {glob for glob, cards in _RULES.entries if _CARD in cards}
    assert entries and all(glob.startswith("application_sdk/") for glob in entries)


def test_a_source_error_code_blocks_and_an_existing_entry_does_not_excuse_it():
    card = _RULES.cards[_CARD]
    assert "ORA-*" in card
    assert "backlog, not precedent" in card
    severity = next(li for li in card.splitlines() if li.startswith("- Severity:"))
    assert re.search(r"high for a new source error code", severity)


def test_the_approach_check_is_told_the_sdk_stays_generic():
    flat = " ".join(APPROACH.system.split())
    assert "must stay generic" in flat
    assert "belongs in that connector" in flat
    assert "reusing that is not a sound approach" in flat
