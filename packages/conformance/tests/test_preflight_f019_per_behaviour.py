"""A value-level F019 gap clears on its own scenarios, not on the whole F016 matrix.

Each value-level gap names one property ``assert_preflight_result`` asserts,
and only the scenarios whose result has the rows that property is about can
exercise it. The pass drops a gap once *those* scenarios are defined for every
input contract, so one undefined scenario no longer hides every other gap's
progress. Every case pairs a matrix that clears a gap with the nearest one
that must not. The full thirteen-scenario matrix is used throughout: that is
what the fleet is graded against.
"""

from __future__ import annotations

from pathlib import Path

import msgspec
import pytest

from conformance.preflight_scenarios import F016_SCENARIOS, SDK_OWNED_SCENARIOS
from conformance.suite.checks.preflight import discover, scan_all
from conformance.suite.checks.preflight._behaviours import (
    BEHAVIOURS,
    CHECK_OUTCOME,
    CLEARED_BY_SCENARIOS,
    FAILURE_DETAILS,
    PASSED_CLEAN,
    UNDEFINED_SCENARIOS,
    VERDICT,
    CoveredBehaviour,
    is_cleared,
    with_remaining,
)
from conformance.suite.checks.preflight._common import SCENARIO_COVERAGE
from conformance.suite.runner import main
from conformance.suite.schema.findings import Finding

IMPORTS = (
    "from application_sdk.handler import Handler\n"
    "from application_sdk.handler.contracts import PreflightInput, PreflightOutput, PreflightCheck\n"
    "from application_sdk.errors import AppError, AuthError\n"
)
HEAD = (
    "class H(Handler):\n"
    " async def preflight_check(self, input: PreflightInput) -> PreflightOutput:\n"
)

SUCCESS_ERROR = (
    HEAD
    + '  return PreflightOutput(checks=[PreflightCheck(name="p", passed=True, error=compute())])\n'
)
FAILED_ERROR = (
    HEAD
    + '  return PreflightOutput(checks=[PreflightCheck(name="p", passed=False, error=compute())])\n'
)
UNTYPED_CATCH = (
    HEAD + "  try:\n   await probe()\n  except Exception as exc:\n"
    '   return PreflightOutput(checks=[PreflightCheck(name="p", passed=False, error=exc)])\n'
)
DYNAMIC_PASSED = (
    'def check(ok):\n return PreflightCheck(name="probe", passed=ok)\n'
    + HEAD
    + "  return None\n"
)
AGGREGATION = HEAD + "  rows = await gather()\n  return PreflightOutput(checks=rows)\n"
OPAQUE_ROW = (
    HEAD + "  rows = await gather()\n  return PreflightOutput(checks=[*rows])\n"
)
EXPANDED = (
    HEAD + "  fields = build()\n"
    "  return PreflightOutput(checks=[PreflightCheck(passed=False, "
    "error=AuthError(**fields).to_failure_details())])\n"
)
COMPUTED_ACTION = (
    HEAD + "  return PreflightOutput(checks=[PreflightCheck(passed=False, "
    'error=AuthError(message="No", suggested_action=advice()).to_failure_details())])\n'
)

#: Two handlers' worth of gaps in separate modules: one that only a passed row
#: exercises, one that needs the verdict scenarios.
TWO_GAPS = {"passed.py": SUCCESS_ERROR, "verdict.py": AGGREGATION}

PRELUDE = (
    "import pytest\n"
    "from conformance.preflight_testing import assert_preflight_result, "
    "assert_probe_lifetime\n\n"
)
ASSERT = (
    "    assert_preflight_result(result, required_checks=set(), "
    "observed_checks=set(), expected_status='ready')\n"
)
LIFETIME = "    assert_probe_lifetime(elapsed=0, budget=1, background_stopped=True)\n"
LIFETIME_SCENARIOS = {"hung_probe", "cancellation_cleanup", "budget_retry"}


def _test(scenario: str, entrypoint: str | None = None) -> str:
    marker = f'rule="F016", scenario="{scenario}"'
    suffix = scenario
    if entrypoint is not None:
        marker += f', entrypoint="{entrypoint}"'
        suffix += f"_{entrypoint}"
    body = ASSERT + (LIFETIME if scenario in LIFETIME_SCENARIOS else "")
    return f"@pytest.mark.preflight_conformance({marker})\ndef test_{suffix}():\n{body}"


def _repo(
    tmp_path: Path,
    sources: dict[str, str],
    scenarios: tuple[str, ...] | list[tuple[str, str | None]] = (),
    app: str | None = None,
) -> Path:
    tmp_path.mkdir(parents=True, exist_ok=True)
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname="example-connector"\nversion="1.0.0"\n'
    )
    (tmp_path / "app").mkdir()
    for name, body in sources.items():
        (tmp_path / "app" / name).write_text(IMPORTS + body)
    if app is not None:
        (tmp_path / "app" / "app.py").write_text(app)
    unit = tmp_path / "tests" / "unit"
    unit.mkdir(parents=True)
    regs = [s if isinstance(s, tuple) else (s, None) for s in scenarios]
    (unit / "test_preflight.py").write_text(
        PRELUDE + "\n\n".join(_test(s, e) for s, e in regs)
    )
    return tmp_path


def _f019(root: Path) -> set[str]:
    """Files carrying an F019 after the clearing pass."""
    return {
        Path(f.file).name
        for f in scan_all(discover(root), root)
        if f.rule_id == "F019" and not f.suppressed
    }


def _except(*names: str) -> tuple[str, ...]:
    return tuple(s for s in F016_SCENARIOS if s not in names)


# --- each gap names its behaviour --------------------------------------------


@pytest.mark.parametrize(
    ("source", "behaviour"),
    [
        pytest.param(SUCCESS_ERROR, PASSED_CLEAN, id="success-path-error"),
        pytest.param(FAILED_ERROR, FAILURE_DETAILS, id="failed-check-error"),
        pytest.param(UNTYPED_CATCH, FAILURE_DETAILS, id="untyped-catch"),
        pytest.param(EXPANDED, FAILURE_DETAILS, id="expanded-constructor"),
        pytest.param(COMPUTED_ACTION, FAILURE_DETAILS, id="computed-action"),
        pytest.param(DYNAMIC_PASSED, CHECK_OUTCOME, id="dynamic-passed"),
        pytest.param(AGGREGATION, VERDICT, id="computed-aggregation"),
        pytest.param(OPAQUE_ROW, VERDICT, id="opaque-row"),
    ],
)
def test_value_level_gap_names_the_scenarios_that_clear_it(
    tmp_path: Path, source: str, behaviour: CoveredBehaviour
) -> None:
    root = _repo(tmp_path, {"handler.py": source})
    findings = [f for f in scan_all(discover(root), root) if f.rule_id == "F019"]
    assert findings
    for finding in findings:
        assert finding.cleared_by == SCENARIO_COVERAGE
        assert finding.properties[CLEARED_BY_SCENARIOS] == list(behaviour.scenarios)
        assert behaviour.scenario_list in finding.message


def test_structural_gap_names_no_scenarios(tmp_path: Path) -> None:
    root = _repo(tmp_path, {"handler.py": HEAD + "  return None\n"})
    (root / "app" / "unparsed.py").write_text("class H(:\n")
    findings = [f for f in scan_all(discover(root), root) if f.rule_id == "F019"]
    assert findings
    assert all(CLEARED_BY_SCENARIOS not in f.properties for f in findings)
    assert all(f.cleared_by == frozenset() for f in findings)


def test_behaviours_name_only_app_owned_f016_scenarios() -> None:
    """A behaviour needing an SDK-owned scenario would hold F019 on an app the
    SDK has already proved it for."""
    for behaviour in BEHAVIOURS:
        assert set(behaviour.scenarios) <= set(F016_SCENARIOS)
        assert not set(behaviour.scenarios) & set(SDK_OWNED_SCENARIOS)
        assert len(set(behaviour.scenarios)) == len(behaviour.scenarios)


def test_a_behaviour_outside_the_matrix_is_refused() -> None:
    with pytest.raises(ValueError, match="not in the F016 matrix"):
        CoveredBehaviour("typo", ("healthy", "heathy"))
    with pytest.raises(ValueError, match="at least one scenario"):
        CoveredBehaviour("empty", ())


# --- each gap clears on its own scenarios ------------------------------------


def test_undefined_matrix_clears_nothing(tmp_path: Path) -> None:
    assert _f019(_repo(tmp_path, TWO_GAPS)) == {"passed.py", "verdict.py"}


def test_one_behaviours_scenarios_clear_that_gap_only(tmp_path: Path) -> None:
    """healthy alone exercises a passed row, so the passed-row gap clears while
    the verdict gap, which needs six more scenarios, stands. Before FND-4108
    both stood until all thirteen were defined."""
    assert _f019(_repo(tmp_path, TWO_GAPS, ("healthy",))) == {"verdict.py"}


def test_every_behaviours_scenarios_clear_without_the_rest_of_the_matrix(
    tmp_path: Path,
) -> None:
    """no_probe, typed_safe_output, credential_entrypoint_shapes and the
    lifetime scenarios exercise no F019 property: leaving them undefined keeps
    F016 open, not F019."""
    root = _repo(tmp_path, TWO_GAPS, VERDICT.scenarios)
    assert _f019(root) == set()
    assert any(f.rule_id == "F016" for f in scan_all(discover(root), root))


#: Each behaviour's clearing set, spelled out here rather than read from
#: ``_behaviours``: a scenario added to or dropped from a behaviour by mistake
#: fails this table instead of moving the test's expectation with it.
PINNED: dict[str, tuple[str, frozenset[str]]] = {
    "failure_details": (
        FAILED_ERROR,
        frozenset({"mandatory_failure", "advisory_failure", "persistent_failure"}),
    ),
    "passed_clean": (SUCCESS_ERROR, frozenset({"healthy"})),
    "check_outcome": (
        DYNAMIC_PASSED,
        frozenset(
            {"healthy", "mandatory_failure", "advisory_failure", "persistent_failure"}
        ),
    ),
    "verdict": (
        AGGREGATION,
        frozenset(
            {
                "healthy",
                "mandatory_failure",
                "advisory_failure",
                "mixed_resources",
                "recoverable_transient",
                "persistent_failure",
                "extraction_fallback",
            }
        ),
    ),
}


def test_the_pinned_table_covers_every_behaviour() -> None:
    assert {b.name: frozenset(b.scenarios) for b in BEHAVIOURS} == {
        name: scenarios for name, (_, scenarios) in PINNED.items()
    }


@pytest.mark.parametrize("name", sorted(PINNED))
def test_each_behaviour_clears_on_exactly_its_pinned_scenarios(
    tmp_path: Path, name: str
) -> None:
    source, required = PINNED[name]
    cleared = _repo(tmp_path, {"handler.py": source}, tuple(sorted(required)))
    assert _f019(cleared) == set()


@pytest.mark.parametrize("scenario", F016_SCENARIOS)
@pytest.mark.parametrize("name", sorted(PINNED))
def test_only_a_pinned_scenario_holds_the_gap_when_missing(
    tmp_path: Path, name: str, scenario: str
) -> None:
    """Every other scenario defined: the gap stands exactly when the missing one
    is required, and an irrelevant one (no_probe, a lifetime scenario...) never
    holds it."""
    source, required = PINNED[name]
    root = _repo(tmp_path, {"handler.py": source}, _except(scenario))
    assert _f019(root) == ({"handler.py"} if scenario in required else set())


@pytest.mark.parametrize("missing", sorted(PINNED["verdict"][1]))
def test_any_one_missing_scenario_of_a_behaviour_holds_its_gap(
    tmp_path: Path, missing: str
) -> None:
    root = _repo(tmp_path, TWO_GAPS, _except(missing))
    expected = {"verdict.py"} | ({"passed.py"} if missing == "healthy" else set())
    assert _f019(root) == expected


def test_a_skipped_registration_does_not_define_its_scenario(tmp_path: Path) -> None:
    root = _repo(tmp_path, TWO_GAPS)
    (root / "tests" / "unit" / "test_preflight.py").write_text(
        PRELUDE + '@pytest.mark.skip(reason="later")\n' + _test("healthy")
    )
    assert _f019(root) == {"passed.py", "verdict.py"}


def test_a_suppressed_f016_finding_does_not_define_its_scenario(
    tmp_path: Path,
) -> None:
    """A suppression hides the finding; the scenario stays undefined."""
    root = _repo(tmp_path, TWO_GAPS)
    (root / "tests" / "unit" / "test_preflight.py").write_text(
        PRELUDE
        + _test("healthy").replace(
            "def test_",
            '@pytest.mark.skip(reason="later")\n'
            "# conformance: ignore[F016] tracked elsewhere\ndef test_",
        )
    )
    findings = scan_all(discover(root), root)
    assert any(f.rule_id == "F016" and f.suppressed for f in findings)
    assert _f019(root) == {"passed.py", "verdict.py"}


# --- per input contract -------------------------------------------------------

DISTINCT = (
    "from application_sdk.app import App, entrypoint\n"
    "from pydantic import BaseModel\n"
    "class MetadataInput(BaseModel): pass\n"
    "class LineageInput(BaseModel): pass\n"
    "class C(App):\n"
    "    @entrypoint\n"
    "    async def extract_metadata(self, input: MetadataInput): pass\n"
    "    @entrypoint\n"
    "    async def extract_lineage(self, input: LineageInput): pass\n"
)


def test_a_scenario_counts_only_once_defined_for_every_input_contract(
    tmp_path: Path,
) -> None:
    one = _repo(
        tmp_path / "one",
        {"handler.py": SUCCESS_ERROR},
        [("healthy", "extract_metadata")],
        app=DISTINCT,
    )
    assert _f019(one) == {"handler.py"}
    both = _repo(
        tmp_path / "both",
        {"handler.py": SUCCESS_ERROR},
        [("healthy", "extract_metadata"), ("healthy", "extract_lineage")],
        app=DISTINCT,
    )
    assert _f019(both) == set()


# --- the clearing predicate --------------------------------------------------


def _finding(cleared_by: frozenset[str], properties: dict[str, object]) -> Finding:
    return Finding(
        rule_id="F019",
        file="handler.py",
        line=1,
        column=1,
        message="gap",
        cleared_by=cleared_by,
        properties=properties,
    )


def test_a_value_level_gap_naming_no_scenarios_needs_the_whole_matrix() -> None:
    bare = _finding(SCENARIO_COVERAGE, {})
    assert is_cleared(bare, frozenset())
    assert not is_cleared(bare, frozenset({"no_probe"}))


def test_a_structural_gap_never_clears() -> None:
    structural = _finding(frozenset(), {CLEARED_BY_SCENARIOS: ["healthy"]})
    assert not is_cleared(structural, frozenset())


# --- the report ---------------------------------------------------------------


def test_the_sarif_result_names_the_scenarios(tmp_path: Path) -> None:
    root = _repo(tmp_path, {"handler.py": SUCCESS_ERROR})
    output = root / "report.sarif"
    main(
        ["--repo", str(root), "--rule", "F019", "--output", str(output), "--exit-zero"]
    )
    results = msgspec.json.decode(output.read_text())["runs"][0]["results"]
    assert [r["properties"][CLEARED_BY_SCENARIOS] for r in results] == [["healthy"]]


# --- a standing gap names only what is left -----------------------------------


def _standing(root: Path) -> list[Finding]:
    return [
        f
        for f in scan_all(discover(root), root)
        if f.rule_id == "F019" and not f.suppressed
    ]


def test_a_standing_gap_names_only_its_undefined_scenarios(tmp_path: Path) -> None:
    """Two of the three failure scenarios defined: the reader is told the third,
    without cross-checking F016."""
    root = _repo(
        tmp_path,
        {"handler.py": FAILED_ERROR},
        ("mandatory_failure", "advisory_failure"),
    )
    [finding] = _standing(root)
    assert finding.properties[UNDEFINED_SCENARIOS] == ["persistent_failure"]
    assert finding.message.endswith("Still undefined: persistent_failure.")
    # The full list stays: it is what clears the gap.
    assert finding.properties[CLEARED_BY_SCENARIOS] == list(FAILURE_DETAILS.scenarios)


def test_with_nothing_defined_every_scenario_is_listed(tmp_path: Path) -> None:
    [finding] = _standing(_repo(tmp_path, {"handler.py": FAILED_ERROR}))
    assert finding.properties[UNDEFINED_SCENARIOS] == list(FAILURE_DETAILS.scenarios)
    assert finding.message.endswith(
        "Still undefined: mandatory_failure, advisory_failure and persistent_failure."
    )


def test_a_scenario_defined_for_one_contract_only_is_still_listed(
    tmp_path: Path,
) -> None:
    root = _repo(
        tmp_path,
        {"handler.py": SUCCESS_ERROR},
        [("healthy", "extract_metadata")],
        app=DISTINCT,
    )
    [finding] = _standing(root)
    assert finding.properties[UNDEFINED_SCENARIOS] == ["healthy"]


def test_a_structural_gap_gets_no_to_do_list(tmp_path: Path) -> None:
    root = _repo(tmp_path, {"handler.py": HEAD + "  return None\n"})
    (root / "app" / "unparsed.py").write_text("class H(:\n")
    findings = _standing(root)
    assert findings
    assert all(UNDEFINED_SCENARIOS not in f.properties for f in findings)
    assert all("Still undefined" not in f.message for f in findings)


def test_with_remaining_leaves_a_fully_defined_finding_alone() -> None:
    finding = _finding(SCENARIO_COVERAGE, {CLEARED_BY_SCENARIOS: ["healthy"]})
    assert with_remaining(finding, frozenset({"no_probe"})) is finding
