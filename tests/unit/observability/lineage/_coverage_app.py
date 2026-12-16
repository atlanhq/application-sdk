"""A stand-in app the coverage task tests import by name (as the child does)."""

from __future__ import annotations

from typing import Any, ClassVar

from application_sdk.observability.lineage import (
    AssetRule,
    CoverageSpec,
    CustomSqlParserFailure,
    FieldRule,
)


class AppOnlyReason(CustomSqlParserFailure):
    """Declared in the app's package and recorded by its code string."""

    code = "APP_ONLY_REASON"


SPEC = CoverageSpec(
    assets=(AssetRule("BiDataset"), AssetRule("BiBook")),
    fields=(FieldRule("BiField"),),
    sql_connectors=frozenset({"snowflake"}),
    generic_connectors=frozenset({"odbc"}),
)


class _Context:
    storage = None
    upstream_storage = None
    run_id = "run-1"
    workflow_id = "wf-1"


class FakeApp:
    """What the coverage task reads from an App, and nothing else."""

    lineage_coverage: ClassVar[CoverageSpec | None] = SPEC
    refine_lineage_coverage: ClassVar[Any] = None
    version: ClassVar[str] = "1.2.3"
    _app_build_id: ClassVar[str] = ""
    _app_name = "bi"
    context = _Context()
    stored: ClassVar[list[tuple[str, str]]] = []
    store_result: ClassVar[Any] = "OK"

    async def store_lineage_coverage(
        self, coverage_dir: str, summary: dict[str, Any]
    ) -> str:
        if isinstance(self.store_result, Exception):
            raise self.store_result
        type(self).stored.append((coverage_dir, summary["coverageStatus"]))
        return self.store_result


class NoSpecApp(FakeApp):
    lineage_coverage = None


class RefiningApp(FakeApp):
    @staticmethod
    def refine_lineage_coverage(asset: Any, recorded: Any, assessment: Any) -> Any:
        raise RuntimeError("an app's hook must not cost the run its rows")


def slow_classify(*args: Any) -> dict[str, Any]:
    """Stands in for ``classify_run`` in a child: holds its process a while."""
    import time

    time.sleep(8)
    return {"coverageStatus": "OK"}


def quick(value: int) -> int:
    return value + 1
