"""The coverage task: what ``App.run_lineage_coverage`` runs in its own activity.

Download the run's output and every recorder part, merge the parts, classify in
a child process, write the three files, log the run's count row, hand the rows
to the app's store hook, upload. It never raises: whatever goes wrong, the
result's ``coverage_status`` says so and the lineage the app already wrote is untouched.

Recorder parts: the coverage interceptor saves what each activity recorded as
``<run prefix>/lineage-coverage/parts/<activity id>.json``. A retried activity
overwrites its own part, even when the retry recorded nothing, so nothing is
recorded twice and nothing from an earlier attempt is kept. Parts are merged in the
order their activities started, so "the first reason recorded stands" holds
across activities.
"""

from __future__ import annotations

import asyncio
import errno
import glob
import importlib
import os
import shutil
import tempfile
from concurrent.futures.process import BrokenProcessPool
from dataclasses import replace
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, cast

import orjson

from application_sdk import constants, storage
from application_sdk._runtime.offload import run_fault_isolated, run_in_thread
from application_sdk.contracts.lineage_coverage import (
    LineageCoverageInput,
    LineageCoverageOutput,
)
from application_sdk.execution._temporal import activity_utils
from application_sdk.execution.settings import load_interceptor_settings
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
from application_sdk.storage.errors import ObjectStoreNotProvidedError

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
CLASSIFY_TIMEOUT_SECONDS = 1000.0
#: The app's store hook (its MDLH write) gets this long; then it reads FAILED.
STORE_TIMEOUT_SECONDS = 600.0
#: Left for downloading the output and uploading the files. The three add up to
#: ``App.lineage_coverage_step``'s timeout, so an inner bound always fires first
#: and the run gets a summary, not a bare activity timeout.
TRANSFER_MARGIN_SECONDS = 200.0
#: Free space the download must leave on the worker's disk, for the app's
#: other activities on the same pod.
DISK_RESERVE_BYTES = 512 * 1024 * 1024
#: A full disk, or a full quota on it (``EDQUOT`` where the platform has one).
_DISK_FULL_ERRNOS = frozenset({errno.ENOSPC, getattr(errno, "EDQUOT", errno.ENOSPC)})

#: Tests switch this off to classify in-process.
_ISOLATE = True


def coverage_enabled() -> bool:
    """Whether lineage coverage is on for this worker
    (``APPLICATION_SDK_ENABLE_LINEAGE_COVERAGE``). Never raises."""
    try:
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
    missing_parts: int = 0,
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
        refine: Any = app_cls.refine_lineage_coverage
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
            missing_parts=missing_parts,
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


async def _fetch(prefix: str, local_dir: str, store: ObjectStore | None) -> int | None:
    """Download everything under ``prefix`` into ``local_dir``. Never raises;
    returns how many objects landed, ``0`` with no object store at all (local
    development), or ``None`` if the download failed (what landed before the
    error is then not a whole copy)."""

    try:
        files = await storage.download_prefix(
            storage.normalize_key(prefix),
            local_dir=local_dir,
            store=store,
            strip_prefix=True,
        )
        return len(files)
    except ObjectStoreNotProvidedError:
        return 0
    except Exception:
        logger.warning(
            "Lineage coverage could not download %s; lineage is unaffected",
            prefix,
            exc_info=True,
        )
        return None


async def _fits_on_disk(prefix: str, store: ObjectStore | None) -> bool:
    """Whether everything under ``prefix`` fits under ``TEMPORARY_PATH`` with
    :data:`DISK_RESERVE_BYTES` to spare. ``True`` when either size can't be
    read: the download then goes ahead, as it would without this check.
    Never raises."""
    try:
        objects = await storage.list_keys_with_meta(
            storage.normalize_key(prefix), store=store
        )
        # v3.58.1: the listing is ``(key, size_bytes, e_tag)`` tuples, not ObjectMeta.
        needed = sum(int(size) for _key, size, _etag in objects)
        usage = await run_in_thread(shutil.disk_usage, constants.TEMPORARY_PATH)
    except Exception:  # noqa: BLE001 - unknown size: the download decides
        return True
    if needed + DISK_RESERVE_BYTES <= usage.free:
        return True
    logger.warning(
        "Lineage coverage skipped: the output is %d bytes and %d are free; "
        "lineage is unaffected",
        needed,
        usage.free,
    )
    return False


async def _store_rows(
    app: App, coverage_dir: str | None, summary: dict[str, Any]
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
    app: App,
    output_dir: str,
    coverage_dir: str,
    run: dict[str, Any],
    missing_parts: int,
) -> dict[str, Any]:
    """Classify in a child process with a timeout; a FAILED summary naming
    what went wrong if it didn't finish (``ClassifyTimeout``,
    ``ClassifyChildDied``, or the error's type). Never raises."""

    app_cls = type(app)
    args = (
        app_cls.__module__,
        app_cls.__qualname__,
        app._app_name,
        output_dir,
        coverage_dir,
        run,
        missing_parts,
    )
    summary: Any = None
    failure: Exception = ChildProcessError()
    cause = "ChildProcessError"
    try:
        if _ISOLATE:
            # A single-use child, not the shared width-1 pool: on a 1-CPU pod
            # that pool is also the default one, and upload validation would
            # queue behind a classify of up to its whole timeout. A timeout
            # here then kills only this child, and its memory goes back when
            # it ends.
            summary = await run_fault_isolated(
                classify_run,
                *args,
                timeout=CLASSIFY_TIMEOUT_SECONDS,
                fresh_child=True,
            )
        else:
            summary = await run_in_thread(classify_run, *args)
    except TimeoutError as exc:
        failure, cause = exc, "ClassifyTimeout"
    except BrokenProcessPool as exc:
        failure, cause = exc, "ClassifyChildDied"
    except Exception as exc:  # noqa: BLE001 - reported as FAILED, never raised
        failure, cause = exc, type(exc).__name__
    if not isinstance(summary, dict):
        # _failed_summary logs the cause.
        summary = _failed_summary(
            app_cls.lineage_coverage, coverage_dir, run, failure, error=cause
        )
    return summary


async def _fetch_output(
    prefix: str, output_dir: str, store: ObjectStore | None
) -> tuple[str | None, str]:
    """The folder holding the run's whole output, or ``(None, why)``: the
    error the run reports. Never raises."""
    output_prefix = prefix.rstrip("/")
    if not await _fits_on_disk(output_prefix, store):
        return None, "InsufficientDisk"
    # Always the whole prefix, into a fresh folder: a worker that holds part
    # of the output from an earlier step must not read half a run.
    fetched = await _fetch(output_prefix, output_dir, store)
    if fetched is None:
        # Never fall back to a local copy here: it may be part of the run.
        return None, "OutputDownloadFailed"
    if fetched:
        return output_dir, ""
    # No object store behind the run (local development): the prefix is then
    # the local folder itself.
    local = _local_dir(prefix)
    return (local, "") if local is not None else (None, "OutputNotFound")


async def _merged_parts(
    parts_dir: str, store: ObjectStore | None
) -> tuple[CoverageRecorder, int | None]:
    """Every recorder part the run's activities saved, merged, and how many
    there were: ``None`` when that is unknown (no run prefix, or the download
    failed). Never raises."""
    run_prefix = _run_prefix()
    fetched: int | None = None
    if run_prefix:
        fetched = await _fetch(f"{run_prefix}/{PARTS_DIR}", parts_dir, store)
    merged = await run_in_thread(merge_parts, parts_dir)
    if run_prefix and fetched is None:
        # Some activities' reasons are missing: the run reads DEGRADED.
        merged.error = merged.error or "PartsDownloadFailed"
    return merged, fetched


async def _summarise(
    app: App,
    read_dir: str | None,
    cause: str,
    coverage_dir: str,
    parts_dir: str,
    store: ObjectStore | None,
    run: dict[str, Any],
    expected_parts: int | None,
) -> dict[str, Any]:
    """The run's summary. With no output to read (``read_dir`` is ``None``),
    the FAILED summary naming ``cause``, so the store still gets the run's
    row and the log says why. Never raises."""
    if read_dir is None:
        return _failed_summary(
            type(app).lineage_coverage,
            coverage_dir,
            run,
            FileNotFoundError(),
            error=cause,
        )
    merged, found = await _merged_parts(parts_dir, store)
    await run_in_thread(merged.save, os.path.join(coverage_dir, RECORDED_FILE))
    missing_parts = 0
    if expected_parts is not None and found is not None:
        missing_parts = max(0, expected_parts - found)
    return await _classify(app, read_dir, coverage_dir, run, missing_parts)


def _make_work_folder() -> str:
    """A fresh folder under ``TEMPORARY_PATH`` with the task's three
    subfolders. Raises ``OSError`` (a full or read-only disk), leaving no
    half-made folder behind."""
    os.makedirs(constants.TEMPORARY_PATH, exist_ok=True)
    work = tempfile.mkdtemp(prefix="lineage-coverage-", dir=constants.TEMPORARY_PATH)
    try:
        for name in ("output", COVERAGE_DIR, "parts"):
            os.makedirs(os.path.join(work, name), exist_ok=True)
    except OSError:
        shutil.rmtree(work, ignore_errors=True)
        raise
    return work


async def _without_a_work_folder(
    app: App, exc: OSError, run: dict[str, Any], coverage_prefix: str
) -> LineageCoverageOutput:
    """The task could not create its folder, so nothing is read, written or
    uploaded. The store still gets the run's FAILED row naming the cause
    (``InsufficientDisk`` for a full disk or quota, otherwise
    ``WorkFolderUnavailable``), with
    ``coverage_dir=None``. Never raises."""
    cause = (
        "InsufficientDisk"
        if exc.errno in _DISK_FULL_ERRNOS
        else "WorkFolderUnavailable"
    )
    summary = _failed_summary(type(app).lineage_coverage, None, run, exc, error=cause)
    log_coverage_event(summary)
    store_status, store_error = await _store_rows(app, None, summary)
    return LineageCoverageOutput(
        coverage_status="FAILED",
        error=cause,
        coverage_prefix=coverage_prefix,
        store_status=store_status,
        store_error=store_error,
    )


async def _run(app: App, input: LineageCoverageInput) -> LineageCoverageOutput:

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

    try:
        work = await run_in_thread(_make_work_folder)
    except OSError as exc:
        return await _without_a_work_folder(app, exc, run, coverage_prefix)
    try:
        output_dir = os.path.join(work, "output")
        coverage_dir = os.path.join(work, COVERAGE_DIR)
        parts_dir = os.path.join(work, "parts")

        read_dir, missing = await _fetch_output(
            input.output_prefix, output_dir, context.upstream_storage or deployment
        )
        summary = await _summarise(
            app,
            read_dir,
            missing,
            coverage_dir,
            parts_dir,
            deployment,
            run,
            input.expected_parts,
        )
        log_coverage_event(summary)

        status = str(summary.get("coverageStatus") or "FAILED")
        # Also for a FAILED run: the app's store then holds the run's row with
        # that status, so a reader of the store sees the gap.
        store_status, store_error = await _store_rows(app, coverage_dir, summary)
        try:
            await storage.upload_prefix(
                coverage_dir,
                prefix=storage.normalize_key(coverage_prefix),
                store=deployment,
            )
        except Exception as exc:
            logger.warning(
                "Lineage coverage files were not uploaded (%s)",
                type(exc).__name__,
                exc_info=True,
            )
            return LineageCoverageOutput(
                coverage_status="FAILED",
                # A run that had already failed keeps its own cause; the row
                # in the store has it too.
                error=str(summary.get("coverageError") or type(exc).__name__),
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
        return activity_utils.build_output_path().rstrip("/")
    except Exception:  # noqa: BLE001
        return ""
