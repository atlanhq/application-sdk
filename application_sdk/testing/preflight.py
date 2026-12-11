# conformance: ignore[L002] loguru is imported to add a capture sink that reads records, never to log; logging goes through get_logger
"""Reading the preflight gate's outcome row from a test.

The gate *activity* emits exactly one ``Preflight gate outcome`` row per
invocation and levels it from the verdict (FND-901): ``error`` when the run is
blocked or the source is unverifiable, ``warning`` when it proceeded with a
failed advisory check, ``info`` otherwise. A test that reads the row therefore
has to scan all three levels — one that watches ``info`` alone sees an empty
list on exactly the runs it was written to pin, and passes silently until a
verdict changes level.

**Boundary — what this module does and does not see.** Everything here reads
the gate activity's logger
(``application_sdk.execution._temporal.preflight_gate.logger``). The workflow
wrapper in ``application_sdk.app.base`` emits outcome rows of its own —
``skipped`` (``pre_gate_replay``, ``input_not_credential_resolvable``) and
``no_verdict`` — through Temporal's ``workflow.logger``, which this capture
does not read (it is temporalio's module-level logger; replacing it globally
would swallow every workflow's logging, and its stdlib fallback repacks
structured fields into ``extra=``). A test pinning those paths must assert on
``workflow.logger`` directly; one that reaches for this capture there gets an
empty list — flagged here so that absence reads as "wrong logger", not "no
outcome".

That is not hypothetical. ``atlan-powerbi-app`` shipped an ``info``-only reader
twelve days before FND-901 moved blocks to ``error``; four block-path tests then
asserted against an empty list. The reader was correct when written and became
wrong without being touched, which is the failure mode a shared helper exists to
prevent.

Two entry points:

* :func:`capture_preflight_outcomes` — a pytest fixture that reads the rows the
  gate's real logger delivers to a loguru sink and yields them. Prefer this;
  there is nothing to patch and no level to get wrong, and a passing assertion
  proves the row reached a sink with those fields — which a stand-in cannot.
* :func:`outcome_rows` / :func:`outcome_level` / :func:`single_outcome` — the
  same scan over a ``MagicMock`` logger, for suites that patch
  ``preflight_gate.logger`` themselves and want to keep doing so.

Both agree on one rule worth stating explicitly: a gate call emits *at most* one
outcome row, so :attr:`PreflightOutcomeCapture.one` and :func:`single_outcome`
assert exactly one rather than returning the first match. Returning the first
match hides a double emission, which is how a re-entrant ``_no_verdict`` once
slipped past the SDK's own suite.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import TYPE_CHECKING, Any

import pytest

from application_sdk.testing._preflight_capture import (
    OUTCOME_LEVELS,
    PreflightOutcomeCapture,
    _outcome_event_name,
    outcome_row_capture,
)
from application_sdk.testing.preflight_harness import (
    PreflightFault,
    PreflightScenarioReport,
    PreflightScenarioResult,
    PreflightSurface,
    run_preflight_scenarios,
)

if TYPE_CHECKING:
    from unittest.mock import MagicMock

__all__ = [
    "OUTCOME_LEVELS",
    "PreflightFault",
    "PreflightOutcomeCapture",
    "PreflightScenarioReport",
    "PreflightScenarioResult",
    "PreflightSurface",
    "capture_preflight_outcomes",
    "first_outcome_or_none",
    "outcome_level",
    "outcome_row_capture",
    "outcome_rows",
    "run_preflight_scenarios",
    "single_outcome",
]


@pytest.fixture
def capture_preflight_outcomes(
    monkeypatch: pytest.MonkeyPatch,  # noqa: ARG001 — kept: part of the released fixture signature
) -> Iterator[PreflightOutcomeCapture]:
    """Capture the gate's outcome rows from the real log sink and yield them.

    Adds a loguru sink for the test and records every outcome row the gate's
    logger delivers to it, at whichever level it arrives. Nothing is patched:
    the row goes through the SDK logger adapter exactly as in production, so
    a passing assertion proves the record reached a sink at that level with
    those bound fields — which a stand-in logger cannot prove. A row's payload
    is the record's bound fields as the sink saw them, so it also carries the
    context the adapter stamps on every record (``app_name``, ``source``, …).
    An ``exc_info`` passed to the gate's logger arrives as the record's
    exception and is surfaced under the ``exc_info`` key.

    Use this instead of patching ``preflight_gate.logger`` by hand: the capture
    reads every level the outcome row can arrive at, so a verdict that changes
    level does not silently empty the suite's assertions. It covers the rows the
    gate *activity* emits; the workflow-emitted ``skipped``/``no_verdict`` rows
    go through ``workflow.logger`` instead — see the module docstring.
    """
    with outcome_row_capture() as capture:
        yield capture


def _outcome_calls(mock_logger: MagicMock) -> list[tuple[str, dict[str, Any]]]:
    """``(level, payload)`` per captured row, in emission order.

    Read from ``mock_calls`` rather than each level's ``call_args_list`` so the
    result is chronological — the same order :class:`PreflightOutcomeCapture`
    keeps — and the two entry points cannot disagree on a double emission.
    """
    name = _outcome_event_name()
    return [
        (str(call[0]), dict(call.kwargs))
        for call in mock_logger.mock_calls
        if call[0] in OUTCOME_LEVELS and call.args and call.args[0] == name
    ]


def outcome_rows(mock_logger: MagicMock) -> list[dict[str, Any]]:
    """Every outcome row a ``MagicMock`` gate logger was called with, oldest first."""
    return [payload for _level, payload in _outcome_calls(mock_logger)]


def outcome_level(mock_logger: MagicMock) -> str | None:
    """The level the latest outcome row was emitted at, or ``None`` if no row was.

    Matches :attr:`PreflightOutcomeCapture.level`: on the (anomalous) double
    emission both report the most recent row's level.
    """
    calls = _outcome_calls(mock_logger)
    return calls[-1][0] if calls else None


def single_outcome(mock_logger: MagicMock) -> dict[str, Any]:
    """The single outcome row from a ``MagicMock`` gate logger, asserting exactly one."""
    rows = outcome_rows(mock_logger)
    assert len(rows) == 1, f"expected exactly 1 outcome row, got {len(rows)}: {rows}"
    return rows[0]


def first_outcome_or_none(mock_logger: MagicMock) -> dict[str, Any] | None:
    """The first outcome row, or ``None`` — for paths asserting no row was emitted."""
    rows = outcome_rows(mock_logger)
    return rows[0] if rows else None
