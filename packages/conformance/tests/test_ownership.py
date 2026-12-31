"""Findings in vendored source and in nested packages that cannot use the SDK."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from conformance.suite.ownership import (
    SDK_ONLY_RULES,
    VENDORED_EXEMPT_RULES,
    apply_ownership,
)
from conformance.suite.rules import CATALOG
from conformance.suite.schema.findings import Finding


def _finding(rule_id: str, file: str) -> Finding:
    return Finding(rule_id=rule_id, file=file, line=1, column=1, message="m")


def _write(root: Path, name: str, text: str = "x\n") -> None:
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def test_vendored_style_finding_is_suppressed_with_a_reason(tmp_path: Path) -> None:
    _write(tmp_path, "app/vendor/README.md", "Copied from upstream at 1.2.3\n")
    [result] = apply_ownership([_finding("E004", "app/vendor/lib/client.py")], tmp_path)
    assert result.suppressed
    assert "app/vendor/" in (result.suppression_justification or "")


@pytest.mark.parametrize("name", ["LICENSE", "NOTICE.txt", "UPSTREAM.md"])
def test_any_provenance_file_counts(tmp_path: Path, name: str) -> None:
    _write(tmp_path, f"third_party/{name}")
    [result] = apply_ownership([_finding("L001", "third_party/a.py")], tmp_path)
    assert result.suppressed


def test_vendor_directory_without_provenance_is_repo_code(tmp_path: Path) -> None:
    _write(tmp_path, "app/vendor/client.py")
    [result] = apply_ownership([_finding("E004", "app/vendor/client.py")], tmp_path)
    assert not result.suppressed


def test_empty_provenance_file_does_not_count(tmp_path: Path) -> None:
    _write(tmp_path, "app/vendor/README.md", "")
    [result] = apply_ownership([_finding("E004", "app/vendor/client.py")], tmp_path)
    assert not result.suppressed


def test_provenance_elsewhere_does_not_count(tmp_path: Path) -> None:
    """The repo's own README sits above the vendor directory, not in it."""
    _write(tmp_path, "README.md")
    _write(tmp_path, "app/vendor/lib/README.md")
    [result] = apply_ownership([_finding("E004", "app/vendor/lib/a.py")], tmp_path)
    assert not result.suppressed


def test_code_next_to_the_vendor_directory_still_reports(tmp_path: Path) -> None:
    _write(tmp_path, "app/vendor/README.md")
    [result] = apply_ownership([_finding("E004", "app/vendor_client.py")], tmp_path)
    assert not result.suppressed


@pytest.mark.parametrize(
    "rule_id", ["E013", "E017", "L010", "L012", "L013", "O007", "O008", "P071", "S001"]
)
def test_security_and_breakage_rules_still_report_when_vendored(
    tmp_path: Path, rule_id: str
) -> None:
    _write(tmp_path, "app/vendor/README.md")
    [result] = apply_ownership([_finding(rule_id, "app/vendor/a.py")], tmp_path)
    assert not result.suppressed


def test_author_suppression_keeps_its_own_reason(tmp_path: Path) -> None:
    _write(tmp_path, "app/vendor/README.md")
    original = Finding(
        rule_id="E004",
        file="app/vendor/a.py",
        line=1,
        column=1,
        message="m",
        suppressed=True,
        suppression_justification="patched locally",
    )
    assert apply_ownership([original], tmp_path) == [original]
    [result] = apply_ownership([original], tmp_path)
    assert result.suppression_justification == "patched locally"


_SDK_FREE = '[project]\nname = "engine"\ndependencies = ["pyarrow>=16"]\n'


@pytest.mark.parametrize("rule_id", sorted(SDK_ONLY_RULES))
def test_sdk_only_rule_does_not_apply_in_an_sdk_free_package(
    tmp_path: Path, rule_id: str
) -> None:
    _write(tmp_path, "packages/engine/pyproject.toml", _SDK_FREE)
    finding = _finding(rule_id, "packages/engine/src/engine/core.py")
    assert apply_ownership([finding], tmp_path) == []


def test_other_rules_still_apply_in_an_sdk_free_package(tmp_path: Path) -> None:
    _write(tmp_path, "packages/engine/pyproject.toml", _SDK_FREE)
    finding = _finding("E004", "packages/engine/src/engine/core.py")
    assert apply_ownership([finding], tmp_path) == [finding]


@pytest.mark.parametrize(
    "pyproject",
    [
        pytest.param(
            '[project]\nname = "e"\ndependencies = ["atlan-application-sdk[sql]>=3"]\n',
            id="depends-on-the-sdk",
        ),
        pytest.param(
            '[project]\nname = "e"\n[project.optional-dependencies]\n'
            'app = ["Atlan_Application_SDK>=3"]\n',
            id="optional-sdk-dependency",
        ),
        pytest.param(
            '[project]\nname = "e"\ndynamic = ["dependencies"]\n', id="dynamic"
        ),
        pytest.param(
            '[project]\nname = "e"\ndynamic = ["optional-dependencies"]\n',
            id="dynamic-extras",
        ),
        pytest.param("[tool.ruff]\nline-length = 100\n", id="no-project-table"),
        pytest.param("[project\n", id="unparseable"),
    ],
)
def test_nested_package_that_may_use_the_sdk_still_reports(
    tmp_path: Path, pyproject: str
) -> None:
    _write(tmp_path, "packages/engine/pyproject.toml", pyproject)
    finding = _finding("E012", "packages/engine/src/core.py")
    assert apply_ownership([finding], tmp_path) == [finding]


@pytest.mark.parametrize("rule_id", sorted(SDK_ONLY_RULES))
def test_sdk_only_rule_does_not_apply_in_a_databricks_notebook(
    tmp_path: Path, rule_id: str
) -> None:
    _write(tmp_path, "app/nb.py", "# Databricks notebook source\r\nimport logging\n")
    assert apply_ownership([_finding(rule_id, "app/nb.py")], tmp_path) == []


def test_other_rules_still_apply_in_a_databricks_notebook(tmp_path: Path) -> None:
    _write(tmp_path, "app/nb.py", "# Databricks notebook source\nx = 1\n")
    finding = _finding("E004", "app/nb.py")
    assert apply_ownership([finding], tmp_path) == [finding]


@pytest.mark.parametrize(
    "text",
    [
        "import logging\n# Databricks notebook source\n",
        '"""Uploads the Databricks notebook source."""\n',
        "# Databricks notebook source loader\n",
    ],
)
def test_file_that_only_mentions_a_notebook_still_reports(
    tmp_path: Path, text: str
) -> None:
    _write(tmp_path, "app/nb.py", text)
    finding = _finding("E012", "app/nb.py")
    assert apply_ownership([finding], tmp_path) == [finding]


@pytest.mark.parametrize("rule_id", sorted(SDK_ONLY_RULES))
def test_vendored_copy_in_an_sdk_free_package_stays_visible(
    tmp_path: Path, rule_id: str
) -> None:
    _write(tmp_path, "packages/e/pyproject.toml", '[project]\nname = "e"\n')
    _write(tmp_path, "packages/e/vendor/README.md")
    [result] = apply_ownership([_finding(rule_id, "packages/e/vendor/a.py")], tmp_path)
    assert result.suppressed


def test_comment_naming_the_sdk_is_not_a_dependency(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "packages/engine/pyproject.toml",
        "# never depends on atlan-application-sdk\n" + _SDK_FREE,
    )
    finding = _finding("E012", "packages/engine/src/core.py")
    assert apply_ownership([finding], tmp_path) == []


def test_root_pyproject_is_never_treated_as_nested(tmp_path: Path) -> None:
    """A repo whose own pyproject lacks the SDK is D001's problem, not an exemption."""
    _write(tmp_path, "pyproject.toml", _SDK_FREE)
    finding = _finding("E012", "app/core.py")
    assert apply_ownership([finding], tmp_path) == [finding]


def test_exempt_ids_exist_in_the_catalog() -> None:
    known = set(CATALOG)
    assert VENDORED_EXEMPT_RULES <= known
    assert SDK_ONLY_RULES <= known


def test_runner_applies_ownership(tmp_path: Path) -> None:
    from conformance.suite import runner

    _write(tmp_path, "pyproject.toml", '[project]\nname = "atlan-x-app"\n')
    _write(tmp_path, "app/vendor/README.md")
    _write(tmp_path, "app/vendor/a.py", "try:\n    f()\nexcept:\n    pass\n")
    report = tmp_path / "out.sarif"
    code = runner.main(
        ["--repo", str(tmp_path), "--series", "E", "--output", str(report)]
    )
    [run] = json.loads(report.read_text(encoding="utf-8"))["runs"]
    assert code == 0
    assert run["results"] and all(r["suppressions"] for r in run["results"])
