"""No Python module under the repo's test roots is over 1,500 lines.

``docs/agents/testing.md`` sets the limit. Before this guard it held for
nothing: 19 modules under ``tests/unit`` were over it, and new tests kept
landing in the largest ones (FND-4679, FND-5242). When a module grows past the
limit, split it by the area it covers and move shared handlers and factories
into a support module beside it, as ``tests/unit/handler/test_service_*.py``
share ``_service_support.py``.

The guard covers every test root, not only ``tests/unit``: the CI script tests
under ``.github/scripts/tests`` and the conformance package's tests under
``packages/conformance/tests`` (FND-5651). The files there that were already
over the limit are listed in ``_BASELINE`` with their line count. A listed file
may not grow, an unlisted file may not cross the limit, and an entry fails as
stale once its file is back under the limit or gone, so the list only shrinks.
When you shrink a listed file, lower its count to the new length.

Every ``.py`` file counts, not only ``test_*.py``: a support module or a
``conftest.py`` that absorbs a split is held to the same limit.

The guard lives here, in the CI script tests, and not in ``tests/unit``,
because it reads every test root and must run whichever one a PR touches
(FND-5877). ``sdk-gate.yaml`` runs ``tests/unit`` only when its ``sdk`` filter
matches, and a change under ``packages/conformance/tests`` or
``.github/scripts/tests`` does not match it. A conformance-only PR grew a
baselined file that way, merged without the guard running, and broke it for
every later SDK PR. ``scripts-tests.yaml`` has no path filter, so this suite
runs on every PR; ``test_this_guard_runs_on_every_pr`` holds it to that.
"""

from __future__ import annotations

import functools
from pathlib import Path

import pytest
import yaml

_REPO = Path(__file__).resolve().parents[3]
_ROOTS = ("tests/unit", ".github/scripts/tests", "packages/conformance/tests")
_MAX_LINES = 1500

#: Files over the limit when the guard was widened to every test root, with
#: their line count then. Counts may only go down; see the module docstring.
_BASELINE: dict[str, int] = {
    ".github/scripts/tests/test_check_symbol_removals.py": 1514,
    ".github/scripts/tests/test_e2e_tenant_app.py": 4549,
    ".github/scripts/tests/test_e2e_tenant_lease.py": 1808,
    ".github/scripts/tests/test_gate_enforcement_scan.py": 2095,
    ".github/scripts/tests/test_pr_test_command.py": 2093,
    ".github/scripts/tests/test_renovate_approval_conditions.py": 2066,
    ".github/scripts/tests/test_renovate_uv_lock_bounded.py": 1739,
    ".github/scripts/tests/test_review_approval_reconcile.py": 1540,
    "packages/conformance/tests/test_bootstrap.py": 3634,
    "packages/conformance/tests/test_bootstrap_connector_reviewer.py": 1758,
    "packages/conformance/tests/test_bootstrap_extract.py": 1751,
    "packages/conformance/tests/test_contract_compat.py": 3179,
    "packages/conformance/tests/test_dependency_conformance.py": 4314,
    "packages/conformance/tests/test_deprecation.py": 2672,
    "packages/conformance/tests/test_determinism.py": 1649,
    "packages/conformance/tests/test_error_handling.py": 9220,
    "packages/conformance/tests/test_logging.py": 3807,
    "packages/conformance/tests/test_manifest_contract_config_keys.py": 1627,
    "packages/conformance/tests/test_prescriptions.py": 5150,
    "packages/conformance/tests/test_sdr.py": 2060,
}


def _line_count(path: Path) -> int:
    with path.open("rb") as fh:
        return sum(1 for _ in fh)


@functools.cache
def _module_sizes() -> dict[str, int]:
    sizes: dict[str, int] = {}
    for root in _ROOTS:
        base = _REPO / root
        # A moved or renamed root would otherwise leave nothing to scan, and
        # the guard would pass on an empty list.
        assert base.is_dir(), f"test root {root} is gone; update _ROOTS"
        for path in base.rglob("*.py"):
            if "__pycache__" not in path.parts:
                sizes[path.relative_to(_REPO).as_posix()] = _line_count(path)
    return sizes


def test_no_test_module_exceeds_the_line_limit() -> None:
    oversized = sorted(
        (path, lines)
        for path, lines in _module_sizes().items()
        if lines > _BASELINE.get(path, _MAX_LINES)
    )
    assert not oversized, (
        f"test modules over {_MAX_LINES} lines, or a baselined module that "
        f"grew: {oversized}. Split each by the area it covers, with shared "
        "helpers in a support module beside it (docs/agents/testing.md)."
    )


@pytest.mark.parametrize("path", sorted(_BASELINE))
def test_every_baselined_module_is_still_over_the_limit(path: str) -> None:
    """An entry for a file back under the limit would let it grow again."""
    lines = _module_sizes().get(path)
    assert lines is not None and lines > _MAX_LINES, (
        f"{path} is {'gone' if lines is None else f'{lines} lines'}; "
        "remove it from _BASELINE"
    )


def test_this_guard_runs_on_every_pr() -> None:
    """An unconditional job runs this module on every PR, unfiltered.

    A path filter on the workflow would bring back the gap this module was
    moved here to close: a PR touching only one test root would skip the guard
    for it. A job-level ``if:`` would do the same for the PRs it skips, which
    is why the guard has its own job: the suite's ``pytest`` job skips
    ``bump-version`` branches, and nothing stops one from touching a test root.
    """
    workflow = yaml.safe_load(
        (_REPO / ".github/workflows/scripts-tests.yaml").read_text(encoding="utf-8")
    )
    # Since FND-5739 SDK Gate calls this workflow on every PR to main and every
    # merge-queue entry; it has no trigger of its own. PyYAML reads the bare
    # key `on` as the boolean True.
    assert list(workflow[True]) == ["workflow_call"], workflow[True]
    gate = yaml.safe_load(
        (_REPO / ".github/workflows/sdk-gate.yaml").read_text(encoding="utf-8")
    )
    triggers = gate[True]
    assert "pull_request" in triggers and "merge_group" in triggers, triggers
    # `branches: [main]` is the gate's own scope (only a PR to main can merge
    # there, and the queue re-runs it); a path filter would bring the gap back.
    pr_trigger = triggers["pull_request"] or {}
    assert not {"paths", "paths-ignore"} & set(pr_trigger), pr_trigger
    caller = gate["jobs"]["scripts-tests"]
    assert caller["uses"] == "./.github/workflows/scripts-tests.yaml"
    # Not tied to the gate's path-based change detection; skipped only on a v*
    # tag push, which is not a PR.
    assert "needs" not in caller, caller
    assert caller.get("if") == "github.event_name != 'push'", caller.get("if")
    this_module = Path(__file__).relative_to(_REPO).as_posix()
    unconditional = [
        name
        for name, job in workflow["jobs"].items()
        if "if" not in job
        and any(
            "if" not in step and f"pytest {this_module}" in step.get("run", "")
            for step in job["steps"]
        )
    ]
    assert unconditional, (
        f"no job in scripts-tests.yaml runs `pytest {this_module}` without an "
        "`if:` on the job or the step, so some PRs would skip the guard"
    )
