"""The setup-deps uv binary cache must be keyed on the uv version it installs.

The key and the ``astral-sh/setup-uv`` ``version:`` input are two literals in
.github/actions/setup-deps/action.yaml. They drifted once (key 0.11.21, install
0.13.4), after which every run restored a uv binary setup-uv then ignored.
Renovate bumps the install through its github-actions manager and the key
through a regex manager in renovate.json, grouped into one PR by a packageRule;
these tests keep both halves honest.
"""

from __future__ import annotations

import json
import re

import pytest
from _workflows import ACTIONS, REPO_ROOT, load_workflow, steps

ACTION = ACTIONS / "setup-deps" / "action.yaml"
ACTION_REL = ".github/actions/setup-deps/action.yaml"


def _step(predicate) -> dict:
    matches = [s for s in steps(load_workflow(ACTION)) if predicate(s)]
    assert len(matches) == 1, matches
    return matches[0]


def _installed_version() -> str:
    step = _step(lambda s: str(s.get("uses", "")).startswith("astral-sh/setup-uv@"))
    return str(step["with"]["version"])


def _cache_key(step_id: str = "cache-uv-bin") -> str:
    return str(_step(lambda s: s.get("id") == step_id)["with"]["key"])


def _uv_key_manager() -> dict:
    managers = json.loads((REPO_ROOT / "renovate.json").read_text())["customManagers"]
    matches = [
        m
        for m in managers
        if any(
            re.search(p.strip("/"), ACTION_REL)
            for p in m.get("managerFilePatterns", [])
        )
    ]
    assert len(matches) == 1, matches
    return matches[0]


def test_cache_key_names_the_installed_uv_version():
    assert _cache_key().endswith(f"-{_installed_version()}")


@pytest.mark.parametrize("step_id", ["cache-uv-bin", "cache-venv"])
def test_cache_key_names_the_runner_arch(step_id):
    # Both entries hold architecture-specific binaries (the uv executable; the
    # venv's compiled native wheels). Without runner.arch, an ARM job and an
    # x64 job on the same OS (and Python patch) share a key, and the restored
    # native extensions fail at import with an error that never names the cache.
    key = _cache_key(step_id)
    assert "${{ runner.arch }}" in key, key


def test_renovate_regex_manager_tracks_the_key_under_the_install_dep_name():
    manager = _uv_key_manager()
    # Renovate regex managers use JS named groups; Python spells them (?P<..>).
    pattern = manager["matchStrings"][0].replace("(?<", "(?P<")
    found = re.search(pattern, ACTION.read_text())
    assert found, "renovate.json's uv cache-key manager no longer matches the key"
    assert found.group("currentValue") == _installed_version()
    # Same depName as the github-actions manager's setup-uv extraction, so
    # the grouping rule below can select it.
    assert manager["depNameTemplate"] == "astral-sh/uv"


def _preset_github_actions_group_rule() -> dict:
    preset = json.loads((REPO_ROOT / "renovate-config/default.json").read_text())
    matches = [
        r
        for r in preset["packageRules"]
        if r.get("matchManagers") == ["github-actions"]
        and r.get("groupName") == "github-actions"
    ]
    assert len(matches) == 1, matches
    return matches[0]


def test_renovate_groups_the_key_bump_with_the_install_bump():
    # The preset's github-actions group matches by manager, so a shared
    # depName alone left the key bump out of the github-actions PR.
    rules = json.loads((REPO_ROOT / "renovate.json").read_text())["packageRules"]
    matches = [
        r
        for r in rules
        if "custom.regex" in r.get("matchManagers", [])
        and "astral-sh/uv" in r.get("matchDepNames", [])
        # The release-age rule for the same dep (FND-4651) sets no group;
        # test_renovate_release_age_policy.py checks the two halves age alike.
        and "groupName" in r
    ]
    assert len(matches) == 1, matches
    rule = matches[0]
    preset = _preset_github_actions_group_rule()
    assert rule["groupName"] == preset["groupName"]
    # A group auto-merges only when every member does.
    for key in ("automerge", "automergeType", "platformAutomerge"):
        assert rule.get(key) == preset.get(key), key
