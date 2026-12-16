"""An app that adds ``run_lineage_coverage`` still replays its older runs.

A run in flight when the build that adds the call deploys has no coverage
activity in its history, so scheduling one on replay is a nondeterminism
error. ``workflow.patched("lineage-coverage-step")`` guards it.

v3.58.1 has no committed replay histories and no ``build_interceptors``, so
the history replays on the coverage branch are left out here; this checks the
guard itself.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest

from application_sdk.contracts.lineage_coverage import (
    LineageCoverageInput,
    LineageCoverageOutput,
)
from application_sdk.observability.lineage import AssetRule, CoverageSpec


class _WithSpec:
    lineage_coverage = CoverageSpec(assets=(AssetRule("BiDataset"),))

    def __init__(self) -> None:
        self.lineage_coverage_step = AsyncMock(
            return_value=LineageCoverageOutput(coverage_status="OK")
        )


@pytest.mark.parametrize("patched, expected", [(False, "SKIPPED"), (True, "OK")])
async def test_the_coverage_activity_is_scheduled_only_under_its_patch(
    patched: bool, expected: str
) -> None:
    from application_sdk.app import base

    app = _WithSpec()
    with (
        patch.object(base.workflow, "in_workflow", return_value=True),
        patch.object(base.workflow, "patched", return_value=patched) as marker,
    ):
        out = await base.App.run_lineage_coverage(
            app,  # type: ignore[arg-type]
            LineageCoverageInput(output_prefix="x"),
        )
    assert out.coverage_status == expected
    assert app.lineage_coverage_step.await_count == int(patched)
    marker.assert_called_once_with("lineage-coverage-step")
