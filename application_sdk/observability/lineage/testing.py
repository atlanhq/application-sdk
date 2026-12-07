"""Test helpers for an app that adopts lineage coverage.

- :func:`capture_coverage`: record what a piece of lineage code says, with no
  worker and no interceptor.
- :func:`check_run`: classify a folder of output the way the coverage task
  does, and read the result.
- :func:`assert_coverage_never_changes_output`: the test every adopting app
  needs. Run the lineage step with coverage on and off; the files it writes
  must be byte-identical.
- :func:`assert_reasons_are_consistent`: no reason code is declared twice in
  the app's package.
"""

from __future__ import annotations

import contextlib
import hashlib
import os
import tempfile
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any

import orjson

from application_sdk.observability.lineage import coverage
from application_sdk.observability.lineage.reader import CoverageSpec
from application_sdk.observability.lineage.recorder import CoverageRecorder
from application_sdk.observability.lineage.run import (
    ASSETS_FILE,
    Refine,
    run_coverage_step,
)
from application_sdk.observability.lineage.taxonomy import ReasonRegistry

if TYPE_CHECKING:
    from application_sdk.app.base import App

__all__ = [
    "Captured",
    "RunCheck",
    "assert_coverage_never_changes_output",
    "assert_reasons_are_consistent",
    "capture_coverage",
    "check_run",
]


class Captured:
    """What a :func:`capture_coverage` block recorded."""

    def __init__(self, recorder: CoverageRecorder) -> None:
        self.recorder = recorder

    def codes_for(self, asset: str) -> list[str]:
        """Every reason code recorded for the asset: unusable, missing, partial."""
        held = self.recorder.get(asset)
        if held is None:
            return []
        return [*held.unusable, *held.missing, *held.partial]

    def field_codes_for(self, parent: str) -> dict[str, int]:
        held = self.recorder.get(parent)
        return dict(held.field_missing) if held is not None else {}

    @property
    def skipped_calls(self) -> int:
        return self.recorder.skipped_calls

    @property
    def error(self) -> str | None:
        return self.recorder.error


@contextlib.contextmanager
def capture_coverage() -> Iterator[Captured]:
    """Record the ``coverage.*`` calls made inside the block::

    with capture_coverage() as recorded:
        build_datasource_lineage(fixture)
    assert recorded.codes_for(QN) == ["CUSTOM_SQL_PARSER_FAILURE"]
    """
    recorder = CoverageRecorder()
    with coverage.use(recorder):
        yield Captured(recorder)


@dataclass
class RunCheck:
    """The result of :func:`check_run`."""

    summary: dict[str, Any]
    rows: list[dict[str, Any]] = field(default_factory=list)

    @property
    def status(self) -> str:
        return str(self.summary.get("coverageStatus"))

    @property
    def warnings(self) -> list[str]:
        return list(self.summary.get("warnings") or [])

    def count(self, reason_code: str) -> int:
        """Rows whose reason is ``reason_code``."""
        return sum(1 for row in self.rows if row.get("reasonCode") == reason_code)

    def verdicts(self) -> dict[str, int]:
        return dict(self.summary.get("verdicts") or {})

    def row(self, qualified_name: str) -> dict[str, Any]:
        for row in self.rows:
            if row.get("qualifiedName") == qualified_name:
                return row
        raise KeyError(qualified_name)


def check_run(
    app: type[App] | CoverageSpec,
    output: str,
    recorder: CoverageRecorder | Captured | None = None,
    refine: Refine | None = None,
) -> RunCheck:
    """Classify the output files under ``output`` as the coverage task would.

    ``app`` is the app class (its ``lineage_coverage`` spec and its package's
    reason classes are used) or a :class:`CoverageSpec`. ``recorder`` is what a
    :func:`capture_coverage` block recorded; left out, the run is read from
    the output alone.
    """
    if isinstance(app, CoverageSpec):
        spec, registry = app, ReasonRegistry()
    else:
        declared = app.lineage_coverage
        if declared is None:
            raise ValueError(f"{app.__name__} declares no lineage_coverage spec")
        spec = declared
        registry = ReasonRegistry.for_package(app.__module__)
        refine = refine or getattr(app, "refine_lineage_coverage", None)
    if not spec.app_name:
        spec = replace(spec, app_name="test")
    held = recorder.recorder if isinstance(recorder, Captured) else recorder
    paths = sorted(
        os.path.join(root, name)
        for root, _, names in os.walk(output)
        for name in names
        if name.endswith(".json")
    )
    with tempfile.TemporaryDirectory() as out:
        summary = run_coverage_step(
            paths, out, spec, held or CoverageRecorder(), registry, None, refine
        )
        rows: list[dict[str, Any]] = []
        assets = os.path.join(out, ASSETS_FILE)
        if os.path.exists(assets):
            with open(assets, "rb") as fh:
                rows = [orjson.loads(line) for line in fh if line.strip()]
    return RunCheck(summary=summary, rows=rows)


def _tree_digest(root: str) -> dict[str, str]:
    digests: dict[str, str] = {}
    for folder, _, names in os.walk(root):
        for name in names:
            path = os.path.join(folder, name)
            with open(path, "rb") as fh:
                digests[os.path.relpath(path, root)] = hashlib.sha256(
                    fh.read()
                ).hexdigest()
    return digests


def assert_coverage_never_changes_output(
    run_lineage: Callable[[str], object],
) -> Captured:
    """Run ``run_lineage(output_dir)`` with coverage off and on, and assert the
    two output trees are byte-identical. Returns what the second run recorded.

    ``run_lineage`` writes the lineage step's files under the folder it is
    given, and must be deterministic for the same input.
    """
    with (
        tempfile.TemporaryDirectory() as without,
        tempfile.TemporaryDirectory() as with_coverage,
    ):
        with coverage.use(None):
            run_lineage(without)
        with capture_coverage() as recorded:
            run_lineage(with_coverage)
        off, on = _tree_digest(without), _tree_digest(with_coverage)
        if off != on:
            changed = sorted(
                k for k in off.keys() | on.keys() if off.get(k) != on.get(k)
            )
            raise AssertionError(
                f"lineage output differs with coverage on: {changed[:10]}"
            )
    return recorded


def assert_reasons_are_consistent(package: str) -> ReasonRegistry:
    """Assert no reason code is declared by two classes of ``package`` (other
    than one restating the other). Returns the package's registry."""
    registry = ReasonRegistry.for_package(package)
    if registry.clashes:
        raise AssertionError(
            f"reason codes declared twice in {package}: {sorted(set(registry.clashes))}"
        )
    return registry
