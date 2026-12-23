"""Guard: the SDK, conformance and contract-toolkit lanes share one Renovate PR (FND-2868)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

_PRESET = Path(__file__).resolve().parents[3] / "renovate-config/default.json"
_GROUP = "atlan framework dependencies"
_TOOLKIT_1_0 = "app-contract-toolkit 1.0"


def _preset_rules() -> list[dict[str, Any]]:
    return json.loads(_PRESET.read_text())["packageRules"]


def _first_party_rules() -> list[dict[str, Any]]:
    """The three rules of the grouped lane. The toolkit's 0 -> 1 group override
    (FND-5568) only renames one update's group, so it is not a lane rule."""
    rules = _preset_rules()
    return [
        r
        for r in rules
        if r.get("enabled", True)
        and r.get("groupName") != _TOOLKIT_1_0
        and (
            r.get("matchPackageNames")
            in (["atlan-application-sdk"], ["atlan-application-sdk-conformance"])
            or r.get("matchDepNames") == ["app-contract-toolkit"]
        )
    ]


def test_first_party_lanes_share_one_group() -> None:
    rules = _first_party_rules()
    assert len(rules) == 3
    assert {r.get("groupName") for r in rules} == {_GROUP}
    assert {r.get("prPriority") for r in rules} == {10}
    assert not any("groupSlug" in r for r in rules)


def test_group_rules_name_their_dependency() -> None:
    rules = json.loads(_PRESET.read_text())["packageRules"]
    for rule in rules:
        if rule.get("groupName") == _GROUP:
            assert rule.get("matchPackageNames") or rule.get("matchDepNames"), rule


def test_first_party_post_upgrade_tasks_run_per_update() -> None:
    for rule in _first_party_rules():
        tasks = rule.get("postUpgradeTasks")
        if tasks:
            assert tasks["executionMode"] == "update"


def test_slow_lanes_rebase_only_on_conflict() -> None:
    # FND-3316: behind-base reruns are redundant under a merge queue, so the
    # default is `conflicted`; only the lanes that must re-resolve opt back in.
    assert json.loads(_PRESET.read_text())["rebaseWhen"] == "conflicted"


def test_re_resolving_lanes_rebase_when_behind_base() -> None:
    # Every member rule carries it, not just one: rebaseWhen is branch-level, a
    # grouped branch takes its config from its first member, and a repo may split
    # a member out under its own groupName (soft-mode, SDK opt-out).
    for rule in _first_party_rules():
        assert rule.get("rebaseWhen") == "behind-base-branch", rule
    rules = json.loads(_PRESET.read_text())["packageRules"]
    lock_rules = [
        r for r in rules if r.get("matchUpdateTypes") == ["lockFileMaintenance"]
    ]
    assert [r.get("rebaseWhen") for r in lock_rules] == ["behind-base-branch"]


def test_first_party_lanes_are_exempt_from_concurrency_caps() -> None:
    # FND-5513: open npm/docker PRs plus a red lock-refresh branch filled the
    # repo's 8 branch slots, so the framework branch was never created.
    # Renovate's calcLimit treats a branch as unlimited when any upgrade in it
    # carries 0, so every member rule carries it (a single-member branch too).
    rules: list[dict[str, object]] = _first_party_rules()
    assert len(rules) == 3
    for rule in rules:
        assert rule["prConcurrentLimit"] == 0, rule
        assert rule["branchConcurrentLimit"] == 0, rule


def _toolkit_rules() -> list[tuple[int, dict[str, Any]]]:
    return [
        (i, r)
        for i, r in enumerate(_preset_rules())
        if r.get("matchDepNames") == ["app-contract-toolkit"]
    ]


def test_toolkit_lane_matches_majors_and_1_x_majors_are_disabled_after_it() -> None:
    # FND-5568: the lane rule matches majors so a 0.x repo gets 0 -> 1, and the
    # disable rule keeps 2.0+ off a repo on 1.x. It sits AFTER the lane rule so
    # it wins for any option both set; today only it sets `enabled`, so the
    # resolved check in test_renovate_release_age_policy.py holds either way,
    # and this pins the order in case the lane rule ever gains one.
    rules = dict(_toolkit_rules())
    (lane_index,) = [i for i, r in rules.items() if "postUpgradeTasks" in r]
    (disable_index,) = [i for i, r in rules.items() if r.get("enabled") is False]
    assert rules[lane_index]["matchUpdateTypes"] == ["major", "minor", "patch"]
    assert rules[lane_index]["groupName"] == _GROUP
    assert rules[disable_index]["matchUpdateTypes"] == ["major"]
    assert rules[disable_index]["matchCurrentVersion"] == ">=1.0.0"
    assert disable_index > lane_index


def test_toolkit_0_x_major_override_only_renames_the_group() -> None:
    (override,) = [r for _, r in _toolkit_rules() if r.get("groupName") == _TOOLKIT_1_0]
    options = {k for k in override if k != "description" and not k.startswith("match")}
    assert options == {"groupName"}
    assert override["matchUpdateTypes"] == ["major"]
    assert override["matchCurrentVersion"] == "<1.0.0"
    assert override["matchManagers"] == ["custom.regex"]
