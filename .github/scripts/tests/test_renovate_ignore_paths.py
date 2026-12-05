"""Guard: the effective Renovate ignorePaths keeps the default test and example ignores (FND-5710).

Renovate declares ``ignorePaths`` as ``mergeable: false``: a config that sets it
replaces the inherited list instead of extending it. The resolution below
applies that rule in extends order: ``config:recommended``, then the fleet
preset, then this repo's ``renovate.json``.
"""

from __future__ import annotations

import fnmatch
import json
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[3]
_PRESET = _ROOT / "renovate-config/default.json"
_REPO = _ROOT / "renovate.json"
_PRESET_REF = "github>atlanhq/application-sdk//renovate-config/default.json"

# :ignoreModulesAndTests, which config:recommended extends (Renovate 44.3.2).
_RECOMMENDED_IGNORE_PATHS: list[str] = [
    "**/node_modules/**",
    "**/bower_components/**",
    "**/vendor/**",
    "**/examples/**",
    "**/__tests__/**",
    "**/test/**",
    "**/tests/**",
    "**/__fixtures__/**",
]


def _load(path: Path) -> dict[str, object]:
    data: dict[str, object] = json.loads(path.read_text())
    return data


def _effective(config: dict[str, object], inherited: list[str]) -> list[str]:
    # Replace semantics: a set key wins whole, an unset key inherits.
    own = config.get("ignorePaths")
    if own is None:
        return inherited
    assert isinstance(own, list)
    return [str(p) for p in own]


def _preset_effective() -> list[str]:
    preset = _load(_PRESET)
    assert preset["extends"] == ["config:recommended"]
    return _effective(preset, _RECOMMENDED_IGNORE_PATHS)


def _repo_effective() -> list[str]:
    repo = _load(_REPO)
    assert repo["extends"] == [_PRESET_REF]
    return _effective(repo, _preset_effective())


def test_preset_keeps_recommended_ignores_and_requirements() -> None:
    effective = _preset_effective()
    for path in [*_RECOMMENDED_IGNORE_PATHS, "requirements.txt"]:
        assert path in effective, path


def test_repo_keeps_recommended_ignores_and_requirements() -> None:
    # A repo override replaces the preset's list, so it must restate all of it.
    effective = _repo_effective()
    for path in [*_RECOMMENDED_IGNORE_PATHS, "requirements.txt"]:
        assert path in effective, path


def test_repo_still_ignores_contract_toolkit_examples() -> None:
    # renovate.json used to list contract-toolkit/examples/** itself, which
    # replaced the preset's list; **/examples/** from the preset covers it.
    probe = "contract-toolkit/examples/bundle/PklProject"
    assert any(fnmatch.fnmatch(probe, p) for p in _repo_effective())


def test_resolution_applies_replace_semantics() -> None:
    # Red-green control for _effective: a one-entry list must drop the rest.
    assert _effective(
        {"ignorePaths": ["requirements.txt"]}, _RECOMMENDED_IGNORE_PATHS
    ) == ["requirements.txt"]
    assert _effective({}, _RECOMMENDED_IGNORE_PATHS) == _RECOMMENDED_IGNORE_PATHS
