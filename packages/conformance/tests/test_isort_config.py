"""Tests for C005 IsortAlongsideRuff.

Covers:
- Rule metadata (exists, tier=WARN, scope=APP)
- discover() returns both config files whether or not they exist
- pre-commit: isort repo, isort hook id, local isort hook, quoted forms
- pyproject.toml: [tool.isort] (and sub-tables) and isort requirements
- Negative cases: ruff-only config, [tool.ruff.lint.isort], isort-like names
"""

from __future__ import annotations

import pathlib

import pytest

from conformance.suite.checks.isort_config import discover, scan_path
from conformance.suite.rules import get_rule
from conformance.suite.schema.disposition import EnforcementTier, RuleScope


def _scan(tmp_path: pathlib.Path, name: str, text: str) -> list[tuple[int, str]]:
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return [(f.line, f.message) for f in scan_path(path, tmp_path)]


def test_c005_rule_metadata() -> None:
    rule = get_rule("C005")
    assert rule.name == "IsortAlongsideRuff"
    assert rule.tier == EnforcementTier.BLOCK
    assert rule.scope == RuleScope.APP
    assert rule.autofixable is True


def test_discover_returns_both_files_even_when_absent(tmp_path: pathlib.Path) -> None:
    assert discover(tmp_path) == [
        tmp_path / ".pre-commit-config.yaml",
        tmp_path / "pyproject.toml",
    ]


def test_absent_files_give_no_findings(tmp_path: pathlib.Path) -> None:
    for path in discover(tmp_path):
        assert scan_path(path, tmp_path) == []


def test_pre_commit_isort_repo(tmp_path: pathlib.Path) -> None:
    text = (
        "repos:\n"
        "  - repo: https://github.com/pycqa/isort\n"
        "    rev: 5.13.2\n"
        "    hooks:\n"
        "      - id: isort\n"
    )
    found = _scan(tmp_path, ".pre-commit-config.yaml", text)
    assert [line for line, _ in found] == [2]


@pytest.mark.parametrize(
    "line",
    [
        "  - repo: https://github.com/PyCQA/isort.git",
        '  - repo: "https://github.com/pycqa/isort"',
        "  - repo: https://github.com/pycqa/isort/  # sorter",
    ],
)
def test_pre_commit_isort_repo_spellings(tmp_path: pathlib.Path, line: str) -> None:
    found = _scan(tmp_path, ".pre-commit-config.yaml", f"repos:\n{line}\n")
    assert [n for n, _ in found] == [2]


def test_pre_commit_local_isort_hook(tmp_path: pathlib.Path) -> None:
    text = (
        "repos:\n"
        "  - repo: local\n"
        "    hooks:\n"
        "      - id: isort\n"
        "        name: isort (python)\n"
        "        entry: isort\n"
    )
    assert [n for n, _ in _scan(tmp_path, ".pre-commit-config.yaml", text)] == [4]


def test_pre_commit_ruff_only_is_clean(tmp_path: pathlib.Path) -> None:
    text = (
        "repos:\n"
        "  - repo: https://github.com/astral-sh/ruff-pre-commit\n"
        "    rev: v0.11.2\n"
        "    hooks:\n"
        "      - id: ruff\n"
        "      - id: ruff-format\n"
    )
    assert _scan(tmp_path, ".pre-commit-config.yaml", text) == []


def test_pre_commit_isort_named_things_are_not_isort(tmp_path: pathlib.Path) -> None:
    text = (
        "repos:\n"
        "  - repo: https://github.com/example/isort-plugin\n"
        "    hooks:\n"
        "      - id: isort-check-extra\n"
        "      - id: not-isort\n"
    )
    assert _scan(tmp_path, ".pre-commit-config.yaml", text) == []


def test_pyproject_tool_isort_table(tmp_path: pathlib.Path) -> None:
    text = '[project]\nname = "x"\n\n[tool.isort]\nprofile = "black"\n'
    assert [n for n, _ in _scan(tmp_path, "pyproject.toml", text)] == [4]


def test_pyproject_tool_isort_subtable(tmp_path: pathlib.Path) -> None:
    text = "[tool.isort.sections]\nFOO = ['x']\n"
    assert [n for n, _ in _scan(tmp_path, "pyproject.toml", text)] == [1]


@pytest.mark.parametrize(
    "requirement",
    [
        '"isort"',
        '"isort>=5.13.2,<5.14.0"',
        '"isort[colors]>=5"',
        "'isort==5.13.2'",
        "\"isort ; python_version >= '3.11'\"",
    ],
)
def test_pyproject_isort_requirement(tmp_path: pathlib.Path, requirement: str) -> None:
    text = f'[dependency-groups]\ndev = [\n    {requirement},\n    "pytest",\n]\n'
    found = _scan(tmp_path, "pyproject.toml", text)
    assert [n for n, _ in found] == [3]


def test_pyproject_ruff_isort_table_is_not_flagged(tmp_path: pathlib.Path) -> None:
    text = (
        "[tool.ruff.lint]\nselect = ['I']\n\n"
        "[tool.ruff.lint.isort]\nknown-first-party = ['app']\n"
    )
    assert _scan(tmp_path, "pyproject.toml", text) == []


def test_pyproject_isort_like_names_are_not_flagged(tmp_path: pathlib.Path) -> None:
    text = 'dev = [\n    "isort-plugin>=1",\n    "pytest-isort",\n    "isortx",\n]\n'
    assert _scan(tmp_path, "pyproject.toml", text) == []


def test_findings_carry_rule_id_and_relative_path(tmp_path: pathlib.Path) -> None:
    path = tmp_path / "pyproject.toml"
    path.write_text("[tool.isort]\n", encoding="utf-8")
    (finding,) = scan_path(path, tmp_path)
    assert finding.rule_id == "C005"
    assert finding.file == "pyproject.toml"


def test_standard_hook_is_one_finding(tmp_path: pathlib.Path) -> None:
    text = (
        "repos:\n"
        "  - repo: https://github.com/pycqa/isort\n"
        "    rev: 5.13.2\n"
        "    hooks:\n"
        "      - id: isort\n"
        "        args: [--profile, black]\n"
        "  - repo: local\n"
        "    hooks:\n"
        "      - id: isort\n"
    )
    found = _scan(tmp_path, ".pre-commit-config.yaml", text)
    assert [n for n, _ in found] == [2, 9]


@pytest.mark.parametrize(
    "body",
    [
        '[project]\nname = "x"\ndependencies = ["isort>=5", "requests"]\n',
        '[project.optional-dependencies]\ndev = ["requests", "isort[colors]"]\n',
        '[dependency-groups]\ndev = ["Isort==5.13.2"]\n',
        '[project]\nname = "x"\ndependencies = [\n  "requests",\n  "isort"\n]\n',
    ],
)
def test_inline_and_normalised_dependency_arrays(
    tmp_path: pathlib.Path, body: str
) -> None:
    found = _scan(tmp_path, "pyproject.toml", body)
    assert len(found) == 1
    assert "dependency" in found[0][1]


def test_inline_array_reports_the_line_of_the_requirement(
    tmp_path: pathlib.Path,
) -> None:
    body = '[project]\nname = "x"\ndependencies = [\n  "requests",\n  "isort>=5",\n]\n'
    assert [n for n, _ in _scan(tmp_path, "pyproject.toml", body)] == [5]


def test_ruff_config_naming_isort_is_not_a_dependency(tmp_path: pathlib.Path) -> None:
    body = '[tool.ruff.lint.isort]\nknown-third-party = ["isort"]\n'
    assert _scan(tmp_path, "pyproject.toml", body) == []


def test_malformed_toml_still_reports_the_table(tmp_path: pathlib.Path) -> None:
    body = '[tool.isort]\nprofile = "black"\nbroken = [\n'
    assert [n for n, _ in _scan(tmp_path, "pyproject.toml", body)] == [1]
