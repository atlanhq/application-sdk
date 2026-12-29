"""Renovate must move every generated-Python ruff pin with the ruff group.

``GENERATED_RUFF_VERSION`` and the documented ``poe generate`` task pin ruff in
files the pep621 and pre-commit managers never read. A regex manager in
renovate.json tracks them under depName ``ruff`` so the ``ruff`` group carries
them; without it every ruff bump PR fails test_pkl_contract_layout.py, and the
bot-branches ruleset refuses the human push that would fix it in place. These
tests fail if that manager stops matching any pin it has to move.
"""

from __future__ import annotations

import json
import re
from typing import Any, cast

import pkl_contract_layout as mod
import pr_title_convention
import pytest
from _workflows import REPO_ROOT

PINNED_FILES = (
    ".github/scripts/pkl_contract_layout.py",
    "application_sdk/pkl_version.py",
    "docs/guides/pkl-contracts.md",
    "contract-toolkit/README.md",
    ".claude/skills/make-contract/SKILL.md",
)


def _config() -> dict[str, Any]:
    return cast("dict[str, Any]", json.loads((REPO_ROOT / "renovate.json").read_text()))


def _manager() -> dict[str, Any]:
    managers = cast("list[dict[str, Any]]", _config()["customManagers"])
    matches = [m for m in managers if m.get("depNameTemplate") == "ruff"]
    assert len(matches) == 1, matches
    return matches[0]


def _covers(manager: dict[str, Any], rel: str) -> bool:
    return any(
        re.search(p.strip("/"), rel) for p in manager.get("managerFilePatterns", [])
    )


def _found(manager: dict[str, Any], rel: str) -> list[str]:
    text = (REPO_ROOT / rel).read_text(encoding="utf-8")
    # Renovate regex managers use JS named groups; Python spells them (?P<..>).
    return [
        m.group("currentValue")
        for pattern in manager["matchStrings"]
        for m in re.finditer(pattern.replace("(?<", "(?P<"), text)
    ]


def test_manager_joins_the_ruff_group_on_pypi():
    manager = _manager()
    assert manager["datasourceTemplate"] == "pypi"
    rules = cast("list[dict[str, Any]]", _config()["packageRules"])
    assert any(
        "ruff" in r.get("matchPackageNames", []) and r.get("groupName") == "ruff"
        for r in rules
    )


@pytest.mark.parametrize("rel", PINNED_FILES)
def test_manager_tracks_every_pin_at_the_generated_version(rel: str):
    manager = _manager()
    assert _covers(manager, rel), f"renovate.json's ruff manager does not read {rel}"
    found = _found(manager, rel)
    assert found, f"renovate.json's ruff manager matches no pin in {rel}"
    assert set(found) == {mod.GENERATED_RUFF_VERSION}, (rel, found)


@pytest.mark.parametrize("rel", PINNED_FILES)
def test_no_pin_escapes_the_manager(rel: str):
    """A ``ruff==X.Y.Z`` the manager's patterns miss would be left behind."""
    text = (REPO_ROOT / rel).read_text(encoding="utf-8")
    pins = re.findall(r"ruff==(\d+\.\d+\.\d+)", text)
    assert len(_found(_manager(), rel)) >= len(pins), (rel, pins)


def test_the_title_check_treats_every_pinned_file_as_a_dependency_file():
    """The ruff group's PR edits these files; the PR title check must not read
    one (the toolkit README) as a contract-toolkit core change (FND-6530)."""
    assert set(PINNED_FILES) <= pr_title_convention.RENOVATE_PIN_PATHS


def test_the_ruff_group_pr_is_not_a_toolkit_core_change():
    """#5752's files: manifests, the hook rev and every pinned file. A chore
    title must pass; the toolkit README must not demand feat(contract-toolkit)."""
    files = [".pre-commit-config.yaml", "pyproject.toml", "uv.lock", *PINNED_FILES]
    zone = pr_title_convention.classify_files(files)
    assert pr_title_convention.validate(zone, "chore(deps): update ruff") == (False, "")
    assert pr_title_convention.classify_files(["uv.lock", *PINNED_FILES]) == "deps"


def test_a_pinned_file_alone_keeps_its_zone():
    """Without a manifest beside it, a README edit is still a toolkit change."""
    assert pr_title_convention.classify_files(["contract-toolkit/README.md"]) == (
        "ct-core"
    )
