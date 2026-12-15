"""Wiring of the route suite's build check (FND-6348).

``RouteE2ETest`` reads the build it must see answer through the tenant ingress
from ``E2E_EXPECTED_BUILD_ID``. The reusable workflow passes the installed
e2e image tag to the sdr-e2e action, empty for a hosted api app (the common app
server answers its routes), and the action exports it to the pytest step.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest
import yaml
from _gha_expr import evaluate_operand

_ROOT = Path(__file__).resolve().parents[3]
_WORKFLOW = _ROOT / ".github/workflows/e2e-tests-reusable.yaml"
_ACTION = _ROOT / ".github/actions/sdr-e2e/action.yaml"
_EXPR = re.compile(r"^\$\{\{\s*(.*?)\s*\}\}$")
VERSION = "sdr-test-1234abcd-9f8e7d6c"


def _sdr_e2e_step() -> dict[str, Any]:
    jobs = yaml.safe_load(_WORKFLOW.read_text(encoding="utf-8"))["jobs"]
    steps = [
        step
        for step in jobs["e2e"]["steps"]
        if str(step.get("uses", "")).startswith(
            "atlanhq/application-sdk/.github/actions/sdr-e2e"
        )
    ]
    assert len(steps) == 1
    return steps[0]


def _expression(value: str) -> str:
    match = _EXPR.match(value.strip())
    assert match, value
    return match.group(1)


@pytest.mark.parametrize(
    ("hosted", "expected"),
    [("false", VERSION), ("", VERSION), ("true", "")],
    ids=["own-image", "host-job-skipped", "hosted"],
)
def test_the_expected_route_build_is_the_installed_image_unless_hosted(
    hosted: str, expected: str
) -> None:
    value = _sdr_e2e_step()["with"]["expected-route-build"]
    contexts = {
        "needs": {
            "prepare-host-image": {"outputs": {"hosted": hosted}},
            "merge-e2e-image": {"outputs": {"version": VERSION}},
        }
    }
    assert evaluate_operand(_expression(value), contexts) == expected


def test_the_action_exports_it_to_the_pytest_step() -> None:
    action = yaml.safe_load(_ACTION.read_text(encoding="utf-8"))
    assert action["inputs"]["expected-route-build"]["default"] == ""
    steps = [s for s in action["runs"]["steps"] if s.get("id") == "tests"]
    assert len(steps) == 1
    assert (
        steps[0]["env"]["E2E_EXPECTED_BUILD_ID"] == "${{ inputs.expected-route-build }}"
    )
