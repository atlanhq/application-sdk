"""The coverage step: output files plus recorded reasons in, rows and a summary out.

:func:`run_coverage_step` is the one call an app makes after its lineage step. It
never raises. Whatever goes wrong, the app gets a summary whose
``coverageStatus`` says so, and the lineage it already wrote is untouched: this
step only reads the app's output and writes under its own directory.

Statuses:

- ``OK``: rows written from the output and the recorder.
- ``DEGRADED``: rows were written but are known to be incomplete or less exact.
  ``recorderError`` names the error that stopped the recorder during the lineage
  step (reasons recorded after it are missing, so a miss may read as
  uninstrumented). ``warnings`` lists what else was wrong:

  - ``PROCESS_OUTPUTS_WITHOUT_AN_ENTITY``: some Processes name an output that no
    entity file contains, so the step read an incomplete copy of the output.
  - ``UNREADABLE_LINES``: a line could not be parsed (a truncated file) or is
    JSON that is not a record, so whatever it held has no row.
  - ``RECORDER_SKIPPED_CALLS``: the recorder dropped calls with an unusable
    reason.
  - ``REFINE_ERRORS``: the app's ``refine`` hook raised, or returned something
    that is not an Assessment, for some assets; those rows keep the SDK's own
    verdict.
  - ``ORPHAN_RECORDED_KEYS``: a reason for an asset was recorded under a key
    that matches no asset in the output, so no row carries it (usually a key
    that doesn't match). ``orphanRecordedAssetKeys`` counts those keys.
    ``orphanRecordedKeys`` counts every unmatched key, including ones that
    hold only field reasons, which are counted and not a warning: a field's
    parent may be outside the run. ``orphanRecordedReasons`` counts the codes.
  - ``UNREGISTERED_REASON_CODES``: a code was recorded as a string that no
    reason class declares, so its rows read as uninstrumented.
    ``unregisteredReasonCodes`` counts the assets per code. A reason recorded
    as a class resolves to that class even when no registry lists it.
  - ``RECORDER_PARTS_UNREADABLE``: a recorder file another activity saved could
    not be read, so its reasons are missing. ``recorderUnreadableParts``
    counts them.
  - ``NO_JSON_OUTPUT``: no output file was read (none ends in ``.json``), so
    there are no rows; the output may be in a form the step does not read.
  - ``RECORDER_PARTS_MISSING``: fewer recorder parts were found than
    activities ran, so some activity's reasons were lost (a failed or
    timed-out save). ``recorderPartsMissing`` counts them.
- ``FAILED``: the step itself failed; ``coverageError`` names the exception type.

The step logs the run's count row (:data:`LINEAGE_COVERAGE_EVENT`) itself, with
the status, for every outcome including ``FAILED``. Apps don't log it.
"""

from __future__ import annotations

import contextlib
import os
from collections import Counter
from collections.abc import Callable, Iterable
from dataclasses import replace
from typing import Any, Protocol, TypeGuard, cast

import orjson

from application_sdk.observability.lineage.assessment import (
    Assessment,
    CoverageCounts,
    LineageStatus,
    assess,
)
from application_sdk.observability.lineage.outcome import (
    LINEAGE_COVERAGE_EVENT,
    coverage_outcome_fields,
)
from application_sdk.observability.lineage.reader import (
    CoverageSpec,
    DerivedAsset,
    ReadStats,
    read_run_output,
)
from application_sdk.observability.lineage.recorder import Recorded
from application_sdk.observability.lineage.taxonomy import (
    LineageReason,
    ReasonRegistry,
    UninstrumentedPath,
    Verdict,
)
from application_sdk.observability.logger_adaptor import get_logger

logger = get_logger(__name__)

__all__ = [
    "ASSETS_FILE",
    "LEDGER_VERSION",
    "REFS_FILE",
    "SUMMARY_FILE",
    "RecorderLike",
    "Refine",
    "classify",
    "log_coverage_event",
    "run_coverage_step",
    "write_coverage",
]

#: Bump when a row's keys or their meaning change.
LEDGER_VERSION = 9

ASSETS_FILE = "lineage-coverage-assets.json"
REFS_FILE = "lineage-coverage-refs.json"
SUMMARY_FILE = "lineage-coverage.json"

Refine = Callable[[DerivedAsset, Recorded | None, Assessment], Assessment | None]


class RecorderLike(Protocol):
    """What the coverage step needs from a recorder: what was recorded per key."""

    def get(self, key: str) -> Recorded | None: ...


def _asset_codes(recorded: Recorded) -> list[str]:
    """The reason codes held for the asset itself: the ones a verdict resolves."""
    return [*recorded.unusable, *recorded.missing, *recorded.partial]


def _reason_keys(recorder: object) -> set[str]:
    """The recorder's keys that hold a reason; empty if it can't list them."""
    try:
        list_keys = getattr(recorder, "reason_keys", None)
        return {str(key) for key in list_keys()} if callable(list_keys) else set()
    except Exception:  # noqa: BLE001 - a warning must not cost the run its rows
        return set()


class _Reasons:
    """Code -> reason class for one run: the registry first (an app's
    restatement wins), then the class the recorder was handed. A code neither
    knows resolves as the registry resolves it (uninstrumented, one warning).
    """

    def __init__(self, registry: ReasonRegistry, recorder: object) -> None:
        self._registry = registry
        self._recorded = getattr(recorder, "reason_class", None)

    def _lookup(self, code: str) -> type[LineageReason] | None:
        reason = self._registry.get(code)
        if reason is None and callable(self._recorded):
            try:
                found = self._recorded(code)
            except Exception:  # noqa: BLE001 - fall back to the registry
                found = None
            if isinstance(found, type) and issubclass(found, LineageReason):
                reason = found
        return reason

    def resolve(self, code: str | None) -> type[LineageReason]:
        if code is None:
            return UninstrumentedPath
        return self._lookup(code) or self._registry.resolve(code)

    def __contains__(self, code: object) -> bool:
        return isinstance(code, str) and self._lookup(code) is not None


def _type_reason(
    recorder: object, type_name: str, reasons: _Reasons, unregistered: Counter[str]
) -> tuple[type[LineageReason], str | None] | None:
    """The reason the app gave for every asset of the type, if any."""
    try:
        lookup = getattr(recorder, "type_reason", None)
        held = lookup(type_name) if callable(lookup) else None
        if not held:
            return None
        code, basis = held
        if code not in reasons:
            unregistered[code] += 1
        return reasons.resolve(code), basis
    except Exception:  # noqa: BLE001 - the row keeps the verdict from the output
        return None


def classify(
    asset: DerivedAsset,
    recorded: Recorded | None,
    spec: CoverageSpec,
    registry: ReasonRegistry,
    type_reason: tuple[type[LineageReason], str | None] | None = None,
) -> Assessment:
    """The stage-1 verdict for one asset.

    Order: what the app said can't be trusted (``unusable``), then what the
    output shows, then why nothing was built: the reason the app gave for the
    whole type (``type_reason``, only for an asset with no Process), then the
    asset's own (``missing``).

    Refs decide the verdict only when nothing else links the asset: no input
    that names an asset outright. With one, the asset has lineage whatever its
    refs can do: a resolvable ref keeps it PENDING
    (and marks that it has lineage besides its refs, so a later lookup miss
    makes it INVALID, not MISSING), and refs that can't resolve (a file source,
    a generic connector) leave it as the output shows it.

    An asset that would stay PENDING with no asset-level partial takes its
    fields' most frequent reason (:func:`_field_partial`) and is INVALID: no
    lookup outcome can make it whole, and ``settle`` leaves a verdict that is
    not PENDING as it is. An asset the output shows VALID keeps its verdict
    whatever its fields recorded.
    """
    if recorded is not None and recorded.unusable:
        return assess(
            LineageStatus.MISSING_LINEAGE, registry.resolve(recorded.unusable[0])
        )
    partial = (
        registry.resolve(recorded.partial[0])
        if recorded is not None and recorded.partial
        else None
    )
    from_fields = _field_partial(recorded, registry) if partial is None else None
    if asset.processes and asset.refs:
        linked_otherwise = asset.concrete_inputs > 0
        if asset.resolvable_refs:
            if from_fields is not None:
                invalid = assess(LineageStatus.PARTIAL_LINEAGE, from_fields)
                return replace(invalid, other_lineage=linked_otherwise)
            pending = assess(LineageStatus.PENDING, partial)
            return replace(pending, other_lineage=linked_otherwise)
        if not linked_otherwise:
            if any(spec.connector_is_generic(c) for c in asset.ref_connectors):
                return assess(LineageStatus.MISSING_LINEAGE, spec.generic_reason)
            verdict = assess(LineageStatus.MISSING_LINEAGE, spec.non_sql_reason)
            if verdict.verdict is Verdict.VALID_NONE:
                return Assessment(verdict.verdict, verdict.reason, "refs_not_sql")
            return verdict
    if asset.has_lineage:
        if partial is not None:
            return assess(LineageStatus.PARTIAL_LINEAGE, partial)
        return assess(LineageStatus.HAS_LINEAGE)
    return _without_lineage(asset, recorded, registry, type_reason)


def _field_partial(
    recorded: Recorded | None, registry: ReasonRegistry
) -> type[LineageReason] | None:
    """The reason the asset's fields gave most often for missing lineage, to
    stand as the partial of an asset that would otherwise stay PENDING with
    none of its own.

    Only a reason that is a gap counts: one that expects no lineage
    (``expected``) is by design, and a code no reason class declares (it
    resolves as uninstrumented) can't say why. A tie goes to the reason
    recorded first, as everywhere else in the verdict. ``None`` when no field
    reason counts. Never raises.
    """
    if recorded is None or not recorded.field_missing:
        return None
    best: type[LineageReason] | None = None
    best_count = 0
    try:
        # A Counter keeps the order codes were first recorded in.
        for code, count in recorded.field_missing.items():
            reason = registry.resolve(code)
            if reason is UninstrumentedPath or reason.expected:
                continue
            if count > best_count:
                best, best_count = reason, count
    except Exception:  # noqa: BLE001 - the asset keeps the verdict without it
        return None
    return best


def _without_lineage(
    asset: DerivedAsset,
    recorded: Recorded | None,
    registry: ReasonRegistry,
    type_reason: tuple[type[LineageReason], str | None] | None,
) -> Assessment:
    """Why an asset that has no lineage has none."""
    if type_reason is not None and asset.processes == 0:
        # Said once for the type (a setting turns its lineage off): it explains
        # an asset nothing was written for, whatever a path recorded on the way.
        reason, basis = type_reason
        verdict = assess(LineageStatus.MISSING_LINEAGE, reason)
        return replace(verdict, basis=basis) if basis else verdict
    # The first reason recorded stands: later paths are fallbacks of the first.
    code = None
    if recorded is not None:
        # Nothing was built: a partial failure is then the whole explanation.
        codes = recorded.missing or recorded.partial
        code = codes[0] if codes else None
    return assess(
        LineageStatus.MISSING_LINEAGE,
        registry.resolve(code) if code else UninstrumentedPath,
    )


def _orphans(recorder: RecorderLike, unclaimed: set[str]) -> tuple[int, Counter[str]]:
    """What was recorded under keys no asset claimed: how many of those keys
    hold a reason for an asset, and every reason code with its count.

    Only a lost asset reason is a warning: field reasons under a parent the
    run doesn't hold are counted, since that parent may be out of scope.
    """
    asset_keys = 0
    reasons: Counter[str] = Counter()
    for key in unclaimed:
        orphan = recorder.get(key)
        if orphan is not None:
            codes = _asset_codes(orphan)
            asset_keys += bool(codes)
            reasons.update(codes)
            # Field reasons are held as counts.
            reasons.update(orphan.field_missing)
    return asset_keys, reasons


def _usable_assessment(value: object) -> TypeGuard[Assessment]:
    """An Assessment whose verdict and reason are what a row can be built from."""
    if not isinstance(value, Assessment) or not isinstance(value.verdict, Verdict):
        return False
    reason = value.reason
    return reason is None or (
        isinstance(reason, type) and issubclass(reason, LineageReason)
    )


def _recorded_columns(recorded: Recorded, assessment: Assessment) -> dict[str, Any]:
    """What the recorder held for the asset, as row keys (absent when empty)."""
    out: dict[str, Any] = {}
    # The code string as recorded, so one the registry doesn't know stays visible.
    if assessment.verdict in (Verdict.INVALID, Verdict.PENDING):
        # The reason on these rows came from a partial failure.
        codes = recorded.partial
    else:
        codes = recorded.unusable or recorded.missing or recorded.partial
    if (
        codes
        and assessment.reason is UninstrumentedPath
        and codes[0] != UninstrumentedPath.code
    ):
        out["recordedCode"] = codes[0]
    for key, value in (
        ("failedAttempts", list(recorded.missing)),
        ("partialFailures", list(recorded.partial)),
        ("unusable", list(recorded.unusable)),
        ("reasonDetails", recorded.details),
        ("attributes", recorded.attributes),
        ("fieldReasons", dict(recorded.field_missing)),
    ):
        if value:
            out[key] = value
    return out


def _row(
    asset: DerivedAsset,
    recorded: Recorded | None,
    assessment: Assessment,
    key: str,
) -> dict[str, Any]:
    kind = asset.lineage_kind
    row: dict[str, Any] = {
        "assetType": asset.type_name,
        "qualifiedName": asset.qualified_name,
        "name": asset.name,
        "assetKey": key,
        **assessment.to_row(),
        "hasLineage": asset.has_lineage,
        "lineageKind": kind.value if kind else None,
        "processCount": asset.processes,
        "processQualifiedName": asset.process_qualified_name,
        "inputCount": asset.inputs,
        "concreteInputCount": asset.concrete_inputs,
        "crossSourceInputCount": asset.cross_source_inputs,
        "refCount": asset.refs,
        "resolvableRefCount": asset.resolvable_refs,
        "refConnectors": sorted(asset.ref_connectors),
        "fieldsTotal": asset.fields_total,
        "fieldsWithLineage": asset.fields_with_lineage,
        "fieldsPending": asset.fields_pending,
        "columnRefCount": asset.column_refs,
        "resolvableColumnRefCount": asset.resolvable_column_refs,
    }
    if asset.attributes:
        row["entityAttributes"] = asset.attributes
    if recorded is not None:
        row.update(_recorded_columns(recorded, assessment))
    return row


def write_coverage(
    paths: Iterable[str],
    output_dir: str,
    spec: CoverageSpec,
    recorder: RecorderLike,
    registry: ReasonRegistry,
    run: dict[str, Any] | None = None,
    refine: Refine | None = None,
    *,
    missing_parts: int = 0,
) -> dict[str, Any]:
    """Write the asset rows, the ref rows and the summary. Raises on failure;
    apps call :func:`run_coverage_step`, which doesn't.

    ``missing_parts`` is how many recorder files the caller expected and did
    not find (the SDK's coverage task)."""
    os.makedirs(output_dir, exist_ok=True)
    stats = ReadStats()
    counts = CoverageCounts()
    by_type: dict[str, Counter[str]] = {}
    rows = with_lineage = resolvable_refs = refine_errors = 0
    # Recorded keys no asset has claimed yet, and codes the registry lacks.
    unclaimed = _reason_keys(recorder)
    unregistered: Counter[str] = Counter()
    reasons = _Reasons(registry, recorder)
    assets_path = os.path.join(output_dir, ASSETS_FILE)
    refs_path = os.path.join(output_dir, REFS_FILE)
    with open(refs_path, "wb") as refs_out, open(assets_path, "wb") as assets_out:
        for asset in read_run_output(paths, spec, refs_out, stats):
            key = spec.key_for(asset.type_name, asset.qualified_name)
            recorded = recorder.get(key)
            if recorded is not None:
                unclaimed.discard(key)
                unregistered.update(
                    {c for c in _asset_codes(recorded) if c not in reasons}
                )
            # The run's resolver stands in for the registry: same ``resolve``.
            assessment = classify(
                asset,
                recorded,
                spec,
                cast("ReasonRegistry", reasons),
                _type_reason(recorder, asset.type_name, reasons, unregistered),
            )
            if refine is not None:
                # The app's hook must not cost the run its rows.
                try:
                    refined = refine(asset, recorded, assessment)
                except Exception:  # noqa: BLE001 - keep the SDK's verdict
                    refined = None
                    refine_errors += 1
                if _usable_assessment(refined):
                    # What the output showed stays known, whatever the hook kept.
                    assessment = replace(
                        refined,
                        other_lineage=refined.other_lineage or assessment.other_lineage,
                    )
                elif refined is not None:
                    # Not a verdict: as much the hook's error as raising.
                    refine_errors += 1
            kind = asset.lineage_kind
            counts.add(assessment, kind.value if kind else None)
            with_lineage += asset.has_lineage
            resolvable_refs += asset.resolvable_refs
            by_type.setdefault(asset.type_name, Counter())[
                assessment.verdict.value
            ] += 1
            assets_out.write(
                orjson.dumps(_row(asset, recorded, assessment, key), default=str)
            )
            assets_out.write(b"\n")
            rows += 1
    orphan_asset_keys, orphan_reasons = _orphans(recorder, unclaimed)
    recorder_error = getattr(recorder, "error", None)
    skipped_calls = getattr(recorder, "skipped_calls", 0) or 0
    unreadable_parts = getattr(recorder, "unreadable_parts", 0) or 0
    warnings = [
        name
        for name, hit in (
            (
                "PROCESS_OUTPUTS_WITHOUT_AN_ENTITY",
                stats.process_outputs_without_an_entity,
            ),
            ("UNREADABLE_LINES", stats.unreadable_lines),
            ("NO_JSON_OUTPUT", stats.files == 0),
            ("RECORDER_SKIPPED_CALLS", skipped_calls),
            ("RECORDER_PARTS_UNREADABLE", unreadable_parts),
            ("REFINE_ERRORS", refine_errors),
            ("ORPHAN_RECORDED_KEYS", orphan_asset_keys),
            ("UNREGISTERED_REASON_CODES", len(unregistered)),
            ("RECORDER_PARTS_MISSING", missing_parts),
        )
        if hit
    ]
    status = "DEGRADED" if recorder_error or warnings else "OK"
    summary: dict[str, Any] = {
        "appName": spec.app_name,
        "ledgerVersion": LEDGER_VERSION,
        "coverageStatus": status,
        "recorderError": recorder_error,
        "recorderSkippedCalls": skipped_calls,
        "recorderUnreadableParts": unreadable_parts,
        "recorderPartsMissing": missing_parts,
        "refineErrors": refine_errors,
        "orphanRecordedKeys": len(unclaimed),
        "orphanRecordedAssetKeys": orphan_asset_keys,
        "orphanRecordedReasons": dict(sorted(orphan_reasons.items())),
        "unregisteredReasonCodes": dict(sorted(unregistered.items())),
        "warnings": warnings,
        "run": run or {},
        "totals": {
            "assets": rows,
            "withLineage": with_lineage,
            "refs": stats.refs,
            "resolvableRefs": resolvable_refs,
            "coverageRate": counts.coverage_rate,
            "coverageRateByKind": counts.coverage_rate_by_kind,
        },
        "verdicts": {v.value: n for v, n in sorted(counts.verdicts.items())},
        "byType": {t: dict(sorted(c.items())) for t, c in sorted(by_type.items())},
        "byKind": counts.by_kind,
        "gaps": {g.value: n for g, n in sorted(counts.gaps.items())},
        "categories": dict(sorted(counts.categories.items())),
        "read": {
            "files": stats.files,
            "entities": stats.entities,
            "processes": stats.processes,
            "columnProcesses": stats.column_processes,
            "unreadableLines": stats.unreadable_lines,
            "recordsWithoutIdentity": stats.records_without_identity,
            "processOutputsWithoutAnAsset": stats.process_outputs_without_an_asset,
            "processOutputsWithoutAnEntity": stats.process_outputs_without_an_entity,
        },
        "outcome": coverage_outcome_fields(counts, spec.app_name, status),
    }
    with open(os.path.join(output_dir, SUMMARY_FILE), "wb") as fh:
        fh.write(orjson.dumps(summary, option=orjson.OPT_INDENT_2, default=str))
    return summary


def run_coverage_step(
    paths: Iterable[str],
    output_dir: str,
    spec: CoverageSpec,
    recorder: RecorderLike,
    registry: ReasonRegistry,
    run: dict[str, Any] | None = None,
    refine: Refine | None = None,
    *,
    log_event: bool = True,
    missing_parts: int = 0,
) -> dict[str, Any]:
    """Run coverage after the lineage step. Never raises.

    Returns the summary; on failure, a summary with ``coverageStatus: FAILED``
    (also written to ``output_dir`` when that is still possible). Either way the
    summary has an ``outcome`` and the step has logged it as the run's
    :data:`LINEAGE_COVERAGE_EVENT`; the app logs nothing.

    ``log_event=False`` is for a caller that runs this in a child process and
    logs the event itself from the summary (the SDK's coverage task).
    ``missing_parts``: see :func:`write_coverage`.
    """
    try:
        summary = write_coverage(
            paths,
            output_dir,
            spec,
            recorder,
            registry,
            run,
            refine,
            missing_parts=missing_parts,
        )
    except Exception as exc:  # noqa: BLE001 - reported as FAILED, never raised
        summary = _failed_summary(spec, output_dir, run, exc)
    if log_event:
        log_coverage_event(summary)
    return summary


def log_coverage_event(summary: dict[str, Any]) -> None:
    """Log a summary's count row as :data:`LINEAGE_COVERAGE_EVENT`. Never raises."""
    with contextlib.suppress(Exception):
        logger.info(LINEAGE_COVERAGE_EVENT, **summary["outcome"])


def _failed_summary(
    spec: CoverageSpec | None,
    output_dir: str | None,
    run: dict[str, Any] | None,
    exc: Exception,
    *,
    error: str | None = None,
) -> dict[str, Any]:
    """The FAILED summary, written to ``output_dir`` when possible (not at all
    when it is ``None``). Never raises.

    ``error`` names the cause when the caller knows it better than ``exc``
    (the coverage task's ``InsufficientDisk``, ``OutputDownloadFailed``,
    ``OutputNotFound``); the summary and the log then carry it."""
    cause = error or type(exc).__name__
    failed: dict[str, Any] = {
        "ledgerVersion": LEDGER_VERSION,
        "coverageStatus": "FAILED",
        "coverageError": cause,
        "run": run or {},
    }
    with contextlib.suppress(Exception):
        app_name = getattr(spec, "app_name", None)
        failed["appName"] = app_name
        # Zero counts: nothing was assessed. The status is what the fleet reads.
        failed["outcome"] = coverage_outcome_fields(
            CoverageCounts(), str(app_name or ""), "FAILED"
        )
    failed.setdefault("outcome", {"lineage_coverage_status": "FAILED"})
    with contextlib.suppress(Exception):
        logger.warning(
            "Lineage coverage step failed with %s; lineage is unaffected",
            cause,
            # A raised exception keeps its traceback in the log (a classify
            # child's raise site included); a stand-in made only to name the
            # cause has none to show.
            exc_info=exc if error is None or exc.__traceback__ is not None else None,
        )
    if output_dir is None:
        return failed
    # Its own block: a logger that raises must not skip the cleanup.
    with contextlib.suppress(Exception):
        os.makedirs(output_dir, exist_ok=True)
        for name in (ASSETS_FILE, REFS_FILE):
            partial = os.path.join(output_dir, name)
            if os.path.exists(partial):
                os.remove(partial)
        with open(os.path.join(output_dir, SUMMARY_FILE), "wb") as fh:
            fh.write(orjson.dumps(failed, option=orjson.OPT_INDENT_2))
    return failed
