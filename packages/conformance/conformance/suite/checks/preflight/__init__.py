"""Preflight conformance static checks.

Cross-file only: the module defines only ``scan_all``, which builds one shared
:class:`~._common.Registry` (single parse + import walk) then runs all rule
passes over it. Owns the ``F`` series and its leg of the fleet CI matrix.

Nothing here executes tests. F016 reads the scenario registrations under
``tests/unit/`` statically; whether those tests pass is the test gate's measure.
"""

from __future__ import annotations

import sys
from pathlib import Path

from conformance.suite.checks._ast_common import discover as discover_sources
from conformance.suite.checks._ast_common import make_cli_main
from conformance.suite.schema.findings import Finding

from . import (
    _contracts,
    _hard_gate_category,
    _lifetime,
    _metadata_parity,
    _reserved_gate,
    _retired_suppression,
    _scenarios,
    _untyped_failure,
    _warning_log,
)
from ._behaviours import is_cleared, with_remaining
from ._common import build_registry, coverage_findings

SERIES = "F"

__all__ = ["SERIES", "discover", "main", "scan_all"]


def discover(root: Path) -> list[Path]:
    """App sources, plus the ``tests/unit/`` modules F016 reads registrations from."""
    tests = root / "tests"
    scenario_modules = (
        [
            path
            for path in tests.rglob("*.py")
            if "__pycache__" not in path.parts
            and _scenarios.is_scenario_test_path(path.relative_to(root).as_posix())
        ]
        if tests.is_dir()
        else []
    )
    return sorted({*discover_sources(root), *scenario_modules})


def scan_all(paths: list[Path], root: Path) -> list[Finding]:
    """Run the static preflight passes over *paths*."""
    test_paths = [
        p
        for p in paths
        if _scenarios.is_scenario_test_path(p.relative_to(root).as_posix())
    ]
    reg = build_registry([p for p in paths if p not in set(test_paths)], root)
    findings: list[Finding] = []
    findings.extend(_reserved_gate.scan(reg))
    findings.extend(_untyped_failure.scan(reg))
    findings.extend(_metadata_parity.scan(reg))
    findings.extend(_warning_log.scan(reg))
    findings.extend(_contracts.scan(reg))
    findings.extend(_hard_gate_category.scan(reg))
    findings.extend(_lifetime.scan(reg))
    findings.extend(_retired_suppression.scan(reg))
    findings.extend(coverage_findings(reg))
    grade = _scenarios.grade(reg, build_registry(test_paths, root), root)
    findings.extend(grade.findings)
    # A value-level F019 gap names one property assert_preflight_result
    # asserts. Once the F016 scenarios that exercise that property are defined
    # for every input contract, the test gate is what proves it holds, so the
    # gap is closed here — each one on its own scenarios, not on the whole
    # matrix. A suppressed F016 finding still leaves its scenario undefined.
    # A gap that stands says which of its scenarios are still undefined.
    if _scenarios.declares_preflight(reg):
        findings = [
            with_remaining(f, grade.undefined)
            for f in findings
            if not is_cleared(f, grade.undefined)
        ]
    return findings


main = make_cli_main(
    scan_all=scan_all,
    description=(
        "Preflight-gate conformance (F-series): gate-name collision, duplicate "
        "preflight, typed failures, contract parity, actionable verdicts, probe "
        "lifetime and safe output (BLDX-1545, CONNECT-812)."
    ),
)

if __name__ == "__main__":
    sys.exit(main())
