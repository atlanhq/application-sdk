"""The runner's hand-wired F015 removed-config scan, driven through ``main``.

F015's deployment-file half is not a registered check: ``runner._collect``
calls ``scan_removed_config`` itself, outside the check registry, so the
registry tests never reach it and ``tests/test_preflight_lifetime.py`` only
exercises the scan function directly. These tests run the whole runner against
a fixture app whose deployment manifest still sets the inert
``ATLAN_PREFLIGHT_GATE_MODE`` override, and pin the three behaviours of that
block: it reports the finding when F015 is selected, it does not when F015 is
outside the selection, and ``--exclude`` drops the finding.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from conformance.suite import runner

_MANIFEST = "deploy/worker.yaml"


@pytest.fixture()
def app_repo(tmp_path: Path) -> Path:
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "atlan-demo-app"\nversion = "0.1.0"\n'
    )
    (tmp_path / "app").mkdir()
    (tmp_path / "app" / "main.py").write_text("VALUE = 1\n")
    manifest = tmp_path / _MANIFEST
    manifest.parent.mkdir()
    manifest.write_text(
        "env:\n"
        "  - name: ATLAN_PREFLIGHT_GATE_MODE\n"
        '    value: "enforce"\n'
        "  - name: OTHER\n"
        '    value: "1"\n'
    )
    return tmp_path


def _manifest_f015(repo: Path, *argv: str) -> list[tuple[str, int]]:
    """Run the runner over *repo*; return (file, line) of each F015 result."""
    out = repo / "out.sarif"
    runner.main(["--repo", str(repo), "--output", str(out), "--exit-zero", *argv])
    results = json.loads(out.read_text())["runs"][0]["results"]
    return [
        (
            r["locations"][0]["physicalLocation"]["artifactLocation"]["uri"],
            r["locations"][0]["physicalLocation"]["region"]["startLine"],
        )
        for r in results
        if r["ruleId"] == "F015"
    ]


def test_rule_f015_reports_the_removed_deployment_override(app_repo: Path) -> None:
    assert _manifest_f015(app_repo, "--rule", "F015") == [(_MANIFEST, 2)]


def test_default_run_reports_the_removed_deployment_override(app_repo: Path) -> None:
    """No --rule or --series: every in-scope rule is selected, F015 included."""
    assert _manifest_f015(app_repo) == [(_MANIFEST, 2)]


@pytest.mark.parametrize(
    "selection",
    [("--rule", "F001"), ("--series", "E")],
    ids=["other-preflight-rule", "other-series"],
)
def test_unselected_f015_does_not_scan_deployment_files(
    app_repo: Path, selection: tuple[str, str]
) -> None:
    """Only ``--series`` reaches the scan's own guard: under ``--rule`` the
    runner's later ``rule_ids`` post-filter would drop a stray F015 too, so the
    ``--rule`` case pins the end-to-end contract, not the guard itself."""
    assert _manifest_f015(app_repo, *selection) == []


@pytest.mark.parametrize("prefix", ["deploy/", _MANIFEST])
def test_exclude_drops_the_deployment_finding(app_repo: Path, prefix: str) -> None:
    assert _manifest_f015(app_repo, "--rule", "F015", "--exclude", prefix) == []
    # Control: an unrelated prefix leaves the finding in place.
    assert _manifest_f015(app_repo, "--rule", "F015", "--exclude", "tools/") == [
        (_MANIFEST, 2)
    ]
