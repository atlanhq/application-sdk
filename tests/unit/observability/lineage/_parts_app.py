"""The app whose real run the recorder-parts tests record and replay.

``tests/integration/test_lineage_coverage_parts.py`` runs it on a dev server
with lineage coverage on and writes ``fixtures/coverage_parts.json`` from it;
``test_coverage_replay.py`` replays that history on every PR. Module-level, as
a consumer app is: the workflow sandbox re-imports this module. Renaming the
class or its tasks invalidates the fixture; re-record it instead.
"""

from __future__ import annotations

import json

from application_sdk import storage
from application_sdk.app.base import App
from application_sdk.app.task import task
from application_sdk.contracts.lineage_coverage import LineageCoverageInput
from application_sdk.observability.lineage import (
    AssetRule,
    CoverageSpec,
    CustomSqlParserFailure,
    coverage,
)
from tests.unit.execution.fixtures.replay.replay_app import ReplayInput, ReplayOutput

CONN = "default/bi/1"

#: How many of the app's activities start before its coverage step.
ACTIVITIES_BEFORE_THE_STEP = 2


def output_prefix(workflow_id: str) -> str:
    """Where the run's output goes."""
    return f"coverage-parts-{workflow_id}/transformed"


def _entity(name: str) -> dict:
    return {
        "typeName": "BiDataset",
        "attributes": {"qualifiedName": f"{CONN}/{name}", "name": name},
    }


class CoveragePartsApp(App):
    """Two activities that each record a reason, then the coverage step."""

    lineage_coverage = CoverageSpec(assets=(AssetRule("BiDataset"),))

    @task(timeout_seconds=30, retry_max_attempts=1)
    async def write_output(self, input: ReplayInput) -> ReplayOutput:
        """Writes ``a`` (with a Process) and ``d`` (without), and says ``a``'s
        lineage is partial."""
        process = {
            "typeName": "Process",
            "attributes": {
                "qualifiedName": f"{CONN}/p/a",
                "inputs": [{"uniqueAttributes": {"qualifiedName": f"{CONN}/up"}}],
                "outputs": [{"uniqueAttributes": {"qualifiedName": f"{CONN}/a"}}],
            },
        }
        records = [_entity("a"), _entity("d"), process]
        await storage.upload_bytes(
            f"{output_prefix(input.workflow_id)}/chunk-0.json",
            "".join(json.dumps(r) + "\n" for r in records).encode(),
            compute_hash=False,
        )
        coverage.partial(CustomSqlParserFailure, asset=f"{CONN}/a")
        return ReplayOutput(result=input.value + 1)

    @task(timeout_seconds=30, retry_max_attempts=1)
    async def explain(self, input: ReplayInput) -> ReplayOutput:
        """Says why ``d`` has no lineage."""
        coverage.missing(CustomSqlParserFailure, asset=f"{CONN}/d")
        return ReplayOutput(result=input.value + 2)

    async def run(self, input: ReplayInput) -> ReplayOutput:
        await self.write_output(input)
        out = await self.explain(input)
        await self.run_lineage_coverage(
            LineageCoverageInput(output_prefix=output_prefix(input.workflow_id))
        )
        return out
