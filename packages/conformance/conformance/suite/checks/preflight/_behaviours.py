"""Which F016 scenarios close which value-level F019 gap.

A value-level F019 gap names one property ``assert_preflight_result`` checks
on the handler's result. Each property is exercised only by the scenarios
whose result has the rows it is about: a failed row's typed details need a
scenario that fails a check, a passed row's empty error needs one that passes
one, and the verdict's agreement with the mandatory/advisory roles,
short-circuit order and retry/fallback semantics needs the scenarios that vary
those. A gap clears once *its* scenarios are defined for every input contract;
the rest of the matrix does not have to be. Conformance only reads that the
scenarios are defined — the test gate is what runs them.

A structural gap gets no behaviour: no scenario tells the analysis what it
failed to read.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, replace
from typing import Any

from conformance.preflight_scenarios import F016_SCENARIOS
from conformance.suite.schema.findings import Finding

from ._common import SCENARIO_COVERAGE

#: Result property naming the F016 scenarios that clear a value-level F019
#: finding, so the report says which ones to define.
CLEARED_BY_SCENARIOS = "atlan/clearedByScenarios"

#: Result property naming the subset of :data:`CLEARED_BY_SCENARIOS` the app
#: has not defined yet: the to-do list for a finding that still stands.
UNDEFINED_SCENARIOS = "atlan/undefinedScenarios"


def _and_list(items: Iterable[str]) -> str:
    """``a, b and c``."""
    *head, last = items
    return f"{', '.join(head)} and {last}" if head else last


@dataclass(frozen=True)
class CoveredBehaviour:
    """One property ``assert_preflight_result`` asserts, and the scenarios that exercise it."""

    name: str
    scenarios: tuple[str, ...]

    def __post_init__(self) -> None:
        if not self.scenarios:
            raise ValueError(f"{self.name}: a behaviour needs at least one scenario")
        unknown = set(self.scenarios) - set(F016_SCENARIOS)
        if unknown:
            raise ValueError(
                f"{self.name}: scenarios {sorted(unknown)} are not in the F016 matrix"
            )

    @property
    def cleared_by(self) -> frozenset[str]:
        return SCENARIO_COVERAGE

    @property
    def properties(self) -> dict[str, Any]:
        return {CLEARED_BY_SCENARIOS: list(self.scenarios)}

    @property
    def scenario_list(self) -> str:
        """The scenarios as a message fragment: ``a, b and c``."""
        return _and_list(self.scenarios)


#: Every failed row carries a typed ``FailureDetails`` with a nonblank message
#: and suggested action. The role of an unresolved row is unknown, so both a
#: mandatory and an advisory failure must drive it, plus the exhausted retry.
FAILURE_DETAILS = CoveredBehaviour(
    "failure_details",
    ("mandatory_failure", "advisory_failure", "persistent_failure"),
)

#: No passed row carries failure evidence.
PASSED_CLEAN = CoveredBehaviour("passed_clean", ("healthy",))

#: A dynamic ``passed`` decides which of the two above applies, so it needs a
#: scenario that passes the check and one of each role that fails it.
CHECK_OUTCOME = CoveredBehaviour(
    "check_outcome",
    ("healthy", "mandatory_failure", "advisory_failure", "persistent_failure"),
)

#: The verdict agrees with the mandatory/advisory roles, the short-circuit
#: order, and the retry/fallback semantics of the aggregation.
VERDICT = CoveredBehaviour(
    "verdict",
    (
        "healthy",
        "mandatory_failure",
        "advisory_failure",
        "mixed_resources",
        "recoverable_transient",
        "persistent_failure",
        "extraction_fallback",
    ),
)

BEHAVIOURS = (FAILURE_DETAILS, PASSED_CLEAN, CHECK_OUTCOME, VERDICT)


def is_cleared(finding: Finding, undefined: Iterable[str]) -> bool:
    """Whether the scenarios *finding* names are all defined.

    *undefined* is every F016 scenario missing for at least one input
    contract. A value-level finding that names no scenarios falls back to the
    whole matrix: it clears only when nothing is undefined.
    """
    if not (finding.cleared_by and finding.cleared_by <= SCENARIO_COVERAGE):
        return False
    missing = set(undefined)
    named = finding.properties.get(CLEARED_BY_SCENARIOS)
    if not isinstance(named, list):
        return not missing
    return not missing.intersection(named)


def with_remaining(finding: Finding, undefined: Iterable[str]) -> Finding:
    """*finding*, telling the reader which of its scenarios are still undefined.

    The message lists every scenario that clears the gap; this narrows it to
    the ones the app has yet to define, so the reader does not have to
    cross-check the F016 findings. A finding that names no scenarios is
    returned unchanged.
    """
    named = finding.properties.get(CLEARED_BY_SCENARIOS)
    if not isinstance(named, list):
        return finding
    missing = set(undefined)
    remaining = [s for s in named if s in missing]
    if not remaining:
        return finding
    return replace(
        finding,
        message=f"{finding.message} Still undefined: {_and_list(remaining)}.",
        properties={**finding.properties, UNDEFINED_SCENARIOS: remaining},
    )
