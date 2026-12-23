"""F016 asks an app only for the scenarios it owns, once its SDK proves the rest.

hung_probe, cancellation_cleanup and budget_retry test the SDK's preflight
runner, not the app's handler, and the SDK's own suite proves them through the
scenario harness. Each case here pairs the app whose locked SDK covers them
with the nearest app that must still owe them, so a reader that drops a
scenario too early — before the app's SDK covers it — fails here.
"""

from __future__ import annotations

from pathlib import Path

import msgspec
import pytest

from conformance.preflight_scenarios import (
    F016_SCENARIOS,
    SCENARIOS,
    SDK_OWNED_SCENARIOS,
    SDK_OWNED_SCENARIOS_FLOOR,
)
from conformance.suite.checks.preflight import discover, scan_all
from conformance.suite.rules.preflight import RULES
from conformance.suite.runner import main

FLOOR = ".".join(map(str, SDK_OWNED_SCENARIOS_FLOOR))
BELOW_FLOOR = "3.64.0"

PRELUDE = (
    "import pytest\n"
    "from conformance.preflight_testing import assert_preflight_result, "
    "assert_probe_lifetime\n\n"
)
ASSERT = (
    "    assert_preflight_result(result, required_checks=set(), "
    "observed_checks=set(), expected_status='ready')\n"
)
LIFETIME_ASSERT = (
    "    assert_probe_lifetime(elapsed=0, budget=1, background_stopped=True)\n"
)

HANDLER = (
    "from application_sdk.handler import Handler\n"
    "class H(Handler):\n"
    "    async def preflight_check(self, input): ...\n"
)


def _test(scenario: str, body: str = ASSERT, decorators: str = "") -> str:
    return (
        f"{decorators}"
        f'@pytest.mark.preflight_conformance(rule="F016", scenario="{scenario}")\n'
        f"def test_{scenario}():\n{body}"
    )


HEALTHY = _test("healthy")
HUNG = _test("hung_probe", ASSERT + LIFETIME_ASSERT)


@pytest.fixture(autouse=True)
def _narrow_matrix(monkeypatch: pytest.MonkeyPatch) -> None:
    """One app-owned and one SDK-owned scenario, so a fixture defines two."""
    monkeypatch.setitem(SCENARIOS, "F016", ("healthy", "hung_probe"))


def _repo(tmp_path: Path, sdk_version: str | None, *tests: str) -> Path:
    if sdk_version is not None:
        (tmp_path / "uv.lock").write_text(
            f'[[package]]\nname = "atlan-application-sdk"\nversion = "{sdk_version}"\n'
        )
    (tmp_path / "app").mkdir()
    (tmp_path / "app" / "handler.py").write_text(HANDLER)
    unit = tmp_path / "tests" / "unit"
    unit.mkdir(parents=True)
    (unit / "test_preflight.py").write_text(PRELUDE + "\n\n".join(tests))
    return tmp_path


def _f016(root: Path) -> list[str]:
    return [
        f.message
        for f in scan_all(discover(root), root)
        if f.rule_id == "F016" and not f.suppressed
    ]


# --- the split ---------------------------------------------------------------


def test_the_sdk_owned_scenarios_are_in_the_matrix() -> None:
    assert set(SDK_OWNED_SCENARIOS) < set(F016_SCENARIOS)


def test_the_app_still_owns_the_scenarios_that_drive_its_handler() -> None:
    app_owned = [s for s in F016_SCENARIOS if s not in SDK_OWNED_SCENARIOS]
    assert app_owned == [
        "healthy",
        "mandatory_failure",
        "advisory_failure",
        "recoverable_transient",
        "persistent_failure",
        "mixed_resources",
        "extraction_fallback",
        "credential_entrypoint_shapes",
        "no_probe",
        "typed_safe_output",
    ]


def test_each_sdk_owned_scenario_is_an_injected_fault_of_the_harness() -> None:
    """The SDK proves a scenario only through a fault its harness injects in
    place of the handler; a real-handler fault proves the app, not the SDK."""
    from application_sdk.testing.preflight_harness import (
        _REAL_HANDLER_FAULTS,
        PreflightFault,
    )

    faults = {PreflightFault(value) for value in SDK_OWNED_SCENARIOS.values()}
    assert not faults & _REAL_HANDLER_FAULTS


def test_the_documented_floor_is_the_constant() -> None:
    """The rule text and the finding spell the release; pin both to the floor."""
    (rule,) = [r for r in RULES if r.id == "F016"]
    assert f"atlan-application-sdk {FLOOR} or later" in rule.full_description


# --- the locked SDK decides ----------------------------------------------------


@pytest.mark.parametrize("sdk_version", [FLOOR, "4.0.0"])
def test_an_app_on_a_covering_sdk_owes_only_its_own_scenarios(
    tmp_path: Path, sdk_version: str
) -> None:
    assert _f016(_repo(tmp_path, sdk_version, HEALTHY)) == []


@pytest.mark.parametrize("sdk_version", [BELOW_FLOOR, None, "not-a-version"])
def test_an_app_whose_sdk_may_not_cover_them_still_owes_them(
    tmp_path: Path, sdk_version: str | None
) -> None:
    messages = _f016(_repo(tmp_path, sdk_version, HEALTHY))
    assert len(messages) == 1
    assert "hung_probe for entrypoint default is not registered" in messages[0]
    assert f"upgrade atlan-application-sdk to {FLOOR} or later" in messages[0]


def test_a_missing_app_owned_scenario_gets_no_upgrade_hint(tmp_path: Path) -> None:
    messages = _f016(_repo(tmp_path, BELOW_FLOOR, HUNG))
    assert len(messages) == 1
    assert "healthy for entrypoint default is not registered" in messages[0]
    assert "upgrade" not in messages[0]


def test_a_covering_sdk_still_needs_every_app_owned_scenario(tmp_path: Path) -> None:
    messages = _f016(_repo(tmp_path, FLOOR, HUNG))
    assert len(messages) == 1
    assert "healthy for entrypoint default is not registered" in messages[0]


# --- grandfathering: an app that already registers them --------------------


def test_a_kept_registration_still_defines_the_scenario_below_the_floor(
    tmp_path: Path,
) -> None:
    assert _f016(_repo(tmp_path, BELOW_FLOOR, HEALTHY, HUNG)) == []


@pytest.mark.parametrize(
    "kept",
    [
        pytest.param(HUNG, id="valid"),
        pytest.param(_test("hung_probe"), id="no-lifetime-assertion"),
        pytest.param(
            _test("hung_probe", decorators='@pytest.mark.skip(reason="later")\n'),
            id="skipped",
        ),
    ],
)
def test_a_kept_registration_is_left_ungraded_on_a_covering_sdk(
    tmp_path: Path, kept: str
) -> None:
    """An app need not delete its own hung_probe test the day it upgrades, and
    a stale one raises nothing: F016 no longer needs it."""
    assert _f016(_repo(tmp_path, FLOOR, HEALTHY, kept)) == []


UNREADABLE_ENTRYPOINT = (
    '@pytest.mark.preflight_conformance(rule="F016", scenario="hung_probe", '
    "entrypoint=choose_entrypoint())\n"
    f"def test_hung_probe():\n{ASSERT}{LIFETIME_ASSERT}"
)


def test_a_kept_registration_with_an_unreadable_entrypoint_is_ungraded(
    tmp_path: Path,
) -> None:
    """Ungraded comes first: nothing else on an SDK-owned marker is read."""
    assert _f016(_repo(tmp_path, FLOOR, HEALTHY, UNREADABLE_ENTRYPOINT)) == []


def test_an_unreadable_entrypoint_is_still_reported_below_the_floor(
    tmp_path: Path,
) -> None:
    messages = _f016(_repo(tmp_path, BELOW_FLOOR, HEALTHY, UNREADABLE_ENTRYPOINT))
    assert any("not a literal string" in m for m in messages)


def test_the_same_kept_registration_is_still_graded_below_the_floor(
    tmp_path: Path,
) -> None:
    messages = _f016(_repo(tmp_path, BELOW_FLOOR, HEALTHY, _test("hung_probe")))
    assert any("does not call assert_probe_lifetime" in m for m in messages)


def test_a_suppressed_app_owned_finding_stays_suppressed(tmp_path: Path) -> None:
    """Suppression is unchanged: an ignore on a registration still hides it."""
    ignored = _test("healthy", decorators='@pytest.mark.skip(reason="later")\n')
    ignored = ignored.replace(
        "def test_healthy():",
        "def test_healthy():  # conformance: ignore[F016] intentional: covered elsewhere",
    )
    root = _repo(tmp_path, FLOOR, ignored)
    findings = [f for f in scan_all(discover(root), root) if f.rule_id == "F016"]
    assert any(f.suppressed and "does not run" in f.message for f in findings)


# --- F019 still clears on the app-owned matrix -------------------------------


def test_a_defined_app_owned_matrix_clears_the_value_level_f019(
    tmp_path: Path,
) -> None:
    """The F019 clearing pass reads which scenarios F016 still owes; on a
    covering SDK the app-owned matrix alone defines them."""
    root = _repo(tmp_path, FLOOR, HEALTHY)
    (root / "pyproject.toml").write_text(
        '[project]\nname="example-connector"\nversion="1.0.0"\n'
    )
    (root / "app" / "handler.py").write_text(
        "from application_sdk.handler import Handler\n"
        "from application_sdk.handler.contracts import PreflightOutput\n"
        "class H(Handler):\n"
        "    async def preflight_check(self, input):\n"
        "        rows = await gather()\n"
        "        return PreflightOutput(checks=rows)\n"
    )
    output = root / "report.sarif"
    main(
        [
            "--repo",
            str(root),
            "--rule",
            "F019",
            "--output",
            str(output),
            "--exit-zero",
        ]
    )
    results = msgspec.json.decode(output.read_text())["runs"][0]["results"]
    assert results == []
    # Below the floor the same app owes hung_probe, but no F019 property is
    # exercised by it: the verdict gap clears on its own scenarios (FND-4108).
    (root / "uv.lock").write_text(
        f'[[package]]\nname = "atlan-application-sdk"\nversion = "{BELOW_FLOOR}"\n'
    )
    main(
        ["--repo", str(root), "--rule", "F019", "--output", str(output), "--exit-zero"]
    )
    assert msgspec.json.decode(output.read_text())["runs"][0]["results"] == []
    # Control: without healthy, a scenario the verdict needs, the gap stands.
    (root / "tests" / "unit" / "test_preflight.py").write_text(PRELUDE + HUNG)
    main(
        ["--repo", str(root), "--rule", "F019", "--output", str(output), "--exit-zero"]
    )
    assert msgspec.json.decode(output.read_text())["runs"][0]["results"] != []
