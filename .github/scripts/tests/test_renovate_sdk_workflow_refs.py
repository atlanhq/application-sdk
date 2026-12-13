"""Guard: Renovate never pins application-sdk's workflow refs off @main (FND-6118)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

_PRESET = Path(__file__).resolve().parents[3] / "renovate-config/default.json"
_SDK = "atlanhq/application-sdk"
_PIN_TYPES = {"pin", "pinDigest", "digest"}


def _preset_rules() -> list[dict[str, Any]]:
    return json.loads(_PRESET.read_text())["packageRules"]


def _sdk_pin_rules() -> list[tuple[int, dict[str, Any]]]:
    return [
        (i, r)
        for i, r in enumerate(_preset_rules())
        if r.get("matchPackageNames") == [_SDK]
        and r.get("matchManagers") == ["github-actions"]
    ]


def test_sdk_workflow_refs_are_never_pinned() -> None:
    # The Mend org-inherited config sets pinDigests org-wide; this rule is what
    # keeps fleet repos calling application-sdk's reusables at @main.
    rules = _sdk_pin_rules()
    assert len(rules) == 1
    _, rule = rules[0]
    assert rule["enabled"] is False
    assert set(rule["matchUpdateTypes"]) == _PIN_TYPES


def test_sdk_pin_rule_follows_every_rule_that_could_enable_it() -> None:
    # A later packageRule overrides an earlier one, so no rule after this one
    # may match github-actions pins and set enabled back to true.
    ((index, _),) = _sdk_pin_rules()
    for later in _preset_rules()[index + 1 :]:
        assert later.get("enabled") is not True, later
