"""Contracts for ``App.run_lineage_coverage`` (ADR-0024)."""

from __future__ import annotations

from typing import Annotated

from pydantic import Field

from application_sdk.contracts.base import Input, MaxItems, Output

__all__ = ["LineageCoverageInput", "LineageCoverageOutput"]


class LineageCoverageInput(Input):
    """Input for ``App.run_lineage_coverage``.

    Args:
        output_prefix: Where the run's output for publish was uploaded (the
            ``transformed`` prefix): an object-store prefix or the local path
            that maps to it. The whole prefix is fetched and read.
        settings: Workflow settings that change which lineage is written, kept
            on the run's summary so a reader can tell why a type has none.
        connection_qualified_name: The connection the run crawled, for the
            summary.
        tenant_id: The tenant, for the summary.
        coverage_prefix: Where the three coverage files go. Empty: a
            ``lineage-coverage`` folder beside ``output_prefix``.
        run_id: The id the rows carry for this run. Empty: the workflow run's
            own id. An app whose readers already join on another id (the
            folder its output is under) passes that one.
        app_version: The app version the rows carry. Empty: the app's build id,
            or its declared version.
        expected_parts: Set by the SDK; leave it unset. How many of the app's
            activities started in this run before the coverage step. Each
            saves one recorder part, so fewer parts found means reasons were
            lost and the run reads ``DEGRADED`` (``RECORDER_PARTS_MISSING``).
            A count, not a list of activities: an extra part can hide a lost
            one. ``None``: not known, so not checked.
    """

    output_prefix: str
    settings: Annotated[dict[str, bool | int | str | None], MaxItems(50)] = Field(
        default_factory=dict
    )
    connection_qualified_name: str = ""
    tenant_id: str = ""
    coverage_prefix: str = ""
    run_id: str = ""
    app_version: str = ""
    expected_parts: int | None = None


class LineageCoverageOutput(Output):
    """What ``App.run_lineage_coverage`` returns. It never raises instead.

    Args:
        coverage_status: ``OK``, ``DEGRADED`` (rows written, known incomplete),
            ``FAILED`` (no rows) or ``SKIPPED`` (no spec declared, or lineage
            coverage is off).
        error: For ``FAILED``, the exception type; for ``DEGRADED``, the
            recorder's error if that is why.
        warnings: The summary's warnings.
        asset_rows: Rows written to the assets file.
        ref_rows: Rows written to the refs file.
        coverage_rate: ``VALID`` over settled assets that should have lineage.
        coverage_prefix: Where the files were uploaded.
        store_status: What ``App.store_lineage_coverage`` reported: ``OK``,
            ``FAILED`` or ``SKIPPED`` (the app stores rows nowhere else).
        store_error: For a ``FAILED`` store, the exception type.
    """

    coverage_status: str = "SKIPPED"
    error: str = ""
    warnings: Annotated[list[str], MaxItems(50)] = Field(default_factory=list)
    asset_rows: int = 0
    ref_rows: int = 0
    coverage_rate: float | None = None
    coverage_prefix: str = ""
    store_status: str = "SKIPPED"
    store_error: str = ""
