"""Guard: the fleet Renovate preset turns semantic commits on, not ``auto``.

With ``auto`` Renovate guesses the commit style from the base branch's recent
commits. A repo whose history is mostly unprefixed bot squash-merges gets
unprefixed Renovate PR titles, which fail the Conventional Commits check, and
each merge reinforces the guess.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import cast

_PRESET = Path(__file__).resolve().parents[3] / "renovate-config/default.json"


def _preset() -> dict[str, object]:
    data: dict[str, object] = json.loads(_PRESET.read_text())
    return data


def test_preset_enables_semantic_commits() -> None:
    assert _preset().get("semanticCommits") == "enabled"


def test_dependency_updates_stay_chore_typed() -> None:
    rules = cast("list[dict[str, object]]", _preset().get("packageRules"))
    assert isinstance(rules, list)
    assert "chore" in [rule.get("semanticCommitType") for rule in rules]
