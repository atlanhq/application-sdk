"""The fleet preset layered under an app's renovate.json lands each first-party
bump on the branch and auto-merge setting the fleet expects (FND-2868).

Renovate applies packageRules in order, preset first, and a later matching rule
overrides only the options it sets. The branch comes from ``groupSlug`` when one
is set, else from ``groupName``. A split in the app's own renovate.json only
works when nothing upstream pins the slug, so these tests evaluate the layered
result, not the preset alone.
"""

from __future__ import annotations

import fnmatch
import json
import re
from pathlib import Path

import pytest

from conformance.bootstrap.render import render

_PRESET = Path(__file__).resolve().parents[3] / "renovate-config" / "default.json"

SDK = {
    "depName": "atlan-application-sdk",
    "packageName": "atlan-application-sdk",
    "manager": "pep621",
    "datasource": "pypi",
}
CONFORMANCE = {
    "depName": "atlan-application-sdk-conformance",
    "packageName": "atlan-application-sdk-conformance",
    "manager": "pep621",
    "datasource": "pypi",
}
TOOLKIT = {
    "depName": "app-contract-toolkit",
    "packageName": "atlanhq/application-sdk",
    "manager": "custom.regex",
    "datasource": "github-tags",
}
_KNOWN_MATCHERS = {
    "matchPackageNames",
    "matchDepNames",
    "matchManagers",
    "matchDatasources",
    "matchUpdateTypes",
}


def _names_match(patterns: list[str], name: str) -> bool:
    positive = [p for p in patterns if not p.startswith("!")]
    negative = [p[1:] for p in patterns if p.startswith("!")]
    if any(fnmatch.fnmatchcase(name, p) for p in negative):
        return False
    return not positive or any(fnmatch.fnmatchcase(name, p) for p in positive)


def _matches(rule: dict, dep: dict, update_type: str) -> bool:
    unknown = {k for k in rule if k.startswith("match")} - _KNOWN_MATCHERS
    if unknown:
        raise AssertionError(
            f"layering model cannot evaluate {sorted(unknown)} in {rule!r}; teach _matches"
        )
    checks = {
        "matchPackageNames": dep["packageName"],
        "matchDepNames": dep["depName"],
    }
    for key, value in checks.items():
        if key in rule and not _names_match(rule[key], value):
            return False
    if "matchManagers" in rule and dep["manager"] not in rule["matchManagers"]:
        return False
    if "matchDatasources" in rule and dep["datasource"] not in rule["matchDatasources"]:
        return False
    if "matchUpdateTypes" in rule and update_type not in rule["matchUpdateTypes"]:
        return False
    return True


def _effective(repo_json: dict, dep: dict, update_type: str = "minor") -> dict:
    rules = json.loads(_PRESET.read_text())["packageRules"] + repo_json.get(
        "packageRules", []
    )
    config: dict = {}
    for rule in rules:
        if _matches(rule, dep, update_type):
            config.update(rule)
    return config


def _branch(config: dict, update_type: str = "minor") -> str:
    slug = config.get("groupSlug") or config.get("groupName") or ""
    slug = re.sub(r"[^a-z0-9]+", "-", slug.lower()).strip("-")
    if update_type == "major" and config.get("separateMajorMinor", True):
        slug = f"major-{slug}"
    return f"renovate/{slug}"


HARD = json.loads(render("renovate.json"))
SOFT = json.loads(render("renovate.json", automerge="false"))
GROUP_BRANCH = "renovate/atlan-framework-dependencies"
TOOLKIT_BRANCH = "renovate/app-contract-toolkit"


@pytest.mark.parametrize("dep", [SDK, CONFORMANCE], ids=lambda d: d["depName"])
def test_hard_mode_groups_sdk_and_conformance_and_auto_merges(dep: dict) -> None:
    config = _effective(HARD, dep)
    assert _branch(config) == GROUP_BRANCH
    assert config.get("automerge") is True


def test_hard_mode_puts_the_toolkit_on_its_own_auto_merged_branch() -> None:
    # FND-5597: a red SDK bump in the framework group must not hold the toolkit.
    config = _effective(HARD, TOOLKIT)
    assert _branch(config) == TOOLKIT_BRANCH
    assert config.get("automerge") is True


def test_soft_mode_splits_conformance_onto_its_own_auto_merged_branch() -> None:
    config = _effective(SOFT, CONFORMANCE)
    assert _branch(config) == "renovate/conformance-package"
    assert config.get("automerge") is True


def test_soft_mode_keeps_the_sdk_grouped_for_a_human() -> None:
    config = _effective(SOFT, SDK)
    assert _branch(config) == GROUP_BRANCH
    assert config.get("automerge") is False


def test_soft_mode_toolkit_has_its_own_branch_and_waits_for_a_human() -> None:
    config = _effective(SOFT, TOOLKIT)
    assert _branch(config) == TOOLKIT_BRANCH
    assert config.get("automerge") is False


def test_sdk_opt_out_recipe_splits_the_sdk_and_leaves_the_group_auto_merging() -> None:
    opt_out = {
        "packageRules": [
            {
                "matchPackageNames": ["atlan-application-sdk"],
                "groupName": "atlan-application-sdk",
                "automerge": False,
                "platformAutomerge": False,
            }
        ]
    }
    sdk = _effective(opt_out, SDK)
    assert _branch(sdk) == "renovate/atlan-application-sdk"
    assert sdk.get("automerge") is False
    conformance = _effective(opt_out, CONFORMANCE)
    assert _branch(conformance) == GROUP_BRANCH
    assert conformance.get("automerge") is True


def test_hard_mode_conformance_major_auto_merges() -> None:
    config = _effective(HARD, CONFORMANCE, "major")
    assert _branch(config, "major") == "renovate/major-atlan-framework-dependencies"
    assert config.get("automerge") is True


def test_soft_mode_conformance_major_waits_for_a_human() -> None:
    config = _effective(SOFT, CONFORMANCE, "major")
    assert _branch(config, "major") == "renovate/major-atlan-framework-dependencies"
    assert config.get("automerge") is False


@pytest.mark.parametrize("dep", [SDK, TOOLKIT], ids=lambda d: d["depName"])
def test_sdk_and_toolkit_majors_stay_disabled(dep: dict) -> None:
    assert _effective(HARD, dep, "major").get("enabled") is False


@pytest.mark.parametrize("repo_json", [HARD, SOFT], ids=["hard", "soft"])
def test_toolkit_major_rule_spares_other_regex_managed_deps(repo_json: dict) -> None:
    """The toolkit's major disable is scoped to its depName (FND-4903): an app's
    own customManager still gets majors, and nothing groups it with the toolkit."""
    app_pin = {
        "depName": "some-app-tool",
        "packageName": "example-org/some-app-tool",
        "manager": "custom.regex",
        "datasource": "github-tags",
    }
    config = _effective(repo_json, app_pin, "major")
    assert config.get("enabled", True) is True
    assert config.get("groupName") is None


def test_unknown_match_condition_fails_loudly() -> None:
    with pytest.raises(AssertionError, match="matchFileNames"):
        _matches({"matchFileNames": ["x"]}, SDK, "minor")
