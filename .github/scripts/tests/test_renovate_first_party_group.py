"""Guard: the SDK and conformance lanes share one Renovate PR (FND-2868); the
contract-toolkit lane has its own (FND-5597), so a red SDK bump cannot hold it."""

from __future__ import annotations

import json
from pathlib import Path

_PRESET = Path(__file__).resolve().parents[3] / "renovate-config/default.json"
_GROUP = "atlan framework dependencies"
_TOOLKIT_GROUP = "app-contract-toolkit"


def _first_party_rules() -> list[dict]:
    rules = json.loads(_PRESET.read_text())["packageRules"]
    return [
        r
        for r in rules
        if r.get("enabled", True)
        and (
            r.get("matchPackageNames")
            in (["atlan-application-sdk"], ["atlan-application-sdk-conformance"])
            or r.get("matchDepNames") == ["app-contract-toolkit"]
        )
    ]


def _group_of(name: str) -> object:
    rules: list[dict[str, object]] = _first_party_rules()
    for rule in rules:
        names: object = rule.get("matchPackageNames") or rule.get("matchDepNames")
        if names == [name]:
            return rule.get("groupName")
    raise AssertionError(f"no first-party rule for {name}")


def _toolkit_rules() -> list[dict[str, object]]:
    rules: list[dict[str, object]] = json.loads(_PRESET.read_text())["packageRules"]
    return [r for r in rules if r.get("matchDepNames") == ["app-contract-toolkit"]]


def test_sdk_and_conformance_share_one_group_and_the_toolkit_has_its_own() -> None:
    rules = _first_party_rules()
    assert len(rules) == 3
    assert _group_of("atlan-application-sdk") == _GROUP
    assert _group_of("atlan-application-sdk-conformance") == _GROUP
    assert _group_of("app-contract-toolkit") == _TOOLKIT_GROUP
    assert {r.get("prPriority") for r in rules} == {10}
    assert not any("groupSlug" in r for r in rules)


def test_toolkit_lane_keeps_auto_merge_regeneration_and_disabled_majors() -> None:
    # FND-5597 moved the toolkit out of the framework group; it must keep what it
    # had there: auto-merge on green and the in-branch pkl-sync regeneration.
    # Majors stay disabled until FND-5568 enables the 0->1 rollout.
    toolkit = _toolkit_rules()
    enabled = [r for r in toolkit if r.get("enabled", True)]
    assert len(enabled) == 1
    lane = enabled[0]
    assert lane["matchUpdateTypes"] == ["minor", "patch"]
    assert lane["automerge"] is True
    assert lane["platformAutomerge"] is True
    assert (
        "renovate-pkl-sync --contract-dir contract --regenerate true --no-commit"
        in str(lane["postUpgradeTasks"])
    )
    disabled = [r.get("matchUpdateTypes") for r in toolkit if r.get("enabled") is False]
    assert disabled == [["major"]]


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
