"""The "Key Rules Enforced by Pre-commit" list names something that enforces each rule.

``docs/agents/coding-standards.md`` tells agents a hook will catch each listed
rule, so they do not check by hand. A rule listed there with nothing behind it
(a ruff code no select covers, a hook that does not exist) is a check nobody
runs. Each numbered rule must end with ``Enforced by: ruff `<CODE>``` or
``Enforced by: hook `<id>```, and this test holds that name to
``pyproject.toml`` and ``.pre-commit-config.yaml``.
"""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
DOC = REPO_ROOT / "docs" / "agents" / "coding-standards.md"
HEADING = "## Key Rules Enforced by Pre-commit"

_RULE = re.compile(r"^(\d+)\. (.*)$")
_ENFORCER = re.compile(r"Enforced by: (ruff|hook) `([^`]+)`")


def _rules() -> list[tuple[int, str]]:
    lines = DOC.read_text(encoding="utf-8").splitlines()
    start = lines.index(HEADING) + 1
    rules: list[tuple[int, str]] = []
    for line in lines[start:]:
        if line.startswith("## "):
            break
        match = _RULE.match(line)
        if match:
            rules.append((int(match.group(1)), match.group(2)))
    return rules


def _ruff_selected(code: str) -> bool:
    lint = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))[
        "tool"
    ]["ruff"]["lint"]
    selectors = [*lint.get("select", []), *lint.get("extend-select", [])]
    ignored = lint.get("ignore", [])
    return any(code.startswith(s) for s in selectors) and not any(
        code.startswith(i) for i in ignored
    )


def _hook_ids() -> set[str]:
    config = yaml.safe_load(
        (REPO_ROOT / ".pre-commit-config.yaml").read_text(encoding="utf-8")
    )
    return {hook["id"] for repo in config["repos"] for hook in repo["hooks"]}


def test_rules_are_numbered_once_each_in_order() -> None:
    numbers = [number for number, _ in _rules()]
    assert numbers, f"no numbered rules under {HEADING!r} in {DOC}"
    assert numbers == list(range(1, len(numbers) + 1))


def test_every_rule_names_a_selected_ruff_code_or_an_existing_hook() -> None:
    hooks = _hook_ids()
    problems: list[str] = []
    for number, text in _rules():
        match = _ENFORCER.search(text)
        if match is None:
            problems.append(f"rule {number} names no enforcer: {text}")
        elif match.group(1) == "ruff" and not _ruff_selected(match.group(2)):
            problems.append(
                f"rule {number}: ruff {match.group(2)} is not selected in pyproject.toml"
            )
        elif match.group(1) == "hook" and match.group(2) not in hooks:
            problems.append(
                f"rule {number}: hook {match.group(2)} is not in .pre-commit-config.yaml"
            )
    assert not problems, "\n".join(problems)


def test_ruff_selection_check_rejects_an_unselected_code() -> None:
    # Guards the guard: E501 (line length) is outside the select set, and the
    # ignored UP042 is inside the UP prefix, so both must read as unselected.
    assert _ruff_selected("E722")
    assert not _ruff_selected("E501")
    assert not _ruff_selected("UP042")
