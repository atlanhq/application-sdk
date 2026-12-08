"""Guard: the SDK, conformance and contract-toolkit lanes share one Renovate PR (FND-2868)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

_PRESET = Path(__file__).resolve().parents[3] / "renovate-config/default.json"
_GROUP = "atlan framework dependencies"


_TOOLKIT_1_0 = "app-contract-toolkit 1.0"


def _lane_rules() -> list[dict[str, Any]]:
    """Every enabled first-party rule that defines a PR lane (sets a groupName).

    Leaves out the major-disable rules and the toolkit's 0.x allowedVersions
    cap, which shape what is offered but open no PR of their own.
    """
    rules = json.loads(_PRESET.read_text())["packageRules"]
    return [
        r
        for r in rules
        if r.get("enabled", True)
        and "groupName" in r
        and (
            r.get("matchPackageNames")
            in (["atlan-application-sdk"], ["atlan-application-sdk-conformance"])
            or r.get("matchDepNames") == ["app-contract-toolkit"]
        )
    ]


def _first_party_rules() -> list[dict[str, Any]]:
    """The three rules of the grouped atlan framework dependencies lane."""
    return [r for r in _lane_rules() if r["groupName"] != _TOOLKIT_1_0]


def _toolkit_rule(update_types: list[str]) -> dict[str, Any]:
    (rule,) = [
        r
        for r in _lane_rules()
        if r.get("matchDepNames") == ["app-contract-toolkit"]
        and r.get("matchUpdateTypes") == update_types
    ]
    return rule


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


def test_lanes_are_the_framework_group_plus_the_toolkit_1_0_lane() -> None:
    # FND-5568: the only first-party lane outside the framework group is the
    # toolkit's 0 -> 1 major, so a red SDK half cannot hold it.
    assert sorted(r["groupName"] for r in _lane_rules()) == sorted(
        [_GROUP] * 3 + [_TOOLKIT_1_0]
    )


def test_toolkit_1_0_lane_mirrors_the_toolkit_minor_lane() -> None:
    major = _toolkit_rule(["major"])
    minor = _toolkit_rule(["minor", "patch"])
    assert major["matchCurrentVersion"] == "<1.0.0"
    assert major["matchManagers"] == minor["matchManagers"]
    shared = {
        k: v
        for k, v in minor.items()
        if k not in ("description", "groupName") and not k.startswith("match")
    }
    assert {k: major.get(k) for k in shared} == shared
    assert not any("groupSlug" in r for r in (major, minor))


def test_toolkit_majors_from_1_x_stay_disabled() -> None:
    rules = json.loads(_PRESET.read_text())["packageRules"]
    (disabled,) = [
        r
        for r in rules
        if r.get("matchDepNames") == ["app-contract-toolkit"]
        and r.get("enabled") is False
    ]
    assert disabled["matchUpdateTypes"] == ["major"]
    assert disabled["matchCurrentVersion"] == ">=1.0.0"


def test_toolkit_0_x_cap_is_lookup_only() -> None:
    # allowedVersions is a lookup option: Renovate rejects it beside
    # matchUpdateTypes, so the <2.0.0 cap lives in a rule of its own.
    rules = json.loads(_PRESET.read_text())["packageRules"]
    (cap,) = [
        r
        for r in rules
        if r.get("matchDepNames") == ["app-contract-toolkit"] and "allowedVersions" in r
    ]
    assert cap["allowedVersions"] == "<2.0.0"
    assert cap["matchCurrentVersion"] == "<1.0.0"
    assert "matchUpdateTypes" not in cap
