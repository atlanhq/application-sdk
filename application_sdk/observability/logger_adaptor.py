import asyncio
import atexit
import concurrent.futures
import logging
import os
import sys
import threading
import time
import traceback as tb_module
import types
from collections.abc import Callable
from typing import Any, ClassVar

from loguru import logger
from opentelemetry import trace as otel_trace
from opentelemetry.context import Context
from opentelemetry.logs import LogRecord, SeverityNumber
from opentelemetry.metrics import Counter
from opentelemetry.sdk.logs import LoggerProvider
from opentelemetry.sdk.logs.export import BatchLogRecordProcessor
from typing_extensions import deprecated

from application_sdk import _deprecation, _env
from application_sdk.constants import (
    APPLICATION_NAME,
    DEPLOYMENT_NAME,
    ENABLE_LOG_DIAGNOSE,
    ENABLE_OBSERVABILITY_STORE_SINK,
    ENABLE_OTLP_LOGS,
    ENABLE_OTLP_WORKFLOW_LOGS,
    ENABLE_WORKFLOW_REPLAY_LOGS,
    LOG_BATCH_SIZE,
    LOG_CLOUDFLARE_504_SUMMARY_INTERVAL_SECONDS,
    LOG_FILE_NAME,
    LOG_FLUSH_INTERVAL_SECONDS,
    LOG_LEVEL,
    LOG_SOURCE_APP_LABEL,
    OBSERVABILITY_SHUTDOWN_TIMEOUT_SECONDS,
    OTEL_BATCH_DELAY_MS,
    OTEL_BATCH_SIZE,
    OTEL_EXPORTER_OTLP_ENDPOINT,
    OTEL_EXPORTER_TIMEOUT_SECONDS,
    OTEL_QUEUE_SIZE,
    OTEL_WORKFLOW_LOGS_ENDPOINT,
    SERVICE_NAME,
)

# Module level, not lazy: the record patcher runs on whichever thread logs. A
# background thread logging while the main thread is still initialising the
# observability package would otherwise import this module mid-boot and deadlock
# on the module lock (_DeadlockError at startup when the log level is DEBUG).
from application_sdk.errors.base import redact_secrets
from application_sdk.observability.background_loop import (  # noqa: F401 — re-exported (named here before FND-4918)
    BackgroundTask,
    _new_event_loop,
    observability_loop,
    register_after_fork,
)
from application_sdk.observability.console_sink import (
    console_writer,
    flush_console_logs,
)
from application_sdk.observability.context import (
    correlation_context,
    get_execution_context,
    is_replaying,
    request_context,
)
from application_sdk.observability.correlation import get_correlation_context
from application_sdk.observability.logger_adaptor_errors import (
    UnsupportedLogRecordError,
)
from application_sdk.observability.observability import (
    _MAX_INFLIGHT_FLUSHES,
    AtlanObservability,
)
from application_sdk.observability.utils import (
    build_otel_resource,
    get_observability_dir,
    get_workflow_context,
    in_temporal_workflow,
    self_failure_logger,
)
from application_sdk.version import __version__ as _SDK_VERSION

__all__ = [
    "ARTIFACT_BOUNDARY_KEY",
    "ARTIFACT_CLASSIFICATION_KEY",
    "ARTIFACT_ENFORCEMENT_KEY",
    "ARTIFACT_FAILED_KEY",
    "ARTIFACT_FIELD_KEY",
    "ARTIFACT_FIELDS_DECLARED_KEY",
    "ARTIFACT_FORMAT_KEY",
    "ARTIFACT_MODE_KEY",
    "ARTIFACT_PASSED_KEY",
    "ARTIFACT_SCHEMA_SOURCE_KEY",
    "ARTIFACT_SIDE_KEY",
    "ARTIFACT_TOTAL_KEY",
    "ARTIFACT_UNDECODABLE_KEY",
    "ARTIFACT_UNIT_KEY",
    "ARTIFACT_VALIDATION_MATRIX_KEY",
    "ASSET_VALIDATION_MATRIX_KEY",
    "ASSET_VALIDATION_ON_UPLOAD_KEY",
    "ASSET_VALIDATION_SUMMARY_KEY",
    "AtlanLoggerAdapter",
    "CHECK_MATRIX_KEY",
    "default_logger",
    "DEPENDENCY_LOGGERS",
    "flush_otlp_logs",
    "GATE_ATTEMPTS_KEY",
    "GATE_CLASSIFICATION_KEY",
    "GATE_DECISION_KEY",
    "GATE_DECISION_REASON_KEY",
    "GATE_DURATION_KEY",
    "GATE_MODE_KEY",
    "GATE_TIER_KEY",
    "GATE_TIMEOUT_KEY",
    "get_logger",
    "InterceptHandler",
    "PREFLIGHT_SURFACE_KEY",
    "SEVERITY_MAPPING",
    "shutdown_otlp_logs",
    "WARMUP_DURATION_KEY",
    "WARMUP_OUTCOME_KEY",
    "WARMUP_TRANSITIONS_KEY",
]


# Preflight gate outcome-event keys, shared with the emitter
# (``application_sdk.execution._temporal.preflight_gate``) so a rename is a
# single edit that keeps the emit call-site and the allowlist below in sync.
CHECK_MATRIX_KEY = "check_matrix"
GATE_MODE_KEY = "gate_mode"
GATE_CLASSIFICATION_KEY = "gate_classification"
GATE_TIMEOUT_KEY = "gate_timeout_seconds"

# What the gate did with the run (``blocked`` / ``proceeded``) and which row of
# ``application_sdk.preflight.policy.gate_action``'s table decided it (FND-4104).
# A NOT_READY verdict reads the same whether the run stopped or went on; these
# say which. Only the worker gate's rows carry them, never ``/check``'s.
GATE_DECISION_KEY = "gate_decision"
GATE_DECISION_REASON_KEY = "gate_decision_reason"

# The gate's *own* measurement of how long it took, and which attempt produced
# the row. Per-check ``duration_ms`` inside ``check_matrix`` is written by the
# app and cannot be trusted for sizing: an activity abandoned at
# ``start_to_close`` keeps running and logs a duration far past the budget. These
# two are measured by the SDK, so ``gate_duration_ms / (gate_timeout_seconds *
# 1000)`` is a headroom figure no handler can distort.
GATE_DURATION_KEY = "gate_duration_ms"
GATE_ATTEMPTS_KEY = "gate_attempt"

# Which check tier a gate row reports (``fast`` / ``warmup``). Only an app that
# declares a warmup is dispatched per tier, and only its rows carry the key, so
# every other app's row is unchanged. Two rows of one run then share a
# ``gate_attempt``; dedupe on ``(workflow_run_id, gate_tier, gate_attempt)``.
GATE_TIER_KEY = "gate_tier"

# What the warmup phase did, on the rows of an app that declares one (FND-3041).
# ``warmup_outcome`` is a closed vocabulary (``WarmupOutcome``): ``warming`` on a
# ``fast`` row, emitted while the warmup is still in flight, so a run that ends
# there reads as warming and not as a missing verdict. ``warmup_duration_ms`` is
# the workflow's own clock from gate start to the state that ended the wait, and
# ``warmup_transitions`` is the JSON list of states the polls observed, each with
# its offset — both present only once the wait has ended. Allowlisted, so each is
# its own attribute rather than a key inside one JSON blob.
WARMUP_OUTCOME_KEY = "warmup_outcome"
WARMUP_DURATION_KEY = "warmup_duration_ms"
WARMUP_TRANSITIONS_KEY = "warmup_transitions"

# Which surface ran Handler.preflight_check on a "Preflight check outcome" row:
# "http" (the setup form endpoint) or "sdr" (the interactive test-connection
# activity). The gate's own rows use their distinct event body instead.
PREFLIGHT_SURFACE_KEY = "preflight_surface"

# How long an error/critical log on a thread without a running loop waits for
# the console writer to catch up. It's bounded so a stalled stdout delays each
# error by at most this much, instead of blocking it indefinitely.
_CONSOLE_FLUSH_TIMEOUT_SECONDS = 1.0

# Transformed-asset validation outcome-event key, shared with the emitter
# (``application_sdk.storage._app_tasks._warn_on_invalid_transformed_assets``) so a rename
# is a single edit that keeps the emit call-site and the allowlist below in sync.
# The compact per-failure matrix lands as one JSON string LogAttributes value in
# ClickHouse (JSONExtract-able); the scalar counts sit alongside it as their own
# attributes.
ASSET_VALIDATION_MATRIX_KEY = "asset_validation_matrix"
# The matrix is a bounded *sample*; the summary is the complete per-(kind, type,
# rule) count over the whole batch, also one JSON string, so a dashboard can rank
# which asset types fail which checks across the fleet without the sample cap.
ASSET_VALIDATION_SUMMARY_KEY = "asset_validation_summary"
# On the boot-time "Artifact validation posture" row: whether this deployment runs
# the transformed-asset check at all ("on"/"off"). With it, an app that emits no
# asset outcome rows can be told apart from one whose validation is switched off.
ASSET_VALIDATION_ON_UPLOAD_KEY = "asset_validation_on_upload"

# Generic artifact-validation outcome-event keys (ADR-0020), shared with the
# emitter (``application_sdk.validation.artifacts``) so a rename is a single edit
# that keeps the emit call-site and the allowlist below in sync. One row is
# emitted per artifact hand-off, whatever the format and whichever schema source
# declared it — including the negative outcomes, because a check that reports
# nothing is indistinguishable from a check that passed.
#
# ``artifact_unit`` names what ``artifact_total``/``passed``/``failed`` count, so
# the same four scalars carry both a streaming NDJSON record scan and a parquet
# footer column diff without a consumer having to infer the unit from the format.
# The bounded per-failure drill-down rides in ``artifact_validation_matrix`` as
# one JSON string (JSONExtract-able), exactly as the asset matrix does, and is
# always present — even as ``"[]"`` — so consumers never branch on its presence.
ARTIFACT_VALIDATION_MATRIX_KEY = "artifact_validation_matrix"
ARTIFACT_FORMAT_KEY = "artifact_format"
ARTIFACT_SCHEMA_SOURCE_KEY = "artifact_schema_source"
ARTIFACT_FIELD_KEY = "artifact_field"
ARTIFACT_UNIT_KEY = "artifact_unit"
ARTIFACT_TOTAL_KEY = "artifact_total"
ARTIFACT_PASSED_KEY = "artifact_passed"
ARTIFACT_FAILED_KEY = "artifact_failed"
ARTIFACT_UNDECODABLE_KEY = "artifact_undecodable"
ARTIFACT_FIELDS_DECLARED_KEY = "artifact_fields_declared"

# Which of the two enforcement points emitted the row: ``ingest`` (consumer side,
# re-validated on read, after materialise) or ``handoff`` (producer side, checked
# before persist while the bytes are still local so blame lands on the producer).
# Both come off one declaration at one site, and without this key the two are
# indistinguishable in ClickHouse — a producer-side flag and the consumer-side
# re-read of the same artifact would collapse into one number.
ARTIFACT_SIDE_KEY = "artifact_side"

# Whether the undeclared artifact sat on an entrypoint's public boundary
# (a finding) or on an app-internal ``@task`` contract (informational). Both emit;
# neither is silent. Deliberately unprefixed, matching the equally generic
# ``outcome``/``reason``/``checks`` keys this allowlist already carries.
ARTIFACT_BOUNDARY_KEY = "boundary"

# The posture axis (FND-692), mirroring the preflight gate's ``gate_mode`` /
# ``gate_classification`` pair. All three are on **every** outcome row, so a row
# is self-describing without a join back to the boot-time posture event.
#
# ``artifact_validation_mode`` is the app's resolved posture: "hard", "soft", or
# "off" when the ATLAN_VALIDATE_ARTIFACTS kill switch is down. It is also the sole
# payload of the posture event, which fires once per app at worker build so the
# denominator exists for apps that never reach a hand-off.
#
# ``artifact_classification`` is the second axis, and it is what keeps hard mode
# honest: "verdict" (a scan ran), "artifact_unverifiable" (nothing on our side
# broke, there was simply nothing to check against) — both subject to mode — and
# "validator_broken" (our own plumbing failed), which always fails open whatever
# the posture, exactly as gate plumbing failures do.
#
# ``artifact_enforcement`` is what the posture actually did: "blocked",
# "would_block", or "" when the outcome was never blockable. Written at one site
# from (classification, outcome, mode) so the two enforcement values cannot come
# to carry different attribute sets.
ARTIFACT_MODE_KEY = "artifact_validation_mode"
ARTIFACT_CLASSIFICATION_KEY = "artifact_classification"
ARTIFACT_ENFORCEMENT_KEY = "artifact_enforcement"

# Lineage coverage outcome event keys, shared with the emitter
# (``application_sdk.observability.lineage.outcome``). Per-verdict counts are
# scalars; gap and category counts ride in one JSON string (JSONExtract-able).
# Reason codes are high-cardinality and never appear here.
LINEAGE_COVERAGE_SUMMARY_KEY = "lineage_coverage_summary"
LINEAGE_COVERAGE_STATUS_KEY = "lineage_coverage_status"
LINEAGE_COVERAGE_KEYS = (
    LINEAGE_COVERAGE_STATUS_KEY,
    "lineage_assets_total",
    "lineage_valid",
    "lineage_invalid",
    "lineage_missing",
    "lineage_valid_none",
    "lineage_pending",
    "lineage_coverage_rate",
    LINEAGE_COVERAGE_SUMMARY_KEY,
)

# SDK-side allowlist that gates which kwargs reach OTLP.  When a logger is called
# with structured kwargs (e.g. ``_log().info("Downloaded", storage_path=key)``),
# loguru places the kwargs on ``record["extra"]`` rather than in the message
# string.  ``_build_extra_dict`` filters that dict through this set before it is
# copied into the emitted OTLP LogRecord's ``attributes`` map — keys not listed
# here are dropped and never reach the exporter.
_KNOWN_EXTRA_KEYS = frozenset(
    {
        # ── HTTP request/response ────────────────────────────────────────
        "client_host",
        "duration_ms",
        "method",
        "path",
        "request_id",
        "status_code",
        "url",
        # ── Temporal workflow / activity context ─────────────────────────
        # Auto-injected by `process()` + `get_workflow_context()` on every log
        # emitted inside a workflow/activity (see logger_adaptor.process and
        # observability/utils.get_workflow_context).
        "in_workflow",
        "in_activity",
        "workflow_id",
        "workflow_run_id",
        # Backwards-compat alias for ``workflow_run_id``.
        "run_id",
        "workflow_type",
        "namespace",
        "task_queue",
        "attempt",
        "activity_id",
        "activity_type",
        # Parent identity — only emitted on child workflows (workflow.info().parent)
        "parent_workflow_id",
        "parent_run_id",
        # Activity timeout fields — emitted by app authors logging activity
        # configuration; not auto-injected.
        "schedule_to_close_timeout",
        "start_to_close_timeout",
        "schedule_to_start_timeout",
        "heartbeat_timeout",
        # ── Outcome / error ──────────────────────────────────────────────
        "status",
        "error_type",
        "error_class",
        "error_message",
        "stack_trace",
        # ── Gate outcome event + generic activity fields ─────────────────
        "reason",
        "entrypoint",
        "checks",
        CHECK_MATRIX_KEY,
        GATE_MODE_KEY,
        GATE_CLASSIFICATION_KEY,
        GATE_DECISION_KEY,
        GATE_DECISION_REASON_KEY,
        GATE_TIMEOUT_KEY,
        GATE_DURATION_KEY,
        GATE_ATTEMPTS_KEY,
        GATE_TIER_KEY,
        WARMUP_OUTCOME_KEY,
        WARMUP_DURATION_KEY,
        WARMUP_TRANSITIONS_KEY,
        PREFLIGHT_SURFACE_KEY,
        # ── Transformed-asset validation outcome event ───────────────────
        ASSET_VALIDATION_MATRIX_KEY,
        ASSET_VALIDATION_SUMMARY_KEY,
        "assets_total",
        "assets_passed",
        "assets_invalid",
        "assets_orphaned",
        "assets_undeserializable",
        "assets_referential_check",
        "assets_upload_kind",
        "assets_parts_validated",
        "assets_parts_not_local",
        # ── Artifact validation posture row: transformed-asset switch ────
        ASSET_VALIDATION_ON_UPLOAD_KEY,
        # ── Generic artifact validation outcome event (ADR-0020) ─────────
        ARTIFACT_VALIDATION_MATRIX_KEY,
        ARTIFACT_FORMAT_KEY,
        ARTIFACT_SCHEMA_SOURCE_KEY,
        ARTIFACT_FIELD_KEY,
        ARTIFACT_UNIT_KEY,
        ARTIFACT_TOTAL_KEY,
        ARTIFACT_PASSED_KEY,
        ARTIFACT_FAILED_KEY,
        ARTIFACT_UNDECODABLE_KEY,
        ARTIFACT_FIELDS_DECLARED_KEY,
        ARTIFACT_SIDE_KEY,
        ARTIFACT_BOUNDARY_KEY,
        ARTIFACT_MODE_KEY,
        ARTIFACT_CLASSIFICATION_KEY,
        ARTIFACT_ENFORCEMENT_KEY,
        # ── Lineage coverage outcome event ───────────────────────────────
        *LINEAGE_COVERAGE_KEYS,
        # ── Misc SDK ─────────────────────────────────────────────────────
        "log_type",
        "app_name",
        "deployment_name",
        "source",
        "trace_id",
        "span_id",
        "correlation_id",
        # ── ObjectStore operations ───────────────────────────────────────
        "storage_op",
        "store_path",
        "outcome",
        "elapsed_ms",
        "size_bytes",
        "throughput_mibps",
        # ── FileReference transfers ──────────────────────────────────────
        "storage_path",
        "local_path",
        "file_size_bytes",
        "bytes_uploaded",
        "bytes_downloaded",
        "bytes_transferred_before_failure",
        "sha256",
        "tier",
        "file_count",
        "files_skipped",
        "files_downloaded",
        "files_listed",
        "manifest_path",
        "chunk_size_bytes",
        "chunks_total",
        "chunks_completed",
        "is_cache_hit",
        "reused_local_path",
        "dedup_key",
        "chunk_offset",
        "chunk_length",
        # ── Credential resolution / preflight gate diagnostics ───────────
        "input_type",
        "inline_keys",
        "missing_refs",
        # ── Workflow execution diagnostics ───────────────────────────────
        "eviction_attempts",
        "max_eviction_retries",
        "legacy_workflow_type",
        "canonical_workflow_type",
        "skipped_count",
        "fetch_failure_count",
    }
)

# The console format callable (``get_log_format``) writes these display strings
# into ``record["extra"]``, and loguru hands that same dict to every sink, so
# the store/OTLP sink registered after the console sinks sees them on every
# record. They are rendering scratch, not fields: ``_build_extra_dict`` skips
# them rather than counting three false drops per line on the metric below.
_TRACE_ID_DISPLAY_KEY = "_trace_id_str"
_CORRELATION_ID_DISPLAY_KEY = "_correlation_id_str"
_SOURCE_DISPLAY_KEY = "_source_str"
_CONSOLE_DISPLAY_KEYS = frozenset(
    {_TRACE_ID_DISPLAY_KEY, _CORRELATION_ID_DISPLAY_KEY, _SOURCE_DISPLAY_KEY}
)

# Every literal kwarg an SDK log call passes must be in ``_KNOWN_EXTRA_KEYS`` or
# carry a passthrough prefix; ``tests/unit/observability/test_log_extra_allowlist.py``
# scans the package for that. Keys that still get dropped (an app's dynamic
# ``**fields``, a third-party ``extra=``) are counted on this metric, labelled by
# key, and logged once per key at DEBUG so the drop is visible instead of silent.
_DROPPED_KEY_METRIC = "log.extra_key.dropped"
_METER_NAME = "application_sdk.observability"
# Bounds the metric's ``key`` label: a caller spreading data-derived keys must
# not grow one series per key. Keys past the cap share the overflow label.
_DROPPED_KEY_LABEL_CAP = 64
_DROPPED_KEY_OVERFLOW_LABEL = "_other"
# Bounds the once-only bookkeeping: a worker that sees an unbounded stream of
# distinct keys must not retain every one. Past the cap, new keys are still
# counted (under the overflow label) but no longer reported at DEBUG.
_DROPPED_KEY_TRACK_CAP = 1024
_dropped_keys_lock = threading.Lock()
_dropped_keys_seen: set[str] = set()
# Keys dropped for the first time and not yet reported. The DEBUG line cannot be
# emitted where the drop happens — that is inside the loguru sink, and logging
# there re-enters loguru's handler lock — so the adapter drains this after its
# own loguru call returns.
_dropped_keys_unreported: list[str] = []
# Keys that own a label value on the metric; at most ``_DROPPED_KEY_LABEL_CAP``.
_dropped_keys_labelled: set[str] = set()
_dropped_key_counter: Counter | None = None


def _dropped_key_metric() -> Counter:
    """The dropped-key counter, created on the first drop.

    Created lazily so nothing binds to a meter before ``run_main()`` configures
    the ``MeterProvider``.
    """
    global _dropped_key_counter
    if _dropped_key_counter is None:
        from opentelemetry import (  # noqa: PLC0415 — cold path: only reached once a key is dropped
            metrics as _otel_metrics,
        )

        _dropped_key_counter = _otel_metrics.get_meter(_METER_NAME).create_counter(
            _DROPPED_KEY_METRIC,
            unit="1",
            description=(
                "Structured log fields dropped because their key is neither in "
                "the export allowlist nor under a passthrough prefix, so they "
                "never reached OTLP or the object-store log sink. Labelled by "
                "the dropped key."
            ),
        )
    return _dropped_key_counter


def _record_dropped_key(key: str) -> None:
    """Count one dropped field and queue its key for a once-only DEBUG report."""
    with _dropped_keys_lock:
        if (
            key not in _dropped_keys_seen
            and len(_dropped_keys_seen) < _DROPPED_KEY_TRACK_CAP
        ):
            _dropped_keys_seen.add(key)
            _dropped_keys_unreported.append(key)
            if len(_dropped_keys_labelled) < _DROPPED_KEY_LABEL_CAP:
                _dropped_keys_labelled.add(key)
        label = key if key in _dropped_keys_labelled else _DROPPED_KEY_OVERFLOW_LABEL
    try:
        _dropped_key_metric().add(1, {"key": label})
    except Exception:  # noqa: S110, BLE001 — runs inside the log sink; a broken meter must never drop the record, and logging here would recurse
        pass


def _reset_dropped_keys_for_testing() -> None:
    """Forget every dropped key, labelled key and pending report. Test-only.

    A pending report is emitted by the next adapter call in the process, which
    in a test suite is another test's — possibly one counting calls on a
    mocked logger.
    """
    with _dropped_keys_lock:
        _dropped_keys_seen.clear()
        _dropped_keys_labelled.clear()
        _dropped_keys_unreported.clear()


def _take_unreported_dropped_keys() -> list[str]:
    """Return the keys dropped since the last call, each only ever returned once."""
    if not _dropped_keys_unreported:
        return []
    with _dropped_keys_lock:
        keys = list(_dropped_keys_unreported)
        _dropped_keys_unreported.clear()
    return keys


_PREFIXES_PASSTHROUGH = (
    "atlan.",  # SDK convention: atlan.correlation_id and similar dotted keys
    "exception.",  # OTel semconv: exception.type/message/stacktrace
    "failure.",  # SDK convention: failure.category/audience/code from AppError
    "otel.",  # OTel semconv: otel.status_code
    "temporal.",  # SDK convention: temporal.workflow.id, etc.
    "tenant.",
    "workflow_run.",  # AE convention: workflow_run.terminated / workflow_run.node
    # events emitted from AutomationEngineWorkflow's finally block,
    # carrying typed FailureDetails (category, code, audience,
    # retryable, evidence) projected from the cause chain.
)


# Known third-party dependency loggers. Declared here (before the stdlib
# bridge is installed) so ``_derive_log_source`` can never hit a NameError on
# a record emitted during module import; the level-pinning loop further down
# reuses this same list.
DEPENDENCY_LOGGERS = ["daft_io.stats", "tracing.span", "httpx"]


# The OTel SDK and its exporters log their own failures on stdlib loggers under
# this namespace. Those records must never be exported over OTLP (FND-4228).
_OTEL_SELF_LOGGER = "opentelemetry"


def _level_registered(name: str) -> bool:
    """Return True if loguru already has a level called *name*.

    Uses the public ``logger.level(name)`` probe (raises ``ValueError`` for an
    unknown level) rather than the private ``logger._core.levels`` table.
    """
    try:
        logger.level(name)
    except ValueError:
        return False
    return True


def _is_otel_self_log(logger_name: str) -> bool:
    """True for records the OTel SDK logs about itself.

    With the collector unreachable, every failed export logs on
    ``opentelemetry.exporter.*``. The root InterceptHandler forwards that line
    to the synchronous ``_log_sink``, which would emit it back into the batch
    queue ``force_flush`` is draining, so the queue never empties and shutdown
    hangs. OTel's guidance: SDK self-diagnostics must not feed the pipeline.
    """
    return logger_name == _OTEL_SELF_LOGGER or logger_name.startswith(
        _OTEL_SELF_LOGGER + "."
    )


def _derive_log_source(logger_name: str) -> str:
    """Classify a log line's origin from its logger name (CNCT-106).

    Every record gets a low-cardinality ``source`` attribute answering "who
    emitted this line" — previously only inferable by parsing the free-text
    ``logger_name`` module path (and ``app_name`` says *which connector*, not
    *which layer*). Stamped centrally (adapter + stdlib bridge) so app
    authors cannot get it wrong; an explicit caller-supplied ``source`` wins.

    Buckets:
        ``sdk``         anything inside application_sdk (framework +
                        interceptor lifecycle lines)
        ``dependency``  known third-party loggers (httpx, daft, temporalio…)
                        and the daprd sidecar lines re-emitted by the forwarder
        app label       everything else — the application's own name by
                        default (e.g. ``mysql``), so the reader sees WHICH
                        app spoke; ``ATLAN_LOG_SOURCE`` overrides
                        (the Automation Engine sets ``ae``)
    """
    if logger_name == "dapr.runtime" or logger_name.startswith("dapr."):
        return "dependency"
    if logger_name == "application_sdk" or logger_name.startswith("application_sdk."):
        return "sdk"
    if logger_name == "temporalio" or logger_name.startswith("temporalio."):
        return "dependency"
    for dep in DEPENDENCY_LOGGERS:
        if logger_name == dep or logger_name.startswith(dep + "."):
            return "dependency"
    return LOG_SOURCE_APP_LABEL


def _context_app_name() -> str:
    """Per-entrypoint ``app_name`` from the active ExecutionContext (CNCT-93).

    The log interceptor resolves each workflow's ``app_name`` from its own input
    args (and propagates it to activities via the ``x-app-name`` header) and
    stores it on the shared :class:`ExecutionContext` — the same context metrics
    read, so log and metric attribution stay in lock-step. Returns it so the
    stamp sites can prefer it over the process-wide ``ATLAN_APPLICATION_NAME``
    env default — which matters for multi-entrypoint bundles (e.g.
    ``powerbi-crawler`` vs the connector-level ``powerbi``). Returns ``""`` when
    unset (no workflow context, or an older app whose input carries no
    ``app_name``), so callers fall back to the env value and prior behaviour is
    preserved.
    """
    try:
        ctx = get_execution_context()
        return ctx.app_name if ctx and ctx.app_name else ""
    except Exception:  # noqa: BLE001 — runs inside log-record formatting, where logging the failure would recurse; the record just carries no app name
        return ""


def _build_extra_dict(
    record_extra: dict[str, Any], exception: Any = None
) -> dict[str, Any]:
    """Build a dict of structured log extra fields from a loguru record's extra dict."""
    extra: dict[str, Any] = {}
    for k, v in record_extra.items():
        if k == "logger_name" or k in _CONSOLE_DISPLAY_KEYS:
            continue
        if k in _KNOWN_EXTRA_KEYS:
            extra[k] = _normalize_log_extra_value(k, v)
        elif k.startswith(_PREFIXES_PASSTHROUGH):
            if v is not None:
                extra[k] = (
                    v if isinstance(v, (bool, int, float, str, bytes)) else str(v)
                )
        else:
            _record_dropped_key(k)
    for key, value in _extract_exception_attributes(exception).items():
        extra[key] = value
    return extra


def _make_log_record_dict(message: Any) -> dict[str, Any]:
    """Build a log record dict from a loguru message."""
    return {
        "timestamp": message.record["time"].timestamp(),
        "level": message.record["level"].name,
        "logger_name": message.record["extra"].get("logger_name", ""),
        "message": message.record["message"],
        "file": str(message.record["file"].path),
        "line": message.record["line"],
        "function": message.record["function"],
        "extra": _build_extra_dict(
            message.record["extra"], message.record.get("exception")
        ),
    }


def _format_exception_stacktrace(exception: Any) -> str:
    """Format a Loguru exception record into a secret-redacted traceback string.

    The chained ``__cause__`` / ``__context__`` messages and the source lines
    are part of the text, so all of it goes through ``redact_secrets``.
    """
    if exception is None:
        return ""
    exc_type = getattr(exception, "type", None)
    exc_value = getattr(exception, "value", None)
    exc_traceback = getattr(exception, "traceback", None)
    if exc_type is None:
        return ""
    return redact_secrets(
        "".join(tb_module.format_exception(exc_type, exc_value, exc_traceback))
    ).rstrip()


def _otlp_log_processor(endpoint: str) -> BatchLogRecordProcessor:
    """A batching processor exporting log records over OTLP/gRPC to *endpoint*.

    The exporter is imported here rather than at module level: it loads grpc
    and its generated protobuf stubs, which every importer of this module would
    otherwise pay for — including the handler on an API-only pod, which exports
    nothing over OTLP (FND-4257).
    """
    from opentelemetry.exporter.otlp.proto.grpc.log_exporter import (  # noqa: PLC0415 — cold path: only when OTLP log export is enabled
        OTLPLogExporter,
    )

    return BatchLogRecordProcessor(
        OTLPLogExporter(endpoint=endpoint, timeout=OTEL_EXPORTER_TIMEOUT_SECONDS),
        schedule_delay_millis=OTEL_BATCH_DELAY_MS,
        max_export_batch_size=OTEL_BATCH_SIZE,
        max_queue_size=OTEL_QUEUE_SIZE,
    )


def _temporal_failure_message(exc_value: object) -> str | None:
    """The ``message`` of a Temporal ``FailureError``, or ``None`` for any other value.

    Reads ``sys.modules`` instead of importing temporalio: an instance of
    ``FailureError`` can only exist once ``temporalio.exceptions`` has been
    imported, so a process that never loaded it (the handler on an API-only
    pod) holds none. Importing it here would load Temporal on the first logged
    exception, and at module level on every import of this module (FND-4257).
    """
    exceptions_module = sys.modules.get("temporalio.exceptions")
    # ``getattr``, not attribute access: Python registers a module in
    # ``sys.modules`` before running its body, so another thread's first import
    # can expose it here before ``FailureError`` is bound. No instance can
    # exist yet in that window either.
    failure_error = getattr(exceptions_module, "FailureError", None)
    if failure_error is None or not isinstance(exc_value, failure_error):
        return None
    message: str = exc_value.message
    return message


def _extract_exception_attributes(exception: Any) -> dict[str, str]:
    """Extract OTEL semantic exception attributes from a Loguru exception record."""
    if exception is None:
        return {}

    exc_type = getattr(exception, "type", None)
    exc_value = getattr(exception, "value", None)
    if exc_type is None:
        return {}

    module = getattr(exc_type, "__module__", None)
    qualname = getattr(exc_type, "__qualname__", getattr(exc_type, "__name__", None))
    type_name = f"{module}.{qualname}" if module and qualname else str(exc_type)

    attrs: dict[str, str] = {"exception.type": type_name}
    temporal_message = _temporal_failure_message(exc_value)
    if temporal_message:
        attrs["exception.message"] = redact_secrets(temporal_message)
    elif exc_value is not None:
        attrs["exception.message"] = redact_secrets(str(exc_value))

    stacktrace = _format_exception_stacktrace(exception)
    if stacktrace:
        attrs["exception.stacktrace"] = stacktrace

    return attrs


def _redact_exception_records(write: Callable[[str], None]) -> Callable[[Any], None]:
    """Wrap a console sink so a record carrying an exception is written redacted.

    loguru renders the traceback itself (``{exception}`` in the format), so the
    only place to redact it is the finished line. Records without an exception
    pass through untouched, which keeps the per-line cost at one dict lookup.
    """

    def _sink(message: Any) -> None:
        if message.record["exception"] is not None:
            message = redact_secrets(str(message))
        write(message)

    return _sink


def _normalize_log_extra_value(key: str, value: Any) -> Any:
    """Normalize known structured log fields to their canonical types."""
    if key == "attempt" and value is not None:
        return str(value)
    return value


def _flatten_stdlib_extra(kwargs: dict[str, Any]) -> dict[str, Any]:
    """Spread a stdlib-style ``extra={...}`` dict into the fields to bind.

    The SDK installs :class:`AtlanLoggerAdapter` as Temporal's ``workflow.logger``,
    so code written for a stdlib logger passes its fields as ``extra={...}``.
    Bound as-is, that is one field named ``extra``, which the export allowlist
    drops along with everything inside it. Explicit keyword fields win over a
    same-named ``extra`` entry. A non-dict ``extra`` is left for the allowlist.
    """
    extra = kwargs.get("extra")
    if not isinstance(extra, dict):
        return kwargs
    rest = {k: v for k, v in kwargs.items() if k != "extra"}
    return {**extra, **rest}


def _format_printf_args(msg: str, args: tuple[Any, ...]) -> tuple[str, tuple[Any, ...]]:
    """Pre-format printf-style args into the message string.

    Loguru uses {} formatting, not %s. This bridges the gap so both styles work
    without silent data loss.

    Returns (formatted_message, remaining_args). When %s substitution succeeds,
    args is emptied (loguru receives no positional args). When it fails (e.g.,
    {} placeholders), the original args are returned for loguru to handle.
    """
    if args:
        try:
            return msg % args, ()
        # conformance: ignore[E002] %-substitution mismatch; loguru handles {}-style — logging adapter, would recurse
        except (TypeError, ValueError):
            pass
    return msg, args


def _has_remote_otlp_endpoint() -> bool:
    """True when OTEL_EXPORTER_OTLP_ENDPOINT points to a real remote collector."""
    try:
        ep = OTEL_EXPORTER_OTLP_ENDPOINT.strip()
        if not ep:
            return False
        from urllib.parse import (  # noqa: PLC0415 — stdlib urllib.parse; lazy use only on URL config
            urlparse,
        )

        host = urlparse(ep).hostname or ""
        return host not in ("", "localhost", "127.0.0.1", "::1")
    # conformance: ignore[E004] probe/feature-detect for OTEL endpoint; swallows parse errors and treats as local
    except Exception:
        logging.debug("OTEL endpoint check failed, treating as local", exc_info=True)
        return False


#: Built-in attributes set on every ``logging.LogRecord``. Computed once at
#: import time from a dummy record so this stays correct across Python
#: versions (``taskName`` was added in 3.12, future versions may add more).
#: Anything on a record's ``__dict__`` outside this set came from a
#: caller-supplied ``extra={...}`` and needs to flow to loguru.
_LOGRECORD_RESERVED_ATTRS: frozenset[str] = frozenset(
    logging.LogRecord(
        name="", level=0, pathname="", lineno=0, msg="", args=(), exc_info=None
    ).__dict__
)


def _apply_atlan_context(kwargs: dict[str, Any], *, prefer_caller: bool) -> None:
    """Inject request / workflow / correlation context into log ``kwargs``.

    Called by both :meth:`AtlanLoggerAdapter.process` (the SDK-adapter path)
    and :meth:`InterceptHandler.emit` (the stdlib-bridge path) so that every
    log record — SDK-emitted or stdlib / third-party — carries the same Atlan
    context fields (``app_name``, ``request_id``, workflow / activity context,
    ``trace_id`` / ``correlation_id``, ``atlan-`` / ``temporal.`` / ``tenant.``
    prefixed headers).

    Args:
        kwargs: Mutable dict of log kwargs (these become loguru ``extra``).
        prefer_caller: If ``True``, only fill keys that aren't already present —
            caller-supplied ``extra={...}`` wins over auto-injection. Used by
            the stdlib-bridge path. If ``False``, overwrite existing keys —
            the legacy SDK-adapter behaviour.
    """
    assign = kwargs.setdefault if prefer_caller else kwargs.__setitem__

    ctx = request_context.get()
    if ctx and "request_id" in ctx:
        assign("request_id", ctx["request_id"])

    workflow_context = get_workflow_context()
    if (
        workflow_context.get("in_workflow") == "true"
        or workflow_context.get("in_activity") == "true"
    ):
        if prefer_caller:
            for k, v in workflow_context.items():
                kwargs.setdefault(k, v)
        else:
            kwargs.update(workflow_context)

    # Add correlation context (atlan-, temporal., tenant. prefixed keys,
    # trace_id, correlation_id) to kwargs.
    corr_ctx = correlation_context.get()
    if corr_ctx:
        if corr_ctx.get("trace_id"):
            assign("trace_id", str(corr_ctx["trace_id"]))
        if corr_ctx.get("correlation_id"):
            assign("correlation_id", str(corr_ctx["correlation_id"]))
        for key, value in corr_ctx.items():
            if key.startswith(("atlan-", "temporal.", "tenant.")) and value:
                if isinstance(value, (bool, int, float, str, bytes)):
                    assign(key, value)
                else:
                    assign(key, str(value))

    # Bridge: if legacy correlation_context dict didn't supply correlation_id,
    # read from v3 CorrelationContext ContextVar (set by the v3
    # CorrelationContextInterceptor).
    if "correlation_id" not in kwargs:
        v3_ctx = get_correlation_context()
        if v3_ctx and v3_ctx.correlation_id:
            kwargs["correlation_id"] = v3_ctx.correlation_id


def _caller_depth() -> int:
    """loguru ``opt(depth=...)`` that attributes a record to the code that logged it.

    Counts frames up from the function that calls this one (depth 0) to the
    first frame outside the logging machinery: stdlib ``logging``, this module,
    the ``AppContext.logger`` facade in ``application_sdk/app/context.py``, and
    frozen ``importlib`` bootstrap. That frame's file, function and line
    become loguru's ``file`` / ``function`` / ``line``, exported as OTel
    ``code.filepath`` / ``code.function`` / ``code.lineno`` and as the
    object-store row's ``file`` / ``function`` / ``line``.

    Walking instead of a fixed depth is what stdlib ``Logger.findCaller`` does:
    the number of internal frames depends on the entry point (``exception()``
    calls ``error()``; ``log()`` dispatches to a level method; the stdlib
    bridge enters through ``callHandlers`` and this module's ``handle``), so
    any constant attributes some path to an internal frame.
    """
    frame: types.FrameType | None = sys._getframe(1)
    depth = 0
    while frame is not None:
        filename = frame.f_code.co_filename
        if not (
            filename in _LOGGING_FACADE_FILES
            or filename == logging.__file__
            or filename.startswith("<frozen importlib._bootstrap")
        ):
            return depth
        frame = frame.f_back
        depth += 1
    # Every frame was internal (cannot happen from a real call site): point at
    # the function that asked rather than past the top of the stack.
    return 0


# The compiled filename of this module, compared against ``co_filename`` the
# way stdlib logging compares against its own ``_srcfile``.
_THIS_FILE = _caller_depth.__code__.co_filename

# Files whose frames are logging machinery, not the code that logged: this
# module, and ``app/context.py``, whose ``AppContext.logger`` (what a task's
# ``self.logger`` returns) and ``log_*`` helpers forward to this adapter. Built
# from this file's path rather than by importing ``app.context``, which imports
# the app layer into observability.
_LOGGING_FACADE_FILES: frozenset[str] = frozenset(
    {
        _THIS_FILE,
        os.path.join(os.path.dirname(os.path.dirname(_THIS_FILE)), "app", "context.py"),
    }
)


class InterceptHandler(logging.Handler):
    """Bridge Python's stdlib logging into loguru, preserving ``extra={...}``.

    Without forwarding the extras, callers like ``storage/ops.py`` that use
    stdlib ``logging.getLogger`` and emit ``logger.log(..., extra={"outcome":
    "success", ...})`` would have their structured fields silently dropped
    on the way to the OTLP exporter — ``outcome``, ``elapsed_ms``, etc.
    would never reach the exporter.
    """

    def handle(self, record: logging.LogRecord) -> bool:
        # ARUN-1218: forward into loguru WITHOUT holding the stdlib handler lock.
        # loguru serializes its own writes, so this handler's lock buys nothing
        # here; holding it is exactly what lets a third-party ``__del__`` /
        # finalizer log -- emitted while the event loop already holds loguru's
        # handler lock (e.g. during a GC pass inside an async-sink emit) -- invert
        # the two locks (ABBA) and deadlock the worker. Not taking it removes that
        # lock-ordering hazard for every logger routed through this handler.
        # Filtering is preserved; ``emit`` forwards to loguru, which is itself
        # thread-safe and non-reentrant (its own guard raises rather than blocks).
        rv = self.filter(record)
        if rv:
            self.emit(record)
        return bool(rv)

    def emit(self, record: logging.LogRecord) -> None:
        # Suppress stdlib/third-party logs emitted from within a replaying
        # workflow so they don't duplicate alongside SDK-adapter logs.
        # Honour the same ENABLE_WORKFLOW_REPLAY_LOGS env toggle.
        if not ENABLE_WORKFLOW_REPLAY_LOGS and is_replaying():
            return

        # Get corresponding Loguru level if it exists
        try:
            level = logger.level(record.levelname).name
        except ValueError:  # conformance: ignore[E009] unknown log level; numeric levelno fallback is benign
            level = record.levelno

        # Attribute the record to the code that called the stdlib logger, not
        # to ``callHandlers`` or this handler's ``handle``.
        depth = _caller_depth()

        # Forward caller-supplied ``extra={...}``. Python's stdlib spreads
        # ``extra`` directly into ``record.__dict__``; the delta vs. a blank
        # LogRecord is exactly what the caller passed.
        logger_extras: dict[str, Any] = {
            k: v
            for k, v in record.__dict__.items()
            if k not in _LOGRECORD_RESERVED_ATTRS
        }
        # SDK convention: ``logger_name`` always tracks ``record.name``.
        # Set last so callers can't shadow it via ``extra``.
        logger_extras["logger_name"] = record.name
        # Mirror :meth:`AtlanLoggerAdapter.process` enrichment so stdlib /
        # third-party log records (httpx, boto3, ``logging.getLogger(__name__)``)
        # carry the same Atlan context as SDK-adapter records. ``prefer_caller``
        # / ``setdefault`` preserves any field the caller explicitly set via
        # ``extra={"app_name": "X", ...}``.
        logger_extras.setdefault("app_name", _context_app_name() or APPLICATION_NAME)
        logger_extras.setdefault("deployment_name", DEPLOYMENT_NAME)
        # Provenance (CNCT-106): classify the record's origin from the stdlib
        # logger name. setdefault so an explicit extra={"source": ...} wins.
        logger_extras.setdefault("source", _derive_log_source(record.name))
        _apply_atlan_context(logger_extras, prefer_caller=True)

        logger.opt(depth=depth, exception=record.exc_info).bind(**logger_extras).log(
            level, record.getMessage()
        )


class _CloudflareTimeoutFilter(logging.Filter):
    """Suppress Cloudflare 504 long-poll noise from the Temporal gRPC bridge.

    Cloudflare closes idle long-poll connections with an HTTP 504 whose HTML body
    the Rust Temporal SDK misreads as an invalid gRPC compression flag (ASCII
    '<' = 60).  The SDK logs this at WARN (retries 1–15) then ERROR (16+) and
    immediately retries — the worker is unaffected.  See TFKB ERROR-NET-001.

    Only fires once the Rust core forwards logs into Python logging via
    ``LogForwardingConfig`` (see ``execution/_temporal/backend.py``); without
    that forwarding these records go straight to stderr and never reach here.

    An INFO summary is emitted on the first occurrence and at most once per
    minute thereafter, so the pattern stays visible without flooding logs.
    """

    _WARN_INTERVAL: ClassVar[float] = LOG_CLOUDFLARE_504_SUMMARY_INTERVAL_SECONDS
    _last_emitted: ClassVar[dict[str, float]] = {}
    _counts: ClassVar[dict[str, int]] = {}
    _lock: ClassVar[threading.Lock] = threading.Lock()

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            # Rust core emits this pattern at WARN for retries 1–15 and at ERROR
            # for 16+ — same call site. Both must be caught, else the WARN half
            # slips through unthrottled.
            if record.levelno not in (
                logging.WARNING,
                logging.ERROR,
            ) or not record.name.startswith("temporalio"):
                return True
            msg = record.getMessage()
            if (
                "invalid compression flag: 60"
                in msg  # ASCII '<' = first byte of HTML 504
                and "504 Gateway Timeout" in msg
                and "poll_workflow_task_queue" in msg
            ):
                with self._lock:
                    self._counts[record.name] = self._counts.get(record.name, 0) + 1
                    count = self._counts[record.name]
                    now = time.monotonic()
                    # Seed with now - interval so the very first occurrence always fires
                    last = self._last_emitted.get(
                        record.name, now - self._WARN_INTERVAL
                    )
                    should_emit = (now - last) >= self._WARN_INTERVAL
                    if should_emit:
                        self._last_emitted[record.name] = now
                if should_emit:
                    get_logger(__name__).info(
                        f"Cloudflare 504 timeout on poll_workflow_task_queue"
                        f" (occurrence {count} — expected, worker retrying normally,"
                        " TFKB ERROR-NET-001)"
                    )
                return False
            return True
        except Exception:  # noqa: BLE001 — filter infra; any failure safely defaults to emitting the record
            return True  # conformance: ignore[E007] logging adapter; log call would recurse; returning default is correct fallback


_intercept_handler = InterceptHandler()
_intercept_handler.addFilter(_CloudflareTimeoutFilter())
logging.basicConfig(
    level=logging.getLevelNamesMapping()[LOG_LEVEL], handlers=[_intercept_handler]
)

# (DEPENDENCY_LOGGERS is declared above ``_derive_log_source`` — see there.)

# Configure external dependency loggers to reduce noise
# Set httpx to WARNING to reduce verbose HTTP request logs (200 OK messages)
# NOTE: the ``temporalio`` logger is pinned to WARNING separately below — it is
# kept out of this list on purpose because its rationale differs (a prerequisite
# for the 504 filter, not noise reduction).
for logger_name in DEPENDENCY_LOGGERS:
    logging.getLogger(logger_name).setLevel(logging.WARNING)

# Pin the forwarded-core logger to WARNING so ``_CloudflareTimeoutFilter`` sees the
# WARN half of the 504 pattern (retries 1–15) regardless of ``LOG_LEVEL``. Without
# this, an operator setting ``LOG_LEVEL=ERROR`` would drop those WARN records at the
# root level gate before the filter runs, so the filter's WARN branch would again
# become dead code — the exact failure this fix removes. The suppression is the
# filter's job, not a side effect of the root level.
#
# Side effect: because propagated records skip ancestor-logger level checks, every
# non-504 ``temporalio`` WARN now reaches the handler regardless of ``LOG_LEVEL``
# (e.g. ``LOG_LEVEL=ERROR`` still surfaces ``temporalio`` WARN). Intentional — the
# filter, not the level gate, owns 504 suppression; only the 504 pattern is throttled.
logging.getLogger("temporalio").setLevel(logging.WARNING)


# Add these constants
SEVERITY_MAPPING = {
    "DEBUG": logging.getLevelNamesMapping()["DEBUG"],
    "INFO": logging.getLevelNamesMapping()["INFO"],
    "WARNING": logging.getLevelNamesMapping()["WARNING"],
    "ERROR": logging.getLevelNamesMapping()["ERROR"],
    "CRITICAL": logging.getLevelNamesMapping()["CRITICAL"],
    "ACTIVITY": logging.getLevelNamesMapping()[
        "INFO"
    ],  # Using INFO severity for activity level
    "METRIC": logging.getLevelNamesMapping()[
        "DEBUG"
    ],  # Using DEBUG severity for metric level
    "TRACING": logging.getLevelNamesMapping()[
        "DEBUG"
    ],  # Using DEBUG severity for tracing level
}

#: OTel severity for each loguru level name. ``SEVERITY_MAPPING`` holds stdlib
#: level numbers (INFO is 20), which are loguru's level numbers, not OTel's:
#: on OTel's 1-24 scale 20 is ERROR4, and WARNING/ERROR/CRITICAL fall outside
#: it. opentelemetry-sdk below 1.46 dropped a plain int on the wire (every
#: record went out as UNSPECIFIED); 1.46 sends it as is, so the OTLP record is
#: built from this table instead. An unknown level stays UNSPECIFIED.
_OTEL_SEVERITY: dict[str, SeverityNumber] = {
    "DEBUG": SeverityNumber.DEBUG,
    "INFO": SeverityNumber.INFO,
    "WARNING": SeverityNumber.WARN,
    "ERROR": SeverityNumber.ERROR,
    "CRITICAL": SeverityNumber.FATAL,
    "ACTIVITY": SeverityNumber.INFO,
    "METRIC": SeverityNumber.DEBUG,
    "TRACING": SeverityNumber.DEBUG,
}


def _stdlib_level_method(level: int) -> str:
    """Name of the level method that serves stdlib integer *level*.

    ``log(level, ...)`` on both the adapter and its lazy proxy routes through
    this, so the two cannot bucket a level differently. ``CRITICAL`` maps to
    ``error`` as it always has.
    """
    if level >= logging.ERROR:
        return "error"
    if level >= logging.WARNING:
        return "warning"
    if level >= logging.INFO:
        return "info"
    return "debug"


class _LazyLoggerProxy:
    """Returned by AtlanLoggerAdapter.opt(); context is pre-bound, loguru handles lazy eval."""

    __slots__ = ("_logger", "_opt_kwargs", "_extra_depth")

    def __init__(self, bound_logger: Any, opt_kwargs: dict[str, Any]) -> None:
        self._logger = bound_logger
        self._extra_depth: int = opt_kwargs.pop("depth", 0)
        self._opt_kwargs = opt_kwargs

    def _emit(self, level_name: str, msg: str, kwargs: dict[str, Any]) -> None:
        try:
            # Resolved per call: ``log()`` reaches here through one more of this
            # module's frames than ``info()`` does.
            self._logger.opt(
                depth=_caller_depth() + self._extra_depth, **self._opt_kwargs
            ).log(level_name, msg, **kwargs)
        except Exception:
            self_failure_logger.warning(
                "Error in lazy %s logging", level_name.lower(), exc_info=True
            )

    def debug(self, msg: str, **kwargs: Any) -> None:
        self._emit("DEBUG", msg, kwargs)

    def info(self, msg: str, **kwargs: Any) -> None:
        self._emit("INFO", msg, kwargs)

    def warning(self, msg: str, **kwargs: Any) -> None:
        self._emit("WARNING", msg, kwargs)

    def error(self, msg: str, **kwargs: Any) -> None:
        self._emit("ERROR", msg, kwargs)

    def critical(self, msg: str, **kwargs: Any) -> None:
        self._emit("CRITICAL", msg, kwargs)

    def log(self, level: int, msg: str, *args: Any, **kwargs: Any) -> None:
        """Dispatch to the named level method matching stdlib integer *level*."""
        getattr(self, _stdlib_level_method(level))(msg, *args, **kwargs)


class AtlanLoggerAdapter(AtlanObservability[Any]):
    """A custom logger adapter for Atlan that extends AtlanObservability.

    This adapter provides enhanced logging capabilities including:
    - Structured logging with context
    - OpenTelemetry integration
    - Object-store file logging (gzip-compressed NDJSON)
    - Custom log levels for activities, metrics, and tracing
    - Temporal workflow and activity context integration
    """

    _initialized: ClassVar[bool] = False
    # The adapter whose bound ``_log_sink`` loguru calls. The sink is
    # registered once, so this adapter's buffer is the only one records land
    # in; every other adapter's buffer stays empty.
    _sink_owner: ClassVar["AtlanLoggerAdapter | None"] = None

    # The flush ``_sync_flush`` requested from a worker thread, while one is
    # pending or running (see :meth:`_request_flush`); it completes when that
    # flush ends. Set per instance and guarded by ``_buffer_lock``. A forked
    # child drops it (``_drop_flush_request_after_fork``).
    _flush_request: "concurrent.futures.Future[None] | None" = None
    _flush_rerun: bool = False

    @classmethod
    def _reset_for_testing(cls) -> None:
        """Reset initialization state for test isolation.

        Public test hook: any new ClassVar or module-level cache associated
        with logger initialization MUST be reset here so test isolation
        stays correct. Currently stops the periodic flush (discarding its
        sink's unflushed records), resets ``_initialized`` and
        ``_sink_owner``, and clears the module-level ``_logger_instances``
        cache.

        This method should only be used in tests to allow fresh sink setup
        for each test case.
        """
        cls._stop_class_flushes_for_testing()
        cls._initialized = False
        cls._sink_owner = None
        _logger_instances.clear()
        _otlp_shutdown_done.clear()

    def __init__(self, logger_name: str) -> None:
        """Initialize the AtlanLoggerAdapter with enhanced configuration.

        Args:
            logger_name (str): Name of the logger instance.

        This initialization:
        - Sets up Loguru with custom formatting
        - Configures custom log levels (ACTIVITY, METRIC, TRACING)
        - Sets up OTLP logging if enabled
        - Initializes the object-store log sink when ENABLE_OBSERVABILITY_STORE_SINK is true
        - Starts periodic flush task for log buffering
        """
        super().__init__(
            batch_size=LOG_BATCH_SIZE,
            flush_interval=LOG_FLUSH_INTERVAL_SECONDS,
            data_dir=get_observability_dir(),
            file_name=LOG_FILE_NAME,
        )
        self.logger_name = logger_name
        # Provenance bucket is a pure function of the (immutable) logger name,
        # so derive it once here rather than on every process() call. The
        # InterceptHandler path must stay per-record — there, ``record.name``
        # varies per log line.
        self._source_label = _derive_log_source(logger_name)
        # Bind the logger name when creating the logger instance
        self.logger = logger
        # Declared here so _log_sink can use ``is not None`` instead of hasattr —
        # more explicit and survives a partial-init in the OTLP try/except below.
        self.logger_provider: LoggerProvider | None = None
        # Suppress workflow-body logs during Temporal replay by default,
        # matching the behaviour of Temporal's native ``workflow.logger``
        # (``log_during_replay=False``).  Set to True on this instance — or
        # export ENABLE_WORKFLOW_REPLAY_LOGS=true — to re-enable replay logs
        # for debugging (e.g. when using ``temporalio.worker.Replayer``
        # locally to inspect workflow history).
        self.log_during_replay: bool = ENABLE_WORKFLOW_REPLAY_LOGS

        if AtlanLoggerAdapter._initialized:
            return

        logger.remove()

        # Register custom log level for activity
        if not _level_registered("ACTIVITY"):
            logger.level(
                "ACTIVITY", no=SEVERITY_MAPPING["ACTIVITY"], color="<cyan>", icon="🔵"
            )

        # Register custom log level for metrics
        if not _level_registered("METRIC"):
            logger.level(
                "METRIC", no=SEVERITY_MAPPING["METRIC"], color="<yellow>", icon="📊"
            )

        # Register custom log level for tracing
        if not _level_registered("TRACING"):
            logger.level(
                "TRACING", no=SEVERITY_MAPPING["TRACING"], color="<magenta>", icon="🔍"
            )

        # Colorize the logs only if the log level is DEBUG
        colorize = LOG_LEVEL == "DEBUG"

        def get_log_format(record: Any) -> str:
            """Generate log format string with trace_id and correlation_id for correlation.

            Args:
                record: Loguru record dictionary containing log information.

            Returns:
                Format string for the log message.
            """
            # Build trace_id display string (only trace_id is printed, atlan-* go to OTEL)
            trace_id = record["extra"].get("trace_id", "")
            record["extra"][_TRACE_ID_DISPLAY_KEY] = (
                f" trace_id={trace_id}" if trace_id else ""
            )
            record["extra"].setdefault("logger_name", "")

            # Build correlation_id display string from extra (set by the v3
            # CorrelationContextInterceptor bridge or bound directly).
            correlation_id = record["extra"].get("correlation_id", "")
            record["extra"][_CORRELATION_ID_DISPLAY_KEY] = (
                f" correlation_id={correlation_id}" if correlation_id else ""
            )

            # Provenance prefix (CNCT-106): render the origin bucket so a
            # console reader can tell SDK / app / dapr / dependency lines
            # apart without parsing module paths.
            source = record["extra"].get("source", "")
            record["extra"][_SOURCE_DISPLAY_KEY] = f" [{source}]" if source else ""

            if colorize:
                return (
                    "<green>{time:YYYY-MM-DD HH:mm:ss}</green> "
                    "<blue>[{level}]</blue>"
                    "<magenta>{extra[_trace_id_str]}</magenta>"
                    "<yellow>{extra[_correlation_id_str]}</yellow>"
                    "<blue>{extra[_source_str]}</blue> "
                    "<cyan>{extra[logger_name]}</cyan>"
                    " - <level>{message}</level>\n{exception}"
                )
            return (
                "{time:YYYY-MM-DD HH:mm:ss} [{level}]"
                "{extra[_trace_id_str]}{extra[_correlation_id_str]}"
                "{extra[_source_str]} {extra[logger_name]}"
                " - {message}\n{exception}"
            )

        # Split sinks by severity so cloud log collectors (GCP Cloud Logging,
        # AWS CloudWatch Logs Insights, etc.) that infer severity from the file
        # descriptor classify benign records as INFO instead of ERROR. Records
        # at WARNING and below go to stdout; ERROR/CRITICAL/exception records
        # stay on stderr. Matches uvicorn/gunicorn conventions.
        # `diagnose` is passed explicitly because loguru defaults it to True: it
        # annotates each traceback frame with the *values* of the names on its source
        # line, so a credential dict passed to a failing call renders its contents
        # onto the console. ENABLE_LOG_DIAGNOSE defaults to False, and gates only the
        # annotation — `backtrace` is untouched, so every frame, including those
        # beyond the catch point, is kept either way.
        #
        # Volume was the symptom that surfaced this: value annotation accounted for
        # 48% of the bytes in a CI unit-test job's 16 MB log, nearly all of it from
        # tests that exercise an error path, log the expected exception, and pass.
        #
        # The OTLP and object-store sink takes no such flag: it reads structured
        # fields off the record and builds its own traceback via
        # `_format_exception_stacktrace`, which never carried local values. So this
        # changes console output only; nothing queryable downstream moves.
        #
        # Every line that carries an exception is passed through
        # ``redact_secrets`` before it is queued (``_redact_exception_records``).
        # That covers the message, the chained causes and the source lines, and
        # with ``diagnose`` on it also covers the annotated values — but only for
        # the shapes ``redact_secrets`` knows (URL userinfo/query/fragment, known
        # ``key=value`` names). A repr like ``{'password': 'x'}`` is not one of
        # them, so ``diagnose`` stays a leak channel and stays off by default.
        #
        # Both sinks are callables from ``console_writer`` (FND-4075). loguru
        # still renders the format and the traceback on the logging thread, so
        # context fields and ``diagnose`` behave as they did with a stream
        # sink. The sink only queues the finished line. A background thread
        # writes it, so a stalled stdout/stderr pipe can't block the event loop.
        _ERROR_LEVEL_NO = SEVERITY_MAPPING["ERROR"]
        self.logger.add(
            _redact_exception_records(console_writer.sink(sys.stdout)),
            format=get_log_format,
            level=SEVERITY_MAPPING[LOG_LEVEL],
            colorize=colorize,
            diagnose=ENABLE_LOG_DIAGNOSE,
            filter=lambda record: record["level"].no < _ERROR_LEVEL_NO,
        )
        self.logger.add(
            _redact_exception_records(console_writer.sink(sys.stderr)),
            format=get_log_format,
            level=max(SEVERITY_MAPPING[LOG_LEVEL], _ERROR_LEVEL_NO),
            colorize=colorize,
            diagnose=ENABLE_LOG_DIAGNOSE,
        )

        # OTLP log export — primary exporter to OTEL_EXPORTER_OTLP_ENDPOINT,
        # plus an optional secondary exporter to OTEL_WORKFLOW_LOGS_ENDPOINT
        # for archival pipelines (e.g. an OTel collector that writes to S3).
        # Set up the provider first so _log_sink can see logger_provider below.
        try:
            otlp_processors = []

            if ENABLE_OTLP_LOGS or _has_remote_otlp_endpoint():
                otlp_processors.append(_otlp_log_processor(OTEL_EXPORTER_OTLP_ENDPOINT))
                logging.info("OTLP exporter enabled: %s", OTEL_EXPORTER_OTLP_ENDPOINT)

            if ENABLE_OTLP_WORKFLOW_LOGS and OTEL_WORKFLOW_LOGS_ENDPOINT:
                otlp_processors.append(_otlp_log_processor(OTEL_WORKFLOW_LOGS_ENDPOINT))
                logging.info(
                    "OTLP workflow logs exporter enabled: %s",
                    OTEL_WORKFLOW_LOGS_ENDPOINT,
                )

            if otlp_processors:
                self.logger_provider = LoggerProvider(
                    resource=build_otel_resource(
                        extra_attrs={"sdk.version": _SDK_VERSION}
                    )
                )
                for processor in otlp_processors:
                    self.logger_provider.add_log_record_processor(processor)
                # Shutdown flush (CNCT-107): before this, nothing ever called
                # force_flush()/shutdown() on the provider, so up to
                # OTEL_BATCH_DELAY_MS of buffered records were dropped on
                # every graceful pod termination (logger.error's sync-flush
                # drains only the object-store buffer, not the OTLP batch).
                # atexit runs after the SIGTERM handler's graceful drain ends
                # the process, inside the termination grace period — the last
                # reliable point to empty the exporter queue.
                atexit.register(shutdown_otlp_logs)

        except Exception:
            self_failure_logger.warning("Failed to setup OTLP logging", exc_info=True)

        # Register a single unified loguru sink that builds the log-record dict once
        # and fans it out to all active targets.  When both the object-store sink and
        # OTLP are enabled, this halves the per-record dict-build CPU compared to
        # registering two independent sinks.
        _has_otlp = self.logger_provider is not None
        if ENABLE_OBSERVABILITY_STORE_SINK or _has_otlp:
            self.logger.add(self._log_sink, level=SEVERITY_MAPPING[LOG_LEVEL])
            AtlanLoggerAdapter._sink_owner = self
            # Start the periodic flush task only when the object-store sink is active.
            if ENABLE_OBSERVABILITY_STORE_SINK:
                self._ensure_periodic_flush()

        # Mark initialization complete only after all sinks are successfully added
        AtlanLoggerAdapter._initialized = True

    def process_record(self, record: Any) -> dict[str, Any]:
        """Process a log record into a standardized dictionary format.

        Args:
            record (Any): Input log record, can be a loguru message or pre-built dict.

        Returns:
            dict[str, Any]: Standardized dictionary representation of the log record.

        Raises:
            UnsupportedLogRecordError: If the record format is not supported.
        """
        # Handle loguru message format
        if hasattr(record, "record"):
            return _make_log_record_dict(record)

        # Handle pre-built log record dict
        if isinstance(record, dict):
            return record

        raise UnsupportedLogRecordError(observed_type=type(record).__name__)

    def export_record(self, record: Any) -> None:
        """Export a log record to external systems.

        OTLP export is handled by the unified _log_sink (which calls _send_to_otel); this path is a no-op.
        """

    def _create_log_record(self, record: dict) -> LogRecord:
        """Create an OpenTelemetry LogRecord from a dictionary.

        Args:
            record (dict): Dictionary containing log record information.

        Returns:
            LogRecord: OpenTelemetry LogRecord object with mapped severity and attributes.
        """
        severity_number = _OTEL_SEVERITY.get(
            record["level"], SeverityNumber.UNSPECIFIED
        )

        # Start with base attributes
        attributes: dict[str, Any] = {
            "code.filepath": record["file"],
            "code.function": record["function"],
            "code.lineno": record["line"],
            "level": record["level"],
        }

        # Add error code if present in extra
        if "extra" in record and "error_code" in record["extra"]:
            attributes["error.code"] = record["extra"]["error_code"]

        # Skip None — str(None) leaks the literal "None" string downstream.
        if "extra" in record:
            for key, value in record["extra"].items():
                if key == "error_code" or value is None:
                    continue
                if isinstance(value, (bool, int, float, str, bytes)):
                    attributes[key] = value
                else:
                    attributes[key] = str(value)

        # OTel-native log↔trace correlation (CNCT-106): populate the record's
        # trace context from the active span instead of hard-coding zeros.
        # The loguru sinks run synchronously in the emitting thread, so the
        # current span here is the emitter's span. When no span is active
        # (tracing disabled — the production default today), fall back to
        # zeros exactly as before. ``correlation_id`` stays the business key;
        # trace context is not a substitute for it.
        #
        # The trace context reaches the record through ``context=``: the
        # ``trace_id=``/``span_id=``/``trace_flags=`` constructor is deprecated
        # since opentelemetry-api 1.35 and its marker never warns at runtime
        # (guarded by tests/unit/observability/test_otel_public_imports.py).
        # The context always carries a span, valid or ``INVALID_SPAN``: an
        # empty ``Context()`` is falsy, and ``LogRecord`` would then read
        # ``get_current()`` itself, outside the guard below.
        log_context = otel_trace.set_span_in_context(otel_trace.INVALID_SPAN, Context())
        try:
            span_context = otel_trace.get_current_span().get_span_context()
            if span_context.is_valid:
                log_context = otel_trace.set_span_in_context(
                    otel_trace.NonRecordingSpan(span_context), Context()
                )
        except Exception:  # noqa: S110, BLE001 — degrade to untraced record, never drop the log; best-effort trace enrichment; a broken span context must never block log emission
            pass

        return LogRecord(
            timestamp=int(record["timestamp"] * 1e9),
            observed_timestamp=int(record["timestamp"] * 1e9),
            context=log_context,
            severity_text=record["level"],
            severity_number=severity_number,
            body=record["message"],
            attributes=attributes,
        )

    def process(self, msg: Any, kwargs: dict[str, Any]) -> tuple[Any, dict[str, Any]]:
        """Process log message with temporal and request context.

        Args:
            msg (Any): Original log message
            kwargs (dict[str, Any]): Additional logging parameters

        Returns:
            tuple[Any, dict[str, Any]]: Processed message and updated kwargs with context

        This method:
        - Adds request context if available
        - Adds workflow context if in a workflow
        - Adds activity context if in an activity
        - Adds correlation context if available
        """
        kwargs["logger_name"] = self.logger_name
        # Always the context's app name, never a caller's (ADR-0025). The run
        # page reads a step's logs by equality on its DAG node's ``app_name``
        # (#2951, CNCT-129), so a record stamped with any other value (e.g. the
        # registered app name a preflight row or an App lifecycle line passes)
        # vanishes from that run's log view.
        kwargs["app_name"] = _context_app_name() or APPLICATION_NAME
        kwargs["deployment_name"] = DEPLOYMENT_NAME
        # Provenance (CNCT-106): stamp the record's origin automatically so
        # every line answers "who emitted this" (sdk / <app name> / ae /
        # dependency). setdefault so a caller-supplied ``source=...`` kwarg
        # wins. Derived once in __init__ — see ``self._source_label``.
        kwargs.setdefault("source", self._source_label)
        # Enrichment is shared with :class:`InterceptHandler` so stdlib-bridged
        # records carry the same Atlan context; see :func:`_apply_atlan_context`.
        # ``prefer_caller=False`` preserves the historic SDK-adapter behaviour
        # of overwriting any caller-supplied value with the live context.
        _apply_atlan_context(kwargs, prefer_caller=False)
        return msg, kwargs

    def _suppress_replay_log(self) -> bool:
        """Return True when the current log call should be dropped.

        Suppresses if ``log_during_replay`` is False AND the current execution
        is inside a replaying Temporal workflow.  Returns False immediately
        (single ContextVar.get()) for all non-workflow contexts — activities,
        HTTP, CLI, tests — with no callable invocation or exception overhead.
        """
        if self.log_during_replay:
            return False
        return is_replaying()

    def _is_enabled(self, level_no: int) -> bool:
        """Return True if at least one active sink accepts records at *level_no*.

        Used as a fast pre-flight guard before %-style arg formatting so that
        string interpolation is skipped entirely when the level is filtered —
        the same laziness stdlib logging.Logger provides for free.
        """
        try:
            # loguru exposes no public minimum level; ``_core`` is private, so
            # the pyproject.toml loguru cap pins it. AttributeError covers a
            # loguru that renames it: fail open, never raise from a log call.
            return level_no >= self.logger._core.min_level
        except (TypeError, AttributeError):
            # conformance: ignore[E007] fail-open level guard on the hot per-log path; logging the benign loguru-internals TypeError/AttributeError here would recurse, so it defaults to enabled
            return True

    def _emit(
        self,
        level_name: str,
        msg: str,
        args: tuple[Any, ...],
        kwargs: dict[str, Any],
        *,
        log_type: str | None = None,
        flush: bool = False,
    ) -> None:
        """Emit one record at *level_name*; every public level method lands here.

        Never raises: a failure anywhere in formatting, enrichment or the
        loguru call is logged through stdlib ``logging`` and swallowed, so a
        bad format string cannot take down the caller.

        Args:
            level_name: A loguru level name, also a key of ``SEVERITY_MAPPING``.
            msg: The message, %-style when *args* is non-empty.
            args: Positional %-format arguments.
            kwargs: Context fields to bind. ``exc_info`` is popped and attaches
                the exception (``True`` for the current one, or an exception
                or ``sys.exc_info()`` tuple).
            log_type: Stamped as the ``log_type`` field when given.
            flush: Force a buffer flush after the record is emitted.
        """
        if self._suppress_replay_log():
            return
        if not self._is_enabled(SEVERITY_MAPPING[level_name]):
            return
        try:
            msg, args = _format_printf_args(msg, args)
            exc_info = kwargs.pop("exc_info", False)
            kwargs = _flatten_stdlib_extra(kwargs)
            if log_type is not None:
                kwargs["log_type"] = log_type
            msg, kwargs = self.process(msg, kwargs)
            # Attribute the record (loguru's file/function/line, exported as
            # OTel code.*) to the app code that called the level method, past
            # however many of this module's frames the entry point used.
            self.logger.bind(**kwargs).opt(
                depth=_caller_depth(), exception=exc_info or None
            ).log(level_name, msg, *args)
            if flush:
                self._sync_flush()
        except Exception:
            self_failure_logger.warning(
                "Error in %s logging", level_name.lower(), exc_info=True
            )
            self._sync_flush()
        self._report_dropped_keys()

    def _report_dropped_keys(self) -> None:
        """Log each structured-log key the export allowlist dropped, once per key.

        Runs after the loguru call, outside the sink where the drop was seen.
        """
        for key in _take_unreported_dropped_keys():
            self.debug(
                "Log field %r is not in the export allowlist and was dropped "
                "from OTLP and the object-store log sink; add it to "
                "_KNOWN_EXTRA_KEYS in application_sdk/observability/"
                "logger_adaptor.py or give it a passthrough prefix",
                key,
            )

    def debug(self, msg: str, *args: Any, **kwargs: Any) -> None:
        """Log a debug level message; *kwargs* are bound as context fields."""
        self._emit("DEBUG", msg, args, kwargs)

    def info(self, msg: str, *args: Any, **kwargs: Any) -> None:
        """Log an info level message; *kwargs* are bound as context fields."""
        self._emit("INFO", msg, args, kwargs)

    def warning(self, msg: str, *args: Any, **kwargs: Any) -> None:
        """Log a warning level message; *kwargs* are bound as context fields."""
        self._emit("WARNING", msg, args, kwargs)

    def error(self, msg: str, *args: Any, **kwargs: Any) -> None:
        """Log an error level message and force a flush."""
        self._emit("ERROR", msg, args, kwargs, flush=True)

    def exception(self, msg: str, *args: Any, **kwargs: Any) -> None:
        """Log an error level message with the current exception traceback.

        Equivalent to error() with exc_info=True. Matches the interface of
        logging.Logger.exception() so that callers such as the Temporal SDK
        (activity.logger.exception(...)) work correctly.
        """
        kwargs.setdefault("exc_info", True)
        self.error(msg, *args, **kwargs)

    def critical(self, msg: str, *args: Any, **kwargs: Any) -> None:
        """Log a critical level message and force a flush."""
        self._emit("CRITICAL", msg, args, kwargs, flush=True)

    def log(self, level: int, msg: str, *args: Any, **kwargs: Any) -> None:
        """Dispatch to the named level method matching stdlib integer *level*.

        Accepts the same stdlib ``logging.DEBUG`` / ``logging.INFO`` /
        ``logging.WARNING`` / ``logging.ERROR`` integer constants so callers
        can vary the level at runtime without building a dispatch table
        themselves.
        """
        getattr(self, _stdlib_level_method(level))(msg, *args, **kwargs)

    def opt(
        self, *, lazy: bool = False, **loguru_opt_kwargs: Any
    ) -> "_LazyLoggerProxy":
        """Return a proxy with loguru opt() flags applied and context pre-bound.

        Primary use case is lazy=True for performance-critical debug paths where
        the argument expression is expensive to compute:

            self.logger.opt(lazy=True).debug("record {data}", data=lambda: msgspec.json.encode(record).decode())

        The lambda is evaluated only when DEBUG is enabled. Use loguru's {key}
        format (not %-style) when passing lazy kwargs.
        """
        _, ctx_kwargs = self.process("", {})
        # The proxy resolves the frame depth when it emits: a caller's own
        # ``depth`` counts up from the code that called the proxy.
        return _LazyLoggerProxy(
            self.logger.bind(**ctx_kwargs),
            {"lazy": lazy, **loguru_opt_kwargs},
        )

    @deprecated(
        "AtlanLoggerAdapter.activity is deprecated; use AtlanLoggerAdapter.info "
        "and pass log_type='activity' if a reader needs the tag — it has no "
        "caller in the SDK. Will be removed in v4.0.0."
    )
    def activity(self, msg: str, *args: Any, **kwargs: Any) -> None:
        """Log at the custom ACTIVITY level (INFO severity), tagged ``log_type=activity``.

        .. deprecated:: 3.59
            Use :meth:`info`. Will be removed in v4.0.0.
        """
        self._emit("ACTIVITY", msg, args, kwargs, log_type="activity")

    def metric(self, msg: str, *args: Any, **kwargs: Any) -> None:
        """Log at the custom METRIC level (DEBUG severity), tagged ``log_type=metric``."""
        self._emit("METRIC", msg, args, kwargs, log_type="metric")

    def _send_to_otel(self, record: dict[str, Any]):
        """Send log record to OpenTelemetry.

        Args:
            record (dict[str, Any]): Log record dict to send

        This method:
        - Creates an OpenTelemetry LogRecord
        - Gets the logger from the provider
        - Emits the log record
        """
        try:
            if self.logger_provider is None:
                return
            otel_record = self._create_log_record(record)
            otel_logger = self.logger_provider.get_logger(SERVICE_NAME)
            otel_logger.emit(otel_record)
        except Exception:
            self_failure_logger.warning(
                "Error sending log to OpenTelemetry", exc_info=True
            )

    def _sync_flush(self):
        """Flush the log buffer, dispatching appropriately for the current context.

        Called on error/critical logs to force-flush. Drains the sink owner's
        buffer, not this adapter's: records only ever land in the buffer of
        the adapter whose ``_log_sink`` is registered, so flushing ``self``
        from any other logger would find nothing to write. Works in three
        contexts:

        - Async context (running event loop in this thread): requests one
          flush on the loop that runs the owner's periodic flush, as a worker
          thread does (see :meth:`_request_flush`), so a burst of errors costs
          one or two uploads, not one per line, and none runs on the caller's
          loop. ``flush_all`` waits for it. When no periodic flush runs,
          starts a task in the owner's ``_flush_tasks`` instead, unless
          ``_MAX_INFLIGHT_FLUSHES`` are already running (a stalled object
          store): the records then wait in the buffer for the next flush.
        - Worker thread with no running loop (a sync activity or a
          ``run_in_thread`` body): requests one flush on the loop that runs
          the owner's periodic flush and returns without waiting for it (see
          :meth:`_request_flush`). Requests made while one is pending or
          running coalesce into it, so a burst of errors costs one or two
          uploads, not one per line. Then waits for the console, as below.
        - Main thread with no running loop (a short script), or a worker
          thread when no periodic flush is running: creates a temporary loop
          to flush, then waits up to ``_CONSOLE_FLUSH_TIMEOUT_SECONDS`` for
          queued console lines to be written.

        No-op inside a Temporal workflow. ``get_running_loop()`` there returns
        Temporal's deterministic workflow loop, so the async branch would spawn
        an un-awaited workflow task; the store sink it targets is itself guarded
        (see ``AtlanObservability._flush_records``), making that task inert. The
        OTLP path is unaffected — records are emitted per-call by
        ``_send_to_otel``, not by this flush.
        """
        if in_temporal_workflow():
            return

        owner = AtlanLoggerAdapter._sink_owner or self
        try:
            try:
                asyncio.get_running_loop()
                # We're in an async context. Coalesce into one requested
                # flush, as a worker thread does: a task per error line would
                # pile up one upload, and one swapped-out batch, per call
                # while the store stalls (FND-6145).
                if not owner._request_flush():
                    # No periodic flush to ask: flush here, tracked so
                    # ``flush_all`` waits for the records it took, within the
                    # cap ``add_record`` honours. Past it the records wait in
                    # the buffer for the next flush.
                    with owner._buffer_lock:
                        if len(owner._flush_tasks) < _MAX_INFLIGHT_FLUSHES:
                            owner._create_flush_task_locked(owner._flush_buffer())
            except RuntimeError:
                # No running loop in this thread. Off the main thread, hand
                # the flush to the periodic flush's loop: a new loop and a
                # blocking upload per error line cost a worker thread an
                # object-store round trip each (FND-5656).
                on_main_thread = threading.current_thread() is threading.main_thread()
                if on_main_thread or not owner._request_flush():
                    loop = _new_event_loop()
                    try:
                        loop.run_until_complete(owner._flush_buffer())
                    finally:
                        loop.close()
                # Also safe to block here, briefly, so the error line reaches
                # the console before the caller continues. Async callers skip
                # this: the writer thread drains the queue without help, and
                # waiting would stall the loop, which is what FND-4075 removed.
                flush_console_logs(timeout_seconds=_CONSOLE_FLUSH_TIMEOUT_SECONDS)
        except Exception:
            self_failure_logger.warning("Error during sync flush", exc_info=True)

    def _request_flush(self) -> bool:
        """Ask the observability loop to flush this sink's buffer soon.

        Called from a thread with no running loop. Returns at once, without
        waiting for the flush. A request made while an earlier one is pending
        coalesces into it; one made while it runs makes it flush once more
        when it finishes, so the records logged during an upload still go out
        promptly, in one more upload rather than one per call.

        Returns ``False`` when no periodic flush runs for this sink (stubbed
        in tests) or the observability loop is not running (shut down at
        exit); the caller then flushes synchronously. The request is
        scheduled under the loop's lock (see
        :meth:`ObservabilityLoop.call_soon_threadsafe`), so one accepted
        before shutdown is always found by the shutdown drain.
        """
        if self._periodic_flush_task is None:
            return False
        with self._buffer_lock:
            if self._flush_request is not None:
                self._flush_rerun = True
                return True
            request: concurrent.futures.Future[None] = concurrent.futures.Future()
            self._flush_request = request
            self._flush_rerun = False
        if observability_loop.call_soon_threadsafe(
            self._start_requested_flush, request
        ):
            return True
        self._end_flush_request(request)
        return False

    def _start_requested_flush(
        self, request: "concurrent.futures.Future[None]"
    ) -> None:
        """Start the requested flush as a task; runs on the observability loop.

        The task joins ``_flush_tasks``, so the loop's shutdown drain waits
        for it and test resets cancel it, as they do the batch flushes
        ``add_record`` starts. *request* completes when the task ends, however
        it ends, which is what :meth:`_await_flush_tasks` waits on from other
        loops.
        """
        with self._buffer_lock:
            task = self._create_flush_task_locked(self._run_requested_flush(request))
        task.add_done_callback(lambda _task: self._end_flush_request(request))

    async def _run_requested_flush(
        self, request: "concurrent.futures.Future[None]"
    ) -> None:
        """Flush the buffer, then again for as long as new requests came in."""
        while True:
            with self._buffer_lock:
                self._flush_rerun = False
            try:
                await self._flush_buffer()
            except Exception:
                self_failure_logger.warning("Error in requested flush", exc_info=True)
            with self._buffer_lock:
                if not self._flush_rerun:
                    # Cleared here, under the lock that saw no rerun, so a
                    # request arriving from now on starts a new flush instead
                    # of asking this finishing one to rerun.
                    if self._flush_request is request:
                        self._flush_request = None
                    return

    def _end_flush_request(self, request: "concurrent.futures.Future[None]") -> None:
        """Retire *request*, if still current, and tell its waiters it is over."""
        with self._buffer_lock:
            if self._flush_request is request:
                self._flush_request = None
        if not request.done():
            request.set_result(None)

    async def _await_flush_tasks(self) -> None:
        """Also wait for a requested flush, which runs on the observability loop.

        The base class waits only for flushes on the caller's loop. A flush
        ``error()`` requested from a worker thread runs on the observability
        loop and may hold records it took from the buffer, so ``flush_all``
        on any other loop (a worker's shutdown) waits for it too, within
        ``OBSERVABILITY_SHUTDOWN_TIMEOUT_SECONDS``.
        """
        await super()._await_flush_tasks()
        with self._buffer_lock:
            request = self._flush_request
        if request is None:
            return
        try:
            await asyncio.wait_for(
                asyncio.wrap_future(request), OBSERVABILITY_SHUTDOWN_TIMEOUT_SECONDS
            )
        except TimeoutError:
            self_failure_logger.warning(
                "A requested log flush did not finish within %ss",
                OBSERVABILITY_SHUTDOWN_TIMEOUT_SECONDS,
            )

    def tracing(self, msg: str, *args: Any, **kwargs: Any) -> None:
        """Log at the custom TRACING level (DEBUG severity), tagged ``log_type=trace``."""
        self._emit("TRACING", msg, args, kwargs, log_type="trace")

    def _log_sink(self, message: Any) -> None:
        """Unified loguru sink: build the log-record dict once and fan out to active targets.

        Replaces separate ``objectstore_sink`` and ``otlp_sink`` loguru sink
        registrations.  When both the object-store sink and an OTLP exporter are
        configured, the record dict is built a single time — halving the per-record
        ``_make_log_record_dict`` CPU on that common path.

        Deliberately synchronous. loguru runs a coroutine sink on the emitting
        thread's running event loop and silently skips the record when that
        thread has none, so an ``async`` sink dropped every line logged from a
        sync activity (those run in the worker's thread pool). Both targets are
        synchronous and thread-safe, so nothing here needs a loop.

        The OTel SDK's own log lines skip the OTLP target (see
        :func:`_is_otel_self_log`); they still reach the console and the
        object store.

        Args:
            message: Loguru message object passed by the loguru dispatcher.
        """
        try:
            log_record = _make_log_record_dict(message)
            if ENABLE_OBSERVABILITY_STORE_SINK:
                self.add_record(log_record)
            if self.logger_provider is not None and not _is_otel_self_log(
                log_record["logger_name"]
            ):
                self._send_to_otel(log_record)
        except Exception:
            self_failure_logger.warning("Error in log sink", exc_info=True)

    @deprecated(
        "AtlanLoggerAdapter.objectstore_sink is deprecated; use "
        "AtlanLoggerAdapter.add_record — the SDK registers no sink by this "
        "name, so a record routed here skips the path production uses. Will "
        "be removed in v4.0.0."
    )
    async def objectstore_sink(self, message: Any) -> None:
        """Buffer a loguru message for object-store upload.

        .. deprecated:: 3.59
            No sink by this name is registered; the SDK's one sink is the
            private ``_log_sink``. Use :meth:`add_record`. Will be removed in
            v4.0.0.
        """
        try:
            log_record = _make_log_record_dict(message)
            self.add_record(log_record)
        except Exception:
            self_failure_logger.warning("Error buffering log", exc_info=True)

    @deprecated(
        "AtlanLoggerAdapter.otlp_sink is deprecated; use "
        "AtlanLoggerAdapter.add_record for the object store, and leave OTLP "
        "export to the SDK — no sink by this name is registered. Will be "
        "removed in v4.0.0."
    )
    def otlp_sink(self, message: Any) -> None:
        """Emit a loguru message to the configured OTLP exporter.

        .. deprecated:: 3.59
            No sink by this name is registered; the SDK's one sink is the
            private ``_log_sink``. Will be removed in v4.0.0.
        """
        try:
            log_record = _make_log_record_dict(message)
            self._send_to_otel(log_record)
        except Exception:
            self_failure_logger.warning("Error processing log record", exc_info=True)


# Create a singleton instance of the logger
_logger_instances: dict[str, AtlanLoggerAdapter] = {}


def _drop_flush_request_after_fork() -> None:
    """Forget a requested log flush inherited from a forked parent.

    The flush it names was scheduled on the parent's observability loop and
    never runs in the child, where it would otherwise make every later
    request coalesce into it. No lock is taken: the observability package
    replaces ``_buffer_lock`` after this runs, since a parent thread may have
    held it at the fork.
    """
    owner = AtlanLoggerAdapter._sink_owner
    if owner is not None:
        owner._flush_request = None
        owner._flush_rerun = False


register_after_fork(_drop_flush_request_after_fork)

# Guards shutdown_otlp_logs idempotence: atexit fires it once at interpreter
# exit, but callers (tests, explicit shutdown paths) may also invoke it.
_otlp_shutdown_done = threading.Event()

# The live ``otlp-log-flush`` thread, if any. ``flush_otlp_logs`` abandons its
# thread at the timeout bound; against an unreachable collector that thread
# keeps exporting, so starting a fresh one per call would let threads pile up.
_otlp_flusher: threading.Thread | None = None
_otlp_flusher_lock = threading.Lock()


def flush_otlp_logs(
    timeout_millis: int | None = None, *, timeout_seconds: float = 5.0
) -> None:
    """Force-flush any buffered OTLP log records (CNCT-107).

    Drains the BatchLogRecordProcessor queue so records emitted in the last
    ``OTEL_BATCH_DELAY_MS`` window reach the collector. Safe to call from
    shutdown paths; a no-op when OTLP export is disabled.

    Returns within ``timeout_seconds``. ``BatchProcessor.force_flush`` ignores
    its timeout (opentelemetry-python#4568) and exports until the queue is
    empty, which against a dead collector costs one exporter timeout per
    batch. The flush runs on a daemon thread and is abandoned at the bound;
    ``shutdown()`` later stops that thread's export loop.

    At most one flush thread is alive at a time. If an earlier, abandoned flush
    is still running, this call waits for it within the same bound and starts a
    new one only if it finished; otherwise the running flush is already
    draining the queue, and this call returns at the bound without adding a
    thread.

    Args:
        timeout_millis: Deprecated: pass ``timeout_seconds``. The bound in
            milliseconds; when passed, it is used in place of
            ``timeout_seconds``. A positional value is read as this parameter,
            so ``flush_otlp_logs(5)`` still waits 5 ms until it is removed.
        timeout_seconds: The bound, in seconds, like ``flush_console_logs``.
    """
    if timeout_millis is not None:
        _deprecation.warn_deprecated(
            "flush_otlp_logs(timeout_millis=...)",
            "flush_otlp_logs(timeout_seconds=...)",
            "4.0.0",
            note="timeout_seconds is in seconds, timeout_millis was in milliseconds",
        )
        timeout_seconds = timeout_millis / 1000
    # The OTel SDK's force_flush takes milliseconds.
    force_flush_millis = int(timeout_seconds * 1000)
    providers = [
        adapter.logger_provider
        for adapter in list(_logger_instances.values())
        if adapter.logger_provider is not None
    ]
    if not providers:
        return

    def _flush() -> None:
        for provider in providers:
            try:
                provider.force_flush(timeout_millis=force_flush_millis)
            except Exception:  # noqa: S110, BLE001 — teardown-only; losing the tail beats crashing shutdown; best-effort shutdown drain; a failed flush must never break shutdown
                pass

    def _current_or_new() -> tuple[threading.Thread, bool]:
        """The live flush thread and ``False``, or a newly started one and
        ``True`` if none is alive."""
        global _otlp_flusher
        with _otlp_flusher_lock:
            current = _otlp_flusher
            if current is not None and current.is_alive():
                return current, False
            current = threading.Thread(
                target=_flush, name="otlp-log-flush", daemon=True
            )
            _otlp_flusher = current
            current.start()
            return current, True

    deadline = time.monotonic() + timeout_seconds
    flusher, started = _current_or_new()
    flusher.join(max(0.0, deadline - time.monotonic()))
    if started or flusher.is_alive():
        return
    # An earlier call's flush finished within the bound: run this call's own
    # flush for the records emitted since that one started.
    flusher, _ = _current_or_new()
    flusher.join(max(0.0, deadline - time.monotonic()))


def shutdown_otlp_logs() -> None:
    """Flush and shut down the OTLP log provider(s). Idempotent (CNCT-107).

    Registered with ``atexit`` when the provider is created, so a graceful
    SIGTERM (handler → worker drain → process exit) always drains the OTLP
    batch inside the termination grace period. ``LoggerProvider.shutdown()``
    includes the effect of ``force_flush`` per the OTel Logs SDK spec.
    """
    if _otlp_shutdown_done.is_set():
        return
    _otlp_shutdown_done.set()
    for adapter in list(_logger_instances.values()):
        provider = adapter.logger_provider
        if provider is None:
            continue
        try:
            provider.shutdown()
        except Exception:  # noqa: S110, BLE001 — teardown-only; losing the tail beats crashing shutdown; best-effort shutdown drain; a failed flush must never break shutdown
            pass


def get_logger(name: str | None = None) -> AtlanLoggerAdapter:
    """Get or create an instance of AtlanLoggerAdapter.
    Args:
        name (str, optional): Logger name. If None, uses the caller's module name.
    Returns:
        AtlanLoggerAdapter: Logger instance for the specified name
    """
    global _logger_instances

    # If no name provided, use the caller's module name
    if name is None:
        name = __name__
    # Create new logger instance if it doesn't exist
    if name not in _logger_instances:
        _logger_instances[name] = AtlanLoggerAdapter(name)

    return _logger_instances[name]


# Initialize the default logger
default_logger = get_logger()  # Use a different name instead of redefining 'logger'

# A malformed env value is reported through ``warnings`` (see ``_env``), which
# never reaches OTel and is shown once per process; log each one as well,
# starting with those rejected while ``constants`` was importing.
_settings_logger = get_logger("application_sdk.settings")
_env.set_log_sink(lambda message: _settings_logger.warning("%s", message))


#: Retention-sweep constants this module used to re-export from
#: ``application_sdk.constants``; served once more by ``__getattr__`` (PEP 562).
_DEPRECATED_CONSTANTS: dict[str, tuple[str, str]] = {
    "LOG_RETENTION_DAYS": (
        "an object-store bucket lifecycle rule",
        "the SDK retention sweep never deleted exported log files",
    ),
    "LOG_CLEANUP_ENABLED": (
        "an object-store bucket lifecycle rule",
        "the SDK retention sweep never deleted exported log files",
    ),
}


def _former_default(name: str) -> object:
    from application_sdk.constants import (  # noqa: PLC0415 — only reached on a deprecated access
        _DEPRECATED_CONSTANT_VALUES,
    )

    return _DEPRECATED_CONSTANT_VALUES[name]


__getattr__ = _deprecation.deprecated_module_getattr(
    __name__, _DEPRECATED_CONSTANTS, remove_in="4.0.0", resolve=_former_default
)
