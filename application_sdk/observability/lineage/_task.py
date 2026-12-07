"""The coverage task: what ``App.run_lineage_coverage`` runs in its own activity.

Download the run's output and every recorder part, merge the parts, classify in
a child process, write the three files, log the run's count row, hand the rows
to the app's store hook, upload. It never raises: whatever goes wrong, the
result's ``coverage_status`` says so and the lineage the app already wrote is untouched.

Recorder parts: the coverage interceptor saves what each activity recorded as
``<run prefix>/lineage-coverage/parts/<activity id>.json``. A retried activity
overwrites its own part, so nothing is recorded twice. Parts are merged in the
order their activities started, so "the first reason recorded stands" holds
across activities.
"""

from __future__ import annotations

import asyncio
import glob
import importlib
import os
import shutil
import tempfile
from dataclasses import replace
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, cast

import orjson

from application_sdk.contracts.lineage_coverage import (
    LineageCoverageInput,
    LineageCoverageOutput,
)
from application_sdk.observability.lineage.recorder import CoverageRecorder
from application_sdk.observability.lineage.run import (
    ASSETS_FILE,
    REFS_FILE,
    _failed_summary,
    log_coverage_event,
    run_coverage_step,
)
from application_sdk.observability.lineage.taxonomy import ReasonRegistry
from application_sdk.observability.logger_adaptor import get_logger

if TYPE_CHECKING:
    from obstore.store import ObjectStore

    from application_sdk.app.base import App
    from application_sdk.observability.lineage.run import Refine

logger = get_logger(__name__)

__all__ = [
    "COVERAGE_DIR",
    "PARTS_DIR",
    "RECORDED_FILE",
    "classify_run",
    "coverage_enabled",
    "merge_parts",
    "part_key",
    "run_lineage_coverage",
]

#: The folder the coverage files go in, beside the run's output.
COVERAGE_DIR = "lineage-coverage"
#: Under the run prefix: one recorder file per activity that recorded anything.
PARTS_DIR = f"{COVERAGE_DIR}/parts"
#: The merged recorder, written beside the coverage files.
RECORDED_FILE = "recorded.json"

#: Kill the classifier's child process after this long; the run reads FAILED.
CLASSIFY_TIMEOUT_SECONDS = 1500.0
#: The app's store hook (its MDLH write) gets this long; then it reads FAILED.
STORE_TIMEOUT_SECONDS = 600.0

#: Tests switch this off to classify in-process.
_ISOLATE = True


def coverage_enabled() -> bool:
    """Whether lineage coverage is on for this worker
    (``APPLICATION_SDK_ENABLE_LINEAGE_COVERAGE``). Never raises."""
    try:
        from application_sdk.execution.settings import (  # noqa: PLC0415 — cold path; execution imports app.base
            load_interceptor_settings,
        )

        return bool(load_interceptor_settings().enable_lineage_coverage)
    except Exception:  # noqa: BLE001
        return False


def part_key(run_prefix: str, activity_id: str) -> str:
    """The object-store key of one activity's recorder part."""
    safe = "".join(c if c.isalnum() or c in "-_." else "_" for c in str(activity_id))
    return f"{run_prefix.rstrip('/')}/{PARTS_DIR}/{safe or 'activity'}.json"


def merge_parts(parts_dir: str) -> CoverageRecorder:
    """One recorder from every part under ``parts_dir``, in activity start
    order. Never raises: a part that can't be read is counted
    (``unreadable_parts``) and the rest are kept."""
    merged = CoverageRecorder()
    merged.enabled = False  # read-only from here on
    try:
        loaded: list[tuple[str, str, CoverageRecorder]] = []
        for path in sorted(
            glob.glob(os.path.join(parts_dir, "**", "*.json"), recursive=True)
        ):
            started = ""
            try:
                with open(path, "rb") as fh:
                    data = fh.read()
                payload = orjson.loads(data)
                if not isinstance(payload, dict):
                    raise TypeError("part is not an object")
                started = str(payload.get("startedAt") or "")
                part = CoverageRecorder.loads(data)
            except Exception:  # noqa: BLE001 - count it, keep the rest
                merged.unreadable_parts += 1
                continue
            loaded.append((started, path, part))
        for _, _, part in sorted(loaded, key=lambda item: (item[0], item[1])):
            merged.merge(part)
    except Exception as exc:  # noqa: BLE001 - coverage must not fail the run
        merged.error = merged.error or type(exc).__name__
    return merged


def _app_class(module: str, qualname: str) -> type[App]:
    target: Any = importlib.import_module(module)
    for name in qualname.split("."):
        target = getattr(target, name)
    return cast("type[App]", target)


def classify_run(
    app_module: str,
    app_qualname: str,
    app_name: str,
    output_dir: str,
    coverage_dir: str,
    run: dict[str, Any],
) -> dict[str, Any]:
    """Classify one run. Module-level and picklable by reference: this is what
    the child process runs. Never raises; returns the summary.

    The app class is imported by name, so its spec, its reason classes and its
    optional ``refine_lineage_coverage`` hook need no pickling. The module that
    defines the spec must import the app's reason classes.
    """
    spec = None
    try:
        app_cls = _app_class(app_module, app_qualname)
        spec = app_cls.lineage_coverage
        if spec is None:
            raise TypeError(f"{app_qualname} declares no lineage_coverage spec")
        if not spec.app_name:
            spec = replace(spec, app_name=app_name)
        registry = ReasonRegistry.for_package(app_module)
        refine: Any = getattr(app_cls, "refine_lineage_coverage", None)
        recorder = CoverageRecorder.load(os.path.join(coverage_dir, RECORDED_FILE))
        paths = sorted(
            glob.glob(os.path.join(output_dir, "**", "*.json"), recursive=True)
        )
        return run_coverage_step(
            paths,
            coverage_dir,
            spec,
            recorder,
            registry,
            run,
            cast("Refine", refine) if callable(refine) else None,
            log_event=False,
        )
    except Exception as exc:  # noqa: BLE001 - reported as FAILED, never raised
        return _failed_summary(spec, coverage_dir, run, exc)


def _count_lines(path: str) -> int:
    try:
        with open(path, "rb") as fh:
            return sum(1 for _ in fh)
    except OSError:
        return 0


def _local_dir(prefix: str) -> str | None:
    """``prefix`` as a local directory that already holds files, if it is one."""
    try:
        if os.path.isdir(prefix) and any(os.scandir(prefix)):
            return prefix
    except OSError:
        return None
    return None


async def _fetch(prefix: str, local_dir: str, store: ObjectStore | None) -> int:
    """Download everything under ``prefix`` into ``local_dir``. Never raises;
    returns how many objects landed."""
    from application_sdk.storage import (  # noqa: PLC0415 — circular: storage loads modules that import app.base
        download_prefix,
        normalize_key,
    )

    try:
        files = await download_prefix(
            normalize_key(prefix),
            local_dir,
            store,
            strip_prefix=True,
        )
        return len(files)
    except Exception:
        logger.warning(
            "Lineage coverage could not download %s; lineage is unaffected",
            prefix,
            exc_info=True,
        )
        return 0


async def _store_rows(
    app: App, coverage_dir: str, summary: dict[str, Any]
) -> tuple[str, str]:
    """Run the app's store hook. Never raises; ``(status, error)``."""
    try:
        status = await asyncio.wait_for(
            app.store_lineage_coverage(coverage_dir, summary),
            timeout=STORE_TIMEOUT_SECONDS,
        )
        status = str(status or "SKIPPED")
        return (status, "") if status in ("OK", "SKIPPED") else ("FAILED", status)
    except Exception as exc:
        logger.warning(
            "Lineage coverage rows were not stored (%s); the files are unaffected",
            type(exc).__name__,
            exc_info=True,
        )
        return "FAILED", type(exc).__name__


async def run_lineage_coverage(
    app: App, input: LineageCoverageInput
) -> LineageCoverageOutput:
    """Body of ``App.lineage_coverage_step``. Never raises."""
    try:
        return await _run(app, input)
    except Exception as exc:
        logger.warning(
            "Lineage coverage failed with %s; lineage is unaffected",
            type(exc).__name__,
            exc_info=True,
        )
        return LineageCoverageOutput(coverage_status="FAILED", error=type(exc).__name__)


def _run_metadata(
    app: App, input: LineageCoverageInput, release_version: str
) -> dict[str, Any]:
    """What the summary and every row say about the run."""
    app_cls = type(app)
    context = app.context
    return {
        "runId": input.run_id or context.run_id,
        "workflowId": context.workflow_id,
        "connectionQualifiedName": input.connection_qualified_name,
        "tenantId": input.tenant_id,
        "appVersion": input.app_version
        or release_version
        or app_cls._app_build_id
        or app_cls.version,
        "startedAt": datetime.now(UTC).isoformat(),
        "settings": dict(input.settings),
    }


async def _classify(
    app: App, output_dir: str, coverage_dir: str, run: dict[str, Any]
) -> dict[str, Any]:
    """Classify in a child process with a timeout; a FAILED summary if the
    child died, timed out or could not start. Never raises."""
    from application_sdk._runtime.offload import (  # noqa: PLC0415 — cold path
        run_best_effort,
        run_in_thread,
    )

    app_cls = type(app)
    args = (
        app_cls.__module__,
        app_cls.__qualname__,
        app._app_name,
        output_dir,
        coverage_dir,
        run,
    )
    summary: dict[str, Any] | None
    if _ISOLATE:
        summary = await run_best_effort(
            classify_run,
            *args,
            label="Lineage coverage",
            logger=logger,
            timeout=CLASSIFY_TIMEOUT_SECONDS,
            max_workers=1,
        )
    else:
        summary = await run_in_thread(classify_run, *args)
    if not isinstance(summary, dict):
        summary = _failed_summary(
            app_cls.lineage_coverage, coverage_dir, run, ChildProcessError()
        )
    return summary


async def _run(app: App, input: LineageCoverageInput) -> LineageCoverageOutput:
    from application_sdk import (  # noqa: PLC0415 — deferred-constant import, read at call time so tests can patch it
        constants,
    )
    from application_sdk._runtime.offload import (  # noqa: PLC0415 — cold path
        run_in_thread,
    )
    from application_sdk.storage import (  # noqa: PLC0415 — circular: storage loads modules that import app.base
        normalize_key,
        upload_prefix,
    )

    app_cls = type(app)
    if app_cls.lineage_coverage is None or not coverage_enabled():
        return LineageCoverageOutput(coverage_status="SKIPPED")

    context = app.context
    deployment = context.storage
    output_prefix = input.output_prefix.rstrip("/")
    coverage_prefix = (
        input.coverage_prefix.rstrip("/")
        or f"{os.path.dirname(output_prefix)}/{COVERAGE_DIR}"
    )
    run = _run_metadata(app, input, constants.APPLICATION_VERSION)

    os.makedirs(constants.TEMPORARY_PATH, exist_ok=True)
    work = await run_in_thread(
        tempfile.mkdtemp, prefix="lineage-coverage-", dir=constants.TEMPORARY_PATH
    )
    try:
        output_dir = os.path.join(work, "output")
        coverage_dir = os.path.join(work, COVERAGE_DIR)
        parts_dir = os.path.join(work, "parts")
        for path in (output_dir, coverage_dir, parts_dir):
            os.makedirs(path, exist_ok=True)

        # Always the whole prefix, into a fresh folder: a worker that holds
        # part of the output from an earlier step must not read half a run.
        fetched = await _fetch(
            output_prefix, output_dir, context.upstream_storage or deployment
        )
        if not fetched:
            # No object store behind the run (local development): the prefix
            # is then the local folder itself.
            local = _local_dir(input.output_prefix)
            if local is None:
                summary = _failed_summary(
                    app_cls.lineage_coverage, coverage_dir, run, FileNotFoundError()
                )
                log_coverage_event(summary)
                return LineageCoverageOutput(
                    coverage_status="FAILED",
                    error="OutputNotFound",
                    coverage_prefix=coverage_prefix,
                )
            output_dir = local

        run_prefix = _run_prefix()
        if run_prefix:
            await _fetch(f"{run_prefix}/{PARTS_DIR}", parts_dir, deployment)
        merged = await run_in_thread(merge_parts, parts_dir)
        await run_in_thread(merged.save, os.path.join(coverage_dir, RECORDED_FILE))

        summary = await _classify(app, output_dir, coverage_dir, run)
        log_coverage_event(summary)

        status = str(summary.get("coverageStatus") or "FAILED")
        # Also for a FAILED run: the app's store then holds the run's row with
        # that status, so a reader of the store sees the gap.
        store_status, store_error = await _store_rows(app, coverage_dir, summary)
        try:
            await upload_prefix(
                coverage_dir, normalize_key(coverage_prefix), deployment
            )
        except Exception as exc:
            logger.warning(
                "Lineage coverage files were not uploaded (%s)",
                type(exc).__name__,
                exc_info=True,
            )
            return LineageCoverageOutput(
                coverage_status="FAILED",
                error=type(exc).__name__,
                coverage_prefix=coverage_prefix,
                store_status=store_status,
                store_error=store_error,
            )
        totals = summary.get("totals") or {}
        return LineageCoverageOutput(
            coverage_status=status,
            error=str(
                summary.get("coverageError") or summary.get("recorderError") or ""
            ),
            warnings=[str(w) for w in (summary.get("warnings") or [])][:50],
            asset_rows=_count_lines(os.path.join(coverage_dir, ASSETS_FILE)),
            ref_rows=_count_lines(os.path.join(coverage_dir, REFS_FILE)),
            coverage_rate=totals.get("coverageRate"),
            coverage_prefix=coverage_prefix,
            store_status=store_status,
            store_error=store_error,
        )
    finally:
        try:
            await run_in_thread(shutil.rmtree, work, True)
        except Exception:  # noqa: BLE001, S110 - scratch cleanup must not fail the run
            pass


def _run_prefix() -> str:
    """The current run's object-store prefix; empty outside a workflow."""
    try:
        from application_sdk.execution._temporal.activity_utils import (  # noqa: PLC0415 — cold path
            build_output_path,
        )

        return build_output_path().rstrip("/")
    except Exception:  # noqa: BLE001
        return ""
