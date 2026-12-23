"""F021: a hard-mode app's failure typed in a category the hard gate never blocks on."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from conformance.suite.checks.preflight import scan_all
from conformance.suite.checks.preflight._hard_gate_category import (
    EXEMPT_CATEGORIES,
    HARD_GATE_PROCEEDS_ON,
)
from conformance.suite.rules import get_rule
from conformance.suite.schema.disposition import EnforcementTier, RuleScope

_HANDLER_HEAD = """from application_sdk.errors import (
    AppTimeoutError,
    AuthError,
    FailureCategory,
    FailureDetails,
    InternalError,
    SourceUnavailableError,
)
from application_sdk.handler.base import Handler
from application_sdk.handler.contracts import (
    PreflightCheck,
    PreflightInput,
    PreflightOutput,
    PreflightStatus,
)
"""

_HARD_APP = """from application_sdk.app import App


class MyApp(App):
    preflight_gate_mode = {mode}
"""


def _handler(body: str, extra: str = "") -> str:
    return (
        _HANDLER_HEAD
        + extra
        + "\n\nclass H(Handler):\n"
        + "    async def preflight_check(self, input: PreflightInput) -> PreflightOutput:\n"
        + "\n".join("        " + line for line in body.splitlines())
        + "\n"
    )


def _f021(
    tmp_path: Path, body: str, *, mode: str = '"hard"', extra: str = ""
) -> list[str]:
    files = {"app.py": _HARD_APP.format(mode=mode), "handler.py": _handler(body, extra)}
    for name, text in files.items():
        (tmp_path / name).write_text(text)
    paths = sorted(tmp_path / name for name in files)
    return [f.message for f in scan_all(paths, tmp_path) if f.rule_id == "F021"]


_TIMEOUT_CHECK = (
    "return PreflightOutput(status=PreflightStatus.NOT_READY, checks=["
    'PreflightCheck(name="probe", passed=False, error={error})])'
)


def test_rule_metadata() -> None:
    rule = get_rule("F021")
    assert rule.tier is EnforcementTier.WARN
    assert rule.scope is RuleScope.APP
    assert rule.category == "preflight-gate"


@pytest.mark.parametrize(
    "error",
    [
        'AppTimeoutError(message="probe overran")',
        'AppTimeoutError(message="probe overran").to_failure_details()',
        'FailureDetails(category=FailureCategory.TIMEOUT, message="x", code="X")',
    ],
)
def test_flags_timeout_check_in_hard_app(tmp_path: Path, error: str) -> None:
    messages = _f021(tmp_path, _TIMEOUT_CHECK.format(error=error))
    assert len(messages) == 1
    assert "TIMEOUT" in messages[0]
    assert "would_block" in messages[0]


@pytest.mark.parametrize("mode", ['"HARD "', "PreflightGateMode.HARD"])
def test_reads_hard_posture_like_the_sdk(tmp_path: Path, mode: str) -> None:
    body = _TIMEOUT_CHECK.format(error='AppTimeoutError(message="x")')
    assert len(_f021(tmp_path, body, mode=mode)) == 1


@pytest.mark.parametrize("mode", ['"soft"', '"hrad"', "PreflightGateMode.SOFT"])
def test_silent_unless_hard(tmp_path: Path, mode: str) -> None:
    body = _TIMEOUT_CHECK.format(error='AppTimeoutError(message="x")')
    assert _f021(tmp_path, body, mode=mode) == []


_POSTURE_APP = """from application_sdk.app import App
from application_sdk.handler.contracts import PreflightGateMode
from application_sdk.preflight.policy import Posture


class MyApp(App):
    preflight_posture = {posture}
"""


def _f021_posture(tmp_path: Path, posture: str) -> list[str]:
    files = {
        "app.py": _POSTURE_APP.format(posture=posture),
        "handler.py": _handler(
            _TIMEOUT_CHECK.format(error='AppTimeoutError(message="x")')
        ),
    }
    for name, text in files.items():
        (tmp_path / name).write_text(text)
    paths = sorted(tmp_path / name for name in files)
    return [f.message for f in scan_all(paths, tmp_path) if f.rule_id == "F021"]


@pytest.mark.parametrize(
    "posture",
    [
        "Posture(gate_mode=PreflightGateMode.HARD)",
        "Posture(gate_timeout_seconds=250, gate_mode=PreflightGateMode.HARD)",
        "Posture(PreflightGateMode.HARD)",
    ],
)
def test_reads_hard_posture_from_a_declared_posture(
    tmp_path: Path, posture: str
) -> None:
    (message,) = _f021_posture(tmp_path, posture)
    # The message must not name a declaration the source does not contain.
    assert "preflight_gate_mode" not in message
    assert "hard preflight gate" in message


@pytest.mark.parametrize(
    "posture",
    [
        "Posture()",
        "Posture(gate_mode=PreflightGateMode.SOFT)",
        "Posture(warmup_mode=PreflightGateMode.HARD)",
    ],
)
def test_silent_on_a_soft_declared_posture(tmp_path: Path, posture: str) -> None:
    assert _f021_posture(tmp_path, posture) == []


def test_silent_without_a_declared_posture(tmp_path: Path) -> None:
    (tmp_path / "handler.py").write_text(
        _handler(_TIMEOUT_CHECK.format(error='AppTimeoutError(message="x")'))
    )
    findings = scan_all([tmp_path / "handler.py"], tmp_path)
    assert [f for f in findings if f.rule_id == "F021"] == []


def test_silent_when_an_unrelated_class_says_hard(tmp_path: Path) -> None:
    """Only the app class carries the posture; a settings holder does not."""
    app = (
        _HARD_APP.format(mode='"soft"')
        + '\n\nclass Settings:\n    preflight_gate_mode = "hard"\n'
    )
    (tmp_path / "app.py").write_text(app)
    (tmp_path / "handler.py").write_text(
        _handler(_TIMEOUT_CHECK.format(error='AppTimeoutError(message="x")'))
    )
    paths = [tmp_path / "app.py", tmp_path / "handler.py"]
    assert [f for f in scan_all(paths, tmp_path) if f.rule_id == "F021"] == []


def test_reads_hard_posture_from_an_app_base_in_another_file(tmp_path: Path) -> None:
    (tmp_path / "base.py").write_text(_HARD_APP.format(mode='"hard"'))
    (tmp_path / "app.py").write_text(
        "from base import MyApp\n\n\nclass Leaf(MyApp):\n    pass\n"
    )
    (tmp_path / "handler.py").write_text(
        _handler(_TIMEOUT_CHECK.format(error='AppTimeoutError(message="x")'))
    )
    paths = sorted(tmp_path.glob("*.py"))
    assert [f.rule_id for f in scan_all(paths, tmp_path) if f.rule_id == "F021"] == [
        "F021"
    ]


@pytest.mark.parametrize(
    "error",
    [
        'AuthError(message="bad password")',
        'SourceUnavailableError(message="down")',
        'FailureDetails(category=FailureCategory.AUTH, message="x", code="X")',
    ],
)
def test_silent_on_blocking_categories(tmp_path: Path, error: str) -> None:
    assert _f021(tmp_path, _TIMEOUT_CHECK.format(error=error)) == []


def test_internal_error_is_the_intended_fallback(tmp_path: Path) -> None:
    body = _TIMEOUT_CHECK.format(error='InternalError(message="unclassified")')
    assert _f021(tmp_path, body) == []


def test_silent_on_a_passed_check(tmp_path: Path) -> None:
    body = (
        "return PreflightOutput(status=PreflightStatus.READY, checks=["
        'PreflightCheck(name="probe", passed=True, error=AppTimeoutError(message="x"))])'
    )
    assert _f021(tmp_path, body) == []


def test_flags_aggregate_error_on_a_not_ready_verdict(tmp_path: Path) -> None:
    body = (
        "return PreflightOutput(status=PreflightStatus.NOT_READY, checks=[], "
        'error=AppTimeoutError(message="x").to_failure_details())'
    )
    messages = _f021(tmp_path, body)
    assert len(messages) == 1
    assert "aggregate" in messages[0]


def test_silent_on_aggregate_error_of_a_ready_verdict(tmp_path: Path) -> None:
    body = (
        "return PreflightOutput(status=PreflightStatus.READY, checks=[], "
        'error=AppTimeoutError(message="x"))'
    )
    assert _f021(tmp_path, body) == []


def test_resolves_an_app_subclass_and_a_local_binding(tmp_path: Path) -> None:
    extra = "\n\nclass ProbeTimeout(AppTimeoutError):\n    pass\n"
    body = (
        'err = ProbeTimeout(message="x").to_failure_details()\n'
        "return PreflightOutput(status=PreflightStatus.NOT_READY, checks=["
        'PreflightCheck(name="probe", passed=False, error=err)])'
    )
    messages = _f021(tmp_path, body, extra=extra)
    assert len(messages) == 1
    assert "ProbeTimeout" in messages[0]


def test_app_subclass_declaring_a_blocking_category(tmp_path: Path) -> None:
    extra = (
        "\n\nclass ProbeRejected(AppTimeoutError):\n"
        "    category = FailureCategory.PERMISSION\n"
    )
    body = _TIMEOUT_CHECK.format(error='ProbeRejected(message="x")')
    assert _f021(tmp_path, body, extra=extra) == []


def test_unresolvable_error_is_not_flagged(tmp_path: Path) -> None:
    body = _TIMEOUT_CHECK.format(error="self._classify(input)")
    assert _f021(tmp_path, body) == []


def test_suppressed(tmp_path: Path) -> None:
    body = (
        "# conformance: ignore[F021] intentional: an overrun should proceed\n"
        + _TIMEOUT_CHECK.format(error='AppTimeoutError(message="x")')
    )
    files = {"app.py": _HARD_APP.format(mode='"hard"'), "handler.py": _handler(body)}
    for name, text in files.items():
        (tmp_path / name).write_text(text)
    findings = [
        f
        for f in scan_all(sorted(tmp_path / n for n in files), tmp_path)
        if f.rule_id == "F021"
    ]
    assert findings and all(f.suppressed for f in findings)


_MONOREPO_ROOT = Path(__file__).resolve().parents[3]

# Reads the gate policy from the monorepo's SDK source, not the installed
# package: this venv pins a published SDK that can predate the policy the
# mirror tracks, and the mirror must match the SDK it ships beside.
_POLICY_PROBE = """
from application_sdk.preflight.policy import GateBehaviour, describe
print(",".join(sorted(
    category.name
    for category, row in describe().items()
    if row.hard_final_attempt is GateBehaviour.PROCEED
)))
"""


def test_proceeds_on_set_matches_the_sdk_policy() -> None:
    env = {**os.environ, "PYTHONPATH": str(_MONOREPO_ROOT)}
    probe = subprocess.run(
        [sys.executable, "-c", _POLICY_PROBE],
        cwd=_MONOREPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    assert HARD_GATE_PROCEEDS_ON == set(probe.stdout.strip().split(","))
    assert EXEMPT_CATEGORIES <= HARD_GATE_PROCEEDS_ON
