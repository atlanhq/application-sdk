"""Guard: Renovate's release-age windows and the action-major review lane (FND-4651).

The windows are policy, recorded in docs/standards/ci.md under "Renovate
release-age windows": 7 days on GitHub Actions (the org baseline's full window),
and a recorded 3-day exception on the PyPI, pre-commit, pkl and lock-refresh
lanes. They are set in five places across four files, so this test resolves the
layered packageRules for representative dependencies and checks each lane.

The resolver mirrors Renovate's packageRules semantics for the matchers these
configs use: rules apply in order, preset first, and a later matching rule
overrides only the options it sets. A rule using any other matcher fails the
test rather than being read as matching, so a new matcher cannot silently turn a
rule into a no-op here.
"""

from __future__ import annotations

import fnmatch
import json
import re
from pathlib import Path
from typing import Any

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[3]
_PRESET = _REPO_ROOT / "renovate-config" / "default.json"
_REPO_CONFIG = _REPO_ROOT / "renovate.json"
_SELF_HOSTED = _REPO_ROOT / "renovate-config" / "self-hosted.js"
_LOCK_WORKFLOW = _REPO_ROOT / ".github" / "workflows" / "renovate-lock-cooldown.yaml"
_CI_STANDARD = _REPO_ROOT / "docs" / "standards" / "ci.md"

ACTIONS_WINDOW = "7 days"
EXCEPTION_WINDOW = "3 days"
EXCEPTION_SPAN = "P3D"

_KNOWN_MATCHERS = {
    "matchManagers",
    "matchDatasources",
    "matchPackageNames",
    "matchDepNames",
    "matchUpdateTypes",
    "matchFileNames",
    "matchCurrentVersion",
}

# matchCurrentVersion forms the resolver models: a single bound on a plain
# X.Y.Z version. Anything else fails the test rather than guessing.
_CURRENT_VERSION_RE = re.compile(r"^(?P<op>>=|<)(?P<version>\d+\.\d+\.\d+)$")

Dep = dict[str, str]

THIRD_PARTY_ACTION: Dep = {
    "manager": "github-actions",
    "datasource": "github-tags",
    "depName": "actions/checkout",
    "packageName": "actions/checkout",
}
FIRST_PARTY_ACTION: Dep = {
    "manager": "github-actions",
    "datasource": "github-tags",
    "depName": "atlanhq/application-sdk",
    "packageName": "atlanhq/application-sdk",
}
# astral-sh/setup-uv's `version:` input, as the github-actions manager extracts it.
SETUP_UV_INPUT: Dep = {
    "manager": "github-actions",
    "datasource": "github-releases",
    "depName": "astral-sh/uv",
    "packageName": "astral-sh/uv",
}
# The uv binary cache key in .github/actions/setup-deps/action.yaml.
UV_CACHE_KEY: Dep = {
    "manager": "custom.regex",
    "datasource": "github-releases",
    "depName": "astral-sh/uv",
    "packageName": "astral-sh/uv",
}
# `container:` / `services:` images the github-actions manager also extracts.
ACTION_DOCKER_IMAGE: Dep = {
    "manager": "github-actions",
    "datasource": "docker",
    "depName": "postgres",
    "packageName": "postgres",
}
# `runs-on:` labels: no release timestamp, so a hold would suppress them outright.
RUNNER_LABEL: Dep = {
    "manager": "github-actions",
    "datasource": "github-runners",
    "depName": "ubuntu",
    "packageName": "ubuntu",
}
PYPI_DEP: Dep = {
    "manager": "pep621",
    "datasource": "pypi",
    "depName": "httpx",
    "packageName": "httpx",
}
PKL: Dep = {
    "manager": "custom.regex",
    "datasource": "github-tags",
    "depName": "pkl",
    "packageName": "apple/pkl",
}
# The Pkl app-contract-toolkit pin, as the preset's own customManager extracts
# it; ``toolkit(version)`` sets the version the repo is on (FND-5568).
TOOLKIT: Dep = {
    "manager": "custom.regex",
    "datasource": "github-tags",
    "depName": "app-contract-toolkit",
    "packageName": "atlanhq/application-sdk",
}


def toolkit(current_version: str) -> Dep:
    return {**TOOLKIT, "currentVersion": current_version}


# An image in the local dev stack's compose file (FND-5353).
LOCAL_DEV_IMAGE: Dep = {
    "manager": "docker-compose",
    "datasource": "docker",
    "depName": "postgres",
    "packageName": "postgres",
    "packageFile": "local/temporal-auth/docker-compose.yml",
}
# The same image anywhere outside local/: a connector repo's compose file, or
# the production Dockerfile. Neither may pick up the local lane.
ROOT_COMPOSE_IMAGE: Dep = {**LOCAL_DEV_IMAGE, "packageFile": "docker-compose.yml"}
DOCKERFILE_IMAGE: Dep = {
    **LOCAL_DEV_IMAGE,
    "manager": "dockerfile",
    "packageFile": "Dockerfile",
}
PRE_COMMIT_HOOK: Dep = {
    "manager": "pre-commit",
    "datasource": "github-tags",
    "depName": "pycqa/isort",
    "packageName": "pycqa/isort",
}


def _rules() -> list[dict[str, Any]]:
    preset = json.loads(_PRESET.read_text())
    repo = json.loads(_REPO_CONFIG.read_text())
    assert "github>atlanhq/application-sdk//renovate-config/default.json" in repo.get(
        "extends", []
    ), "renovate.json no longer extends the preset; the layering below is wrong"
    return preset["packageRules"] + repo["packageRules"]


def _names_match(patterns: list[str], name: str) -> bool:
    positive = [p for p in patterns if not p.startswith("!")]
    negative = [p[1:] for p in patterns if p.startswith("!")]
    if any(fnmatch.fnmatchcase(name.lower(), p.lower()) for p in negative):
        return False
    return not positive or any(
        fnmatch.fnmatchcase(name.lower(), p.lower()) for p in positive
    )


def _version_tuple(version: str) -> tuple[int, ...]:
    return tuple(int(part) for part in version.split("."))


def _current_version_matches(range_: str, dep: Dep) -> bool:
    match = _CURRENT_VERSION_RE.fullmatch(range_)
    assert match, f"resolver does not model matchCurrentVersion {range_!r}"
    # Renovate does not match a rule on an unknown current version.
    if "currentVersion" not in dep:
        return False
    current = _version_tuple(dep["currentVersion"])
    bound = _version_tuple(match["version"])
    return current >= bound if match["op"] == ">=" else current < bound


def _matches(rule: dict[str, Any], dep: Dep, update_type: str) -> bool:
    unknown = {k for k in rule if k.startswith("match")} - _KNOWN_MATCHERS
    assert not unknown, f"resolver does not model {sorted(unknown)}: {rule}"
    file_name = dep.get("packageFile", ".github/workflows/ci.yaml")
    checks = [
        ("matchManagers", dep["manager"]),
        ("matchDatasources", dep["datasource"]),
        ("matchUpdateTypes", update_type),
    ]
    for key, value in checks:
        if key in rule and value not in rule[key]:
            return False
    if "matchPackageNames" in rule and not _names_match(
        rule["matchPackageNames"], dep["packageName"]
    ):
        return False
    if "matchDepNames" in rule and not _names_match(
        rule["matchDepNames"], dep["depName"]
    ):
        return False
    if "matchFileNames" in rule and not any(
        fnmatch.fnmatchcase(file_name, p) for p in rule["matchFileNames"]
    ):
        return False
    if "matchCurrentVersion" in rule and not _current_version_matches(
        rule["matchCurrentVersion"], dep
    ):
        return False
    return True


def resolve(dep: Dep, update_type: str) -> dict[str, Any]:
    merged: dict[str, Any] = {}
    for rule in _rules():
        if _matches(rule, dep, update_type):
            merged.update(
                {
                    k: v
                    for k, v in rule.items()
                    if not k.startswith("match") and k != "description"
                }
            )
    return merged


class TestActionsHoldSevenDays:
    @pytest.mark.parametrize("update_type", ["major", "minor", "patch"])
    @pytest.mark.parametrize(
        "dep",
        [THIRD_PARTY_ACTION, SETUP_UV_INPUT, UV_CACHE_KEY],
        ids=lambda d: d["manager"] + ":" + d["datasource"],
    )
    def test_third_party_action_lanes_wait_seven_days(
        self, dep: Dep, update_type: str
    ) -> None:
        assert resolve(dep, update_type).get("minimumReleaseAge") == ACTIONS_WINDOW

    @pytest.mark.parametrize("update_type", ["major", "minor", "patch"])
    def test_uv_cache_key_moves_with_the_setup_uv_input(self, update_type: str) -> None:
        """Both halves of one uv bump must be proposed, age alike, share a group
        and agree on auto-merge, or the key lands alone (or not at all) and
        test_setup_deps_uv_cache_key.py fails on the PR. Majors included: the
        preset once disabled every custom.regex major (FND-4903)."""
        key = resolve(UV_CACHE_KEY, update_type)
        install = resolve(SETUP_UV_INPUT, update_type)
        assert key.get("enabled", True) and install.get("enabled", True)
        assert key.get("minimumReleaseAge") == install.get("minimumReleaseAge")
        assert key.get("groupName") == install.get("groupName") == "github-actions"
        for option in ("automerge", "platformAutomerge"):
            assert key.get(option) == install.get(option), option

    def test_pkl_major_is_proposed_for_review(self) -> None:
        """The preset's app-contract-toolkit major rule must not reach other
        regex-managed deps: it once disabled pkl majors silently (FND-4903)."""
        config = resolve(PKL, "major")
        assert config.get("enabled", True) is True
        assert config.get("automerge") is False
        assert config.get("minimumReleaseAge") == EXCEPTION_WINDOW

    @pytest.mark.parametrize("update_type", ["major", "minor", "patch"])
    def test_first_party_actions_are_not_held(self, update_type: str) -> None:
        assert resolve(FIRST_PARTY_ACTION, update_type).get("minimumReleaseAge") is None

    @pytest.mark.parametrize(
        ("dep", "update_type"),
        [
            (THIRD_PARTY_ACTION, "digest"),
            (THIRD_PARTY_ACTION, "pinDigest"),
            (ACTION_DOCKER_IMAGE, "minor"),
            (RUNNER_LABEL, "minor"),
        ],
        ids=["digest", "pinDigest", "docker", "runner"],
    )
    def test_lanes_without_a_reliable_timestamp_are_not_held(
        self, dep: Dep, update_type: str
    ) -> None:
        """minimumReleaseAgeBehaviour defaults to timestamp-required: a hold on
        an update with no release timestamp suppresses it for good."""
        assert resolve(dep, update_type).get("minimumReleaseAge") is None


class TestActionMajorsAreReviewed:
    def test_action_major_is_not_auto_merged(self) -> None:
        config = resolve(THIRD_PARTY_ACTION, "major")
        assert config.get("automerge") is False
        assert config.get("platformAutomerge") is False
        # separateMajorMinor gives it renovate/major-github-actions, the slug the
        # fleet dashboard classifier reads as a human-review lane.
        assert config.get("groupName") == "github-actions"

    @pytest.mark.parametrize("update_type", ["minor", "patch", "digest"])
    def test_action_non_majors_still_auto_merge(self, update_type: str) -> None:
        config = resolve(THIRD_PARTY_ACTION, update_type)
        assert config.get("automerge") is True
        assert config.get("platformAutomerge") is True


class TestToolkitZeroToOneMajor:
    """FND-5568: the one 0.x -> 1.x toolkit major ships unattended on its own
    branch; every later major stays an opt-in migration."""

    _FRAMEWORK = "atlan framework dependencies"

    def test_zero_x_major_is_offered_on_its_own_auto_merged_lane(self) -> None:
        config = resolve(toolkit("0.41.0"), "major")
        assert config.get("enabled", True) is True
        assert config["groupName"] == "app-contract-toolkit 1.0"
        assert config["groupName"] != self._FRAMEWORK
        assert config["automerge"] is True
        assert config["platformAutomerge"] is True
        assert config.get("minimumReleaseAge") is None

    def test_zero_x_major_regenerates_like_the_minor_lane(self) -> None:
        major = resolve(toolkit("0.41.0"), "major")
        minor = resolve(toolkit("0.41.0"), "minor")
        assert major["postUpgradeTasks"] == minor["postUpgradeTasks"]
        for option in (
            "automergeType",
            "prPriority",
            "prConcurrentLimit",
            "branchConcurrentLimit",
            "rebaseWhen",
        ):
            assert major[option] == minor[option], option

    @pytest.mark.parametrize("current", ["1.0.0", "1.4.2", "2.0.0"])
    def test_majors_from_one_x_onward_stay_disabled(self, current: str) -> None:
        assert resolve(toolkit(current), "major").get("enabled") is False

    @pytest.mark.parametrize("current", ["0.41.0", "1.0.0"])
    @pytest.mark.parametrize("update_type", ["minor", "patch"])
    def test_non_majors_keep_the_framework_group(
        self, current: str, update_type: str
    ) -> None:
        config = resolve(toolkit(current), update_type)
        assert config.get("enabled", True) is True
        assert config["groupName"] == self._FRAMEWORK
        assert config["automerge"] is True

    @pytest.mark.parametrize(
        "dep",
        [PKL, UV_CACHE_KEY, {**TOOLKIT, "depName": "other-pkl-package"}],
        ids=["pkl", "uv-cache-key", "other-regex-dep"],
    )
    @pytest.mark.parametrize("current", ["0.41.0", "1.0.0"])
    def test_other_regex_majors_are_untouched(self, dep: Dep, current: str) -> None:
        # Every toolkit rule is scoped by depName: no other regex-managed
        # dependency's major joins the framework group, the 1.0 group or the
        # toolkit's postUpgradeTasks, whatever version it is on.
        config = resolve({**dep, "currentVersion": current}, "major")
        assert config.get("enabled", True) is True
        assert config.get("groupName") not in (
            self._FRAMEWORK,
            "app-contract-toolkit 1.0",
        )
        assert "postUpgradeTasks" not in config

    def test_preset_keeps_ignore_unstable_default(self) -> None:
        # contract-toolkit-v1.0.0-rc.N tags must never be offered: Renovate's
        # ignoreUnstable default (true) drops semver prereleases for a repo on a
        # stable version, so neither config may turn it off.
        def keys(node: Any) -> set[str]:
            if isinstance(node, dict):
                return set(node).union(*(keys(v) for v in node.values()))
            if isinstance(node, list):
                return set().union(*(keys(v) for v in node))
            return set()

        for path in (_PRESET, _REPO_CONFIG):
            assert "ignoreUnstable" not in keys(json.loads(path.read_text())), path
        # self-hosted.js is JS, not JSON: no option of that name may appear.
        assert "ignoreUnstable" not in _SELF_HOSTED.read_text()


class TestLocalDevImages:
    """The local dev images lane (FND-5353): non-major bumps of the images in
    local/ compose files auto-merge, majors wait for a human, tag bumps are
    held 7 days, and digests are not held (no per-digest timestamp)."""

    @pytest.mark.parametrize("update_type", ["minor", "patch", "digest"])
    def test_non_majors_auto_merge(self, update_type: str) -> None:
        config = resolve(LOCAL_DEV_IMAGE, update_type)
        assert config.get("enabled", True) is True
        assert config.get("automerge") is True
        assert config.get("platformAutomerge") is True
        assert config.get("automergeType") == "pr"
        assert config.get("groupName") == "local dev images"

    def test_major_is_reviewed(self) -> None:
        config = resolve(LOCAL_DEV_IMAGE, "major")
        assert config.get("enabled", True) is True
        assert config.get("automerge") is False
        assert config.get("platformAutomerge") is False
        # separateMajorMinor gives it renovate/major-local-dev-images.
        assert config.get("groupName") == "local dev images"

    @pytest.mark.parametrize("update_type", ["major", "minor", "patch"])
    def test_tag_bumps_wait_seven_days(self, update_type: str) -> None:
        assert (
            resolve(LOCAL_DEV_IMAGE, update_type).get("minimumReleaseAge")
            == ACTIONS_WINDOW
        )

    @pytest.mark.parametrize("update_type", ["digest", "pinDigest"])
    def test_digests_are_not_held(self, update_type: str) -> None:
        """No per-digest releaseTimestamp: under timestamp-required a hold
        could keep the update back for good instead of delaying it."""
        assert resolve(LOCAL_DEV_IMAGE, update_type).get("minimumReleaseAge") is None

    @pytest.mark.parametrize(
        "dep",
        [ROOT_COMPOSE_IMAGE, DOCKERFILE_IMAGE],
        ids=["root-compose", "dockerfile"],
    )
    @pytest.mark.parametrize("update_type", ["major", "minor", "patch", "digest"])
    def test_lane_stays_out_of_other_docker_files(
        self, dep: Dep, update_type: str
    ) -> None:
        """Connector repos and the production Dockerfile must not auto-merge."""
        config = resolve(dep, update_type)
        assert config.get("automerge") is None
        assert config.get("groupName") is None
        assert config.get("minimumReleaseAge") is None


class TestThreeDayException:
    @pytest.mark.parametrize(
        "dep", [PYPI_DEP, PKL, PRE_COMMIT_HOOK], ids=["pypi", "pkl", "pre-commit"]
    )
    def test_exception_lanes_use_the_recorded_window(self, dep: Dep) -> None:
        assert resolve(dep, "minor").get("minimumReleaseAge") == EXCEPTION_WINDOW

    def test_fleet_lock_refresh_uses_the_recorded_span(self) -> None:
        spans = set(re.findall(r"--window (P\w+)", _SELF_HOSTED.read_text()))
        assert spans == {EXCEPTION_SPAN}

    def test_sdk_lock_refresh_uses_the_recorded_span(self) -> None:
        spans = set(re.findall(r"--window (P\w+)", _LOCK_WORKFLOW.read_text()))
        assert spans == {EXCEPTION_SPAN}

    def test_the_exception_is_recorded(self) -> None:
        text = _CI_STANDARD.read_text()
        start = text.index("\n## Renovate release-age windows\n")
        section = text[start : text.index("\n## ", start + 1)]
        assert f"| {ACTIONS_WINDOW} |" in section
        assert f"| {EXCEPTION_WINDOW} |" in section
        windows = set(re.findall(r"\| (\d+ days) \|", section))
        assert windows == {ACTIONS_WINDOW, EXCEPTION_WINDOW}, (
            "the recorded table names a window no config is checked against"
        )
